import socket
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

from engine import onboard

CLIENT = {"client_id": "id", "client_secret": "secret"}


def page(get):
    return onboard.ConnectPage("cozy", "Cozy Test", "cozytest", CLIENT, {}, "http://127.0.0.1:1", get)


def http_error(code):
    def fail(url):
        raise urllib.error.HTTPError(url, code, "error", {}, None)
    return fail


class StuckYouTubeTests(unittest.TestCase):
    """YouTube can create the channel and still show a page that never finishes loading."""

    def test_a_created_channel_is_noticed_and_not_asked_for_again(self):
        shown = page(lambda url: "channel").answer("")
        self.assertIn("The Cozy Test channel exists", shown)
        self.assertNotIn("channel_switcher", shown)
        self.assertIn("2. Allow posting", shown)

    def test_a_channel_not_created_yet_is_asked_for(self):
        shown = page(http_error(404)).answer("")
        self.assertIn("channel_switcher", shown)
        self.assertIn("do not create it again", shown)

    def test_the_page_still_works_when_youtube_cannot_be_checked(self):
        self.assertIn("channel_switcher", page(http_error(503)).answer(""))

    def test_coming_back_to_the_page_refreshes_it(self):
        self.assertIn("visibilitychange", page(http_error(404)).answer(""))

    def test_an_unused_browser_connection_does_not_block_the_sign_in(self):
        youtube = mock.Mock()
        youtube.get_channel.return_value = {"id": "UCnew"}
        youtube.get.return_value = {"items": [{"snippet": {"title": "Cozy Test"}}]}

        finished, visits = [], []

        def browse(address):
            def visit():
                port = int(address.rsplit(":", 1)[1])
                with socket.create_connection(("127.0.0.1", port)):
                    shown = urllib.request.urlopen(address, timeout=15).read().decode()
                state = urllib.parse.unquote(shown.split("state=")[1].split('"')[0].split("&")[0])
                done = f"{address}/?" + urllib.parse.urlencode({"code": "c", "state": state})
                finished.append(urllib.request.urlopen(done, timeout=15).read().decode())
            visits.append(threading.Thread(target=visit))
            visits[0].start()

        with mock.patch.object(onboard, "request_youtube_grant", lambda *_: ("refresh", youtube)), \
                mock.patch.object(onboard, "save_youtube_creds", lambda *_: None):
            self.assertEqual(onboard.connect("cozy", "Cozy Test", None, CLIENT, {}, port=0, open_page=browse), "UCnew")
        visits[0].join(timeout=20)
        self.assertIn("is connected", finished[0])
        self.assertNotIn("visibilitychange", finished[0])


if __name__ == "__main__":
    unittest.main()
