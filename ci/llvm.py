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
from urllib.request import Request, urlopen

from ci.models import LLVM
from ci.naming import ARCHES

LATEST: Final[str] = "https://api.github.com/repos/llvm/llvm-project/releases/latest"
VERSION: Final[re.Pattern[str]] = re.compile(r"[1-9][0-9]*\.[0-9]+\.[0-9]+")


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
    # apt.llvm.org encodes the build timestamp and commit after the upstream version.
    return (
        re.fullmatch(
            r"(?:[0-9]+:)?"
            + re.escape(version)
            + r"(?:~\+\+[0-9]+\+[0-9a-f]+)?-[0-9][a-z0-9.+~-]*",
            package,
        )
        is not None
    )


def package_versions(index: str, arch: str, version: str) -> set[str]:
    major: str = version.split(".")[0]
    tools: dict[str, set[str]] = {f"{name}-{major}": set() for name in ("clang", "lld", "llvm")}
    for stanza in index.split("\n\n"):
        fields: dict[str, str] = dict(
            re.findall(r"^(Package|Architecture|Version): (\S+)$", stanza, re.M)
        )
        name: str | None = fields.get("Package")
        if name is not None and name in tools and fields.get("Architecture") == arch:
            package: str = fields["Version"]
            if matches_release(package, version):
                tools[name].add(package)
    return set.intersection(*tools.values())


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
    request: Request = Request(LATEST)
    if token := os.environ.get("GH_TOKEN"):
        request.add_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=45) as response:
        version: str = stable_version(json.load(response))

    # These indexes only select a version. APT verifies signed metadata and packages
    # on each runner before installing that exact revision.
    suite: str = release["VERSION_CODENAME"]
    major: str = version.split(".")[0]
    repo: str = f"https://apt.llvm.org/{suite}/dists/llvm-toolchain-{suite}-{major}"
    candidates: list[set[str]] = []
    for arch in ARCHES.values():
        with urlopen(f"{repo}/main/binary-{arch}/Packages.gz", timeout=45) as response:
            index: str = gzip.decompress(response.read()).decode()
        candidates.append(package_versions(index, arch, version))
    common: set[str] = set.intersection(*candidates)
    if not common:
        raise ValueError(
            f"No common LLVM {version} package revision for {suite} on amd64 and arm64. "
            "Retry once apt.llvm.org has published Clang, LLD and LLVM for both."
        )
    return {"ubuntu": release["VERSION_ID"], "version": version, "package": newest_package(common)}


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--latest", action="store_true", help="standalone compiler checks")
    source.add_argument(
        "--manifest", type=Path, help="use the release plan without resolving again"
    )
    options: argparse.Namespace = parser.parse_args()
    llvm: LLVM
    if options.latest:
        llvm = resolve()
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
