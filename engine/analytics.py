import json
import os
import re
import statistics
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from engine.config import save_json

YOUTUBE_VIDEOS_API_URL = "https://www.googleapis.com/youtube/v3/videos"
YOUTUBE_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
PUBLIC_VIEW_RE = re.compile(r'"viewCount"\s*:\s*"(\d+)"')
PUBLIC_LIKE_RE = re.compile(r'"likeCount"\s*:\s*(\d+)')
PUBLIC_COMMENT_RE = re.compile(r'"commentCount"\s*:\s*\{\s*"simpleText"\s*:\s*"([\d,]+)"')
MIN_MEASURED_POSTS = 5
MIN_MEASURED_VIEWS = 50
MIN_MULTIPLIER = 0.25
MAX_MULTIPLIER = 2.5


def _fetch_public_video_stats(video_id):
    url = f"https://www.youtube.com/watch?v={urllib.parse.quote(video_id)}&hl=en"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return 0, 0, 0
    vm = PUBLIC_VIEW_RE.search(html)
    lm = PUBLIC_LIKE_RE.search(html)
    cm = PUBLIC_COMMENT_RE.search(html)
    views = int(vm.group(1)) if vm else 0
    likes = int(lm.group(1)) if lm else 0
    comments = int(cm.group(1).replace(",", "")) if cm else 0
    return views, likes, comments


def extract_youtube_video_id(url):
    if not url or not isinstance(url, str):
        return None
    raw = url.strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = f"https://{raw}"
    parsed = urllib.parse.urlparse(raw)
    host = (parsed.hostname or "").lower()
    for prefix in ("www.", "m.", "music."):
        if host.startswith(prefix):
            host = host[len(prefix):]

    candidate = None
    segments = [seg for seg in parsed.path.split("/") if seg]
    if host == "youtu.be":
        if segments:
            candidate = segments[0]
    elif host in ("youtube.com", "youtube-nocookie.com"):
        if parsed.path == "/watch":
            candidate = (urllib.parse.parse_qs(parsed.query).get("v") or [None])[0]
        elif len(segments) >= 2 and segments[0] in ("shorts", "embed", "live", "v"):
            candidate = segments[1]

    if candidate and YOUTUBE_VIDEO_ID_RE.fullmatch(candidate):
        return candidate
    return None


def _video_weighted_score(views, likes, comments):
    return float(views) + 12.0 * float(likes) + 25.0 * float(comments)


def sync_youtube_metrics(pack, access_token):
    queue_posts = pack.get("queue", {}).get("posts", [])
    post_persona_map = {
        post["id"]: post.get("persona")
        for post in queue_posts
        if isinstance(post, dict) and post.get("id")
    }

    video_meta = {}
    for entry in pack.get("history", []):
        if not isinstance(entry, dict):
            continue
        url = entry.get("url")
        vid = extract_youtube_video_id(url)
        if not vid and entry.get("target") == "youtube":
            raw_vid = entry.get("video_id")
            if isinstance(raw_vid, str) and YOUTUBE_VIDEO_ID_RE.fullmatch(raw_vid.strip()):
                vid = raw_vid.strip()
        if not vid:
            continue
        post_id = entry.get("post_id")
        persona = entry.get("persona") or post_persona_map.get(post_id)
        video_meta[vid] = {
            "post_id": post_id,
            "persona": persona
        }

    videos = {}
    video_ids = list(video_meta.keys())
    api_key = os.environ.get("YOUTUBE_API_KEY")
    use_public_fallback = False
    for offset in range(0, len(video_ids), 50):
        batch = video_ids[offset:offset + 50]
        if not use_public_fallback:
            params = {"part": "statistics", "id": ",".join(batch)}
            headers = {}
            if api_key:
                params["key"] = api_key
            elif access_token:
                headers["Authorization"] = f"Bearer {access_token}"
            req = urllib.request.Request(
                f"{YOUTUBE_VIDEOS_API_URL}?{urllib.parse.urlencode(params)}",
                headers=headers
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                for item in payload.get("items", []):
                    vid = item.get("id")
                    if vid not in video_meta:
                        continue
                    stats = item.get("statistics", {})
                    views = int(stats.get("viewCount", 0) or 0)
                    likes = int(stats.get("likeCount", 0) or 0)
                    comments = int(stats.get("commentCount", 0) or 0)
                    engagement_rate = round((likes + comments) / views, 6) if views > 0 else 0.0
                    meta = video_meta[vid]
                    videos[vid] = {
                        "post_id": meta["post_id"],
                        "persona": meta["persona"],
                        "views": views,
                        "likes": likes,
                        "comments": comments,
                        "engagement_rate": engagement_rate
                    }
                continue
            except urllib.error.HTTPError as err:
                if err.code not in (401, 403):
                    raise
                use_public_fallback = True
        for vid in batch:
            views, likes, comments = _fetch_public_video_stats(vid)
            engagement_rate = round((likes + comments) / views, 6) if views > 0 else 0.0
            meta = video_meta[vid]
            videos[vid] = {
                "post_id": meta["post_id"],
                "persona": meta["persona"],
                "views": views,
                "likes": likes,
                "comments": comments,
                "engagement_rate": engagement_rate
            }

    post_buckets = {}
    persona_buckets = {}
    for info in videos.values():
        score = _video_weighted_score(info["views"], info["likes"], info["comments"])
        pid = info.get("post_id")
        if pid:
            post_buckets.setdefault(pid, []).append(score)
        persona = info.get("persona")
        if persona:
            persona_buckets.setdefault(persona, []).append(score)

    post_scores = {
        pid: round(sum(scores) / len(scores), 4)
        for pid, scores in post_buckets.items()
        if scores
    }
    persona_scores = {
        persona: round(sum(scores) / len(scores), 4)
        for persona, scores in persona_buckets.items()
        if scores
    }

    metrics = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "videos": videos,
        "post_scores": post_scores,
        "persona_scores": persona_scores
    }
    save_json(pack["paths"]["metrics"], metrics)
    return metrics


def score_post(post, metrics):
    if not metrics or not isinstance(metrics, dict):
        return 1.0

    videos = metrics.get("videos")
    if not isinstance(videos, dict) or not videos:
        return 1.0

    post_views = {}
    derived_post_buckets = {}
    derived_persona_buckets = {}

    for vid, info in videos.items():
        if not isinstance(info, dict):
            continue
        views = int(info.get("views", 0) or 0)
        likes = int(info.get("likes", 0) or 0)
        comments = int(info.get("comments", 0) or 0)
        pid = info.get("post_id") or vid
        post_views[pid] = post_views.get(pid, 0) + views
        weighted = _video_weighted_score(views, likes, comments)
        derived_post_buckets.setdefault(pid, []).append(weighted)
        persona = info.get("persona")
        if persona and views >= MIN_MEASURED_VIEWS:
            derived_persona_buckets.setdefault(persona, []).append(weighted)

    measured_post_ids = {
        pid for pid, total_views in post_views.items()
        if total_views >= MIN_MEASURED_VIEWS
    }
    if len(measured_post_ids) < MIN_MEASURED_POSTS:
        return 1.0

    post_scores = {
        pid: sum(vals) / len(vals)
        for pid, vals in derived_post_buckets.items()
        if vals
    }
    explicit_post_scores = metrics.get("post_scores")
    if isinstance(explicit_post_scores, dict):
        for pid, val in explicit_post_scores.items():
            if isinstance(val, (int, float)):
                post_scores[pid] = float(val)

    persona_scores = {
        persona: sum(vals) / len(vals)
        for persona, vals in derived_persona_buckets.items()
        if vals
    }
    explicit_persona_scores = metrics.get("persona_scores")
    if isinstance(explicit_persona_scores, dict):
        for persona, val in explicit_persona_scores.items():
            if isinstance(val, (int, float)):
                persona_scores[persona] = float(val)

    measured_scores = sorted(
        post_scores[pid]
        for pid in measured_post_ids
        if pid in post_scores
    )
    if len(measured_scores) < MIN_MEASURED_POSTS:
        return 1.0

    median_score = statistics.median(measured_scores)
    if measured_scores[0] == measured_scores[-1]:
        return 1.0

    pid = post.get("id") if isinstance(post, dict) else None
    persona = post.get("persona") if isinstance(post, dict) else None

    if pid in measured_post_ids and pid in post_scores:
        raw_score = float(post_scores[pid])
    elif persona and persona in persona_scores:
        raw_score = float(persona_scores[persona])
    else:
        return 1.0

    bottom_count = max(1, int(len(measured_scores) * 0.2))
    bottom_cutoff = measured_scores[bottom_count - 1]

    if raw_score <= bottom_cutoff and raw_score < median_score:
        multiplier = MIN_MULTIPLIER
    elif raw_score < median_score:
        span = median_score - bottom_cutoff
        if span <= 0:
            multiplier = MIN_MULTIPLIER
        else:
            multiplier = MIN_MULTIPLIER + (1.0 - MIN_MULTIPLIER) * ((raw_score - bottom_cutoff) / span)
    elif raw_score == median_score:
        multiplier = 1.0
    else:
        if median_score <= 0:
            multiplier = MAX_MULTIPLIER
        else:
            multiplier = raw_score / median_score

    return round(max(MIN_MULTIPLIER, min(MAX_MULTIPLIER, float(multiplier))), 4)


def select_next_post(queue, history, metrics=None, requested_id=None):
    posts = queue.get("posts", [])
    if not posts:
        raise SystemExit("No posts configured in queue.")

    posted_counts = {post["id"]: 0 for post in posts}
    last_posted_id = history[-1].get("post_id") if history else None
    last_persona = history[-1].get("persona") if history else None
    if last_posted_id and not last_persona:
        for post in posts:
            if post["id"] == last_posted_id:
                last_persona = post.get("persona")
                break

    for entry in history:
        pid = entry.get("post_id")
        if pid in posted_counts:
            posted_counts[pid] += 1

    if requested_id:
        for post in posts:
            if post["id"] == requested_id:
                return post, posted_counts[post["id"]]
        raise SystemExit(f"Post id not found: {requested_id}")

    ranked = sorted(
        posts,
        key=lambda p: (
            0 if posted_counts[p["id"]] == 0 else 1,
            1 if p["id"] == last_posted_id else 0,
            1 if last_persona and p.get("persona") == last_persona else 0,
            posted_counts[p["id"]] / score_post(p, metrics),
            posted_counts[p["id"]]
        )
    )
    chosen = ranked[0]
    return chosen, posted_counts[chosen["id"]]
