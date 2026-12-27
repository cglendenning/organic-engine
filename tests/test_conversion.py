import io
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from datetime import date
from pathlib import Path

from engine.clicks import add_finished_days, read_totals
from tests.test_iphone_sorting import MODELS

TODAY = date(2026, 12, 28)
CHECKS = """
import Foundation

func app(_ slug: String, _ views: Int) -> [String: Any] {
    ["mapValue": ["fields": ["slug": ["stringValue": slug], "performance": ["mapValue": ["fields": [
        "views": ["integerValue": "9000"], "views_since_counting": ["integerValue": String(views)]]]]]]]
}
let apps = FirestoreDecoder.decodeSnapshot(from: ["fields": ["apps": ["arrayValue": ["values": [app("a", 800), app("b", 99)]]]]])!.apps
for app in apps { print(app.conversionText(clicks: 2)) }
let totals = FirestoreDecoder.decodeClickTotals(from: ["fields": [
    "through": ["stringValue": "2026-12-27"], "totals": ["mapValue": ["fields": ["a": ["integerValue": "30"]]]]]])
var ledger = ClickLedger()
ledger.add(["2026-12-28__a__youtube__ios": 2, "2026-12-27__a__youtube__ios": 5, "2026-12-28__b__youtube__ios": 1])
let now = ISO8601DateFormatter().date(from: "2026-12-28T09:00:00Z")!
let clicks = ledger.summary(names: ["a": "Alpha", "b": "Beta"], now: now, totals: totals)
print(clicks.allTime["a"]!, clicks.allTime["b"]!)
"""


class TotalsTests(unittest.TestCase):
    def test_finished_days_are_added_once_and_today_waits(self):
        counts = {"2026-12-28__a__youtube__ios": 9, "2026-12-27__a__youtube__ios": 4, "2026-12-26__a__youtube__ios": 3,
                  "2026-12-27__b__youtube__ios": 1, "2026-12-27__junk__youtube__ios": 50}
        saved = add_finished_days({"through": "2026-12-26", "totals": {"a": 3}}, counts, {"a": "Alpha", "b": "Beta"}, TODAY)
        self.assertEqual(saved, {"through": "2026-12-27", "totals": {"a": 7, "b": 1}})
        self.assertEqual(add_finished_days(saved, counts, {"a": "Alpha", "b": "Beta"}, TODAY), saved)

    def test_saved_totals_are_read_back_and_a_first_run_starts_empty(self):
        reply = b'{"fields": {"through": {"stringValue": "d"}, "totals": {"mapValue": {"fields": {"a": {"integerValue": "7"}}}}}}'
        self.assertEqual(read_totals("p", "t", "x", lambda request, timeout: io.BytesIO(reply)), {"through": "d", "totals": {"a": 7}})

        def missing(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
        self.assertEqual(read_totals("p", "t", "x", missing), {"through": "", "totals": {}})


@unittest.skipUnless(sys.platform == "darwin", "the iPhone app's code is checked on a Mac")
class ConversionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            main, program = Path(folder) / "main.swift", Path(folder) / "check"
            main.write_text(CHECKS, encoding="utf-8")
            subprocess.run(["xcrun", "swiftc", str(MODELS), str(main), "-o", str(program)], check=True)
            cls.lines = subprocess.check_output([str(program)], text=True).splitlines()

    def test_conversion_counts_only_views_since_clicks_were_counted(self):
        self.assertEqual(self.lines[0], "0.25% conversion")

    def test_a_handful_of_views_gives_no_rate(self):
        self.assertEqual(self.lines[1], "99 of 100 new views needed for conversion")

    def test_all_clicks_are_the_saved_days_plus_the_live_ones(self):
        self.assertEqual(self.lines[2], "32 1")


if __name__ == "__main__":
    unittest.main()
