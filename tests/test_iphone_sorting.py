import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

MODELS = Path(__file__).resolve().parents[1] / "ios" / "OrganicEngineMonitor" / "Sources" / "Models.swift"
CHECKS = """
import Foundation

func text(_ value: String) -> [String: Any] { ["stringValue": value] }
func number(_ value: Int) -> [String: Any] { ["integerValue": String(value)] }
func map(_ fields: [String: Any]) -> [String: Any] { ["mapValue": ["fields": fields]] }
func list(_ values: [[String: Any]]) -> [String: Any] { ["arrayValue": ["values": values]] }
func show(_ name: String, _ values: [String]) { print(name + ": " + values.joined(separator: " ")) }

let bots = FirestoreDecoder.decodeBots(from: ["fields": [
    "a": map(["updated_at": text("2026-12-26T10:00:00.5+00:00")]),
    "b": map(["updated_at": text("2026-12-27T09:00:00.1+00:00")]),
    "c": map([:]),
    "d": map(["updated_at": text("2026-12-27T17:30:00.9+00:00")]),
]])
show("bots", bots.map(\\.slug))

func clip(_ id: String, _ views: Int?) -> [String: Any] {
    var fields = ["id": text(id)]
    if let views { fields["views"] = number(views) }
    return map(fields)
}
let detail = FirestoreDecoder.decodeBotDetail(from: ["fields": [
    "clips": list([clip("new", nil), clip("few", 3), clip("none", 0), clip("old", nil), clip("many", 90)]),
]])
show("clips", detail.clips.map(\\.id))

func post(_ id: String, _ views: Int?) -> [String: Any] {
    var fields = ["post_id": text(id)]
    if let views { fields["views"] = number(views) }
    return map(fields)
}
func app(_ slug: String, _ views: Int) -> [String: Any] {
    map(["slug": text(slug), "performance": map(["views": number(views)]),
         "personas": list([map(["persona": text("low"), "views": number(1)]), map(["persona": text("high"), "views": number(7)])])])
}
let snapshot = FirestoreDecoder.decodeSnapshot(from: ["fields": [
    "apps": list([app("small", 5), app("big", 500), app("middle", 50)]),
    "top_posts": list([post("x", 10), post("y", 200)]),
    "recent_posts": list([post("uncounted", nil), post("p", 4), post("q", 40)]),
]])!
show("apps", snapshot.apps.map(\\.slug))
show("personas", snapshot.apps[0].personas.map(\\.persona))
show("top", snapshot.topPosts.map(\\.postId))
show("recent", snapshot.recentPosts.map(\\.postId))
"""


@unittest.skipUnless(sys.platform == "darwin", "the iPhone app's code is checked on a Mac")
class SortingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            main, program = Path(folder) / "main.swift", Path(folder) / "check"
            main.write_text(CHECKS, encoding="utf-8")
            subprocess.run(["xcrun", "swiftc", str(MODELS), str(main), "-o", str(program)], check=True)
            output = subprocess.check_output([str(program)], text=True)
        cls.order = dict(line.split(": ") for line in output.splitlines())

    def test_the_bot_with_the_latest_news_is_first(self):
        self.assertEqual(self.order["bots"], "d b a c")

    def test_a_bots_clips_go_by_views_and_the_uncounted_keep_their_order(self):
        self.assertEqual(self.order["clips"], "many few none new old")

    def test_every_other_list_with_views_goes_by_views(self):
        self.assertEqual(self.order["apps"], "big middle small")
        self.assertEqual(self.order["personas"], "high low")
        self.assertEqual(self.order["top"], "y x")
        self.assertEqual(self.order["recent"], "q p uncounted")


if __name__ == "__main__":
    unittest.main()
