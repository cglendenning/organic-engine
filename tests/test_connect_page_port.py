import http.server
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from engine import new_game


class PortTests(unittest.TestCase):
    def open_page(self, body=None):
        """What happens when the port is free, or already serves `body`."""
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if body else 404)
                self.end_headers()
                self.wfile.write((body or "").encode())

            def log_message(self, format, *args):
                """Keep the test output clean."""

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        if body is None:
            server.server_close()
        else:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as logs, mock.patch.object(new_game.onboard, "PORT", port), \
                mock.patch.object(new_game, "LOGS", Path(logs)), mock.patch.object(new_game.subprocess, "Popen") as start:
            return new_game.open_connect_page("/engine", "ball"), start.called

    def test_the_page_opens_once(self):
        self.assertEqual(self.open_page(), (True, True))
        self.assertEqual(self.open_page("<title>Connect Ball</title>"), (False, False))

    def test_another_program_on_its_port_is_reported(self):
        with self.assertRaises(RuntimeError):
            self.open_page("<title>Install Tread Shred</title>")


if __name__ == "__main__":
    unittest.main()
