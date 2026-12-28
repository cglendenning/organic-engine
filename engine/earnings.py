"""AdMob earnings by game, read with a sign-in that can only look.

python3 -m engine.earnings --connect    sign in once and store the permission in GitHub

This repository and its workflow logs are public, so amounts are only ever written to the iPhone app's private feed.
A game that does not live from ads says `"ads": false` in apps.json and is left out.
"""
import argparse
import http.server
import json
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections import Counter
from datetime import datetime, timedelta

from engine.clicks import WINDOW_DAYS
from engine.config import load_json, save_json
from engine.onboard import HUB_REPO, SHARED_CLIENT, run
from engine.publish import request_youtube_grant, youtube_consent_url
from engine.youtube import request_access_token

API = "https://admob.googleapis.com/v1"
SCOPE = "https://www.googleapis.com/auth/admob.readonly"
SECRET = "ADMOB_OAUTH_JSON"
CREDENTIALS = SHARED_CLIENT.with_name("admob-oauth.json")
PORT = 8766
OTHER = ""  # Every other app in the AdMob account, shown together.


def call(token, path, body=None, urlopen=urllib.request.urlopen):
    request = urllib.request.Request(
        f"{API}/{path}", data=json.dumps(body).encode("utf-8") if body else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urlopen(request, timeout=30) as reply:
        return json.loads(reply.read().decode("utf-8"))


def account_of(token, urlopen=urllib.request.urlopen):
    """The one AdMob account a Google sign-in has, such as accounts/pub-123, or None."""
    accounts = call(token, "accounts", urlopen=urlopen).get("account", [])
    return accounts[0]["name"] if accounts else None


def load_credentials():
    """The stored permission, or None where AdMob was never connected."""
    raw = os.environ.get(SECRET)
    return json.loads(raw) if raw else load_json(CREDENTIALS, None)


def read_daily(token, account, first, last, urlopen=urllib.request.urlopen):
    """[(day, AdMob app ID, millionths of a dollar)] in Pacific days, which is how the account counts them."""
    first, last = ({"year": day.year, "month": day.month, "day": day.day} for day in (first, last))
    report = call(token, f"{account}/networkReport:generate", {"reportSpec": {
        "dateRange": {"startDate": first, "endDate": last}, "localizationSettings": {"currencyCode": "USD"},
        "dimensions": ["DATE", "APP"], "metrics": ["ESTIMATED_EARNINGS"],
    }}, urlopen)
    rows = [part["row"] for part in report if "row" in part]
    return [(
        datetime.strptime(row["dimensionValues"]["DATE"]["value"], "%Y%m%d").date(),
        row["dimensionValues"]["APP"]["value"],
        int(row["metricValues"].get("ESTIMATED_EARNINGS", {}).get("microsValue", 0)),
    ) for row in rows]


def games_by_app(admob_apps, games):
    """{AdMob app ID: game}, by store page, or by name while AdMob does not know the app's page yet."""
    by_page, by_name = {}, {}
    for slug, game in games:
        by_name[game["name"].casefold()] = slug
        links = game.get("store_links") or {}
        for link, pattern in ((links.get("ios"), r"/id(\d+)"), (links.get("android"), r"[?&]id=([\w.]+)")):
            page = re.search(pattern, link or "")
            if page:
                by_page[page.group(1)] = slug
    found = {}
    for app in admob_apps:
        linked = app.get("linkedAppInfo")
        name = (app.get("manualAppInfo") or {}).get("displayName", "").casefold()
        found[app["appId"]] = by_page.get(linked["appStoreId"], OTHER) if linked else by_name.get(name, OTHER)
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


def read_earnings(credentials, games, today):
    token = request_access_token(credentials["client_id"], credentials["client_secret"], credentials["refresh_token"])
    account = account_of(token)
    apps = call(token, f"{account}/apps?pageSize=1000").get("apps", [])
    daily = read_daily(token, account, today - timedelta(days=2 * WINDOW_DAYS - 1), today)
    return summarize_earnings(daily, games_by_app(apps, games), games, today)


def sign_in(client, port=PORT, open_page=webbrowser.open, account=account_of):
    """Wait until the owner has allowed reading AdMob, and return the lasting permission."""
    state, found = secrets.token_urlsafe(16), {}

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = 5  # A browser may open a spare connection and never use it, which must not block the next one.

        def do_GET(self):
            query = {key: values[0] for key, values in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
            body = f"<!doctype html><meta charset='utf-8'><title>AdMob</title><h1>{answer(query)}</h1>".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Referrer-Policy", "strict-origin")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            """Requests carry Google's sign-in code, which must not be printed."""

    def answer(query):
        again = f"<a href='{address}'>Try again</a>"
        if query.get("state") != state or "code" not in query:
            return f"AdMob is not connected yet. {again}"
        try:
            refresh_token, _ = request_youtube_grant(client["client_id"], client["client_secret"], query["code"], redirect)
            publisher = account(request_access_token(client["client_id"], client["client_secret"], refresh_token))
        except urllib.error.HTTPError as error:
            print(f"::warning::Google refused the AdMob sign-in: {error} {error.read().decode('utf-8', 'replace')[:500]}", flush=True)
            return f"Google refused that sign-in. {again}"
        if not publisher:
            return f"That Google account has no AdMob. Choose the one that owns your games. {again}"
        found.update(client_id=client["client_id"], client_secret=client["client_secret"], refresh_token=refresh_token)
        return "AdMob is connected. You can close this tab."

    with http.server.HTTPServer(("127.0.0.1", port), Handler) as server:
        redirect = f"http://127.0.0.1:{server.server_address[1]}"
        address = youtube_consent_url(client["client_id"], redirect, scope=SCOPE, state=state).replace("&", "&amp;")
        print(f"Waiting for the AdMob sign-in on port {server.server_address[1]}", flush=True)
        open_page(address.replace("&amp;", "&"))
        while not found:
            server.handle_request()
    return found


def connect():
    client = load_json(SHARED_CLIENT, None)
    if not client:
        raise SystemExit(f"The engine's Google sign-in is missing: {SHARED_CLIENT}")
    credentials = sign_in(client)
    save_json(CREDENTIALS, credentials)
    os.chmod(CREDENTIALS, 0o600)
    run("gh", "secret", "set", SECRET, "--repo", HUB_REPO, stdin=json.dumps(credentials))
    print("AdMob is connected and the permission is stored in GitHub.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--connect", action="store_true", required=True, help="Sign in to AdMob")
    parser.parse_args()
    connect()


if __name__ == "__main__":
    main()
