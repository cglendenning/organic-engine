"""Every clip each gameplay bot has made: when, where, and what became of it."""

import json
import os
import platform
from datetime import datetime
from pathlib import Path

from engine.analytics import count_remaining_stock
from engine.config import load_json

# A Firestore document holds at most 1 MiB, which is about this many clips with room to spare.
MOST_CLIPS_SHOWN = 1000
SCHEDULE = "Checks every two hours whether this game needs more clips."


def cloud_mac(version):
    return f"GitHub's cloud, on a macOS {version} Mac"


def this_machine():
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return cloud_mac(platform.mac_ver()[0].split(".")[0])
    return "A local Mac"


def run_url():
    """Link to the workflow run this code is part of, or None on a local machine."""
    run_id = os.environ.get("GITHUB_RUN_ID")
    return f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run_id}" if run_id else None


def log_path(pack):
    return Path(pack["state_dir"]) / "recordings.json"


def add_run(pack, posts, now):
    """Append one finished recording run. Unlike the queue, this log is never trimmed."""
    path = log_path(pack)
    runs = load_json(path, [])
    runs.append({
        "recorded_at": now.isoformat(),
        "where": this_machine(),
        "run_url": run_url(),
        "clips": [{"id": p["id"], "title": p["title"]} for p in posts],
    })
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(runs, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def clips_recorded_since(pack, start):
    runs = load_json(log_path(pack), []) if pack.get("state_dir") else []
    return sum(len(run["clips"]) for run in runs if datetime.fromisoformat(run["recorded_at"]) >= start)


def bot_details(pack):
    """Everything the iPhone app shows about one bot, newest first."""
    runs = load_json(log_path(pack), [])
    posted = {
        e["post_id"]: e for e in pack["history"] if isinstance(e, dict) and e.get("target") == "youtube" and e.get("post_id")
    }
    videos = (pack["metrics"] or {}).get("videos") or {}
    stored = {p["id"]: p for p in pack["queue"].get("posts") or [] if p.get("release_asset") and not p.get("video_deleted")}
    clips = []
    for run in reversed(runs):
        for clip in reversed(run["clips"]):
            post, file = posted.get(clip["id"]), stored.get(clip["id"])
            clips.append({
                "id": clip["id"],
                "title": clip["title"],
                "recorded_at": run["recorded_at"],
                "posted_at": post.get("published_at") if post else None,
                "url": post.get("url") if post else None,
                "views": (videos.get(post.get("video_id")) or {}).get("views") if post else None,
                "video_url": _video_url(file) if file else None,
            })
    return {
        "name": pack["config"].get("name") or pack["config"]["slug"],
        "enabled": pack["config"].get("enabled", True),
        "schedule": SCHEDULE,
        "stores": pack.get("store_report"),
        "ready_to_post": sum(count_remaining_stock(pack["queue"], pack["history"]).values()),
        "clips_recorded": len(clips),
        "clips_posted": sum(1 for c in clips if c["posted_at"]),
        "runs": [
            {k: run[k] for k in ("recorded_at", "where", "run_url")} | {"clips": len(run["clips"])} for run in reversed(runs)
        ],
        "clips": clips[:MOST_CLIPS_SHOWN],
    }


def _video_url(post):
    return f"https://github.com/{post['github_repo']}/releases/download/{post['release_tag']}/{post['release_asset']}"
