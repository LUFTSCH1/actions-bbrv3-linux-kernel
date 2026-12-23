"""Freeze one tagged LLVM toolchain for every native job in a requested build."""

import argparse
import gzip
import json
import os
import platform
import re
import subprocess
import tempfile
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Final

from ci.kernel_org import signed_tar
from ci.metadata import fetch, read_json
from ci.models import LLVM, Arch
from ci.naming import ARCHES, GIT_OID, native_arch

# Nathan Chancellor publishes native slim LLVM archives for kernel builds. Pin his signing
# fingerprint independently of the downloadable checksum list.
# https://www.kernel.org/pub/tools/llvm/
# https://www.kernel.org/category/signatures.html#using-the-web-key-directory
PROJECT: Final[str] = "https://api.github.com/repos/llvm/llvm-project"
LATEST: Final[str] = f"{PROJECT}/releases/latest"
FILES: Final[str] = "https://www.kernel.org/pub/tools/llvm/files"
SIGNERS: Final[dict[str, str]] = {"2437CB76E544CB6AB3D9DFD399739260CB6CB716": "nathan"}
VERSION: Final[re.Pattern[str]] = re.compile(r"[1-9][0-9]*\.[0-9]+\.[0-9]+")
SHA256: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{64}")
# Recognize the provider's epoch, upstream version, snapshot timestamp, abbreviated Git ID and
# packaging revision. The snapshot shape is provider-specific.
# https://apt.llvm.org/
# https://manpages.debian.org/trixie/dpkg-dev/deb-version.7.en.html#DESCRIPTION
# apt.llvm.org publishes branch snapshots. Only the tag's own commit is eligible.
PACKAGE: Final[re.Pattern[str]] = re.compile(
    rf"(?:[0-9]+:)?({VERSION.pattern})~\+\+[0-9]+\+([0-9a-f]{{12,64}})-[0-9][a-zA-Z0-9.+~]*"
)


# Expose provider lag separately so only scheduled polling may postpone a build. Explicit requests
# and inconsistent inputs must fail.
# https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#onworkflow_dispatchinputs
class PackagesPending(ValueError):
    """Neither provider has a complete pair of builds from the release tag."""


# Use the latest published non-prerelease. Accept only complete llvmorg release tags and reject
# unexpected metadata.
# https://docs.github.com/en/rest/releases/releases#get-the-latest-release
def stable_version(release: Mapping[str, object]) -> str:
    tag: object = release.get("tag_name")
    match: re.Match[str] | None = (
        re.fullmatch(rf"llvmorg-({VERSION.pattern})", tag) if isinstance(tag, str) else None
    )
    if not match or release.get("draft") is not False or release.get("prerelease") is not False:
        raise ValueError(f"Expected an official stable LLVM release, got {tag!r}")
    return match[1]


# Resolve a versioned bin directory before invoking Kbuild to avoid mixing tools from several
# installed majors.
# https://docs.kernel.org/kbuild/llvm.html#the-llvm-argument
# https://apt.llvm.org/
def bin_dir(version: str) -> Path:
    if not VERSION.fullmatch(version):
        raise ValueError(f"Invalid LLVM version: {version!r}")
    return Path(f"/usr/lib/llvm-{version.split('.')[0]}/bin")


# Use the versioned LLVM installation for the selected provider throughout Kbuild. Mixing
# unqualified PATH tools would weaken the release pin.
# https://docs.kernel.org/kbuild/llvm.html#the-llvm-argument
# https://apt.llvm.org/
def build_tools(llvm: LLVM) -> Path:
    if "package" in llvm:
        return bin_dir(llvm["version"])
    return Path.cwd() / "work" / f"llvm-{llvm['version']}-{native_arch()}" / "bin"


# Read one checksum per requested native archive. This parser checks the envelope shape only. The
# separate tar signature authenticates each toolchain before use.
# https://www.kernel.org/pub/tools/llvm/
# https://www.kernel.org/category/signatures.html#kernel-org-checksum-autosigner-and-sha256sums-asc
def archive_hashes(index: str, version: str) -> dict[Arch, str]:
    # This index selects bytes. Each job verifies the maintainer's signature
    # over its own uncompressed tar before extracting or executing anything.
    body, separator, signature = index.partition("-----BEGIN PGP SIGNATURE-----")
    if not separator or not signature.rstrip().endswith("-----END PGP SIGNATURE-----"):
        raise ValueError("Invalid kernel.org LLVM checksum index")
    hashes: dict[Arch, str] = {}
    names: dict[str, Arch] = {f"llvm-{version}-{arch}.tar.xz": arch for arch in ARCHES}
    entries: list[str] = [s for s in body.splitlines() if s.endswith(".tar.xz")]
    if not entries:
        raise ValueError("Empty kernel.org LLVM checksum index")
    for line in entries:
        fields: list[str] = line.split()
        if len(fields) != 2 or not SHA256.fullmatch(fields[0]):
            raise ValueError("Invalid kernel.org LLVM checksum")
        digest, name = fields
        if name in names:
            arch: Arch = names[name]
            if arch in hashes:
                raise ValueError(f"Duplicate checksum for {name}")
            hashes[arch] = digest
    return hashes


# A branch snapshot can share a point version with the release. Require its embedded revision to
# match the release commit as well.
# https://docs.github.com/en/rest/commits/commits#get-a-commit
# https://apt.llvm.org/
def matches_release(package: str, version: str, commit: str) -> bool:
    match: re.Match[str] | None = PACKAGE.fullmatch(package)
    return match is not None and match[1] == version and commit.startswith(match[2])


# Read only scalar fields in each Packages paragraph. Never combine the version from one
# architecture with the package name of another.
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#syntax-of-control-files
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#architecture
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


# Delegate epoch, tilde and revision ordering to dpkg. Exit 1 means false and other nonzero
# statuses are errors.
# https://manpages.debian.org/trixie/dpkg-dev/deb-version.7.en.html#Sorting_algorithm
# https://manpages.debian.org/trixie/dpkg/dpkg.1.en.html#EXIT_STATUS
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


# Select the suite from the build runner's machine-readable ID and codename. A package built for
# another Ubuntu series is not interchangeable.
# https://docs.python.org/3.11/library/platform.html#platform.freedesktop_os_release
# https://man7.org/linux/man-pages/man5/os-release.5.html#OPTIONS
def ubuntu_release() -> dict[str, str]:
    release: dict[str, str] = platform.freedesktop_os_release()
    if release["ID"] != "ubuntu":
        raise ValueError("LLVM packages for native builds must be resolved on Ubuntu")
    return release


# The pool can be temporarily asymmetric. Intersect all three tools on both architectures before
# choosing a revision. Each installation repeats APT authentication.
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
# https://apt.llvm.org/
def apt_revision(suite: str, version: str, commit: str) -> str:
    # These indexes only select a version. APT verifies signed metadata and packages
    # on each runner before installing that exact revision.
    major: str = version.split(".")[0]
    repo: str = f"https://apt.llvm.org/{suite}/dists/llvm-toolchain-{suite}-{major}"
    candidates: dict[str, set[str]] = {}
    for arch in ARCHES.values():
        index: str = gzip.decompress(fetch(f"{repo}/main/binary-{arch}/Packages.gz")).decode()
        for tool, revisions in package_versions(index, arch, version).items():
            candidates[f"{arch}/{tool}"] = revisions
    common: set[str] = {
        pkg
        for pkg in set.intersection(*candidates.values())
        if matches_release(pkg, version, commit)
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
            f"kernel.org archives incomplete. No common LLVM {version} revision at "
            f"{commit[:12]} for {suite}. apt.llvm.org offers {details}."
        )
    return newest_package(common)


# Resolve the version and commit separately. A release's target_commitish can name a moving
# branch.
# https://docs.github.com/en/rest/releases/releases#get-the-latest-release
# https://docs.github.com/en/rest/commits/commits#get-a-commit
def resolve() -> LLVM:
    release: dict[str, str] = ubuntu_release()
    token: str | None = os.environ.get("GH_TOKEN")
    headers: dict[str, str] = {"Authorization": f"Bearer {token}"} if token else {}
    version: str = stable_version(read_json(LATEST, **headers))
    commit: object = read_json(f"{PROJECT}/commits/llvmorg-{version}", **headers).get("sha")
    if not isinstance(commit, str) or not GIT_OID.fullmatch(commit):
        raise ValueError(f"Invalid commit for llvmorg-{version}")
    result: LLVM = {"ubuntu": release["VERSION_ID"], "version": version, "commit": commit}
    # Prefer a complete signed native archive pair. Use one provider per release to keep
    # architecture comparisons meaningful.
    # https://www.kernel.org/pub/tools/llvm/
    # https://docs.kernel.org/kbuild/llvm.html#the-llvm-argument
    hashes: dict[Arch, str] = archive_hashes(fetch(f"{FILES}/sha256sums.asc").decode(), version)
    if hashes.keys() == ARCHES.keys():
        result["sha256"] = hashes
    else:
        # apt.llvm.org snapshots may advance past the release during the archive delay.
        # https://apt.llvm.org/
        result["package"] = apt_revision(release["VERSION_CODENAME"], version, commit)
    return result


# Check the provider invariant at runtime too. A JSON document can supply both optional keys or
# neither.
# https://docs.python.org/3.11/library/typing.html#typing.NotRequired
def validate(llvm: LLVM) -> None:
    if not VERSION.fullmatch(llvm["version"]) or not GIT_OID.fullmatch(llvm["commit"]):
        raise ValueError("Invalid LLVM release in manifest")
    if ("package" in llvm) == ("sha256" in llvm):
        raise ValueError("Expected exactly one LLVM provider in manifest")
    if "package" in llvm:
        if not matches_release(llvm["package"], llvm["version"], llvm["commit"]):
            raise ValueError("LLVM package differs from the release tag")
    else:
        hashes: dict[Arch, str] = llvm["sha256"]
        if hashes.keys() != ARCHES.keys() or not all(SHA256.fullmatch(v) for v in hashes.values()):
            raise ValueError("Invalid LLVM archive checksums in manifest")


# Compare each tool's first banner line with the provider's actual revision convention. Check both
# the compiler and linker to catch PATH drift.
# https://docs.kernel.org/kbuild/llvm.html#building-with-llvm
# https://www.kernel.org/pub/tools/llvm/
def matches_revision(line: str, llvm: LLVM) -> bool:
    # Kbuild records the compiler's first --version line. ClangBuiltLinux
    # embeds the full commit, Ubuntu the package suffix after the first '~'.
    revision: str = llvm["package"].partition("~")[2] if "package" in llvm else llvm["commit"]
    return re.search(rf"[( ]{re.escape(revision)}\)", line) is not None


# Verify both compiler and linker banners. A matching Clang version alone cannot establish that
# LLD came from the same revision.
# https://docs.kernel.org/kbuild/llvm.html#the-llvm-argument
# https://github.com/torvalds/linux/blob/v7.4/Makefile#L744-L751
# https://github.com/torvalds/linux/blob/v7.4/scripts/ld-version.sh#L24-L53
def check_tools(tools: Path, llvm: LLVM) -> None:
    for binary, banner in (("clang", "clang version"), ("ld.lld", "LLD")):
        output: str = subprocess.check_output([tools / binary, "--version"], text=True)
        line: str = output.partition("\n")[0]
        if f"{banner} {llvm['version']} " not in line or not matches_revision(line, llvm):
            raise ValueError(f"{binary} differs from the LLVM release tag: {line}")


# Verify before extraction. Stage under the target parent for a same-filesystem rename only after
# both tools pass.
# https://www.kernel.org/category/signatures.html#the-scripted-version
# https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.rename
def install(llvm: LLVM) -> None:
    validate(llvm)
    if "package" in llvm:
        subprocess.run(["sh", "ci/install-llvm-apt.sh", llvm["package"]], check=True)
        return
    target: Path = build_tools(llvm).parent
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        dest: Path = Path(tmp)
        name: str = target.name + ".tar"
        signed_tar(FILES, name, dest, SIGNERS, sha256=llvm["sha256"][native_arch()])
        subprocess.run(["tar", "-xJf", dest / (name + ".xz"), "-C", dest], check=True)
        tree: Path = dest / target.name
        check_tools(tree / "bin", llvm)
        tree.rename(target)


# Separate explicit local discovery from manifest replay. Reject a different host release before
# installing native binaries.
# https://docs.python.org/3.11/library/argparse.html#argparse.ArgumentParser.add_mutually_exclusive_group
# https://man7.org/linux/man-pages/man5/os-release.5.html#OPTIONS
def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--latest", action="store_true", help="resolve the current release")
    source.add_argument("--manifest", type=Path, help="use the frozen release plan")
    parser.add_argument("--install", action="store_true", help="install the selected native tools")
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
            raise ValueError(f"LLVM tools require Ubuntu {llvm['ubuntu']}, found {host}")
    if options.install:
        install(llvm)
    else:
        validate(llvm)
    print(json.dumps(llvm, indent=2))


if __name__ == "__main__":
    main()
