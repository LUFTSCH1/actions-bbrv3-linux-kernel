"""Fetch release metadata with bounded retries for transient GET failures."""

import json
import random
import re
import socket
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import IncompleteRead
from typing import Final
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

# Only retry safe GETs. Our three-attempt limit bounds polling latency. As Marc Brooker explains,
# adding jitter disperses simultaneous retries across clients.
# https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2
# https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/
MAX_ATTEMPTS: Final[int] = 3
MAX_RETRY_WAIT: Final[int] = 10


# HTTP recipients accept IMF-fixdate and both historical HTTP date formats, all in GMT.
# Only asctime omits the zone. Restrict the input before using the more permissive mail parser.
# https://www.rfc-editor.org/rfc/rfc9110.html#section-5.6.7
# https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3
# https://docs.python.org/3.11/library/email.utils.html#email.utils.parsedate_to_datetime
def retry_after(value: str) -> float | None:
    value = value.strip(" \t")
    if re.fullmatch("[0-9]+", value):
        digits: str = value.lstrip("0") or "0"
        # Bound the conversion itself, including for very long digit strings.
        return float(digits) if len(digits) <= len(str(MAX_RETRY_WAIT)) else None
    date = re.fullmatch(
        r"(?:[A-Z][a-z]{2}, [0-9]{2} [A-Z][a-z]{2} [0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT"
        r"|(?P<rfc850>[A-Z][a-z]+, [0-9]{2}-[A-Z][a-z]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT)"
        r"|[A-Z][a-z]{2} [A-Z][a-z]{2} [ 0-9][0-9] [0-9]{2}:[0-9]{2}:[0-9]{2} [0-9]{4})",
        value,
    )
    if not date:
        return None
    try:
        now: float = time.time()
        parsed: datetime = parsedate_to_datetime(value).replace(tzinfo=timezone.utc)
        if date["rfc850"]:
            # HTTP uses a rolling 50-year cutoff. Python's mail parser uses a fixed
            # 1969-2068 window. Keep the last two digits and compare the full instant.
            # https://www.rfc-editor.org/rfc/rfc9110.html#section-5.6.7
            # https://github.com/python/cpython/blob/v3.11.11/Lib/email/_parseaddr.py#L152-L158
            current: datetime = datetime.fromtimestamp(now, timezone.utc)
            limit: int = current.year + 50
            year: int = limit - (limit - parsed.year) % 100
            if year == limit and parsed.timetuple()[1:6] > current.timetuple()[1:6]:
                year -= 100
            parsed = parsed.replace(year=year)
        return parsed.timestamp() - now
    except (ValueError, OverflowError, OSError):
        return None


def retry_delay(error: OSError | IncompleteRead, attempt: int) -> float | None:
    if attempt >= MAX_ATTEMPTS:
        return None
    delay: float = random.uniform(1, 2) * 2 ** (attempt - 1)
    # A temporary server error may clear. A spent GitHub quota needs a reset, so leave it for a
    # later poll.
    # https://www.rfc-editor.org/rfc/rfc9110.html#section-15.6.4
    # https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api#handle-rate-limit-errors-appropriately
    if isinstance(error, HTTPError):
        if error.code not in (408, 429, 500, 502, 503, 504):
            return None
        # Never poll early. Leave long or unspecified rate limits to the next run.
        if error.headers.get("X-RateLimit-Remaining") == "0":
            return None
        # Retry-After is a minimum. If the requested wait exceeds our ten-second budget or cannot
        # be parsed, return the error instead of retrying too early.
        # https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3
        after: str | None = error.headers.get("Retry-After")
        if after is not None:
            wait: float | None = retry_after(after)
            return None if wait is None or wait > MAX_RETRY_WAIT else max(delay, wait)
        return None if error.code == 429 else delay
    # Retry temporary DNS failures, disconnects and truncated responses. Do not retry certificate
    # or persistent name errors.
    # https://docs.python.org/3.11/library/socket.html#socket.gaierror
    # https://docs.python.org/3.11/library/http.client.html#http.client.IncompleteRead
    reason: object = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, socket.gaierror):
        return delay if reason.errno == socket.EAI_AGAIN else None
    return delay if isinstance(reason, (TimeoutError, ConnectionError, IncompleteRead)) else None


def fetch(url: str, **headers: str) -> bytes:
    # urllib forwards regular headers to redirect targets. Bind bearer credentials to the original
    # request only.
    # https://docs.python.org/3.11/library/urllib.request.html#urllib.request.Request.add_unredirected_header
    request: Request = Request(url)
    for name, value in headers.items():
        request.add_unredirected_header(name, value)
    attempt: int = 1
    while True:
        try:
            # Apply the timeout to blocking socket operations. Close the previous response before
            # sleeping.
            # https://docs.python.org/3.11/library/urllib.request.html#urllib.request.urlopen
            with urlopen(request, timeout=20) as response:
                body: bytes = response.read()
                return body
        except (OSError, IncompleteRead) as error:
            delay: float | None = retry_delay(error, attempt)
            if delay is None:
                raise
            if isinstance(error, HTTPError):
                error.close()
            time.sleep(delay)
            attempt += 1


# Decoding succeeds for JSON scalars too. Callers expect an object with named fields.
# https://docs.python.org/3.11/library/json.html#json.loads
def read_json(url: str, **headers: str) -> dict[str, object]:
    data: object = json.loads(fetch(url, **headers))
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object from {url}")
    return data
