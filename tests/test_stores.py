import json
import subprocess
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from bots import build as bots
from engine import gameplay, stores
from engine.registry import load_registered_pack
from engine.store import free_on, name_stores

APPLE, GOOGLE = "https://apps.apple.com/app/id11", "https://play.google.com/store/apps/details?id=com.x.a"
LINKS = {"ios": APPLE, "android": GOOGLE}
GOOGLE_PAGE = '>Updated on</div><div class="x">Dec 29, 2026</div> [[["1.1.0"]],[[[36,"16"]]]]'
NOW = datetime(2026, 12, 30, 1, 0, tzinfo=timezone.utc)


def sells(version, released="2026-12-29T18:00:00Z"):
    return {"version": version, "released": released}


def web(**pages):
    """Stores that answer with `apple`, `page` and `google`; a missing one is not found, an error is raised."""
    def get(url):
        name = "apple" if "itunes" in url else "page" if "apps.apple" in url else "google"
        found = pages.get(name)
        if isinstance(found, Exception):
            raise found
        if found is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return json.dumps({"results": found}) if name == "apple" else found
    return get


def check(get, known=None, links=LINKS):
    return stores.check([("a", {"store_links": links})], {"a": known} if known is not None else {}, get)


class ReadingTests(unittest.TestCase):
    def test_both_stores_say_what_they_sell(self):
        apple = [{"version": "1.0.1", "currentVersionReleaseDate": "2026-12-29T23:33:10Z"}]
        self.assertEqual(check(web(apple=apple, google=GOOGLE_PAGE)), {"a": {
            "ios": sells("1.0.1", "2026-12-29T23:33:10Z"), "android": sells("1.1.0", "2026-12-30T08:00:00Z")}})

    def test_a_store_without_the_game_is_left_out(self):
        self.assertEqual(check(web(apple=[], google=GOOGLE_PAGE)), {"a": {"android": sells("1.1.0", "2026-12-30T08:00:00Z")}})
        self.assertEqual(check(web(apple=[])), {"a": {}})

    def test_a_page_that_just_opened_counts_before_its_version_is_listed(self):
        self.assertEqual(check(web(apple=[], page="open"))["a"], {"ios": {"version": None, "released": None}})

    def test_a_store_that_does_not_answer_keeps_its_last_answer(self):
        known = {"ios": sells("1.0"), "android": sells("1.0")}
        with mock.patch("builtins.print"):
            self.assertEqual(check(web(apple=urllib.error.URLError("down"), google=OSError("down")), known)["a"], known)

    def test_a_stale_copy_does_not_bring_an_old_version_back(self):
        known = {"ios": sells("2.1.0")}
        stale = [{"version": "2.0.9", "currentVersionReleaseDate": "2026-12-01T00:00:00Z"}]
        self.assertEqual(check(web(apple=stale), known, {"ios": APPLE})["a"], known)

    def test_a_game_without_store_pages_is_not_judged(self):
        self.assertEqual(check(web(), links={}), {})


class MisfitTests(unittest.TestCase):
    def test_a_clip_must_show_a_version_players_can_get(self):
        live = {"ios": sells("3.1.1"), "android": sells("3.1.10")}
        self.assertIn("shows version 3.2", stores.misfit({"version": "3.2"}, live))
        for version in ("3.1.10", "3.1.9", None):
            self.assertIsNone(stores.misfit({"version": version}, live))

    def test_a_clip_must_not_name_a_store_without_the_game(self):
        live = {"android": sells("1.1.0")}
        self.assertEqual(stores.misfit({"stores": ["android", "ios"]}, live), "it says the game is on the App Store")
        self.assertIsNone(stores.misfit({"stores": ["android"]}, live))

    def test_nothing_is_posted_for_a_game_no_store_has(self):
        self.assertEqual(stores.misfit({}, {}), "no store has the game")
        self.assertIsNone(stores.misfit({"version": "9"}, None))

    def test_captions_name_the_stores_that_have_the_game(self):
        self.assertEqual(name_stores({"cta": "{free_on}"}, LINKS), {"cta": "FREE ON IOS & ANDROID"})
        self.assertEqual(name_stores(["{free_on}"], {"android": GOOGLE}), ["FREE ON GOOGLE PLAY"])
        self.assertEqual((free_on({"ios": APPLE}), free_on({})), ("Free on the App Store", "Play free"))


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.registry = self.root / "apps.json"
        self.save("apps.json", {"apps": {"a": {
            "slug": "a", "name": "A", "queue": "queues/a.json", "state_dir": "state/a", "store_links": LINKS,
            "brand": {"cta": "{free_on}"}, "bot": {"repo": "o/a", "recorder": "fake", "sparse_paths": []},
            "cadence": {"adaptive": {"enabled": True, "rates": [2, 4], "start_rate": 4, "stock_days": 3}},
        }}})
        self.save("queues/a.json", {"posts": []})

    def save(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def stock(self, version, names, live, sent=()):
        clips = [{"id": f"c{n}", "title": f"c{n}", "description": "d", "release_asset": f"c{n}.mp4",
                  "release_tag": "gameplay-clips", "build": "b", "version": version, "stores": names} for n in range(18)]
        self.save("queues/bot/a.json", {"build": "b", "version": version, "stores": names, "posts": clips})
        self.save("state/a/history.json", [{"post_id": i, "target": "youtube", "published_at": NOW.isoformat()} for i in sent])
        self.save("state/stores.json", {"a": live})

    def pack(self, **kwargs):
        return load_registered_pack(self.registry, "a", include_bot_posts=True, **kwargs)

    def test_clips_ahead_of_the_stores_wait_and_more_of_them_are_not_recorded(self):
        self.stock("3.1.2", ["ios"], {"ios": sells("3.1.1")}, sent=["c0"])
        self.assertEqual([p["id"] for p in self.pack()["queue"]["posts"]], ["c0"])
        self.assertIn("On hold", self.pack()["store_report"])
        self.assertEqual(gameplay.recording_plan(self.registry, NOW), [])
        self.assertEqual(len(gameplay.recording_plan(self.registry, NOW, "a", restock=True)), 1)

    def test_clips_go_out_once_the_store_has_their_version(self):
        self.stock("3.1.2", ["ios"], {"ios": sells("3.1.2")})
        self.assertEqual(len(self.pack()["queue"]["posts"]), 18)
        self.assertEqual(self.pack()["store_report"], "Clips show 3.1.2. On sale: the App Store (3.1.2).")

    def test_the_game_is_only_said_to_be_where_it_is(self):
        self.stock("1.0", ["android"], {"android": sells("1.0")})
        config = self.pack()["config"]
        self.assertEqual((config["store_links"], config["brand"]["cta"]), ({"android": GOOGLE}, "FREE ON GOOGLE PLAY"))

    def replace(self):
        apps = [("a", json.loads(self.registry.read_text())["apps"]["a"])]
        return stores.outdated_claims(self.root, apps, stores.load(self.root))

    def test_a_second_store_keeps_the_waiting_clips(self):
        self.stock("1.0", ["android"], {"android": sells("1.0"), "ios": sells("1.0")})
        self.assertEqual(self.replace(), [])
        self.assertEqual(len(self.pack()["queue"]["posts"]), 18)
        saved = self.record_one()
        self.assertEqual((saved["posts"][-1]["stores"], saved["posts"][-1]["version"]), (["android", "ios"], "1.0"))
        self.assertFalse(any("retired_at" in p for p in saved["posts"]))

    def test_a_store_the_game_left_brings_new_clips_and_only_once(self):
        self.stock("1.0", ["android", "ios"], {"android": sells("1.0")})
        self.assertEqual(self.replace(), ["a"])
        saved = self.record_one()
        self.assertEqual(self.replace(), [])
        self.assertEqual(saved["posts"][-1]["stores"], ["android"])
        self.assertTrue(all("retired_at" in p for p in saved["posts"][:-1]))

    def record_one(self):
        fresh = {"id": "new", "title": "new", "description": "d", "release_asset": "new.mp4"}
        with mock.patch.dict(gameplay.RECORDERS, fake=lambda *args: [dict(fresh)]), \
                mock.patch.object(gameplay, "upload_clips"), mock.patch.object(gameplay, "delete_videos"), \
                mock.patch.object(gameplay.bot_history, "add_run"):
            gameplay.record(self.registry, "a", "Game.app", 1, 5, "o/engine", now=NOW, build="b", version="1.0")
        return json.loads((self.root / "queues/bot/a.json").read_text())

    def test_clips_of_an_unreleased_version_need_another_bot_first(self):
        self.stock("2.0", ["android", "ios"], {"android": sells("1.0")})
        self.assertEqual(self.replace(), [])

    def test_store_held_app_shows_waiting_status_not_warning(self):
        from engine.dashboard import collect_dashboard_data

        self.stock("2.0", ["ios"], {"ios": sells("1.2")})
        data = collect_dashboard_data(registry_path=str(self.registry), now=NOW)
        app = data["apps"][0]
        self.assertEqual(app["status"], "waiting")
        self.assertIn("18 clips ready", app["status_reason"])
        self.assertIn("v2.0", app["status_reason"])
        self.assertFalse(app["stock"]["low_stock"])
        self.assertEqual(app["stock"]["held_for_store"], 18)
        self.assertEqual(data["summary"]["attention_apps"], 0)
        self.assertEqual(data["volume"]["kind"], "store_hold")
        self.assertFalse(data["volume"]["needs_you"])

    def test_real_low_stock_warning_explains_why(self):
        from engine.dashboard import collect_dashboard_data

        clips = [{"id": f"c{n}", "title": f"c{n}", "description": "d", "release_asset": f"c{n}.mp4",
                  "release_tag": "gameplay-clips", "build": "b", "version": "1.2", "stores": ["ios"]} for n in range(3)]
        self.save("queues/bot/a.json", {"build": "b", "version": "1.2", "stores": ["ios"], "posts": clips})
        self.save("state/stores.json", {"a": {"ios": sells("1.2")}})
        data = collect_dashboard_data(registry_path=str(self.registry), now=NOW)
        app = data["apps"][0]
        self.assertEqual(app["status"], "warning")
        self.assertEqual(app["status_reason"], "Low stock: 3 clips left")


class ReleaseTests(unittest.TestCase):
    """The game is a real repository, so the git rules are tested and not imitated."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.games = Path(tmp.name)
        self.origin, self.checkout = self.games / "origin.git", self.games / "renamed-folder"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.checkout)], check=True)
        self.first = self.commit("1.0", "2026-12-01")
        self.sold = self.commit("1.0", "2026-12-05")
        self.later = self.commit("1.0", "2026-12-20")
        self.next = self.commit("1.1", "2026-12-25")
        subprocess.run(["git", "clone", "-q", "--bare", str(self.checkout), str(self.origin)], check=True)
        bots.git(self.checkout, "remote", "add", "origin", str(self.origin))
        self.game = {"project": "."}

    def commit(self, version, day):
        settings = self.checkout / "ProjectSettings" / "ProjectSettings.asset"
        settings.parent.mkdir(exist_ok=True)
        settings.write_text(f"  bundleVersion: {version}\n  made: {day}\n", encoding="utf-8")
        git = ["git", "-C", str(self.checkout), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "add", "-A"], check=True)
        when = f"{day}T12:00:00+0000"
        subprocess.run([*git, "commit", "-qm", day], check=True, env={
            "PATH": "/usr/bin:/bin:/opt/homebrew/bin", "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})
        return bots.git(self.checkout, "rev-parse", "HEAD")

    def update(self, built, live):
        found = bots.update_since(self.checkout, self.game, built, live)
        return found and found[0]

    def test_the_bot_plays_what_the_stores_sell_and_not_later_work(self):
        self.assertEqual(self.update(self.next, {"ios": sells("1.0", "2026-12-10T00:00:00Z")}), self.sold)
        self.assertIsNone(self.update(self.sold, {"ios": sells("1.0", "2026-12-10T00:00:00Z")}))

    def test_a_new_version_on_sale_is_followed(self):
        live = {"ios": sells("1.0", "2026-12-10T00:00:00Z"), "android": sells("1.1", "2026-12-26T00:00:00Z")}
        self.assertEqual(self.update(self.sold, live), self.next)

    def test_a_version_that_is_not_on_main_changes_nothing(self):
        with mock.patch("builtins.print"):
            self.assertIsNone(self.update(self.sold, {"ios": sells("7.0")}))

    def test_a_renamed_folder_is_still_found(self):
        bots.git(self.checkout, "remote", "set-url", "origin", "https://github.com/o/game.git")
        self.assertEqual(bots.find_checkout(self.games, "old-name", "o/game"), self.checkout)
        self.assertEqual(bots.find_checkout(self.games, "old-name", "o/gam"), self.games / "old-name")


if __name__ == "__main__":
    unittest.main()
