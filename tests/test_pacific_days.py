import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from engine.days import pacific_day
from engine.publish import count_posts_today
from tests.test_iphone_sorting import MODELS

CHECKS = """
import Foundation

func at(_ text: String) -> Date { ISO8601DateFormatter().date(from: text)! }
print(Pacific.day(at("2026-12-28T07:59:00Z")), Pacific.day(at("2026-12-28T08:00:00Z")), Pacific.day(at("2026-07-01T07:00:00Z")))
print(Pacific.text(at("2026-12-28T01:05:00Z"), date: .short, time: .short))
var ledger = ClickLedger()
print(ledger.firstDayToRead(now: at("2026-12-28T01:00:00Z")))
ledger.add(["2026-12-27__a__youtube__ios": 2, "2026-12-21__a__youtube__ios": 3, "2026-12-20__a__youtube__ios": 4])
let clicks = ledger.summary(names: ["a": "Alpha"], now: at("2026-12-28T01:00:00Z"))
print(clicks.thisWeek, clicks.weekBefore)
print(ledger.firstDayToRead(now: at("2026-11-02T07:30:00Z")), ledger.firstDayToRead(now: at("2026-03-09T06:30:00Z")))
"""


def moment(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


class PacificDayTests(unittest.TestCase):
    def test_a_day_starts_at_midnight_pacific_in_winter_and_summer(self):
        self.assertEqual(pacific_day(moment("2026-12-28T07:59:00")), date(2026, 12, 27))
        self.assertEqual(pacific_day(moment("2026-12-28T08:00:00")), date(2026, 12, 28))
        self.assertEqual(pacific_day(moment("2026-07-01T07:00:00")), date(2026, 7, 1))

    def test_posts_today_are_those_since_midnight_pacific(self):
        history = [{"target": "youtube", "published_at": f"2026-12-{at}+00:00"} for at in ("27T07:59:00", "27T08:00:00", "28T00:30:00")]
        history += [{"target": "instagram", "published_at": "2026-12-28T00:30:00Z"}, {"target": "youtube", "published_at": None}]
        self.assertEqual(count_posts_today(history, "youtube", now=moment("2026-12-28T01:00:00")), 2)
        self.assertEqual(count_posts_today(history, "youtube", now=moment("2026-12-28T08:00:00")), 0)


@unittest.skipUnless(sys.platform == "darwin", "the iPhone app's code is checked on a Mac")
class PhoneTests(unittest.TestCase):
    def test_the_app_counts_and_shows_pacific_days_wherever_the_phone_is(self):
        with tempfile.TemporaryDirectory() as folder:
            main, program = Path(folder) / "main.swift", Path(folder) / "check"
            main.write_text(CHECKS, encoding="utf-8")
            subprocess.run(["xcrun", "swiftc", str(MODELS), str(main), "-o", str(program)], check=True)
            lines = subprocess.check_output([str(program)], text=True, env={"TZ": "Asia/Tokyo"}).splitlines()
        self.assertEqual(lines[0], "2026-12-27 2026-12-28 2026-07-01")
        self.assertEqual(lines[1].replace("\u202f", " "), "12/27/26, 5:05 PM")
        self.assertEqual(lines[2:4], ["2026-12-14", "5 4"])
        self.assertEqual(lines[4], "2026-10-31 2026-03-07")


if __name__ == "__main__":
    unittest.main()
