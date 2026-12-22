"""Select one stable LLVM release for all native jobs in an already requested build."""

import argparse
import gzip
import json
import os
import platform
import re
import subprocess
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Final

from ci.metadata import fetch, read_json
from ci.models import LLVM
from ci.naming import ARCHES

LATEST: Final[str] = "https://api.github.com/repos/llvm/llvm-project/releases/latest"
VERSION: Final[re.Pattern[str]] = re.compile(r"[1-9][0-9]*\.[0-9]+\.[0-9]+")
# apt.llvm.org appends a timestamp and commit to the upstream version.
PACKAGE: Final[re.Pattern[str]] = re.compile(
    rf"(?:[0-9]+:)?({VERSION.pattern})(?:~\+\+[0-9]+\+[0-9a-f]+)?-[0-9][a-zA-Z0-9.+~]*"
)


class PackagesPending(ValueError):
    """The indexes are complete but lack an exact shared release revision."""


def stable_version(release: Mapping[str, object]) -> str:
    tag: object = release.get("tag_name")
    match: re.Match[str] | None = (
        re.fullmatch(rf"llvmorg-({VERSION.pattern})", tag) if isinstance(tag, str) else None
    )
    if not match or release.get("draft") is not False or release.get("prerelease") is not False:
        raise ValueError(f"Expected an official stable LLVM release, got {tag!r}")
    return match[1]


def bin_dir(version: str) -> Path:
    if not VERSION.fullmatch(version):
        raise ValueError(f"Invalid LLVM version: {version!r}")
    return Path(f"/usr/lib/llvm-{version.split('.')[0]}/bin")


def matches_release(package: str, version: str) -> bool:
    match: re.Match[str] | None = PACKAGE.fullmatch(package)
    return match is not None and match[1] == version


def package_versions(index: str, arch: str, version: str) -> dict[str, set[str]]:
    """Keep all recognizable revisions for diagnostics, including newer point releases."""
    major: str = version.split(".")[0]
    tools: dict[str, set[str]] = {f"{name}-{major}": set() for name in ("clang", "lld", "llvm")}
    for stanza in index.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, str] = dict(
            re.findall(r"^(Package|Architecture|Version):[ \t]+(\S+)[ \t]*$", stanza, re.M)
        )
        name: str | None = fields.get("Package")
        if name is not None and name in tools and fields.get("Architecture") == arch:
            package: str = fields.get("Version", "")
            match: re.Match[str] | None = PACKAGE.fullmatch(package)
            if match and match[1].startswith(major + "."):
                tools[name].add(package)
    missing: list[str] = [name for name, revisions in tools.items() if not revisions]
    if missing:
        raise ValueError(
            f"Invalid LLVM {version} index for {arch}: missing or unrecognized {', '.join(missing)}"
        )
    return tools


def newest_package(versions: Iterable[str]) -> str:
    # Debian revisions don't sort lexically. Normally the pool has just one.
    candidates: Iterator[str] = iter(versions)
    newest: str = next(candidates)
    for candidate in candidates:
        result: subprocess.CompletedProcess[bytes] = subprocess.run(
            ["dpkg", "--compare-versions", candidate, "gt", newest]
        )
        if result.returncode == 0:
            newest = candidate
        elif result.returncode != 1:
            result.check_returncode()
    return newest


def ubuntu_release() -> dict[str, str]:
    release: dict[str, str] = platform.freedesktop_os_release()
    if release["ID"] != "ubuntu":
        raise ValueError("LLVM packages for native builds must be resolved on Ubuntu")
    return release


def resolve() -> LLVM:
    release: dict[str, str] = ubuntu_release()
    token: str | None = os.environ.get("GH_TOKEN")
    headers: dict[str, str] = {"Authorization": f"Bearer {token}"} if token else {}
    version: str = stable_version(read_json(LATEST, **headers))

    # These indexes only select a version. APT verifies signed metadata and packages
    # on each runner before installing that exact revision.
    suite: str = release["VERSION_CODENAME"]
    major: str = version.split(".")[0]
    repo: str = f"https://apt.llvm.org/{suite}/dists/llvm-toolchain-{suite}-{major}"
    candidates: dict[str, set[str]] = {}
    for arch in ARCHES.values():
        index: str = gzip.decompress(fetch(f"{repo}/main/binary-{arch}/Packages.gz")).decode()
        for tool, revisions in package_versions(index, arch, version).items():
            candidates[f"{arch}/{tool}"] = revisions
    common: set[str] = {
        pkg for pkg in set.intersection(*candidates.values()) if matches_release(pkg, version)
    }
    if not common:
        by_version: dict[str, list[str]] = {}
        for name, revisions in candidates.items():
            for revision in sorted(revisions):
                by_version.setdefault(revision, []).append(name)
        details: str = " | ".join(
            f"{pkg} ({', '.join(names)})" for pkg, names in by_version.items()
        )
        raise PackagesPending(
            f"No common LLVM {version} package revision for {suite}. apt.llvm.org offers {details}."
        )
    return {"ubuntu": release["VERSION_ID"], "version": version, "package": newest_package(common)}


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--latest", action="store_true", help="check release package availability")
    source.add_argument(
        "--manifest", type=Path, help="use the release plan without resolving again"
    )
    options: argparse.Namespace = parser.parse_args()
    llvm: LLVM
    if options.latest:
        try:
            llvm = resolve()
        except PackagesPending as error:
            raise SystemExit(str(error)) from error
    else:
        llvm = json.loads(options.manifest.read_text())["llvm"]
        host: str = ubuntu_release()["VERSION_ID"]
        if host != llvm["ubuntu"]:
            raise ValueError(f"LLVM packages require Ubuntu {llvm['ubuntu']}, found {host}")
    if not VERSION.fullmatch(llvm["version"]) or not matches_release(
        llvm["package"], llvm["version"]
    ):
        raise ValueError("Invalid LLVM package in manifest")
    print(llvm["package"])


if __name__ == "__main__":
    main()
