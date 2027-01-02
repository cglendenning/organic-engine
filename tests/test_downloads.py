import contextlib
import gzip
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

from engine import downloads, firestore_sync
from tests.test_iphone_sorting import MODELS

TODAY = date(2027, 1, 1)
PLAY, APPLE = "https://play.google.com/store/apps/details?id=", "https://apps.apple.com/app/id"
GAMES = [
    ("alpha", {"name": "Alpha", "store_links": {"ios": APPLE + "111", "android": PLAY + "com.x.alpha"}}),
    ("ios-only", {"name": "Solo iOS", "store_links": {"ios": APPLE + "222"}}),
    ("android-only", {"name": "Solo Play", "store_links": {"android": PLAY + "com.x.solo"}}),
]

APPLE_HEADER = (
    "Provider\tProvider Country\tSKU\tDeveloper\tTitle\tVersion\tProduct Type Identifier\tUnits\t"
    "Developer Proceeds\tBegin Date\tEnd Date\tCustomer Currency\tCountry Code\tCurrency of Proceeds\t"
    "Apple Identifier\tCustomer Price"
)


def apple_row(product_type, units, apple_id):
    cols = {name: "" for name in APPLE_HEADER.split("\t")}
    cols["Product Type Identifier"] = product_type
    cols["Units"] = str(units)
    cols["Apple Identifier"] = str(apple_id)
    return "\t".join(cols.values())


SWIFT_CHECKS = """
import Foundation

func text(_ value: String) -> [String: Any] { ["stringValue": value] }
func number(_ value: Int) -> [String: Any] { ["integerValue": String(value)] }
func appRow(_ slug: String, _ name: String, _ total: Int, _ prev: Int, _ total30: Int, _ ios: Int?, _ ios30: Int?, _ android: Int?, _ android30: Int?) -> [String: Any] {
    var fields: [String: Any] = [
        "slug": text(slug), "name": text(name),
        "total": number(total), "week_before": number(prev), "total_30d": number(total30),
    ]
    if let ios { fields["ios"] = number(ios) }
    if let ios30 { fields["ios_30d"] = number(ios30) }
    if let android { fields["android"] = number(android) }
    if let android30 { fields["android_30d"] = number(android30) }
    return ["mapValue": ["fields": fields]]
}
let decoded = FirestoreDecoder.decodeStoreDownloads(from: ["fields": [
    "this_week": number(15), "week_before": number(9), "total_30d": number(60),
    "ios_this_week": number(10), "ios_week_before": number(6), "ios_30d": number(42),
    "android_this_week": number(5), "android_week_before": number(3), "android_30d": number(18),
    "ios_through": text("2026-12-31"), "android_through": text("2026-12-29"),
    "measured_at": text("2027-01-01T20:00:00+00:00"),
    "apps": ["arrayValue": ["values": [
        appRow("alpha", "Alpha", 12, 7, 25, 7, 15, 5, 10),
        appRow("ios-only", "Solo iOS", 3, 2, 35, 3, 27, nil, nil),
    ]]],
]])!
print(decoded.total(for: .week), decoded.total(for: .month))
print(decoded.sortedApps(for: .week).map(\\.name).joined(separator: ","))
print(decoded.sortedApps(for: .month).map(\\.name).joined(separator: ","))
for app in decoded.sortedApps(for: .week) {
    print(StoreDownloads.breakdownText(app, window: .week))
}
print(FirestoreDecoder.decodeStoreDownloads(from: [:]) == nil)
"""


class DownloadsParsingTests(unittest.TestCase):
    def test_apple_sales_tsv_counts_only_first_time_downloads_for_registered_apps(self):
        tsv = "\n".join([
            APPLE_HEADER,
            apple_row("1F", 4, "111"),   # universal first-time
            apple_row("1T", 2, "111"),   # iPad first-time
            apple_row("1", 1, "222"),    # iPhone first-time
            apple_row("3F", 9, "111"),   # re-download (ignored)
            apple_row("7F", 50, "111"),  # update (ignored)
            apple_row("IA1", 3, "111"),  # in-app purchase (ignored)
            apple_row("1F", 10, "999"),  # unregistered app (ignored)
        ])
        ios_by_id, _ = downloads.store_ids(GAMES)
        self.assertEqual(downloads.parse_apple_sales_tsv(tsv, ios_by_id), {"alpha": 6, "ios-only": 1})

    def test_google_play_csv_reads_utf16le_utf16be_and_utf8(self):
        csv_text = "Date,Package Name,Daily User Installs\n2026-12-28,com.x.alpha,4\n2026-12-29,com.x.alpha,7\n"
        expected = {date(2026, 12, 28): 4, date(2026, 12, 29): 7}
        self.assertEqual(downloads.parse_play_installs_csv(csv_text.encode("utf-8")), expected)
        self.assertEqual(downloads.parse_play_installs_csv(b"\xff\xfe" + csv_text.encode("utf-16-le")), expected)
        self.assertEqual(downloads.parse_play_installs_csv(b"\xfe\xff" + csv_text.encode("utf-16-be")), expected)

    def test_apple_404_distinguishes_unpublished_day_from_zero_sales_day(self):
        def http_404(detail):
            body = json.dumps({"errors": [{"title": "Not Found", "detail": detail}]}).encode("utf-8")
            return urllib.error.HTTPError("https://api.appstoreconnect.apple.com", 404, "Not Found", {}, io.BytesIO(body))

        def fake_open(req, timeout=20):
            day = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)["filter[reportDate]"][0]
            if day == "2027-01-01":
                raise http_404("Report is not available yet. Daily reports are available by 5 am PT.")
            if day == "2026-12-31":
                raise http_404("There were no sales for the date specified.")
            tsv = f"{APPLE_HEADER}\n{apple_row('1F', 3, '111')}\n"
            return io.BytesIO(gzip.compress(tsv.encode("utf-8")))

        self.assertIsNone(downloads.fetch_apple_day("tok", "87974470", date(2027, 1, 1), urlopen=fake_open))
        self.assertEqual(downloads.fetch_apple_day("tok", "87974470", date(2026, 12, 31), urlopen=fake_open), "")
        self.assertIn("111", downloads.fetch_apple_day("tok", "87974470", date(2026, 12, 30), urlopen=fake_open))

    def test_windows_anchor_to_each_stores_latest_reported_day_and_preserve_nones(self):
        ios_daily = {
            "alpha": {date(2026, 12, 31): 5, date(2026, 12, 25): 2, date(2026, 12, 24): 4, date(2026, 12, 5): 10},
            "ios-only": {date(2026, 12, 30): 3},
        }
        android_daily = {
            "alpha": {date(2026, 12, 29): 6, date(2026, 12, 22): 1, date(2026, 12, 1): 9},
            "android-only": {date(2026, 12, 28): 2},
        }
        summary = downloads.summarize_downloads(
            GAMES, ios_daily, date(2026, 12, 31), android_daily, date(2026, 12, 29),
        )
        self.assertEqual(summary["ios_this_week"], 10)
        self.assertEqual(summary["ios_week_before"], 4)
        self.assertEqual(summary["ios_30d"], 24)
        self.assertEqual(summary["android_this_week"], 8)
        self.assertEqual(summary["android_week_before"], 1)
        self.assertEqual(summary["android_30d"], 18)
        self.assertEqual((summary["this_week"], summary["week_before"], summary["total_30d"]), (18, 5, 42))
        by_slug = {row["slug"]: row for row in summary["apps"]}
        self.assertEqual((by_slug["alpha"]["ios"], by_slug["alpha"]["android"], by_slug["alpha"]["total"]), (7, 6, 13))
        self.assertEqual((by_slug["ios-only"]["ios"], by_slug["ios-only"]["android"]), (3, None))
        self.assertEqual((by_slug["android-only"]["ios"], by_slug["android-only"]["android"]), (None, 2))

    def test_one_store_failing_still_returns_the_other_store(self):
        creds = {"apple": {"issuer_id": "i", "key_id": "k", "private_key": "p", "vendor_number": "v"}, "google": None}
        with patch.object(
            downloads,
            "read_apple_daily",
            return_value=({"alpha": {date(2026, 12, 31): 4}, "ios-only": {}}, date(2026, 12, 31)),
        ):
            summary = downloads.read_downloads(creds, GAMES, TODAY)
        self.assertEqual(summary["ios_this_week"], 4)
        self.assertIsNone(summary["android_this_week"])
        self.assertIsNone(summary["ios_error"])
        self.assertIn("Google Play", summary["android_error"])

    def test_transient_503_is_retried_and_succeeds(self):
        attempts = {"n": 0}

        def flaky_open(req, timeout=20):
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise urllib.error.HTTPError(req.full_url, 503, "Unavailable", {}, io.BytesIO(b"busy"))
            tsv = f"{APPLE_HEADER}\n{apple_row('1F', 2, '111')}\n"
            return io.BytesIO(gzip.compress(tsv.encode("utf-8")))

        result = downloads.fetch_apple_day("tok", "87974470", date(2026, 12, 30), urlopen=flaky_open, sleep=lambda _: None)
        self.assertEqual(attempts["n"], 3)
        self.assertIn("111", result)

    def test_freshness_gate_skips_recent_healthy_sync_and_refreshes_on_age_error_or_new_app(self):
        now = datetime(2027, 1, 1, 20, 0, tzinfo=timezone.utc)
        saved = {
            "measured_at": datetime(2027, 1, 1, 18, 0, tzinfo=timezone.utc).isoformat(),
            "ios_error": None,
            "android_error": None,
            "apps": [{"slug": slug} for slug, _ in GAMES],
        }
        self.assertTrue(downloads.is_fresh(saved, GAMES, now))
        # Stale (>4h) triggers refresh
        self.assertFalse(downloads.is_fresh({**saved, "measured_at": datetime(2027, 1, 1, 15, 0, tzinfo=timezone.utc).isoformat()}, GAMES, now))
        # Previous store error triggers refresh
        self.assertFalse(downloads.is_fresh({**saved, "android_error": "HTTP 503"}, GAMES, now))
        # Newly registered app triggers refresh
        self.assertFalse(downloads.is_fresh(saved, GAMES + [("new-game", {"name": "New"})], now))

    def test_merge_with_previous_preserves_last_good_store_on_partial_outage(self):
        previous = {
            "this_week": 15, "week_before": 9, "total_30d": 50,
            "ios_this_week": 10, "ios_week_before": 6, "ios_30d": 32,
            "android_this_week": 5, "android_week_before": 3, "android_30d": 18,
            "ios_through": "2026-12-31", "android_through": "2026-12-28",
            "apps": [
                {"slug": "alpha", "name": "Alpha", "total": 12, "week_before": 7, "total_30d": 40,
                 "ios": 7, "ios_week_before": 4, "ios_30d": 22, "android": 5, "android_week_before": 3, "android_30d": 18},
                {"slug": "ios-only", "name": "Solo iOS", "total": 3, "week_before": 2, "total_30d": 10,
                 "ios": 3, "ios_week_before": 2, "ios_30d": 10, "android": None, "android_week_before": None, "android_30d": None},
            ],
        }
        # Apple transiently fails; Google Play updates cleanly to 9 this week
        fresh = {
            "this_week": 9, "week_before": 4, "total_30d": 24,
            "ios_this_week": None, "ios_week_before": None, "ios_30d": None,
            "android_this_week": 9, "android_week_before": 4, "android_30d": 24,
            "ios_through": None, "android_through": "2026-12-29",
            "ios_error": "HTTP 503", "android_error": None,
            "apps": [
                {"slug": "alpha", "name": "Alpha", "total": 9, "week_before": 4, "total_30d": 24,
                 "ios": None, "ios_week_before": None, "ios_30d": None, "android": 9, "android_week_before": 4, "android_30d": 24},
                {"slug": "ios-only", "name": "Solo iOS", "total": 0, "week_before": 0, "total_30d": 0,
                 "ios": None, "ios_week_before": None, "ios_30d": None, "android": None, "android_week_before": None, "android_30d": None},
            ],
        }
        merged = downloads.merge_with_previous(fresh, previous)
        self.assertEqual(merged["ios_through"], "2026-12-31")
        self.assertEqual(merged["android_through"], "2026-12-29")
        self.assertEqual(merged["ios_this_week"], 10)
        self.assertEqual(merged["android_this_week"], 9)
        self.assertEqual(merged["this_week"], 19)
        self.assertEqual(merged["ios_error"], "HTTP 503")
        by_slug = {r["slug"]: r for r in merged["apps"]}
        self.assertEqual((by_slug["alpha"]["ios"], by_slug["alpha"]["android"], by_slug["alpha"]["total"]), (7, 9, 16))
        self.assertEqual((by_slug["ios-only"]["ios"], by_slug["ios-only"]["android"]), (3, None))


class SyncDownloadsTests(unittest.TestCase):
    def sync(self, read, existing_fields=None, now=None):
        written, log = {}, io.StringIO()
        with patch.multiple(
            firestore_sync,
            load_download_credentials=lambda: {"apple": {"key_id": "k"}},
            read_downloads=read,
            read_fields=lambda project, token, path: existing_fields or {},
            list_registered_apps=lambda *args, **kwargs: GAMES,
            load_service_account=lambda path=None: {"project_id": "p"},
            mint_service_account_token=lambda account: "t",
            load_read_key=lambda: "key",
            write_firestore_document=lambda project, path, data, token: written.update({path: data}),
        ), contextlib.redirect_stdout(log):
            done = firestore_sync.sync_downloads(
                "apps.json",
                now=now or datetime(2027, 1, 1, 20, tzinfo=timezone.utc),
            )
        return done, written, log.getvalue()

    def test_counts_go_to_private_feed_and_never_to_public_log(self):
        done, written, log = self.sync(lambda *args, **kwargs: {"this_week": 27, "week_before": 19, "apps": []})
        self.assertIs(done, True)
        self.assertEqual(written["organic_engine_feeds/key-downloads"]["this_week"], 27)
        self.assertEqual(log, "")

    def test_skips_api_fetch_when_saved_document_is_fresh(self):
        called = {"n": 0}

        def should_not_run(*args, **kwargs):
            called["n"] += 1
            return {}

        existing = firestore_sync.to_firestore_document({
            "measured_at": "2027-01-01T19:00:00+00:00",
            "ios_error": None,
            "android_error": None,
            "apps": [{"slug": slug} for slug, _ in GAMES],
        })["fields"]
        done, written, log = self.sync(should_not_run, existing_fields=existing)
        self.assertIs(done, True)
        self.assertEqual(called["n"], 0)
        self.assertEqual(written, {})
        self.assertEqual(log, "")

    def test_store_failure_logs_warning_and_keeps_last_feed_intact(self):
        def down(*args, **kwargs):
            raise RuntimeError("both down")

        done, written, log = self.sync(down)
        self.assertEqual((done, written), (False, {}))
        self.assertIn("Could not read store downloads", log)


@unittest.skipUnless(sys.platform == "darwin", "the iPhone app's code is checked on a Mac")
class PhoneStoreDownloadsTests(unittest.TestCase):
    def test_store_downloads_model_decodes_and_sorts_by_window(self):
        with tempfile.TemporaryDirectory() as folder:
            main, program = Path(folder) / "main.swift", Path(folder) / "check"
            main.write_text(SWIFT_CHECKS, encoding="utf-8")
            subprocess.run(["xcrun", "swiftc", str(MODELS), str(main), "-o", str(program)], check=True)
            lines = subprocess.check_output([str(program)], text=True).splitlines()
        self.assertEqual(lines, [
            "15 60",
            "Alpha,Solo iOS",
            "Solo iOS,Alpha",
            "App Store 7 • Google Play 5",
            "App Store 3 • Google Play —",
            "true",
        ])

    def test_ios_app_has_fourth_stores_tab(self):
        content = (Path(__file__).resolve().parents[1] / "ios" / "OrganicEngineMonitor" / "Sources" / "ContentView.swift").read_text(encoding="utf-8")
        self.assertIn("StoreDownloadsTab()", content)
        self.assertIn('Label("Stores"', content)


if __name__ == "__main__":
    unittest.main()
