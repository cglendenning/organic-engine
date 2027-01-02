"""Answers one question for every app: can we do more volume, and if not, what is the ONE thing stopping it?"""

from datetime import timedelta

from engine.analytics import count_remaining_stock
from engine.pace import advance_pace, last_incident_was_platform_limit, posts_owed, raise_ready_at
from engine.youtube import parse_iso_timestamp

FINISHED_CLIP_SECONDS = 12.0
BOT_WORKFLOW = "Record Gameplay"

# Checked in this order: the first limit that applies is the one to fix before any other matters.
CONSTRAINT_ORDER = (
    "paused",
    "setup",
    "out_of_clips",
    "scheduler",
    "footage",
    "clip_stock",
    "platform_limit",
    "content_incident",
    "proving",
    "top_pace",
    "store_hold",
)


def footage_summary(posts, sources=None):
    """Measure how often rendered posts reuse the same seconds of source footage.

    Returns None when no post is cut from source footage (pre-rendered clips are each their own footage).
    """
    source_paths = sources if isinstance(sources, dict) else {}
    spans = {}
    used_seconds = 0.0
    finished_clips = 0
    for post in posts or []:
        if isinstance(post, dict) and not post.get("segments"):
            finished_clips += 1
        for seg in (post.get("segments") or []) if isinstance(post, dict) else []:
            ref = seg.get("source") or post.get("source") or "default"
            start, dur = float(seg["start"]), float(seg["dur"])
            spans.setdefault(source_paths.get(ref, ref), []).append((start, start + dur))
            used_seconds += dur
    if used_seconds <= 0:
        return None

    # A finished clip carries its own footage, so it dilutes reuse instead of adding to it.
    used_seconds += finished_clips * FINISHED_CLIP_SECONDS
    distinct_seconds = finished_clips * FINISHED_CLIP_SECONDS
    for intervals in spans.values():
        covered_to = 0.0
        for start, end in sorted(intervals):
            distinct_seconds += max(0.0, end - max(start, covered_to))
            covered_to = max(covered_to, end)
    return {
        "used_seconds": round(used_seconds, 1),
        "distinct_seconds": round(distinct_seconds, 1),
        "reuse": round(used_seconds / distinct_seconds, 1),
    }


def unposted(queue, history):
    used = {e.get("post_id") for e in history or [] if isinstance(e, dict)}
    posts = queue.get("posts", []) if isinstance(queue, dict) else []
    return [p for p in posts if isinstance(p, dict) and p.get("id") not in used]


def footage_hold(queue, history, config, pace_cfg):
    """Return the footage summary when unposted clips repeat footage too much to post faster, else None."""
    limit = pace_cfg["max_footage_reuse"]
    if limit is None:
        return None
    summary = footage_summary(unposted(queue, history), config.get("sources"))
    return summary if summary and summary["reuse"] > limit else None


def footage_hold_note(summary, pace_cfg):
    return (
        f"Holding: unposted clips reuse the same {summary['distinct_seconds']:.0f} seconds of footage "
        f"{summary['reuse']:.0f} times over (limit {pace_cfg['max_footage_reuse']:.0f}). Add new gameplay recordings."
    )


def _clip_shortage(kind, title, detail, config):
    if config.get("bot"):
        return _constraint(
            kind, title, detail,
            "Nothing to do. The gameplay bot records more by itself and retries when a recording fails.",
            needs_you=False,
        )
    return _constraint(kind, title, detail, _clip_source_fix(config))


def _clip_source_fix(config):
    footage = config.get("footage")
    repo = (config.get("source_repo") or {}).get("repo")
    if footage and repo:
        folder = footage[-1].rsplit("/", 1)[0]
        return f"Add new gameplay recordings (.mp4) to {folder} in {repo}. The engine cuts them into clips itself."
    media = config.get("media") or {}
    if media.get("github_repo"):
        return f"Upload a new clip batch to the {media.get('github_release')} release of {media['github_repo']}."
    return "Add new posts to this app's queue."


def _constraint(kind, title, detail, fix, needs_you=True):
    return {"kind": kind, "title": title, "detail": detail, "fix": fix, "needs_you": needs_you}


def _find_constraint(config, queue, history, posted_items, publish_times, pace_state, pace_cfg, lint_errors, now, store_hold=None):
    slug = config.get("slug")
    rate = int(pace_state["rate"])
    if pace_state.get("paused"):
        return _constraint(
            "paused", "Posting is paused", str(pace_state["paused"]),
            f"Fix the problem on the channel, then run Organic Hub Publisher for {slug} with resume checked.",
        )
    if lint_errors:
        return _constraint("setup", "The app's setup is broken", lint_errors[0], "Correct this setup error.")

    remaining = count_remaining_stock(queue, history)
    left = sum(remaining.values())
    if left == 0 and pace_cfg["repeat_policy"] == "never":
        if store_hold:
            if store_hold.get("kind") == "re_recording_stores":
                return _constraint(
                    "store_hold", "Not yet — updating clips for stores",
                    f"{store_hold['reason']}.",
                    "Nothing to do. The gameplay bot records updated clips by itself.",
                    needs_you=False,
                )
            ready = int(store_hold.get("clips_ready") or 0)
            ver = f"v{store_hold['clip_version']}" if store_hold.get("clip_version") else "the release"
            return _constraint(
                "store_hold", "Not yet — waiting for store release",
                f"{ready} clips are ready. {store_hold['reason']}.",
                f"Nothing to do. Posting starts automatically at {rate}/day once {ver} is live.",
                needs_you=False,
            )
        if config.get("bot"):
            return _constraint(
                "out_of_clips", "Out of clips", "Every clip has been posted and the gameplay bot has not added more.",
                f"{BOT_WORKFLOW} keeps retrying by itself. If this lasts a day, ask Claude to fix it.",
            )
        return _constraint("out_of_clips", "Out of clips", "Every clip has been posted.", _clip_source_fix(config))

    if pace_cfg["spread"]:
        owed = posts_owed(rate, publish_times, now)
        if owed > pace_cfg["max_posts_per_run"]:
            return _constraint(
                "scheduler", "Scheduled runs are too far apart",
                f"{owed} posts are overdue and one run publishes at most {pace_cfg['max_posts_per_run']}.",
                f"Run Organic Hub Publisher for {slug} now. If this repeats, raise max_posts_per_run in apps.json.",
            )

    hold = footage_hold(queue, history, config, pace_cfg)
    if hold:
        return _clip_shortage(
            "footage", "Not enough fresh gameplay footage",
            f"Unposted clips reuse the same {hold['distinct_seconds']:.0f} seconds of footage {hold['reuse']:.0f} "
            "times over. Posting them faster looks like spam and risks the channel.",
            config,
        )

    top = pace_cfg["rates"][-1]
    if rate >= top:
        return _constraint(
            "top_pace", f"No — at the {rate}/day YouTube cap",
            f"Each active channel posts {rate} a day. YouTube bans high volumes of similar automated clips, and losing one "
            "channel can cost all of them.",
            "To do more volume, add another platform or game, or raise the cap on a game that brings clicks.",
            needs_you=False,
        )

    _, note = advance_pace(pace_state, posted_items, remaining, pace_cfg, now=now)
    if note.startswith("Holding"):
        return _clip_shortage("clip_stock", "Not enough clips in stock", note, config)
    if int(pace_state["ceiling"]) <= rate:
        problem = str((pace_state.get("events") or [{}])[-1].get("problem") or "an earlier incident")
        if last_incident_was_platform_limit(pace_state) and pace_cfg["ceiling_retry_days"] is not None:
            return _constraint(
                "platform_limit", "YouTube pushed back on the faster pace", problem,
                f"Nothing to do. The engine retries the faster pace {pace_cfg['ceiling_retry_days']} days after it slowed.",
                needs_you=False,
            )
        return _constraint(
            "content_incident", "An earlier incident capped the pace", problem,
            f"Review that video, then run Organic Hub Publisher for {slug} with resume checked.",
        )
    ready_at = raise_ready_at(pace_state, pace_cfg)
    if pace_cfg["enabled"] and ready_at and now < ready_at:
        note = (
            f"This is our own safety rule, not a YouTube limit. A channel keeps one pace for {pace_cfg['clean_days']} "
            "days before going faster, so trouble shows up while few clips are at risk."
        )
    return _constraint(
        "proving", "Waiting out our own safety check", note,
        "Nothing to do. The engine raises the pace by itself when the channel stays healthy.", needs_you=False,
    )


def _clips_showing(history, metrics, since):
    """(clips YouTube still shows, clips posted) since `since`, as of the last time view counts were read."""
    checked_at = parse_iso_timestamp((metrics or {}).get("updated_at"))
    if not since or not checked_at:
        return 0, 0
    posted = [
        e["video_id"] for e in history or []
        if isinstance(e, dict) and e.get("video_id") and e.get("target") == "youtube"
        and since <= (parse_iso_timestamp(e.get("published_at")) or checked_at) < checked_at
    ]
    # Reading the counts returns no entry for a removed video.
    videos = [(metrics.get("videos") or {}).get(video_id) or {} for video_id in posted]
    showing = [
        v for v in videos
        if v.get("privacy_status") == "public" and v.get("upload_status") not in ("rejected", "failed", "deleted")
    ]
    return len(showing), len(posted)


def _evidence_facts(queue, history, publish_times, pace_state, pace_cfg, metrics, clips_recorded, now, store_hold=None):
    """The numbers behind an app's diagnosis, measured fresh every time."""
    rate = int(pace_state["rate"])
    since, ready_at = parse_iso_timestamp(pace_state.get("since")), raise_ready_at(pace_state, pace_cfg)
    next_rate = min((r for r in pace_cfg["rates"] if r > rate), default=None)
    showing, checked = _clips_showing(history, metrics, since)
    return {
        "next_rate": next_rate,
        "ready_at": ready_at.isoformat() if ready_at and ready_at > now else None,
        "posted_24h": sum(1 for t in publish_times if now - t < timedelta(hours=24)),
        "clips_showing": showing,
        "clips_checked": checked,
        "checked_at": (metrics or {}).get("updated_at"),
        "clips_left": sum(count_remaining_stock(queue, history).values()),
        "clips_needed": pace_cfg["stock_days"] * next_rate if next_rate else None,
        "clips_recorded_24h": clips_recorded,
        "store_hold_clips": int(store_hold.get("clips_ready") or 0) if store_hold else 0,
        "store_hold_reason": store_hold.get("reason") if store_hold else None,
    }


def diagnose_app(
    config, queue, history, posted_items, publish_times, pace_state, pace_cfg, lint_errors, now,
    metrics=None, clips_recorded=0, store_hold=None,
):
    found = _find_constraint(
        config, queue, history, posted_items, publish_times, pace_state, pace_cfg, lint_errors, now,
        store_hold=store_hold,
    )
    return dict(
        found,
        slug=config.get("slug"),
        app_name=config.get("name") or config.get("slug"),
        posts_per_day=0 if found["kind"] in ("paused", "setup", "out_of_clips", "store_hold") else int(pace_state["rate"]),
        max_posts_per_day=int(pace_cfg["rates"][-1]),
        facts=_evidence_facts(
            queue, history, publish_times, pace_state, pace_cfg, metrics, clips_recorded, now, store_hold=store_hold
        ),
    )


def _store_hold_line(d):
    reason = d["facts"].get("store_hold_reason") or "waiting for store release"
    reason_lc = reason[0].lower() + reason[1:]
    ready = d["facts"].get("store_hold_clips") or 0
    return f"{d['app_name']} has {ready} clips ready, {reason_lc} — adds {d['max_posts_per_day']}/day automatically when live."


def _evidence(held, kind, all_diagnoses=None):
    """Say in plain words what was measured across the apps held back by one constraint."""
    def add(text, at=None):
        lines.append({"text": text, "at": at})

    lines = []
    all_apps = all_diagnoses or held
    facts = [d["facts"] for d in held]
    waiting_store = [d for d in all_apps if d["kind"] == "store_hold"]

    if kind == "top_pace":
        active_count = len(held)
        games_word = "game" if active_count == 1 else "games"
        posted_24h = sum(f["posted_24h"] for f in facts)
        active_cap = sum(d["posts_per_day"] for d in held)
        add(f"{posted_24h} clips went out in the last 24 hours across {active_count} active {games_word} ({active_cap}/day cap).")
        total_left = sum(f["clips_left"] for f in facts)
        low = min(held, key=lambda d: d["facts"]["clips_left"] / max(1, d["posts_per_day"]))
        low_left = low["facts"]["clips_left"]
        runway = low_left / max(1, low["posts_per_day"])
        stock_note = "Clip stock is healthy" if runway >= 2.0 else "Clip stock is tight"
        add(
            f"{stock_note}: {total_left} ready across {active_count} active {games_word} "
            f"(lowest: {low['app_name']} with {low_left}, {runway:.1f} days of runway)."
        )
        recorded_24h = sum(d["facts"]["clips_recorded_24h"] for d in all_apps)
        add(f"Bots recorded {recorded_24h} clips in the last 24 hours (active channels use {active_cap}/day).")
        for d in waiting_store:
            add(_store_hold_line(d))
        return lines

    if kind == "store_hold":
        for d in held:
            add(_store_hold_line(d))
        add(f"{sum(d['facts']['posted_24h'] for d in all_apps)} clips went out in the last 24 hours.")
        return lines

    if kind == "proving":
        checked = [f for f in facts if f["clips_checked"]]
        if checked:
            add(
                f"YouTube is still showing {sum(f['clips_showing'] for f in checked)} of the "
                f"{sum(f['clips_checked'] for f in checked)} clips posted at this pace. Checked",
                min(f["checked_at"] for f in checked),
            )
    add(f"{sum(f['posted_24h'] for f in facts)} clips went out in the last 24 hours.")

    growing = [d for d in held if d["facts"]["clips_needed"]]
    if growing:
        short = [d for d in growing if d["facts"]["clips_left"] < d["facts"]["clips_needed"]]
        low = min(growing, key=lambda d: d["facts"]["clips_left"] / d["facts"]["clips_needed"])
        opening = "Clips are also short." if short else "Clips are not what is stopping us."
        add(
            f"{opening} {low['app_name']} has the fewest for its next step: {low['facts']['clips_left']} ready, "
            f"{low['facts']['clips_needed']} needed."
        )
        add(
            f"The bots recorded {sum(f['clips_recorded_24h'] for f in facts)} clips in the last 24 hours. "
            f"The next step uses {sum(d['facts']['next_rate'] for d in growing)} a day."
        )
    waiting = sorted((d for d in growing if d["facts"]["ready_at"]), key=lambda d: d["facts"]["ready_at"])
    if kind == "proving" and waiting:
        first, last = waiting[0], waiting[-1]
        add(
            f"{first['app_name']} can go from {first['posts_per_day']} to {first['facts']['next_rate']} a day on",
            first["facts"]["ready_at"],
        )
        if last is not first:
            add(f"{last['app_name']} is the last, on", last["facts"]["ready_at"])
    for d in waiting_store:
        add(_store_hold_line(d))
    return lines


def diagnose_fleet(app_diagnoses, fleet_state=None):
    """Pick the single constraint to fix first across every app."""
    if not app_diagnoses:
        return None
    per_day = sum(d["posts_per_day"] for d in app_diagnoses)
    top = sum(d["max_posts_per_day"] for d in app_diagnoses)
    if fleet_state and fleet_state.get("pause_all"):
        chosen = _constraint(
            "paused", "All posting is paused", str(fleet_state.get("pause_reason") or "Fleet-wide pause is active"),
            "Fix the reported channel, then clear the fleet pause.",
        )
        held = app_diagnoses
        per_day = 0
    else:
        first = min(
            app_diagnoses,
            key=lambda d: (CONSTRAINT_ORDER.index(d["kind"]), d["posts_per_day"] - d["max_posts_per_day"], d["slug"]),
        )
        chosen = {k: first[k] for k in ("kind", "title", "detail", "fix", "needs_you")}
        # Only apps the same words describe: some details and fixes are about one app.
        held = [d for d in app_diagnoses if all(d[k] == chosen[k] for k in ("kind", "detail", "fix"))]
    return dict(
        chosen,
        apps=[d["app_name"] for d in held],
        posts_per_day=per_day,
        max_posts_per_day=top,
        evidence=_evidence(held, chosen["kind"], all_diagnoses=app_diagnoses),
    )
