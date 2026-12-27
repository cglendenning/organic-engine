from datetime import datetime, timedelta, timezone
from statistics import median

from engine.youtube import DEFAULT_ID_TAG_PREFIX, extract_tagged_posts, parse_iso_timestamp

DEFAULT_ADAPTIVE_RATES = [2, 3, 4, 5, 6]
DEFAULT_CLEAN_DAYS = 14
DEFAULT_CLEAN_SHARE = 0.8
DEFAULT_STOCK_DAYS = 14
DEFAULT_REACH_SAMPLE = 10
DEFAULT_REACH_FLOOR = 50
DEFAULT_REACH_DROP_RATIO = 0.4
DEFAULT_SETTLING_DAYS = 4
DEFAULT_CONFIRM_SECONDS = 60
DEFAULT_LOW_STOCK_WARNING = 6
DEFAULT_MAX_DAILY_YOUTUBE = 3

VALID_REPEAT_POLICIES = frozenset({"never", "recycle"})
LIMIT_REASONS = frozenset({"uploadLimitExceeded", "quotaExceeded"})
# A just-uploaded video can be briefly missing from API reads; batches post minutes apart.
NEW_UPLOAD_GRACE = timedelta(minutes=20)
STOP_REASONS = frozenset({
    "channelSuspended",
    "channelClosed",
    "authenticatedUserAccountSuspended",
    "authenticatedUserAccountClosed",
    "forbidden",
})
META_PROBLEM_KEYS = frozenset({"channel", "upload", "reach"})


def _normalize_slots(raw_slots):
    slots = {}
    if isinstance(raw_slots, list):
        for idx, item in enumerate(raw_slots, start=1):
            if not isinstance(item, dict):
                continue
            key = str(item.get("cron") or item.get("name") or "").strip()
            if not key:
                continue
            order = int(item.get("order", idx))
            lang = item.get("language")
            slots[key] = {
                "order": order,
                "language": str(lang).strip() if isinstance(lang, str) and lang.strip() else None,
            }
    elif isinstance(raw_slots, dict):
        for idx, (key, val) in enumerate(raw_slots.items(), start=1):
            cleaned_key = str(key).strip()
            if not cleaned_key:
                continue
            if isinstance(val, dict):
                order = int(val.get("order", idx))
                lang = val.get("language")
                slots[cleaned_key] = {
                    "order": order,
                    "language": str(lang).strip() if isinstance(lang, str) and lang.strip() else None,
                }
            elif isinstance(val, (list, tuple)) and len(val) >= 1:
                order = int(val[0])
                lang = val[1] if len(val) >= 2 else None
                slots[cleaned_key] = {
                    "order": order,
                    "language": str(lang).strip() if isinstance(lang, str) and lang.strip() else None,
                }
    return slots


def resolve_pace_config(config):
    cfg = config if isinstance(config, dict) else {}
    cadence = cfg.get("cadence") if isinstance(cfg.get("cadence"), dict) else {}
    adaptive = cadence.get("adaptive") if isinstance(cadence.get("adaptive"), dict) else {}
    analytics_cfg = cfg.get("analytics") if isinstance(cfg.get("analytics"), dict) else {}

    enabled = bool(adaptive.get("enabled", False))
    max_daily = cadence.get("max_daily_youtube")
    if max_daily is None:
        max_daily = cadence.get("posts_per_day")
    if max_daily is None:
        max_daily = DEFAULT_MAX_DAILY_YOUTUBE
    max_daily = max(1, int(max_daily))

    raw_rates = adaptive.get("rates")
    if enabled:
        if isinstance(raw_rates, list) and raw_rates:
            rates = sorted({max(1, int(r)) for r in raw_rates})
        else:
            rates = list(DEFAULT_ADAPTIVE_RATES)
    else:
        rates = [max_daily]

    raw_slots = adaptive.get("slots") if "slots" in adaptive else cadence.get("slots")
    slots = _normalize_slots(raw_slots)

    repeat_policy = str(cadence.get("repeat_policy") or "never").strip().lower()
    if repeat_policy not in VALID_REPEAT_POLICIES:
        repeat_policy = "never"

    raw_max_cycles = cadence.get("max_cycles")
    max_cycles = int(raw_max_cycles) if raw_max_cycles is not None else None

    settling_days = adaptive.get("settling_days")
    if settling_days is None:
        settling_days = analytics_cfg.get("settling_days")
    if settling_days is None:
        settling_days = cadence.get("settling_days", DEFAULT_SETTLING_DAYS)

    settling_days = max(0, int(settling_days))

    start_rate = rates[0]
    if enabled and adaptive.get("start_rate") is not None:
        start_rate = int(adaptive["start_rate"])
        if start_rate not in rates:
            raise ValueError(f"cadence.adaptive.start_rate {start_rate} must be one of {rates}")

    retry_days = adaptive.get("ceiling_retry_days")
    max_reuse = adaptive.get("max_footage_reuse")

    return {
        "enabled": enabled,
        "rates": rates,
        "start_rate": start_rate,
        "spread": enabled and bool(adaptive.get("spread", False)),
        "max_posts_per_run": max(1, int(adaptive.get("max_posts_per_run", 1))),
        "reach_settling_hours": int(adaptive.get("reach_settling_hours", settling_days * 24)),
        "ceiling_retry_days": int(retry_days) if retry_days is not None else None,
        "max_footage_reuse": float(max_reuse) if max_reuse is not None else None,
        "clean_days": int(adaptive.get("clean_days", DEFAULT_CLEAN_DAYS)),
        "clean_share": float(adaptive.get("clean_share", DEFAULT_CLEAN_SHARE)),
        "stock_days": int(adaptive.get("stock_days", DEFAULT_STOCK_DAYS)),
        "reach_sample": int(adaptive.get("reach_sample", DEFAULT_REACH_SAMPLE)),
        "reach_floor": int(adaptive.get("reach_floor", DEFAULT_REACH_FLOOR)),
        "reach_drop_ratio": float(adaptive.get("reach_drop_ratio", DEFAULT_REACH_DROP_RATIO)),
        "settling_days": settling_days,
        "confirm_seconds": max(0, int(adaptive.get("confirm_seconds", cadence.get("confirm_seconds", DEFAULT_CONFIRM_SECONDS)))),
        "low_stock_warning": max(0, int(adaptive.get("low_stock_warning", cadence.get("low_stock_warning", DEFAULT_LOW_STOCK_WARNING)))),
        "repeat_policy": repeat_policy,
        "max_cycles": max_cycles,
        "slots": slots,
    }


def init_pace_state(pace_cfg, videos=(), long_uploads=None, id_tag_prefix=DEFAULT_ID_TAG_PREFIX, history=(), now=None):
    now_dt = now or datetime.now(timezone.utc)
    rates = pace_cfg["rates"]
    base_rate = pace_cfg["start_rate"]

    posts = []
    seen_vids = set()
    for item in extract_tagged_posts(videos, id_tag_prefix=id_tag_prefix):
        vid = item.get("video_id")
        if vid and vid not in seen_vids:
            seen_vids.add(vid)
            posts.append({
                "video_id": vid,
                "post_id": item.get("post_id"),
                "rate": base_rate,
                "expected_privacy": "public",
                "published_at": item.get("published_at"),
            })
    for entry in history or []:
        if not isinstance(entry, dict) or entry.get("target") != "youtube":
            continue
        vid = entry.get("video_id")
        if vid and vid not in seen_vids:
            seen_vids.add(vid)
            posts.append({
                "video_id": vid,
                "post_id": entry.get("post_id"),
                "rate": base_rate,
                "expected_privacy": entry.get("privacy") or "public",
                "published_at": entry.get("published_at"),
            })

    return {
        "schema_version": 1,
        "rate": base_rate,
        "since": now_dt.isoformat(),
        "ceiling": rates[-1],
        "paused": None,
        "long_uploads": long_uploads,
        "posts": posts,
        "handled": [],
        "events": [],
    }


def normalize_pace_state(raw, pace_cfg, videos=(), long_uploads=None, id_tag_prefix=DEFAULT_ID_TAG_PREFIX, history=(), now=None):
    if not isinstance(raw, dict) or "rate" not in raw:
        return init_pace_state(
            pace_cfg,
            videos=videos,
            long_uploads=long_uploads,
            id_tag_prefix=id_tag_prefix,
            history=history,
            now=now,
        )
    now_dt = now or datetime.now(timezone.utc)
    rates = pace_cfg["rates"]
    state = {
        "schema_version": 1,
        "rate": int(raw.get("rate", rates[0])),
        "since": raw.get("since") or now_dt.isoformat(),
        "ceiling": int(raw.get("ceiling", rates[-1])),
        "paused": raw.get("paused"),
        "long_uploads": raw.get("long_uploads") if raw.get("long_uploads") is not None else long_uploads,
        "posts": [],
        "handled": list(raw.get("handled") or []),
        "events": list(raw.get("events") or []),
    }
    # A channel with no incident on record adopts the configured pace instead of a saved, older limit.
    if pace_cfg["enabled"] and not state["paused"] and not state["events"]:
        state["ceiling"] = rates[-1]
        if state["rate"] < pace_cfg["start_rate"]:
            state["rate"] = pace_cfg["start_rate"]
            state["since"] = now_dt.isoformat()
    seen_vids = set()
    for p in raw.get("posts") or []:
        if not isinstance(p, dict):
            continue
        vid = p.get("video_id") or p.get("video")
        if vid and vid not in seen_vids:
            seen_vids.add(vid)
            state["posts"].append({
                "video_id": vid,
                "post_id": p.get("post_id"),
                "rate": int(p.get("rate", state["rate"])),
                "expected_privacy": p.get("expected_privacy") or "public",
                "published_at": p.get("published_at"),
            })
    # Ensure any YouTube history entries not yet in pace.posts are tracked for violation detection
    for entry in history or []:
        if not isinstance(entry, dict) or entry.get("target") != "youtube":
            continue
        vid = entry.get("video_id")
        if vid and vid not in seen_vids:
            seen_vids.add(vid)
            state["posts"].append({
                "video_id": vid,
                "post_id": entry.get("post_id"),
                "rate": state["rate"],
                "expected_privacy": entry.get("privacy") or "public",
                "published_at": entry.get("published_at"),
            })
    return state


def resolve_slot(pace_cfg, slot_key):
    slots = pace_cfg.get("slots") or {}
    key = str(slot_key or "").strip()
    if key not in slots:
        raise ValueError(f"Unknown schedule slot: {slot_key!r}")
    return slots[key]


def is_slot_due(state, pace_cfg, slot_key):
    slot = resolve_slot(pace_cfg, slot_key)
    return slot["order"] <= int(state["rate"])


def raise_ready_at(state, pace_cfg):
    """When the current pace has run long enough to go faster."""
    since = parse_iso_timestamp(state.get("since"))
    return since + timedelta(days=pace_cfg["clean_days"]) if since else None


def posts_owed(rate, publish_times, now):
    """Posts owed since the last one, uncapped by batch size, at `rate` posts per rolling 24 hours."""
    if not publish_times:
        return 1
    elapsed_hours = (now - max(publish_times)).total_seconds() / 3600
    last_day = sum(1 for t in publish_times if now - t < timedelta(hours=24))
    return max(0, min(int(elapsed_hours * int(rate) / 24), int(rate) - last_day))


def detect_violations(state, videos, long_uploads, now=None):
    now_dt = now or datetime.now(timezone.utc)
    found = {}
    visible = {v["id"]: v for v in (videos or []) if isinstance(v, dict) and v.get("id")}
    handled = set(state.get("handled") or [])

    for post in state.get("posts") or []:
        vid = post.get("video_id")
        if not vid:
            continue
        expected_privacy = post.get("expected_privacy") or "public"
        video = visible.get(vid)
        if video is None:
            posted = parse_iso_timestamp(post.get("published_at"))
            if posted is None or now_dt - posted >= NEW_UPLOAD_GRACE:
                found[vid] = "was removed"
        else:
            status = video.get("status") or {}
            if status.get("uploadStatus") == "rejected":
                reason = status.get("rejectionReason") or "no reason given"
                found[vid] = f"was rejected: {reason}"
            elif expected_privacy == "public" and status.get("privacyStatus") != "public":
                found[vid] = "is hidden from the public"

    problems = {key: text for key, text in found.items() if key not in handled}
    if long_uploads == "disallowed" and state.get("long_uploads") in ("allowed", "eligible"):
        problems["channel"] = "lost a permission that YouTube withdraws after a strike"
    return problems


def detect_reach_drop(state, videos, pace_cfg, id_tag_prefix=DEFAULT_ID_TAG_PREFIX, now=None):
    if not pace_cfg.get("enabled"):
        return False
    now_dt = now or datetime.now(timezone.utc)
    current_rate = int(state["rate"])
    if current_rate <= pace_cfg["rates"][0]:
        return False

    rate_of = {p["video_id"]: int(p["rate"]) for p in (state.get("posts") or []) if p.get("video_id")}
    settling_delta = timedelta(hours=pace_cfg["reach_settling_hours"])
    tagged_by_vid = {
        item["video_id"]: item
        for item in extract_tagged_posts(videos, id_tag_prefix=id_tag_prefix)
        if item.get("video_id")
    }

    now_views = []
    before_views = []
    for video in videos or []:
        vid = video.get("id")
        if not vid or vid not in rate_of:
            continue
        tagged = tagged_by_vid.get(vid)
        if tagged:
            pub_dt = tagged["published_dt"]
            views = tagged["views"]
        else:
            pub_dt = parse_iso_timestamp((video.get("snippet") or {}).get("publishedAt"))
            views = int((video.get("statistics") or {}).get("viewCount", 0) or 0)
        if pub_dt is None or (now_dt - pub_dt) < settling_delta:
            continue
        if rate_of[vid] == current_rate:
            now_views.append(views)
        elif rate_of[vid] < current_rate:
            before_views.append(views)

    sample = pace_cfg["reach_sample"]
    if min(len(now_views), len(before_views)) < sample:
        return False
    before_med = median(before_views)
    return before_med >= pace_cfg["reach_floor"] and median(now_views) < pace_cfg["reach_drop_ratio"] * before_med


def step_back(state, problems, pace_cfg, now=None):
    now_dt = now or datetime.now(timezone.utc)
    handled = sorted(set(state.get("handled") or []) | (set(problems.keys()) - META_PROBLEM_KEYS))
    changed = dict(state, since=now_dt.isoformat(), handled=handled)
    if "channel" in problems:
        changed["long_uploads"] = "disallowed"

    note = "; ".join(f"{key} {text}" for key, text in sorted(problems.items()))
    rates = pace_cfg["rates"]
    lower = [r for r in rates if r < int(state["rate"])] if pace_cfg.get("enabled") else []
    if lower:
        changed["rate"] = lower[-1]
        changed["ceiling"] = lower[-1]
    else:
        changed["ceiling"] = rates[0]
        changed["paused"] = f"a problem at the lowest pace: {note}"

    changed["events"] = list(state.get("events") or []) + [{
        "at": now_dt.isoformat(),
        "rate": int(state["rate"]),
        "problem": note,
    }]
    return changed


def pause_pace(state, reason, now=None):
    now_dt = now or datetime.now(timezone.utc)
    return dict(
        state,
        paused=str(reason),
        events=list(state.get("events") or []) + [{
            "at": now_dt.isoformat(),
            "rate": int(state["rate"]),
            "problem": str(reason),
        }],
    )


def resume_pace(state, problems, long_uploads, pace_cfg, now=None):
    now_dt = now or datetime.now(timezone.utc)
    handled = sorted(set(state.get("handled") or []) | (set((problems or {}).keys()) - {"channel"}))
    return dict(
        state,
        paused=None,
        rate=pace_cfg["rates"][0],
        ceiling=pace_cfg["rates"][-1],
        since=now_dt.isoformat(),
        long_uploads=long_uploads,
        handled=handled,
    )


def record_pace_post(state, video_id, post_id=None, expected_privacy="public", published_at=None):
    posts = list(state.get("posts") or [])
    if any(p.get("video_id") == video_id for p in posts):
        return dict(state)
    posts.append({
        "video_id": video_id,
        "post_id": post_id,
        "rate": int(state["rate"]),
        "expected_privacy": expected_privacy or "public",
        "published_at": published_at or datetime.now(timezone.utc).isoformat(),
    })
    return dict(state, posts=posts)


def last_incident_was_platform_limit(state):
    """True when the latest incident was only an upload limit or a reach drop, not a content violation."""
    events = state.get("events") or []
    if not events:
        return False
    parts = str(events[-1].get("problem") or "").split("; ")
    return all(part.startswith(("upload ", "reach ")) for part in parts)


def advance_pace(state, posted_items, remaining_by_language, pace_cfg, now=None):
    if not pace_cfg.get("enabled"):
        return state, f"Fixed daily cap ({state['rate']}/day)."

    now_dt = now or datetime.now(timezone.utc)
    rates = pace_cfg["rates"]
    since = parse_iso_timestamp(state.get("since")) or now_dt
    days = (now_dt - since).days

    retry_days = pace_cfg["ceiling_retry_days"]
    if (
        retry_days is not None
        and days >= retry_days
        and int(state["rate"]) >= int(state["ceiling"])
        and int(state["ceiling"]) < rates[-1]
        and last_incident_was_platform_limit(state)
    ):
        state = dict(state, ceiling=min(r for r in rates if r > int(state["ceiling"])))

    higher = [r for r in rates if int(state["rate"]) < r <= int(state["ceiling"])]
    if not higher:
        return state, "This is the highest pace allowed."

    clean_days = pace_cfg["clean_days"]
    if days < clean_days:
        return state, f"{clean_days - days} more clean days before the pace can rise."

    made = sum(
        1 for item in (posted_items or [])
        if item.get("published_dt") is not None and item["published_dt"] >= since
    )
    needed_posts = pace_cfg["clean_share"] * clean_days * int(state["rate"])
    if made < needed_posts:
        return state, f"Only {made} posts since the last change, too few to judge this pace."

    next_rate = higher[0]
    if pace_cfg["repeat_policy"] == "never":
        slots = {} if pace_cfg["spread"] else (pace_cfg.get("slots") or {})
        stock_days = pace_cfg["stock_days"]
        if slots and remaining_by_language:
            for lang in sorted(remaining_by_language.keys()):
                daily = sum(
                    1 for slot in slots.values()
                    if slot["order"] <= next_rate and slot.get("language") == lang
                )
                if daily > 0 and remaining_by_language[lang] < stock_days * daily:
                    return (
                        state,
                        f"Holding: {remaining_by_language[lang]} {lang} clips left, "
                        f"{stock_days * daily} needed for {next_rate} a day. Add a new batch.",
                    )
        elif remaining_by_language:
            total_left = sum(remaining_by_language.values())
            if total_left < stock_days * next_rate:
                return (
                    state,
                    f"Holding: {total_left} clips left, {stock_days * next_rate} needed for "
                    f"{next_rate} a day. Add a new batch.",
                )

    raised = dict(state, rate=next_rate, since=now_dt.isoformat())
    return raised, f"Raised to {next_rate} a day after {days} clean days."
