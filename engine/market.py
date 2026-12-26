"""Collects free public evidence about what other mobile games are doing.

Everything here is counted by code, not by a language model. The result is a numbered list of facts,
and the daily report may only claim what those facts say.
"""

import html
import json
import re
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

CHARTS = {"grossing": "topgrossingapplications", "free": "topfreeapplications"}
GAMES_GENRE = 6014
OFFER_PAGES = 60
RIVALS_PER_APP = 5
NEWS_DAYS = 21
NEWS_PER_FEED = 5
NEWS_CHARS = 1500
MOVERS = 8
NEWS_FEEDS = {
    "PocketGamer.biz": "https://www.pocketgamer.biz/rss/",
    "Mobilegamer.biz": "https://mobilegamer.biz/feed/",
    "GameRefinery": "https://www.gamerefinery.com/feed/",
    "Naavik": "https://naavik.co/feed/",
    "Deconstructor of Fun": "https://www.deconstructoroffun.com/blog?format=rss",
}
OFFER_KINDS = {
    "a pass, membership or subscription": r"\bpass\b|season|\bvip\b|premium|member|subscri|monthly|weekly|\bclub\b",
    "ad removal": r"\b(no|remove|disable|without)\b.{0,8}\bads?\b|\bad.?(free|removal)\b",
    "a starter pack or limited offer": r"starter|beginner|welcome|special|limited|\boffer\b|bundle",
    "hints or solutions": r"\bhints?\b|solution|solver",
    "in-game currency": r"coin|\bgems?\b|\bgold\b|diamond|\bcash\b|token|credits?\b|crystal|robux|chips",
}


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read().decode("utf-8", "replace")


def _try(label, action, missing):
    """One unreachable source must not cost the whole report, so its absence is logged."""
    try:
        return action()
    except Exception as error:
        print(f"::warning::Market source skipped: {label}: {error}", flush=True)
        return missing


def plain_text(markup):
    markup = re.sub(r"<(script|style)\b.*?</\1>", " ", html.unescape(markup), flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", markup))).strip()


def chart_ids(name, get=fetch):
    url = f"https://itunes.apple.com/us/rss/{CHARTS[name]}/limit=100/genre={GAMES_GENRE}/json"
    return [entry["id"]["attributes"]["im:id"] for entry in json.loads(get(url))["feed"]["entry"]]


def _listing(raw):
    return {
        "name": raw["trackName"],
        "genres": [g for g in raw.get("genres", []) if g not in ("Games", "Entertainment")],
        "ratings": raw.get("userRatingCount", 0),
        "stars": round(raw.get("averageUserRating", 0), 1),
        "version": raw.get("version"),
        "updated": (raw.get("currentVersionReleaseDate") or "")[:10],
        "notes": plain_text(raw.get("releaseNotes") or "")[:300],
    }


def listings(ids, get=fetch):
    found = {}
    for start in range(0, len(ids), 50):
        url = "https://itunes.apple.com/lookup?country=us&id=" + ",".join(ids[start:start + 50])
        for raw in json.loads(get(url))["results"]:
            found[str(raw["trackId"])] = _listing(raw)
    return found


def offers(app_id, get=fetch):
    """What a game sells, as far as its App Store page shows. The page lists only some items."""
    page = get(f"https://apps.apple.com/us/app/id{app_id}")
    pairs = re.findall(r"<span>([^<]{2,80})</span>\s*<span>(\$[\d.,]+)</span>", page)
    return [[html.unescape(name).strip(), price] for name, price in dict.fromkeys(pairs)]


def reviews(app_id, get=fetch):
    url = f"https://itunes.apple.com/us/rss/customerreviews/id={app_id}/sortBy=mostRecent/json"
    entries = json.loads(get(url))["feed"].get("entry", [])
    entries = entries if isinstance(entries, list) else [entries]
    return [{"stars": int(e["im:rating"]["label"]), "text": plain_text(e["content"]["label"])[:220]}
            for e in entries if "im:rating" in e]


def rival_ids(searches, own_id, get=fetch):
    """The most-rated games that come up for a game's own search words."""
    found = {}
    for words in searches:
        url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
            {"country": "us", "entity": "software", "limit": 25, "term": words})
        for raw in json.loads(get(url))["results"]:
            if "Games" in raw.get("genres", []) and str(raw["trackId"]) != str(own_id):
                found[str(raw["trackId"])] = raw.get("userRatingCount", 0)
    return sorted(found, key=found.get, reverse=True)[:RIVALS_PER_APP]


def news(now, feeds=None, get=fetch):
    items = []
    for source, url in (feeds or NEWS_FEEDS).items():
        items += _try(source, lambda: _recent_items(source, get(url), now), [])
    return items


def _recent_items(source, feed, now):
    recent = []
    for item in re.findall(r"<item>.*?</item>", feed, re.S):
        def tag(name):
            match = re.search(rf"<{name}[^>]*>(.*?)</{name}>", item, re.S)
            return re.sub(r"^\s*<!\[CDATA\[|\]\]>\s*$", "", match.group(1)) if match else ""
        published = parsedate_to_datetime(tag("pubDate"))
        if published < now - timedelta(days=NEWS_DAYS):
            continue
        recent.append({
            "source": source,
            "title": plain_text(tag("title")),
            "url": tag("link").strip(),
            "date": published.date().isoformat(),
            "text": plain_text(tag("content:encoded") or tag("description"))[:NEWS_CHARS],
        })
    return recent[:NEWS_PER_FEED]


def collect(rival_searches, own_ids, now=None, get=fetch):
    """One day's evidence. `rival_searches` maps each app slug to the words its players would search for."""
    now = now or datetime.now(timezone.utc)
    charts = {name: chart_ids(name, get) for name in CHARTS}
    rivals = {
        slug: _try(f"rivals of {slug}", lambda: rival_ids(words, own_ids.get(slug), get), [])
        for slug, words in rival_searches.items()
    }
    rival_list = list(dict.fromkeys(i for ids in rivals.values() for i in ids))
    ids = list(dict.fromkeys(charts["grossing"] + charts["free"] + rival_list))
    with ThreadPoolExecutor(6) as pool:
        sells = list(dict.fromkeys(charts["grossing"][:OFFER_PAGES] + rival_list))
        pages = pool.map(lambda i: _try(f"store page {i}", lambda: offers(i, get), None), sells)
        said = pool.map(lambda i: _try(f"reviews {i}", lambda: reviews(i, get), []), rival_list)
        sold = {i: page for i, page in zip(sells, pages) if page is not None}
        opinions = dict(zip(rival_list, said))
    return {
        "date": now.date().isoformat(), "charts": charts, "rivals": rivals, "games": listings(ids, get),
        "offers": sold, "reviews": opinions, "news": news(now, get=get),
    }


def sells(items, kind):
    return any(re.search(OFFER_KINDS[kind], name, re.I) for name, _ in items)


def store_url(app_id):
    return f"https://apps.apple.com/us/app/id{app_id}"


def facts(today, earlier=None):
    """Turn a day's evidence into numbered facts, each with the source a reader can open."""
    rows = []

    def add(text, label, url, app=None):
        rows.append({"id": f"F{len(rows) + 1}", "text": text, "label": label, "url": url, "app": app})

    games, charts, sold = today["games"], today["charts"], today["offers"]
    chart_page = "https://apps.apple.com/us/charts/iphone/top-grossing-games/6014"
    for name, title in (("grossing", "top-grossing"), ("free", "most-downloaded free")):
        known = [games[i] for i in charts[name] if i in games]
        genres = ", ".join(f"{g} {n}" for g, n in Counter(g for x in known for g in x["genres"]).most_common(8))
        add(f"Of {len(known)} {title} US iPhone games, this many carry each genre: {genres}.",
            f"App Store {title} games", chart_page)
    top = [i for i in charts["grossing"][:OFFER_PAGES] if i in sold]
    for kind in OFFER_KINDS:
        count = sum(sells(sold[i], kind) for i in top)
        if not count:
            continue
        add(f"At least {count} of the {len(top)} top-grossing games checked sell {kind}.",
            "Store pages of the top-grossing games", chart_page)
    _add_movers(add, today, earlier)
    for slug, ids in today["rivals"].items():
        _add_rivals(add, slug, [i for i in ids if i in games], today, earlier)
    for item in today["news"]:
        add(f"{item['source']}, {item['date']}: {item['title']}. {item['text']}", item["source"], item["url"])
    return rows


def _add_movers(add, today, earlier):
    if not earlier:
        return
    was = {i: rank for rank, i in enumerate(earlier["charts"]["grossing"], 1)}
    now = {i: rank for rank, i in enumerate(today["charts"]["grossing"], 1)}
    moved = sorted(((was[i] - now[i], i) for i in now if i in was and i in today["games"]), key=lambda m: -abs(m[0]))
    entered = [(None, i) for i in now if i not in was and i in today["games"]]
    for change, i in moved[:MOVERS] + entered[:MOVERS]:
        if change == 0:
            continue
        game = today["games"][i]
        move = f"moved from {was[i]} to {now[i]}" if change else f"entered at {now[i]}"
        text = f"{game['name']} {move} on the top-grossing games chart since {earlier['date']}."
        if game["updated"] >= earlier["date"]:
            text += f" It was updated on {game['updated']}: {game['notes']}"
        new = _new_offers(i, today, earlier)
        if new:
            text += f" Its store page newly lists: {new}."
        add(text, game["name"], store_url(i))


def _new_offers(app_id, today, earlier):
    before = earlier["offers"].get(app_id)
    if before is None:
        return ""
    names = {name for name, _ in before}
    return _offer_text([o for o in today["offers"].get(app_id, []) if o[0] not in names])


def _offer_text(items):
    return ", ".join(f"{name} {price}" for name, price in items[:10])


def _add_rivals(add, slug, ids, today, earlier):
    listed = [i for i in ids if i in today["offers"]]
    for kind in OFFER_KINDS:
        sellers = [today["games"][i]["name"] for i in listed if sells(today["offers"][i], kind)]
        if sellers:
            add(f"At least {len(sellers)} of {len(listed)} close rivals of {slug} sell {kind}: {', '.join(sellers)}.",
                "Rival store pages", store_url(next(i for i in listed if sells(today["offers"][i], kind))), slug)
    for i in ids:
        game = today["games"][i]
        text = f"Rival of {slug}: {game['name']}, {game['ratings']} ratings, {game['stars']} stars, updated {game['updated']}."
        before = (earlier or {}).get("games", {}).get(i)
        if before:
            text += f" It gained {game['ratings'] - before['ratings']} ratings since {earlier['date']}."
        if today["offers"].get(i):
            text += f" Its store page lists: {_offer_text(today['offers'][i])}."
        add(text, game["name"], store_url(i), slug)
        opinions = today["reviews"].get(i, [])
        unhappy, happy = [r for r in opinions if r["stars"] <= 2], [r for r in opinions if r["stars"] >= 4]
        for stars, chosen in (("1 or 2 stars", unhappy), ("4 or 5 stars", happy)):
            if chosen:
                quotes = " | ".join(r["text"] for r in chosen[:4])
                add(f"{len(chosen)} of the last {len(opinions)} reviews of {game['name']} gave {stars}. Examples: {quotes}",
                    f"{game['name']} reviews", store_url(i), slug)
