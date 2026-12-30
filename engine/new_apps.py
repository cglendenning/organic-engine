"""Games in the stores that the engine does not know yet, for the question in the iPhone app.

A game counts as new when a store got a version of it in the last month. Older ones that nobody touches are left alone,
and so is anything the stores do not call a game.
"""

import json
import re
from datetime import datetime, timedelta, timezone

from engine.market import fetch
from engine.stores import read_google

APPLE_DEVELOPER = "1406116053"
GOOGLE_DEVELOPER = "Craig+Glendenning"
NEW_FOR = timedelta(days=30)


def slug_of(name):
    """"Skyline CEO: Suit & Swing" is known as skyline-ceo."""
    return re.sub(r"[^a-z0-9]+", "-", re.split(r"[:|]| - ", name)[0].lower()).strip("-")


def apple_games(get=fetch):
    listed = json.loads(get(f"https://itunes.apple.com/lookup?country=us&entity=software&limit=200&id={APPLE_DEVELOPER}"))
    return [{"name": app["trackName"], "store": "ios", "link": f"https://apps.apple.com/app/id{app['trackId']}",
             "released": app["currentVersionReleaseDate"]}
            for app in listed["results"] if app.get("primaryGenreName") == "Games"]


def google_games(known, get=fetch):
    """Only pages of games the engine does not know are opened."""
    page = get(f"https://play.google.com/store/apps/developer?id={GOOGLE_DEVELOPER}&hl=en&gl=US")
    games = []
    for package in sorted(set(re.findall(r"/store/apps/details\?id=([\w.]+)", page))):
        link = f"https://play.google.com/store/apps/details?id={package}"
        if link in known:
            continue
        details = get(f"{link}&hl=en&gl=US")
        if '"applicationCategory":"GAME' not in details:
            continue
        name = json.loads(re.search(r'"name":("(?:[^"\\]|\\.)+")', details).group(1))
        games.append({"name": name, "store": "android", "link": link, "released": read_google(link, lambda _: details)["released"]})
    return games


def find(apps, now, get=fetch):
    """[{"slug", "name", "store_links"}] for every new game, with each store that has it."""
    links = {link for _, app in apps for link in (app.get("store_links") or {}).values()}
    names = {slug_of(app["name"]) for _, app in apps} | {slug for slug, _ in apps}
    found, fresh = {}, set()
    for game in apple_games(get) + google_games(links, get):
        slug = slug_of(game["name"])
        if game["link"] in links or slug in names:
            continue
        found.setdefault(slug, {"slug": slug, "name": game["name"], "store_links": {}})["store_links"][game["store"]] = game["link"]
        if game["released"] and now - datetime.fromisoformat(game["released"].replace("Z", "+00:00")) < NEW_FOR:
            fresh.add(slug)
    return [game for slug, game in sorted(found.items()) if slug in fresh]


def unanswered(games, answers):
    return [game for game in games if game["slug"] not in answers]
