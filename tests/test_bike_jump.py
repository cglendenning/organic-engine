import json
import unittest
from pathlib import Path

from bots import build
from engine.clips import build_posts
from engine.store import PLACES, name_stores

ROOT = Path(__file__).resolve().parents[1]
APP = json.loads((ROOT / "apps.json").read_text(encoding="utf-8"))["apps"]["bike-jump"]
HOOKS = json.loads((ROOT / APP["bot"]["templates"]).read_text(encoding="utf-8"))["posts"]


class BikeJumpTests(unittest.TestCase):
    def test_every_clip_builds_valid_segments_and_uses_no_banned_terms(self):
        banned = [t.lower() for t in APP.get("banned_title_terms") or []]
        for hook in HOOKS:
            post = build_posts("raw/clip000.mp4", 13, HOOKS, APP["brand"], {hook["id"]})[0]
            self.assertEqual(post["segments"][0]["mode"], "zoom_center")
            for term in banned:
                self.assertNotIn(term, hook["title"].lower())

    def test_only_the_filled_in_words_name_a_store(self):
        words = json.dumps(HOOKS)
        for place in PLACES.values():
            self.assertNotIn(place, words)
        self.assertEqual(name_stores(APP["brand"], {"ios": "x"})["cta"], "FREE ON THE APP STORE")
        self.assertEqual(name_stores(APP["brand"], {"ios": "x", "android": "y"})["cta"], "FREE ON IOS & ANDROID")

    def test_the_opening_lines_are_all_different(self):
        for key in ("id", "hook_angle", "title"):
            self.assertEqual(len({hook[key] for hook in HOOKS}), len(HOOKS))
        self.assertEqual(len({hook["segments"][0]["top"] for hook in HOOKS}), len(HOOKS))

    def test_bot_shares_bikes_and_worlds_evenly_and_is_registered_for_builds(self):
        self.assertIn("bike-jump", build.GAMES)
        self.assertEqual(build.GAMES["bike-jump"]["bot"], "BikeJumpBot.cs")
        bot = (ROOT / "bots" / "unity" / "BikeJumpBot.cs").read_text(encoding="utf-8")
        self.assertIn('GameRoot.RecordsPrefix = "bot."', bot)
        self.assertIn("Catalog.Bikes[ClipIndex % Catalog.Bikes.Count]", bot)
        self.assertIn("ClipIndex % Catalog.Worlds.Count", bot)


if __name__ == "__main__":
    unittest.main()
