"""Exercise the public read-back without depending on a live deployment."""

import hashlib
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from ci import pages


# The deployed location is reused verbatim in package source definitions. Match the installer's
# allowed URL alphabet and leave no space for a second configuration directive.
# https://www.rfc-editor.org/rfc/rfc3986#section-3
class Pages(unittest.TestCase):
    def test_repository_base(self) -> None:
        with patch.dict(os.environ, PAGE_URL="https://downloads.example.org/kernel/"):
            self.assertEqual(pages.base_url(), "https://downloads.example.org/kernel")
            for value in (
                "",
                "http://example.org",
                "https://bad@host",
                "https://host/../",
                "https://host?q=1",
                "https://host/\noption",
            ):
                os.environ["PAGE_URL"] = value
                with self.subTest(value=value), self.assertRaises(ValueError):
                    pages.base_url()

    # A successful transfer can contain old bytes. Recheck those files and transport failures,
    # preserving successful downloads and refusing to mark a stale deployment as latest.
    # https://curl.se/docs/manpage.html#--fail
    # https://docs.python.org/3.11/library/unittest.mock.html#unittest.mock.Mock.side_effect
    def test_publication_requires_current_bytes(self) -> None:
        attempts: list[str] = []
        base: str = "https://example.org/kernel"
        pin: str = hashlib.sha256(b"current").hexdigest()

        def fetch(args: list[str | Path], check: bool) -> subprocess.CompletedProcess[str]:
            target: Path = Path(args[args.index("--output") + 1])
            url: str = str(args[-1])
            attempts.append(url)
            first: bool = attempts.count(url) == 1
            target.write_bytes(b"old" if first and url.endswith("index") else b"current")
            return subprocess.CompletedProcess(args, 22 if first and url.endswith("pkg") else 0)

        with (
            patch("ci.pages.subprocess.run", side_effect=fetch),
            patch("ci.pages.time.sleep"),
            patch("builtins.print"),
        ):
            pages.verify(base, {"index": pin, "pkg": pin, "key": pin})
            self.assertEqual(attempts.count(f"{base}/key"), 1)
            self.assertEqual(attempts.count(f"{base}/index"), 2)
            self.assertEqual(attempts.count(f"{base}/pkg"), 2)
            # Valid binaries alone cannot qualify a deployment with stale sources.
            # https://github.com/torvalds/linux/blob/v7.4/LICENSES/preferred/GPL-2.0#L153-L189
            with self.assertRaisesRegex(ValueError, "stale Pages files: source/bbr.patch"):
                pages.verify(base, {"image.deb": pin, "source/bbr.patch": "0" * 64})
            self.assertEqual(attempts.count(f"{base}/image.deb"), 1)
