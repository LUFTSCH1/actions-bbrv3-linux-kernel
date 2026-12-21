import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import Final
from unittest.mock import patch

from fixtures import SOURCE

from ci.build import configure_bbr, unpack
from ci.models import BBR, SourceManifest
from ci.source import (
    algorithm,
    digest,
    git,
    resolve_google,
    transplant,
    verified_base,
    wire_default,
)

V3: Final[str] = '#define BBR_VERSION 3\n.name = "bbr",\ninflight_hi inflight_lo PROBE_UP\n'


class Transplant(unittest.TestCase):
    def setUp(self) -> None:
        self.root: Path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.diff: Path = self.root / "out.patch"
        self.file: Path = self.root / "net/ipv4/tcp_bbr.c"
        self.file.parent.mkdir(parents=True)
        git(self.root, "init", "-q", "--object-format=sha1")
        git(self.root, "config", "core.autocrlf", "false")
        git(self.root, "config", "user.name", "Fixture")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        self.base: str = self.commit("original\n")
        (self.root / "gce-install.sh").write_text("ignored\n")
        self.tip: str = self.commit(V3)
        git(self.root, "checkout", "-q", "--detach", self.base)

    def commit(self, content: str) -> str:
        self.file.write_text(content, newline="\n")
        git(self.root, "add", ".")
        git(self.root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "fixture")
        return git(self.root, "rev-parse", "HEAD").strip()

    def remote(self, ref: str) -> str:
        if os.name != "nt":
            # Exercise shallow and filtered fetches through Git's upload-pack in CI.
            git(self.root, "config", "uploadpack.allowFilter", "true")
            return self.root.as_uri()
        archive: Path = self.root / ".git" / "fixture.bundle"
        git(self.root, "bundle", "create", str(archive), ref)
        return str(archive)

    def test_non_release_base_reachable_through_merged_network_branch(self) -> None:
        # The Google series starts at an ordinary commit on the network branch.
        git(self.root, "checkout", "-q", "-b", "stable", self.base)
        self.commit("stable work\n")
        git(self.root, "checkout", "-q", "-b", "network", self.base)
        (self.root / "driver.c").write_text("driver change\n")
        base: str = self.commit("original\n")
        git(self.root, "checkout", "-q", "stable")
        git(
            self.root, "-c", "commit.gpgsign=false", "merge", "--no-ff", "-q", "-m", "network", base
        )
        git(self.root, "-c", "tag.gpgsign=false", "tag", "v7.3.10")
        remote: str = self.remote("refs/tags/v7.3.10")
        git(self.root, "checkout", "-q", "--detach", base)
        tip: str = self.commit(V3)
        with patch("ci.source.linux_remote", return_value=remote):
            self.assertEqual(verified_base(self.root, tip, "7.3.10"), base)

    def test_base_fails_closed_on_unrelated_or_integrated_history(self) -> None:
        with patch("ci.source.linux_history", return_value=set()):
            with self.assertRaisesRegex(ValueError, "No upstream base"):
                verified_base(self.root, self.tip, "7.3.10")
        with patch("ci.source.linux_history", return_value={self.tip, self.base}):
            with self.assertRaisesRegex(ValueError, "already in Linux"):
                verified_base(self.root, self.tip, "7.3.10")

    def test_unreviewed_merge_inside_google_series_stops_port(self) -> None:
        (self.root / "extra.c").write_text("other work\n")
        self.commit("original\n")
        git(self.root, "-c", "commit.gpgsign=false", "merge", "-q", "-m", "merge", self.tip)
        with patch("ci.source.linux_history", return_value={self.base}):
            with self.assertRaisesRegex(ValueError, "Review merge"):
                verified_base(self.root, "HEAD", "7.3.10")

    def test_split_series_on_untracked_tarball_in_sha256_checkout(self) -> None:
        config: Path = self.file.with_name("Kconfig")
        default: str = (
            'config DEFAULT_TCP_CONG\n\tdefault "bbr" if DEFAULT_BBR\n\tdefault "cubic"\n'
        )
        config.write_text(default, newline="\n")
        base: str = self.commit("original\n")
        config.write_text("config TCP_CONG_BBR3\nconfig DEFAULT_BBR3\n" + default, newline="\n")
        self.file.with_name("tcp_bbr3.c").write_text(V3.replace('"bbr"', '"bbr3"'), newline="\n")
        tip: str = self.commit("original\n")
        git(self.root, "-c", "tag.gpgsign=false", "tag", "v3")
        remote: str = self.remote("refs/tags/v3")

        outer: Path = self.root / "project"
        outer.mkdir()
        git(outer, "init", "-q", "--object-format=sha256")
        tree: Path = outer / "work/linux"
        ipv4: Path = tree / "net/ipv4"
        ipv4.mkdir(parents=True)
        (ipv4 / "Kconfig").write_text(default, newline="\n")
        with patch("ci.source.GOOGLE", remote):
            self.assertEqual(resolve_google(tree, {"v3": tip}), tip)
        self.assertEqual(git(tree, "rev-parse", "--show-object-format").strip(), "sha1")
        info: BBR = transplant(tree, base, tip, self.diff)
        self.assertEqual(info["name"], "bbr3")
        git(tree, "apply", "--reverse", str(self.diff))
        self.assertFalse((ipv4 / "tcp_bbr3.c").exists())
        self.assertEqual((ipv4 / "Kconfig").read_text(), default)
        git(tree, "apply", str(self.diff))
        self.assertEqual(algorithm(tree), info)
        self.assertIn('default "bbr3" if DEFAULT_BBR3', (ipv4 / "Kconfig").read_text())

    def test_colliding_disconnect_resets_survive_patch_replay(self) -> None:
        tcp: Path = self.file.with_name("tcp.c")
        anchor: str = "\ttp->rcv_ooopack = 0;\n"
        credit: str = "\ttp->rcv_collapse_credit = 0;\n"
        reset: str = "\ttp->fast_ack_mode = 0;\n"
        tcp.write_text(anchor, newline="\n")
        base: str = self.commit("original\n")
        tcp.write_text(anchor + reset, newline="\n")
        tip: str = self.commit(V3)
        git(self.root, "checkout", "-q", "--detach", base)
        tcp.write_text(anchor + credit, newline="\n")
        stable: str = self.commit("original\n")
        transplant(self.root, base, tip, self.diff)
        self.assertEqual(tcp.read_text(), anchor + credit + reset)
        git(self.root, "reset", "--hard", stable)
        git(self.root, "apply", str(self.diff))
        self.assertEqual(tcp.read_text(), anchor + credit + reset)

    def test_extra_tcp_changes_cannot_be_silently_dropped(self) -> None:
        tcp: Path = self.file.with_name("tcp.c")
        anchor: str = "\ttp->rcv_ooopack = 0;\n"
        tcp.write_text(anchor, newline="\n")
        base: str = self.commit("original\n")
        tcp.write_text(anchor + "\ttp->fast_ack_mode = 0;\nother change\n", newline="\n")
        tip: str = self.commit(V3)
        git(self.root, "checkout", "-q", "--detach", base)
        tcp.write_text(anchor + "\ttp->rcv_collapse_credit = 0;\n", newline="\n")
        with self.assertRaises(subprocess.CalledProcessError):
            transplant(self.root, base, tip, self.diff)
        self.assertFalse(self.diff.exists())

    def test_effective_patch_replays_on_clean_source(self) -> None:
        info: BBR = transplant(self.root, self.base, self.tip, self.diff)
        self.assertEqual(info["name"], "bbr")
        self.assertNotIn("gce-install", self.diff.read_text())
        git(self.root, "reset", "--hard", self.base)
        git(self.root, "apply", str(self.diff))
        self.assertEqual(algorithm(self.root), info)

    def test_build_replays_artifact_outside_enclosing_checkout(self) -> None:
        src: Path = self.root / "source"
        src.mkdir()
        diff: Path = src / "bbr.patch"
        info: BBR = transplant(self.root, self.base, self.tip, diff)
        git(self.root, "reset", "--hard", self.base)
        archive: Path = src / "linux-7.3.10.tar.xz"
        archive.with_suffix(".sign").touch()
        with tarfile.open(archive, "w:xz", preset=0) as bundle:
            bundle.add(self.file, arcname="linux-7.3.10/net/ipv4/tcp_bbr.c")
        metadata: SourceManifest = {
            **SOURCE,
            "linux_sha256": digest(archive),
            "patch_sha256": digest(diff),
            "bbr": info,
        }
        dest: Path = self.root / "work/linux"
        unpack(src, dest, metadata)
        self.assertEqual(algorithm(dest), info)
        self.assertEqual(self.file.read_text(), "original\n")
        diff.write_text("tampered")
        with self.assertRaisesRegex(ValueError, "artifact mismatch"):
            unpack(src, self.root / "another", metadata)

    def test_conflict_is_fatal(self) -> None:
        self.commit("incompatible stable edit\n")
        with self.assertRaises(subprocess.CalledProcessError):
            transplant(self.root, self.base, self.tip, self.diff)
        self.assertFalse(self.diff.exists())

    def test_v1_cannot_pass(self) -> None:
        self.file.write_text(V3.replace("VERSION 3", "VERSION 1"))
        with self.assertRaises(ValueError):
            algorithm(self.root)

    def test_missing_bbr3_default_is_wired_once(self) -> None:
        self.file.with_name("tcp_bbr3.c").write_text(V3.replace('"bbr"', '"bbr3"'))
        config: Path = self.file.with_name("Kconfig")
        config.write_text(
            'config TCP_CONG_BBR3\nconfig DEFAULT_BBR\n\tdefault "bbr" if DEFAULT_BBR\n'
        )
        wire_default(self.root)
        wire_default(self.root)
        self.assertEqual(config.read_text().count("config DEFAULT_BBR3\n"), 1)
        self.assertIn('default "bbr3" if DEFAULT_BBR3', config.read_text())

    def test_existing_choice_with_missing_string_mapping(self) -> None:
        self.file.with_name("tcp_bbr3.c").write_text(V3.replace('"bbr"', '"bbr3"'))
        config: Path = self.file.with_name("Kconfig")
        config.write_text(
            "config TCP_CONG_BBR3\nconfig DEFAULT_BBR\n"
            'config DEFAULT_BBR3\n\tbool "BBR3" if TCP_CONG_BBR3=y\n'
            'config DEFAULT_TCP_CONG\n\tdefault "bbr" if DEFAULT_BBR\n'
            '\tdefault "cubic"\n',
            newline="\n",
        )
        wire_default(self.root)
        wire_default(self.root)
        data: str = config.read_text()
        mapping: str = 'default "bbr3" if DEFAULT_BBR3'
        self.assertEqual(data.count("config DEFAULT_BBR3"), 1)
        self.assertEqual(data.count(mapping), 1)
        self.assertLess(data.index(mapping), data.index('default "cubic"'))
        config.write_text(data.replace(mapping, 'default "reno" if DEFAULT_BBR3'))
        with self.assertRaisesRegex(ValueError, "Unexpected TCP default mapping"):
            wire_default(self.root)

    def test_split_google_layout(self) -> None:
        self.file.with_name("tcp_bbr3.c").write_text(V3.replace('"bbr"', '"bbr3"'))
        self.file.with_name("Makefile").write_text("obj-$(CONFIG_TCP_CONG_BBR3) += tcp_bbr3.o\n")
        info: BBR = algorithm(self.root)
        self.assertEqual(info["name"], "bbr3")
        self.assertIn("CONFIG_DEFAULT_BBR3=y", configure_bbr(self.root, info))
