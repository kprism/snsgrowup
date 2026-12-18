import importlib.util
import pathlib
import unittest

spec = importlib.util.spec_from_file_location("selector", pathlib.Path(__file__).with_name("select-ci-tests.py"))
selector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selector)


class SelectionTests(unittest.TestCase):
    def test_channel(self):
        result = selector.choose(["social_channels/views.py", "templates/social_channels/account_list.html"])
        self.assertIn("social_channels", result)
        self.assertIn("publishing", result)
        self.assertIn("growth", result)
        self.assertNotIn("press_accounts", result)

    def test_content(self):
        result = selector.choose(["contents/views.py"])
        self.assertIn("contents", result)
        self.assertIn("publishing", result)
        self.assertNotIn("social_channels", result)

    def test_global_or_unknown(self):
        for path in ["config/settings.py", "requirements.txt", "templates/base.html",
                     "social_channels/migrations/0010_test.py", "unknown/file.py",
                     ".github/workflows/production.yml", "accounts/models.py"]:
            self.assertEqual(selector.choose([path]), [], path)

    def test_docs_only(self):
        self.assertEqual(selector.choose(["README.md"]), [selector.SMOKE])


if __name__ == "__main__":
    unittest.main()
