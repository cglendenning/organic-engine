import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from engine import new_game

NOW = datetime(2026, 12, 30, 1, 0, tzinfo=timezone.utc)


class SetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.registry = self.root / "apps.json"
        self.start = self.patch("start_session", side_effect=["s1", "s2", "s3", "s4"])
        self.running = self.patch("is_running", return_value=False)
        self.page = self.patch("open_connect_page", return_value=True)
        self.report = self.patch("bot_status.report")
        self.yes = self.patch("accepted", side_effect=lambda slugs: list(slugs))
        self.found = self.patch("new_apps.find", return_value=[{"slug": "ball", "name": "Ball"}])
        self.patch("SETUPS", new=self.root / "setups.json")
        self.patch("youtube_cred_path", new=lambda slug: self.root / f"{slug}-creds.json")
        self.patch("print", create=True)
        self.save("apps.json", {"apps": {}})

    def patch(self, name, **kwargs):
        patcher = mock.patch(f"engine.new_game.{name}", **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def save(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def register(self, clips, enabled=False):
        self.found.return_value = []
        self.save("queues/ball.json", {"posts": []})
        self.save("queues/bot/ball.json", {"posts": [
            {"id": f"c{n}", "title": "t", "description": "d", "release_asset": f"c{n}.mp4"} for n in range(clips)]})
        self.save("apps.json", {"apps": {"ball": {
            "slug": "ball", "name": "Ball", "enabled": enabled, "queue": "queues/ball.json", "state_dir": "state/ball",
            "youtube": {}, "bot": {"repo": "o/ball"}}}})

    def advance(self):
        return new_game.advance(self.registry, NOW)

    def test_an_accepted_game_gets_one_session_and_no_second_while_it_works(self):
        self.advance()
        self.start.assert_called_once_with(self.root.resolve(), "ball", "Ball")
        self.running.return_value = True
        self.advance()
        self.assertEqual(self.start.call_count, 1)

    def test_nothing_starts_without_a_yes(self):
        self.yes.side_effect = lambda slugs: []
        self.assertEqual(self.advance(), [])
        self.assertFalse(self.start.called or self.page.called)

    def test_a_setup_that_keeps_stopping_is_reported_and_not_retried_forever(self):
        self.assertEqual([self.advance() for _ in range(4)], [[], [], [], ["ball"]])
        self.assertEqual(self.start.call_count, 3)
        self.assertEqual(self.report.call_args[0][0]["ball"]["state"], "failed")

    def test_the_owner_is_only_asked_once_clips_are_waiting(self):
        self.register(clips=0)
        self.advance()
        self.assertEqual((self.start.call_count, self.page.called), (1, False))
        self.register(clips=3)
        self.advance()
        self.assertEqual((self.start.call_count, self.page.called), (1, True))
        self.assertIn("two YouTube buttons", self.report.call_args[0][0]["ball"]["text"])

    def test_a_page_that_is_already_open_is_not_announced_again(self):
        self.register(clips=3)
        self.page.return_value = False
        self.advance()
        self.assertFalse(self.report.called)

    def test_the_pressed_buttons_bring_the_last_session_with_fresh_tries(self):
        self.save("setups.json", {"ball": {"step": "build", "tries": 3, "session": "old"}})
        self.register(clips=3)
        self.save("ball-creds.json", {})
        self.assertEqual(self.advance(), [])
        self.assertEqual(json.loads((self.root / "setups.json").read_text())["ball"], {"step": "finish", "tries": 1, "session": "s1"})

    def test_a_game_that_posts_is_finished(self):
        self.register(clips=3, enabled=True)
        self.advance()
        self.assertFalse(self.start.called or self.page.called)


class SessionTests(unittest.TestCase):
    def test_a_session_runs_with_safety_checks_on_and_can_be_found_again(self):
        said = mock.Mock(stdout="backgrounded · 0f54243b\n  claude agents\n")
        with mock.patch.object(new_game.subprocess, "run", return_value=said) as run:
            self.assertEqual(new_game.start_session("/engine", "ball", "Ball"), "0f54243b")
        command = run.call_args[0][0]
        self.assertEqual(command[command.index("--permission-mode") + 1], "auto")
        self.assertIn("bots/new-game.md", command[-1])

    def test_a_finished_or_unknown_session_is_not_running(self):
        listed = mock.Mock(stdout=json.dumps([{"id": "a", "state": "working"}, {"id": "b", "state": "done"}, {"id": "c", "state": "blocked"}]))
        with mock.patch.object(new_game.subprocess, "run", return_value=listed):
            self.assertEqual([new_game.is_running(s) for s in ("a", "b", "c", "gone")], [True, False, True, False])


if __name__ == "__main__":
    unittest.main()
