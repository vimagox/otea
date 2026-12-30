import unittest

from otea.fetch import USER_AGENT


class UserAgentTest(unittest.TestCase):
    def test_names_otea_without_a_url(self):
        self.assertTrue(USER_AGENT.startswith("otea/"))
        self.assertNotIn("://", USER_AGENT)


if __name__ == "__main__":
    unittest.main()
