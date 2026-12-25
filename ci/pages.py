"""Check what package clients can actually download before recording a release."""

import json
import os
import re
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Final

from ci.downloads import SITE_FILES
from ci.models import ReleaseManifest
from ci.source import digest


# Match setup/install.sh's HTTPS base syntax. Do not publish an installation URL with a query,
# credentials or path traversal. Use the deployment output so custom domains also work.
# https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages#deploying-github-pages-artifacts
# https://www.rfc-editor.org/rfc/rfc3986#section-3
def base_url() -> str:
    base: str = os.environ["PAGE_URL"].rstrip("/")
    # Keep the DNS label and dot-segment rules in sync with the standalone installer.
    # https://www.rfc-editor.org/rfc/rfc1123#section-2.1
    # https://www.rfc-editor.org/rfc/rfc3986#section-5.2.4
    label = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
    if (
        ".." in base
        or "." in base.split("/")
        or not re.fullmatch(rf"https://{label}(?:[.]{label})*(?:/[a-zA-Z0-9._-]+)*", base)
    ):
        raise ValueError("Invalid Pages repository URL")
    return base


# Use only local, independently verified assets as the authority. APK basenames collide across
# architectures, so resolve repository paths through the manifest's release asset mapping.
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
# https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
def published_files(assets: Path) -> dict[str, str]:
    plan: ReleaseManifest = json.loads((assets / "manifest.json").read_text())
    expected: dict[str, str] = dict(plan["repository_sha256"])
    for name, pin in plan["keys"].items():
        expected[f"keys/{name}"] = pin
    for name in SITE_FILES:
        expected[name] = digest(assets / name)
    for build in plan["builds"]:
        for path, name in build["packages"].items():
            expected[path] = digest(assets / name)
    return expected


# Leave time in the 20-minute release job for verification and the final GitHub upload.
# These are project limits. Following Marc Brooker, bound both connection establishment
# and transfer time, and keep retries in one layer.
# https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/#Timeouts
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idtimeout-minutes
READBACK_SECONDS: Final = 600
RETRY_DELAYS: Final = (0, 10, 30, 60, 120)


# curl --fail alone accepts redirects. Require an HTTP 200 for each actual client URL
# and a fresh destination so a response without a body cannot reuse another file.
# https://curl.se/docs/manpage.html#--fail
# https://curl.se/docs/manpage.html#--write-out
# https://curl.se/docs/manpage.html#--max-time
# https://docs.python.org/3.11/library/tempfile.html#tempfile.TemporaryDirectory
def matches_download(url: str, pin: str, deadline: float) -> bool:
    remaining = int(deadline - time.monotonic())
    if remaining <= 0:
        return False
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "download"
        result = subprocess.run(
            [
                "curl",
                "--disable",
                "--proto",
                "=https",
                "--fail",
                "--silent",
                "--show-error",
                "--connect-timeout",
                "10",
                "--max-time",
                str(min(90, remaining)),
                "--write-out",
                "%{response_code}",
                "--output",
                target,
                url,
            ],
            stdout=subprocess.PIPE,
            check=False,
        )
        return (
            result.returncode == 0
            and result.stdout == b"200"
            and target.is_file()
            and digest(target) == pin
        )


# Limit concurrent reads of this one Pages origin. Retry only missing or stale objects.
# Each queued task observes the same monotonic deadline when it actually starts.
# https://docs.python.org/3.11/library/concurrent.futures.html#threadpoolexecutor-example
# https://docs.python.org/3.11/library/time.html#time.monotonic
def verify(base: str, files: dict[str, str]) -> None:
    pending = dict(files)
    deadline = time.monotonic() + READBACK_SECONDS
    with ThreadPoolExecutor(max_workers=4) as pool:
        for delay in RETRY_DELAYS:
            if time.monotonic() + delay >= deadline:
                break
            if delay:
                time.sleep(delay)
            checks = {
                pool.submit(matches_download, f"{base}/{name}", pin, deadline): name
                for name, pin in pending.items()
            }
            for check in as_completed(checks):
                if check.result():
                    del pending[checks[check]]
            if not pending:
                print(f"Verified {len(files)} repository files at {base}")
                return
            print("Waiting for Pages:", ", ".join(pending), flush=True)
    raise ValueError("Missing or stale Pages files: " + ", ".join(pending))


if __name__ == "__main__":
    verify(base_url(), published_files(Path("assets")))
