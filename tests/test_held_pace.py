import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine.pace import advance_pace, init_pace_state, resolve_pace_config

APPS = json.loads((Path(__file__).resolve().parents[1] / "apps.json").read_text(encoding="utf-8"))["apps"]


class HeldPaceTests(unittest.TestCase):
    def test_no_channel_ever_goes_past_four_posts_a_day_by_itself(self):
        start = datetime(2026, 12, 27, tzinfo=timezone.utc)
        for slug, app in APPS.items():
            with self.subTest(slug):
                pace = resolve_pace_config(app)
                self.assertEqual(max(pace["rates"]), 4)
                state = dict(init_pace_state(pace, now=start), ceiling=24)
                clean = [{"published_at": (start + timedelta(hours=6 * n)).isoformat()} for n in range(400)]
                state, _ = advance_pace(state, clean, {"en": 5000}, pace, now=start + timedelta(days=90))
                self.assertEqual(state["rate"], 4)


if __name__ == "__main__":
    unittest.main()
