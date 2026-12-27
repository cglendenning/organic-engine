import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from bots.build import prepare_squeaky_movers
from engine import gameplay, rooms

ROOT = Path(__file__).resolve().parent.parent
HOOKS = json.loads((ROOT / "queues" / "squeaky-movers-hooks.json").read_text(encoding="utf-8"))["posts"]
ROOMS = ("living room", "kitchen", "bedroom", "bathroom", "study", "attic")
LEVELS = {number: {"room": ROOMS[number % 6], "blocks": 200 + number} for number in range(4, 154)}


class PlanTests(unittest.TestCase):
    def test_every_clip_uses_words_that_are_true_of_its_room(self):
        for clip in rooms.plan_clips(LEVELS, HOOKS, [], 150, 1):
            room = LEVELS[clip["level"]]["room"]
            self.assertIn(room, clip["hook"].get("rooms", [room]))
            self.assertIn(clip["style"], clip["hook"]["styles"])
            if "{blocks}" in clip["hook"]["text"]:
                self.assertIn(str(LEVELS[clip["level"]]["blocks"]), clip["text"])

    def test_levels_not_filmed_yet_come_first(self):
        filmed = [{"level": number} for number in range(4, 144)]
        levels = [clip["level"] for clip in rooms.plan_clips(LEVELS, HOOKS, filmed, 12, 2)]
        self.assertEqual(set(levels[:10]), set(range(144, 154)))
        self.assertEqual(len(set(levels)), 12)

    def test_one_run_spreads_its_words(self):
        uses = Counter(clip["hook"]["id"] for clip in rooms.plan_clips(LEVELS, HOOKS, [], 12, 3))
        self.assertLessEqual(max(uses.values()), 2)

    def test_the_same_seed_gives_the_same_plan(self):
        self.assertEqual(rooms.plan_clips(LEVELS, HOOKS, [], 5, 4), rooms.plan_clips(LEVELS, HOOKS, [], 5, 4))


class HookTests(unittest.TestCase):
    def test_the_words_fit_one_line_and_name_known_rooms(self):
        for hook in HOOKS:
            self.assertLessEqual(len(hook["text"].format(blocks=999)), 29, hook["id"])
            self.assertLessEqual(set(hook.get("rooms", [])), set(ROOMS), hook["id"])
            self.assertLessEqual(set(hook["styles"]), {"whole", "ending", "cut"}, hook["id"])


class GameFolder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.write("marketing/clips.json", {"font": "Assets/Fonts/Round.ttf", "closingName": "Cozy", "closingLine": "Out now"})
        for number, room in ((4, "kitchen"), (5, "attic")):
            self.write(f"Assets/Game/Resources/MoreLevels/level-{number:03d}.json", {"id": number, "room": room, "cells": ["012", "3"]})

    def write(self, path, content):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content), encoding="utf-8")


class RecordTests(GameFolder):
    def film(self, player, raw, count, seed, extra):
        self.orders = json.loads(Path(extra[1]).read_text(encoding="utf-8"))
        raw.mkdir()
        for clip in self.orders["clips"]:
            (raw / f"{clip['id']}.mp4").write_bytes(b"film")

    def record(self, posts=()):
        self.write("hooks.json", {"posts": HOOKS})
        work, videos = self.root / "work", self.root / "videos"
        work.mkdir()
        videos.mkdir()
        pack = {"root": self.root, "registry_dir": self.root, "queue": {"posts": list(posts)},
                "config": {"slug": "cozy", "bot": {"templates": "hooks.json"}}}
        with mock.patch.object(gameplay, "play", self.film):
            return gameplay.record_rooms(pack, "Game.app", 3, 7, work, videos), videos

    def test_each_filmed_room_becomes_a_post_with_its_own_title(self):
        posts, videos = self.record()
        self.assertEqual({p["id"] for p in posts}, {v.stem for v in videos.glob("*.mp4")})
        self.assertEqual(len({p["title"] for p in posts}), 3)
        for post, order in zip(posts, self.orders["clips"]):
            self.assertEqual((post["id"], post["level"]), (order["id"], order["level"]))
            self.assertIn(f"Level {post['level']}", post["title"])
            self.assertNotIn("{", post["title"] + post["description"] + order["text"])

    def test_the_closing_line_follows_the_game(self):
        self.record()
        self.assertEqual((self.orders["closingName"], self.orders["closingLine"]), ("Cozy", "Out now"))

    def test_missing_levels_stop_the_recording(self):
        with self.assertRaisesRegex(RuntimeError, "sparse_paths"):
            rooms.load_levels(self.root / "nowhere")


class BuildTests(GameFolder):
    def test_the_film_recorder_can_run_outside_the_editor(self):
        self.write("Assets/Filming/SqueakyMovers.Filming.asmdef", {"name": "Filming", "defineConstraints": ["UNITY_EDITOR"]})
        for name in ("Assets/Filming/FilmText.shader", "Assets/Fonts/Round.ttf"):
            self.write(name, "asset")
            self.write(f"{name}.meta", "meta")
        prepare_squeaky_movers(self.root)
        filming = self.root / "Assets" / "Filming"
        self.assertEqual(json.loads((filming / "SqueakyMovers.Filming.asmdef").read_text())["defineConstraints"], [])
        self.assertEqual({p.name for p in (filming / "Resources").iterdir()},
                         {"FilmText.shader", "FilmText.shader.meta", "BotFont.ttf", "BotFont.ttf.meta"})


if __name__ == "__main__":
    unittest.main()
