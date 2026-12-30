"""Sets up a new game after "Add it" in the iPhone app. The hourly Mac job calls `advance`.

A Claude session does the work, because every game needs a bot written for it. bots/new-game.md tells it what to do.
Only the two YouTube buttons are left to the owner, on the page `engine.onboard --connect` opens.
"""

import json
import os
import re
import subprocess
import sys
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

from engine import bot_status, new_apps, onboard
from engine.clicks import read_fields
from engine.config import load_json, save_json
from engine.dashboard import count_remaining_stock
from engine.firestore_sync import load_read_key, load_service_account, mint_service_account_token
from engine.market import fetch
from engine.publish import youtube_cred_path
from engine.recordings import recording_now
from engine.registry import list_registered_apps, load_registered_pack

SETUPS = Path.home() / ".cache" / "organic-engine" / "setups.json"
LOGS = Path.home() / "Library" / "Logs"
CLAUDE = Path.home() / ".local" / "bin" / "claude"
MAX_TRIES = 3


def accepted(slugs):
    """The games among `slugs` that got a yes in the iPhone app."""
    account = load_service_account()
    token = mint_service_account_token(account)
    project = os.environ.get("FIREBASE_PROJECT_ID") or account["project_id"]
    path = f"organic_engine_feeds/{load_read_key()}/answers"
    return [slug for slug in slugs if read_fields(project, token, f"{path}/{slug}").get("add", {}).get("booleanValue")]


def in_setup(registry, now):
    """{slug: name} of every accepted game that does not post yet."""
    apps = list_registered_apps(registry, enabled_only=False)
    names = {game["slug"]: game["name"] for game in new_apps.find(apps, now)}
    names.update({slug: app["name"] for slug, app in apps if not app.get("enabled", True)})
    return {slug: names[slug] for slug in accepted(names)}


def next_step(registry, slug):
    """What is missing. A session does "build", "film" and "finish"; "connect" is for the owner."""
    app = dict(list_registered_apps(registry, enabled_only=False)).get(slug)
    if not app:
        return "build"
    pack = load_registered_pack(registry, slug, fetch_remote_queue=False, include_bot_posts=True, check_stores=False)
    if not sum(count_remaining_stock(pack["queue"], pack["history"]).values()):
        return "film"
    connected = app["youtube"].get("channel_id") or youtube_cred_path(slug).is_file()
    return "finish" if connected else "connect"


def session_state(session):
    """"working", "blocked" on a question, "done" and so on, or None for a session that is gone."""
    listed = subprocess.run([str(CLAUDE), "agents", "--json", "--all"], check=True, capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, timeout=60).stdout
    return next((s.get("state") for s in json.loads(listed) if s.get("id") == session), None)


def is_running(session):
    """True while a session works or waits for an answer. A second one would do the same work twice."""
    return session_state(session) not in (None, "done", "failed", "stopped")


def still_busy(setup, step):
    """Whether the setup's session has to end before `step`. One that did its part often still counts as waiting."""
    if not is_running(setup["session"]):
        return False
    return setup["step"] == step or (step != "connect" and session_state(setup["session"]) == "working")


def start_session(folder, slug, name):
    """Start Claude in the background, where it can be followed from the phone like any other session."""
    prompt = f'Craig tapped "Add it" for {name} ({slug}) in the iPhone app. Read bots/new-game.md and set the game up.'
    said = subprocess.run([str(CLAUDE), "--bg", "--permission-mode", "auto", "--name", f"Add {name}", prompt], cwd=folder,
                          check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60).stdout
    return re.search(r"backgrounded · (\w+)", said).group(1)


def open_connect_page(folder, slug):
    """Leave the page with the two YouTube buttons open. False when one is open already."""
    try:
        if "<title>Connect " in fetch(f"http://127.0.0.1:{onboard.PORT}/"):
            return False
        raise RuntimeError(f"another program is using port {onboard.PORT}, which the YouTube page needs")
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"another program is using port {onboard.PORT}, which the YouTube page needs") from error
    except urllib.error.URLError:
        pass  # Nothing is there, so the port is free.
    with open(LOGS / "organic-engine-connect.log", "a", encoding="utf-8") as log:
        subprocess.Popen([sys.executable, "-m", "engine.onboard", "--connect", slug], cwd=folder, stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    return True


def report_questions(registry, now=None):
    """Tell the iPhone app about setups that wait for an answer, which nobody would notice otherwise."""
    setups = load_json(SETUPS, {})
    for slug, name in in_setup(registry, now or datetime.now(timezone.utc)).items():
        if slug not in setups or setups[slug]["step"] != next_step(registry, slug):
            continue
        if session_state(setups[slug]["session"]) == "blocked":
            bot_status.report({slug: bot_status.status(
                name, "waiting", f'The setup has a question for you. Open the Claude session "Add {name}".',
                where=bot_status.this_machine())})


def advance(registry, now=None):
    """Move every accepted game one step on. Returns the games that need help."""
    folder = Path(registry).resolve().parent
    setups, stuck = load_json(SETUPS, {}), []
    for slug, name in in_setup(registry, now or datetime.now(timezone.utc)).items():
        step, last = next_step(registry, slug), setups.get(slug, {})
        if last.get("session") and still_busy(last, step):
            continue
        if step == "connect":
            if open_connect_page(folder, slug):
                bot_status.report({slug: bot_status.status(
                    name, "waiting", "Everything else is ready. Press the two YouTube buttons on the page open on your Mac.",
                    where=bot_status.this_machine())})
            continue
        if step == "film" and last and recording_now():
            continue  # An earlier session asked for these clips.
        tries = last.get("tries", 0) + 1 if last.get("step") == step else 1
        if tries > MAX_TRIES:
            stuck.append(slug)
            bot_status.report({slug: bot_status.status(
                name, "failed", f"The setup stopped {MAX_TRIES} times and needs a look.", where=bot_status.this_machine())})
            continue
        setups[slug] = {"step": step, "tries": tries, "session": start_session(folder, slug, name)}
        save_json(SETUPS, setups)
        print(f"{slug}: Claude session {setups[slug]['session']} is setting it up ({step}, try {tries})", flush=True)
    return stuck
