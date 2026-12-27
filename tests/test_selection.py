import json
import random
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine.learning import _compute_log_nig_arm, resolve_learning_config, select_post_with_learning

NOW = datetime(2026, 12, 26, tzinfo=timezone.utc)
CONFIG = resolve_learning_config({"learning": {"policy": "thompson"}, "cadence": {"repeat_policy": "never"}})


class SelectionTests(unittest.TestCase):
    def _week(self, views_by_style):
        """Count the styles picked over 56 posts, given each style's past results. No new result arrives meanwhile."""
        posts = [{"id": f"{s}-{i}", "persona": s, "language": "en"} for s in views_by_style for i in range(100)]
        arms = {
            f"en:{s}": _compute_log_nig_arm(views, CONFIG["nig_prior"], CONFIG["discount"])
            for s, views in views_by_style.items() if views
        }
        history, picked, rng = [], Counter(), random.Random(1)
        for i in range(56):
            now = NOW + timedelta(hours=3 * i)
            post, _, _ = select_post_with_learning(
                {"posts": posts}, history, {"model_type": "log_nig", "arms": arms}, CONFIG, now=now, rng=rng)
            history.append({"post_id": post["id"], "target": "youtube", "published_at": now.isoformat()})
            picked[post["persona"]] += 1
        return picked

    def test_a_new_style_is_tried_without_taking_over(self):
        picked = self._week({"a": [5000.0] * 6, "b": [5000.0] * 6, "new": []})
        self.assertGreaterEqual(picked["new"], 1)
        self.assertLess(picked["new"], 14)

    def test_with_no_results_every_style_is_tried(self):
        picked = self._week({"a": [], "b": [], "c": []})
        self.assertTrue(all(picked[s] >= 8 for s in "abc"), picked)

    def test_with_results_the_winner_gets_most_posts(self):
        picked = self._week({"weak": [40.0] * 8, "winner": [6000.0] * 8})
        self.assertGreater(picked["winner"], 45)


class LiveRegistryTests(unittest.TestCase):
    def test_every_app_learns_by_itself(self):
        registry = json.loads((Path(__file__).resolve().parents[1] / "apps.json").read_text(encoding="utf-8"))
        for slug, app in registry["apps"].items():
            with self.subTest(slug):
                self.assertEqual(resolve_learning_config(app)["policy"], "thompson")


if __name__ == "__main__":
    unittest.main()
