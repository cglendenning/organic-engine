import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from engine import earnings, firestore_sync
from tests.test_iphone_sorting import MODELS

TODAY = date(2026, 12, 31)
PLAY, APPLE = "https://play.google.com/store/apps/details?id=", "https://apps.apple.com/us/app/id"
GAMES = [
    ("alpha", {"name": "Alpha", "store_links": {"ios": APPLE + "11", "android": PLAY + "com.x.alpha"}}),
    ("beta", {"name": "Beta: Suit & Swing"}),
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
    "this_week": number(1_234_567_890), "week_before": number(4_000), "measured_at": text("2026-12-31T20:00:00+00:00"),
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
    def test_apps_are_matched_by_store_id_package_and_name(self):
        found = earnings.games_by_app([
            {"appKey": "k1", "trackId": "11", "appName": "Renamed App"},
            {"appKey": "k2", "bundleId": "com.x.alpha", "appName": "alpha android"},
            {"appKey": "k3", "appName": "Beta (iOS)"},
            {"appKey": "k4", "trackId": "99", "appName": "Beta"},
            {"appKey": "k5", "appName": "Stranger"},
        ], GAMES)
        self.assertEqual(found, {
            "k1": "alpha",
            "k2": "alpha",
            "k3": "beta",
            "k4": earnings.OTHER,
            "k5": earnings.OTHER,
        })

    def test_two_weeks_are_compared_and_a_game_without_ads_is_left_out(self):
        daily = [
            (date(2026, 12, 31), "a", 5), (date(2026, 12, 25), "a2", 7), (date(2026, 12, 24), "a", 11),
            (date(2026, 12, 18), "z", 13), (date(2026, 12, 17), "a", 1000), (date(2026, 12, 31), "s", 2000),
            (date(2026, 12, 31), "z", 90),
        ]
        summary = earnings.summarize_earnings(daily, {"a": "alpha", "a2": "alpha", "s": "shop", "z": earnings.OTHER}, GAMES, TODAY)
        self.assertEqual((summary["this_week"], summary["week_before"]), (102, 24))
        self.assertEqual(
            [(app["name"], app["micros"]) for app in summary["apps"]],
            [("Alpha", 12), ("Beta: Suit & Swing", 0), ("Other apps", 90)],
        )

    def test_the_levelplay_report_is_read_by_day_and_app(self):
        asked = []

        def urlopen(request, timeout):
            asked.append((request.full_url, request.get_header("Authorization")))
            return io.BytesIO(json.dumps({
                "data": [
                    {"date": "2026-12-30", "appKey": "k1", "revenue": 0.42},
                    {"date": "2026-12-31", "appKey": "k1", "revenue": 0},
                ],
                "page": 1,
                "pageSize": 2,
                "totalResults": 2,
            }).encode())

        rows = earnings.read_daily("tok", date(2026, 12, 18), TODAY, urlopen)
        self.assertEqual(rows, [(date(2026, 12, 30), "k1", 420_000), (TODAY, "k1", 0)])
        query = urllib.parse.parse_qs(urllib.parse.urlparse(asked[0][0]).query)
        self.assertEqual(query["startDate"], ["2026-12-18"])
        self.assertEqual(query["endDate"], ["2026-12-31"])
        self.assertEqual(query["breakdowns"], ["date,app"])
        self.assertEqual(query["metrics"], ["revenue"])
        self.assertEqual(asked[0][1], "Bearer tok")

    def test_empty_levelplay_report_returns_no_rows(self):
        rows = earnings.read_daily("tok", date(2026, 12, 18), TODAY, lambda req, timeout: io.BytesIO(b""))
        self.assertEqual(rows, [])

    def test_token_exchange_strips_quotes(self):
        seen = {}

        def urlopen(request, timeout):
            seen["url"] = request.full_url
            seen["secret"] = request.get_header("Secretkey")
            seen["refresh"] = request.get_header("Refreshtoken")
            return io.BytesIO(b'"jwt-token-value"')

        self.assertEqual(earnings.request_token("sec", "ref", urlopen=urlopen), "jwt-token-value")
        self.assertEqual(seen, {
            "url": f"{earnings.BASE}/partners/publisher/auth",
            "secret": "sec",
            "refresh": "ref",
        })


class SyncTests(unittest.TestCase):
    def sync(self, read):
        written, log = {}, io.StringIO()
        with patch.multiple(
            firestore_sync,
            load_credentials=lambda: {"secret_key": "s", "refresh_token": "r"},
            read_earnings=read,
            list_registered_apps=lambda *args, **kwargs: GAMES,
            load_service_account=lambda path=None: {"project_id": "p"},
            mint_service_account_token=lambda account: "t",
            load_read_key=lambda: "key",
            write_firestore_document=lambda project, path, data, token: written.update({path: data}),
        ), contextlib.redirect_stdout(log):
            done = firestore_sync.sync_earnings("apps.json", now=datetime(2026, 12, 31, 20, tzinfo=timezone.utc))
        return done, written, log.getvalue()

    def test_amounts_go_to_the_private_feed_and_never_to_the_public_log(self):
        done, written, log = self.sync(lambda *args: {"this_week": 487402, "week_before": 1, "apps": []})
        self.assertIs(done, True)
        self.assertEqual(written["organic_engine_feeds/key-earnings"]["this_week"], 487402)
        self.assertEqual(log, "")

    def test_levelplay_being_down_is_logged_and_leaves_the_last_answer_in_place(self):
        def down(*args):
            raise urllib.error.URLError("no answer")

        done, written, log = self.sync(down)
        self.assertEqual((done, written), (False, {}))
        self.assertIn("Could not read Unity LevelPlay", log)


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
