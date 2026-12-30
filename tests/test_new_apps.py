import json
import unittest
from datetime import datetime, timezone

from engine import new_apps

NOW = datetime(2026, 12, 30, 1, 0, tzinfo=timezone.utc)
PLAY = "https://play.google.com/store/apps/details?id="
KNOWN = [("sky-swirl", {"name": "Sky Swirl", "store_links": {"ios": "https://apps.apple.com/app/id1", "android": PLAY + "com.x.sky"}}),
         ("cliff-roller", {"name": "Cliff Roller", "store_links": {"android": PLAY + "com.x.cliff"}})]


def apple(number, name, released="2026-12-20T00:00:00Z", kind="Games"):
    return {"trackId": number, "trackName": name, "primaryGenreName": kind, "currentVersionReleaseDate": released}


def google(name, updated="Dec 20, 2026", kind="GAME_ARCADE"):
    return (f'{{"name":{json.dumps(name)},"applicationCategory":"{kind}"}} [[["1.0.0"]]] '
            f'>Updated on</div><div class="x">{updated}</div>')


def find(apps=(), packages=None):
    packages = packages or {}
    opened = []

    def get(url):
        if "itunes" in url:
            return json.dumps({"results": [{"artistName": "x"}, *apps]})
        if "/developer?" in url:
            return " ".join(f"/store/apps/details?id={package}" for package in packages)
        package = url.split("id=")[1].split("&")[0]
        opened.append(package)
        return packages[package]
    return new_apps.find(KNOWN, NOW, get), opened


class NewAppTests(unittest.TestCase):
    def test_a_new_game_is_found_once_with_both_of_its_stores(self):
        found, _ = find([apple(9, "Ball Plunge")], {"com.x.ball": google("Ball Plunge")})
        self.assertEqual(found, [{"slug": "ball-plunge", "name": "Ball Plunge", "store_links": {
            "ios": "https://apps.apple.com/app/id9", "android": PLAY + "com.x.ball"}}])

    def test_an_update_in_one_store_is_enough(self):
        found, _ = find([apple(9, "Ball Plunge", "2023-05-05T00:00:00Z")], {"com.x.ball": google("Ball Plunge")})
        self.assertEqual(sorted(found[0]["store_links"]), ["android", "ios"])

    def test_games_nobody_touches_and_other_apps_are_left_alone(self):
        found, _ = find([apple(8, "Bike Jump", "2018-08-06T00:00:00Z"), apple(7, "Graphs", kind="Education")],
                        {"com.x.shop": google("Shop", kind="SHOPPING"), "com.x.old": google("Old", "Jan 12, 2021")})
        self.assertEqual(found, [])

    def test_a_game_the_engine_has_is_never_new(self):
        found, opened = find([apple(1, "Sky Swirl"), apple(5, "Cliff Roller: Noir")], {"com.x.sky": google("Sky Swirl")})
        self.assertEqual((found, opened), ([], []))

    def test_a_long_title_is_shortened_and_odd_characters_survive(self):
        self.assertEqual(new_apps.slug_of("Skyline CEO: Suit & Swing"), "skyline-ceo")
        found, _ = find(packages={"com.x.q": google('Say "Hi" & Go')})
        self.assertEqual((found[0]["name"], found[0]["slug"]), ('Say "Hi" & Go', "say-hi-go"))

    def test_an_answered_question_is_not_asked_again(self):
        games = [{"slug": "a"}, {"slug": "b"}, {"slug": "c"}]
        self.assertEqual(new_apps.unanswered(games, {"a": True, "b": False}), [{"slug": "c"}])


if __name__ == "__main__":
    unittest.main()
