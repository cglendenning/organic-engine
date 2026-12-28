import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

from engine.clicks import add_finished_days
from tests.test_iphone_sorting import MODELS

CHECKS = """
import Foundation

let now = ISO8601DateFormatter().date(from: "2026-12-28T20:00:00Z")!
var ledger = ClickLedger()
ledger.add(["2026-12-28__a__youtube__ios": 2, "2026-12-28__a__friend__ios": 5])
let clicks = ledger.summary(names: ["a": "Alpha"], now: now)
print("\\(clicks.allTime["a"] ?? 0) \\(clicks.thisWeek)")
"""


class YouTubeConversionTests(unittest.TestCase):
    def test_a_friends_tap_is_never_set_beside_youtube_views(self):
        counts = {"2026-12-27__a__youtube__ios": 3, "2026-12-27__a__friend__ios": 9}
        saved = add_finished_days({"through": "", "totals": {}}, counts, {"a": "Alpha"}, date(2026, 12, 28))
        self.assertEqual(saved["totals"], {"a": 3})

    @unittest.skipUnless(sys.platform == "darwin", "the iPhone app's code is checked on a Mac")
    def test_the_app_leaves_a_friends_tap_out_of_conversion_but_counts_the_download(self):
        with tempfile.TemporaryDirectory() as folder:
            main, program = Path(folder) / "main.swift", Path(folder) / "check"
            main.write_text(CHECKS, encoding="utf-8")
            subprocess.run(["xcrun", "swiftc", str(MODELS), str(main), "-o", str(program)], check=True)
            self.assertEqual(subprocess.check_output([str(program)], text=True).strip(), "2 7")


if __name__ == "__main__":
    unittest.main()
