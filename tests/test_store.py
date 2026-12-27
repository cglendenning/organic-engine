import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import publish, rooms
from engine.store import availability, with_store_pages

APPLE = "https://apps.apple.com/app/id1"
GOOGLE = "https://play.google.com/store/apps/details?id=a.b"


class StorePageTests(unittest.TestCase):
    def test_nothing_is_claimed_before_launch(self):
        for links in (None, {}, {"web": "https://a.b"}):
            self.assertIsNone(availability(links))
            self.assertEqual(with_store_pages("Text\n\n#a", "Cozy", links), "Text\n\n#a")

    def test_only_stores_that_have_the_game_are_named(self):
        self.assertEqual(availability({"android": GOOGLE}), "Free on Google Play")
        self.assertEqual(availability({"ios": APPLE, "android": GOOGLE}), "Free on the App Store and Google Play")

    def test_the_pages_go_above_the_hashtags(self):
        self.assertEqual(
            with_store_pages("Text\n\n#a #b", "Cozy", {"android": GOOGLE}),
            f'Text\n\nFree on Google Play. Search "Cozy".\n{GOOGLE}\n\n#a #b',
        )
        self.assertEqual(
            with_store_pages("Text", "Cozy", {"ios": APPLE}), f'Text\n\nFree on the App Store. Search "Cozy".\n{APPLE}'
        )

    def test_a_description_with_its_own_links_is_left_alone(self):
        text = f"Get it: {APPLE}\n\n#a"
        self.assertEqual(with_store_pages(text, "Cozy", {"ios": APPLE, "android": GOOGLE}), text)


class VideoTests(unittest.TestCase):
    def test_an_uploaded_video_carries_the_store_page(self):
        client = mock.Mock()
        client.upload_video.return_value = {"id": "v"}
        pack = {"config": {"name": "Cozy", "slug": "cozy", "store_links": {"android": GOOGLE},
                           "youtube": {"made_for_kids": False}}, "queue": {"posts": []}}
        post = {"id": "p", "title": "T", "description": "Text\n\n#a", "language": "en"}
        publish.upload_to_youtube(pack, "cozy", post, Path("v.mp4"), "public", youtube_client=client)
        self.assertIn(GOOGLE, client.upload_video.call_args.kwargs["description"])

    def test_a_launched_game_stops_saying_coming_soon(self):
        with tempfile.TemporaryDirectory() as folder:
            book = Path(folder) / rooms.CLIP_BOOK
            book.parent.mkdir()
            book.write_text(json.dumps({"closingName": "Cozy", "closingLine": "Coming soon"}), encoding="utf-8")
            self.assertEqual(rooms.closing_words(folder)["closingLine"], "Coming soon")
            self.assertEqual(rooms.closing_words(folder, {"android": GOOGLE})["closingLine"], "Free on Google Play")


if __name__ == "__main__":
    unittest.main()
