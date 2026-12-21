import re
import subprocess
import unittest
from pathlib import Path


class Repository(unittest.TestCase):
    def test_text_and_relative_links(self) -> None:
        tracked: str = subprocess.check_output(
            ["git", "ls-files", "-co", "--exclude-standard", "-z"]
        ).decode("utf8")
        for name in tracked.rstrip("\0").split("\0"):
            path: Path = Path(name)
            with self.subTest(path=name):
                text: str = path.read_bytes().decode("utf8")
                self.assertNotIn("\r", text)
                self.assertFalse(text.startswith("\ufeff"))
                self.assertTrue(text.endswith("\n"))
                if name.endswith(".md"):
                    for link in re.findall(r"\]\(([^)# ]+)(?:#[^)]*)?\)", text):
                        if "://" not in link:
                            self.assertTrue((path.parent / link).is_file(), link)

    def test_actions_use_major_versions(self) -> None:
        for file in Path(".github/workflows").glob("*.yml"):
            actions: list[str] = re.findall(r"uses:\s+([^ \n]+)", file.read_text())
            self.assertTrue(actions)
            for name in actions:
                self.assertRegex(name, r"^actions/[\w-]+@v[1-9][0-9]*$")
