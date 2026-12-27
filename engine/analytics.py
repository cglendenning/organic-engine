import os
import re
import statistics
import urllib.parse
from datetime import datetime, timedelta, timezone

from engine.config import save_json
from engine.pace import DEFAULT_SETTLING_DAYS
from engine.youtube import (
    DEFAULT_ID_TAG_PREFIX,
    YouTubeClient,
    YouTubeError,
    extract_tagged_posts,
    parse_iso_timestamp,
)

YOUTUBE_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
MIN_MEASURED_POSTS = 5
MIN_MEASURED_VIEWS = 50
MIN_MULTIPLIER = 0.25
MAX_MULTIPLIER = 2.5
DEFAULT_EXPLORE_EVERY = 3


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


def _video_weighted_score(views, likes, comments, avg_view_pct=None, subscribers_gained=0, attributed_installs=0):
    base = (
        float(views)
        + 12.0 * float(likes)
        + 25.0 * float(comments)
        + 80.0 * float(subscribers_gained or 0)
        + 250.0 * float(attributed_installs or 0)
    )
    if avg_view_pct is not None and float(avg_view_pct) > 0:
        retention_factor = max(0.4, min(2.0, float(avg_view_pct) / 70.0))
        return base * retention_factor
    return base


def correlate_installs(installs_data):
    """Parse optional installs.json into per-post UTM counts and daily totals."""
    by_post = {}
    daily_totals = {}
    total_installs = 0
    if not isinstance(installs_data, dict):
        return {"by_post": by_post, "daily_totals": daily_totals, "total_installs": 0}

    raw_utm = installs_data.get("utm_campaigns")
    if isinstance(raw_utm, dict):
        for pid, val in raw_utm.items():
            if val is None:
                continue
            try:
                cnt = max(0, int(val))
            except (TypeError, ValueError):
                continue
            by_post[str(pid)] = by_post.get(str(pid), 0) + cnt

    raw_daily = installs_data.get("daily")
    if isinstance(raw_daily, dict):
        for day, val in raw_daily.items():
            if isinstance(val, dict):
                cnt = int(val.get("ios", 0) or 0) + int(val.get("android", 0) or 0) + int(val.get("total", 0) or 0)
                if val.get("total") is not None and (val.get("ios") is not None or val.get("android") is not None):
                    cnt = int(val.get("total", 0) or 0)
            else:
                try:
                    cnt = int(val or 0)
                except (TypeError, ValueError):
                    cnt = 0
            if cnt > 0:
                daily_totals[str(day)] = daily_totals.get(str(day), 0) + cnt
                total_installs += cnt

    raw_events = installs_data.get("events")
    if isinstance(raw_events, list):
        for ev in raw_events:
            if not isinstance(ev, dict):
                continue
            try:
                cnt = max(0, int(ev.get("installs", 1) or 0))
            except (TypeError, ValueError):
                continue
            if cnt <= 0:
                continue
            camp = ev.get("utm_campaign") or ev.get("post_id")
            if isinstance(camp, str) and camp.strip():
                by_post[camp.strip()] = by_post.get(camp.strip(), 0) + cnt
            day = ev.get("date")
            if isinstance(day, str) and day.strip():
                d_key = day.strip()[:10]
                daily_totals[d_key] = daily_totals.get(d_key, 0) + cnt
                total_installs += cnt

    if total_installs == 0 and by_post:
        total_installs = sum(by_post.values())
    return {
        "by_post": by_post,
        "daily_totals": daily_totals,
        "total_installs": total_installs,
    }


def _post_persona(post):
    if not isinstance(post, dict):
        return None
    return post.get("persona") or post.get("angle")


def _is_video_settled(info, now_dt, settling_days):
    if settling_days <= 0:
        return True
    pub_raw = info.get("published_at")
    if not pub_raw:
        # Preserve backward compatibility for legacy metrics fixtures without timestamps
        return True
    pub_dt = parse_iso_timestamp(pub_raw)
    if pub_dt is None:
        return True
    return (now_dt - pub_dt) >= timedelta(days=settling_days)


def build_metrics_from_videos(
    pack,
    api_videos,
    id_tag_prefix=DEFAULT_ID_TAG_PREFIX,
    now=None,
    settling_days=DEFAULT_SETTLING_DAYS,
    retention_by_video=None,
):
    now_dt = now or datetime.now(timezone.utc)
    retention_map = retention_by_video if isinstance(retention_by_video, dict) else {}
    install_summary = correlate_installs(pack.get("installs"))
    installs_by_post = install_summary["by_post"]
    queue_posts = pack.get("queue", {}).get("posts", [])
    post_meta_map = {
        post["id"]: {
            "persona": _post_persona(post),
            "language": post.get("language"),
        }
        for post in queue_posts
        if isinstance(post, dict) and post.get("id")
    }

    video_meta = {}
    for entry in pack.get("history", []):
        if not isinstance(entry, dict):
            continue
        vid = extract_youtube_video_id(entry.get("url"))
        if not vid and entry.get("target") == "youtube":
            raw_vid = entry.get("video_id")
            if isinstance(raw_vid, str) and YOUTUBE_VIDEO_ID_RE.fullmatch(raw_vid.strip()):
                vid = raw_vid.strip()
        if not vid:
            continue
        post_id = entry.get("post_id")
        qmeta = post_meta_map.get(post_id, {})
        video_meta[vid] = {
            "post_id": post_id,
            "persona": entry.get("persona") or qmeta.get("persona"),
            "language": entry.get("language") or qmeta.get("language"),
            "published_at": entry.get("published_at"),
        }

    # Also incorporate tagged videos directly from the YouTube channel
    for item in extract_tagged_posts(api_videos, id_tag_prefix=id_tag_prefix):
        vid = item.get("video_id")
        if not vid:
            continue
        post_id = item.get("post_id")
        qmeta = post_meta_map.get(post_id, {})
        existing = video_meta.get(vid, {})
        video_meta[vid] = {
            "post_id": existing.get("post_id") or post_id,
            "persona": existing.get("persona") or qmeta.get("persona"),
            "language": existing.get("language") or qmeta.get("language"),
            "published_at": item.get("published_at") or existing.get("published_at"),
        }

    videos = {}
    for item in api_videos or []:
        if not isinstance(item, dict):
            continue
        vid = item.get("id")
        if not vid or vid not in video_meta:
            continue
        stats = item.get("statistics") or {}
        snippet = item.get("snippet") or {}
        status = item.get("status") or {}
        views = int(stats.get("viewCount", 0) or 0)
        likes = int(stats.get("likeCount", 0) or 0)
        comments = int(stats.get("commentCount", 0) or 0)
        engagement_rate = round((likes + comments) / views, 6) if views > 0 else 0.0
        meta = video_meta[vid]
        published_at = snippet.get("publishedAt") or meta.get("published_at")
        ret = retention_map.get(vid) if isinstance(retention_map.get(vid), dict) else {}
        avg_view_pct = ret.get("avg_view_pct")
        avg_view_duration_s = ret.get("avg_view_duration_s")
        subscribers_gained = int(ret.get("subscribers_gained", 0) or 0)
        has_post_attr = meta["post_id"] in installs_by_post
        attributed_installs = int(installs_by_post[meta["post_id"]]) if has_post_attr else None
        videos[vid] = {
            "post_id": meta["post_id"],
            "persona": meta["persona"],
            "language": meta.get("language"),
            "published_at": published_at,
            "views": views,
            "likes": likes,
            "comments": comments,
            "engagement_rate": engagement_rate,
            "avg_view_duration_s": avg_view_duration_s,
            "avg_view_pct": avg_view_pct,
            "subscribers_gained": subscribers_gained,
            "attributed_installs": attributed_installs,
            "attribution_status": "observed" if has_post_attr else "unknown",
            "privacy_status": status.get("privacyStatus"),
            "upload_status": status.get("uploadStatus"),
        }

    post_buckets = {}
    persona_buckets = {}
    for info in videos.values():
        if not _is_video_settled(info, now_dt, settling_days):
            continue
        score = _video_weighted_score(
            info["views"],
            info["likes"],
            info["comments"],
            avg_view_pct=info.get("avg_view_pct"),
            subscribers_gained=info.get("subscribers_gained", 0),
            attributed_installs=info.get("attributed_installs", 0),
        )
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

    return {
        "updated_at": now_dt.isoformat(),
        "settling_days": settling_days,
        "retention_available": bool(retention_map),
        "installs_total": install_summary["total_installs"] if (install_summary["daily_totals"] or install_summary["by_post"]) else None,
        "videos": videos,
        "post_scores": post_scores,
        "persona_scores": persona_scores,
    }


def fetch_retention_safe(youtube_client, video_ids):
    """Best-effort official YouTube Analytics API v2 fetch; never fails the run if scope isn't enabled yet."""
    if youtube_client is None or not getattr(youtube_client, "access_token", None) or not video_ids:
        return {}
    if not hasattr(youtube_client, "fetch_video_retention"):
        return {}
    try:
        return youtube_client.fetch_video_retention(video_ids)
    except YouTubeError as exc:
        if exc.status_code in (401, 403) or (exc.reason in ("forbidden", "insufficientPermissions", "accessNotConfigured")):
            print(
                f"::warning::YouTube Analytics API retention metrics unavailable ({exc.reason or exc}); "
                "enable YouTube Analytics API & re-run --auth-youtube to unlock retention scoring.",
                flush=True,
            )
            return {}
        raise


def sync_youtube_metrics(
    pack,
    access_token=None,
    youtube_client=None,
    id_tag_prefix=DEFAULT_ID_TAG_PREFIX,
    settling_days=DEFAULT_SETTLING_DAYS,
    now=None,
):
    """Fetch video statistics strictly via official YouTube Data API v3.

    Never scrapes YouTube HTML pages and never overwrites metrics.json with zeros on failure.
    """
    video_ids = []
    seen = set()
    for entry in pack.get("history", []):
        if not isinstance(entry, dict):
            continue
        vid = extract_youtube_video_id(entry.get("url"))
        if not vid and entry.get("target") == "youtube":
            raw_vid = entry.get("video_id")
            if isinstance(raw_vid, str) and YOUTUBE_VIDEO_ID_RE.fullmatch(raw_vid.strip()):
                vid = raw_vid.strip()
        if vid and vid not in seen:
            seen.add(vid)
            video_ids.append(vid)

    pace_posts = (pack.get("pace") or {}).get("posts") if isinstance(pack.get("pace"), dict) else []
    for entry in pace_posts or []:
        if not isinstance(entry, dict):
            continue
        vid = entry.get("video_id") or entry.get("video")
        if isinstance(vid, str) and YOUTUBE_VIDEO_ID_RE.fullmatch(vid.strip()) and vid.strip() not in seen:
            seen.add(vid.strip())
            video_ids.append(vid.strip())

    client = youtube_client
    if client is None:
        api_key = os.environ.get("YOUTUBE_API_KEY")
        if access_token or api_key:
            client = YouTubeClient(access_token=access_token, api_key=api_key)

    api_videos = []
    if video_ids:
        if client is None:
            raise YouTubeError(
                "YouTube Data API credentials (OAuth token or YOUTUBE_API_KEY) are required to sync metrics. "
                "Refusing to scrape public pages or overwrite metrics with zeros."
            )
        api_videos = client.fetch_videos_by_id(video_ids, part="snippet,statistics,status")
    elif client is not None and client.access_token:
        # No local history yet; still allow discovering tagged channel videos if OAuth is present
        ch = client.get_channel()
        api_videos = client.list_uploads(ch.get("uploads_playlist_id"))

    retention_map = fetch_retention_safe(client, [v.get("id") for v in api_videos if isinstance(v, dict) and v.get("id")])
    metrics = build_metrics_from_videos(
        pack,
        api_videos,
        id_tag_prefix=id_tag_prefix,
        now=now,
        settling_days=settling_days,
        retention_by_video=retention_map,
    )
    save_json(pack["paths"]["metrics"], metrics)
    return metrics


def score_post(post, metrics, now=None, settling_days=DEFAULT_SETTLING_DAYS):
    if not metrics or not isinstance(metrics, dict):
        return 1.0

    videos = metrics.get("videos")
    if not isinstance(videos, dict) or not videos:
        return 1.0

    now_dt = now or datetime.now(timezone.utc)
    post_views = {}
    derived_post_buckets = {}
    derived_persona_buckets = {}

    for vid, info in videos.items():
        if not isinstance(info, dict):
            continue
        if not _is_video_settled(info, now_dt, settling_days):
            continue
        views = int(info.get("views", 0) or 0)
        likes = int(info.get("likes", 0) or 0)
        comments = int(info.get("comments", 0) or 0)
        pid = info.get("post_id") or vid
        post_views[pid] = post_views.get(pid, 0) + views
        weighted = _video_weighted_score(
            views,
            likes,
            comments,
            avg_view_pct=info.get("avg_view_pct"),
            subscribers_gained=info.get("subscribers_gained", 0),
            attributed_installs=info.get("attributed_installs", 0),
        )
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
            if pid in measured_post_ids and isinstance(val, (int, float)):
                post_scores[pid] = float(val)

    persona_scores = {
        persona: sum(vals) / len(vals)
        for persona, vals in derived_persona_buckets.items()
        if vals
    }
    explicit_persona_scores = metrics.get("persona_scores")
    if isinstance(explicit_persona_scores, dict):
        for persona, val in explicit_persona_scores.items():
            if persona in derived_persona_buckets and isinstance(val, (int, float)):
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
    persona = _post_persona(post)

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


def reconcile_posted_history(queue, history, channel_videos=None, id_tag_prefix=DEFAULT_ID_TAG_PREFIX):
    """Merge local history.json with YouTube channel uploads so remote uploads are never duplicated."""
    posts = queue.get("posts", []) if isinstance(queue, dict) else []
    post_by_id = {p["id"]: p for p in posts if isinstance(p, dict) and p.get("id")}

    merged = []
    seen_yt_video_ids = set()
    for entry in history or []:
        if not isinstance(entry, dict):
            continue
        item = dict(entry)
        pid = item.get("post_id")
        if pid in post_by_id:
            if not item.get("persona"):
                item["persona"] = _post_persona(post_by_id[pid])
            if not item.get("language"):
                item["language"] = post_by_id[pid].get("language")
        if item.get("target") == "youtube":
            vid = item.get("video_id") or extract_youtube_video_id(item.get("url"))
            if vid:
                seen_yt_video_ids.add(vid)
                item["video_id"] = vid
        merged.append(item)

    if channel_videos:
        for tagged in extract_tagged_posts(channel_videos, id_tag_prefix=id_tag_prefix):
            vid = tagged.get("video_id")
            if vid and vid in seen_yt_video_ids:
                continue
            pid = tagged.get("post_id")
            post_meta = post_by_id.get(pid, {})
            merged.append({
                "post_id": pid,
                "persona": _post_persona(post_meta),
                "language": post_meta.get("language"),
                "target": "youtube",
                "video_id": vid,
                "url": f"https://youtube.com/shorts/{vid}" if vid else None,
                "published_at": tagged.get("published_at"),
                "reconciled_from_youtube": True,
            })
            if vid:
                seen_yt_video_ids.add(vid)

    return merged


def count_remaining_stock(queue, history, language=None):
    posts = queue.get("posts", []) if isinstance(queue, dict) else []
    used_ids = {
        entry.get("post_id")
        for entry in (history or [])
        if isinstance(entry, dict) and entry.get("post_id")
    }
    if language:
        return sum(
            1 for p in posts
            if isinstance(p, dict) and p.get("language") == language and p.get("id") not in used_ids
        )

    languages = sorted({p.get("language") for p in posts if isinstance(p, dict) and p.get("language")})
    if languages:
        return {
            lang: sum(
                1 for p in posts
                if isinstance(p, dict) and p.get("language") == lang and p.get("id") not in used_ids
            )
            for lang in languages
        }
    return {
        "default": sum(1 for p in posts if isinstance(p, dict) and p.get("id") not in used_ids)
    }


def pick_language(queue, history, now):
    """Pick the language with stock left that has been posted least in the last 24 hours."""
    remaining = {lang: n for lang, n in count_remaining_stock(queue, history).items() if lang != "default" and n > 0}
    if not remaining:
        return None
    recent = dict.fromkeys(remaining, 0)
    for entry in history or []:
        posted = parse_iso_timestamp(entry.get("published_at"))
        if entry.get("target") == "youtube" and entry.get("language") in recent:
            if posted is not None and now - posted < timedelta(hours=24):
                recent[entry["language"]] += 1
    return min(remaining, key=lambda lang: (recent[lang], -remaining[lang], lang))


def _settled_persona_scores(metrics, candidate_ids_by_persona, now_dt, settling_days):
    if not isinstance(metrics, dict) or not isinstance(metrics.get("videos"), dict):
        return {persona: None for persona in candidate_ids_by_persona}
    buckets = {persona: [] for persona in candidate_ids_by_persona}
    id_to_persona = {}
    for persona, pids in candidate_ids_by_persona.items():
        for pid in pids:
            id_to_persona[pid] = persona
    for info in metrics["videos"].values():
        if not isinstance(info, dict):
            continue
        if not _is_video_settled(info, now_dt, settling_days):
            continue
        pid = info.get("post_id")
        persona = id_to_persona.get(pid)
        if persona is None:
            continue
        score = _video_weighted_score(
            int(info.get("views", 0) or 0),
            int(info.get("likes", 0) or 0),
            int(info.get("comments", 0) or 0),
            avg_view_pct=info.get("avg_view_pct"),
            subscribers_gained=int(info.get("subscribers_gained", 0) or 0),
            attributed_installs=int(info.get("attributed_installs", 0) or 0),
        )
        buckets[persona].append(score)
    return {
        persona: (sum(vals) / len(vals) if vals else None)
        for persona, vals in buckets.items()
    }


def balance_characters(unposted, posts, posted_counts):
    """For a game filmed with several characters, keep the unposted clips of the one posted least so far."""
    posted = {}
    for post in posts:
        if post.get("character"):
            posted[post["character"]] = posted.get(post["character"], 0) + posted_counts[post["id"]]
    waiting = sorted({p["character"] for p in unposted if p.get("character")})
    if not waiting:
        return unposted
    least = min(waiting, key=posted.get)
    return [p for p in unposted if p.get("character") in (None, least)]


def select_next_post(
    queue,
    history,
    metrics=None,
    requested_id=None,
    language=None,
    repeat_policy="never",
    max_cycles=None,
    now=None,
    settling_days=DEFAULT_SETTLING_DAYS,
    explore_every=DEFAULT_EXPLORE_EVERY,
):
    posts = queue.get("posts", []) if isinstance(queue, dict) else []
    if not posts:
        raise SystemExit("No posts configured in queue.")

    now_dt = now or datetime.now(timezone.utc)
    posted_counts = {post["id"]: 0 for post in posts if isinstance(post, dict) and post.get("id")}
    post_by_id = {post["id"]: post for post in posts if isinstance(post, dict) and post.get("id")}

    for entry in history or []:
        if not isinstance(entry, dict):
            continue
        pid = entry.get("post_id")
        if pid in posted_counts:
            posted_counts[pid] += 1

    if requested_id:
        if requested_id in post_by_id:
            return post_by_id[requested_id], posted_counts[requested_id]
        raise SystemExit(f"Post id not found: {requested_id}")

    candidates = [p for p in posts if isinstance(p, dict) and p.get("id")]
    if language:
        candidates = [p for p in candidates if p.get("language") == language]
        if not candidates:
            return None, 0

    # Scope history for recency/persona-alternation to the active candidate pool (e.g. active language)
    candidate_ids = {p["id"] for p in candidates}
    scoped_history = [
        entry for entry in (history or [])
        if isinstance(entry, dict) and entry.get("post_id") in candidate_ids
    ]
    last_posted_id = scoped_history[-1].get("post_id") if scoped_history else None
    last_persona = scoped_history[-1].get("persona") if scoped_history else None
    if last_posted_id and not last_persona and last_posted_id in post_by_id:
        last_persona = _post_persona(post_by_id[last_posted_id])

    unposted = [p for p in candidates if posted_counts[p["id"]] == 0]
    unposted = balance_characters(unposted, candidates, posted_counts)
    if unposted:
        # Group unposted candidates by persona/angle and alternate + explore/exploit using settled metrics
        personas_available = sorted({_post_persona(p) or "" for p in unposted})
        if len(personas_available) > 1 and last_persona in personas_available:
            eligible_personas = [p for p in personas_available if p != last_persona]
        else:
            eligible_personas = personas_available

        all_ids_by_persona = {}
        for p in candidates:
            key = _post_persona(p) or ""
            all_ids_by_persona.setdefault(key, set()).add(p["id"])

        history_count_by_persona = {key: 0 for key in eligible_personas}
        for entry in scoped_history:
            pid = entry.get("post_id")
            p_obj = post_by_id.get(pid)
            key = (_post_persona(p_obj) if p_obj else entry.get("persona")) or ""
            if key in history_count_by_persona:
                history_count_by_persona[key] += 1

        settled_scores = _settled_persona_scores(
            metrics,
            {key: all_ids_by_persona.get(key, set()) for key in eligible_personas},
            now_dt,
            settling_days,
        )
        exploring = (
            explore_every > 0 and len(scoped_history) % explore_every == 0
        ) or any(val is None for val in settled_scores.values())

        if exploring:
            chosen_persona = min(eligible_personas, key=lambda name: (history_count_by_persona[name], name))
        else:
            chosen_persona = max(eligible_personas, key=lambda name: (settled_scores[name], name))

        chosen = next(p for p in unposted if (_post_persona(p) or "") == chosen_persona)
        return chosen, 0

    # All candidates have been posted at least once
    policy = str(repeat_policy or "never").strip().lower()
    if policy == "never":
        return None, 0

    eligible_repeats = candidates
    if max_cycles is not None:
        eligible_repeats = [p for p in candidates if posted_counts[p["id"]] < int(max_cycles)]
        if not eligible_repeats:
            return None, 0

    ranked = sorted(
        eligible_repeats,
        key=lambda p: (
            1 if p["id"] == last_posted_id else 0,
            1 if last_persona and _post_persona(p) == last_persona else 0,
            posted_counts[p["id"]] / score_post(p, metrics, now=now_dt, settling_days=settling_days),
            posted_counts[p["id"]],
        ),
    )
    chosen = ranked[0]
    return chosen, posted_counts[chosen["id"]]


def format_audience_summary(queue, history, metrics, now=None, settling_days=DEFAULT_SETTLING_DAYS):
    now_dt = now or datetime.now(timezone.utc)
    posts = queue.get("posts", []) if isinstance(queue, dict) else []
    used = {
        entry.get("post_id")
        for entry in (history or [])
        if isinstance(entry, dict) and entry.get("post_id")
    }
    videos = (metrics or {}).get("videos") if isinstance(metrics, dict) else {}
    if not isinstance(videos, dict):
        videos = {}

    groups = sorted({
        (p.get("language") or "-", _post_persona(p) or "default")
        for p in posts
        if isinstance(p, dict)
    })
    lines = [
        "| Language | Audience | Posted | Views | Likes | Settled score | Clips left |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for lang, persona in groups:
        members = {
            p["id"]
            for p in posts
            if isinstance(p, dict)
            and (p.get("language") or "-") == lang
            and (_post_persona(p) or "default") == persona
        }
        posted_count = sum(1 for e in (history or []) if isinstance(e, dict) and e.get("post_id") in members)
        group_videos = [v for v in videos.values() if isinstance(v, dict) and v.get("post_id") in members]
        views = sum(int(v.get("views", 0) or 0) for v in group_videos)
        likes = sum(int(v.get("likes", 0) or 0) for v in group_videos)
        settled = [
            _video_weighted_score(
                int(v.get("views", 0) or 0),
                int(v.get("likes", 0) or 0),
                int(v.get("comments", 0) or 0),
            )
            for v in group_videos
            if _is_video_settled(v, now_dt, settling_days)
        ]
        score_text = str(round(sum(settled) / len(settled))) if settled else "waiting"
        lines.append(
            f"| {lang} | {persona} | {posted_count} | {views} | {likes} | {score_text} | {len(members - used)} |"
        )
    return "\n".join(lines)
