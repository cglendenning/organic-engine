"""Download link clicks: the engine's one result. The download page counts them; this reads and sums them."""
import json
import logging
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from engine.store import PLACES

COLLECTION = "organic_engine_clicks"
WINDOW_DAYS = 7
CHANNEL_NAMES = {"youtube": "YouTube"}


def _store_answers(url, urlopen):
    """False only when the store says it has no such page. A store that cannot be reached is given the benefit."""
    try:
        with urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=15):
            return True
    except urllib.error.HTTPError as exc:
        return exc.code != 404
    except OSError as exc:
        logging.warning("Could not check %s: %s", url, exc)
        return True


def open_store_links(apps, urlopen=urllib.request.urlopen):
    """{slug: {"name", "ios", "android"}} with only the store pages a viewer can open today."""
    pages = [(slug, store, (app.get("store_links") or {}).get(store)) for slug, app in apps for store in PLACES]
    pages = [page for page in pages if page[2]]
    games = {slug: {"name": app["name"]} for slug, app in apps}
    with ThreadPoolExecutor(8) as pool:
        for (slug, store, url), answers in zip(pages, pool.map(lambda page: _store_answers(page[2], urlopen), pages)):
            if answers:
                games[slug][store] = url
    return games


def read_clicks(project_id, access_token, since, urlopen=urllib.request.urlopen):
    """{document name: count} for every day from `since`, a date."""
    root = f"projects/{project_id}/databases/(default)/documents"
    query = {"structuredQuery": {
        "from": [{"collectionId": COLLECTION}],
        "orderBy": [{"field": {"fieldPath": "__name__"}}],
        "startAt": {"values": [{"referenceValue": f"{root}/{COLLECTION}/{since.isoformat()}"}], "before": True},
    }}
    request = urllib.request.Request(
        f"https://firestore.googleapis.com/v1/{root}:runQuery", data=json.dumps(query).encode("utf-8"),
        headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}, method="POST")
    with urlopen(request, timeout=30) as reply:
        found = [row["document"] for row in json.loads(reply.read().decode("utf-8")) if "document" in row]
    return {doc["name"].rsplit("/", 1)[1]: int(doc["fields"]["n"]["integerValue"]) for doc in found}


def summarize_clicks(counts, names, today):
    """The last seven days beside the seven before, by game and by channel, most clicks first."""
    this_week, week_before = Counter(), Counter()
    channels = Counter()
    for name, clicks in counts.items():
        day, slug, channel, _ = name.split("__")
        if slug not in names:
            continue
        if day > (today - timedelta(days=WINDOW_DAYS)).isoformat():
            this_week[slug] += clicks
            channels[channel] += clicks
        elif day > (today - timedelta(days=2 * WINDOW_DAYS)).isoformat():
            week_before[slug] += clicks
    return {
        "this_week": sum(this_week.values()),
        "week_before": sum(week_before.values()),
        "apps": [{"slug": slug, "name": names[slug], "clicks": this_week[slug]}
                 for slug in sorted(names, key=lambda slug: (-this_week[slug], names[slug]))],
        "channels": [{"name": CHANNEL_NAMES.get(channel, channel.capitalize()), "clicks": clicks}
                     for channel, clicks in channels.most_common()],
    }
