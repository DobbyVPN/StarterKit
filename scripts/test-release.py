import unittest

from release import notes


class VersionTest(unittest.TestCase):
    def test_extract_latest(self):
        self.assertEqual(notes('__version__ = "1.10.0"', "## 1.10.0\nGood\n## 1.9.9\nOld", "v1.10.0"), "Good")

    def test_invalid_release(self):
        for tag, log in [
            ("v1.1.1", "## 1.1.0\nGood"),
            ("v1.1.0-beta", "## 1.1.0\nGood"),
            ("v1.1.0", "## 1.1.0\n"),
            ("v1.1.0", "## 1.1.0\nGood\n## 1.2.0\nFuture"),
            ("v1.1.0", "## 1.1.0\nGood\n## 1.1.0\nDuplicate"),
            ("v1.1.0", "## 1.0.0\nStale"),
        ]:
            with self.subTest(tag=tag, log=log), self.assertRaises(ValueError):
                notes('__version__ = "1.1.0"', log, tag)


if __name__ == "__main__":
    unittest.main()
