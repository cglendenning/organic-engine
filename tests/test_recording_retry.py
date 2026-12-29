import re
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "record-gameplay.yml"


class RecordingRetryTests(unittest.TestCase):
    def test_a_retry_still_replaces_the_clips_of_a_changed_game(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        retry = re.search(r"gh workflow run record-gameplay\.yml.*", text).group(0)
        self.assertIn('-f restock="$RESTOCK"', retry)
        shared_env = text[text.index("\nenv:"):text.index("\njobs:")]
        self.assertIn("RESTOCK: ${{ inputs.restock", shared_env)


if __name__ == "__main__":
    unittest.main()
