"""Check what package clients can actually download before recording a release."""

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from ci.models import ReleaseManifest
from ci.source import digest


# Match setup/install.sh's HTTPS base syntax. Do not publish an installation URL with a query,
# credentials or path traversal. Use the deployment output so custom domains also work.
# https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages#deploying-github-pages-artifacts
# https://www.rfc-editor.org/rfc/rfc3986#section-3
def base_url() -> str:
    base: str = os.environ["PAGE_URL"].rstrip("/")
    if ".." in base or not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?:/[a-zA-Z0-9._-]+)*", base):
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
    for name in (
        "manifest.json",
        "manifest.json.asc",
        "LICENSE",
        "install.sh",
        "SHA256SUMS",
        "SHA256SUMS.asc",
        "SHA256SUMS.mldsa",
    ):
        expected[name] = digest(assets / name)
    for build in plan["builds"]:
        for path, name in build["packages"].items():
            expected[path] = digest(assets / name)
    return expected


# Stream each file to disk. Use ordinary client URLs, without cache busters or credentials.
# Limit each transfer and retry only stale or unavailable files during Pages propagation.
# https://curl.se/docs/manpage.html#--max-time
# https://curl.se/docs/manpage.html#--proto
# https://docs.python.org/3.11/library/tempfile.html#tempfile.TemporaryDirectory
def verify(base: str, files: dict[str, str]) -> None:
    pending: dict[str, str] = dict(files)
    with tempfile.TemporaryDirectory() as tmp:
        target: Path = Path(tmp) / "download"
        for delay in (0, 10, 30, 60, 120):
            time.sleep(delay)
            for name, pin in list(pending.items()):
                result = subprocess.run(
                    [
                        "curl",
                        "--disable",
                        "--proto",
                        "=https",
                        "--fail",
                        "--silent",
                        "--show-error",
                        "--max-time",
                        "90",
                        "--output",
                        target,
                        f"{base}/{name}",
                    ],
                    check=False,
                )
                if result.returncode == 0 and digest(target) == pin:
                    del pending[name]
            if not pending:
                print(f"Verified {len(files)} repository files at {base}")
                return
            print("Waiting for Pages:", ", ".join(pending), flush=True)
    raise ValueError("Missing or stale Pages files: " + ", ".join(pending))


if __name__ == "__main__":
    verify(base_url(), published_files(Path("assets")))
