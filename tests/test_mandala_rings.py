import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from engine.clips import build_posts
from engine.config import lint_pack
from engine.render import render_short
from engine.store import PLACES, name_stores

ROOT = Path(__file__).resolve().parents[1]
APP = json.loads((ROOT / "apps.json").read_text(encoding="utf-8"))["apps"]["mandala-rings"]
HOOKS = json.loads((ROOT / APP["bot"]["templates"]).read_text(encoding="utf-8"))["posts"]


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True, capture_output=True).stdout


def tone_strength(video, hertz):
    """The peak loudness of one tone in the sound of a video, from 0 to 32767."""
    raw = ffmpeg("-i", str(video), "-t", "3", "-af", f"bandpass=f={hertz}:width_type=h:w=20", "-ac", "1", "-f", "s16le", "-")
    return max(abs(int.from_bytes(raw[i:i + 2], "little", signed=True)) for i in range(len(raw) // 2, len(raw) - 1, 2))


class MandalaRingsTests(unittest.TestCase):
    def test_every_clip_fills_the_phone_from_its_first_to_its_last_second(self):
        # The bot films a tall picture, so any other mode would cut off the meditator and the mandala.
        for hook in HOOKS:
            post = build_posts("raw/clip000.mp4", 13, HOOKS, APP["brand"], {hook["id"]})[0]
            self.assertEqual({s["mode"] for s in post["segments"]}, {"fill_vertical"})
        bot = (ROOT / "bots" / "unity" / "MandalaRingsBot.cs").read_text(encoding="utf-8")
        self.assertIn("PictureSize => new Vector2Int(1080, 1920)", bot)

    def test_no_badge_covers_the_mandala(self):
        for hook in HOOKS:
            self.assertFalse(hook["segments"][0].get("badge"))

    def test_every_description_credits_the_recordings_in_the_music(self):
        for hook in HOOKS:
            for words in ("sankalp", "chinpen", "licenses/by/4.0", "licenses/by/3.0"):
                self.assertIn(words, hook["description"])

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

    def test_the_recording_workflow_fetches_every_instrument(self):
        for part in (APP["brand"]["font"], *APP["brand"]["music"]):
            self.assertIn(part, APP["bot"]["sparse_paths"])
            self.assertIn(part, APP["source_repo"]["sparse_paths"])


class InstrumentTests(unittest.TestCase):
    def test_instruments_in_files_of_their_own_are_heard_together(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ffmpeg("-f", "lavfi", "-i", "color=c=navy:s=108x192:r=30:d=2", str(root / "clip.mp4"))
            for name, hertz in (("low", 300), ("high", 2000)):
                ffmpeg("-f", "lavfi", "-i", f"sine=f={hertz}:d=8", str(root / f"{name}.wav"))
            pack = {"root": str(root), "config": {
                "slug": "test", "sources": {"default": "clip.mp4"}, "brand": {"title": "T", "music": ["low.wav", "high.wav"]},
            }}
            recipe = {"id": "p", "segments": [{"start": 0, "dur": 1.5, "mode": "fill_vertical", "top": "HI"}]}
            video = render_short(pack, recipe, root / "out.mp4")
            self.assertGreater(tone_strength(video, 300), 1000)
            self.assertGreater(tone_strength(video, 2000), 1000)
            self.assertLess(tone_strength(video, 5000), 300)

    def test_a_missing_instrument_is_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "here.flac").write_bytes(b"x")
            pack = {
                "root": str(root), "paths": {}, "queue": {"posts": []}, "history": [],
                "config": {"slug": "t", "name": "T", "brand": {"music": ["here.flac", "gone.flac"]}},
            }
            errors = lint_pack(pack)
        self.assertIn("Missing brand music file: gone.flac", errors)
        self.assertNotIn("Missing brand music file: here.flac", errors)


if __name__ == "__main__":
    unittest.main()
