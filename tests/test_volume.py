import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ENGINE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE_ROOT))

from engine import publish
from engine.analytics import pick_language
from engine.clips import CLIP_SECONDS, add_new_clips, build_posts
from engine.pace import (
    advance_pace,
    detect_violations,
    init_pace_state,
    normalize_pace_state,
    posts_owed,
    resolve_pace_config,
    resume_pace,
    step_back,
)
from engine.registry import resolve_matrix_for_schedule
from engine.volume import diagnose_app, diagnose_fleet, footage_hold, footage_summary

NOW = datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc)
SLOTS = [{"cron": "0 2 * * *", "order": 1}, {"cron": "0 16 * * *", "order": 2}]


def cadence(**adaptive):
    settings = {
        "enabled": True, "rates": [2, 4, 8, 16, 24], "start_rate": 4, "spread": True, "max_posts_per_run": 8,
        "clean_days": 4, "clean_share": 0.8, "stock_days": 3, "ceiling_retry_days": 7, "max_footage_reuse": 3,
        "slots": SLOTS,
    }
    settings.update(adaptive)
    return {"cadence": {"repeat_policy": "never", "settling_days": 4, "adaptive": settings}}


def hours_ago(*hours):
    return [NOW - timedelta(hours=h) for h in hours]


def youtube_entry(post_id, when, **extra):
    return dict({"post_id": post_id, "target": "youtube", "published_at": when.isoformat()}, **extra)


def clip(post_id, start=0.0, source=None):
    post = {
        "id": post_id, "title": f"Title {post_id} #Shorts", "language": "en",
        "segments": [{"start": start, "dur": 12.0, "top": "TOP", "bottom": "BOTTOM", "badge": "BADGE"}],
    }
    if source:
        post["source"] = source
    return post


class PostsOwedTests(unittest.TestCase):
    def test_first_post_is_due_at_once(self):
        self.assertEqual(posts_owed(4, [], NOW), 1)

    def test_nothing_owed_before_the_interval_passes(self):
        self.assertEqual(posts_owed(4, hours_ago(5), NOW), 0)
        self.assertEqual(posts_owed(4, hours_ago(6), NOW), 1)

    def test_long_scheduler_gap_is_caught_up(self):
        self.assertEqual(posts_owed(24, hours_ago(6), NOW), 6)

    def test_never_exceeds_the_rate_in_any_24_hours(self):
        self.assertEqual(posts_owed(4, hours_ago(12, 13, 14, 15), NOW), 0)
        self.assertEqual(posts_owed(4, hours_ago(100), NOW), 4)


class PaceTests(unittest.TestCase):
    def test_start_rate_must_be_a_configured_rate(self):
        with self.assertRaises(ValueError):
            resolve_pace_config(cadence(start_rate=5))

    def test_healthy_saved_state_adopts_the_new_pace_and_ceiling(self):
        cfg = resolve_pace_config(cadence())
        saved = {"rate": 3, "ceiling": 3, "since": (NOW - timedelta(days=9)).isoformat(), "events": []}
        state = normalize_pace_state(saved, cfg, now=NOW)
        self.assertEqual((state["rate"], state["ceiling"]), (4, 24))
        self.assertEqual(state["since"], NOW.isoformat())

    def test_saved_limit_survives_after_an_incident(self):
        cfg = resolve_pace_config(cadence())
        saved = {"rate": 2, "ceiling": 2, "since": NOW.isoformat(), "events": [{"problem": "x"}]}
        state = normalize_pace_state(saved, cfg, now=NOW)
        self.assertEqual((state["rate"], state["ceiling"]), (2, 2))

    def _capped(self, problem, days):
        cfg = resolve_pace_config(cadence())
        state = dict(init_pace_state(cfg, now=NOW), rate=8, ceiling=8)
        state["since"] = (NOW - timedelta(days=days)).isoformat()
        state["events"] = [{"problem": problem}]
        items = [{"published_dt": NOW - timedelta(hours=3 * n)} for n in range(1, 200)]
        return advance_pace(state, items, {"en": 500}, cfg, now=NOW)[0]

    def test_platform_limit_is_retried_after_the_wait(self):
        self.assertEqual(self._capped("upload rejected (uploadLimitExceeded)", 7)["rate"], 16)
        self.assertEqual(self._capped("upload rejected (uploadLimitExceeded)", 6)["rate"], 8)

    def test_content_violation_is_never_retried_automatically(self):
        self.assertEqual(self._capped("video abc was removed", 30)["rate"], 8)

    def test_resume_restores_the_ceiling(self):
        cfg = resolve_pace_config(cadence())
        state = dict(init_pace_state(cfg, now=NOW), rate=2, ceiling=2, paused="stopped")
        resumed = resume_pace(state, {}, "allowed", cfg, now=NOW)
        self.assertEqual((resumed["rate"], resumed["ceiling"], resumed["paused"]), (2, 24, None))

    def test_new_upload_missing_from_reads_is_not_a_violation(self):
        cfg = resolve_pace_config(cadence())
        state = init_pace_state(cfg, now=NOW)
        state["posts"] = [{"video_id": "new", "published_at": (NOW - timedelta(minutes=5)).isoformat()}]
        self.assertEqual(detect_violations(state, [], "allowed", now=NOW), {})
        self.assertIn("new", detect_violations(state, [], "allowed", now=NOW + timedelta(minutes=20)))


class MatrixTests(unittest.TestCase):
    def _matrix(self, history, pace=None, **kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "state" / "app-a").mkdir(parents=True)
            (root / "state" / "app-a" / "history.json").write_text(json.dumps(history), encoding="utf-8")
            if pace:
                (root / "state" / "app-a" / "pace.json").write_text(json.dumps(pace), encoding="utf-8")
            app = dict(cadence(), name="App A", queue="queues/app-a.json", state_dir="state/app-a",
                       footage=["footage/*.mp4"], source_repo={"repo": "o/r", "sparse_paths": ["a.mp4"]})
            registry = root / "apps.json"
            registry.write_text(json.dumps({"apps": {"app-a": app}}), encoding="utf-8")
            return resolve_matrix_for_schedule(registry, now=NOW, **kwargs)

    def test_late_run_publishes_everything_overdue(self):
        entry = self._matrix([youtube_entry("p", NOW - timedelta(hours=13))], utc_hour=18, catch_up=True)[0]
        self.assertEqual((entry["count"], entry["slot"]), (2, ""))
        self.assertEqual(entry["sparse_paths"], "a.mp4\nfootage/*.mp4")

    def test_app_is_skipped_when_nothing_is_due(self):
        self.assertEqual(self._matrix([youtube_entry("p", NOW - timedelta(hours=1))], utc_hour=18, catch_up=True), [])

    def test_paused_app_is_skipped(self):
        pace = {"rate": 2, "ceiling": 2, "paused": "stopped", "events": [{"problem": "x"}]}
        history = [youtube_entry("p", NOW - timedelta(hours=30))]
        self.assertEqual(self._matrix(history, pace=pace, utc_hour=18, catch_up=True), [])

    def test_batch_is_capped(self):
        pace = {"rate": 24, "ceiling": 24, "since": NOW.isoformat(), "events": [{"problem": "x"}]}
        history = [youtube_entry("p", NOW - timedelta(hours=30))]
        self.assertEqual(self._matrix(history, pace=pace, utc_hour=18, catch_up=True)[0]["count"], 8)

    def test_manual_run_always_publishes_at_least_one(self):
        self.assertEqual(self._matrix([youtube_entry("p", NOW - timedelta(hours=1))], app_slug="app-a")[0]["count"], 1)


class BatchTests(unittest.TestCase):
    def _run(self, outcomes, count, **options):
        pack = {"config": cadence(), "queue": {"posts": [clip("a")]}, "history": []}
        waits = []
        with mock.patch.object(publish, "execute_publish", side_effect=outcomes) as call:
            result = publish.publish_batch(
                lambda: pack, count, 180, jitter_max_seconds=60, sleep_fn=waits.append, **options
            )
        return result, call, waits

    def test_posts_are_spaced_and_jitter_applies_once(self):
        done = {"status": "published", "results": {"youtube": "x"}}
        result, call, waits = self._run([done] * 3, 3, resume=True)
        self.assertEqual((len(result), waits), (3, [180, 180]))
        self.assertEqual([c.kwargs["jitter_max_seconds"] for c in call.call_args_list], [60, 0, 0])
        self.assertEqual([c.kwargs["resume"] for c in call.call_args_list], [True, False, False])

    def test_batch_stops_when_a_run_posts_nothing(self):
        result, _, _ = self._run([{"status": "paused"}], 5)
        self.assertEqual(len(result), 1)

    def test_a_named_post_is_published_once(self):
        done = {"status": "published", "results": {"youtube": "x"}}
        result, _, _ = self._run([done] * 3, 3, post_id="a")
        self.assertEqual(len(result), 1)

    def test_language_with_fewest_recent_posts_goes_next(self):
        queue = {"posts": [dict(clip("a"), language="en"), dict(clip("b"), language="ja")]}
        history = [youtube_entry("old", NOW - timedelta(hours=2), language="en")]
        self.assertEqual(pick_language(queue, history, NOW), "ja")
        self.assertIsNone(pick_language({"posts": []}, [], NOW))


class FootageTests(unittest.TestCase):
    def test_reuse_counts_overlapping_seconds_once(self):
        posts = [clip("a", 0), clip("b", 0), clip("c", 6, source="trailer")]
        summary = footage_summary(posts, {"default": "same.mp4", "trailer": "same.mp4"})
        self.assertEqual(summary, {"used_seconds": 36.0, "distinct_seconds": 18.0, "reuse": 2.0})

    def test_prerendered_clips_have_no_reuse(self):
        self.assertIsNone(footage_summary([{"id": "a", "release_asset": "a.mp4"}]))

    def test_hold_applies_only_above_the_limit(self):
        cfg = resolve_pace_config(cadence())
        self.assertIsNone(footage_hold({"posts": [clip(str(n)) for n in range(3)]}, [], {}, cfg))
        self.assertIsNotNone(footage_hold({"posts": [clip(str(n)) for n in range(4)]}, [], {}, cfg))


class ClipBuilderTests(unittest.TestCase):
    def test_windows_never_overlap_and_titles_are_unique(self):
        posts = build_posts("footage/run 1.mp4", 65, [clip("hook"), clip("other")], {"title": "GAME", "cta": "GET IT"}, {"hook"})
        self.assertEqual(len(posts), 5)
        self.assertEqual({p["template_id"] for p in posts}, {"hook"})
        self.assertEqual(len({p["id"] for p in posts}), 5)
        self.assertEqual(len({p["title"] for p in posts}), 5)
        self.assertEqual(footage_summary(posts)["reuse"], 1.0)
        self.assertLessEqual(max(s["start"] + s["dur"] for p in posts for s in p["segments"]), 5 * CLIP_SECONDS)

    def test_long_titles_stay_within_the_youtube_limit(self):
        hook = dict(clip("hook"), title="x" * 95)
        title = build_posts("a.mp4", 12, [hook], {}, {"hook"})[0]["title"]
        self.assertLessEqual(len(title), 100)
        self.assertTrue(title.endswith("- Run 2 #Shorts"))

    def test_missing_hooks_is_an_error(self):
        with self.assertRaises(ValueError):
            build_posts("a.mp4", 12, [clip("hook")], {}, set())

    def test_each_recording_is_cut_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "footage").mkdir()
            (root / "footage" / "new.mp4").touch()
            queue_path = root / "queue.json"
            pack = {
                "root": root, "paths": {"queue": queue_path}, "queue": {"posts": [clip("hook")]},
                "config": {"footage": ["footage/*.mp4"], "footage_hooks": ["hook"], "queue": "queue.json"},
            }
            self.assertEqual(add_new_clips(pack, duration_of=lambda _: 30), {"footage/new.mp4": 2})
            self.assertEqual(len(json.loads(queue_path.read_text(encoding="utf-8"))["posts"]), 3)
            self.assertEqual(add_new_clips(pack, duration_of=lambda _: 30), {})


class DiagnosisTests(unittest.TestCase):
    def _diagnose(self, posts, times, lint=(), config=None, **state):
        cfg = resolve_pace_config(cadence())
        pace = dict(init_pace_state(cfg, now=NOW), **state)
        app = dict({"slug": "a", "name": "A"}, **(config or {}))
        items = [{"published_dt": t} for t in times]
        return diagnose_app(app, {"posts": posts}, [], items, times, pace, cfg, list(lint), NOW)

    def _fresh(self, count):
        return [clip(f"c{n}", n * 12.0) for n in range(count)]

    def test_each_limit_is_reported_in_priority_order(self):
        recent, fresh = hours_ago(1), self._fresh(60)
        event = {"events": [{"problem": "upload rejected (quotaExceeded)"}], "ceiling": 4}
        content = {"events": [{"problem": "video x was removed"}], "ceiling": 4}
        since = {"since": (NOW - timedelta(days=9)).isoformat()}
        steady = hours_ago(*range(1, 200, 6))
        cases = [
            ("paused", self._diagnose([], recent, lint=["bad"], paused="stopped")),
            ("setup", self._diagnose([], recent, lint=["bad"])),
            ("out_of_clips", self._diagnose([], recent)),
            ("scheduler", self._diagnose(fresh, hours_ago(30), rate=16)),
            ("footage", self._diagnose([clip(str(n)) for n in range(9)], recent)),
            ("top_pace", self._diagnose(fresh, recent, rate=24)),
            ("clip_stock", self._diagnose(self._fresh(2), steady, **since)),
            ("platform_limit", self._diagnose(fresh, recent, **event)),
            ("content_incident", self._diagnose(fresh, recent, **content)),
            ("proving", self._diagnose(fresh, recent)),
        ]
        for expected, result in cases:
            with self.subTest(expected):
                self.assertEqual(result["kind"], expected)
                self.assertTrue(result["title"] and result["detail"] and result["fix"])

    def test_footage_fix_names_the_folder_and_repo(self):
        config = {"footage": ["media/footage/*.mp4"], "source_repo": {"repo": "o/game"}}
        fix = self._diagnose([clip(str(n)) for n in range(9)], hours_ago(1), config=config)["fix"]
        self.assertIn("media/footage in o/game", fix)

    def test_fleet_reports_exactly_one_constraint(self):
        footage = self._diagnose([clip(str(n)) for n in range(9)], hours_ago(1))
        proving = dict(self._diagnose(self._fresh(60), hours_ago(1)), slug="b", app_name="B")
        fleet = diagnose_fleet([proving, footage])
        self.assertEqual((fleet["kind"], fleet["apps"], fleet["posts_per_day"]), ("footage", ["A"], 8))
        paused = diagnose_fleet([proving, footage], {"pause_all": True, "pause_reason": "strike"})
        self.assertEqual((paused["kind"], paused["posts_per_day"]), ("paused", 0))
        self.assertIsNone(diagnose_fleet([]))

    def test_store_hold_is_not_out_of_clips_and_top_pace_answers_volume(self):
        cfg = resolve_pace_config(cadence(rates=[2, 4], start_rate=4))
        pace = init_pace_state(cfg, now=NOW)
        hold = {
            "kind": "waiting_for_version",
            "clips_ready": 18,
            "clip_version": "2.0",
            "store_version": "1.2",
            "stores": ["the App Store"],
            "reason": "Waiting for v2.0 on the App Store (v1.2 is live)",
        }
        held = diagnose_app(
            {"slug": "bike-jump", "name": "Bike Jump", "bot": {"repo": "o/b"}},
            {"posts": []}, [], [], [], pace, cfg, [], NOW, store_hold=hold,
        )
        self.assertEqual(held["kind"], "store_hold")
        self.assertFalse(held["needs_you"])
        self.assertEqual(held["posts_per_day"], 0)
        self.assertEqual(held["max_posts_per_day"], 4)

        active_times = hours_ago(1, 7, 13, 19)
        active = diagnose_app(
            {"slug": "ball-plunge", "name": "Ball Plunge", "bot": {"repo": "o/a"}},
            {"posts": self._fresh(18)}, [], [{"published_dt": t} for t in active_times], active_times,
            pace, cfg, [], NOW, clips_recorded=12,
        )
        self.assertEqual(active["kind"], "top_pace")
        self.assertFalse(active["needs_you"])

        fleet = diagnose_fleet([active, held])
        self.assertEqual(fleet["kind"], "top_pace")
        self.assertFalse(fleet["needs_you"])
        self.assertEqual((fleet["posts_per_day"], fleet["max_posts_per_day"]), (4, 8))
        self.assertIn("4/day", fleet["title"])
        evidence = " ".join(item["text"] for item in fleet["evidence"])
        self.assertIn("4 clips went out in the last 24 hours", evidence)
        self.assertIn("Clip stock is healthy", evidence)
        self.assertIn("Bots recorded 12 clips", evidence)
        self.assertIn("Bike Jump has 18 clips ready", evidence)
        self.assertIn("v2.0", evidence)

        only_held = diagnose_fleet([held])
        self.assertEqual(only_held["kind"], "store_hold")
        self.assertFalse(only_held["needs_you"])
        self.assertIn("Bike Jump has 18 clips ready", only_held["evidence"][0]["text"])


class LiveRegistryTests(unittest.TestCase):
    def test_every_app_uses_the_volume_ramp(self):
        for slug, app in json.loads((ENGINE_ROOT / "apps.json").read_text(encoding="utf-8"))["apps"].items():
            with self.subTest(slug):
                cfg = resolve_pace_config(app)
                self.assertTrue(cfg["spread"])
                self.assertEqual((cfg["start_rate"], cfg["rates"][-1]), (4, 4))


if __name__ == "__main__":
    unittest.main()
