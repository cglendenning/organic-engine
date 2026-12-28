import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from engine import firestore_sync


class RegisteredGameTests(unittest.TestCase):
    def test_invites_to_a_game_that_does_not_post_yet_find_its_store_and_are_counted(self):
        written = {}
        apps = {
            slug: {"slug": slug, "name": name, "enabled": enabled, "queue": f"queues/{slug}.json",
                   "store_links": {"android": f"https://s/{slug}"}}
            for slug, name, enabled in (("posting", "Posting", True), ("quiet", "Quiet", False))
        }
        with tempfile.TemporaryDirectory() as folder:
            registry = Path(folder) / "apps.json"
            registry.write_text(json.dumps({"schema_version": 1, "apps": apps}), encoding="utf-8")
            with patch.multiple(
                firestore_sync,
                load_service_account=lambda path=None: {"project_id": "p"},
                mint_service_account_token=lambda account: "t",
                load_read_key=lambda: "key",
                open_store_links=lambda games: {slug: game["store_links"] for slug, game in games},
                read_clicks=lambda *args: {"2026-12-28__quiet__friend__android": 3},
                read_totals=lambda *args: {},
                add_finished_days=lambda *args: {},
                write_firestore_document=lambda project, path, data, token: written.update({path: data}),
            ):
                clicks = firestore_sync.sync_clicks(registry, now=datetime(2026, 12, 28, 20, tzinfo=timezone.utc))
        self.assertEqual(set(written["organic_engine_links/games"]), {"posting", "quiet"})
        self.assertEqual(clicks, 3)


if __name__ == "__main__":
    unittest.main()
