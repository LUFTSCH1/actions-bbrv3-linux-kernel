"""Exercise the public read-back without depending on a live deployment."""

import hashlib
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from ci.jobs import pages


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

        def fetch(
            args: list[str | Path], check: bool, stdout: int
        ) -> subprocess.CompletedProcess[bytes]:
            target: Path = Path(args[args.index("--output") + 1])
            url: str = str(args[-1])
            attempts.append(url)
            first: bool = attempts.count(url) == 1
            target.write_bytes(b"old" if first and url.endswith("index") else b"current")
            return subprocess.CompletedProcess(
                args, 22 if first and url.endswith("pkg") else 0, stdout=b"200"
            )

        with (
            patch("ci.jobs.pages.subprocess.run", side_effect=fetch),
            patch("ci.jobs.pages.time.sleep"),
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

    # A matching hash does not turn a redirect into a successful package fetch.
    # The remaining job budget also limits tasks that start late in the queue.
    # https://curl.se/docs/manpage.html#--write-out
    # https://docs.python.org/3.11/library/time.html#time.monotonic
    def test_response_and_remaining_budget(self) -> None:
        pin = hashlib.sha256(b"current").hexdigest()
        url = "https://example.org/file"
        with (
            patch("ci.jobs.pages.time.monotonic", return_value=100),
            patch("ci.jobs.pages.subprocess.run") as run,
        ):
            self.assertFalse(pages.matches_download(url, pin, 100))
            run.assert_not_called()
            for code, body, expected in (
                (b"302", True, False),
                (b"200", True, True),
                (b"200", False, False),
            ):

                def fetch(
                    args: list[str | Path], check: bool, stdout: int
                ) -> subprocess.CompletedProcess[bytes]:
                    self.assertEqual(args[args.index("--max-time") + 1], "4")
                    if body:
                        Path(args[args.index("--output") + 1]).write_bytes(b"current")
                    return subprocess.CompletedProcess(args, 0, stdout=code)

                run.side_effect = fetch
                self.assertEqual(pages.matches_download(url, pin, 104), expected)

    # Do not sleep through the remaining budget or enqueue another retry round.
    # https://docs.python.org/3.11/library/time.html#time.monotonic
    def test_deadline_stops_retry_waits(self) -> None:
        with (
            patch("ci.jobs.pages.time.monotonic", side_effect=[0, 0, pages.READBACK_SECONDS - 1]),
            patch("ci.jobs.pages.time.sleep") as sleep,
            patch("ci.jobs.pages.matches_download", return_value=False) as fetch,
            patch("builtins.print"),
            self.assertRaisesRegex(ValueError, "stale Pages files: kernel"),
        ):
            pages.verify("https://example.org", {"kernel": "0" * 64})
        fetch.assert_called_once()
        sleep.assert_not_called()
