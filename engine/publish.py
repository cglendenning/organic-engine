import argparse
import http.server
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from engine.analytics import (
    build_metrics_from_videos,
    count_remaining_stock,
    extract_youtube_video_id,
    fetch_retention_safe,
    format_audience_summary,
    pick_language,
    reconcile_posted_history,
    score_post,
    select_next_post,
    sync_youtube_metrics,
)
from engine.config import lint_app_pack, lint_pack, load_app_pack, resolve_release_asset, save_json
from engine.registry import (
    DEFAULT_REGISTRY_FILE,
    lint_registry,
    load_registered_pack,
    resolve_matrix_for_schedule,
)
from engine.fleet import (
    check_fleet_health,
    clear_fleet_pause,
    format_fleet_summary,
    load_fleet_state,
    report_channel_status,
    resolve_fleet_config,
    save_fleet_state,
)
from engine.learning import (
    append_decision,
    arm_id_for_post,
    rebuild_learning_state,
    resolve_learning_config,
    select_post_with_learning,
    update_learning_artifacts,
)
from engine.pace import (
    DEFAULT_MAX_DAILY_YOUTUBE,
    LIMIT_REASONS,
    STOP_REASONS,
    advance_pace,
    detect_reach_drop,
    detect_violations,
    is_slot_due,
    normalize_pace_state,
    pause_pace,
    record_pace_post,
    resolve_pace_config,
    resolve_slot,
    resume_pace,
    step_back,
)
from engine.store import screen_route, with_channel_route, with_store_pages
from engine.volume import footage_hold, footage_hold_note
from engine.youtube import (
    DEFAULT_ID_TAG_PREFIX,
    YOUTUBE_SCOPE,
    YOUTUBE_TOKEN_URL,
    ChannelMismatchError,
    YouTubeClient,
    YouTubeError,
    extract_tagged_posts,
    request_access_token,
)

try:
    from engine.render import render_short
except ImportError:
    render_short = None


def youtube_cred_path(slug):
    return Path.home() / ".config" / slug / "youtube-oauth.json"


def has_local_youtube_creds(slug):
    try:
        return youtube_cred_path(slug).is_file()
    except OSError:
        return False


def count_posts_today(history, target, now=None):
    today = (now or datetime.now(timezone.utc)).date().isoformat()
    return sum(
        1 for entry in history
        if entry.get("target") == target and str(entry.get("published_at", "")).startswith(today)
    )


def _youtube_config(pack):
    config = pack.get("config") if isinstance(pack.get("config"), dict) else {}
    yt_cfg = config.get("youtube")
    return yt_cfg if isinstance(yt_cfg, dict) else {}


def _id_tag_prefix(pack):
    yt_cfg = _youtube_config(pack)
    prefix = yt_cfg.get("id_tag_prefix")
    if isinstance(prefix, str) and prefix.strip():
        return prefix.strip()
    return DEFAULT_ID_TAG_PREFIX


def resolve_expected_channel_id(pack, cli_channel_id=None):
    yt_cfg = _youtube_config(pack)
    cfg_id = str(yt_cfg.get("channel_id") or "").strip() or None
    env_id = str(os.environ.get("YOUTUBE_CHANNEL_ID") or "").strip() or None
    cli_id = str(cli_channel_id or "").strip() or None

    present = {val for val in (cfg_id, env_id, cli_id) if val}
    if len(present) > 1:
        raise ChannelMismatchError(
            f"Conflicting expected YouTube channel IDs configured: {sorted(present)}. "
            "Make sure config.youtube.channel_id and YOUTUBE_CHANNEL_ID match.",
            reason="conflictingChannelIds",
        )
    return next(iter(present), None)


def _require_channel_id(pack):
    yt_cfg = _youtube_config(pack)
    if "require_channel_id" in yt_cfg:
        return bool(yt_cfg["require_channel_id"])
    return True


def _resolve_made_for_kids(pack, post):
    if isinstance(post, dict) and "made_for_kids" in post and isinstance(post["made_for_kids"], bool):
        return post["made_for_kids"]
    yt_cfg = _youtube_config(pack)
    if "made_for_kids" in yt_cfg and isinstance(yt_cfg["made_for_kids"], bool):
        return yt_cfg["made_for_kids"]
    return False


def _resolve_post_language(pack, post, explicit_language=None):
    if isinstance(post, dict) and isinstance(post.get("language"), str) and post["language"].strip():
        return post["language"].strip()
    if isinstance(explicit_language, str) and explicit_language.strip():
        return explicit_language.strip()
    yt_cfg = _youtube_config(pack)
    default_lang = yt_cfg.get("default_language")
    if isinstance(default_lang, str) and default_lang.strip():
        return default_lang.strip()
    return None


def download_release_asset(release_tag, asset_name, temp_dir, github_repo=None, runner=subprocess.run):
    cmd = [
        "gh", "release", "download", release_tag,
        "--pattern", asset_name,
        "--dir", str(temp_dir),
        "--clobber",
    ]
    if github_repo:
        cmd.extend(["--repo", github_repo])
    env = dict(os.environ)
    if env.get("ORGANIC_APPS_TOKEN"):
        env["GH_TOKEN"] = env["ORGANIC_APPS_TOKEN"]
    runner(cmd, env=env, check=True, timeout=300)
    downloaded = Path(temp_dir) / asset_name
    if not downloaded.is_file():
        raise SystemExit(f"Release asset '{asset_name}' not found after downloading from '{release_tag}'")
    return downloaded


def prepare_video(pack, post, cycle, temp_dir, release_downloader=download_release_asset):
    if post.get("segments"):
        renderer = render_short
        if renderer is None:
            from engine.render import render_short as renderer
        out_path = Path(temp_dir) / f"{post['id']}-c{cycle}.mp4"
        return renderer(pack, post, out_path, cycle=cycle), True

    if isinstance(post.get("video"), str) and post["video"].strip():
        video_path = (pack["root"] / post["video"].strip()).resolve()
        if not video_path.is_file():
            raise SystemExit(f"Missing video file: {video_path}")
        return video_path, False

    release_tag, asset_name, github_repo = resolve_release_asset(pack, post)
    if release_tag and asset_name:
        return release_downloader(release_tag, asset_name, temp_dir, github_repo=github_repo), False

    raise SystemExit(
        f"Post '{post.get('id')}' has no segments, local video, or GitHub release_asset configured."
    )


def load_youtube_credentials(slug):
    env_client_id = os.environ.get("YOUTUBE_CLIENT_ID")
    env_client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET")
    env_refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN")
    if env_client_id and env_client_secret and env_refresh_token:
        return {
            "client_id": env_client_id,
            "client_secret": env_client_secret,
            "refresh_token": env_refresh_token,
        }
    cred_path = youtube_cred_path(slug)
    try:
        if cred_path.is_file():
            return json.loads(cred_path.read_text(encoding="utf-8"))
    except OSError:
        pass
    raise SystemExit(
        "YouTube OAuth credentials not found. Set YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / "
        "YOUTUBE_REFRESH_TOKEN or run: python3 -m engine.publish --app-root . --auth-youtube"
    )


def request_youtube_access_token(creds):
    return request_access_token(creds["client_id"], creds["client_secret"], creds["refresh_token"])


def build_youtube_client(slug):
    creds = load_youtube_credentials(slug)
    return YouTubeClient(
        client_id=creds["client_id"],
        client_secret=creds["client_secret"],
        refresh_token=creds["refresh_token"],
    )


def _with_route_on_screen(pack, post, video_path, temp_dir):
    """The video to upload to YouTube: it says how to get the game the whole time, once the channel has its link."""
    lines = screen_route(_youtube_config(pack).get("linked_handle"), _resolve_post_language(pack, post))
    if not lines:
        return video_path
    from engine.render import stamp_route
    return stamp_route(video_path, lines, Path(temp_dir) / f"{post['id']}-route.mp4")


def _youtube_description(pack, post):
    config = pack.get("config") or {}
    handle = _youtube_config(pack).get("linked_handle")
    description = with_store_pages(
        post["description"], config.get("name") or config.get("slug"), config.get("store_links"), handle
    )
    return with_channel_route(description, handle, _resolve_post_language(pack, post))


def upload_to_youtube(pack, slug, post, video_path, privacy, youtube_client=None, language=None):
    client = youtube_client or build_youtube_client(slug)
    config = pack.get("config") if isinstance(pack.get("config"), dict) else {}
    yt_cfg = _youtube_config(pack)
    category_id = str(
        post.get("youtube_category_id")
        or yt_cfg.get("category_id")
        or config.get("youtube_category_id")
        or "20"
    )
    made_for_kids = _resolve_made_for_kids(pack, post)
    effective_lang = _resolve_post_language(pack, post, explicit_language=language)

    prefix = _id_tag_prefix(pack)
    id_tag = f"{prefix}{post['id']}"
    tags = list(post.get("tags") or [])
    if id_tag not in tags:
        tags.append(id_tag)

    video = client.upload_video(
        video_path=video_path,
        title=post["title"],
        description=_youtube_description(pack, post),
        tags=tags,
        category_id=category_id,
        privacy=privacy,
        made_for_kids=made_for_kids,
        language=effective_lang,
    )
    video_id = video["id"]
    return f"https://youtube.com/shorts/{video_id}", video_id, video


def upload_to_instagram_reels(post, public_video_url):
    ig_user_id = os.environ.get("IG_USER_ID")
    ig_token = os.environ.get("IG_ACCESS_TOKEN")
    if not ig_user_id or not ig_token:
        raise SystemExit("Set IG_USER_ID and IG_ACCESS_TOKEN for Instagram Reels publishing")
    if not public_video_url:
        raise SystemExit("Set --public-video-url, IG_PUBLIC_VIDEO_URL, or config.public_video_url for Instagram Reels")
    caption = f"{post['title'].replace(' #Shorts', '')}\n\n{post['description']}"[:2200]
    create_body = urllib.parse.urlencode({
        "media_type": "REELS",
        "video_url": public_video_url,
        "caption": caption,
        "share_to_feed": "true",
        "access_token": ig_token,
    }).encode("utf-8")
    create_req = urllib.request.Request(
        f"https://graph.facebook.com/v21.0/{ig_user_id}/media",
        data=create_body,
        method="POST",
    )
    with urllib.request.urlopen(create_req, timeout=60) as resp:
        creation_id = json.loads(resp.read().decode("utf-8"))["id"]

    for _ in range(30):
        status_url = f"https://graph.facebook.com/v21.0/{creation_id}?fields=status_code&access_token={urllib.parse.quote(ig_token)}"
        with urllib.request.urlopen(status_url, timeout=30) as sresp:
            code = json.loads(sresp.read().decode("utf-8")).get("status_code")
        if code == "FINISHED":
            break
        if code == "ERROR":
            raise SystemExit(f"Instagram Reels container processing failed for {creation_id}")
        time.sleep(5)

    pub_body = urllib.parse.urlencode({
        "creation_id": creation_id,
        "access_token": ig_token,
    }).encode("utf-8")
    pub_req = urllib.request.Request(
        f"https://graph.facebook.com/v21.0/{ig_user_id}/media_publish",
        data=pub_body,
        method="POST",
    )
    with urllib.request.urlopen(pub_req, timeout=60) as presp:
        media_id = json.loads(presp.read().decode("utf-8"))["id"]
    return f"https://www.instagram.com/reel/{media_id}/", media_id


def _format_tiktok_title(pack, post):
    config = pack.get("config") if isinstance(pack.get("config"), dict) else {}
    tt_cfg = config.get("tiktok") if isinstance(config.get("tiktok"), dict) else {}
    replacement_tag = str(tt_cfg.get("hashtag") or "").strip()
    if replacement_tag and not replacement_tag.startswith("#"):
        replacement_tag = "#" + replacement_tag
    raw = str(post.get("title") or "")
    cleaned = re.sub(r"\s*#shorts\b", f" {replacement_tag}" if replacement_tag else "", raw, flags=re.IGNORECASE).strip()
    return cleaned[:150]


def upload_to_tiktok(pack, post, video_path):
    token = os.environ.get("TIKTOK_ACCESS_TOKEN")
    if not token:
        raise SystemExit("Set TIKTOK_ACCESS_TOKEN for TikTok publishing")
    video_bytes = video_path.read_bytes()
    size = len(video_bytes)
    init_payload = json.dumps({
        "post_info": {
            "title": _format_tiktok_title(pack, post),
            "privacy_level": "PUBLIC_TO_EVERYONE",
            "disable_duet": False,
            "disable_comment": False,
            "disable_stitch": False,
        },
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": size,
            "chunk_size": size,
            "total_chunk_count": 1,
        },
    }).encode("utf-8")
    init_req = urllib.request.Request(
        "https://open.tiktokapis.com/v2/post/publish/video/init/",
        data=init_payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        method="POST",
    )
    with urllib.request.urlopen(init_req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))["data"]
    upload_url = data["upload_url"]
    publish_id = data["publish_id"]

    put_req = urllib.request.Request(
        upload_url,
        data=video_bytes,
        headers={
            "Content-Type": "video/mp4",
            "Content-Length": str(size),
            "Content-Range": f"bytes 0-{size - 1}/{size}",
        },
        method="PUT",
    )
    urllib.request.urlopen(put_req, timeout=300).read()
    return f"tiktok:{publish_id}", publish_id


def _format_bluesky_text(pack, post):
    clean_title = post["title"].replace(" #Shorts", "").strip()
    links = pack.get("config", {}).get("store_links") or {}
    link_lines = []
    if links.get("ios"):
        link_lines.append(f"iOS: {links['ios']}")
    if links.get("android"):
        link_lines.append(f"Android: {links['android']}")
    if not link_lines and links.get("web"):
        link_lines.append(links["web"])

    hashtags = []
    for tag in post.get("tags", []):
        cleaned = re.sub(r"[^A-Za-z0-9]", "", str(tag))
        if cleaned and cleaned.lower() != "shorts":
            ht = f"#{cleaned}"
            if ht not in hashtags:
                hashtags.append(ht)
        if len(hashtags) >= 3:
            break

    parts = [clean_title]
    if link_lines:
        parts.append("\n".join(link_lines))
    if hashtags:
        parts.append(" ".join(hashtags))
    return "\n\n".join(parts)[:300]


def upload_to_bluesky(pack, post, video_path):
    handle = os.environ.get("BSKY_HANDLE")
    password = os.environ.get("BSKY_APP_PASSWORD")
    if not handle or not password:
        raise SystemExit("Set BSKY_HANDLE and BSKY_APP_PASSWORD for Bluesky publishing")
    session_req = urllib.request.Request(
        "https://bsky.social/xrpc/com.atproto.server.createSession",
        data=json.dumps({"identifier": handle, "password": password}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(session_req, timeout=30) as resp:
        session = json.loads(resp.read().decode("utf-8"))
    did = session["did"]
    jwt = session["accessJwt"]

    auth_req = urllib.request.Request(
        "https://bsky.social/xrpc/com.atproto.server.getServiceAuth?aud=did:web:video.bsky.app&lxm=app.bsky.video.uploadVideo",
        headers={"Authorization": f"Bearer {jwt}"},
    )
    with urllib.request.urlopen(auth_req, timeout=30) as resp:
        service_token = json.loads(resp.read().decode("utf-8"))["token"]

    video_bytes = video_path.read_bytes()
    up_url = f"https://video.bsky.app/xrpc/app.bsky.video.uploadVideo?did={urllib.parse.quote(did)}&name={urllib.parse.quote(video_path.name)}"
    up_req = urllib.request.Request(
        up_url,
        data=video_bytes,
        headers={
            "Authorization": f"Bearer {service_token}",
            "Content-Type": "video/mp4",
            "Content-Length": str(len(video_bytes)),
        },
        method="POST",
    )
    with urllib.request.urlopen(up_req, timeout=300) as resp:
        job_id = json.loads(resp.read().decode("utf-8"))["jobId"]

    blob = None
    for _ in range(36):
        st_req = urllib.request.Request(
            f"https://video.bsky.app/xrpc/app.bsky.video.getJobStatus?jobId={urllib.parse.quote(job_id)}",
            headers={"Authorization": f"Bearer {service_token}"},
        )
        with urllib.request.urlopen(st_req, timeout=30) as resp:
            job = json.loads(resp.read().decode("utf-8"))["jobStatus"]
        if job.get("blob"):
            blob = job["blob"]
            break
        if job.get("state") == "JOB_STATE_FAILED":
            raise SystemExit(f"Bluesky video processing failed: {job.get('error')}")
        time.sleep(5)
    if not blob:
        raise SystemExit("Bluesky video processing timed out")

    record = {
        "$type": "app.bsky.feed.post",
        "text": _format_bluesky_text(pack, post),
        "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "embed": {
            "$type": "app.bsky.embed.video",
            "video": blob,
            "aspectRatio": {"width": 1080, "height": 1920},
        },
    }
    post_req = urllib.request.Request(
        "https://bsky.social/xrpc/com.atproto.repo.createRecord",
        data=json.dumps({"repo": did, "collection": "app.bsky.feed.post", "record": record}).encode("utf-8"),
        headers={"Authorization": f"Bearer {jwt}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(post_req, timeout=30) as resp:
        uri = json.loads(resp.read().decode("utf-8"))["uri"]
    rkey = uri.rsplit("/", 1)[-1]
    return f"https://bsky.app/profile/{handle}/post/{rkey}", uri


def send_to_webhook(pack, post, video_path, webhook_url, youtube_url=None):
    payload = json.dumps({
        "slug": pack.get("config", {}).get("slug"),
        "post_id": post["id"],
        "persona": post.get("persona") or post.get("angle"),
        "hook_angle": post.get("hook_angle"),
        "language": post.get("language"),
        "title": post["title"],
        "description": post["description"],
        "tags": post.get("tags", []),
        "video_path": str(video_path),
        "video_bytes": video_path.stat().st_size,
        "youtube_url": youtube_url,
        "published_at": datetime.now(timezone.utc).isoformat(),
    }).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status


def load_client_secrets_file(game_root):
    keys_dir = Path(game_root).resolve() / "keys"
    candidates = [keys_dir / "client_secrets.json"]
    try:
        if keys_dir.is_dir():
            candidates.extend(sorted(keys_dir.glob("client_secret*.json")))
        for path in candidates:
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8"))
                section = raw.get("installed") or raw.get("web") or raw
                if section.get("client_id") and section.get("client_secret"):
                    return section["client_id"], section["client_secret"], path
    except OSError:
        return None, None, None
    return None, None, None


def request_youtube_grant(client_id, client_secret, auth_code, redirect_uri):
    """Trade a sign-in code for a lasting refresh token and a client that acts as the chosen channel."""
    body = urllib.parse.urlencode({
        "code": auth_code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode("utf-8")
    req = urllib.request.Request(
        YOUTUBE_TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        token_data = json.loads(resp.read().decode("utf-8"))
    if "refresh_token" not in token_data:
        raise SystemExit("OAuth response did not include refresh_token; re-run with prompt=consent.")
    return token_data["refresh_token"], YouTubeClient(access_token=token_data.get("access_token"))


def save_youtube_creds(slug, client_id, client_secret, refresh_token, channel_id):
    cred_path = youtube_cred_path(slug)
    save_json(cred_path, {
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "channel_id": channel_id,
    })
    try:
        os.chmod(cred_path, 0o600)
    except OSError as error:
        print(f"::warning::Could not restrict access to {cred_path}: {error}", flush=True)
    return cred_path


def youtube_consent_url(client_id, redirect_uri, **extra):
    params = urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": YOUTUBE_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        **extra,
    })
    return f"https://accounts.google.com/o/oauth2/v2/auth?{params}"


def exchange_youtube_auth_code(slug, client_id, client_secret, auth_code, redirect_uri, expected_channel_id=None):
    refresh_token, client = request_youtube_grant(client_id, client_secret, auth_code, redirect_uri)
    channel_info = client.get_channel()
    if expected_channel_id and channel_info["id"] != expected_channel_id:
        raise SystemExit(
            f"Signed-in YouTube channel '{channel_info['id']}' does not match expected '{expected_channel_id}'. "
            "Credentials were NOT saved."
        )

    cred_path = save_youtube_creds(slug, client_id, client_secret, refresh_token, channel_info["id"])
    print(f"Saved YouTube OAuth refresh token to {cred_path}", flush=True)
    print(f"Verified YouTube Channel ID: {channel_info['id']}", flush=True)
    print(f"Set repository secret YOUTUBE_CHANNEL_ID={channel_info['id']}", flush=True)


def run_youtube_oauth_setup(pack, client_id=None, client_secret=None, auth_code=None, loopback_port=8765, expected_channel_id=None):
    slug = pack["config"].get("slug") or pack["root"].name
    game_name = pack["config"].get("name") or slug
    if not client_id or not client_secret:
        file_id, file_secret, _ = load_client_secrets_file(pack["root"])
        client_id = client_id or file_id
        client_secret = client_secret or file_secret
    if not client_id or not client_secret:
        raise SystemExit("No OAuth client JSON found in keys/ and no --client-id/--client-secret supplied.")

    if auth_code:
        exchange_youtube_auth_code(
            slug, client_id, client_secret, auth_code, f"http://127.0.0.1:{loopback_port}",
            expected_channel_id=expected_channel_id,
        )
        return

    received = {"code": None, "error": None}

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            received["code"] = (query.get("code") or [None])[0]
            received["error"] = (query.get("error") or [None])[0]
            body = (
                f"<html><body style='font-family:system-ui;padding:40px'>"
                f"<h2>{game_name} YouTube Publishing Connected</h2>"
                f"<p>You can close this tab and return to the terminal.</p>"
                f"</body></html>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = http.server.HTTPServer(("127.0.0.1", loopback_port), CallbackHandler)
    actual_port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{actual_port}"
    consent_url = youtube_consent_url(client_id, redirect_uri)
    print(f"AUTH_URL={consent_url}", flush=True)
    server.timeout = 300
    while received["code"] is None and received["error"] is None:
        server.handle_request()
    server.server_close()

    if received["error"] or not received["code"]:
        raise SystemExit(f"YouTube OAuth failed: {received['error'] or 'no authorization code received'}")
    exchange_youtube_auth_code(
        slug, client_id, client_secret, received["code"], redirect_uri,
        expected_channel_id=expected_channel_id,
    )


def record_history(pack, post, target, result_url, video_id, cycle, privacy="public", now=None):
    history = pack["history"]
    resolved_vid = video_id
    if target == "youtube" and not resolved_vid:
        resolved_vid = extract_youtube_video_id(result_url)
    published_at = (now or datetime.now(timezone.utc)).isoformat()
    history.append({
        "post_id": post["id"],
        "persona": post.get("persona") or post.get("angle"),
        "hook_angle": post.get("hook_angle"),
        "language": post.get("language"),
        "cycle": cycle,
        "target": target,
        "privacy": privacy,
        "url": result_url,
        "video_id": resolved_vid,
        "published_at": published_at,
    })
    save_json(pack["paths"]["history"], history)
    return published_at


def configured_channels(slug, webhook_url):
    channels = []
    if bool(os.environ.get("YOUTUBE_REFRESH_TOKEN")) or has_local_youtube_creds(slug):
        channels.append("youtube")
    if os.environ.get("BSKY_HANDLE") and os.environ.get("BSKY_APP_PASSWORD"):
        channels.append("bluesky")
    if os.environ.get("TIKTOK_ACCESS_TOKEN"):
        channels.append("tiktok")
    if os.environ.get("IG_USER_ID") and os.environ.get("IG_ACCESS_TOKEN"):
        channels.append("instagram")
    if webhook_url:
        channels.append("webhook")
    return channels


def daily_cap_for(cadence, target, pace_state=None):
    if target == "youtube" and isinstance(pace_state, dict) and pace_state.get("rate") is not None:
        return int(pace_state["rate"])
    key = f"max_daily_{target}"
    if key in cadence and cadence[key] is not None:
        return int(cadence[key])
    if target == "youtube":
        return DEFAULT_MAX_DAILY_YOUTUBE
    return None


def parse_non_negative_int(value):
    parsed = int(float(value))
    if parsed < 0:
        raise argparse.ArgumentTypeError("value must be >= 0")
    return parsed


def _report(text):
    print(text, flush=True)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write(text + "\n\n")
        except OSError:
            pass


def _update_fleet(fleet_state, fleet_cfg, slug, channel_id, status, rate=None, paused=None, incident=None, trigger_fleet_pause=False, fleet_runner=subprocess.run, now=None):
    if not fleet_cfg or not fleet_cfg.get("enabled"):
        return fleet_state
    updated = report_channel_status(
        fleet_state,
        slug=slug,
        channel_id=channel_id,
        status=status,
        rate=rate,
        paused=paused,
        incident=incident,
        trigger_fleet_pause=trigger_fleet_pause,
        now=now,
    )
    save_fleet_state(updated, fleet_cfg, runner=fleet_runner, now=now)
    return updated


def execute_publish(
    pack,
    *,
    target="auto",
    post_id=None,
    slot=None,
    language=None,
    privacy="public",
    jitter_max_seconds=0,
    webhook_url=None,
    public_video_url=None,
    dry_run=False,
    check_only=False,
    resume=False,
    expected_channel_id=None,
    fleet_local_path=None,
    youtube_client=None,
    release_downloader=download_release_asset,
    fleet_runner=subprocess.run,
    sleep_fn=time.sleep,
    now=None,
):
    now_dt = now or datetime.now(timezone.utc)
    config = pack["config"]
    slug = config.get("slug") or pack["root"].name
    queue = pack["queue"]
    history = pack["history"]
    metrics = pack.get("metrics") or {}
    cadence = config.get("cadence") or queue.get("cadence") or {}
    pace_cfg = resolve_pace_config(config)
    learning_cfg = resolve_learning_config(config)
    id_prefix = _id_tag_prefix(pack)
    fleet_cfg = resolve_fleet_config(config, local_path=fleet_local_path)
    fleet_state = load_fleet_state(fleet_cfg, runner=fleet_runner) if fleet_cfg.get("enabled") else None

    effective_language = language
    if slot and pace_cfg.get("slots"):
        slot_info = resolve_slot(pace_cfg, slot)
        if not effective_language and slot_info.get("language"):
            effective_language = slot_info["language"]

    active = configured_channels(slug, webhook_url)
    if youtube_client is not None and "youtube" not in active:
        active.insert(0, "youtube")
    targets = active if target in ("auto", "all") else [target]
    if not targets and not check_only:
        raise SystemExit("No publishing channels configured.")

    uses_youtube = ("youtube" in targets) or check_only
    pace_state = normalize_pace_state(
        pack.get("pace"),
        pace_cfg,
        id_tag_prefix=id_prefix,
        history=history,
        now=now_dt,
    )

    channel_id = resolve_expected_channel_id(pack, cli_channel_id=expected_channel_id)
    effective_history = list(history)
    yt_client = youtube_client

    # Fleet safety gate before doing any live publish
    if fleet_state is not None and not dry_run and not check_only:
        fleet_check = check_fleet_health(fleet_state, slug, on_peer_incident=fleet_cfg["on_peer_incident"])
        for warning in fleet_check["warnings"]:
            _report(f"::warning::{warning}")
        if fleet_check["blocked"]:
            reason = "; ".join(fleet_check["blocking_reasons"])
            _report(f"::error::Fleet safety gate blocked publishing for '{slug}': {reason}")
            raise SystemExit(f"Fleet safety gate blocked publishing: {reason}")

    # YouTube pre-flight: pause check, channel verification, violation check, reach drop, adaptive pace, history reconciliation
    if uses_youtube and not dry_run:
        if pace_state.get("paused") and not resume:
            _report(
                f"::warning::Posting is paused for '{slug}': {pace_state['paused']}. "
                "Run with --resume after resolving the issue."
            )
            return {"status": "paused", "reason": pace_state["paused"], "slug": slug}

        try:
            yt_client = yt_client or build_youtube_client(slug)
            if _require_channel_id(pack) or channel_id:
                ch_info = yt_client.verify_channel(channel_id)
            else:
                ch_info = yt_client.get_channel()
            verified_channel_id = ch_info["id"]
            long_uploads = ch_info.get("long_uploads_status")

            known_ids = [p["video_id"] for p in pace_state.get("posts", []) if p.get("video_id")]
            for entry in history:
                if isinstance(entry, dict) and entry.get("target") == "youtube":
                    vid = entry.get("video_id") or extract_youtube_video_id(entry.get("url"))
                    if vid and vid not in known_ids:
                        known_ids.append(vid)

            videos = yt_client.list_uploads(ch_info.get("uploads_playlist_id"), known_video_ids=known_ids)
            pace_state = normalize_pace_state(
                pack.get("pace") if pack.get("pace") else pace_state,
                pace_cfg,
                videos=videos,
                long_uploads=long_uploads,
                id_tag_prefix=id_prefix,
                history=history,
                now=now_dt,
            )
            problems = detect_violations(pace_state, videos, long_uploads, now=now_dt)
            if problems and pace_cfg["confirm_seconds"] > 0:
                sleep_fn(pace_cfg["confirm_seconds"])
                ch_info = yt_client.get_channel()
                long_uploads = ch_info.get("long_uploads_status")
                videos = yt_client.list_uploads(ch_info.get("uploads_playlist_id"), known_video_ids=known_ids)
                again = detect_violations(pace_state, videos, long_uploads, now=now_dt)
                problems = {k: v for k, v in again.items() if k in problems}
        except ChannelMismatchError as exc:
            raise SystemExit(str(exc)) from exc
        except YouTubeError as exc:
            reason = exc.reason or str(exc)
            if reason in STOP_REASONS:
                pace_state = pause_pace(pace_state, reason, now=now_dt)
                save_json(pack["paths"]["pace"], pace_state)
                _update_fleet(
                    fleet_state, fleet_cfg, slug, channel_id,
                    status="suspended", rate=pace_state["rate"], paused=reason,
                    incident={"at": now_dt.isoformat(), "severity": "critical", "reason": reason},
                    trigger_fleet_pause=True, fleet_runner=fleet_runner, now=now_dt,
                )
                raise SystemExit(f"YouTube refused channel '{slug}' ({reason}). Posting is paused.") from exc
            raise SystemExit(f"YouTube API pre-flight check failed: {reason}") from exc

        if resume:
            pace_state = resume_pace(pace_state, problems, long_uploads, pace_cfg, now=now_dt)
            save_json(pack["paths"]["pace"], pace_state)
            fleet_state = _update_fleet(
                fleet_state, fleet_cfg, slug, verified_channel_id,
                status="healthy", rate=pace_state["rate"], paused=None,
                fleet_runner=fleet_runner, now=now_dt,
            )
        elif problems:
            pace_state = step_back(pace_state, problems, pace_cfg, now=now_dt)
            save_json(pack["paths"]["pace"], pace_state)
            note = pace_state["events"][-1]["problem"]
            is_critical = bool(pace_state.get("paused")) or ("channel" in problems)
            _update_fleet(
                fleet_state, fleet_cfg, slug, verified_channel_id,
                status="paused" if pace_state.get("paused") else "degraded",
                rate=pace_state["rate"],
                paused=pace_state.get("paused"),
                incident={"at": now_dt.isoformat(), "severity": "critical" if is_critical else "warning", "reason": note},
                trigger_fleet_pause=("channel" in problems),
                fleet_runner=fleet_runner,
                now=now_dt,
            )
            outcome = "Posting is paused." if pace_state.get("paused") else f"Stepped back to {pace_state['rate']}/day."
            raise SystemExit(f"Violation detected on '{slug}': {note}. {outcome}")
        elif detect_reach_drop(pace_state, videos, pace_cfg, id_tag_prefix=id_prefix, now=now_dt):
            pace_state = step_back(
                pace_state,
                {"reach": "fell sharply compared with the slower pace"},
                pace_cfg,
                now=now_dt,
            )
            save_json(pack["paths"]["pace"], pace_state)
            note = pace_state["events"][-1]["problem"]
            _update_fleet(
                fleet_state, fleet_cfg, slug, verified_channel_id,
                status="paused" if pace_state.get("paused") else "degraded",
                rate=pace_state["rate"],
                paused=pace_state.get("paused"),
                incident={"at": now_dt.isoformat(), "severity": "warning", "reason": note},
                trigger_fleet_pause=False,
                fleet_runner=fleet_runner,
                now=now_dt,
            )
            outcome = "Posting is paused." if pace_state.get("paused") else f"Stepped back to {pace_state['rate']}/day."
            raise SystemExit(f"Reach drop detected on '{slug}': {note}. {outcome}")

        if long_uploads != pace_state.get("long_uploads"):
            pace_state = dict(pace_state, long_uploads=long_uploads)
            save_json(pack["paths"]["pace"], pace_state)

        # Reconcile YouTube's own upload list so lost commits can never cause duplicate uploads
        effective_history = reconcile_posted_history(queue, history, channel_videos=videos, id_tag_prefix=id_prefix)
        retention_map = fetch_retention_safe(
            yt_client, [v.get("id") for v in videos if isinstance(v, dict) and v.get("id")]
        )
        metrics = build_metrics_from_videos(
            pack,
            videos,
            id_tag_prefix=id_prefix,
            now=now_dt,
            settling_days=pace_cfg["settling_days"],
            retention_by_video=retention_map,
        )
        save_json(pack["paths"]["metrics"], metrics)
        _, learning_state = update_learning_artifacts(pack, metrics, now=now_dt)

        remaining_map = count_remaining_stock(queue, effective_history)
        tagged_items = extract_tagged_posts(videos, id_tag_prefix=id_prefix)
        hold = footage_hold(queue, effective_history, config, pace_cfg)
        if hold:
            advanced_state, pace_note = pace_state, footage_hold_note(hold, pace_cfg)
        else:
            advanced_state, pace_note = advance_pace(
                pace_state, tagged_items, remaining_map, pace_cfg, now=now_dt
            )
        if advanced_state != pace_state:
            pace_state = advanced_state
            save_json(pack["paths"]["pace"], pace_state)
        elif not pack["paths"]["pace"].is_file():
            save_json(pack["paths"]["pace"], pace_state)

        _report(f"Pace ({slug}): {pace_state['rate']}/day. {pace_note}")
        summary_md = format_audience_summary(
            queue, effective_history, metrics, now=now_dt, settling_days=pace_cfg["settling_days"]
        )

        if check_only:
            _report(summary_md)
            if fleet_state is not None:
                fleet_check = check_fleet_health(fleet_state, slug, on_peer_incident=fleet_cfg["on_peer_incident"])
                for warning in fleet_check["warnings"] + fleet_check["blocking_reasons"]:
                    _report(f"::warning::{warning}")
                _update_fleet(
                    fleet_state, fleet_cfg, slug, verified_channel_id,
                    status="healthy", rate=pace_state["rate"], paused=None,
                    fleet_runner=fleet_runner, now=now_dt,
                )
            return {"status": "checked", "slug": slug, "rate": pace_state["rate"], "note": pace_note}

        if slot and pace_cfg["enabled"] and pace_cfg.get("slots") and not is_slot_due(pace_state, pace_cfg, slot):
            _report(f"Slot '{slot}' is not active at current pace ({pace_state['rate']}/day).")
            return {"status": "slot_skipped", "slug": slug, "slot": slot, "rate": pace_state["rate"]}

    requested_id = post_id.strip() if isinstance(post_id, str) and post_id.strip() else None
    learning_state = pack.get("learning") if isinstance(pack.get("learning"), dict) and pack["learning"].get("arms") else rebuild_learning_state(
        pack, pack.get("observations"), learning_cfg, now=now_dt
    )
    decision_record = None
    if learning_cfg["policy"] in ("thompson", "random"):
        post, cycle, decision_record = select_post_with_learning(
            queue,
            effective_history,
            learning_state,
            learning_cfg,
            requested_id=requested_id,
            language=effective_language,
            repeat_policy=pace_cfg["repeat_policy"],
            max_cycles=pace_cfg["max_cycles"],
            now=now_dt,
        )
    else:
        post, cycle = select_next_post(
            queue,
            effective_history,
            metrics=metrics,
            requested_id=requested_id,
            language=effective_language,
            repeat_policy=pace_cfg["repeat_policy"],
            max_cycles=pace_cfg["max_cycles"],
            now=now_dt,
            settling_days=pace_cfg["settling_days"],
        )
        if post is not None:
            chosen_arm = arm_id_for_post(post, learning_cfg["effective_granularity"])
            decision_record = {
                "decided_at": now_dt.isoformat(),
                "policy": "legacy",
                "policy_version": learning_cfg["policy_version"],
                "configured_objective": learning_cfg["objective"],
                "active_objective": learning_state.get("active_objective"),
                "using_proxy": learning_state.get("using_proxy", True),
                "model_type": learning_state.get("model_type"),
                "arm_granularity": learning_cfg["effective_granularity"],
                "language": effective_language,
                "chosen_arm": chosen_arm,
                "chosen_post_id": post["id"],
                "reason": "legacy_selector",
            }
    if post is None:
        lang_desc = f" for language '{effective_language}'" if effective_language else ""
        msg = (
            f"All eligible posts{lang_desc} have already been published "
            f"(repeat_policy={pace_cfg['repeat_policy']}). Add new posts to queue.json."
        )
        if dry_run:
            return {"dry_run": True, "slug": slug, "exhausted": True, "message": msg}
        raise SystemExit(msg)

    if jitter_max_seconds > 0 and not dry_run:
        delay = random.randint(0, jitter_max_seconds)
        if delay > 0:
            _report(f"Applying anti-spam cadence jitter: sleeping {delay}s")
            sleep_fn(delay)

    resolved_public_video_url = public_video_url or config.get("public_video_url")

    with tempfile.TemporaryDirectory(prefix=f"{slug}-organic-") as temp_dir:
        video_path, generated = prepare_video(
            pack, post, cycle, temp_dir, release_downloader=release_downloader
        )

        if dry_run:
            return {
                "dry_run": True,
                "slug": slug,
                "targets": targets,
                "post_id": post["id"],
                "persona": post.get("persona") or post.get("angle"),
                "language": _resolve_post_language(pack, post, explicit_language=effective_language),
                "cycle": cycle,
                "score_multiplier": score_post(post, metrics, now=now_dt, settling_days=pace_cfg["settling_days"]),
                "title": post["title"],
                "generated_on_the_fly": generated,
                "video_mb": round(video_path.stat().st_size / (1024 * 1024), 2),
            }

        results = {}
        channel_errors = []
        youtube_url = None

        if "youtube" in targets:
            max_daily_yt = daily_cap_for(cadence, "youtube", pace_state=pace_state)
            yt_today = count_posts_today(effective_history, "youtube", now=now_dt)
            if max_daily_yt is not None and yt_today >= max_daily_yt:
                _report(f"Skipping YouTube: reached daily safety cap ({yt_today}/{max_daily_yt} UTC)")
            else:
                try:
                    youtube_url, video_id, yt_video = upload_to_youtube(
                        pack, slug, post, _with_route_on_screen(pack, post, video_path, temp_dir), privacy,
                        youtube_client=yt_client,
                        language=effective_language,
                    )
                except YouTubeError as exc:
                    reason = exc.reason or str(exc)
                    if reason in LIMIT_REASONS:
                        pace_state = step_back(
                            pace_state, {"upload": f"was refused: {reason}"}, pace_cfg, now=now_dt
                        )
                        save_json(pack["paths"]["pace"], pace_state)
                        _update_fleet(
                            fleet_state, fleet_cfg, slug, verified_channel_id,
                            status="paused" if pace_state.get("paused") else "degraded",
                            rate=pace_state["rate"],
                            paused=pace_state.get("paused"),
                            incident={"at": now_dt.isoformat(), "severity": "warning", "reason": reason},
                            fleet_runner=fleet_runner, now=now_dt,
                        )
                        raise SystemExit(f"YouTube upload limit reached ({reason}). Pace updated.") from exc
                    if reason in STOP_REASONS:
                        pace_state = pause_pace(pace_state, reason, now=now_dt)
                        save_json(pack["paths"]["pace"], pace_state)
                        _update_fleet(
                            fleet_state, fleet_cfg, slug, verified_channel_id,
                            status="suspended", rate=pace_state["rate"], paused=reason,
                            incident={"at": now_dt.isoformat(), "severity": "critical", "reason": reason},
                            trigger_fleet_pause=True, fleet_runner=fleet_runner, now=now_dt,
                        )
                        raise SystemExit(f"YouTube refused channel '{slug}' ({reason}). Posting is paused.") from exc
                    raise SystemExit(f"YouTube upload failed: {reason}") from exc

                # Immediately persist to history.json, pace.json, and decisions.json BEFORE running secondary channels
                pub_at = record_history(pack, post, "youtube", youtube_url, video_id, cycle, privacy=privacy, now=now_dt)
                pace_state = record_pace_post(
                    pace_state, video_id, post_id=post["id"], expected_privacy=privacy, published_at=pub_at
                )
                save_json(pack["paths"]["pace"], pace_state)
                if decision_record is not None:
                    decision_record = dict(decision_record, video_id=video_id, publication_id=f"yt:{video_id}")
                    append_decision(pack, decision_record)
                results["youtube"] = youtube_url
                _report(f"Published YouTube Short: {youtube_url}")

                # Check if YouTube immediately hid a public upload
                returned_privacy = (yt_video.get("status") or {}).get("privacyStatus")
                if privacy == "public" and returned_privacy and returned_privacy != "public":
                    pace_state = step_back(
                        pace_state, {video_id: "is hidden from the public"}, pace_cfg, now=now_dt
                    )
                    save_json(pack["paths"]["pace"], pace_state)
                    _update_fleet(
                        fleet_state, fleet_cfg, slug, verified_channel_id,
                        status="paused" if pace_state.get("paused") else "degraded",
                        rate=pace_state["rate"],
                        paused=pace_state.get("paused"),
                        incident={"at": now_dt.isoformat(), "severity": "critical" if pace_state.get("paused") else "warning", "reason": f"{video_id} hidden on upload"},
                        fleet_runner=fleet_runner, now=now_dt,
                    )
                    raise SystemExit(
                        f"YouTube immediately hid uploaded video {video_id} (privacyStatus={returned_privacy})."
                    )

                _update_fleet(
                    fleet_state, fleet_cfg, slug, verified_channel_id,
                    status="healthy", rate=pace_state["rate"], paused=None,
                    fleet_runner=fleet_runner, now=now_dt,
                )

                # Low-stock warning
                if pace_cfg["repeat_policy"] == "never":
                    effective_after = reconcile_posted_history(queue, pack["history"], id_tag_prefix=id_prefix)
                    left_after = count_remaining_stock(queue, effective_after, language=effective_language)
                    if isinstance(left_after, dict):
                        left_after = sum(left_after.values())
                    if left_after <= pace_cfg["low_stock_warning"]:
                        lang_note = f" {effective_language}" if effective_language else ""
                        _report(f"::warning::Only {left_after}{lang_note} clips left in queue. Add a new batch.")

        # Secondary channels run with isolated error handling so YouTube history/pace is never lost
        if "bluesky" in targets:
            bsky_cap = daily_cap_for(cadence, "bluesky")
            bsky_today = count_posts_today(history, "bluesky", now=now_dt)
            if bsky_cap is not None and bsky_today >= bsky_cap:
                _report(f"Skipping Bluesky: reached daily safety cap ({bsky_today}/{bsky_cap} UTC)")
            else:
                try:
                    bsky_url, bsky_uri = upload_to_bluesky(pack, post, video_path)
                    record_history(pack, post, "bluesky", bsky_url, bsky_uri, cycle, now=now_dt)
                    results["bluesky"] = bsky_url
                    _report(f"Published Bluesky video: {bsky_url}")
                except (Exception, SystemExit) as exc:
                    channel_errors.append(f"bluesky: {exc}")

        if "tiktok" in targets:
            tt_cap = daily_cap_for(cadence, "tiktok")
            tt_today = count_posts_today(history, "tiktok", now=now_dt)
            if tt_cap is not None and tt_today >= tt_cap:
                _report(f"Skipping TikTok: reached daily safety cap ({tt_today}/{tt_cap} UTC)")
            else:
                try:
                    tt_url, publish_id = upload_to_tiktok(pack, post, video_path)
                    record_history(pack, post, "tiktok", tt_url, publish_id, cycle, now=now_dt)
                    results["tiktok"] = tt_url
                    _report(f"Published TikTok video: {tt_url}")
                except (Exception, SystemExit) as exc:
                    channel_errors.append(f"tiktok: {exc}")

        if "instagram" in targets:
            ig_cap = daily_cap_for(cadence, "instagram")
            ig_today = count_posts_today(history, "instagram", now=now_dt)
            if ig_cap is not None and ig_today >= ig_cap:
                _report(f"Skipping Instagram: reached daily safety cap ({ig_today}/{ig_cap} UTC)")
            else:
                try:
                    ig_url, media_id = upload_to_instagram_reels(post, resolved_public_video_url)
                    record_history(pack, post, "instagram", ig_url, media_id, cycle, now=now_dt)
                    results["instagram"] = ig_url
                    _report(f"Published Instagram Reel: {ig_url}")
                except (Exception, SystemExit) as exc:
                    channel_errors.append(f"instagram: {exc}")

        if "webhook" in targets and webhook_url:
            wh_cap = daily_cap_for(cadence, "webhook")
            wh_today = count_posts_today(history, "webhook", now=now_dt)
            if wh_cap is not None and wh_today >= wh_cap:
                _report(f"Skipping Webhook: reached daily safety cap ({wh_today}/{wh_cap} UTC)")
            else:
                try:
                    status = send_to_webhook(pack, post, video_path, webhook_url, youtube_url)
                    record_history(pack, post, "webhook", f"http-{status}", None, cycle, now=now_dt)
                    results["webhook"] = f"http-{status}"
                    _report(f"Dispatched webhook payload (HTTP {status})")
                except (Exception, SystemExit) as exc:
                    channel_errors.append(f"webhook: {exc}")

        if channel_errors:
            raise SystemExit(
                "One or more secondary channels failed (successful uploads were already recorded): "
                + "; ".join(channel_errors)
            )

        return {"status": "published", "slug": slug, "post_id": post["id"], "results": results}


def publish_batch(load_pack, count, spacing_seconds, *, language=None, jitter_max_seconds=0, sleep_fn=time.sleep, **options):
    """Publish up to `count` posts, reloading saved state before each one. Stops at the first run that posts nothing."""
    if options.get("post_id") or options.get("dry_run"):
        count = min(count, 1)  # Neither moves on to a new post, so a second pass would repeat the first.
    outcomes = []
    for index in range(count):
        if index:
            options["resume"] = False
            _report(f"Next post in {spacing_seconds}s ({index + 1} of {count}).")
            sleep_fn(spacing_seconds)
        pack = load_pack()
        spread = resolve_pace_config(pack["config"])["spread"]
        chosen = language
        if not chosen and spread and not options.get("slot") and not options.get("post_id"):
            chosen = pick_language(pack["queue"], pack["history"], options.get("now") or datetime.now(timezone.utc))
        outcome = execute_publish(
            pack,
            language=chosen,
            jitter_max_seconds=0 if index else jitter_max_seconds,
            sleep_fn=sleep_fn,
            **options,
        )
        outcomes.append(outcome)
        if outcome.get("status") != "published" or not outcome.get("results"):
            break
    return outcomes


def main():
    parser = argparse.ArgumentParser(description="Automated multi-platform organic distribution runner")
    parser.add_argument("--registry", help="Path to centralized apps.json registry")
    parser.add_argument("--app", help="Registered app slug inside --registry (e.g. tread-shred, neon-connect)")
    parser.add_argument("--media-root", help="Optional override directory containing checked-out app media assets")
    parser.add_argument("--resolve-matrix", action="store_true", help="Print GitHub Actions matrix JSON for matching apps")
    parser.add_argument("--utc-hour", type=int, help="UTC hour (0-23) for hourly hub dispatcher matrix resolution")
    parser.add_argument("--views-older-than", type=parse_non_negative_int, metavar="MINUTES",
                        help="With --resolve-matrix, only apps whose YouTube counts are at least this old")
    parser.add_argument("--catch-up", action="store_true", help="Include overdue active slots from earlier today UTC with --resolve-matrix --utc-hour")
    parser.add_argument("--offline", action="store_true", help="Do not fetch remote release queue manifests")
    parser.add_argument("--app-root", "--game-root", dest="app_root", default=".")
    parser.add_argument("--marketing-dir", default="marketing")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--lint", action="store_true")
    parser.add_argument("--check", action="store_true", help="Inspect channel, violations, pace, and fleet without posting")
    parser.add_argument("--resume", action="store_true", help="Clear paused state and restart at lowest pace")
    parser.add_argument("--sync-metrics", action="store_true")
    parser.add_argument("--sync-descriptions", action="store_true", help="Update existing live YouTube video descriptions to match queue.json")
    parser.add_argument("--fleet-status", action="store_true", help="Show cross-channel fleet health")
    parser.add_argument("--fleet-clear", action="store_true", help="Clear fleet pause for this app")
    parser.add_argument("--fleet-clear-all", action="store_true", help="Clear fleet-wide pause across all apps")
    parser.add_argument("--fleet-state", help="Local path override for fleet-status.json")
    parser.add_argument("--slot", help="Schedule slot cron or name from config.cadence.slots")
    parser.add_argument("--language", help="Filter queue posts by language code (e.g. en, ja)")
    parser.add_argument("--target", choices=["auto", "youtube", "bluesky", "tiktok", "instagram", "webhook", "all"], default="auto")
    parser.add_argument("--post-id")
    parser.add_argument("--privacy", choices=["public", "unlisted", "private"], default="public")
    parser.add_argument("--jitter-max-seconds", type=parse_non_negative_int, default=0)
    parser.add_argument("--count", type=parse_non_negative_int, default=1, help="Posts to publish in this run")
    parser.add_argument("--spacing-seconds", type=parse_non_negative_int, default=180, help="Wait between posts in a run")
    parser.add_argument("--webhook-url", default=os.environ.get("ORGANIC_WEBHOOK_URL"))
    parser.add_argument("--public-video-url", default=os.environ.get("IG_PUBLIC_VIDEO_URL"))
    parser.add_argument("--channel-id", help="Expected YouTube channel ID override")
    parser.add_argument("--auth-youtube", action="store_true")
    parser.add_argument("--client-id")
    parser.add_argument("--client-secret")
    parser.add_argument("--auth-code")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    registry_path = args.registry
    if not registry_path and args.app:
        default_reg = Path(DEFAULT_REGISTRY_FILE)
        if default_reg.is_file():
            registry_path = str(default_reg)
        else:
            repo_reg = Path(__file__).resolve().parent.parent / DEFAULT_REGISTRY_FILE
            if repo_reg.is_file():
                registry_path = str(repo_reg)

    if args.resolve_matrix:
        reg_file = registry_path or str(Path(__file__).resolve().parent.parent / DEFAULT_REGISTRY_FILE)
        matrix = resolve_matrix_for_schedule(
            reg_file,
            cron_expr=args.slot,
            app_slug=args.app,
            utc_hour=args.utc_hour,
            catch_up=args.catch_up,
            views_older_than=args.views_older_than,
        )
        print(json.dumps({"include": matrix}))
        return

    if args.lint:
        if registry_path:
            if args.app:
                pack = load_registered_pack(
                    registry_path,
                    args.app,
                    media_root_override=args.media_root,
                    fetch_remote_queue=not args.offline,
                    include_bot_posts=True,
                )
                check_media = bool(args.media_root) or (
                    pack["root"] != pack["registry_dir"] or not pack["config"].get("source_repo")
                )
                errors = lint_pack(pack, check_media=check_media)
                print(json.dumps({
                    "registry": str(Path(registry_path).resolve()),
                    "app": args.app,
                    "ok": len(errors) == 0,
                    "error_count": len(errors),
                    "errors": errors,
                }, indent=2))
                if errors:
                    sys.exit(1)
                return
            per_app, all_errors = lint_registry(
                registry_path,
                check_media=bool(args.media_root),
                fetch_remote_queue=not args.offline,
            )
            print(json.dumps({
                "registry": str(Path(registry_path).resolve()),
                "ok": len(all_errors) == 0,
                "error_count": len(all_errors),
                "apps": {slug: {"ok": len(errs) == 0, "errors": errs} for slug, errs in per_app.items()},
                "errors": all_errors,
            }, indent=2))
            if all_errors:
                sys.exit(1)
            return

        errors = lint_app_pack(args.app_root, marketing_dir=args.marketing_dir)
        print(json.dumps({
            "app_root": str(Path(args.app_root).resolve()),
            "marketing_dir": args.marketing_dir,
            "ok": len(errors) == 0,
            "error_count": len(errors),
            "errors": errors,
        }, indent=2))
        if errors:
            sys.exit(1)
        return

    if registry_path:
        if not args.app:
            if args.fleet_status or args.fleet_clear_all:
                from engine.registry import load_registry
                reg = load_registry(registry_path)
                fleet_cfg = resolve_fleet_config({"fleet": reg.get("fleet") or {}}, local_path=args.fleet_state)
                if fleet_cfg.get("local_path") and not Path(fleet_cfg["local_path"]).is_absolute():
                    fleet_cfg["local_path"] = str((reg["dir"] / fleet_cfg["local_path"]).resolve())
                if not fleet_cfg.get("enabled"):
                    raise SystemExit("Fleet coordination is not configured.")
                state = load_fleet_state(fleet_cfg)
                if args.fleet_clear_all:
                    state = clear_fleet_pause(state, clear_all=True)
                    save_fleet_state(state, fleet_cfg)
                print(format_fleet_summary(state))
                return
            raise SystemExit("Pass --app <slug> when using --registry (or --lint / --fleet-status).")
        def load_pack():
            return load_registered_pack(
                registry_path,
                args.app,
                media_root_override=args.media_root,
                fetch_remote_queue=not args.offline,
                include_bot_posts=True,
            )
    else:
        def load_pack():
            return load_app_pack(args.app_root, marketing_dir=args.marketing_dir)
    pack = load_pack()
    config = pack["config"]
    slug = config.get("slug") or pack["root"].name
    pace_cfg = resolve_pace_config(config)

    if args.fleet_status or args.fleet_clear or args.fleet_clear_all:
        fleet_cfg = resolve_fleet_config(config, local_path=args.fleet_state)
        if not fleet_cfg.get("enabled"):
            raise SystemExit("Fleet coordination is not configured. Set config.fleet or --fleet-state.")
        state = load_fleet_state(fleet_cfg)
        if args.fleet_clear or args.fleet_clear_all:
            state = clear_fleet_pause(state, slug=slug, clear_all=args.fleet_clear_all)
            save_fleet_state(state, fleet_cfg)
        print(format_fleet_summary(state))
        return

    if args.auth_youtube:
        expected_ch = resolve_expected_channel_id(pack, cli_channel_id=args.channel_id)
        run_youtube_oauth_setup(
            pack, args.client_id, args.client_secret, args.auth_code, args.port,
            expected_channel_id=expected_ch,
        )
        return

    if args.sync_descriptions:
        client = build_youtube_client(slug)
        expected_ch = resolve_expected_channel_id(pack, cli_channel_id=args.channel_id)
        if _require_channel_id(pack) or expected_ch:
            ch_info = client.verify_channel(expected_ch)
        else:
            ch_info = client.get_channel()
        post_by_id = {
            p["id"]: p for p in (pack["queue"].get("posts") or [])
            if isinstance(p, dict) and p.get("id")
        }
        known_ids = [
            entry.get("video_id") or extract_youtube_video_id(entry.get("url"))
            for entry in pack["history"]
            if isinstance(entry, dict) and entry.get("target") == "youtube"
        ]
        known_ids = [vid for vid in known_ids if vid]
        videos = client.list_uploads(ch_info.get("uploads_playlist_id"), known_video_ids=known_ids)
        prefix = _id_tag_prefix(pack)
        vid_to_post = {}
        for entry in pack["history"]:
            if isinstance(entry, dict) and entry.get("target") == "youtube":
                vid = entry.get("video_id") or extract_youtube_video_id(entry.get("url"))
                if vid and entry.get("post_id"):
                    vid_to_post[vid] = entry["post_id"]
        for item in extract_tagged_posts(videos, id_tag_prefix=prefix):
            if item.get("video_id") and item.get("post_id"):
                vid_to_post.setdefault(item["video_id"], item["post_id"])

        updated = []
        skipped = []
        for v in videos:
            vid = v.get("id")
            pid = vid_to_post.get(vid)
            post = post_by_id.get(pid)
            if not vid or not post:
                continue
            snippet = v.get("snippet") or {}
            desired_desc = _youtube_description(pack, post)
            if snippet.get("description") == desired_desc:
                skipped.append(vid)
                continue
            tags = list(snippet.get("tags") or post.get("tags") or [])
            id_tag = f"{prefix}{pid}"
            if id_tag not in tags:
                tags.append(id_tag)
            cat_id = str(snippet.get("categoryId") or _youtube_config(pack).get("category_id") or "20")
            lang = _resolve_post_language(pack, post)
            client.update_video_snippet(
                vid,
                title=snippet.get("title") or post["title"],
                description=desired_desc,
                tags=tags,
                category_id=cat_id,
                language=lang,
            )
            updated.append({"video_id": vid, "post_id": pid})
        print(json.dumps({"slug": slug, "updated": updated, "skipped": skipped}, indent=2))
        return

    if args.sync_metrics:
        client = None
        if os.environ.get("YOUTUBE_REFRESH_TOKEN") or has_local_youtube_creds(slug):
            client = build_youtube_client(slug)
            expected_ch = resolve_expected_channel_id(pack, cli_channel_id=args.channel_id)
            if _require_channel_id(pack) or expected_ch:
                client.verify_channel(expected_ch)
        elif os.environ.get("YOUTUBE_API_KEY"):
            client = YouTubeClient(api_key=os.environ.get("YOUTUBE_API_KEY"))

        metrics = sync_youtube_metrics(
            pack,
            youtube_client=client,
            id_tag_prefix=_id_tag_prefix(pack),
            settling_days=pace_cfg["settling_days"],
        )
        _, learning_state = update_learning_artifacts(pack, metrics)
        print(json.dumps({
            "slug": slug,
            "updated_at": metrics.get("updated_at"),
            "videos_tracked": len(metrics.get("videos", {})),
            "posts_scored": len(metrics.get("post_scores", {})),
            "personas_scored": len(metrics.get("persona_scores", {})),
            "learning": {
                "policy": learning_state.get("policy"),
                "configured_objective": learning_state.get("configured_objective"),
                "active_objective": learning_state.get("active_objective"),
                "using_proxy": learning_state.get("using_proxy"),
                "model_type": learning_state.get("model_type"),
                "eligible_publication_count": learning_state.get("eligible_publication_count"),
            },
            "metrics_path": str(pack["paths"]["metrics"]),
        }, indent=2))
        return

    if args.status:
        effective_lang = args.language
        if args.slot and pace_cfg.get("slots"):
            slot_info = resolve_slot(pace_cfg, args.slot)
            effective_lang = effective_lang or slot_info.get("language")
        queue = pack["queue"]
        history = pack["history"]
        metrics = pack.get("metrics") or {}
        pace_state = normalize_pace_state(pack.get("pace"), pace_cfg, history=history)
        cadence = config.get("cadence") or queue.get("cadence") or {}
        active = configured_channels(slug, args.webhook_url)
        requested_id = args.post_id.strip() if isinstance(args.post_id, str) and args.post_id.strip() else None
        post, cycle = select_next_post(
            queue,
            history,
            metrics=metrics,
            requested_id=requested_id,
            language=effective_lang,
            repeat_policy=pace_cfg["repeat_policy"],
            max_cycles=pace_cfg["max_cycles"],
            settling_days=pace_cfg["settling_days"],
        )
        print(json.dumps({
            "slug": slug,
            "name": config.get("name"),
            "cadence": cadence,
            "repeat_policy": pace_cfg["repeat_policy"],
            "adaptive_pacing": pace_cfg["enabled"],
            "pace": {
                "rate": pace_state["rate"],
                "ceiling": pace_state["ceiling"],
                "paused": pace_state["paused"],
            },
            "total_unique_recipes": len(queue.get("posts", [])),
            "remaining_stock": count_remaining_stock(queue, history),
            "published_count": len(history),
            "youtube_published_today_utc": count_posts_today(history, "youtube"),
            "youtube_daily_cap": daily_cap_for(cadence, "youtube", pace_state=pace_state),
            "configured_channels": active,
            "metrics_videos_tracked": len(metrics.get("videos", {})),
            "learning": {
                "policy": resolve_learning_config(config)["policy"],
                "active_objective": (pack.get("learning") or {}).get("active_objective"),
                "using_proxy": (pack.get("learning") or {}).get("using_proxy", True),
                "model_type": (pack.get("learning") or {}).get("model_type"),
                "eligible_publication_count": (pack.get("learning") or {}).get("eligible_publication_count", 0),
            },
            "next_post": {
                "id": post["id"],
                "persona": post.get("persona") or post.get("angle"),
                "hook_angle": post.get("hook_angle"),
                "language": _resolve_post_language(pack, post, explicit_language=effective_lang),
                "cycle": cycle,
                "score_multiplier": score_post(post, metrics, settling_days=pace_cfg["settling_days"]),
                "title": post["title"],
                "renders_on_the_fly": bool(post.get("segments")),
            } if post else None,
        }, indent=2))
        return

    outcomes = publish_batch(
        load_pack,
        args.count,
        args.spacing_seconds,
        target=args.target,
        post_id=args.post_id,
        slot=args.slot,
        language=args.language,
        privacy=args.privacy,
        jitter_max_seconds=args.jitter_max_seconds,
        webhook_url=args.webhook_url,
        public_video_url=args.public_video_url,
        dry_run=args.dry_run,
        check_only=args.check,
        resume=args.resume,
        expected_channel_id=args.channel_id,
        fleet_local_path=args.fleet_state,
    )
    if args.dry_run:
        print(json.dumps(outcomes, indent=2))


if __name__ == "__main__":
    main()
