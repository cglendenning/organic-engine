import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from engine import gameplay
from engine.analytics import select_next_post
from engine.learning import rebuild_learning_state, resolve_learning_config, select_post_with_learning

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc)


def clip(number, character, persona="calm"):
    return {"id": f"{character}-{number:02d}", "character": character, "persona": persona, "language": "en"}


def post_in_turn(posts, posted, count, learning):
    """Characters of the next `count` posts, chosen the way the publisher does."""
    history = [{"post_id": p["id"], "target": "youtube", "published_at": NOW.isoformat()} for p in posted]
    queue, chosen = {"posts": posts}, []
    cfg = resolve_learning_config({"learning": {"policy": "thompson"}})
    pack = {"root": Path("a"), "config": {"slug": "a"}, "queue": queue, "history": history}
    for n in range(count):
        if learning:
            post = select_post_with_learning(queue, history, rebuild_learning_state(pack, {}, cfg, now=NOW), cfg)[0]
        else:
            post = select_next_post(queue, history)[0]
        chosen.append(post["character"])
        history.append({"post_id": post["id"], "target": "youtube", "published_at": (NOW + timedelta(hours=n)).isoformat()})
    return chosen


class PostingTests(unittest.TestCase):
    def test_the_character_behind_catches_up_then_they_stay_level(self):
        posts = [clip(n, c, p) for c in ("man", "woman") for n, p in enumerate(["calm", "loud"] * 6)]
        for learning in (True, False):
            with self.subTest(learning=learning):
                chosen = post_in_turn(posts, posts[:3], 9, learning)
                self.assertEqual(chosen[:3], ["woman"] * 3)
                self.assertEqual([chosen[3:].count(c) for c in ("man", "woman")], [3, 3])

    def test_posting_goes_on_when_one_character_runs_out(self):
        posts = [clip(1, "woman"), clip(1, "man"), clip(2, "man"), clip(3, "man")]
        self.assertEqual(sorted(post_in_turn(posts, [], 4, True)), ["man", "man", "man", "woman"])

    def test_games_with_one_character_are_untouched(self):
        self.assertEqual(select_next_post({"posts": [{"id": "a"}, {"id": "b"}]}, [])[0]["id"], "a")


class RecordingTests(unittest.TestCase):
    def test_new_clips_star_whoever_has_fewer(self):
        self.assertEqual(
            gameplay.cast_clips(["man", "woman"], [clip(1, "man"), clip(2, "man")], 5),
            ["woman", "woman", "man", "woman", "man"],
        )

    def test_the_bot_is_told_the_cast_and_each_clip_is_labelled(self):
        hook = {"id": "h", "title": "Hook #Shorts", "segments": [{"start": 0, "dur": 4, "top": "T"}]}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "hooks.json").write_text(json.dumps({"posts": [hook]}), encoding="utf-8")
            pack = {"root": root, "registry_dir": root, "queue": {"posts": [clip(1, "man")]}, "config": {
                "slug": "a", "bot": {"templates": "hooks.json", "characters": ["man", "woman"]}}}

            def film(player, raw, count, seed, extra=()):
                raw.mkdir()
                for n in range(count):
                    (raw / f"clip{n:03d}.txt").write_text(f"Level {n}", encoding="utf-8")
                self.assertEqual(extra, ("-botCharacters", "woman,man"))

            with mock.patch.object(gameplay, "play", film), mock.patch.object(gameplay, "render_short"):
                posts = gameplay.record_recipes(pack, "Game.app", 2, 1, root, root)
        self.assertEqual([p["character"] for p in posts], ["woman", "man"])


class SkylineCeoTests(unittest.TestCase):
    def test_no_clip_from_before_the_new_ceos_can_be_posted(self):
        queue = json.loads((ROOT / "queues" / "ceo-swing.json").read_text(encoding="utf-8"))["posts"]
        history = json.loads((ROOT / "state" / "ceo-swing" / "history.json").read_text(encoding="utf-8"))
        self.assertLessEqual({p["id"] for p in queue}, {e["post_id"] for e in history})
        app = json.loads((ROOT / "apps.json").read_text(encoding="utf-8"))["apps"]["ceo-swing"]
        self.assertNotIn("footage", app)
        self.assertEqual(app["bot"]["characters"], ["man", "woman"])


if __name__ == "__main__":
    unittest.main()
