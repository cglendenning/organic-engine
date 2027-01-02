import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_iphone_sorting import MODELS

CHECKS = """
import Foundation

func text(_ value: String) -> [String: Any] { ["stringValue": value] }
func number(_ value: Int) -> [String: Any] { ["integerValue": String(value)] }
func map(_ fields: [String: Any]) -> [String: Any] { ["mapValue": ["fields": fields]] }
func list(_ values: [[String: Any]]) -> [String: Any] { ["arrayValue": ["values": values]] }
func style(_ name: String, _ language: String, _ posted: Int, _ views: Int) -> [String: Any] {
    map(["persona": text(name), "language": text(language), "videos": number(posted), "clips_left": number(5), "views": number(views)])
}
func app(_ slug: String, _ styles: [[String: Any]], scored: Int = 0, status: String = "healthy", reason: String? = nil, held: Int = 0) -> [String: Any] {
    var obj: [String: Any] = [
        "slug": text(slug), "status": text(status), "personas": list(styles),
        "stock": map(["held_for_store": number(held)]),
        "learning": map(["policy": text("thompson"), "eligible_publication_count": number(scored)]),
        "top_posts": list([map(["title": text("low"), "views": number(2)]), map(["title": text("high"), "views": number(9)])]),
    ]
    if let reason { obj["status_reason"] = text(reason) }
    return map(obj)
}
let snapshot = FirestoreDecoder.decodeSnapshot(from: ["fields": [
    "apps": list([
        app("one", [style("quick-break", "en", 2, 100), style("space-explorer", "en", 4, 900), style("new-idea", "en", 0, 0)], scored: 3),
        app("two", [style("calm", "ja", 1, 30), style("calm", "en", 0, 0)]),
        app("none", [style("calm", "en", 0, 0)], status: "waiting", reason: "18 clips ready • Waiting for v2.0 on the App Store (v1.2 is live)", held: 18),
    ]),
    "volume": map(["apps": list([text("A"), text("B"), text("C")]), "evidence": list([
        map(["text": text("dated"), "at": text("2026-12-30T18:50:56+00:00")]), map(["text": text("plain")]),
    ])]),
]])!
let apps = Dictionary(uniqueKeysWithValues: snapshot.apps.map { ($0.slug, $0) })
print(apps["one"]!.styles.map { "\\($0.name)=\\($0.viewsText)" }.joined(separator: "|"))
print(apps["one"]!.leader)
print(apps["two"]!.leader)
print(apps["none"]!.leader)
print(apps["one"]!.bestClip!.title)
print(apps["one"]!.learning.explanation)
print(apps["two"]!.learning.explanation)
print(snapshot.volume!.who)
print(snapshot.volume!.evidence.map { "\\($0.text) \\($0.at ?? "-")" }.joined(separator: "|"))
print("\\(apps["none"]!.status)|\\(apps["none"]!.statusReason ?? "-")|\\(apps["none"]!.stockHeldForStore)")
"""


@unittest.skipUnless(sys.platform == "darwin", "the iPhone app's code is checked on a Mac")
class CardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            main, program = Path(folder) / "main.swift", Path(folder) / "check"
            main.write_text(CHECKS, encoding="utf-8")
            subprocess.run(["xcrun", "swiftc", str(MODELS), str(main), "-o", str(program)], check=True)
            cls.lines = subprocess.check_output([str(program)], text=True).splitlines()

    def test_styles_show_real_views_a_clip_best_first(self):
        self.assertEqual(
            self.lines[0], "Space explorer=225 views a clip|Quick break=50 views a clip|New idea=Not tried yet")

    def test_the_leader_is_named_with_how_sure_we_are(self):
        self.assertEqual(self.lines[1], "Ahead so far: Space explorer, 225 views a clip from 4 clips.")
        self.assertEqual(self.lines[2], "Ahead so far: Calm, Japanese, 30 views a clip from 1 clip. Too few to be sure.")
        self.assertEqual(self.lines[3], "No clips posted yet")
        self.assertEqual(self.lines[4], "high")

    def test_it_says_what_the_engine_does_with_the_scores(self):
        self.assertIn("Clips scored so far: 3, on their views.", self.lines[5])
        self.assertIn("Every style is getting a turn.", self.lines[6])

    def test_the_volume_card_carries_its_evidence(self):
        self.assertEqual(self.lines[7], "3 games")
        self.assertEqual(self.lines[8], "dated 2026-12-30T18:50:56+00:00|plain -")

    def test_app_status_reason_and_held_clips_decode(self):
        self.assertEqual(
            self.lines[9],
            "waiting|18 clips ready • Waiting for v2.0 on the App Store (v1.2 is live)|18",
        )

    def test_ios_app_references_unity_levelplay_not_admob(self):
        sources = (Path(__file__).resolve().parents[1] / "ios" / "OrganicEngineMonitor" / "Sources").glob("*.swift")
        combined = "\n".join(p.read_text(encoding="utf-8") for p in sources)
        self.assertNotIn("admob", combined.lower())
        self.assertIn("Unity LevelPlay", combined)


if __name__ == "__main__":
    unittest.main()
