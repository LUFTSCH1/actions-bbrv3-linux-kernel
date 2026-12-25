"""Check the repository clients offline with unordered Skopeo tag listings."""

import json
import re
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.publish.clients import images


# Model Skopeo's Tags array, including non-release tags that sort above the stable branches.
# https://manpages.ubuntu.com/manpages/resolute/man1/skopeo-list-tags.1.html#Docker_Transport
def listing(*tags: str) -> bytes:
    return json.dumps({"Tags": tags}).encode()


class RepositoryClients(unittest.TestCase):
    # The host shell treats each container program as one quoted argument. Parse it
    # separately without executing any package operations on the test host.
    # https://manpages.debian.org/trixie/dash/dash.1.en.html#noexec
    # https://docs.docker.com/reference/cli/docker/container/run/#description
    def test_container_shell_syntax(self) -> None:
        for name, count in (("repositories", 2), ("apk-repository", 1)):
            script = Path(f"tests/publish/{name}.sh").read_text()
            programs = re.findall(r"\bsh -ec '([^']+)'", script)
            self.assertEqual(len(programs), count)
            for index, program in enumerate(programs):
                with self.subTest(script=name, client=index):
                    subprocess.run(["sh", "-n"], input=program, text=True, check=True)

    # Keep both Ubuntu aliases even when the newest release is an LTS. A numeric maximum
    # can select a development image. Both distributions already maintain the aliases.
    # https://www.debian.org/releases/
    # https://hub.docker.com/_/ubuntu#user-content-whats-in-this-image
    def test_debian_and_ubuntu_release_aliases(self) -> None:
        with patch("tests.publish.clients.subprocess.check_output") as lookup:
            self.assertEqual(
                images("deb"),
                ["debian:stable", "debian:oldstable", "ubuntu:latest", "ubuntu:rolling"],
            )
            lookup.assert_not_called()

    # Fedora also numbers Rawhide. Use just the stable alias. Rocky's previous release means
    # the previous major, even when several minor tags exist for the latest one.
    # https://hub.docker.com/_/fedora#user-content-fedora
    # https://hub.docker.com/r/rockylinux/rockylinux#user-content-rolling-builds
    def test_fedora_stable_and_two_rocky_majors(self) -> None:
        tags: bytes = listing("9.9", "10.1", "8", "latest", "8.10", "10", "11.0-rc1", "9", "10.3")
        with patch("tests.publish.clients.subprocess.check_output", return_value=tags) as lookup:
            self.assertEqual(
                images("rpm"),
                ["fedora:latest", "rockylinux/rockylinux:10", "rockylinux/rockylinux:9"],
            )
            self.assertEqual(
                lookup.call_args.args[0][-1], "docker://docker.io/rockylinux/rockylinux"
            )

    # A new patch cannot consume the previous branch's slot. A new major can move both slots.
    # https://alpinelinux.org/releases/
    def test_alpine_branches_roll_across_major_versions(self) -> None:
        tags: tuple[str, ...] = (
            "edge",
            "20261128",
            "3.9",
            "3.9.1",
            "3.24",
            "3.24.4",
            "3.25.0",
            "3.25",
            "3.25.1",
            "3.26.0_rc1",
            "4.0",
        )
        with patch(
            "tests.publish.clients.subprocess.check_output",
            side_effect=[listing(*tags), listing(*tags, "4.0.0")],
        ):
            self.assertEqual(images("apk"), ["alpine:3.25", "alpine:3.24"])
            self.assertEqual(images("apk"), ["alpine:4.0", "alpine:3.25"])

    # Reject missing rolling aliases and propagate registry errors so a partial matrix cannot pass.
    # https://docs.python.org/3.11/library/subprocess.html#subprocess.check_output
    def test_missing_branch_or_failed_lookup_stops_selection(self) -> None:
        for tags in (listing("10", "10.2"), listing("8", "8.10", "9", "9.9", "10.3")):
            with (
                self.subTest(tags=tags),
                patch("tests.publish.clients.subprocess.check_output", return_value=tags),
                self.assertRaisesRegex(ValueError, "rockylinux"),
            ):
                images("rpm")
        with (
            patch(
                "tests.publish.clients.subprocess.check_output",
                side_effect=subprocess.CalledProcessError(1, "skopeo"),
            ),
            self.assertRaises(subprocess.CalledProcessError),
        ):
            images("apk")
