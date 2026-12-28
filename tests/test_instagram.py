import io
import json
import os
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from engine import publish
from engine.instagram import InstagramError, publish_reel
from engine.instagram_account import connect, renewed
from engine.post_list import published_posts

NOW = datetime(2026, 12, 28, tzinfo=timezone.utc)


def instagram(*replies):
    """Answers each request in turn and remembers what was asked."""
    asked, waiting = [], list(replies)

    def urlopen(request, timeout):
        asked.append((request.get_method(), request.full_url.split("?")[0], (request.data or b"").decode()))
        reply = waiting.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(json.dumps(reply).encode())

    return urlopen, asked


class PostingTests(unittest.TestCase):
    def test_a_reel_is_published_once_instagram_has_prepared_it(self):
        urlopen, asked = instagram(
            {"id": "c"}, {"status_code": "IN_PROGRESS"}, {"status_code": "FINISHED"}, {"id": "m"}, {"permalink": "https://i/reel/x"},
        )
        waits = []
        self.assertEqual(publish_reel("7", "t", "https://v.mp4", "words", urlopen, waits.append), ("https://i/reel/x", "m"))
        self.assertEqual([url.rsplit("/", 1)[1] for _, url, _ in asked], ["media", "c", "c", "media_publish", "m"])
        self.assertIn("media_type=REELS", asked[0][2])
        self.assertIn("creation_id=c", asked[3][2])
        self.assertEqual(len(waits), 1)

    def test_a_video_instagram_refuses_or_never_finishes_is_not_published(self):
        for replies in ([{"status_code": "ERROR"}], [{"status_code": "IN_PROGRESS"}] * 30):
            urlopen, asked = instagram({"id": "c"}, *replies)
            with self.assertRaises(InstagramError):
                publish_reel("7", "t", "https://v.mp4", "words", urlopen, lambda seconds: None)
            self.assertNotIn("media_publish", "".join(url for _, url, _ in asked))

    def test_an_error_never_shows_the_token(self):
        refused = urllib.error.HTTPError("https://x?access_token=secret", 400, "Bad", {}, io.BytesIO(b'{"error":"no"}'))
        with self.assertRaises(InstagramError) as caught:
            publish_reel("7", "secret", "https://v.mp4", "words", instagram(refused)[0])
        self.assertNotIn("secret", str(caught.exception))
        self.assertIn("no", str(caught.exception))


class AccountTests(unittest.TestCase):
    def test_connecting_keeps_whose_token_it_is(self):
        saved = []
        connect("t", saved.append, NOW, instagram({"user_id": 7, "username": "games"})[0])
        self.assertEqual(saved, [{"user_id": "7", "username": "games", "token": "t", "renewed_at": NOW.isoformat()}])

    def test_the_token_is_renewed_and_kept_once_a_week(self):
        saved = []
        account = {"user_id": "7", "username": "games", "token": "old", "renewed_at": (NOW - timedelta(days=6)).isoformat()}
        self.assertEqual(renewed(account, saved.append, NOW, instagram()[0]), account)
        account["renewed_at"] = (NOW - timedelta(days=7)).isoformat()
        after = renewed(account, saved.append, NOW, instagram({"access_token": "new"})[0])
        self.assertEqual((after["token"], after["renewed_at"], saved), ("new", NOW.isoformat(), [after]))


class PublisherTests(unittest.TestCase):
    ENVIRONMENT = {"IG_USER_ID": "7", "IG_ACCESS_TOKEN": "t", "IG_HANDLE": "games", "GITHUB_REPOSITORY": "o/hub", "HUB_TOKEN": "h"}
    POST = {"id": "p1", "title": "T", "description": "Fun.\n\n#puzzle #Shorts"}

    def post(self, reel):
        with mock.patch.dict(os.environ, self.ENVIRONMENT), \
                mock.patch.object(publish, "_with_route_on_screen", return_value=Path("instagram-p1.mp4")) as stamped, \
                mock.patch.object(publish, "upload_clips") as up, mock.patch.object(publish, "delete_videos") as down, \
                mock.patch.object(publish, "publish_reel", side_effect=reel) as reels:
            try:
                return publish.upload_to_instagram({"config": {}}, self.POST, "v.mp4", "."), reels.call_args.args, stamped, up, down
            except InstagramError:
                return None, reels.call_args.args, stamped, up, down

    def test_the_video_and_its_words_send_viewers_to_the_shared_account(self):
        result, sent, stamped, up, down = self.post([("https://i/reel/x", "m")])
        self.assertEqual(result, ("https://i/reel/x", "m"))
        self.assertEqual(stamped.call_args.kwargs["handle"], "games")
        self.assertEqual(sent[2], "https://github.com/o/hub/releases/download/gameplay-clips/instagram-p1.mp4")
        self.assertEqual(sent[3], "TAP @games TO PLAY FREE. Then tap the link in our profile.\n\nFun.\n\n#puzzle")

    def test_the_hosted_copy_is_removed_even_when_instagram_refuses(self):
        for reel in ([("u", "m")], InstagramError("no")):
            _, _, _, up, down = self.post(reel)
            self.assertEqual(up.call_count, 1)
            self.assertEqual(down.call_args.args, (["instagram-p1.mp4"], "o/hub"))

    def test_each_game_posts_there_once_a_day_unless_told_otherwise(self):
        self.assertEqual(publish.daily_cap_for({}, "instagram"), 1)
        self.assertEqual(publish.daily_cap_for({"max_daily_instagram": 3}, "instagram"), 3)

    def test_youtube_is_never_asked_about_an_instagram_post(self):
        entry = {"post_id": "p", "target": "instagram", "url": "https://i/reel/x", "video_id": "m", "published_at": "1"}
        pack = {"config": {"slug": "a", "name": "A"}, "queue": {"posts": []}, "metrics": {}, "history": [entry]}
        post = published_posts(pack)[0]
        self.assertEqual((post["video_id"], post["studio_url"], post["url"]), (None, None, "https://i/reel/x"))


if __name__ == "__main__":
    unittest.main()
