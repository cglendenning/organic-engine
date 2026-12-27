import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from engine.publish import _with_route_on_screen
from engine.render import ROUTE_BOX, ROUTE_FONT, build_route_png
from engine.store import SCREEN_ROUTE, screen_route

APPS = json.loads((Path(__file__).resolve().parents[1] / "apps.json").read_text(encoding="utf-8"))["apps"]


def run(*command):
    return subprocess.run(command, check=True, capture_output=True).stdout


def drawn(font, letter):
    image = Image.new("L", (90, 90))
    ImageDraw.Draw(image).text((10, 10), letter, font=font, fill=255)
    return image.tobytes()


class ScreenRouteTests(unittest.TestCase):
    def test_a_channel_without_its_counted_link_sends_nobody_there(self):
        self.assertIsNone(screen_route(None))
        self.assertEqual(_with_route_on_screen({"config": {}}, {"id": "p"}, "v.mp4", "."), "v.mp4")

    def test_every_letter_of_every_channels_route_can_be_drawn(self):
        font = ImageFont.truetype(str(ROUTE_FONT), 60)
        missing = drawn(font, "\u0416")
        for app in APPS.values():
            for language in SCREEN_ROUTE:
                for letter in set("".join(screen_route(app["youtube"]["linked_handle"], language))) - {" "}:
                    self.assertNotEqual(drawn(font, letter), missing, letter)

    def test_the_band_keeps_the_longest_name_inside_its_box(self):
        with tempfile.TemporaryDirectory() as folder:
            band = Path(folder) / "band.png"
            build_route_png(band, screen_route("W" * 30))
            left, top, right, bottom = Image.open(band).getbbox()
        self.assertEqual((left, top, right - 1, bottom - 1), ROUTE_BOX)

    def test_the_route_shows_from_the_first_frame_to_the_last_and_the_sound_stays(self):
        pack = {"config": {"youtube": {"linked_handle": "cozygame"}}}
        with tempfile.TemporaryDirectory() as folder:
            clip = Path(folder) / "clip.mp4"
            run("ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=1080x1920:r=30:d=1",
                "-f", "lavfi", "-i", "sine=d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(clip))
            result = _with_route_on_screen(pack, {"id": "p", "language": "en"}, clip, folder)
            kinds = run("ffprobe", "-v", "error", "-show_entries", "stream=codec_type,nb_frames", "-of", "csv=p=0",
                        str(result)).decode().split()
            self.assertEqual(kinds[0], "video,30")
            self.assertTrue(kinds[1].startswith("audio"))
            for frame in (0, 29):
                shot = Path(folder) / f"{frame}.png"
                run("ffmpeg", "-loglevel", "error", "-i", str(result), "-vf", f"select=eq(n\\,{frame})",
                    "-frames:v", "1", str(shot))
                colors = Image.open(shot).convert("RGB").crop(ROUTE_BOX).getcolors(1 << 24)
                bright = sum(count for count, (red, green, blue) in colors if red > 200 and green > 180)
                self.assertGreater(bright, 5000)


if __name__ == "__main__":
    unittest.main()
