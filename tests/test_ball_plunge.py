import json
import unittest
from pathlib import Path

from engine.clips import build_posts
from engine.config import VALID_SEGMENT_MODES
from engine.store import PLACES, name_stores

ROOT = Path(__file__).resolve().parents[1]
APP = json.loads((ROOT / "apps.json").read_text(encoding="utf-8"))["apps"]["ball-plunge"]
HOOKS = json.loads((ROOT / APP["bot"]["templates"]).read_text(encoding="utf-8"))["posts"]


class BallPlungeTests(unittest.TestCase):
    def test_every_clip_fills_the_phone_from_its_first_to_its_last_second(self):
        # The bot films a tall picture, so any other mode would cut off the ceiling and the ball.
        for hook in HOOKS:
            post = build_posts("raw/clip000.mp4", 13, HOOKS, APP["brand"], {hook["id"]})[0]
            self.assertEqual({s["mode"] for s in post["segments"]}, {"fill_vertical"})
        self.assertIn("fill_vertical", VALID_SEGMENT_MODES)
        bot = (ROOT / "bots" / "unity" / "BallPlungeBot.cs").read_text(encoding="utf-8")
        self.assertIn("PictureSize => new Vector2Int(1080, 1920)", bot)

    def test_every_description_credits_the_song(self):
        for hook in HOOKS:
            self.assertIn('"Digital Lemonade" Kevin MacLeod (incompetech.com)', hook["description"])
            self.assertIn("creativecommons.org/licenses/by/4.0", hook["description"])

    def test_only_the_filled_in_words_name_a_store(self):
        words = json.dumps(HOOKS)
        for place in PLACES.values():
            self.assertNotIn(place, words)
        self.assertEqual(name_stores(APP["brand"], {"android": "x"})["cta"], "FREE ON GOOGLE PLAY")
        self.assertEqual(name_stores(APP["brand"], APP["store_links"])["cta"], "FREE ON IOS & ANDROID")

    def test_the_opening_lines_are_all_different(self):
        for key in ("id", "hook_angle", "title"):
            self.assertEqual(len({hook[key] for hook in HOOKS}), len(HOOKS))
        self.assertEqual(len({hook["segments"][0]["top"] for hook in HOOKS}), len(HOOKS))


if __name__ == "__main__":
    unittest.main()
