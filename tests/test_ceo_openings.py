import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import gameplay

ROOT = Path(__file__).resolve().parents[1]


def hook(name, opening=None):
    post = {"id": name, "title": f"{name} #Shorts", "segments": [{"start": 0, "dur": 4, "top": name}]}
    return dict(post, opening=opening) if opening else post


class PlanTests(unittest.TestCase):
    def test_both_characters_open_two_of_three_clips(self):
        cast = ["woman", "man"] * 6
        openings = gameplay.plan_openings(cast, [], 0.67)
        for name in ("woman", "man"):
            self.assertEqual(sum(o for o, c in zip(openings, cast) if c == name), 4)

    def test_topping_up_one_clip_at_a_time_keeps_the_share(self):
        posts = [{"character": "woman"}]
        for _ in range(30):
            posts.append({"character": "woman", "opening": gameplay.plan_openings(["woman"], posts, 0.67)[0]})
        self.assertAlmostEqual(sum(p["opening"] for p in posts[1:]) / 30, 0.67, delta=0.05)


class RecordingTests(unittest.TestCase):
    def test_words_about_a_ceo_only_go_on_clips_that_open_on_that_ceo(self):
        hooks = [hook("swing"), hook("meet-her", "woman"), hook("meet-him", "man")]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "hooks.json").write_text(json.dumps({"posts": hooks}), encoding="utf-8")
            pack = {"root": root, "registry_dir": root, "queue": {"posts": []}, "config": {"slug": "a", "bot": {
                "templates": "hooks.json", "characters": ["man", "woman"], "opening_share": 0.5}}}

            def film(player, raw, count, seed, extra=()):
                raw.mkdir()
                for n in range(count):
                    (raw / f"clip{n:03d}.txt").write_text(f"Level {n}", encoding="utf-8")
                self.assertEqual(extra, ("-botCharacters", "man,woman,man,woman", "-botOpenings", "0,0,1,1"))

            with mock.patch.object(gameplay, "play", film), mock.patch.object(gameplay, "render_short"):
                posts = gameplay.record_recipes(pack, "Game.app", 4, 1, root, root)
        self.assertEqual([p["template_id"] for p in posts], ["swing", "swing", "meet-him", "meet-her"])
        self.assertEqual([p["opening"] for p in posts], [False, False, True, True])


class SkylineCeoTests(unittest.TestCase):
    def test_most_clips_open_on_a_ceo_and_each_ceo_has_words(self):
        bot = json.loads((ROOT / "apps.json").read_text(encoding="utf-8"))["apps"]["ceo-swing"]["bot"]
        self.assertGreater(bot["opening_share"], 0.5)
        hooks = json.loads((ROOT / bot["templates"]).read_text(encoding="utf-8"))["posts"]
        for name in bot["characters"]:
            self.assertGreaterEqual(sum(h.get("opening") == name for h in hooks), 3)


if __name__ == "__main__":
    unittest.main()
