import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine.bot_history import clips_recorded_since
from engine.learning import next_score_at, resolve_learning_config
from engine.pace import init_pace_state, resolve_pace_config
from engine.volume import diagnose_app, diagnose_fleet

NOW = datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc)
CADENCE = {"cadence": {"repeat_policy": "never", "adaptive": {
    "enabled": True, "rates": [2, 4, 8], "start_rate": 4, "spread": True, "clean_days": 4, "stock_days": 3,
    "slots": [{"cron": "0 2 * * *", "order": 1}],
}}}


def ago(hours):
    return NOW - timedelta(hours=hours)


def diagnose(slug, clips, posted_hours, since_hours=24, hidden=(), recorded=0, checked_hours=0.5):
    cfg = resolve_pace_config(CADENCE)
    state = dict(init_pace_state(cfg, now=NOW), since=ago(since_hours).isoformat())
    history = [
        {"post_id": f"old{n}", "video_id": f"v{n}", "target": "youtube", "published_at": ago(h).isoformat()}
        for n, h in enumerate(posted_hours)
    ]
    videos = {
        f"v{n}": {"privacy_status": "private" if n in hidden else "public", "upload_status": "processed"}
        for n in range(len(posted_hours))
    }
    times = [ago(h) for h in posted_hours]
    return diagnose_app(
        {"slug": slug, "name": slug.upper()}, {"posts": [{"id": f"c{n}"} for n in range(clips)]}, history,
        [{"published_dt": t} for t in times], times, state, cfg, [], NOW,
        metrics={"updated_at": ago(checked_hours).isoformat(), "videos": videos}, clips_recorded=recorded,
    )


class VolumeEvidenceTests(unittest.TestCase):
    def _lines(self, *apps):
        return [(e["text"], e["at"]) for e in diagnose_fleet(list(apps))["evidence"]]

    def test_the_wait_names_every_game_and_says_whose_rule_it_is(self):
        fleet = diagnose_fleet([diagnose("a", 40, [1]), diagnose("b", 40, [1])])
        self.assertEqual(fleet["apps"], ["A", "B"])
        self.assertIn("our own safety rule, not a YouTube limit", fleet["detail"])

    def test_the_wait_is_backed_by_what_was_measured(self):
        first = diagnose("a", 40, [1, 6, 30], since_hours=24, recorded=5)
        second = diagnose("b", 30, [2], since_hours=10, recorded=7)
        self.assertEqual(self._lines(first, second), [
            ("YouTube is still showing 3 of the 3 clips posted at this pace. Checked", ago(0.5).isoformat()),
            ("3 clips went out in the last 24 hours.", None),
            ("Clips are not what is stopping us. B has the fewest for its next step: 30 ready, 24 needed.", None),
            ("The bots recorded 12 clips in the last 24 hours. The next step uses 16 a day.", None),
            ("A can go from 4 to 8 a day on", ago(24 - 96).isoformat()),
            ("B is the last, on", ago(10 - 96).isoformat()),
        ])

    def test_a_hidden_clip_and_a_shortage_both_show(self):
        lines = [text for text, _ in self._lines(diagnose("a", 9, [1, 6], hidden=[1]))]
        self.assertIn("YouTube is still showing 1 of the 2 clips posted at this pace. Checked", lines)
        self.assertIn("Clips are also short. A has the fewest for its next step: 9 ready, 24 needed.", lines)

    def test_a_clip_newer_than_the_check_is_not_called_missing(self):
        self.assertEqual(diagnose("a", 40, [0.2, 3])["facts"]["clips_checked"], 1)

    def test_too_few_posts_after_the_wait_is_said_plainly(self):
        result = diagnose("a", 40, [1], since_hours=24 * 5)
        self.assertIn("too few to judge this pace", result["detail"])
        self.assertIsNone(result["facts"]["ready_at"])


class MeasurementTests(unittest.TestCase):
    def test_only_recent_recordings_are_counted(self):
        with tempfile.TemporaryDirectory() as folder:
            runs = [{"recorded_at": ago(h).isoformat(), "clips": [{}] * n} for h, n in ((30, 4), (20, 2), (1, 3))]
            (Path(folder) / "recordings.json").write_text(json.dumps(runs), encoding="utf-8")
            self.assertEqual(clips_recorded_since({"state_dir": folder}, ago(24)), 5)
        self.assertEqual(clips_recorded_since({}, ago(24)), 0)

    def test_the_next_score_is_the_oldest_clip_still_waiting(self):
        cfg = resolve_learning_config({"learning": {"checkpoints_hours": [24, 168]}})
        self.assertEqual(next_score_at([ago(200), ago(100), ago(5)], cfg, NOW), ago(100 - 168))
        self.assertIsNone(next_score_at([ago(200)], cfg, NOW))


if __name__ == "__main__":
    unittest.main()
