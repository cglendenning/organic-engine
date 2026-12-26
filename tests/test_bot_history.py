import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from engine import bot_history
from engine.dashboard import collect_apps_in_setup

DAY_ONE = datetime(2026, 12, 25, tzinfo=timezone.utc)
DAY_TWO = datetime(2026, 12, 26, tzinfo=timezone.utc)


def clip(clip_id, **extra):
    return dict({"id": clip_id, "title": clip_id.upper(), "release_asset": f"{clip_id}.mp4", "release_tag": "clips",
                 "github_repo": "o/r"}, **extra)


class BotHistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pack = {
            "state_dir": Path(tmp.name) / "state", "config": {"slug": "a", "name": "A"}, "history": [], "metrics": {},
            "queue": {"posts": []},
        }

    def _record(self):
        bot_history.add_run(self.pack, [clip("c1"), clip("c2")], DAY_ONE)
        bot_history.add_run(self.pack, [clip("c3")], DAY_TWO)

    def test_every_clip_is_listed_newest_first(self):
        self._record()
        details = bot_history.bot_details(self.pack)
        self.assertEqual([c["id"] for c in details["clips"]], ["c3", "c2", "c1"])
        self.assertEqual([r["clips"] for r in details["runs"]], [1, 2])
        self.assertEqual(details["clips_recorded"], 3)

    def test_a_clip_stays_listed_after_it_is_posted_and_its_video_deleted(self):
        self._record()
        self.pack["history"] = [{
            "post_id": "c1", "target": "youtube", "published_at": "2026-12-26T10:00:00+00:00", "url": "https://y/1",
            "video_id": "v1",
        }]
        self.pack["metrics"] = {"videos": {"v1": {"views": 32}}}
        self.pack["queue"] = {"posts": [clip("c1", video_deleted=True), clip("c2")]}
        by_id = {c["id"]: c for c in bot_history.bot_details(self.pack)["clips"]}
        self.assertEqual((by_id["c1"]["views"], by_id["c1"]["url"], by_id["c1"]["video_url"]), (32, "https://y/1", None))
        self.assertEqual(by_id["c2"]["video_url"], "https://github.com/o/r/releases/download/clips/c2.mp4")
        self.assertIsNone(by_id["c2"]["posted_at"])

    def test_runs_say_where_they_happened(self):
        cloud = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "7"}
        with mock.patch.dict(os.environ, cloud), mock.patch("platform.mac_ver", return_value=("15.7.1", "", "")):
            bot_history.add_run(self.pack, [clip("c1")], DAY_ONE)
        run = bot_history.bot_details(self.pack)["runs"][0]
        self.assertEqual(run["where"], "GitHub's cloud, on a macOS 15 Mac")
        self.assertEqual(run["run_url"], "https://github.com/o/r/actions/runs/7")


class SetupTests(unittest.TestCase):
    def test_a_switched_off_app_is_shown_with_what_it_needs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "q.json").write_text(json.dumps({"posts": [{"id": "x", "title": "X"}]}), encoding="utf-8")
            app = {"queue": "q.json", "youtube": {"channel_id": ""}}
            registry = root / "apps.json"
            registry.write_text(json.dumps({"apps": {
                "on": dict(app, slug="on"), "off": dict(app, slug="off", name="Off", enabled=False),
            }}), encoding="utf-8")
            self.assertEqual(collect_apps_in_setup(registry), [
                {"slug": "off", "name": "Off", "needs": "Waiting for its YouTube channel.", "clips_ready": 1},
            ])


if __name__ == "__main__":
    unittest.main()
