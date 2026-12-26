import json
import os
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from engine import bot_status, gameplay

NEVER_STARTED = {"conclusion": "cancelled", "steps": []}
CRASHED = {"conclusion": "failure", "steps": [{"name": "Record new clips"}]}


class ResultTests(unittest.TestCase):
    def test_success_says_how_many_clips_were_added(self):
        done = bot_status.result({"conclusion": "success", "steps": [{}]}, "A", 24, 1)
        self.assertEqual((done["state"], done["text"]), ("done", "Added 24 new clips."))

    def test_a_missing_mac_and_a_crash_both_retry_and_say_which_it_was(self):
        for job, reason in ((NEVER_STARTED, "No Mac was free"), (CRASHED, "The recording failed")):
            outcome = bot_status.result(job, "A", 24, 1)
            self.assertEqual(outcome["state"], "retrying")
            self.assertIn(reason, outcome["text"])

    def test_retries_stop_after_the_last_attempt(self):
        outcome = bot_status.result(CRASHED, "A", 24, bot_status.MAX_ATTEMPTS)
        self.assertEqual(outcome["state"], "failed")
        self.assertIn("tries again within two hours", outcome["text"])


class RetryTests(unittest.TestCase):
    def _retry(self, jobs, attempt="1"):
        matrix = json.dumps({"include": [{"slug": s, "count": 3} for s in jobs]})
        answer = types.SimpleNamespace(stdout=json.dumps(
            {"jobs": [{"name": "plan", "conclusion": "success"}] + [dict(j, name=f"record {s}") for s, j in jobs.items()]}
        ))
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "o/r"}), \
                mock.patch.object(bot_status, "recording_jobs", wraps=bot_status.recording_jobs) as listed, \
                mock.patch.object(bot_status, "report") as report, \
                mock.patch("builtins.print") as printed:
            registry = Path(tmp) / "apps.json"
            registry.write_text(json.dumps({"apps": {s: {"slug": s, "name": s.upper()} for s in jobs}}), encoding="utf-8")
            listed.side_effect = lambda run: listed._mock_wraps(run, runner=lambda *a, **k: answer)
            with mock.patch("sys.argv", ["x", "--registry", str(registry), "--matrix", matrix, "--attempt", attempt, "--run", "9"]):
                bot_status.main()
        return printed.call_args.args[0], report.call_args.args[0]

    def test_one_failed_app_is_retried_alone(self):
        retry, statuses = self._retry({"a": {"conclusion": "success", "steps": [{}]}, "b": NEVER_STARTED})
        self.assertEqual(retry, "b")
        self.assertEqual({s: v["state"] for s, v in statuses.items()}, {"a": "done", "b": "retrying"})

    def test_several_failed_apps_are_retried_together(self):
        self.assertEqual(self._retry({"a": CRASHED, "b": NEVER_STARTED})[0], "all")

    def test_nothing_is_retried_after_success_or_the_last_attempt(self):
        self.assertEqual(self._retry({"a": {"conclusion": "success", "steps": [{}]}})[0], "")
        self.assertEqual(self._retry({"a": CRASHED}, attempt="3")[0], "")


class WorkflowTests(unittest.TestCase):
    def test_the_plan_job_uses_no_secrets(self):
        """GitHub silently drops the matrix output of a job that has used a JSON secret."""
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/record-gameplay.yml").read_text(encoding="utf-8")
        plan = workflow[workflow.index("\n  plan:"):workflow.index("\n  announce:")]
        self.assertNotIn("secrets.", plan)


class IdleTests(unittest.TestCase):
    APPS = {"a": {"bot": {}, "x": 1}, "b": {"bot": {"repo": "r"}}, "c": {"bot": {"repo": "r"}, "enabled": False}}

    def test_checked_apps_with_enough_clips_say_so(self):
        self.assertEqual(bot_status.idle_apps(self.APPS, {}), ["b"])
        self.assertEqual(bot_status.idle_apps(self.APPS, {"b": 3}), [])

    def test_a_named_app_is_reported_alone(self):
        self.assertEqual(bot_status.idle_apps(self.APPS, {}, "c"), ["c"])
        self.assertEqual(bot_status.idle_apps(self.APPS, {"c": 3}, "c"), [])


class LiveTests(unittest.TestCase):
    def test_only_changes_are_reported(self):
        sent, texts, seen = [], iter(["one", "one", "two"]), threading.Event()

        def describe():
            text = next(texts, None)
            if text is None:
                seen.set()
                return "two"
            return text

        with bot_status.live("a", "A", describe, send=sent.append, every=0.001):
            self.assertTrue(seen.wait(5))
        self.assertEqual([s["a"]["text"] for s in sent], ["one", "two"])

    def test_a_failed_report_never_stops_the_recording(self):
        with mock.patch("builtins.print") as printed:
            with bot_status.live("a", "A", lambda: "x", send=mock.Mock(side_effect=OSError("offline")), every=5):
                finished = True
        self.assertTrue(finished)
        self.assertIn("offline", printed.call_args.args[0])

    def test_progress_counts_filmed_then_finished_clips(self):
        with tempfile.TemporaryDirectory() as tmp:
            work, videos = Path(tmp), Path(tmp) / "videos"
            videos.mkdir()
            self.assertEqual(gameplay.progress(work, videos, 3), "Filming clip 1 of 3.")
            (work / "raw").mkdir()
            (work / "raw" / "clip000.txt").touch()
            self.assertEqual(gameplay.progress(work, videos, 3), "Filming clip 2 of 3.")
            (videos / "a.mp4").touch()
            self.assertEqual(gameplay.progress(work, videos, 3), "Finishing clip 1 of 3.")


class ReportTests(unittest.TestCase):
    def test_each_app_is_written_without_touching_the_others(self):
        with mock.patch.object(bot_status, "load_service_account", return_value={"project_id": "p"}), \
                mock.patch.object(bot_status, "mint_service_account_token", return_value="t"), \
                mock.patch.object(bot_status, "load_read_key", return_value="key"), \
                mock.patch.object(bot_status, "write_firestore_document") as write:
            bot_status.report({"tread-shred": bot_status.status("Tread Shred", "waiting", "x")})
        path = write.call_args.args[1]
        self.assertTrue(path.startswith("organic_engine_feeds/key-bot?updateMask.fieldPaths="))
        self.assertIn("%60tread-shred%60", path)


if __name__ == "__main__":
    unittest.main()
