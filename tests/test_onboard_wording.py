import unittest

from engine import onboard


class WordingTests(unittest.TestCase):
    """The owner pressed both buttons and got a list of channels, because the first one promised to create one."""

    def page(self, handle="ballplunge"):
        client = {"client_id": "c", "client_secret": "s"}
        return onboard.ConnectPage("ball-plunge", "Ball Plunge", handle, client, {}, "http://127.0.0.1:1").answer("")

    def test_the_first_button_says_what_it_opens_and_what_to_press_there(self):
        page = self.page()
        self.assertIn(">1. Open my list of channels</a>", page)
        self.assertLess(page.index("Press <b>Create a channel</b>"), page.index("1. Open my list of channels"))

    def test_the_second_step_waits_for_the_first(self):
        self.assertIn("Only once the channel exists", self.page())

    def test_a_taken_handle_does_not_stop_the_owner(self):
        self.assertIn("or a similar one if it is taken", self.page())
        self.assertNotIn("handle", self.page(None).split("2. Allow posting to it")[0].split("</style>")[1])


if __name__ == "__main__":
    unittest.main()
