import threading
import unittest
import urllib.parse
import urllib.request
from unittest import mock

from engine import onboard

CLIENT = {"client_id": "id", "client_secret": "secret"}


class LinkOutTests(unittest.TestCase):
    def test_youtube_is_told_which_site_sent_the_owner_but_never_the_sign_in_code(self):
        """YouTube's channel list hangs when it gets no referrer, and a full one would carry the code."""
        youtube = mock.Mock()
        youtube.get_channel.return_value = {"id": "UCnew"}
        youtube.get.return_value = {"items": [{"snippet": {"title": "Cozy Test"}}]}
        policies, visits = [], []

        def browse(address):
            def visit():
                with urllib.request.urlopen(address, timeout=15) as first:
                    policies.append(first.headers["Referrer-Policy"])
                    shown = first.read().decode()
                state = urllib.parse.unquote(shown.split("state=")[1].split('"')[0].split("&")[0])
                query = urllib.parse.urlencode({"code": "c", "state": state})
                with urllib.request.urlopen(f"{address}/?{query}", timeout=15) as second:
                    policies.append(second.headers["Referrer-Policy"])
            visits.append(threading.Thread(target=visit))
            visits[0].start()

        with mock.patch.object(onboard, "request_youtube_grant", lambda *_: ("refresh", youtube)), \
                mock.patch.object(onboard, "save_youtube_creds", lambda *_: None):
            onboard.connect("cozy", "Cozy Test", None, CLIENT, {}, port=0, open_page=browse)
        visits[0].join(timeout=20)
        self.assertEqual(policies, ["strict-origin", "strict-origin"])


if __name__ == "__main__":
    unittest.main()
