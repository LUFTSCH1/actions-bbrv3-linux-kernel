"""Only transient read failures should delay build planning."""

import io
import ssl
import unittest
from email.message import Message
from http.client import IncompleteRead
from typing import Final
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

from ci import metadata

URL: Final[str] = "https://example.invalid/releases/latest"


def response_error(code: int, after: str | None = None) -> HTTPError:
    headers: Message = Message()
    if after is not None:
        headers["Retry-After"] = after
    return HTTPError(URL, code, "test", headers, None)


class MetadataReads(unittest.TestCase):
    def test_short_retry_after_and_interrupted_download(self) -> None:
        busy: HTTPError = response_error(429, "5")
        with patch("ci.metadata.urlopen") as fetch, patch("ci.metadata.time.sleep") as sleep:
            fetch.side_effect = [busy, IncompleteRead(b"partial"), io.BytesIO(b'{"ok":true}')]
            self.assertEqual(metadata.read_json(URL, Authorization="test"), {"ok": True})
            self.assertTrue(busy.closed)
            self.assertEqual(sleep.call_args_list[0].args, (5,))
            self.assertEqual(sleep.call_count, 2)
            request: Request = fetch.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "test")
            self.assertNotIn("Authorization", request.headers)

    def test_retry_budget(self) -> None:
        for error in (URLError(TimeoutError()), ConnectionResetError(), response_error(503)):
            with (
                self.subTest(error=error),
                patch("ci.metadata.urlopen", side_effect=error) as fetch,
                patch("ci.metadata.time.sleep") as sleep,
            ):
                with self.assertRaises(type(error)):
                    metadata.fetch(URL)
                self.assertEqual(fetch.call_count, 3)
                self.assertEqual(sleep.call_count, 2)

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
                patch("ci.metadata.urlopen", side_effect=error) as fetch,
                patch("ci.metadata.time.sleep") as sleep,
            ):
                with self.assertRaises(URLError):
                    metadata.fetch(URL)
                fetch.assert_called_once()
                sleep.assert_not_called()
