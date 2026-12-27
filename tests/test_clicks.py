import io
import unittest
import urllib.error
from datetime import date

from engine.clicks import open_store_links, read_clicks, summarize_clicks

TODAY = date(2026, 12, 27)
NAMES = {"a": "Alpha", "b": "Beta", "c": "Gamma"}


class ClickTests(unittest.TestCase):
    def test_the_last_seven_days_are_set_beside_the_seven_before(self):
        clicks = summarize_clicks({
            "2026-12-27__a__youtube__ios": 2, "2026-12-21__b__threads__android": 5,
            "2026-12-20__a__youtube__ios": 7, "2026-12-14__a__youtube__ios": 1, "2026-12-13__a__youtube__ios": 90,
        }, NAMES, TODAY)
        self.assertEqual((clicks["this_week"], clicks["week_before"]), (7, 8))

    def test_games_and_channels_go_by_clicks_and_a_game_without_any_still_shows(self):
        clicks = summarize_clicks({
            "2026-12-27__a__youtube__ios": 2, "2026-12-27__a__youtube__android": 1, "2026-12-26__b__threads__ios": 5,
        }, NAMES, TODAY)
        self.assertEqual([(app["name"], app["clicks"]) for app in clicks["apps"]], [("Beta", 5), ("Alpha", 3), ("Gamma", 0)])
        self.assertEqual(clicks["channels"], [{"name": "Threads", "clicks": 5}, {"name": "YouTube", "clicks": 3}])

    def test_a_game_nobody_registered_is_not_counted(self):
        self.assertEqual(summarize_clicks({"2026-12-27__junk__youtube__ios": 9}, NAMES, TODAY)["this_week"], 0)

    def test_only_store_pages_that_open_are_offered(self):
        def urlopen(request, timeout):
            if "gone" in request.full_url:
                raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
            if "down" in request.full_url:
                raise urllib.error.URLError("no answer")
            return io.BytesIO(b"")

        games = open_store_links([
            ("a", {"name": "Alpha", "store_links": {"ios": "https://s/gone", "android": "https://s/ok"}}),
            ("b", {"name": "Beta", "store_links": {"ios": "https://s/down"}}), ("c", {"name": "Gamma"}),
        ], urlopen)
        self.assertEqual(games, {
            "a": {"name": "Alpha", "android": "https://s/ok"}, "b": {"name": "Beta", "ios": "https://s/down"},
            "c": {"name": "Gamma"}})

    def test_counts_are_read_by_document(self):
        reply = b'[{"document": {"name": "x/y/2026-12-27__a__youtube__ios", "fields": {"n": {"integerValue": "4"}}}}, {"readTime": "t"}]'
        counts = read_clicks("p", "t", TODAY, lambda request, timeout: io.BytesIO(reply))
        self.assertEqual(counts, {"2026-12-27__a__youtube__ios": 4})


if __name__ == "__main__":
    unittest.main()
