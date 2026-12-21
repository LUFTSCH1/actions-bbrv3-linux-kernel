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
from urllib.request import Request, urlopen

from ci import llvm
from ci.models import BuildPlan, Checkout, Inputs, Plan
from ci.naming import TAG, release_id

PreviousRelease: TypeAlias = tuple[str, int, str]

GOOGLE: Final[str] = "https://github.com/google/bbr.git"
KERNEL: Final[str] = "https://www.kernel.org/releases.json"
GIT_OID: Final[re.Pattern[str]] = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
VERSION: Final[re.Pattern[str]] = re.compile(r"[1-9]\d*\.\d+(?:\.\d+)?")
DATED: Final[re.Pattern[str]] = re.compile(r"bbr-?v3-(\d{4}-\d{2}-\d{2})(?:-(\d+))?")


def read_json(url: str, **headers: str) -> dict[str, object]:
    with urlopen(Request(url, headers=headers), timeout=45) as response:
        data: object = json.load(response)
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object from {url}")
    return data


def version_key(value: str) -> tuple[int, int, int]:
    if not VERSION.fullmatch(value):
        raise ValueError(f"Invalid Linux release: {value}")
    major, minor, *patch = map(int, value.split("."))
    return major, minor, patch[0] if patch else 0


def stable(feed: Mapping[str, object]) -> str:
    releases: object = feed.get("releases")
    if not isinstance(releases, list):
        raise ValueError("Expected a kernel.org release list")
    latest: object = feed.get("latest_stable")
    recommended: object = latest.get("version") if isinstance(latest, dict) else None
    if "latest_stable" in feed and not isinstance(recommended, str):
        raise ValueError("Malformed kernel.org latest_stable")

    versions: list[str] = []
    for row in releases:
        if not isinstance(row, dict) or not isinstance(row.get("version"), str):
            raise ValueError("Malformed kernel.org release")
        version: str = row["version"]
        if row.get("iseol") or not VERSION.fullmatch(version):
            continue
        # A final x.y release can still be labelled mainline until the next cycle.
        if row.get("moniker") == "stable" or (
            row.get("moniker") == "mainline" and version == recommended
        ):
            versions.append(version)
    if not versions:
        raise ValueError("kernel.org reported no stable release")
    newest: str = max(versions, key=version_key)
    if recommended is not None and newest != recommended:
        raise ValueError("kernel.org latest_stable disagrees with the release list")
    return newest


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


def recipe() -> str:
    files: bytes = subprocess.check_output(
        [
            "git",
            "ls-files",
            "--stage",
            "-z",
            "--",
            "ci",
            "config",
            "packaging",
            "patches",
            "setup",
            ".github/workflows/release.yml",
        ]
    )
    return hashlib.sha256(files).hexdigest()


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
    body: object = data.get("body")
    name: object = data.get("tag_name")
    match: re.Match[str] | None = (
        re.search(r"<!-- kvmnet:([0-9a-f]{64}) -->", body) if isinstance(body, str) else None
    )
    tag: re.Match[str] | None = TAG.fullmatch(name) if isinstance(name, str) else None
    if not tag or not match or tag[3] != match[1][:12]:
        raise ValueError("Latest release is not managed by kvmnet")
    return tag[1], int(tag[2]), match[1]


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
        # Resolve LLVM once, after deduplication, so toolchain releases never trigger builds.
        build = {**request, **project, "llvm": llvm.resolve()}
        print(json.dumps(build, indent=2))
    else:
        print("Already published")
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as output:
            print("build=" + ("true" if build else "false"), file=output)
            print("plan=" + json.dumps(build, separators=(",", ":")), file=output)
    elif build:
        Path("work").mkdir(exist_ok=True)
        Path("work/plan.json").write_text(json.dumps(build, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
