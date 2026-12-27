import json
import unittest
from pathlib import Path

from engine.publish import _youtube_description
from engine.registry import load_registered_pack

REGISTRY = Path(__file__).resolve().parents[1] / "apps.json"
ROUTE = "TAP @cozygame TO PLAY FREE. Then tap the link under our channel name, then tap the download link."


def description(language="en", **youtube):
    pack = {"config": {"name": "Cozy", "slug": "cozy", "youtube": youtube}, "queue": {"posts": []}}
    return _youtube_description(pack, {"id": "p", "description": "Text\n\n#a", "language": language})


class ChannelRouteTests(unittest.TestCase):
    def test_the_first_line_gives_the_taps_in_order(self):
        self.assertEqual(description(linked_handle="cozygame"), f"{ROUTE}\n\nText\n\n#a")

    def test_japanese_viewers_read_it_in_japanese(self):
        first = description("ja", linked_handle="cozygame").splitlines()[0]
        self.assertTrue(first.startswith("@cozygame をタップ"))

    def test_a_channel_without_store_links_sends_nobody_there(self):
        self.assertEqual(description(), "Text\n\n#a")

    def test_every_clip_of_every_game_opens_with_its_own_channel(self):
        for slug, app in json.loads(REGISTRY.read_text(encoding="utf-8"))["apps"].items():
            pack = load_registered_pack(REGISTRY, slug, fetch_remote_queue=False, include_bot_posts=True)
            handle = app["youtube"]["linked_handle"]
            for post in pack["queue"]["posts"]:
                with self.subTest(post["id"]):
                    first, _, rest = _youtube_description(pack, post).partition("\n\n")
                    self.assertIn(f"@{handle}", first[:30])
                    self.assertNotIn("at the bottom of this video", rest)


if __name__ == "__main__":
    unittest.main()
