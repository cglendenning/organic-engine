import unittest
from pathlib import Path
from unittest import mock

from engine import publish

GOOGLE = "https://play.google.com/store/apps/details?id=a.b"


class ChannelLinkTests(unittest.TestCase):
    def description(self, **youtube):
        client = mock.Mock()
        client.upload_video.return_value = {"id": "v"}
        pack = {"config": {"name": "Cozy", "slug": "cozy", "store_links": {"android": GOOGLE},
                           "youtube": {"made_for_kids": False, **youtube}}, "queue": {"posts": []}}
        post = {"id": "p", "title": "T", "description": "Text\n\n#a", "language": "en"}
        publish.upload_to_youtube(pack, "cozy", post, Path("v.mp4"), "public", youtube_client=client)
        return client.upload_video.call_args.kwargs["description"]

    def test_viewers_are_sent_to_the_link_they_can_tap(self):
        self.assertIn("Or tap @cozygame, then the link on the channel page.", self.description(linked_handle="cozygame"))

    def test_a_channel_without_links_is_not_mentioned(self):
        self.assertNotIn("channel page", self.description())


if __name__ == "__main__":
    unittest.main()
