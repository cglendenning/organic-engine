import json
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

from engine import onboard
from engine.config import load_json, save_json
from engine.learning import resolve_learning_config
from engine.pace import resolve_pace_config
from engine.registry import lint_registry
from engine.youtube import ChannelMismatchError

SETTINGS = """PlayerSettings:
  productName: Cozy Test
  applicationIdentifier:
    Android: com.example.cozy
    Standalone: unity.Maker.Cozy Test
    iPhone: com.example.cozyios
  buildNumber:
    iPhone: 1
"""
GAME = {"slug": "cozy-test", "name": "Cozy Test", "repo": "owner/cozy-test", "ios": "com.example.cozyios",
        "android": "com.example.cozy"}
CLIENT = {"client_id": "id", "client_secret": "secret"}
PATTERN = {
    "slug": "old", "name": "Old Game", "youtube": {"channel_id": "UCold"}, "learning": {"policy": "thompson"},
    "cadence": {"repeat_policy": "never", "adaptive": {
        "enabled": True, "spread": True, "rates": [2, 4, 8, 16, 24], "start_rate": 4, "slots": [{"cron": "1 1 * * *", "order": 1}]}},
}


def missing(url):
    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)


class FakeYouTube:
    def __init__(self, channel_id, title):
        self.channel_id, self.title = channel_id, title

    def get_channel(self):
        return {"id": self.channel_id}

    def get(self, *_, **__):
        return {"items": [{"snippet": {"title": self.title}}]}


class OnboardTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.registry = self.root / "apps.json"
        save_json(self.registry, {"schema_version": 1, "apps": {"old": PATTERN}})

    def entry(self):
        return load_json(self.registry, None)["apps"].get("cozy-test")

    def patch(self, name, value):
        patcher = mock.patch.object(onboard, name, value)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_the_game_folder_already_says_everything_needed(self):
        folder = self.root / "cozy-test"
        (folder / "ProjectSettings").mkdir(parents=True)
        (folder / "ProjectSettings" / "ProjectSettings.asset").write_text(SETTINGS, encoding="utf-8")
        self.patch("run", lambda *_, **__: "https://github.com/owner/cozy-test.git")
        self.assertEqual(onboard.read_game(folder), GAME)

    def test_a_game_with_no_project_yet_is_named_after_its_folder(self):
        (self.root / "cozy-test").mkdir()
        self.patch("run", lambda *_, **__: "git@github.com:owner/cozy-test.git")
        game = onboard.read_game(self.root / "cozy-test")
        self.assertEqual((game["name"], game["repo"], game["ios"]), ("Cozy Test", "owner/cozy-test", None))

    def test_store_links_are_found_and_an_unreleased_game_has_none(self):
        def released(url):
            return json.dumps({"results": [{"trackId": 42}]}) if "itunes" in url else "page"
        self.assertEqual(onboard.find_store_links(GAME, released), {
            "ios": "https://apps.apple.com/app/id42", "android": "https://play.google.com/store/apps/details?id=com.example.cozy"})
        self.assertEqual(onboard.find_store_links(GAME, lambda u: json.dumps({"results": []}) if "itunes" in u else missing(u)), {})

    def test_an_unreachable_store_is_not_mistaken_for_an_unreleased_game(self):
        def broken(url):
            raise urllib.error.HTTPError(url, 503, "Unavailable", {}, None)
        with self.assertRaises(urllib.error.HTTPError):
            onboard.find_store_links(dict(GAME, ios=None), broken)

    def test_a_new_game_is_switched_off_and_paced_like_the_others(self):
        onboard.register(self.registry, GAME, {})
        entry = self.entry()
        self.assertFalse(entry["enabled"])
        self.assertEqual(entry["queue"]["github_repo"], "owner/cozy-test")
        pace = resolve_pace_config(entry)
        self.assertEqual((pace["spread"], pace["start_rate"], pace["rates"][-1]), (True, 4, 24))
        self.assertEqual(resolve_learning_config(entry)["policy"], "thompson")
        self.assertEqual(lint_registry(self.registry, app_slug="cozy-test")[1],
                         ["[cozy-test] queue.json must contain a non-empty 'posts' list"])

    def test_running_again_keeps_the_entry_and_adds_new_store_links(self):
        onboard.register(self.registry, GAME, {})
        onboard.update_entry(self.registry, "cozy-test", lambda e, _: dict(e, enabled=True, note="kept"))
        onboard.register(self.registry, GAME, {"ios": "link"})
        self.assertEqual((self.entry()["enabled"], self.entry()["note"], self.entry()["store_links"]), (True, "kept", {"ios": "link"}))

    def test_the_suggested_handle_is_one_that_is_free(self):
        taken = lambda url: "page" if url.endswith("@cozytest") else missing(url)
        self.assertEqual(onboard.suggest_handle("Cozy Test", taken), "cozytestgame")
        self.assertIsNone(onboard.suggest_handle("Cozy Test", lambda url: "page"))

    def test_only_the_games_own_channel_is_accepted(self):
        apps = {"old": PATTERN, "cozy-test": {}}
        onboard.check_channel("cozy-test", "Cozy Test", "UCnew", "cozy test", apps)
        with self.assertRaisesRegex(ChannelMismatchError, "Old Game's channel"):
            onboard.check_channel("cozy-test", "Cozy Test", "UCold", "Cozy Test", apps)
        with self.assertRaisesRegex(ChannelMismatchError, "called Someone, not Cozy Test"):
            onboard.check_channel("cozy-test", "Cozy Test", "UCnew", "Someone", apps)

    def page(self, youtube):
        self.patch("request_youtube_grant", lambda *_: ("refresh", youtube))
        self.saved = []
        self.patch("save_youtube_creds", lambda *args: self.saved.append(args))
        return onboard.ConnectPage("cozy-test", "Cozy Test", "cozytest", CLIENT, {"old": PATTERN}, "http://127.0.0.1:1")

    def test_the_page_shows_both_steps_and_the_name_and_handle_to_enter(self):
        shown = self.page(FakeYouTube("UCnew", "Cozy Test")).answer("")
        for part in ("Create the channel", "Allow posting", "<code>Cozy Test</code>", "<code>cozytest</code>", "state="):
            self.assertIn(part, shown)

    def test_a_right_sign_in_is_saved(self):
        page = self.page(FakeYouTube("UCnew", "Cozy Test"))
        self.assertIn("is connected", page.answer(f"code=c&state={page.state}"))
        self.assertEqual((page.channel_id, self.saved), ("UCnew", [("cozy-test", "id", "secret", "refresh", "UCnew")]))

    def test_a_wrong_channel_forged_or_refused_sign_in_saves_nothing_and_can_be_retried(self):
        page = self.page(FakeYouTube("UCold", "Old Game"))
        for query, message in ((f"code=c&state={page.state}", "choose Cozy Test"), ("code=c&state=forged", "did not start here"),
                               ("code=c", "did not start here"), ("error=access_denied", "access_denied")):
            with self.subTest(query):
                shown = page.answer(query)
                self.assertIn(message, shown)
                self.assertIn("Allow posting", shown)
        self.assertEqual((page.channel_id, self.saved), (None, []))

    def test_the_page_stays_open_until_the_channel_is_connected(self):
        page = self.page(FakeYouTube("UCnew", "Cozy Test"))
        seen = []

        def browse(address):
            def visit():
                shown = urllib.request.urlopen(address, timeout=5).read().decode()
                state = urllib.parse.unquote(shown.split("state=")[1].split('"')[0].split("&")[0])
                seen.append(shown)
                seen.append(urllib.request.urlopen(f"{address}/?" + urllib.parse.urlencode({"code": "c", "state": state}), timeout=5).read().decode())
            self.visitor = threading.Thread(target=visit)
            self.visitor.start()

        self.assertEqual(onboard.connect("cozy-test", "Cozy Test", "cozytest", CLIENT, {}, port=0, open_page=browse), "UCnew")
        self.visitor.join(5)
        self.assertIn("is connected", seen[1])

    def test_set_up_stores_the_permission_then_records_the_channel(self):
        creds = dict(CLIENT, refresh_token="refresh", channel_id="UCnew")
        self.patch("find_store_links", lambda game: {})
        self.patch("missing_secrets", lambda env: list(onboard.SECRETS))
        self.patch("youtube_cred_path", lambda slug: save_json(self.root / "creds.json", creds))
        calls = []
        self.patch("run", lambda *cmd, stdin=None: calls.append((cmd, stdin)) or "")
        onboard.set_up(self.registry, GAME)
        self.assertEqual(self.entry()["youtube"]["channel_id"], "UCnew")
        self.assertFalse(self.entry()["enabled"])
        self.assertIn("environments/cozy-test", " ".join(calls[0][0]))
        self.assertEqual([stdin for _, stdin in calls[1:]], ["id", "secret", "refresh", "UCnew"])
        self.assertFalse(any("secret" == part or "refresh" == part for cmd, _ in calls[1:] for part in cmd[4:]))

    def test_a_missing_environment_means_every_secret_is_missing(self):
        def absent(*_, **__):
            raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 404: Not Found")
        self.patch("run", absent)
        self.assertEqual(onboard.missing_secrets("cozy-test"), list(onboard.SECRETS))

    def test_a_game_is_only_switched_on_when_everything_is_ready(self):
        onboard.register(self.registry, GAME, {})
        ready = [("Registered with the engine", True), ("Clips ready to post", False), ("Switched on", False)]
        self.patch("progress", lambda *_: ready)
        with self.assertRaisesRegex(SystemExit, "clips ready to post"):
            onboard.enable(self.registry, "cozy-test")
        self.assertFalse(self.entry()["enabled"])
        ready[1] = ("Clips ready to post", True)
        onboard.enable(self.registry, "cozy-test")
        self.assertTrue(self.entry()["enabled"])


if __name__ == "__main__":
    unittest.main()
