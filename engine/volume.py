"""Answers one question for every app: can we do more volume, and if not, what is the ONE thing stopping it?"""

from engine.analytics import count_remaining_stock
from engine.pace import advance_pace, last_incident_was_platform_limit, posts_owed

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
            f"Nothing to do. The gameplay bot is recording new clips. If this stays, open the last failed {BOT_WORKFLOW} "
            "run on GitHub.",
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


def _find_constraint(config, queue, history, posted_items, publish_times, pace_state, pace_cfg, lint_errors, now):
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
        if config.get("bot"):
            return _constraint(
                "out_of_clips", "Out of clips", "Every clip has been posted and the gameplay bot has not added more.",
                f"Open the last failed {BOT_WORKFLOW} run on GitHub and fix what stopped it.",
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
            "top_pace", "This channel is at its top pace", f"It posts {rate} a day, the most this engine allows.",
            "Add a second platform for this app.",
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
    return _constraint(
        "proving", "Proving the current pace is safe", note,
        "Nothing to do. The engine raises the pace by itself when the channel stays healthy.", needs_you=False,
    )


def diagnose_app(config, queue, history, posted_items, publish_times, pace_state, pace_cfg, lint_errors, now):
    found = _find_constraint(
        config, queue, history, posted_items, publish_times, pace_state, pace_cfg, lint_errors, now
    )
    return dict(
        found,
        slug=config.get("slug"),
        app_name=config.get("name") or config.get("slug"),
        posts_per_day=0 if found["kind"] in ("paused", "setup", "out_of_clips") else int(pace_state["rate"]),
        max_posts_per_day=int(pace_cfg["rates"][-1]),
    )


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
        affected = [d["app_name"] for d in app_diagnoses]
        per_day = 0
    else:
        first = min(
            app_diagnoses,
            key=lambda d: (CONSTRAINT_ORDER.index(d["kind"]), d["posts_per_day"] - d["max_posts_per_day"], d["slug"]),
        )
        chosen = {k: first[k] for k in ("kind", "title", "detail", "fix", "needs_you")}
        affected = [first["app_name"]]  # The detail and fix describe this app only.
    return dict(chosen, apps=affected, posts_per_day=per_day, max_posts_per_day=top)
