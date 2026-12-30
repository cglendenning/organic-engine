import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import new_game


class FilmingTests(unittest.TestCase):
    def starts(self, step, recording):
        """Whether a session starts for a game whose first one is done."""
        with tempfile.TemporaryDirectory() as folder:
            setups = Path(folder) / "setups.json"
            setups.write_text(json.dumps({"ball": {"step": "build", "tries": 1, "session": "s0"}}), encoding="utf-8")
            return self.advance(setups, step, recording)

    def advance(self, setups, step, recording):
        with mock.patch.object(new_game, "SETUPS", setups), mock.patch.object(new_game, "session_state", return_value="done"), \
                mock.patch.object(new_game, "in_setup", return_value={"ball": "Ball"}), \
                mock.patch.object(new_game, "next_step", return_value=step), \
                mock.patch.object(new_game, "recording_now", return_value=recording), \
                mock.patch.object(new_game, "start_session", return_value="s1") as start, mock.patch("builtins.print"):
            new_game.advance("apps.json")
            return start.called

    def test_no_session_is_spent_on_waiting_for_clips(self):
        self.assertFalse(self.starts("film", recording=True))

    def test_a_recording_that_stopped_gets_a_session(self):
        self.assertTrue(self.starts("film", recording=False))

    def test_another_games_recording_does_not_hold_up_a_new_bot(self):
        self.assertTrue(self.starts("build", recording=True))


if __name__ == "__main__":
    unittest.main()
