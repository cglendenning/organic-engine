import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import firestore_sync
from tests.test_iphone_sorting import MODELS

CHECKS = """
import Foundation

let reply: [String: Any] = ["items": [["statistics": ["viewCount": "1200"]], ["statistics": [:]], ["statistics": ["viewCount": "34"]]]]
print(YouTubeViews.views(in: reply), YouTubeViews.views(in: [:]))
print(YouTubeViews.questions(for: (0..<101).map(String.init)).map(\\.count), YouTubeViews.questions(for: []).count)
let now = Date()
func due(_ seconds: Double) -> Bool { YouTubeViews.isDue(TotalViews(views: 1, checkedAt: now.addingTimeInterval(-seconds)), now: now) }
print(YouTubeViews.isDue(nil, now: now), due(15), due(60))
print(FirestoreDecoder.decodeVideoIds(from: ["fields": ["ids": ["arrayValue": ["values": [["stringValue": "x"], ["stringValue": "y"]]]]]]))
"""


class VideoListTests(unittest.TestCase):
    def test_the_app_is_told_every_video_it_should_count(self):
        posts = [{"video_id": "x", "views": 1, "published_at": "1"}, {"video_id": None, "views": None, "published_at": "2"}]
        written = {}
        with mock.patch.multiple(
            firestore_sync, load_service_account=lambda path: {"project_id": "p"}, load_read_key=lambda: "key",
            mint_service_account_token=lambda account: "token", list_registered_apps=lambda *a, **k: [("a", {})],
            load_registered_pack=lambda *a, **k: {}, published_posts=lambda pack: posts,
            write_firestore_document=lambda project, path, fields, token: written.update({path: fields}),
        ):
            firestore_sync.sync_posts("apps.json")
        self.assertEqual(written["organic_engine_feeds/key-videos"], {"ids": ["x"]})


@unittest.skipUnless(sys.platform == "darwin", "the iPhone app's code is checked on a Mac")
class LiveViewsTests(unittest.TestCase):
    def test_views_add_up_and_the_app_asks_by_itself_once_a_minute(self):
        with tempfile.TemporaryDirectory() as folder:
            main, program = Path(folder) / "main.swift", Path(folder) / "check"
            main.write_text(CHECKS, encoding="utf-8")
            sources = [str(MODELS), str(MODELS.with_name("YouTubeViews.swift")), str(main)]
            subprocess.run(["xcrun", "swiftc", *sources, "-o", str(program)], check=True)
            lines = subprocess.check_output([str(program)], text=True).splitlines()
        self.assertEqual(lines, ["1234 0", "[50, 50, 1] 0", "true false true", '["x", "y"]'])


if __name__ == "__main__":
    unittest.main()
