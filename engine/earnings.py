"""Unity LevelPlay ad earnings by game, read with the publisher reporting API.

python3 -m engine.earnings --connect    verify local LevelPlay keys and store them in GitHub

This repository and its workflow logs are public, so amounts are only ever written to the iPhone app's private feed.
A game that does not live from ads says `"ads": false` in apps.json and is left out.
"""
import argparse
import json
import os
import re
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from engine.clicks import WINDOW_DAYS
from engine.config import load_json, save_json
from engine.new_apps import slug_of
from engine.onboard import HUB_REPO, SHARED_CLIENT, run

BASE = "https://platform.ironsrc.com"
SECRET = "LEVELPLAY_CREDENTIALS_JSON"
CREDENTIALS = SHARED_CLIENT.with_name("levelplay-credentials.json")
LEVELPLAY_DIR = Path.home() / ".config" / "levelplay"
OTHER = ""  # Every other app in the LevelPlay account, shown together.
PAGE_SIZE = 1000
MAX_PAGES = 20


def _read_text(path):
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def load_credentials():
    """Stored LevelPlay reporting credentials, or None where LevelPlay is not configured."""
    raw = os.environ.get(SECRET)
    if raw and raw.strip():
        return json.loads(raw)
    saved = load_json(CREDENTIALS, None)
    if saved and saved.get("secret_key") and saved.get("refresh_token"):
        return saved
    secret_key = _read_text(LEVELPLAY_DIR / "secret-key.txt")
    refresh_token = _read_text(LEVELPLAY_DIR / "refresh-token.txt")
    if secret_key and refresh_token:
        return {"secret_key": secret_key, "refresh_token": refresh_token}
    return None


def request_token(secret_key, refresh_token, urlopen=urllib.request.urlopen):
    """Exchange LevelPlay secret key and refresh token for a short-lived Bearer JWT."""
    request = urllib.request.Request(
        f"{BASE}/partners/publisher/auth",
        headers={"secretkey": secret_key, "refreshToken": refresh_token},
    )
    with urlopen(request, timeout=30) as reply:
        token = reply.read().decode("utf-8").strip().strip('"')
    if not token:
        raise ValueError("Unity LevelPlay returned an empty bearer token.")
    return token


def _get_json(token, path, urlopen=urllib.request.urlopen):
    request = urllib.request.Request(
        f"{BASE}{path}",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urlopen(request, timeout=30) as reply:
        raw = reply.read().decode("utf-8").strip()
        return json.loads(raw) if raw else None


def list_apps(token, urlopen=urllib.request.urlopen):
    """Every app configured in the LevelPlay publisher account."""
    data = _get_json(token, "/partners/publisher/applications/v6", urlopen=urlopen)
    return data if isinstance(data, list) else []


def read_daily(token, first, last, urlopen=urllib.request.urlopen):
    """[(day, LevelPlay appKey, millionths of a dollar)] from LevelPlay Reporting API v1."""
    rows = []
    for page in range(1, MAX_PAGES + 1):
        query = urllib.parse.urlencode({
            "startDate": first.isoformat(),
            "endDate": last.isoformat(),
            "breakdowns": "date,app",
            "metrics": "revenue",
            "pageSize": PAGE_SIZE,
            "page": page,
        })
        payload = _get_json(token, f"/levelPlay/reporting/v1?{query}", urlopen=urlopen)
        if not payload:
            break
        batch = payload.get("data") or []
        for item in batch:
            day_str = item.get("date")
            app_key = item.get("appKey")
            if not day_str or not app_key:
                continue
            micros = round(float(item.get("revenue") or 0) * 1_000_000)
            rows.append((date.fromisoformat(day_str[:10]), app_key, micros))
        total = int(payload.get("totalResults") or 0)
        if not batch or len(rows) >= total or len(batch) < PAGE_SIZE:
            break
    return rows


def _clean_name(name):
    return re.sub(r"\s*\((?:iOS|Android)\)\s*$", "", (name or "").strip(), flags=re.I)


def games_by_app(levelplay_apps, games):
    """{LevelPlay appKey: game}, matched by App Store ID, Google Play package, or game name."""
    by_page, by_name, by_slug = {}, {}, {}
    for slug, game in games:
        by_name[game["name"].casefold()] = slug
        by_slug[slug] = slug
        by_slug[slug_of(game["name"])] = slug
        links = game.get("store_links") or {}
        for link, pattern in ((links.get("ios"), r"/id(\d+)"), (links.get("android"), r"[?&]id=([\w.]+)")):
            page = re.search(pattern, link or "")
            if page:
                by_page[page.group(1)] = slug
    found = {}
    for app in levelplay_apps:
        app_key = app.get("appKey")
        if not app_key:
            continue
        track_id = str(app.get("trackId") or "").strip()
        bundle_id = str(app.get("bundleId") or "").strip()
        cleaned = _clean_name(app.get("appName"))
        if track_id and track_id in by_page:
            found[app_key] = by_page[track_id]
        elif bundle_id and bundle_id in by_page:
            found[app_key] = by_page[bundle_id]
        elif track_id:
            found[app_key] = OTHER
        elif cleaned.casefold() in by_name:
            found[app_key] = by_name[cleaned.casefold()]
        elif slug_of(cleaned) in by_slug:
            found[app_key] = by_slug[slug_of(cleaned)]
        else:
            found[app_key] = OTHER
    return found


def summarize_earnings(daily, game_of, games, today):
    """The last seven days beside the seven before, and by game, most earned first, in millionths of a dollar."""
    names = {slug: game["name"] for slug, game in games if game.get("ads", True)}
    silent = {slug for slug, _ in games} - set(names)
    this_week, week_before = Counter(), 0
    for day, app, micros in daily:
        slug = game_of.get(app, OTHER)
        if slug in silent:
            continue
        if today - timedelta(days=WINDOW_DAYS) < day <= today:
            this_week[slug] += micros
        elif today - timedelta(days=2 * WINDOW_DAYS) < day <= today:
            week_before += micros
    names[OTHER] = "Other apps"
    return {
        "this_week": sum(this_week.values()),
        "week_before": week_before,
        "apps": [{"slug": slug, "name": names[slug], "micros": this_week[slug]}
                 for slug in sorted(names, key=lambda slug: (slug == OTHER, -this_week[slug], names[slug]))],
    }


def read_earnings(credentials, games, today, urlopen=urllib.request.urlopen):
    token = request_token(credentials["secret_key"], credentials["refresh_token"], urlopen=urlopen)
    apps = list_apps(token, urlopen=urlopen)
    daily = read_daily(token, today - timedelta(days=2 * WINDOW_DAYS - 1), today, urlopen=urlopen)
    return summarize_earnings(daily, games_by_app(apps, games), games, today)


def connect():
    credentials = load_credentials()
    if not credentials:
        raise SystemExit(
            f"Unity LevelPlay credentials not found. Save secret-key.txt and refresh-token.txt in {LEVELPLAY_DIR} "
            f"or {CREDENTIALS}."
        )
    request_token(credentials["secret_key"], credentials["refresh_token"])
    save_json(CREDENTIALS, credentials)
    os.chmod(CREDENTIALS, 0o600)
    run("gh", "secret", "set", SECRET, "--repo", HUB_REPO, stdin=json.dumps(credentials))
    print("Unity LevelPlay is connected and the credentials are stored in GitHub.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--connect", action="store_true", required=True, help="Verify LevelPlay keys and store them in GitHub")
    parser.parse_args()
    connect()


if __name__ == "__main__":
    main()
