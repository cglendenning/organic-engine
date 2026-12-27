import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ENGINE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE_ROOT))

from bots import build as bot_build
from engine import gameplay
from engine.pace import resolve_pace_config
from engine.registry import bot_queue_path, lint_registry, load_registered_pack
from engine.volume import diagnose_app, footage_summary

NOW = datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc)
CADENCE = {
    "repeat_policy": "never",
    "adaptive": {
        "enabled": True, "rates": [2, 4, 8], "start_rate": 4, "spread": True, "stock_days": 3,
        "max_footage_reuse": 3, "slots": [{"cron": "0 2 * * *", "order": 1}],
    },
}


def recipe(post_id, start=0.0):
    return {
        "id": post_id, "title": f"Hook {post_id} #Shorts", "description": "Get it", "language": "en", "persona": "p",
        "segments": [{"start": start, "dur": 12.0, "top": "TOP", "bottom": "BOTTOM", "badge": "BADGE"}],
    }


def finished(post_id):
    return {"id": post_id, "title": post_id, "description": "d", "release_asset": f"{post_id}.mp4"}


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.media = self.root / "media"
        self.media.mkdir()

    def registry(self, posts, **app):
        entry = {
            "slug": "app-a", "name": "App A", "queue": "queues/app-a.json", "state_dir": "state/app-a",
            "youtube": {"channel_id": "UC1"}, "footage_hooks": ["hook"], "cadence": CADENCE,
            "brand": {"title": "GAME", "cta": "GET IT"}, "sources": {"default": "base.mp4"},
            "bot": {"repo": "o/game", "recorder": "recipes", "sparse_paths": ["font.ttf", "music.mp3"]},
        }
        entry.update(app)
        (self.root / "queues").mkdir(exist_ok=True)
        (self.root / "queues" / "app-a.json").write_text(json.dumps({"posts": posts}), encoding="utf-8")
        path = self.root / "apps.json"
        path.write_text(json.dumps({"apps": {"app-a": entry}}), encoding="utf-8")
        return path


class PlanTests(Workspace):
    def test_fresh_stock_stops_recording(self):
        path = self.registry([finished(f"c{n}") for n in range(36)])
        self.assertEqual(gameplay.recording_plan(path, NOW), [])

    def test_shortfall_is_recorded(self):
        entry = gameplay.recording_plan(self.registry([finished(f"c{n}") for n in range(30)]), NOW)[0]
        self.assertEqual((entry["slug"], entry["count"], entry["repo"]), ("app-a", 6, "o/game"))
        self.assertEqual(entry["sparse_paths"], "font.ttf\nmusic.mp3")

    def test_recycled_clips_do_not_count_as_stock(self):
        entry = gameplay.recording_plan(self.registry([recipe(f"c{n}") for n in range(50)]), NOW)[0]
        self.assertEqual(entry["count"], gameplay.MAX_CLIPS_PER_RUN)

    def test_switched_off_app_is_recorded_only_when_named(self):
        path = self.registry([], enabled=False)
        self.assertEqual(gameplay.recording_plan(path, NOW), [])
        self.assertEqual(gameplay.recording_plan(path, NOW, "all"), [])
        self.assertEqual(len(gameplay.recording_plan(path, NOW, "app-a")), 1)

    def test_app_without_a_bot_is_skipped(self):
        self.assertEqual(gameplay.recording_plan(self.registry([], bot=None), NOW), [])


class PlayTests(Workspace):
    def _player(self):
        folder = self.root / "Game.app" / "Contents" / "MacOS"
        folder.mkdir(parents=True)
        (folder / "game").touch()
        return self.root / "Game.app"

    def test_the_game_runs_without_network(self):
        runner = mock.Mock(return_value=types.SimpleNamespace(returncode=0))
        gameplay.play(self._player(), self.root / "raw", 3, 9, runner=runner)
        cmd = runner.call_args.args[0]
        self.assertEqual(cmd[:2], ["sandbox-exec", "-p"])
        self.assertIn("deny network*", cmd[2])
        self.assertEqual(cmd[cmd.index("-botClips") + 1], "3")

    def test_a_failed_run_reports_the_game_log(self):
        (self.root / "raw.log").write_text("[BOT] no run lasted long enough", encoding="utf-8")
        runner = mock.Mock(return_value=types.SimpleNamespace(returncode=1))
        with self.assertRaisesRegex(RuntimeError, "no run lasted long enough"):
            gameplay.play(self._player(), self.root / "raw", 1, 1, runner=runner)


class RecordTests(Workspace):
    def _record(self, path, count=2, **kwargs):
        def film(player, output, wanted, seed, extra=()):
            Path(output).mkdir(parents=True)
            for n in range(wanted):
                (Path(output) / f"clip{n:03d}.mp4").touch()
                (Path(output) / f"clip{n:03d}.txt").write_text("Mission 7", encoding="utf-8")

        def render(pack, post, out, cycle=0):
            self.assertTrue((Path(pack["root"]) / post["source"]).is_file())
            Path(out).touch()

        with mock.patch.object(gameplay, "play", side_effect=film), \
                mock.patch.object(gameplay, "render_short", side_effect=render), \
                mock.patch.object(gameplay, "upload_clips") as upload, \
                mock.patch.object(gameplay, "delete_videos") as delete:
            posts = gameplay.record(
                path, "app-a", "Game.app", count, 5, "o/engine", media_root=str(self.media), now=NOW, **kwargs
            )
        return posts, upload, delete

    def test_recorded_clips_join_the_queue_as_finished_videos(self):
        path = self.registry([recipe("hook"), recipe("other")])
        posts, upload, _ = self._record(path)
        self.assertEqual([p["id"] for p in posts], ["bot-app-a-5-001", "bot-app-a-5-002"])
        self.assertEqual(len({p["title"] for p in posts}), 2)
        for post in posts:
            self.assertEqual((post["release_tag"], post["github_repo"]), (gameplay.CLIP_RELEASE, "o/engine"))
            self.assertIn("Mission 7", post["title"])
            self.assertNotIn("segments", post)
            self.assertNotIn("source", post)
        self.assertEqual([v.name for v in upload.call_args.args[0]], [p["release_asset"] for p in posts])
        merged = load_registered_pack(path, "app-a", include_bot_posts=True)["queue"]["posts"]
        self.assertEqual(len(merged), 4)
        self.assertEqual(len(load_registered_pack(path, "app-a")["queue"]["posts"]), 2)
        self.assertEqual(lint_registry(path)[1], [])
        self.assertEqual(list(self.media.iterdir()), [])

    def test_test_recordings_are_never_queued_or_uploaded(self):
        path = self.registry([recipe("hook")])
        _, upload, _ = self._record(path, videos=self.root / "out")
        upload.assert_not_called()
        self.assertFalse(bot_queue_path(self.root, "app-a").exists())
        self.assertEqual(len(list((self.root / "out").glob("*.mp4"))), 2)

    def test_hooks_can_live_outside_the_queue(self):
        path = self.registry([], footage_hooks=None, bot={
            "repo": "o/game", "recorder": "recipes", "sparse_paths": [], "templates": "queues/hooks.json",
        })
        (self.root / "queues" / "hooks.json").write_text(json.dumps({"posts": [recipe("h1")]}), encoding="utf-8")
        posts, _, _ = self._record(path, count=1)
        self.assertEqual(posts[0]["title"], "Hook h1 - Mission 7 #Shorts")

    def test_posted_videos_are_deleted_and_old_entries_dropped(self):
        def entry(post_id, days):
            return {"post_id": post_id, "target": "youtube", "published_at": (NOW - timedelta(days=days)).isoformat()}

        posts = [finished("new"), finished("today"), finished("week"), dict(finished("done"), video_deleted=True),
                 dict(finished("old"), video_deleted=True)]
        history = [entry("today", 0), entry("week", 7), entry("done", 9), entry("old", 31)]
        keep, stale = gameplay.tidy_posted(posts, history, NOW)
        self.assertEqual([p["id"] for p in keep], ["new", "today", "week", "done"])
        self.assertEqual(stale, ["week.mp4"])


class PuzzleTests(unittest.TestCase):
    def test_new_puzzles_alternate_language_and_never_repeat_a_title(self):
        words = {lang: {"calm": ["Relax"]} for lang in ("en", "ja")}
        catalogue = types.SimpleNamespace(
            NEW_LINES=(7, 18), HOOKS=words, NEW_HOOKS=words, TITLES=words, TAGS={"en": ["a"], "ja": ["b"]},
            NEW_FORMATS={"calm": [{"lead": 1.0, "draw": 2.0}]}, BACKDROPS=3, REWARD_SCENES=2, AFFIRMATIONS=2,
            suitable_stages=lambda fewest, most: [(1, 3), (1, 4)], describe=lambda clip: "text",
        )
        clips = gameplay.puzzle_clips(catalogue, "neon", [{"title": "Relax Stage 1-3 #Shorts"}], 2, 4)
        self.assertEqual([c["language"] for c in clips], ["en", "ja"])
        self.assertEqual(clips[0]["title"], "Relax Stage 1-4 #Shorts")
        self.assertEqual(clips[0]["id"], "bot-neon-4-001")


class DiagnosisTests(unittest.TestCase):
    def _diagnose(self, posts):
        config = {"slug": "a", "name": "A", "bot": {"repo": "o/game"}}
        cfg = resolve_pace_config({"cadence": CADENCE})
        state = {"rate": 4, "ceiling": 8, "since": NOW.isoformat(), "paused": None, "events": [], "posts": []}
        return diagnose_app(config, {"posts": posts}, [], [], [NOW], state, cfg, [], NOW)

    def test_the_bot_fixes_a_footage_shortage_by_itself(self):
        result = self._diagnose([recipe(f"c{n}") for n in range(9)])
        self.assertEqual((result["kind"], result["needs_you"]), ("footage", False))

    def test_running_dry_means_the_bot_is_broken(self):
        result = self._diagnose([])
        self.assertEqual((result["kind"], result["needs_you"]), ("out_of_clips", True))
        self.assertIn("Record Gameplay", result["fix"])

    def test_finished_clips_dilute_reuse(self):
        self.assertEqual(footage_summary([recipe("a"), recipe("b")])["reuse"], 2.0)
        self.assertEqual(footage_summary([recipe("a"), recipe("b"), finished("c"), finished("d")])["reuse"], 1.3)


class RegisteredBotTests(unittest.TestCase):
    def test_every_registered_app_has_a_bot_or_brings_its_own_clips(self):
        apps = json.loads((ENGINE_ROOT / "apps.json").read_text(encoding="utf-8"))["apps"]
        for slug, app in apps.items():
            with self.subTest(slug):
                if "bot" not in app:
                    self.assertTrue(app["queue"]["github_release"] and app["media"]["github_release"])
                    continue
                self.assertIn(app["bot"]["recorder"], gameplay.RECORDERS)
                self.assertTrue((ENGINE_ROOT / "bots" / "unity" / bot_build.GAMES[slug]["bot"]).is_file())

    def test_real_time_clocks_follow_filmed_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "A.cs"
            source.write_text("a += Time.unscaledDeltaTime; b = Time.unscaledTime;", encoding="utf-8")
            bot_build.use_game_time(Path(tmp))
            self.assertEqual(source.read_text(encoding="utf-8"), "a += (1f / 30f); b = (Time.frameCount / 30f);")


if __name__ == "__main__":
    unittest.main()
