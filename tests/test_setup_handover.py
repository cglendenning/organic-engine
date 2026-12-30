import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import new_game


class HandoverTests(unittest.TestCase):
    def advance(self, step, state):
        """What starts for a game whose "build" session is in `state` when `step` comes next."""
        with tempfile.TemporaryDirectory() as folder:
            setups = Path(folder) / "setups.json"
            setups.write_text(json.dumps({"ball": {"step": "build", "tries": 1, "session": "s1"}}), encoding="utf-8")
            with mock.patch.object(new_game, "SETUPS", setups), mock.patch.object(new_game.bot_status, "report") as report, \
                    mock.patch.object(new_game, "in_setup", return_value={"ball": "Ball"}), \
                    mock.patch.object(new_game, "next_step", return_value=step), \
                    mock.patch.object(new_game, "session_state", lambda session: state if session == "s1" else "working"), \
                    mock.patch.object(new_game, "start_session", return_value="s2") as start, \
                    mock.patch.object(new_game, "open_connect_page", return_value=True) as page, mock.patch("builtins.print"):
                new_game.advance("apps.json")
                texts = [call[0][0]["ball"]["text"] for call in report.call_args_list]
                new_game.report_questions("apps.json")
            self.assertEqual(report.call_count - len(texts), int(step == "build" and state == "blocked"))
            return start.called, page.called

    def test_the_youtube_page_opens_once_the_bot_is_built(self):
        for state in ("working", "blocked", "done", None):
            self.assertEqual(self.advance("connect", state), (False, True), state)

    def test_the_last_step_starts_even_if_the_first_session_never_closed(self):
        self.assertEqual(self.advance("finish", "blocked"), (True, False))
        self.assertEqual(self.advance("finish", "working"), (False, False))

    def test_a_session_with_a_question_about_its_own_step_is_not_replaced(self):
        self.assertEqual(self.advance("build", "blocked"), (False, False))
        self.assertEqual(self.advance("build", "done"), (True, False))


if __name__ == "__main__":
    unittest.main()
