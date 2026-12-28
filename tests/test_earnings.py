import contextlib
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from engine import earnings, firestore_sync
from tests.test_iphone_sorting import MODELS

TODAY = date(2026, 12, 28)
PLAY, APPLE = "https://play.google.com/store/apps/details?id=", "https://apps.apple.com/us/app/id"
GAMES = [
    ("alpha", {"name": "Alpha", "store_links": {"ios": APPLE + "11", "android": PLAY + "com.x.alpha"}}),
    ("beta", {"name": "Beta"}),
    ("shop", {"name": "Shop", "ads": False, "store_links": {"ios": APPLE + "33"}}),
]
CHECKS = """
import Foundation

func text(_ value: String) -> [String: Any] { ["stringValue": value] }
func number(_ value: Int) -> [String: Any] { ["integerValue": String(value)] }
func game(_ name: String, _ micros: Int) -> [String: Any] {
    ["mapValue": ["fields": ["name": text(name), "micros": number(micros)]]]
}
let earnings = FirestoreDecoder.decodeEarnings(from: ["fields": [
    "this_week": number(1_234_567_890), "week_before": number(4_000), "measured_at": text("2026-12-28T20:00:00+00:00"),
    "apps": ["arrayValue": ["values": [game("Alpha", 331_857), game("Beta", 0), game("Other apps", 9_000)]]],
]])!
let clicks = DownloadClicks(
    thisWeek: 1, weekBefore: 0, apps: [ClickCount(name: "Alpha", clicks: 1), ClickCount(name: "Beta", clicks: 0)],
    allTime: [:], checkedAt: Date())
print(Earnings.dollars(earnings.thisWeek), Earnings.dollars(earnings.weekBefore))
for game in earnings.games { print(Earnings.text(game, clicks: clicks)) }
print(Earnings.text(earnings.games[0], clicks: nil))
print(FirestoreDecoder.decodeEarnings(from: [:]) == nil)
"""


class EarningsTests(unittest.TestCase):
    def test_apps_are_matched_by_store_page_and_by_name_until_admob_knows_the_page(self):
        found = earnings.games_by_app([
            {"appId": "1", "linkedAppInfo": {"appStoreId": "11"}, "manualAppInfo": {"displayName": "Old name"}},
            {"appId": "2", "linkedAppInfo": {"appStoreId": "com.x.alpha"}},
            {"appId": "3", "manualAppInfo": {"displayName": "beta"}},
            {"appId": "4", "linkedAppInfo": {"appStoreId": "99"}, "manualAppInfo": {"displayName": "Beta"}},
            {"appId": "5", "manualAppInfo": {"displayName": "Stranger"}},
        ], GAMES)
        self.assertEqual(found, {"1": "alpha", "2": "alpha", "3": "beta", "4": earnings.OTHER, "5": earnings.OTHER})

    def test_two_weeks_are_compared_and_a_game_without_ads_is_left_out(self):
        daily = [
            (date(2026, 12, 28), "a", 5), (date(2026, 12, 22), "a2", 7), (date(2026, 12, 21), "a", 11),
            (date(2026, 12, 15), "z", 13), (date(2026, 12, 14), "a", 1000), (date(2026, 12, 28), "s", 2000),
            (date(2026, 12, 28), "z", 90),
        ]
        summary = earnings.summarize_earnings(daily, {"a": "alpha", "a2": "alpha", "s": "shop", "z": earnings.OTHER}, GAMES, TODAY)
        self.assertEqual((summary["this_week"], summary["week_before"]), (102, 24))
        self.assertEqual([(app["name"], app["micros"]) for app in summary["apps"]], [("Alpha", 12), ("Beta", 0), ("Other apps", 90)])

    def test_the_report_is_read_by_day_and_app(self):
        asked = []

        def urlopen(request, timeout):
            asked.append(json.loads(request.data))
            return io.BytesIO(json.dumps([
                {"header": {}},
                {"row": {"dimensionValues": {"DATE": {"value": "20261227"}, "APP": {"value": "a"}},
                         "metricValues": {"ESTIMATED_EARNINGS": {"microsValue": "42"}}}},
                {"row": {"dimensionValues": {"DATE": {"value": "20261228"}, "APP": {"value": "a"}}, "metricValues": {}}},
                {"footer": {"matchingRowCount": "2"}},
            ]).encode())

        rows = earnings.read_daily("t", "accounts/pub-1", date(2026, 12, 15), TODAY, urlopen)
        self.assertEqual(rows, [(date(2026, 12, 27), "a", 42), (TODAY, "a", 0)])
        self.assertEqual(asked[0]["reportSpec"]["dateRange"]["startDate"], {"year": 2026, "month": 12, "day": 15})


class SyncTests(unittest.TestCase):
    def sync(self, read):
        written, log = {}, io.StringIO()
        with patch.multiple(
            firestore_sync,
            load_credentials=lambda: {"client_id": "i"},
            read_earnings=read,
            list_registered_apps=lambda *args, **kwargs: GAMES,
            load_service_account=lambda path=None: {"project_id": "p"},
            mint_service_account_token=lambda account: "t",
            load_read_key=lambda: "key",
            write_firestore_document=lambda project, path, data, token: written.update({path: data}),
        ), contextlib.redirect_stdout(log):
            done = firestore_sync.sync_earnings("apps.json", now=datetime(2026, 12, 28, 20, tzinfo=timezone.utc))
        return done, written, log.getvalue()

    def test_amounts_go_to_the_private_feed_and_never_to_the_public_log(self):
        done, written, log = self.sync(lambda *args: {"this_week": 487402, "week_before": 1, "apps": []})
        self.assertIs(done, True)
        self.assertEqual(written["organic_engine_feeds/key-earnings"]["this_week"], 487402)
        self.assertEqual(log, "")

    def test_admob_being_down_is_logged_and_leaves_the_last_answer_in_place(self):
        def down(*args):
            raise urllib.error.URLError("no answer")

        done, written, log = self.sync(down)
        self.assertEqual((done, written), (False, {}))
        self.assertIn("Could not read AdMob", log)


class SignInTests(unittest.TestCase):
    def test_only_a_genuine_sign_in_to_an_account_with_admob_is_kept(self):
        accounts, pages = [None, "accounts/pub-1"], []

        def browse(address):
            asked = urllib.parse.parse_qs(urllib.parse.urlparse(address).query)
            self.assertEqual(asked["scope"], [earnings.SCOPE])

            def visit():
                for state in ("forged", asked["state"][0], asked["state"][0]):
                    query = urllib.parse.urlencode({"code": "c", "state": state})
                    with urllib.request.urlopen(f"{asked['redirect_uri'][0]}/?{query}", timeout=15) as reply:
                        pages.append(reply.read().decode())
            visits.append(threading.Thread(target=visit))
            visits[0].start()

        visits = []
        with patch.object(earnings, "request_youtube_grant", lambda *_: ("refresh", None)), \
                patch.object(earnings, "request_access_token", lambda *_: "token"), contextlib.redirect_stdout(io.StringIO()):
            found = earnings.sign_in({"client_id": "i", "client_secret": "s"}, 0, browse, lambda token: accounts.pop(0))
        visits[0].join(timeout=20)
        self.assertEqual(found["refresh_token"], "refresh")
        self.assertIn("not connected yet", pages[0])
        self.assertIn("has no AdMob", pages[1])
        self.assertIn("AdMob is connected", pages[2])


@unittest.skipUnless(sys.platform == "darwin", "the iPhone app's code is checked on a Mac")
class PhoneTests(unittest.TestCase):
    def test_the_card_shows_dollars_beside_clicks(self):
        with tempfile.TemporaryDirectory() as folder:
            main, program = Path(folder) / "main.swift", Path(folder) / "check"
            main.write_text(CHECKS, encoding="utf-8")
            subprocess.run(["xcrun", "swiftc", str(MODELS), str(main), "-o", str(program)], check=True)
            lines = subprocess.check_output([str(program)], text=True).splitlines()
        self.assertEqual(lines, [
            "$1,234.57 $0.00", "$0.33 • 1 click", "$0.00 • 0 clicks", "$0.01", "$0.33", "true"])


if __name__ == "__main__":
    unittest.main()
