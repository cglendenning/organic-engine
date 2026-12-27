import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import onboard
from engine.config import load_json, save_json
from engine.registry import lint_registry, load_registered_pack

CLIPS = {"posts": [{"id": "a", "title": "A #Shorts", "description": "d", "tags": ["t"], "persona": "mystery", "language": "en"}]}


class ClipListTests(unittest.TestCase):
    def enable(self, queue, published):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        registry = Path(folder.name) / "apps.json"
        save_json(registry, {"apps": {"cozy": {
            "slug": "cozy", "name": "Cozy", "enabled": False, "queue": queue, "cadence": {"repeat_policy": "never"},
            "media": {"github_repo": "me/cozy", "github_release": "shorts-library", "asset_pattern": "{id}.mp4"}}}})
        load = lambda path, slug, **options: dict(load_registered_pack(path, slug, fetch_remote_queue=False), queue=published)
        with mock.patch.object(onboard, "progress", lambda *_: [("Switched on", False)]), \
                mock.patch.object(onboard, "load_registered_pack", load):
            onboard.enable(registry, "cozy")
        return registry

    def test_a_game_switched_on_works_from_its_saved_clip_list_when_github_is_unreachable(self):
        registry = self.enable({"github_repo": "me/cozy", "github_release": "shorts-library", "asset": "queue.json"}, CLIPS)
        entry = load_json(registry, None)["apps"]["cozy"]
        self.assertEqual((entry["enabled"], entry["queue"]["fallback_path"]), (True, "queues/cozy.json"))
        self.assertEqual(load_registered_pack(registry, "cozy", fetch_remote_queue=False)["queue"], CLIPS)
        self.assertEqual(lint_registry(registry)[1], [])

    def test_a_clip_list_kept_by_the_engine_is_left_alone(self):
        registry = self.enable("queues/own.json", CLIPS)
        self.assertEqual(load_json(registry, None)["apps"]["cozy"]["queue"], "queues/own.json")
        self.assertFalse((registry.parent / "queues" / "cozy.json").exists())


if __name__ == "__main__":
    unittest.main()
