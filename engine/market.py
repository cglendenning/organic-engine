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
GENRES = {
    7001: "Action", 7002: "Adventure", 7003: "Casual", 7004: "Board", 7005: "Card", 7009: "Family", 7011: "Music",
    7012: "Puzzle", 7013: "Racing", 7014: "Role Playing", 7015: "Simulation", 7016: "Sports", 7017: "Strategy",
    7018: "Trivia", 7019: "Word",
}
NEW_DAYS = 365
SMALL_MAKER_APPS = 5
SMALL_BREAKOUTS = 28
OTHER_BREAKOUTS = 10
LEADERS = 30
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


def chart_ids(name, get=fetch, genre=GAMES_GENRE):
    url = f"https://itunes.apple.com/us/rss/{CHARTS[name]}/limit=100/genre={genre}/json"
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


def play_downloads(package, get=fetch):
    """The download band Google Play shows in public, such as "100+"."""
    page = get(f"https://play.google.com/store/apps/details?id={package}&hl=en&gl=US")
    match = re.search(r">([\d,.]+[KMB]?\+)</div><div[^>]*>Downloads", page)
    return match.group(1) if match else None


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


def leaders(ids, get=fetch):
    """The biggest earners in detail: what they are, how long they have been out and what players say."""
    raw = {str(r["trackId"]): r for r in json.loads(get("https://itunes.apple.com/lookup?country=us&id=" + ",".join(ids)))["results"]}
    ids = [i for i in ids if i in raw]
    with ThreadPoolExecutor(6) as pool:
        said = list(pool.map(lambda i: _try(f"reviews {i}", lambda: reviews(i, get), []), ids))
    return [{"id": i, "maker": raw[i]["artistName"], "released": raw[i]["releaseDate"][:10],
             "about": plain_text(raw[i].get("description") or "")[:420], "reviews": opinions[:50]}
            for i, opinions in zip(ids, said)]


def breakouts(now, get=fetch, overall=()):
    """Games under a year old that already rank on a genre's top-grossing chart, small makers first.

    Genres differ hugely in money, so games on the `overall` top-grossing chart come before the rest.
    """
    place = {app_id: rank for rank, app_id in enumerate(overall, 1)}
    with ThreadPoolExecutor(6) as pool:
        charts = {g: list(pool.map(lambda c, g=g: _try(f"{GENRES[c]} {g} chart", lambda: chart_ids(g, get, c), []), GENRES))
                  for g in CHARTS}
        ranks = {g: {} for g in CHARTS}
        for chart, by_genre in charts.items():
            for genre, ids in zip(GENRES.values(), by_genre):
                for rank, app_id in enumerate(ids, 1):
                    ranks[chart].setdefault(app_id, []).append([rank, genre])
        ids = list(ranks["grossing"])
        url = "https://itunes.apple.com/lookup?country=us&id="
        raw = [r for page in pool.map(lambda n: json.loads(get(url + ",".join(ids[n:n + 100])))["results"], range(0, len(ids), 100))
               for r in page]
        new = [r for r in raw if (now - datetime.fromisoformat(r["releaseDate"].replace("Z", "+00:00"))).days <= NEW_DAYS]
        new.sort(key=lambda r: (place.get(str(r["trackId"]), len(place) + 1), min(ranks["grossing"][str(r["trackId"])])))
        makers = list(dict.fromkeys(str(r["artistId"]) for r in new))
        apps = Counter(
            str(r["artistId"])
            for page in pool.map(lambda n: json.loads(get(url + ",".join(makers[n:n + 20]) + "&entity=software&limit=200"))["results"],
                                 range(0, len(makers), 20))
            for r in page if r.get("wrapperType") == "software")
        small = [r for r in new if apps[str(r["artistId"])] <= SMALL_MAKER_APPS]
        chosen = small[:SMALL_BREAKOUTS] + [r for r in new if r not in small][:OTHER_BREAKOUTS]
        names = [str(r["trackId"]) for r in chosen]
        sold = list(pool.map(lambda i: _try(f"store page {i}", lambda: offers(i, get), []), names))
        said = list(pool.map(lambda i: _try(f"reviews {i}", lambda: reviews(i, get), []), names))
    return {
        "genres": {genre: {"ranked": len(ids), "new": sum(str(r["trackId"]) in ids for r in new),
                           "small": sum(str(r["trackId"]) in ids for r in small)}
                   for genre, ids in zip(GENRES.values(), charts["grossing"]) if ids},
        "games": [{
            "id": i, "name": r["trackName"], "maker": r["artistName"], "maker_apps": apps[str(r["artistId"])],
            "released": r["releaseDate"][:10], "ratings": r.get("userRatingCount", 0),
            "stars": round(r.get("averageUserRating", 0), 1), "price": r.get("formattedPrice") or "Free",
            "grossing": sorted(ranks["grossing"][i])[:2], "free": sorted(ranks["free"].get(i, []))[:1],
            "about": plain_text(r.get("description") or "")[:420], "offers": items, "reviews": opinions[:50],
        } for i, r, items, opinions in zip(names, chosen, sold, said)],
    }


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
        "leaders": _try("top earners", lambda: leaders(charts["grossing"][:LEADERS], get), []),
        "breakouts": _try("new games", lambda: breakouts(now, get, charts["grossing"]), None),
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
    _add_leaders(add, today)
    _add_movers(add, today, earlier)
    _add_breakouts(add, today.get("breakouts"), today["date"], today)
    for slug, ids in today["rivals"].items():
        _add_rivals(add, slug, [i for i in ids if i in games], today, earlier)
    for item in today["news"]:
        add(f"{item['source']}, {item['date']}: {item['title']}. {item['text']}", item["source"], item["url"])
    return rows


def _add_leaders(add, today):
    for leader in today.get("leaders", []):
        game = today["games"].get(leader["id"])
        if not game:
            continue
        rank = today["charts"]["grossing"].index(leader["id"]) + 1
        text = (f"Top earner {rank} of every kind: {game['name']} by {leader['maker']}, out since {leader['released']}. "
                f"{', '.join(game['genres'])}. {game['ratings']} ratings, {game['stars']} stars. Store text: {leader['about']}")
        if today["offers"].get(leader["id"]):
            text += f" Its store page lists: {_offer_text(today['offers'][leader['id']])}."
        add(text + _quotes(leader["reviews"]), game["name"], store_url(leader["id"]))


def _quotes(opinions):
    liked, disliked = ([r["text"] for r in opinions if ok(r["stars"])][:2] for ok in (lambda s: s >= 4, lambda s: s <= 2))
    text = f" Players who like it: {' | '.join(liked)}." if liked else ""
    return text + (f" Players who do not: {' | '.join(disliked)}." if disliked else "")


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


def _add_breakouts(add, found, date, today=None):
    if not found:
        return
    today = today or {"charts": {"grossing": []}, "games": {}}
    overall = today["charts"]["grossing"]
    # Apple spells one genre two ways, so spaces and case are ignored.
    spread = Counter(g.replace(" ", "").lower() for i in overall for g in today["games"].get(i, {}).get("genres", []))
    for genre, n in found["genres"].items():
        add(f"{genre}: {n['new']} of the {n['ranked']} games on its US top-grossing chart came out in the last year, "
            f"{n['small']} of them from makers with {SMALL_MAKER_APPS} apps or fewer. "
            f"{spread[genre.replace(' ', '').lower()]} of the {len(overall)} top-grossing games of every kind carry this genre.",
            f"App Store top-grossing {genre} games", "https://apps.apple.com/us/charts/iphone")
    for game in found["games"]:
        age = (datetime.fromisoformat(date) - datetime.fromisoformat(game["released"])).days
        ranks = " and ".join(f"{rank} in {genre}" for rank, genre in game["grossing"])
        text = (f"New game: {game['name']} by {game['maker']}, whose App Store page shows {game['maker_apps']} app(s). "
                f"Out for {age} days, it ranks {ranks} on the top-grossing charts")
        text += "".join(f" and {rank} in {genre} for free downloads" for rank, genre in game["free"])
        text += (f". Among games of every kind it ranks {overall.index(game['id']) + 1} by earnings" if game["id"] in overall
                 else f". It is not among the {len(overall)} top-grossing games of every kind")
        text += f". {game['ratings']} ratings, {game['stars']} stars, {game['price']}. Store text: {game['about']}"
        if game["offers"]:
            text += f" Its store page lists: {_offer_text(game['offers'])}."
        add(text + _quotes(game["reviews"]), game["name"], store_url(game["id"]))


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
