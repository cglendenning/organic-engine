import subprocess
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from engine import firestore_sync
from tests.test_iphone_sorting import MODELS

GAMES = [{"slug": slug, "name": slug.title(), "store_links": {}} for slug in ("asked", "wanted", "refused")]
CHECKS = """
import Foundation
func text(_ value: String) -> [String: Any] { ["stringValue": value] }
func app(_ slug: String, _ name: String) -> [String: Any] { ["mapValue": ["fields": ["slug": text(slug), "name": text(name)]]] }
let found = FirestoreDecoder.decodeNewApps(from: ["fields": [
    "questions": ["arrayValue": ["values": [app("a", "Alpha"), app("b", "Beta"), app("c", "Gamma")]]],
    "adding": ["arrayValue": ["values": [text("Delta")]]],
]])
print(found.questions[0].question)
let left = found.after(["a": true, "b": false])
print(left.questions.map(\\.name).joined(separator: " "), left.adding.joined(separator: " "))
print(FirestoreDecoder.decodeNewApps(from: [:]).questions.count)
"""


class QuestionTests(unittest.TestCase):
    def sync(self, find):
        saved = {"wanted": {"add": {"booleanValue": True}}, "refused": {"add": {"booleanValue": False}}}
        with mock.patch.object(firestore_sync.new_apps, "find", find), \
                mock.patch.object(firestore_sync, "list_registered_apps", return_value=[]), \
                mock.patch.object(firestore_sync, "load_service_account", return_value={"project_id": "p"}), \
                mock.patch.object(firestore_sync, "mint_service_account_token", return_value="t"), \
                mock.patch.object(firestore_sync, "load_read_key", return_value="key"), \
                mock.patch.object(firestore_sync, "read_fields", lambda p, t, path: saved.get(path.split("/")[-1], {})), \
                mock.patch.object(firestore_sync, "write_firestore_document") as write, mock.patch("builtins.print"):
            return firestore_sync.sync_new_apps("apps.json", now=datetime.now(timezone.utc)), write

    def test_only_unanswered_games_are_asked_about(self):
        asked, write = self.sync(lambda apps, now: GAMES)
        self.assertEqual(asked, ["Asked"])
        self.assertEqual(write.call_args[0][1:3], ("organic_engine_feeds/key-new-apps", {
            "questions": [{"slug": "asked", "name": "Asked"}], "adding": ["Wanted"]}))

    def test_a_store_that_is_down_leaves_the_question_as_it_was(self):
        asked, write = self.sync(mock.Mock(side_effect=urllib.error.URLError("down")))
        self.assertEqual((asked, write.called), ([], False))


@unittest.skipUnless(sys.platform == "darwin", "the iPhone app's code is checked on a Mac")
class PhoneTests(unittest.TestCase):
    def test_an_answered_question_leaves_the_screen_at_once(self):
        with tempfile.TemporaryDirectory() as folder:
            main, program = Path(folder) / "main.swift", Path(folder) / "check"
            main.write_text(CHECKS, encoding="utf-8")
            subprocess.run(["xcrun", "swiftc", str(MODELS), str(main), "-o", str(program)], check=True)
            lines = subprocess.check_output([str(program)], text=True).splitlines()
        self.assertEqual(lines, ["I noticed a new app: Alpha. Would you like me to add it?", "Gamma Delta Alpha", "0"])


if __name__ == "__main__":
    unittest.main()
