"""Resolve immutable inputs. Only a completed release can suppress a rebuild."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Final, TypeAlias, overload
from urllib.error import HTTPError

from ci import llvm
from ci.metadata import read_json
from ci.models import BuildPlan, Checkout, Inputs, Plan
from ci.naming import GIT_OID, TAG, release_id

PreviousRelease: TypeAlias = tuple[str, int, str]

GOOGLE: Final[str] = "https://github.com/google/bbr.git"
KERNEL: Final[str] = "https://www.kernel.org/releases.json"
# Accept final x.y and x.y.z releases only. The project normalizes x.y to x.y.0 for package
# comparisons.
# https://www.kernel.org/category/releases.html#releases-faq
# https://www.kernel.org/releases.json
VERSION: Final[re.Pattern[str]] = re.compile(r"[1-9]\d*\.\d+(?:\.\d+)?")
DATED: Final[re.Pattern[str]] = re.compile(r"bbr-?v3-(\d{4}-\d{2}-\d{2})(?:-(\d+))?")


# Compare numeric final releases. Reject unrecognized suffixes before ordering to avoid silently
# promoting a prerelease.
# https://www.kernel.org/category/releases.html#releases-faq
def version_key(value: str) -> tuple[int, int, int]:
    if not VERSION.fullmatch(value):
        raise ValueError(f"Invalid Linux release: {value}")
    major, minor, *patch = map(int, value.split("."))
    return major, minor, patch[0] if patch else 0


# Follow latest_stable and cross-check the release list. Fail closed on a missing or end-of-life
# row rather than silently switching series.
# https://www.kernel.org/releases.json
# https://www.kernel.org/category/releases.html#releases-faq
def stable(feed: Mapping[str, object]) -> str:
    """Follow kernel.org's latest stable release without falling back to another series."""
    latest: object = feed.get("latest_stable")
    version: object = latest.get("version") if isinstance(latest, dict) else None
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError("Missing or invalid kernel.org latest_stable.version")

    # A final x.y can still be labelled mainline until the next cycle.
    releases: object = feed.get("releases")
    if isinstance(releases, list) and any(
        isinstance(row, dict)
        and row.get("version") == version
        and row.get("moniker") in ("stable", "mainline")
        and not row.get("iseol")
        for row in releases
    ):
        return version
    raise ValueError(
        f"kernel.org latest_stable {version} is not an active stable or mainline release"
    )


# Git advertises an annotated tag object and its peeled target. Compare commits and retain
# same-named branches separately. The dated ref convention belongs to Google.
# https://git-scm.com/docs/git-ls-remote.html#_output
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/README.md#L23-L40
def google_refs(output: str) -> dict[str, str]:
    heads: dict[str, str] = {}
    tags: dict[str, str] = {}
    dated: dict[str, tuple[str, int]] = {}
    for line in output.splitlines():
        sha, ref = line.split()
        tag: bool = ref.startswith("refs/tags/")
        name: str = ref.removeprefix("refs/heads/").removeprefix("refs/tags/").removesuffix("^{}")
        match: re.Match[str] | None = DATED.fullmatch(name)
        if match:
            dated[name] = (match[1], int(match[2] or 0))
        elif name != "v3" or tag:
            continue
        if tag:
            if ref.endswith("^{}") or name not in tags:
                tags[name] = sha
        else:
            heads[name] = sha
    # Keep the documented v3 head as an anchor. Compare the dated suffix numerically so revision
    # 10 wins over 9.
    # https://git-scm.com/docs/git-ls-remote.html#_examples
    if "v3" not in heads:
        raise ValueError("Missing Google BBR v3 branch")
    result: dict[str, str] = {"v3": heads.pop("v3")}
    if dated:
        latest: str = max(dated, key=lambda v: (dated[v], v))
        result[latest] = heads[latest] if latest in heads else tags[latest]
        # A branch and tag can share a name. Track both if their commits diverge.
        if latest in tags and tags[latest] != result[latest]:
            result[f"refs/tags/{latest}"] = tags[latest]
    if not all(GIT_OID.fullmatch(oid) for oid in result.values()):
        raise ValueError("Unexpected Git object ID")
    return result


# Bind the build to its checked-out commit. Git reports the repository's own object format, which
# can differ from the upstream repositories.
# https://git-scm.com/docs/git-rev-parse.html#Documentation/git-rev-parse.txt---show-object-formatstorageinputoutputcompat
# https://docs.github.com/en/actions/reference/workflows-and-actions/variables#default-environment-variables
def checkout() -> Checkout:
    fmt: str = subprocess.check_output(
        ["git", "rev-parse", "--show-object-format"], text=True
    ).strip()
    commit: str = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if len(commit) != {"sha1": 40, "sha256": 64}.get(fmt) or not GIT_OID.fullmatch(commit):
        raise ValueError("Invalid Git checkout")
    if os.environ.get("GITHUB_SHA", commit) != commit:
        raise ValueError("Workflow and checkout commits differ")
    return {"commit": commit, "object_format": fmt}


# Hash NUL-delimited index entries, including modes and paths. This project rebuilds for recipe
# and licence changes. Editorial documentation and tests alone do not trigger publication.
# https://git-scm.com/docs/git-ls-files.html#OUTPUT
# https://git-scm.com/docs/git-ls-files.html#_options
def recipe() -> str:
    files: bytes = subprocess.check_output(
        [
            "git",
            "ls-files",
            "--stage",
            "-z",
            "--",
            "LICENSE",
            "ci",
            "config",
            "packaging",
            "patches",
            "setup",
            ".github/workflows/release.yml",
        ]
    )
    return hashlib.sha256(files).hexdigest()


# Only a published, non-prerelease marker can suppress a build. Treat a missing release as
# bootstrap and propagate other API errors.
# https://docs.github.com/en/rest/releases/releases#get-the-latest-release
def last_release(repo: str) -> PreviousRelease | None:
    try:
        data: dict[str, object] = read_json(
            f"https://api.github.com/repos/{repo}/releases/latest",
            Authorization="Bearer " + os.environ["GH_TOKEN"],
        )
    except HTTPError as error:
        if error.code != 404:
            raise
        error.close()
        return None
    # Our tag carries a short identifier for filenames. Require the matching full identity in the
    # release body before trusting it as a checkpoint.
    # https://docs.github.com/en/rest/releases/releases#get-the-latest-release--code-samples
    body: object = data.get("body")
    name: object = data.get("tag_name")
    match: re.Match[str] | None = (
        re.search(r"<!-- kvmnet:([0-9a-f]{64}) -->", body) if isinstance(body, str) else None
    )
    tag: re.Match[str] | None = TAG.fullmatch(name) if isinstance(name, str) else None
    if not tag or not match or tag[3] != match[1][:12]:
        raise ValueError("Latest release is not managed by kvmnet")
    # Warn on unchanged builds too. The public expiry marker is advisory. It never grants trust
    # or changes the build identity. Only the offline maintainer extends the signing certificate.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#setting-a-warning-message
    # https://www.gnupg.org/documentation/manuals/gnupg/OpenPGP-Key-Management.html#index-quick_002dset_002dexpire
    if isinstance(body, str):
        expiry: re.Match[str] | None = re.search(r"<!-- kvmnet-gpg-expires:([0-9]{1,12}) -->", body)
        if expiry and int(expiry[1]) <= time.time() + 90 * 86400:
            print(
                "::warning::OpenPGP key expires within 90 days or has expired. See docs/release.md"
            )
    return tag[1], int(tag[2]), match[1]


# Without a previous release the plan cannot be skipped. Expose that narrower return type to
# callers.
# https://docs.python.org/3.11/library/typing.html#typing.overload
@overload
def plan(
    linux: str, heads: dict[str, str], digest: str, previous: None, now: int, force: bool = False
) -> Plan: ...


@overload
def plan(
    linux: str,
    heads: dict[str, str],
    digest: str,
    previous: PreviousRelease,
    now: int,
    force: bool = False,
) -> Plan | None: ...


def plan(
    linux: str,
    heads: dict[str, str],
    digest: str,
    previous: PreviousRelease | None,
    now: int,
    force: bool = False,
) -> Plan | None:
    # Sort nested keys for repeatable input identities. Reject kernel downgrades and advance the
    # package serial even if a forced release shares a timestamp.
    # https://docs.python.org/3.11/library/json.html#json.dumps
    # https://www.debian.org/doc/debian-policy/ch-controlfields.html#version
    # https://rpm.org/docs/latest/manual/spec.html#release
    sources: Inputs = {"linux": linux, "google": heads, "recipe": digest}
    identity: str = hashlib.sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()
    if previous:
        old, serial, released = previous
        if version_key(linux) < version_key(old):
            raise ValueError("Upstream version rollback refused")
        if identity == released and not force:
            return None
        now = max(now, serial + 1)
    version: str = ".".join(map(str, version_key(linux)))
    abi: str = release_id(version, now, identity)
    return {
        **sources,
        "identity": identity,
        "serial": now,
        "version": version,
        "tag": f"v{abi}",
        "abi": abi,
    }


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser()
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--force", action="store_true")
    options: argparse.Namespace = parser.parse_args()
    project: Checkout = checkout()
    # Request only v3 and dated candidates. A finite timeout keeps an unavailable remote from
    # blocking the whole planning job.
    # https://git-scm.com/docs/git-ls-remote.html#_options
    linux: str = stable(read_json(KERNEL))
    refs: str = subprocess.check_output(
        ["git", "ls-remote", GOOGLE, "refs/heads/v3", "refs/heads/bbr*v3-*", "refs/tags/bbr*v3-*"],
        text=True,
        timeout=90,
    )
    previous: PreviousRelease | None = (
        last_release(os.environ["GITHUB_REPOSITORY"]) if options.publish else None
    )
    request: Plan | None = plan(
        linux, google_refs(refs), recipe(), previous, int(time.time()), options.force
    )
    build: BuildPlan | None = None
    if request:
        # A scheduled poll can wait for the next interval when the two architectures are out of
        # sync. Explicit builds must report the missing tools as a failure.
        # https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule
        # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#adding-a-job-summary
        # Resolve LLVM once, after deduplication, so toolchain releases never trigger builds.
        try:
            build = {**request, **project, "llvm": llvm.resolve()}
        except llvm.PackagesPending as error:
            if (
                not options.publish
                or options.force
                or os.environ.get("GITHUB_EVENT_NAME") != "schedule"
            ):
                raise SystemExit(str(error)) from error
            message: str = f"{error} Will check again on the next poll."
            print(f"::notice title=Build deferred::{message}")
            if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
                with open(summary, "a", encoding="utf8") as report:
                    print(f"### Build deferred\n\n{message}", file=report)
        else:
            print(json.dumps(build, indent=2))
    else:
        print("Already published")
    # One physical record per job output. Compact JSON escapes embedded newlines and preserves one
    # immutable plan for all matrix jobs.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#setting-an-output-parameter
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as output:
            print("build=" + ("true" if build else "false"), file=output)
            print("plan=" + json.dumps(build, separators=(",", ":")), file=output)
            if build:
                print(f"ubuntu={build['llvm']['ubuntu']}", file=output)
    elif build:
        Path("work").mkdir(exist_ok=True)
        Path("work/plan.json").write_text(json.dumps(build, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
