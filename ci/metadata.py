"""Fetch release metadata with bounded retries for transient GET failures."""

import json
import random
import socket
import time
from http.client import IncompleteRead
from typing import Final
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MAX_ATTEMPTS: Final[int] = 3


def retry_delay(error: OSError | IncompleteRead, attempt: int) -> float | None:
    if attempt >= MAX_ATTEMPTS:
        return None
    delay: float = random.uniform(1, 2) * 2 ** (attempt - 1)
    if isinstance(error, HTTPError):
        if error.code not in (408, 429, 500, 502, 503, 504):
            return None
        # Never poll early. Leave long or unspecified rate limits to the next run.
        if error.headers.get("X-RateLimit-Remaining") == "0":
            return None
        after: str | None = error.headers.get("Retry-After")
        if after is not None:
            if not after.isdecimal() or len(after) > 2 or int(after) > 10:
                return None
            return max(delay, int(after))
        return None if error.code == 429 else delay
    reason: object = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, socket.gaierror):
        return delay if reason.errno == socket.EAI_AGAIN else None
    return delay if isinstance(reason, (TimeoutError, ConnectionError, IncompleteRead)) else None


def fetch(url: str, **headers: str) -> bytes:
    request: Request = Request(url)
    for name, value in headers.items():
        # Never forward the GitHub token to a redirect target.
        request.add_unredirected_header(name, value)
    attempt: int = 1
    while True:
        try:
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


def read_json(url: str, **headers: str) -> dict[str, object]:
    data: object = json.loads(fetch(url, **headers))
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object from {url}")
    return data
