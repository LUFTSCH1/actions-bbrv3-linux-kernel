"""Exercise upstream metadata retries and streamed release inputs without a network."""

import io
import ssl
import subprocess
import tempfile
import unittest
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path
from typing import Final
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

from ci.core import http as metadata
from ci.core import transfer

# Model the response and the clock locally. The retry suite must not sleep or contact upstream
# endpoints.
# https://docs.python.org/3.11/library/unittest.mock.html#unittest.mock.patch
URL: Final[str] = "https://example.invalid/releases/latest"


# Exercise curl exit status and HTTP status separately. A failed or empty request must leave
# a pre-existing destination untouched and remove any staging file.
# https://curl.se/docs/manpage.html#--write-out
# https://docs.python.org/3.11/library/subprocess.html#subprocess.run
class StreamedInputs(unittest.TestCase):
    def test_download_replaces_only_on_complete_response(self) -> None:
        for code, data in (
            (b"200", b"release"),
            (b"200", b""),
            (b"206", b"part"),
            (b"204", None),
            (b"", b"part"),
        ):
            with self.subTest(code=code, data=data), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "linux.tar.xz"
                target.write_bytes(b"old")

                def curl(
                    args: list[str | Path], check: bool, stdout: int
                ) -> subprocess.CompletedProcess[bytes]:
                    self.assertTrue(check)
                    self.assertEqual(stdout, subprocess.PIPE)
                    self.assertEqual(args[:2], ["curl", "--disable"])
                    self.assertEqual(args[args.index("--proto") + 1], "=https")
                    self.assertEqual(args[-1], URL)
                    for flag in ("--connect-timeout", "--speed-time", "--retry-max-time"):
                        self.assertGreater(int(str(args[args.index(flag) + 1])), 0)
                    stage = Path(args[args.index("--output") + 1])
                    if data is not None:
                        stage.write_bytes(data)
                    if not code:
                        raise subprocess.CalledProcessError(28, args)
                    return subprocess.CompletedProcess(args, 0, stdout=code)

                with patch("ci.core.transfer.subprocess.run", side_effect=curl):
                    if code == b"200" and data:
                        transfer.download_input(URL, target)
                        self.assertEqual(target.read_bytes(), data)
                    else:
                        with self.assertRaises(
                            ValueError if code else subprocess.CalledProcessError
                        ):
                            transfer.download_input(URL, target)
                        self.assertEqual(target.read_bytes(), b"old")
                self.assertEqual(list(Path(tmp).iterdir()), [target])


# Preserve the header as text so zero padding and obsolete HTTP dates reach the parser intact.
# https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3
def response_error(code: int, after: str | None = None) -> HTTPError:
    headers: Message = Message()
    if after is not None:
        headers["Retry-After"] = after
    return HTTPError(URL, code, "test", headers, None)


# Exercise the lower bound on a short retry and a truncated body. A redirected request must not
# inherit the initial credential.
# https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3
# https://docs.python.org/3.11/library/urllib.request.html#urllib.request.Request.add_unredirected_header
class MetadataReads(unittest.TestCase):
    def test_short_retry_after_and_interrupted_download(self) -> None:
        busy: HTTPError = response_error(429, "5")
        with patch("ci.core.http.urlopen") as fetch, patch("ci.core.http.time.sleep") as sleep:
            fetch.side_effect = [busy, IncompleteRead(b"partial"), io.BytesIO(b'{"ok":true}')]
            self.assertEqual(metadata.read_json(URL, Authorization="test"), {"ok": True})
            self.assertTrue(busy.closed)
            self.assertEqual(sleep.call_args_list[0].args, (5,))
            self.assertEqual(sleep.call_count, 2)
            request: Request = fetch.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "test")
            self.assertNotIn("Authorization", request.headers)

    # All three HTTP-date productions represent the same UTC instant, including zone-less
    # asctime. The examples and grammar are in RFC 9110 section 5.6.7.
    # https://www.rfc-editor.org/rfc/rfc9110.html#section-5.6.7
    def test_http_date_and_decimal_cooldowns(self) -> None:
        with patch("ci.core.http.time.time", return_value=784111772):
            for value in (
                "Sun, 06 Nov 1994 08:49:37 GMT",
                "Sunday, 06-Nov-94 08:49:37 GMT",
                "Sun Nov  6 08:49:37 1994",
                " 0005\t",
            ):
                with self.subTest(value=value):
                    error: HTTPError = response_error(503, value)
                    self.addCleanup(error.close)
                    self.assertEqual(metadata.retry_delay(error, 1), 5)
            for value in ("Sun, 06 Nov 1994 08:49:43 GMT", "9" * 5000, "1.5", "bad date"):
                with self.subTest(value=value):
                    malformed: HTTPError = response_error(429, value)
                    self.addCleanup(malformed.close)
                    self.assertIsNone(metadata.retry_delay(malformed, 1))

    # At the same UTC instant exactly 50 years ahead the date is still in the future.
    # One second later the same two-digit year must be read in the preceding century.
    # https://www.rfc-editor.org/rfc/rfc9110.html#section-5.6.7
    def test_obsolete_date_uses_rolling_century(self) -> None:
        with patch("ci.core.http.time.time", return_value=1793954972):
            for value in ("Sunday, 06-Nov-72 08:49:32 GMT", "Friday, 06-Nov-76 08:49:32 GMT"):
                with self.subTest(value=value):
                    error = response_error(503, value)
                    self.addCleanup(error.close)
                    self.assertIsNone(metadata.retry_delay(error, 1))
            self.assertEqual(
                metadata.retry_after("Saturday, 06-Nov-76 08:49:33 GMT"),
                metadata.retry_after("Sat, 06 Nov 1976 08:49:33 GMT"),
            )

    # Exhaust the project retry budget and verify the final failure has no extra sleep. Only a new
    # attempt needs backoff.
    # https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2
    # https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/
    def test_retry_budget(self) -> None:
        for error in (URLError(TimeoutError()), ConnectionResetError(), response_error(503)):
            with (
                self.subTest(error=error),
                patch("ci.core.http.urlopen", side_effect=error) as fetch,
                patch("ci.core.http.time.sleep") as sleep,
            ):
                with self.assertRaises(type(error)):
                    metadata.fetch(URL)
                self.assertEqual(fetch.call_count, 3)
                self.assertEqual(sleep.call_count, 2)

    # Test exhausted quotas and cooldowns beyond the job budget. Do not retry a permanent identity
    # or request error.
    # https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api#handle-rate-limit-errors-appropriately
    # https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3
    def test_permanent_errors_and_long_cooldowns_are_not_retried(self) -> None:
        limited: HTTPError = response_error(429, "1")
        limited.headers["X-RateLimit-Remaining"] = "0"
        for error in (
            limited,
            URLError(ssl.SSLCertVerificationError()),
            response_error(403),
            response_error(404),
            response_error(429),
            response_error(503, "120"),
        ):
            if isinstance(error, HTTPError):
                self.addCleanup(error.close)
            with (
                self.subTest(error=error),
                patch("ci.core.http.urlopen", side_effect=error) as fetch,
                patch("ci.core.http.time.sleep") as sleep,
            ):
                with self.assertRaises(URLError):
                    metadata.fetch(URL)
                fetch.assert_called_once()
                sleep.assert_not_called()
