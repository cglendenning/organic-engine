import json
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ENGINE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE_ROOT))

from bots import build as bots
from engine import bot_status, gameplay
from engine.registry import bot_queue_path, load_registered_pack

NOW = datetime(2026, 12, 29, 7, 0, tzinfo=timezone.utc)
OLD, NEW = "a" * 40, "b" * 40


def clip(post_id, **extra):
    return {"id": post_id, "title": post_id, "description": "d", "release_asset": f"{post_id}.mp4", **extra}


def posted(post_id):
    return {"post_id": post_id, "target": "youtube", "published_at": NOW.isoformat()}


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        apps = {slug: {
            "slug": slug, "name": slug, "queue": f"queues/{slug}.json", "state_dir": f"state/{slug}",
            "youtube": {"channel_id": "UC1"}, "sources": {"default": "base.mp4"},
            "cadence": {"adaptive": {"enabled": True, "rates": [2, 4], "start_rate": 4, "stock_days": 3,
                                     "slots": [{"cron": "0 2 * * *", "order": 1}]}},
            "bot": {"repo": "o/game", "recorder": "fake", "sparse_paths": []},
        } for slug in ("app-a", "app-b", "app-c")}
        self.registry = self.root / "apps.json"
        self.registry.write_text(json.dumps({"apps": apps}), encoding="utf-8")

    def fill(self, library, bot, history=(), build=None):
        state = self.root / "state" / "app-a"
        state.mkdir(parents=True)
        (state / "history.json").write_text(json.dumps(list(history)), encoding="utf-8")
        (self.root / "queues" / "bot").mkdir(parents=True)
        (self.root / "queues" / "app-a.json").write_text(json.dumps({"posts": library}), encoding="utf-8")
        queue = {"posts": bot, **({"build": build} if build else {})}
        bot_queue_path(self.root, "app-a").write_text(json.dumps(queue), encoding="utf-8")

    def waiting(self, **kwargs):
        pack = load_registered_pack(self.registry, "app-a", include_bot_posts=True, **kwargs)
        return [p["id"] for p in pack["queue"]["posts"]]

    def record(self, build):
        with mock.patch.dict(gameplay.RECORDERS, fake=lambda *args: [clip("fresh")]), \
                mock.patch.object(gameplay, "upload_clips"), \
                mock.patch.object(gameplay.bot_history, "add_run"), \
                mock.patch.object(gameplay, "delete_videos") as delete:
            gameplay.record(self.registry, "app-a", "Game.app", 1, 5, "o/engine", now=NOW, build=build)
        return delete.call_args.args[0]

    def test_clips_of_an_older_game_are_never_posted(self):
        self.fill([clip("library")], [clip("old", build=OLD), clip("sent", build=OLD), clip("new", build=NEW)],
                  [posted("sent")], NEW)
        self.assertEqual(self.waiting(), ["sent", "new"])
        self.assertEqual(self.waiting(keep_outdated=True), ["library", "old", "sent", "new"])

    def test_every_clip_waits_until_the_game_version_is_known(self):
        self.fill([clip("library")], [clip("untagged")])
        self.assertEqual(self.waiting(), ["library", "untagged"])

    def test_new_clips_replace_the_old_ones_in_one_step(self):
        self.fill([], [clip("old", build=OLD), clip("sent", build=OLD)], [posted("sent")], OLD)
        self.assertEqual(self.waiting(), ["old", "sent"])
        self.assertEqual(self.record(NEW), [])
        self.assertEqual(self.waiting(), ["sent", "fresh"])
        queue = json.loads(bot_queue_path(self.root, "app-a").read_text(encoding="utf-8"))
        self.assertEqual((queue["build"], queue["posts"][-1]["build"]), (NEW, NEW))

    def test_a_replaced_video_is_deleted_a_day_later(self):
        fresh, ripe = ((NOW - timedelta(hours=h)).isoformat() for h in (2, 25))
        self.fill([], [clip("recent", build=OLD, retired_at=fresh), clip("ripe", build=OLD, retired_at=ripe)], build=NEW)
        self.assertEqual(self.record(NEW), ["ripe.mp4"])
        self.assertEqual(self.waiting(keep_outdated=True), ["recent", "fresh"])

    def test_restocking_ignores_the_clips_that_are_waiting(self):
        self.fill([], [clip(f"c{n}", build=OLD) for n in range(40)], build=OLD)
        self.assertEqual(gameplay.recording_plan(self.registry, NOW, "app-a"), [])
        plan = gameplay.recording_plan(self.registry, NOW, "app-a", restock=True)
        self.assertEqual([e["count"] for e in plan], [18])

    def test_several_named_games_are_recorded_together(self):
        plan = gameplay.recording_plan(self.registry, NOW, "app-a,app-c", count=2)
        self.assertEqual([e["slug"] for e in plan], ["app-a", "app-c"])
        self.assertEqual(bot_status.idle_apps({}, {"app-a": 2}, "app-a,app-c"), ["app-c"])


class ChangeTests(unittest.TestCase):
    """The game is a real repository, so the git rules are tested and not imitated."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.origin, self.checkout = Path(tmp.name) / "origin", Path(tmp.name) / "game"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.origin)], check=True)
        self.built = self.commit("Assets/Player.cs")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.checkout)], check=True)
        self.game = {"project": "."}

    def commit(self, name, hours_ago=5):
        path = self.origin / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(time.time_ns()), encoding="utf-8")
        when = f"{int(time.time() - hours_ago * 3600)} +0000"
        git = ["git", "-C", str(self.origin), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", name], check=True, env={
            "PATH": "/usr/bin:/bin:/opt/homebrew/bin", "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})
        return bots.git(self.origin, "rev-parse", "HEAD")

    def test_an_unchanged_game_needs_no_new_bot(self):
        self.assertIsNone(bots.update_since(self.checkout, self.game, self.built))

    def test_a_pushed_change_is_noticed_without_touching_the_checkout(self):
        commit = self.commit("Assets/Player.cs", hours_ago=2)
        found, age = bots.update_since(self.checkout, self.game, self.built)
        self.assertEqual(found, commit)
        self.assertAlmostEqual(age, 7200, delta=60)
        self.assertEqual(bots.git(self.checkout, "rev-parse", "HEAD"), self.built)

    def test_changes_players_never_see_are_ignored(self):
        for name in ("README.md", "Assets/Tests/EditMode/PlayerTests.cs", "Assets/Editor/Build.cs"):
            self.commit(name)
        self.assertIsNone(bots.update_since(self.checkout, self.game, self.built))

    def test_a_bot_of_unknown_version_is_rebuilt(self):
        self.assertEqual(bots.update_since(self.checkout, self.game, None)[0], self.built)


class RefreshTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.failed = Path(tmp.name) / "cache" / "failed.json"
        self.mocks = {}
        for name, value in {
            "built_from": OLD, "update_since": (NEW, 7200), "in_use": False, "build": ("Game.app", NEW),
            "try_out": None, "publish": None, "queue_build": OLD, "recording_now": False, "run": None,
        }.items():
            patcher = mock.patch.object(bots, name, return_value=value)
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (
            mock.patch.object(bots, "FAILED_BUILDS", self.failed),
            mock.patch.object(bots, "list_registered_apps",
                              return_value=[("sky-swirl", {"name": "Sky Swirl", "bot": {"repo": "o/sky"}})]),
            mock.patch.object(bots.shutil, "disk_usage", return_value=mock.Mock(free=10**12)),
            mock.patch.object(bots.traceback, "print_exc"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        report = mock.patch.object(bots.bot_status, "report")
        self.report = report.start()
        self.addCleanup(report.stop)

    def refresh(self):
        return bots.refresh_changed("apps.json", Path("/games"))

    def test_an_updated_game_gets_a_new_bot_and_new_clips(self):
        self.assertEqual(self.refresh(), [])
        self.mocks["publish"].assert_called_once_with("o/sky", "Game.app", NEW)
        self.assertIn("app=sky-swirl", self.mocks["run"].call_args.args)
        self.assertIn("restock=true", self.mocks["run"].call_args.args)

    def test_nothing_happens_when_the_bot_and_its_clips_are_current(self):
        self.mocks["update_since"].return_value = None
        self.assertEqual(self.refresh(), [])
        for name in ("build", "publish", "run"):
            self.mocks[name].assert_not_called()

    def test_a_lost_recording_is_asked_for_again(self):
        self.mocks["update_since"].return_value = None
        self.mocks["built_from"].return_value = NEW
        self.refresh()
        self.mocks["build"].assert_not_called()
        self.mocks["run"].assert_called_once()

    def test_clips_are_not_asked_for_twice(self):
        self.mocks["recording_now"].return_value = True
        self.refresh()
        self.mocks["run"].assert_not_called()

    def test_a_game_still_being_changed_is_left_alone(self):
        self.mocks["update_since"].return_value = (NEW, 600)
        self.refresh()
        self.mocks["build"].assert_not_called()
        self.mocks["run"].assert_not_called()

    def test_a_bot_that_cannot_play_is_never_published_and_the_app_says_so(self):
        self.mocks["try_out"].side_effect = RuntimeError("no run lasted long enough")
        for _ in range(bots.MAX_TRIES + 2):
            self.assertEqual(self.refresh(), ["sky-swirl"])
        self.mocks["publish"].assert_not_called()
        self.mocks["run"].assert_not_called()
        self.assertEqual(self.mocks["build"].call_count, bots.MAX_TRIES)
        self.assertEqual(self.report.call_args.args[0]["sky-swirl"]["state"], "failed")

    def test_the_next_update_is_tried_after_a_failure(self):
        self.failed.parent.mkdir()
        self.failed.write_text(json.dumps({"sky-swirl": {OLD: bots.MAX_TRIES}}), encoding="utf-8")
        self.assertEqual(self.refresh(), [])
        self.mocks["publish"].assert_called_once()
        self.assertEqual(json.loads(self.failed.read_text(encoding="utf-8")), {})


if __name__ == "__main__":
    unittest.main()
