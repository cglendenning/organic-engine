import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine.learning import ingest_observations, rebuild_learning_state, resolve_learning_config
from tests.test_iphone_sorting import MODELS

NOW = datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc)
APPS = json.loads((Path(__file__).resolve().parents[1] / "apps.json").read_text(encoding="utf-8"))["apps"]
CHECKS = """
import Foundation
let snapshot = FirestoreDecoder.decodeSnapshot(from: ["fields": ["apps": ["arrayValue": ["values": [["mapValue": ["fields": [
    "slug": ["stringValue": "a"],
    "learning": ["mapValue": ["fields": ["policy": ["stringValue": "thompson"], "score_after_hours": ["integerValue": "36"]]]],
]]]]]]]])!
print(snapshot.apps[0].learning.explanation)
"""


def learned(clips):
    """Learning state for one game after `clips`: (style, hours since posting, views, percent watched)."""
    cfg = resolve_learning_config(APPS["neon-connect"])
    posts = [{"id": f"p{n}", "persona": style} for n, (style, *_) in enumerate(clips)]
    published = [(NOW - timedelta(hours=hours)).isoformat() for _, hours, *_ in clips]
    pack = {
        "root": Path("a"), "config": {"slug": "a"}, "queue": {"posts": posts},
        "history": [
            {"post_id": f"p{n}", "video_id": f"v{n}", "target": "youtube", "published_at": at}
            for n, at in enumerate(published)
        ],
    }
    videos = {
        f"v{n}": {"post_id": f"p{n}", "published_at": published[n], "views": views, "avg_view_pct": watched}
        for n, (_, _, views, watched) in enumerate(clips)
    }
    return rebuild_learning_state(pack, ingest_observations(pack, {"videos": videos}, cfg, now=NOW), cfg, now=NOW)


class LearningWindowTests(unittest.TestCase):
    def test_every_game_scores_clips_after_a_day(self):
        for slug, app in APPS.items():
            with self.subTest(slug):
                self.assertEqual(resolve_learning_config(app)["mature_hours"], 24)

    def test_a_clip_counts_from_24_hours_and_not_before(self):
        arms = learned([("early", 23, 900, None), ("ready", 25, 900, None)])["arms"]
        self.assertEqual((arms["early"]["n"], arms["ready"]["n"]), (0, 1))
        self.assertGreater(arms["ready"]["expected_reward"], arms["early"]["expected_reward"])

    def test_late_watch_time_does_not_mark_a_clip_down(self):
        arms = learned([("measured", 30, 100, 39.3), ("unmeasured", 30, 100, None)])["arms"]
        self.assertEqual(arms["measured"]["expected_reward"], arms["unmeasured"]["expected_reward"])

    @unittest.skipUnless(sys.platform == "darwin", "the iPhone app's code is checked on a Mac")
    def test_the_app_states_the_window_in_use(self):
        with tempfile.TemporaryDirectory() as folder:
            main, program = Path(folder) / "main.swift", Path(folder) / "check"
            main.write_text(CHECKS, encoding="utf-8")
            subprocess.run(["xcrun", "swiftc", str(MODELS), str(main), "-o", str(program)], check=True)
            self.assertIn("36 hours after it goes up", subprocess.check_output([str(program)], text=True))


if __name__ == "__main__":
    unittest.main()
