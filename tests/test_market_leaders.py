import json
import unittest

from engine import market


def get(url):
    if "customerreviews" in url:
        return json.dumps({"feed": {"entry": [
            {"im:rating": {"label": stars}, "content": {"label": text}} for stars, text in (("5", "So calming"), ("1", "Too many ads"))]}})
    return json.dumps({"results": [{"trackId": 7, "artistName": "Big Maker", "releaseDate": "2021-02-25T00:00:00Z",
                                    "description": "Match and decorate"}]})


class LeaderTests(unittest.TestCase):
    def test_a_top_earner_is_described_by_rank_play_prices_and_reviews(self):
        found = market.leaders(["7", "404"], get)
        self.assertEqual([g["id"] for g in found], ["7"])
        today = {"charts": {"grossing": ["5", "7"]}, "leaders": found, "offers": {"7": [["Coins", "$1.99"]]},
                 "games": {"7": {"name": "Royal", "genres": ["Puzzle"], "ratings": 10, "stars": 4.7}}}
        rows = []
        market._add_leaders(lambda text, *_: rows.append(text), today)
        for part in ("Top earner 2 of every kind: Royal by Big Maker, out since 2021-02-25", "Match and decorate",
                     "Coins $1.99", "like it: So calming", "do not: Too many ads"):
            self.assertIn(part, rows[0])

    def test_evidence_saved_before_leaders_existed_still_works(self):
        rows = []
        market._add_leaders(lambda text, *_: rows.append(text), {"charts": {"grossing": []}, "games": {}, "offers": {}})
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
