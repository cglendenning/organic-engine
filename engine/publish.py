import argparse
import http.server
import json
import os
import random
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from engine.analytics import extract_youtube_video_id, score_post, select_next_post, sync_youtube_metrics
from engine.config import lint_app_pack, load_app_pack, save_json

try:
    from engine.render import render_short
except ImportError:
    render_short = None

YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
YOUTUBE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
DEFAULT_MAX_DAILY_YOUTUBE = 3


def youtube_cred_path(slug):
    return Path.home() / ".config" / slug / "youtube-oauth.json"


def has_local_youtube_creds(slug):
    try:
        return youtube_cred_path(slug).is_file()
    except OSError:
        return False


def count_posts_today(history, target):
    today = datetime.now(timezone.utc).date().isoformat()
    return sum(
        1 for entry in history
        if entry.get("target") == target and str(entry.get("published_at", "")).startswith(today)
    )


def prepare_video(pack, post, cycle, temp_dir):
    if post.get("segments"):
        renderer = render_short
        if renderer is None:
            from engine.render import render_short as renderer
        out_path = Path(temp_dir) / f"{post['id']}-c{cycle}.mp4"
        return renderer(pack, post, out_path, cycle=cycle), True
    video_path = (pack["root"] / post["video"]).resolve()
    if not video_path.is_file():
        raise SystemExit(f"Missing video file: {video_path}")
    return video_path, False


def load_youtube_credentials(slug):
    env_client_id = os.environ.get("YOUTUBE_CLIENT_ID")
    env_client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET")
    env_refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN")
    if env_client_id and env_client_secret and env_refresh_token:
        return {
            "client_id": env_client_id,
            "client_secret": env_client_secret,
            "refresh_token": env_refresh_token
        }
    cred_path = youtube_cred_path(slug)
    try:
        if cred_path.is_file():
            return json.loads(cred_path.read_text(encoding="utf-8"))
    except OSError:
        pass
    raise SystemExit(
        "YouTube OAuth credentials not found. Set YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / "
        f"YOUTUBE_REFRESH_TOKEN or run: python3 -m engine.publish --app-root . --auth-youtube"
    )


def request_youtube_access_token(creds):
    body = urllib.parse.urlencode({
        "client_id": creds["client_id"],
        "client_secret": creds["client_secret"],
        "refresh_token": creds["refresh_token"],
        "grant_type": "refresh_token"
    }).encode("utf-8")
    req = urllib.request.Request(
        YOUTUBE_TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST"
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["access_token"]


def upload_to_youtube(pack, slug, post, video_path, privacy):
    creds = load_youtube_credentials(slug)
    access_token = request_youtube_access_token(creds)
    video_bytes = video_path.read_bytes()
    config = pack.get("config") if isinstance(pack.get("config"), dict) else {}
    yt_cfg = config.get("youtube") if isinstance(config.get("youtube"), dict) else {}
    category_id = str(
        post.get("youtube_category_id")
        or yt_cfg.get("category_id")
        or config.get("youtube_category_id")
        or "20"
    )
    metadata = json.dumps({
        "snippet": {
            "title": post["title"][:100],
            "description": post["description"],
            "tags": post.get("tags", []),
            "categoryId": category_id
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False
        }
    }).encode("utf-8")

    init_req = urllib.request.Request(
        YOUTUBE_UPLOAD_URL,
        data=metadata,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(len(video_bytes)),
            "X-Upload-Content-Type": "video/mp4"
        },
        method="POST"
    )
    with urllib.request.urlopen(init_req, timeout=60) as init_resp:
        upload_url = init_resp.headers.get("Location")
    if not upload_url:
        raise SystemExit("YouTube API did not return a resumable upload Location header")

    put_req = urllib.request.Request(
        upload_url,
        data=video_bytes,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "video/mp4",
            "Content-Length": str(len(video_bytes))
        },
        method="PUT"
    )
    with urllib.request.urlopen(put_req, timeout=300) as put_resp:
        result = json.loads(put_resp.read().decode("utf-8"))
    video_id = result["id"]
    return f"https://youtube.com/shorts/{video_id}", video_id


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
        "access_token": ig_token
    }).encode("utf-8")
    create_req = urllib.request.Request(
        f"https://graph.facebook.com/v21.0/{ig_user_id}/media",
        data=create_body,
        method="POST"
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
        "access_token": ig_token
    }).encode("utf-8")
    pub_req = urllib.request.Request(
        f"https://graph.facebook.com/v21.0/{ig_user_id}/media_publish",
        data=pub_body,
        method="POST"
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
            "disable_stitch": False
        },
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": size,
            "chunk_size": size,
            "total_chunk_count": 1
        }
    }).encode("utf-8")
    init_req = urllib.request.Request(
        "https://open.tiktokapis.com/v2/post/publish/video/init/",
        data=init_payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8"
        },
        method="POST"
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
            "Content-Range": f"bytes 0-{size - 1}/{size}"
        },
        method="PUT"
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
        method="POST"
    )
    with urllib.request.urlopen(session_req, timeout=30) as resp:
        session = json.loads(resp.read().decode("utf-8"))
    did = session["did"]
    jwt = session["accessJwt"]

    auth_req = urllib.request.Request(
        "https://bsky.social/xrpc/com.atproto.server.getServiceAuth?aud=did:web:video.bsky.app&lxm=app.bsky.video.uploadVideo",
        headers={"Authorization": f"Bearer {jwt}"}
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
            "Content-Length": str(len(video_bytes))
        },
        method="POST"
    )
    with urllib.request.urlopen(up_req, timeout=300) as resp:
        job_id = json.loads(resp.read().decode("utf-8"))["jobId"]

    blob = None
    for _ in range(36):
        st_req = urllib.request.Request(
            f"https://video.bsky.app/xrpc/app.bsky.video.getJobStatus?jobId={urllib.parse.quote(job_id)}",
            headers={"Authorization": f"Bearer {service_token}"}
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
            "aspectRatio": {"width": 1080, "height": 1920}
        }
    }
    post_req = urllib.request.Request(
        "https://bsky.social/xrpc/com.atproto.repo.createRecord",
        data=json.dumps({"repo": did, "collection": "app.bsky.feed.post", "record": record}).encode("utf-8"),
        headers={"Authorization": f"Bearer {jwt}", "Content-Type": "application/json"},
        method="POST"
    )
    with urllib.request.urlopen(post_req, timeout=30) as resp:
        uri = json.loads(resp.read().decode("utf-8"))["uri"]
    rkey = uri.rsplit("/", 1)[-1]
    return f"https://bsky.app/profile/{handle}/post/{rkey}", uri


def send_to_webhook(pack, post, video_path, webhook_url, youtube_url=None):
    payload = json.dumps({
        "slug": pack.get("config", {}).get("slug"),
        "post_id": post["id"],
        "persona": post.get("persona"),
        "hook_angle": post.get("hook_angle"),
        "title": post["title"],
        "description": post["description"],
        "tags": post.get("tags", []),
        "video_path": str(video_path),
        "video_bytes": video_path.stat().st_size,
        "youtube_url": youtube_url,
        "published_at": datetime.now(timezone.utc).isoformat()
    }).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST"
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


def exchange_youtube_auth_code(slug, client_id, client_secret, auth_code, redirect_uri):
    body = urllib.parse.urlencode({
        "code": auth_code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code"
    }).encode("utf-8")
    req = urllib.request.Request(
        YOUTUBE_TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST"
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        token_data = json.loads(resp.read().decode("utf-8"))
    if "refresh_token" not in token_data:
        raise SystemExit("OAuth response did not include refresh_token; re-run with prompt=consent.")
    cred_path = youtube_cred_path(slug)
    save_json(cred_path, {
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": token_data["refresh_token"]
    })
    try:
        os.chmod(cred_path, 0o600)
    except OSError:
        pass
    print(f"Saved YouTube OAuth refresh token to {cred_path}", flush=True)


def run_youtube_oauth_setup(pack, client_id=None, client_secret=None, auth_code=None, loopback_port=8765):
    slug = pack["config"].get("slug") or pack["root"].name
    game_name = pack["config"].get("name") or slug
    if not client_id or not client_secret:
        file_id, file_secret, _ = load_client_secrets_file(pack["root"])
        client_id = client_id or file_id
        client_secret = client_secret or file_secret
    if not client_id or not client_secret:
        raise SystemExit("No OAuth client JSON found in keys/ and no --client-id/--client-secret supplied.")

    if auth_code:
        exchange_youtube_auth_code(slug, client_id, client_secret, auth_code, f"http://127.0.0.1:{loopback_port}")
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
    params = urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": YOUTUBE_SCOPE,
        "access_type": "offline",
        "prompt": "consent"
    })
    consent_url = f"https://accounts.google.com/o/oauth2/v2/auth?{params}"
    print(f"AUTH_URL={consent_url}", flush=True)
    server.timeout = 300
    while received["code"] is None and received["error"] is None:
        server.handle_request()
    server.server_close()

    if received["error"] or not received["code"]:
        raise SystemExit(f"YouTube OAuth failed: {received['error'] or 'no authorization code received'}")
    exchange_youtube_auth_code(slug, client_id, client_secret, received["code"], redirect_uri)


def record_history(pack, post, target, result_url, video_id, cycle):
    history = pack["history"]
    resolved_vid = video_id
    if target == "youtube" and not resolved_vid:
        resolved_vid = extract_youtube_video_id(result_url)
    history.append({
        "post_id": post["id"],
        "persona": post.get("persona"),
        "hook_angle": post.get("hook_angle"),
        "cycle": cycle,
        "target": target,
        "url": result_url,
        "video_id": resolved_vid,
        "published_at": datetime.now(timezone.utc).isoformat()
    })
    save_json(pack["paths"]["history"], history)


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


def daily_cap_for(cadence, target):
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


def main():
    parser = argparse.ArgumentParser(description="Automated multi-platform organic distribution runner")
    parser.add_argument("--app-root", "--game-root", dest="app_root", default=".")
    parser.add_argument("--marketing-dir", default="marketing")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--lint", action="store_true")
    parser.add_argument("--sync-metrics", action="store_true")
    parser.add_argument("--target", choices=["auto", "youtube", "bluesky", "tiktok", "instagram", "webhook", "all"], default="auto")
    parser.add_argument("--post-id")
    parser.add_argument("--privacy", choices=["public", "unlisted", "private"], default="public")
    parser.add_argument("--jitter-max-seconds", type=parse_non_negative_int, default=0)
    parser.add_argument("--webhook-url", default=os.environ.get("ORGANIC_WEBHOOK_URL"))
    parser.add_argument("--public-video-url", default=os.environ.get("IG_PUBLIC_VIDEO_URL"))
    parser.add_argument("--auth-youtube", action="store_true")
    parser.add_argument("--client-id")
    parser.add_argument("--client-secret")
    parser.add_argument("--auth-code")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    if args.lint:
        errors = lint_app_pack(args.app_root, marketing_dir=args.marketing_dir)
        print(json.dumps({
            "app_root": str(Path(args.app_root).resolve()),
            "marketing_dir": args.marketing_dir,
            "ok": len(errors) == 0,
            "error_count": len(errors),
            "errors": errors
        }, indent=2))
        if errors:
            sys.exit(1)
        return

    pack = load_app_pack(args.app_root, marketing_dir=args.marketing_dir)
    slug = pack["config"].get("slug") or pack["root"].name

    if args.auth_youtube:
        run_youtube_oauth_setup(pack, args.client_id, args.client_secret, args.auth_code, args.port)
        return

    if args.sync_metrics:
        access_token = None
        if not os.environ.get("YOUTUBE_API_KEY"):
            try:
                creds = load_youtube_credentials(slug)
                access_token = request_youtube_access_token(creds)
            except (SystemExit, urllib.error.URLError, OSError, KeyError):
                access_token = None
        metrics = sync_youtube_metrics(pack, access_token)
        print(json.dumps({
            "slug": slug,
            "updated_at": metrics.get("updated_at"),
            "videos_tracked": len(metrics.get("videos", {})),
            "posts_scored": len(metrics.get("post_scores", {})),
            "personas_scored": len(metrics.get("persona_scores", {})),
            "metrics_path": str(pack["paths"]["metrics"])
        }, indent=2))
        return

    requested_id = args.post_id.strip() if isinstance(args.post_id, str) and args.post_id.strip() else None
    queue = pack["queue"]
    history = pack["history"]
    metrics = pack.get("metrics") or {}
    post, cycle = select_next_post(queue, history, metrics=metrics, requested_id=requested_id)
    active = configured_channels(slug, args.webhook_url)
    cadence = pack["config"].get("cadence") or queue.get("cadence") or {}
    max_daily_yt = daily_cap_for(cadence, "youtube")
    yt_today = count_posts_today(history, "youtube")
    public_video_url = args.public_video_url or pack["config"].get("public_video_url")

    if args.status:
        print(json.dumps({
            "slug": slug,
            "name": pack["config"].get("name"),
            "cadence": cadence,
            "total_unique_recipes": len(queue.get("posts", [])),
            "published_count": len(history),
            "youtube_published_today_utc": yt_today,
            "youtube_daily_cap": max_daily_yt,
            "configured_channels": active,
            "metrics_videos_tracked": len(metrics.get("videos", {})),
            "next_post": {
                "id": post["id"],
                "persona": post.get("persona"),
                "hook_angle": post.get("hook_angle"),
                "cycle": cycle,
                "score_multiplier": score_post(post, metrics),
                "title": post["title"],
                "renders_on_the_fly": bool(post.get("segments"))
            }
        }, indent=2))
        return

    if args.jitter_max_seconds > 0 and not args.dry_run:
        delay = random.randint(0, args.jitter_max_seconds)
        if delay > 0:
            print(f"Applying anti-spam cadence jitter: sleeping {delay}s", flush=True)
            time.sleep(delay)

    with tempfile.TemporaryDirectory(prefix=f"{slug}-organic-") as temp_dir:
        video_path, generated = prepare_video(pack, post, cycle, temp_dir)
        targets = active if args.target in ("auto", "all") else [args.target]
        if not targets:
            raise SystemExit("No publishing channels configured.")

        if args.dry_run:
            print(json.dumps({
                "dry_run": True,
                "slug": slug,
                "targets": targets,
                "post_id": post["id"],
                "persona": post.get("persona"),
                "cycle": cycle,
                "score_multiplier": score_post(post, metrics),
                "title": post["title"],
                "generated_on_the_fly": generated,
                "video_mb": round(video_path.stat().st_size / (1024 * 1024), 2)
            }, indent=2))
            return

        youtube_url = None
        if "youtube" in targets:
            if max_daily_yt is not None and yt_today >= max_daily_yt:
                print(f"Skipping YouTube: reached daily safety cap ({yt_today}/{max_daily_yt} UTC)")
            else:
                youtube_url, video_id = upload_to_youtube(pack, slug, post, video_path, args.privacy)
                record_history(pack, post, "youtube", youtube_url, video_id, cycle)
                print(f"Published YouTube Short: {youtube_url}", flush=True)

        if "bluesky" in targets:
            bsky_cap = daily_cap_for(cadence, "bluesky")
            bsky_today = count_posts_today(history, "bluesky")
            if bsky_cap is not None and bsky_today >= bsky_cap:
                print(f"Skipping Bluesky: reached daily safety cap ({bsky_today}/{bsky_cap} UTC)")
            else:
                bsky_url, bsky_uri = upload_to_bluesky(pack, post, video_path)
                record_history(pack, post, "bluesky", bsky_url, bsky_uri, cycle)
                print(f"Published Bluesky video: {bsky_url}", flush=True)

        if "tiktok" in targets:
            tt_cap = daily_cap_for(cadence, "tiktok")
            tt_today = count_posts_today(history, "tiktok")
            if tt_cap is not None and tt_today >= tt_cap:
                print(f"Skipping TikTok: reached daily safety cap ({tt_today}/{tt_cap} UTC)")
            else:
                tt_url, publish_id = upload_to_tiktok(pack, post, video_path)
                record_history(pack, post, "tiktok", tt_url, publish_id, cycle)
                print(f"Published TikTok video: {tt_url}", flush=True)

        if "instagram" in targets:
            ig_cap = daily_cap_for(cadence, "instagram")
            ig_today = count_posts_today(history, "instagram")
            if ig_cap is not None and ig_today >= ig_cap:
                print(f"Skipping Instagram: reached daily safety cap ({ig_today}/{ig_cap} UTC)")
            else:
                ig_url, media_id = upload_to_instagram_reels(post, public_video_url)
                record_history(pack, post, "instagram", ig_url, media_id, cycle)
                print(f"Published Instagram Reel: {ig_url}", flush=True)

        if "webhook" in targets and args.webhook_url:
            wh_cap = daily_cap_for(cadence, "webhook")
            wh_today = count_posts_today(history, "webhook")
            if wh_cap is not None and wh_today >= wh_cap:
                print(f"Skipping Webhook: reached daily safety cap ({wh_today}/{wh_cap} UTC)")
            else:
                status = send_to_webhook(pack, post, video_path, args.webhook_url, youtube_url)
                record_history(pack, post, "webhook", f"http-{status}", None, cycle)
                print(f"Dispatched webhook payload (HTTP {status})", flush=True)


if __name__ == "__main__":
    main()
