import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine.registry import resolve_matrix_for_schedule

NOW = datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc)


class ViewsDueTests(unittest.TestCase):
    def _due(self, minutes_ago, older_than):
        """Slugs to count, given how long ago each app was last counted (None is never)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for slug, minutes in minutes_ago.items():
                state = root / "state" / slug
                state.mkdir(parents=True)
                if minutes is not None:
                    counted = (NOW - timedelta(minutes=minutes)).isoformat()
                    (state / "metrics.json").write_text(json.dumps({"updated_at": counted}), encoding="utf-8")
            apps = {slug: {"name": slug, "state_dir": f"state/{slug}"} for slug in minutes_ago}
            registry = root / "apps.json"
            registry.write_text(json.dumps({"apps": apps}), encoding="utf-8")
            return [e["slug"] for e in resolve_matrix_for_schedule(registry, now=NOW, views_older_than=older_than)]

    def test_only_old_or_missing_counts_are_refreshed(self):
        self.assertEqual(self._due({"fresh": 10, "never": None, "old": 60}, 55), ["never", "old"])

    def test_zero_minutes_refreshes_every_app(self):
        self.assertEqual(self._due({"a": 0, "b": 90}, 0), ["a", "b"])


class WorkflowTests(unittest.TestCase):
    def test_a_called_count_does_not_wait_for_the_publisher_that_called_it(self):
        """GitHub cancels a called workflow that asks for the concurrency group its caller holds."""
        folder = Path(__file__).resolve().parents[1] / ".github/workflows"
        sync = (folder / "hub-sync-metrics.yml").read_text(encoding="utf-8")
        name = sync.splitlines()[0].removeprefix("name: ")
        self.assertIn(f"group: ${{{{ github.workflow == '{name}' && 'organic-hub' || format(", sync)


if __name__ == "__main__":
    unittest.main()
