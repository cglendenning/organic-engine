import json
import unittest
from datetime import datetime, timezone

from engine import market

NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)


def game(app_id):
    return {"wrapperType": "software", "trackId": app_id, "artistId": app_id, "artistName": "Maker", "trackName": f"Game {app_id}",
            "releaseDate": "2026-12-01T00:00:00Z", "userRatingCount": 7, "averageUserRating": 4.5}


def get(url):
    if "/rss/customerreviews" in url:
        return json.dumps({"feed": {}})
    if "/rss/" in url:
        ids = [1] if "genre=7016/" in url else [9, 2] if "genre=7012/" in url else []
        return json.dumps({"feed": {"entry": [{"id": {"attributes": {"im:id": str(i)}}} for i in ids]}})
    return json.dumps({"results": [game(1), game(2)]}) if "lookup" in url else ""


class SizeTests(unittest.TestCase):
    """A top place in a small genre must not look bigger than a lower place in a large one."""

    def test_games_on_the_overall_chart_come_before_leaders_of_small_genres(self):
        self.assertEqual([g["name"] for g in market.breakouts(NOW, get)["games"]], ["Game 1", "Game 2"])
        self.assertEqual([g["name"] for g in market.breakouts(NOW, get, ["8", "2"])["games"]], ["Game 2", "Game 1"])

    def test_facts_say_how_big_each_genre_and_game_really_is(self):
        rows, today = [], {"charts": {"grossing": ["8", "2"]}, "games": {"8": {"genres": ["Puzzle"]}, "2": {"genres": ["Puzzle"]}}}
        market._add_breakouts(lambda text, *_: rows.append(text), market.breakouts(NOW, get, ["8", "2"]), "2026-12-26", today)
        text = "\n".join(rows)
        self.assertRegex(text, r"Puzzle: .* 2 of the 2 top-grossing games of every kind carry this genre")
        self.assertRegex(text, r"Sports: .* 0 of the 2 top-grossing games of every kind carry this genre")
        self.assertRegex(text, r"Game 2 .* it ranks 2 by earnings")
        self.assertRegex(text, r"Game 1 .* not among the 2 top-grossing games of every kind")


if __name__ == "__main__":
    unittest.main()
