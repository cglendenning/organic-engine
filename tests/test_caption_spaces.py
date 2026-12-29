import unittest
from unittest import mock

from engine import render


class FakeFont:
    def __init__(self, space):
        self.space = space

    def getlength(self, text):
        return self.space * len(text)


class CaptionSpaceTests(unittest.TestCase):
    def spaced(self, width):
        with mock.patch.object(render, "_load_font", return_value=FakeFont(width)):
            return render.space_words("font.ttf", "MEET MS. CEO")

    def test_a_font_with_narrow_spaces_gets_wider_ones(self):
        self.assertEqual(self.spaced(13), "MEET  MS.  CEO")

    def test_a_normal_font_is_left_alone(self):
        self.assertEqual(self.spaced(25), "MEET MS. CEO")


if __name__ == "__main__":
    unittest.main()
