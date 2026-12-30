import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import new_game


class QuestionTests(unittest.TestCase):
    def told(self, state):
        """What the iPhone app is told while the setup's session is in `state`."""
        with tempfile.TemporaryDirectory() as folder:
            setups = Path(folder) / "setups.json"
            setups.write_text(json.dumps({"ball": {"step": "build", "tries": 1, "session": "s1"}}), encoding="utf-8")
            with mock.patch.object(new_game, "SETUPS", setups), mock.patch.object(new_game.bot_status, "report") as report, \
                    mock.patch.object(new_game, "in_setup", return_value={"ball": "Ball", "new": "New"}), \
                    mock.patch.object(new_game, "session_state", return_value=state):
                new_game.report_questions("apps.json")
            return [call[0][0] for call in report.call_args_list]

    def test_a_setup_with_a_question_says_where_to_answer_it(self):
        told = self.told("blocked")
        self.assertEqual([list(status) for status in told], [["ball"]])
        self.assertIn('Open the Claude session "Add Ball"', told[0]["ball"]["text"])

    def test_a_setup_that_works_or_is_done_says_nothing(self):
        self.assertEqual([self.told(state) for state in ("working", "done", None)], [[], [], []])


if __name__ == "__main__":
    unittest.main()
