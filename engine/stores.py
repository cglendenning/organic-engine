"""What the App Store and Google Play have on sale right now, and whether a clip is true of it.

The publisher runs this before posting. It keeps the answer in state/stores.json, so a clip is only posted when it shows
a version players can get and names only stores that have the game.

python3 -m engine.stores     check both stores and print the games whose waiting clips name the wrong stores
"""

import argparse
import json
import re
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine.config import load_json
from engine.days import PACIFIC
from engine.market import fetch
from engine.store import PLACES

STATE = Path("state") / "stores.json"


def load(registry_dir):
    """{game: {store: {"version", "released"}}} from the last check. A game that is in no store has an empty entry."""
    return load_json(Path(registry_dir) / STATE, {})


def number(version):
    return tuple(int(part) for part in re.findall(r"\d+", version or ""))


def page_exists(url, get=fetch):
    try:
        get(url)
        return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise


def read_apple(link, get=fetch):
    app_id = re.search(r"/id(\d+)", link).group(1)
    found = json.loads(get(f"https://itunes.apple.com/lookup?country=us&id={app_id}"))["results"]
    if found:
        return {"version": found[0]["version"], "released": found[0]["currentVersionReleaseDate"]}
    # Apple's list can be hours behind the page of a game that has just come out.
    return {"version": None, "released": None} if page_exists(link, get) else None


def read_google(link, get=fetch):
    try:
        page = get(f"{link}&hl=en&gl=US")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise
    version = re.search(r'\[\[\["(\d+(?:\.\d+)+)"\]\]', page)
    updated = re.search(r">Updated on</div><div[^>]*>(\w{3} \d{1,2}, \d{4})<", page)
    released = None
    if updated:
        # Google gives only the day, so allow for all of it.
        day = datetime.strptime(updated.group(1), "%b %d, %Y").replace(tzinfo=PACIFIC)
        released = (day + timedelta(days=1)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"version": version.group(1) if version else None, "released": released}


READERS = {"ios": read_apple, "android": read_google}


def check(apps, known, get=fetch):
    """Both stores' answers for every game that has a store page. A store that does not answer keeps its last one."""
    live = {}
    for slug, app in apps:
        links = app.get("store_links") or {}
        if not any(links.get(store) for store in READERS):
            continue
        before = known.get(slug, {})
        live[slug] = {}
        for store, read in READERS.items():
            if not links.get(store):
                continue
            last = before.get(store)
            try:
                found = read(links[store], get)
            except (urllib.error.URLError, OSError, ValueError, KeyError) as error:
                print(f"::warning::Could not check {slug} in {PLACES[store]}: {error}", flush=True)
                found = last
            # The stores' servers do not all update at once, so an older answer than the last one is a stale copy.
            if found and last and number(found["version"]) < number(last["version"]):
                found = last
            if found:
                live[slug][store] = found
    return live


def version_on_sale(live):
    """The newest version any store sells, or None when no store says."""
    versions = [found["version"] for found in (live or {}).values() if found["version"]]
    return max(versions, key=number, default=None)


def released_by(live, version):
    """A moment by which `version` was finished: the first store to sell it had it by then."""
    return min((f["released"] for f in live.values() if f["version"] == version and f["released"]), default=None)


def _misfit_kind(clip, live):
    """Return (kind, reason) when a clip is not true of the stores, or (None, None) when it is."""
    if live is None:
        return None, None
    if not live:
        return "waiting_for_store", "no store has the game"
    wrong = [PLACES[store] for store in clip.get("stores") or [] if store not in live]
    if wrong:
        return "re_recording_stores", f"it says the game is on {' and '.join(wrong)}"
    newest = version_on_sale(live)
    if newest and number(clip.get("version")) > number(newest):
        return "waiting_for_version", f"it shows version {clip['version']} and the stores have {newest}"
    return None, None


def misfit(clip, live):
    """Why a clip is not true of the stores, or None when it is. `live` is None for a game never checked."""
    return _misfit_kind(clip, live)[1]


def describe_hold(posts, history, live):
    """When every unposted clip is intentionally held for the stores, explain why and how many are ready."""
    if live is None:
        return None
    posted = {e.get("post_id") for e in history or [] if isinstance(e, dict)}
    unposted = [p for p in posts or [] if isinstance(p, dict) and p.get("id") not in posted]
    if not unposted:
        return None
    held = [(p, *_misfit_kind(p, live)) for p in unposted]
    # If at least one clip can go out right now, the app is not on hold.
    if any(kind is None for _, kind, _ in held):
        return None
    sample, kind, _ = held[0]
    store_names = [PLACES[s] for s in sorted(live)] if live else []
    where = " and ".join(store_names) if store_names else "the stores"
    if kind == "waiting_for_version":
        clip_ver = str(sample.get("version") or "")
        store_ver = version_on_sale(live)
        reason = f"Waiting for v{clip_ver} on {where} (v{store_ver} is live)"
    elif kind == "waiting_for_store":
        clip_ver = str(sample.get("version") or "")
        store_ver = None
        reason = "Waiting for the game to go live in the stores"
    else:
        clip_ver = str(sample.get("version") or "")
        store_ver = version_on_sale(live)
        wrong = [PLACES[store] for store in sample.get("stores") or [] if store not in live]
        reason = f"Updating clips that name {' and '.join(wrong)}"
    return {
        "kind": kind,
        "clips_ready": len(held),
        "clip_version": clip_ver or None,
        "store_version": store_ver,
        "stores": store_names,
        "reason": reason,
    }


def open_links(links, live):
    """A game's links without the store pages that are not there."""
    if live is None:
        return links
    return {place: link for place, link in (links or {}).items() if place not in READERS or place in live}


def report(queue, live):
    """One line for the iPhone app about a game's waiting clips."""
    if live is None or not queue.get("version"):
        return None
    kind, problem = _misfit_kind(queue, live)
    if problem:
        tail = "New clips are on the way." if kind == "re_recording_stores" else "Posting starts automatically once it is live."
        return f"On hold: {problem}. {tail}"
    where = " and ".join(f"{PLACES[store]} ({found['version'] or 'version not shown yet'})" for store, found in live.items())
    return f"Clips show {queue['version']}. On sale: {where}."


def outdated_claims(registry_dir, apps, live):
    """Games whose waiting clips name a store that does not have the game."""
    found = []
    for slug, app in apps:
        queue = load_json(Path(registry_dir) / "queues" / "bot" / f"{slug}.json", {})
        if not (app.get("bot") and live.get(slug) and "stores" in queue):
            continue
        wrong = set(queue["stores"]) - set(live[slug])
        # Clips of a version that is not out yet need another bot first, which bots/build.py takes care of.
        if wrong and not misfit({"version": queue.get("version")}, live[slug]):
            found.append(slug)
    return found


def main():
    from engine.registry import DEFAULT_REGISTRY_FILE, list_registered_apps

    parser = argparse.ArgumentParser(description="Check what both stores have on sale")
    parser.add_argument("--registry", default=DEFAULT_REGISTRY_FILE)
    args = parser.parse_args()
    folder = Path(args.registry).resolve().parent
    apps = list_registered_apps(args.registry, enabled_only=False)
    live = check(apps, load(folder))
    (folder / STATE).write_text(json.dumps(live, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    switched_on = [(slug, app) for slug, app in apps if app.get("enabled", True)]
    print(",".join(outdated_claims(folder, switched_on, live)))


if __name__ == "__main__":
    main()
