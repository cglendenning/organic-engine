"""Tells the iPhone app what each gameplay bot is doing right now.

Status lives beside the snapshot in its own Firestore document, so a full sync never erases it.
"""

import argparse
import contextlib
import json
import os
import subprocess
import threading
import urllib.parse
from datetime import datetime, timezone

from engine.bot_history import cloud_mac, run_url, this_machine
from engine.firestore_sync import (
    load_read_key,
    load_service_account,
    mint_service_account_token,
    write_firestore_document,
)
from engine.registry import DEFAULT_REGISTRY_FILE, load_registry

MAX_ATTEMPTS = 3
REPORT_EVERY_SECONDS = 20


def status(name, state, text, now=None, where="GitHub's cloud"):
    now = now or datetime.now(timezone.utc)
    return {
        "name": name, "state": state, "text": text, "updated_at": now.isoformat(), "where": where, "run_url": run_url(),
    }


def waiting_text(count, attempt):
    text = f"{_clips(count)} to record. Waiting for a free Mac in GitHub's cloud."
    return text if attempt <= 1 else f"{text} Try {attempt} of {MAX_ATTEMPTS}."


def progress_text(filmed, finishing, count):
    if finishing:
        return f"Finishing clip {min(finishing, count)} of {count}."
    return f"Filming clip {min(filmed + 1, count)} of {count}."


def result(job, name, count, attempt, now=None):
    """Status for one finished recording job, or None while GitHub has nothing to say about it."""
    if job["conclusion"] == "success":
        where = cloud_mac(job["labels"][0].split("-")[-1]) if job.get("labels") else "GitHub's cloud"
        return status(name, "done", f"Added {_clips(count, new=True)}.", now, where)
    # A job GitHub never gave a machine has no steps.
    problem = "The recording failed" if job.get("steps") else "No Mac was free"
    if attempt < MAX_ATTEMPTS:
        return status(name, "retrying", f"{problem}. Trying again by itself.", now)
    return status(name, "failed", f"{problem} {MAX_ATTEMPTS} times. It tries again within two hours.", now)


def _clips(count, new=False):
    return f"{count} {'new ' if new else ''}clip{'' if count == 1 else 's'}"


def report(statuses):
    """Write each app's status without touching the other apps' lines."""
    account = load_service_account()
    token = mint_service_account_token(account)
    mask = urllib.parse.urlencode([("updateMask.fieldPaths", f"`{slug}`") for slug in statuses])
    write_firestore_document(
        os.environ.get("FIREBASE_PROJECT_ID") or account["project_id"],
        f"organic_engine_feeds/{load_read_key()}-bot?{mask}", statuses, token,
    )


@contextlib.contextmanager
def live(slug, name, describe, send=report, every=REPORT_EVERY_SECONDS):
    """Report `describe()` whenever it changes. A failed report is logged and never stops the recording."""
    stop = threading.Event()

    def watch():
        last = None
        while True:
            text = describe()
            if text != last:
                try:
                    send({slug: status(name, "recording", text, where=this_machine())})
                    last = text
                except Exception as error:
                    print(f"::warning::Could not report bot progress: {error}", flush=True)
            if stop.wait(every):
                return

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def idle_apps(apps, planned, asked="all"):
    """Apps whose bot was checked and has nothing to record."""
    if asked != "all":
        return [s for s in asked.split(",") if s not in planned]
    return [s for s, cfg in apps.items() if cfg.get("bot") and cfg.get("enabled", True) and s not in planned]


def recording_jobs(run_id, runner=subprocess.run):
    """This run's recording jobs by app slug, from GitHub."""
    path = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run_id}/jobs?per_page=100"
    jobs = json.loads(runner(["gh", "api", path], check=True, capture_output=True, text=True).stdout)["jobs"]
    return {job["name"].split(" ", 1)[1]: job for job in jobs if job["name"].startswith("record ")}


def main():
    parser = argparse.ArgumentParser(description="Report what the gameplay bots are doing to the iPhone app")
    parser.add_argument("--registry", default=DEFAULT_REGISTRY_FILE)
    parser.add_argument("--matrix", required=True, help="The recording plan, as printed by engine.gameplay --plan")
    parser.add_argument("--app", default="all", help="The app the plan was made for")
    parser.add_argument("--attempt", type=int, default=1)
    parser.add_argument("--run", help="Report how this workflow run ended and print the apps to retry")
    args = parser.parse_args()
    apps = load_registry(args.registry)["apps"]
    counts = {entry["slug"]: entry["count"] for entry in json.loads(args.matrix)["include"]}
    if not args.run:
        statuses = {s: status(apps[s]["name"], "waiting", waiting_text(n, args.attempt)) for s, n in counts.items()}
        for slug in idle_apps(apps, counts, args.app):
            statuses[slug] = status(apps[slug]["name"], "idle", "Enough clips in stock. Nothing to record.")
        report(statuses)
        return
    jobs = recording_jobs(args.run)
    never_created = {"conclusion": "failure", "steps": [{}]}
    results = {s: result(jobs.get(s, never_created), apps[s]["name"], n, args.attempt) for s, n in counts.items()}
    report(results)
    retry = [s for s, r in results.items() if r["state"] == "retrying"]
    # Only one run can wait in line, so several apps are retried together.
    print(retry[0] if len(retry) == 1 else "all" if retry else "")


if __name__ == "__main__":
    main()
