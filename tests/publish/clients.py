"""Select the distribution images used to read signed test and release repositories."""

import json
import re
import subprocess
import sys


# Read Skopeo's Tags array from the upstream repository. Allow three retries with its default
# backoff and bound the whole lookup to one minute within the ten-minute Checks job.
# A failed lookup must stop the test, not silently shorten the client list.
# https://manpages.ubuntu.com/manpages/resolute/man1/skopeo-list-tags.1.html#Docker_Transport
# https://manpages.ubuntu.com/manpages/resolute/man1/skopeo-list-tags.1.html#options
# https://docs.python.org/3.11/library/subprocess.html#subprocess.check_output
def latest_two(repository: str, release: str) -> list[str]:
    raw: bytes = subprocess.check_output(
        ["skopeo", "list-tags", "--retry-times", "3", f"docker://docker.io/{repository}"],
        timeout=60,
    )
    tags: set[str] = set(json.loads(raw)["Tags"])
    # Derive branches from final releases only. Sorting numeric components handles 10 after 9
    # and a new Alpine major without assuming that its predecessor was in the same major.
    # Require the corresponding rolling tags so we never substitute frozen install media.
    # https://hub.docker.com/r/rockylinux/rockylinux#user-content-rolling-builds
    # https://hub.docker.com/_/alpine#user-content-supported-tags-and-respective-dockerfile-links
    # https://docs.python.org/3.11/library/re.html#re.fullmatch
    published: set[str] = {t.rsplit(".", 1)[0] for t in tags if re.fullmatch(release, t)}
    newest: list[str] = sorted(
        published, key=lambda t: tuple(map(int, t.split("."))), reverse=True
    )[:2]
    if len(newest) != 2:
        raise ValueError(f"{repository}: expected two stable branches, got {newest}")
    if missing := set(newest) - tags:
        raise ValueError(f"{repository}: missing rolling tags {sorted(missing)}")
    return [f"{repository}:{tag}" for tag in newest]


# This is the consumer matrix. Packaging tools and the QEMU initramfs have separate baselines.
# Debian publishes both suite aliases. Ubuntu's latest tracks the newest LTS and rolling
# tracks the newest release, even when that release is itself an LTS. Exclude devel.
# https://www.debian.org/releases/
# https://hub.docker.com/_/debian#user-content-supported-tags-and-respective-dockerfile-links
# https://hub.docker.com/_/ubuntu#user-content-whats-in-this-image
def images(fmt: str) -> list[str]:
    if fmt == "deb":
        return ["debian:stable", "debian:oldstable", "ubuntu:latest", "ubuntu:rolling"]
    # Fedora Release Engineering assigns latest to stable. Its highest numbered image may
    # be Rawhide. Rocky publishes X.Y releases and updates the X images independently.
    # https://hub.docker.com/_/fedora#user-content-fedora
    # https://docs.rockylinux.org/releases/#current-supported-releases
    # https://hub.docker.com/r/rockylinux/rockylinux#user-content-rolling-builds
    if fmt == "rpm":
        return ["fedora:latest", *latest_two("rockylinux/rockylinux", r"[0-9]+\.[0-9]+")]
    # Alpine branches at X.Y. Exclude edge, date tags and prereleases such as X.Y.0_rc1.
    # https://alpinelinux.org/releases/
    # https://hub.docker.com/_/alpine#user-content-supported-tags-and-respective-dockerfile-links
    if fmt == "apk":
        return latest_two("alpine", r"[0-9]+\.[0-9]+\.[0-9]+")
    raise ValueError(f"Unknown package format: {fmt}")


# Only fixed names and numeric tags enter the shell loop. Emit nothing until selection succeeds.
# https://docs.python.org/3.11/library/functions.html#print
if __name__ == "__main__":
    print(*images(sys.argv[1]))
