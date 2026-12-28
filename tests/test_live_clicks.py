import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_iphone_sorting import MODELS

CHECKS = """
import Foundation

func row(_ name: String, _ n: Int) -> [String: Any] {
    ["document": ["name": "projects/p/databases/(default)/documents/organic_engine_clicks/" + name,
                  "fields": ["n": ["integerValue": String(n)]]]]
}
func show(_ clicks: DownloadClicks) {
    print("\\(clicks.thisWeek) \\(clicks.weekBefore) " + clicks.apps.map { "\\($0.name)=\\($0.clicks)" }.joined(separator: ","))
}
let now = ISO8601DateFormatter().date(from: "2026-12-28T09:30:00Z")!
let names = ["a": "Alpha", "b": "Beta", "c": "Gamma"]
var ledger = ClickLedger()
print(ledger.firstDayToRead(now: now))
ledger.add(FirestoreDecoder.decodeCounts(from: [
    row("2026-12-28__a__youtube__ios", 2), row("2026-12-22__b__pinterest__android", 5), row("2026-12-21__a__youtube__ios", 7),
    row("2026-12-15__a__youtube__ios", 1), row("2026-12-14__a__youtube__ios", 90), row("2026-12-28__junk__youtube__ios", 40),
    ["readTime": "t"],
]))
show(ledger.summary(names: names, now: now))
print(ledger.firstDayToRead(now: now))
ledger.add(FirestoreDecoder.decodeCounts(from: [row("2026-12-28__a__youtube__ios", 6)]))
show(ledger.summary(names: names, now: now))
"""


@unittest.skipUnless(sys.platform == "darwin", "the iPhone app's code is checked on a Mac")
class LiveClickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            main, program = Path(folder) / "main.swift", Path(folder) / "check"
            main.write_text(CHECKS, encoding="utf-8")
            subprocess.run(["xcrun", "swiftc", str(MODELS), str(main), "-o", str(program)], check=True)
            cls.lines = subprocess.check_output([str(program)], text=True).splitlines()

    def test_seven_days_sit_beside_the_seven_before_and_unknown_games_are_left_out(self):
        self.assertEqual(self.lines[1], "7 8 Beta=5,Alpha=2,Gamma=0")

    def test_a_new_tap_replaces_todays_count_and_keeps_the_rest(self):
        self.assertEqual(self.lines[3], "11 8 Alpha=6,Beta=5,Gamma=0")

    def test_only_the_first_look_reads_two_weeks(self):
        self.assertEqual((self.lines[0], self.lines[2]), ("2026-12-15", "2026-12-27"))


if __name__ == "__main__":
    unittest.main()
