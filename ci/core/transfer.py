"""Stream public CI downloads to disk. Callers authenticate the resulting files."""

import subprocess
import tempfile
from pathlib import Path
from typing import Final

# --disable must be first. Apply the HTTPS restriction to all transfers, including any
# redirects the caller permits. Pages probes deliberately check the original URL.
# https://curl.se/docs/manpage.html#--disable
# https://curl.se/docs/manpage.html#--proto
# https://curl.se/docs/manpage.html#--proto-redir
CURL_HTTPS: Final = (
    "curl",
    "--disable",
    "--proto",
    "=https",
    "--fail",
    "--silent",
    "--show-error",
)


# Linux, LLVM and the pinned GPU driver come from mirrors with different file sizes. Bound
# connection time, stalls (curl defaults to 1 byte/s) and the retry window independently.
# A large transfer already in progress may finish after the retry window closes.
# https://everything.curl.dev/usingcurl/timeouts.html
# https://curl.se/docs/manpage.html#--speed-time
# https://everything.curl.dev/usingcurl/downloads/retry.html
def download_input(url: str, target: Path) -> None:
    # A failed transfer may leave partial bytes. Stage on the target filesystem, then replace
    # the file only after a successful GET with a body. Verification follows in the caller.
    # https://docs.python.org/3.11/library/tempfile.html#tempfile.TemporaryDirectory
    # https://docs.python.org/3.11/library/os.html#os.replace
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / target.name
        result = subprocess.run(
            [
                *CURL_HTTPS,
                "--location",
                "--connect-timeout",
                "20",
                "--speed-time",
                "90",
                "--retry",
                "4",
                "--retry-max-time",
                "180",
                "--write-out",
                "%{response_code}",
                "--output",
                staged,
                url,
            ],
            check=True,
            stdout=subprocess.PIPE,
        )
        # curl --fail still accepts e.g. 204 and 206. Request a complete archive or signature.
        # https://curl.se/docs/manpage.html#--write-out
        # https://www.rfc-editor.org/rfc/rfc9110.html#section-15.3.1
        if result.stdout != b"200" or not staged.is_file() or not staged.stat().st_size:
            raise ValueError(f"Expected HTTP 200 and a nonempty body for {url}")
        staged.replace(target)
