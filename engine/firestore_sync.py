import argparse
import base64
import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine import new_apps
from engine.bot_history import bot_details
from engine.clicks import (
    WINDOW_DAYS, add_finished_days, open_store_links, read_clicks, read_fields, read_totals, summarize_clicks,
)
from engine.dashboard import collect_dashboard_data
from engine.days import pacific_day
from engine.downloads import (
    decode_saved_downloads,
    is_fresh as downloads_are_fresh,
    load_credentials as load_download_credentials,
    merge_with_previous,
    read_downloads,
)
from engine.earnings import load_credentials, read_earnings
from engine.post_list import post_pages, published_posts
from engine.registry import DEFAULT_REGISTRY_FILE, list_registered_apps, load_registered_pack
from engine.youtube import YouTubeError

FIRESTORE_SCOPE = "https://www.googleapis.com/auth/datastore"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
FIRESTORE_API_BASE = "https://firestore.googleapis.com/v1"


def _b64url(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def to_firestore_value(value):
    if value is None:
        return {"nullValue": None}
    if isinstance(value, bool):
        return {"booleanValue": value}
    if isinstance(value, int):
        return {"integerValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, str):
        return {"stringValue": value}
    if isinstance(value, (list, tuple)):
        return {"arrayValue": {"values": [to_firestore_value(v) for v in value]}}
    if isinstance(value, dict):
        return {"mapValue": {"fields": {str(k): to_firestore_value(v) for k, v in value.items()}}}
    return {"stringValue": str(value)}


def to_firestore_document(payload):
    if not isinstance(payload, dict):
        raise ValueError("Firestore document payload must be a dict")
    return {"fields": {str(k): to_firestore_value(v) for k, v in payload.items()}}


def load_service_account(path=None):
    raw_json = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON")
    if raw_json and raw_json.strip():
        return json.loads(raw_json)
    sa_path = path or os.environ.get("FIREBASE_SERVICE_ACCOUNT_PATH") or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if sa_path and Path(sa_path).expanduser().is_file():
        return json.loads(Path(sa_path).expanduser().read_text(encoding="utf-8"))
    default_local = Path.home() / ".config" / "organic-engine" / "firebase-service-account.json"
    if default_local.is_file():
        return json.loads(default_local.read_text(encoding="utf-8"))
    raise RuntimeError(
        "Firebase service account credentials not found. Set FIREBASE_SERVICE_ACCOUNT_JSON "
        "or FIREBASE_SERVICE_ACCOUNT_PATH."
    )


def mint_service_account_token(sa_info, urlopen=urllib.request.urlopen, now_ts=None):
    now = int(now_ts if now_ts is not None else time.time())
    token_uri = sa_info.get("token_uri") or GOOGLE_TOKEN_URL
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")))
    claims = _b64url(json.dumps({
        "iss": sa_info["client_email"],
        "scope": FIRESTORE_SCOPE,
        "aud": token_uri,
        "iat": now,
        "exp": now + 3600,
    }, separators=(",", ":")))
    signing_input = f"{header}.{claims}".encode("ascii")

    key_fd, key_path = tempfile.mkstemp(prefix="oe-sa-", suffix=".pem")
    try:
        os.chmod(key_path, 0o600)
        with os.fdopen(key_fd, "w", encoding="utf-8") as handle:
            handle.write(sa_info["private_key"])
        sig = subprocess.check_output(
            ["openssl", "dgst", "-sha256", "-sign", key_path],
            input=signing_input,
        )
    finally:
        try:
            os.unlink(key_path)
        except OSError:
            pass

    assertion = f"{header}.{claims}.{_b64url(sig)}"
    body = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": assertion,
    }).encode("utf-8")
    req = urllib.request.Request(
        token_uri,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["access_token"]


def write_firestore_document(project_id, doc_path, payload, access_token, urlopen=urllib.request.urlopen):
    cleaned_path = doc_path.strip("/")
    url = f"{FIRESTORE_API_BASE}/projects/{urllib.parse.quote(project_id)}/databases/(default)/documents/{cleaned_path}"
    body = json.dumps(to_firestore_document(payload)).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        method="PATCH",
    )
    with urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_read_key(explicit_key=None):
    if explicit_key and str(explicit_key).strip():
        return str(explicit_key).strip()
    env_key = os.environ.get("FIREBASE_READ_KEY")
    if env_key and env_key.strip():
        return env_key.strip()
    local_file = Path.home() / ".config" / "organic-engine" / "read-key.txt"
    if local_file.is_file():
        val = local_file.read_text(encoding="utf-8").strip()
        if val:
            return val
    return "snapshot"


def sync_registry_to_firestore(
    registry_path,
    *,
    project_id=None,
    service_account_path=None,
    read_key=None,
    access_token=None,
    urlopen=urllib.request.urlopen,
    now=None,
):
    now_dt = now or datetime.now(timezone.utc)
    snapshot = collect_dashboard_data(registry_path=str(registry_path), now=now_dt)

    sa_info = None
    if not access_token:
        sa_info = load_service_account(path=service_account_path)
        access_token = mint_service_account_token(sa_info, urlopen=urlopen)

    resolved_project = (
        project_id
        or os.environ.get("FIREBASE_PROJECT_ID")
        or (sa_info.get("project_id") if isinstance(sa_info, dict) else None)
    )
    if not resolved_project:
        raise RuntimeError("Missing Firebase project ID. Set FIREBASE_PROJECT_ID or include project_id in service account.")

    feed_key = load_read_key(explicit_key=read_key)
    written = []
    snapshot_doc = {
        "schema_version": 1,
        "generated_at": snapshot["generated_at"],
        "summary": snapshot["summary"],
        "fleet": snapshot["fleet"],
        "volume": snapshot["volume"],
        "apps": snapshot["apps"],
        "apps_in_setup": snapshot["apps_in_setup"],
        "top_posts": snapshot["top_posts"],
        "recent_posts": snapshot["recent_posts"],
    }
    feed_doc_path = f"organic_engine_feeds/{feed_key}"
    write_firestore_document(resolved_project, feed_doc_path, snapshot_doc, access_token, urlopen=urlopen)
    written.append("organic_engine_feeds/<redacted>")

    # Also keep per-app admin documents for backend inspection (not readable by clients)
    for app_snap in snapshot["apps"]:
        slug = app_snap["slug"]
        doc_path = f"organic_engine_apps/{slug}"
        write_firestore_document(resolved_project, doc_path, app_snap, access_token, urlopen=urlopen)
        written.append(doc_path)

    return {
        "project_id": resolved_project,
        "synced_at": snapshot["generated_at"],
        "documents_written": written,
        "apps_synced": [a["slug"] for a in snapshot["apps"]],
    }


def sync_bot_details(registry_path, project_id=None, service_account_path=None):
    """Write each gameplay bot's page for the iPhone app, switched-off apps included."""
    account = load_service_account(path=service_account_path)
    token = mint_service_account_token(account)
    project = project_id or os.environ.get("FIREBASE_PROJECT_ID") or account["project_id"]
    synced = []
    for slug, cfg in list_registered_apps(registry_path, enabled_only=False):
        if cfg.get("bot"):
            pack = load_registered_pack(registry_path, slug, fetch_remote_queue=False, include_bot_posts=True)
            write_firestore_document(project, f"organic_engine_feeds/{load_read_key()}-bot-{slug}", bot_details(pack), token)
            synced.append(slug)
    return synced


def sync_posts(registry_path, project_id=None, service_account_path=None):
    """Write every game's posts for the iPhone app, a page to a document."""
    account = load_service_account(path=service_account_path)
    token = mint_service_account_token(account)
    project = project_id or os.environ.get("FIREBASE_PROJECT_ID") or account["project_id"]
    posts = []
    for slug, _ in list_registered_apps(registry_path, enabled_only=True):
        posts += published_posts(load_registered_pack(registry_path, slug, fetch_remote_queue=False, include_bot_posts=True))
    for number, page in enumerate(post_pages(posts)):
        write_firestore_document(project, f"organic_engine_feeds/{load_read_key()}-posts-{number}", page, token)
    # The app asks YouTube for the live views of exactly these.
    videos = [post["video_id"] for post in posts if post["video_id"]]
    write_firestore_document(project, f"organic_engine_feeds/{load_read_key()}-videos", {"ids": videos}, token)
    return len(posts)


def sync_clicks(registry_path, project_id=None, service_account_path=None, now=None):
    """Tell the download page which stores each game is in, and the iPhone app how many download clicks came."""
    account = load_service_account(path=service_account_path)
    token = mint_service_account_token(account)
    project = project_id or os.environ.get("FIREBASE_PROJECT_ID") or account["project_id"]
    # A game's own invite links need the page before the game has a channel to post to.
    apps = list_registered_apps(registry_path, enabled_only=False)
    write_firestore_document(project, "organic_engine_links/games", open_store_links(apps), token)
    now = now or datetime.now(timezone.utc)
    today = pacific_day(now)
    counts = read_clicks(project, token, today - timedelta(days=2 * WINDOW_DAYS))
    names = {slug: app["name"] for slug, app in apps}
    clicks = summarize_clicks(counts, names, today)
    path = f"organic_engine_feeds/{load_read_key()}-clicks"
    totals = add_finished_days(read_totals(project, token, path), counts, names, today)
    write_firestore_document(project, path, {**clicks, **totals, "measured_at": now.isoformat()}, token)
    return clicks["this_week"]


def sync_new_apps(registry_path, project_id=None, service_account_path=None, now=None):
    """Have the iPhone app ask about games the engine does not know. Returns the names it asks about."""
    try:
        games = new_apps.find(list_registered_apps(registry_path, enabled_only=False), now or datetime.now(timezone.utc))
    except (urllib.error.URLError, OSError, ValueError, KeyError, AttributeError) as error:
        # The question can wait for the next round. The rest must still sync.
        print(f"::warning::Could not look for new games: {error}", flush=True)
        return []
    account = load_service_account(path=service_account_path)
    token = mint_service_account_token(account)
    project = project_id or os.environ.get("FIREBASE_PROJECT_ID") or account["project_id"]
    feed = f"organic_engine_feeds/{load_read_key()}"
    answers = {}
    for game in games:
        answer = read_fields(project, token, f"{feed}/answers/{game['slug']}").get("add")
        if answer:
            answers[game["slug"]] = answer["booleanValue"]
    questions = [{"slug": game["slug"], "name": game["name"]} for game in new_apps.unanswered(games, answers)]
    adding = [game["name"] for game in games if answers.get(game["slug"])]
    write_firestore_document(project, f"{feed}-new-apps", {"questions": questions, "adding": adding}, token)
    return [question["name"] for question in questions]


def sync_earnings(registry_path, project_id=None, service_account_path=None, now=None):
    """Tell the iPhone app what Unity LevelPlay earned. True once written; the amounts stay out of the public logs."""
    credentials = load_credentials()
    if not credentials:
        return False
    now = now or datetime.now(timezone.utc)
    try:
        earnings = read_earnings(credentials, list_registered_apps(registry_path, enabled_only=False), pacific_day(now))
    except (urllib.error.URLError, OSError, ValueError, KeyError, YouTubeError) as error:
        # The app shows when the amounts were read, so an old answer is plain to see. The rest must still sync.
        print(f"::warning::Could not read Unity LevelPlay: {error}", flush=True)
        return False
    account = load_service_account(path=service_account_path)
    token = mint_service_account_token(account)
    project = project_id or os.environ.get("FIREBASE_PROJECT_ID") or account["project_id"]
    path = f"organic_engine_feeds/{load_read_key()}-earnings"
    write_firestore_document(project, path, {**earnings, "measured_at": now.isoformat()}, token)
    return True


def sync_downloads(registry_path, project_id=None, service_account_path=None, now=None, force=False):
    """Tell the iPhone app what Apple and Google Play reported. True once written; counts stay out of public logs."""
    credentials = load_download_credentials()
    if not credentials:
        return False
    now = now or datetime.now(timezone.utc)
    games = list_registered_apps(registry_path, enabled_only=False)
    account = load_service_account(path=service_account_path)
    token = mint_service_account_token(account)
    project = project_id or os.environ.get("FIREBASE_PROJECT_ID") or account["project_id"]
    path = f"organic_engine_feeds/{load_read_key()}-downloads"
    previous = decode_saved_downloads(read_fields(project, token, path))
    if not force and downloads_are_fresh(previous, games, now):
        return True
    try:
        downloads = read_downloads(credentials, games, pacific_day(now), fallback_google_sa=account)
    except (urllib.error.URLError, OSError, ValueError, KeyError, RuntimeError) as error:
        # The app shows when counts were read, so an old answer is plain to see. The rest must still sync.
        print(f"::warning::Could not read store downloads: {error}", flush=True)
        return False
    merged = merge_with_previous(downloads, previous)
    write_firestore_document(project, path, {**merged, "measured_at": now.isoformat()}, token)
    return True


def main():
    parser = argparse.ArgumentParser(description="Sync Organic Engine registry state into Cloud Firestore")
    parser.add_argument("--registry", default=DEFAULT_REGISTRY_FILE)
    parser.add_argument("--project-id", help="Firebase project ID override")
    parser.add_argument("--service-account", help="Path to Firebase service account JSON")
    args = parser.parse_args()

    result = sync_registry_to_firestore(
        args.registry,
        project_id=args.project_id,
        service_account_path=args.service_account,
    )
    result["bots_synced"] = sync_bot_details(args.registry, args.project_id, args.service_account)
    result["posts_synced"] = sync_posts(args.registry, args.project_id, args.service_account)
    result["download_clicks_this_week"] = sync_clicks(args.registry, args.project_id, args.service_account)
    result["new_apps"] = sync_new_apps(args.registry, args.project_id, args.service_account)
    result["earnings_synced"] = sync_earnings(args.registry, args.project_id, args.service_account)
    result["downloads_synced"] = sync_downloads(args.registry, args.project_id, args.service_account)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
