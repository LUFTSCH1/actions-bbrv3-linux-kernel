import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import Final
from unittest.mock import patch

from ci.core.models import BBR, SourceManifest
from ci.kernel.build import configure_bbr, unpack
from ci.upstream.archives import source_hashes
from ci.upstream.bbr import algorithm, git, native_series, resolve_google, transplant, verified_base
from tests.fixtures import SOURCE

# Model native and split Google layouts with explicit version and registration evidence. Keep the
# competing Makefile rules visible to ambiguity tests.
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L75
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L2204-L2210
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/Makefile#L45-L50
V3: Final[str] = '#define BBR_VERSION 3\n.name = "bbr",\ninflight_hi inflight_lo PROBE_UP\n'
NATIVE: Final[str] = (
    'config TCP_CONG_BBR\n\ttristate "BBR TCP"\n\tdefault n\n\thelp\n\t  BBRv1\n\n'
    '\tconfig DEFAULT_BBR\n\t\tbool "BBR" if TCP_CONG_BBR=y\n\n'
    'config DEFAULT_TCP_CONG\n\tdefault "bbr" if DEFAULT_BBR\n\tdefault "cubic"\n'
)
SPLIT: Final[str] = NATIVE.replace(
    "\tconfig DEFAULT_BBR\n",
    'config TCP_CONG_BBR3\n\ttristate "BBRv3 TCP"\n\tdefault n\n\thelp\n\t  BBRv3\n\n'
    '\tconfig DEFAULT_BBR3\n\t\tbool "BBR3" if TCP_CONG_BBR3=y\n\n\tconfig DEFAULT_BBR\n',
)
BBR_RULE: Final[str] = "obj-$(CONFIG_TCP_CONG_BBR) += tcp_bbr.o\n"
SPLIT_RULE: Final[str] = "obj-$(CONFIG_TCP_CONG_BBR3) += tcp_bbr3.o\n"


# Use a local Git transport with separate object formats. Exercise shallow fetch and history
# checks without reaching a live remote.
# https://git-scm.com/docs/git-init.html#Documentation/git-init.txt---object-formatformat
# https://git-scm.com/docs/git-fetch.html#_options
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

    # Construct a network-branch base outside the release first-parent chain. Reject unrelated,
    # already integrated and unreviewed merge histories.
    # https://git-scm.com/docs/git-merge-base.html#_description
    # https://git-scm.com/docs/git-rev-list.html#_commit_limiting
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
        with patch("ci.upstream.bbr.linux_remote", return_value=remote):
            self.assertEqual(verified_base(self.root, tip, "7.3.10"), base)

    def test_base_fails_closed_on_unrelated_or_integrated_history(self) -> None:
        with patch("ci.upstream.bbr.linux_history", return_value=set()):
            with self.assertRaisesRegex(ValueError, "No upstream base"):
                verified_base(self.root, self.tip, "7.3.10")
        with patch("ci.upstream.bbr.linux_history", return_value={self.tip, self.base}):
            with self.assertRaisesRegex(ValueError, "already in Linux"):
                verified_base(self.root, self.tip, "7.3.10")

    def test_unreviewed_merge_inside_google_series_stops_port(self) -> None:
        (self.root / "extra.c").write_text("other work\n")
        self.commit("original\n")
        git(self.root, "-c", "commit.gpgsign=false", "merge", "-q", "-m", "merge", self.tip)
        with patch("ci.upstream.bbr.linux_history", return_value={self.base}):
            with self.assertRaisesRegex(ValueError, "Review merge"):
                verified_base(self.root, "HEAD", "7.3.10")

    # Replay a split series on an unpacked release inside a different Git object format. The
    # resulting patch must refer only to kernel paths.
    # https://git-scm.com/docs/git-apply.html#_options
    # https://git-scm.com/docs/git-write-tree.html#_description
    def test_split_series_on_untracked_tarball_in_sha256_checkout(self) -> None:
        config: Path = self.file.with_name("Kconfig")
        makefile: Path = self.file.with_name("Makefile")
        config.write_text(NATIVE, newline="\n")
        makefile.write_text(BBR_RULE, newline="\n")
        base: str = self.commit("original\n")
        config.write_text(SPLIT + '\tdefault "bbr3" if DEFAULT_BBR3\n', newline="\n")
        makefile.write_text(BBR_RULE + SPLIT_RULE, newline="\n")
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
        (ipv4 / "Kconfig").write_text(NATIVE, newline="\n")
        (ipv4 / "Makefile").write_text(BBR_RULE, newline="\n")
        (ipv4 / "tcp_bbr.c").write_text("stable v1\n", newline="\n")
        with patch("ci.upstream.bbr.GOOGLE", remote):
            self.assertEqual(resolve_google(tree, {"v3": tip}), tip)
        self.assertEqual(git(tree, "rev-parse", "--show-object-format").strip(), "sha1")
        index: str = git(tree, "write-tree")
        start, end = native_series(tree, base, tip)
        prepared: str = git(tree, "diff", start, end)
        self.assertNotIn("tcp_bbr3.c", prepared)
        self.assertNotIn("CONFIG_TCP_CONG_BBR3", prepared)
        self.assertIn('+.name = "bbr"', prepared)
        self.assertEqual(git(tree, "write-tree"), index)
        self.assertEqual((ipv4 / "tcp_bbr.c").read_text(), "stable v1\n")
        self.assertEqual(
            git(tree, "show", f"{tip}:net/ipv4/tcp_bbr3.c"), V3.replace('"bbr"', '"bbr3"')
        )
        info: BBR = transplant(tree, base, tip, self.diff)
        self.assertEqual(info, {"name": "bbr", "file": "tcp_bbr.c"})
        git(tree, "apply", "--reverse", str(self.diff))
        self.assertFalse((ipv4 / "tcp_bbr3.c").exists())
        self.assertEqual((ipv4 / "Kconfig").read_text(), NATIVE)
        self.assertEqual((ipv4 / "tcp_bbr.c").read_text(), "stable v1\n")
        git(tree, "apply", str(self.diff))
        self.assertEqual(algorithm(tree), info)
        self.assertEqual((ipv4 / "tcp_bbr.c").read_text(), V3)
        self.assertFalse((ipv4 / "tcp_bbr3.c").exists())
        self.assertEqual((ipv4 / "Makefile").read_text(), BBR_RULE)
        self.assertEqual(
            (ipv4 / "Kconfig").read_text(),
            NATIVE.replace("BBR TCP", "BBRv3 TCP").replace("BBRv1", "BBRv3"),
        )

    # Preserve both disconnect resets and independent hunks around a reviewed conflict. The replay
    # must contain the merged result.
    # https://github.com/torvalds/linux/blob/v7.4/net/ipv4/tcp.c#L3502-L3510
    # https://git-scm.com/docs/git-config.html#Documentation/git-config.txt-mergeconflictStyle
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

    def test_git_keeps_independent_hunks_in_a_conflicted_file(self) -> None:
        tcp: Path = self.file.with_name("tcp.c")
        anchor: str = "\ttp->rcv_ooopack = 0;\n"
        reset: str = "\ttp->fast_ack_mode = 0; /* new comment */\n"
        credit: str = "    tp->rcv_collapse_credit = 0;\n"
        context: str = "".join(f"same {i}\n" for i in range(8))
        tcp.write_text("old\n" + context + anchor, newline="\n")
        base: str = self.commit("original\n")
        tcp.write_text("new\n" + context + anchor + reset, newline="\n")
        tip: str = self.commit(V3)
        git(self.root, "checkout", "-q", "--detach", base)
        tcp.write_text("old\n" + context + anchor + credit, newline="\n")
        stable: str = self.commit("original\n")
        transplant(self.root, base, tip, self.diff)
        git(self.root, "reset", "--hard", stable)
        git(self.root, "apply", str(self.diff))
        self.assertEqual(tcp.read_text(), "new\n" + context + anchor + credit + reset)

    # Retain both Linux state and the new transport fields when changes share a structure. Check
    # the replayed tree rather than just the merge status.
    # https://github.com/torvalds/linux/blob/v7.4/include/linux/tcp.h#L234-L251
    def test_linux_74_keeps_bpf_flags_and_roccet_on_patch_replay(self) -> None:
        header: Path = self.root / "include/linux/tcp.h"
        header.parent.mkdir(parents=True)
        makefile: Path = self.file.with_name("Makefile")
        inq: bytes = b"\t\trecvmsg_inq : 1;/* Indicate # of bytes in queue upon recvmsg */\n"
        end: bytes = b"\t__cacheline_group_end(tcp_sock_read_txrx);\n"
        bbr: bytes = b"obj-$(CONFIG_TCP_CONG_BBR) += tcp_bbr.o\n"
        bic: bytes = b"obj-$(CONFIG_TCP_CONG_BIC) += tcp_bic.o\n"
        header.write_bytes(inq + end)
        self.file.with_name("Kconfig").write_text(NATIVE, newline="\n")
        makefile.write_bytes(bbr + bic)
        base: str = self.commit("original\n")

        flags: bytes = (
            b"\t\trecvmsg_inq : 1,/* Indicate # of bytes in queue upon recvmsg */\n"
            b"\t\tfast_ack_mode : 1, /* ack early */\n"
            b"\t\ttlp_orig_data_app_limited:1; /* app-limited before TLP rtx? */\n"
        )
        bbr3: bytes = b"obj-$(CONFIG_TCP_CONG_BBR3) += tcp_bbr3.o\n"
        header.write_bytes(flags + end)
        self.file.with_name("Kconfig").write_text(SPLIT, newline="\n")
        makefile.write_bytes(bbr + bbr3 + bic)
        self.file.with_name("tcp_bbr3.c").write_text(V3.replace('"bbr"', '"bbr3"'), newline="\n")
        tip: str = self.commit("original\n")

        git(self.root, "checkout", "-q", "--detach", base)
        bpf: bytes = b"#ifdef CONFIG_BPF\n\tu32\tbpf_tcp_ops_flags;\n#endif\n"
        roccet: bytes = b"obj-$(CONFIG_TCP_CONG_ROCCET) += tcp_roccet.o\n"
        header.write_bytes(inq + bpf + end)
        makefile.write_bytes(bbr + roccet + bic)
        stable: str = self.commit("original\n")
        info: BBR = transplant(self.root, base, tip, self.diff)
        git(self.root, "reset", "--hard", stable)
        git(self.root, "apply", str(self.diff))
        self.assertEqual(header.read_bytes(), flags + bpf + end)
        self.assertEqual(makefile.read_bytes(), bbr + roccet + bic)
        self.assertEqual(algorithm(self.root), info)
        self.assertIn("CONFIG_TCP_CONG_BBR=y", configure_bbr(self.root, info))

    # Reject competing registration rules or an unrelated TCP edit. Name normalization must not
    # erase changes outside the reviewed scope.
    # https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/Makefile#L45-L50
    # https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/Kconfig#L666-L701
    def test_ambiguous_bbr3_rule_stops_port(self) -> None:
        makefile: Path = self.file.with_name("Makefile")
        bbr: bytes = b"obj-$(CONFIG_TCP_CONG_BBR) += tcp_bbr.o\n"
        bbr3: bytes = b"obj-$(CONFIG_TCP_CONG_BBR3) += tcp_bbr3.o\n"
        makefile.write_bytes(bbr)
        base: str = self.commit("original\n")
        makefile.write_bytes(bbr + bbr3)
        tip: str = self.commit(V3)
        git(self.root, "checkout", "-q", "--detach", base)
        makefile.write_bytes(bbr + b"obj-$(CONFIG_TCP_CONG_ROCCET) += tcp_roccet.o\n" + bbr3)
        with self.assertRaisesRegex(ValueError, "Unresolved Google BBR conflict"):
            transplant(self.root, base, tip, self.diff)
        self.assertFalse(self.diff.exists())

    def test_extra_tcp_changes_cannot_be_silently_dropped(self) -> None:
        tcp: Path = self.file.with_name("tcp.c")
        anchor: str = "\ttp->rcv_ooopack = 0;\n"
        tcp.write_text(anchor, newline="\n")
        base: str = self.commit("original\n")
        tcp.write_text(anchor + "\ttp->fast_ack_mode = 0;\nother change\n", newline="\n")
        tip: str = self.commit(V3)
        git(self.root, "checkout", "-q", "--detach", base)
        tcp.write_text(anchor + "\ttp->rcv_collapse_credit = 0;\n", newline="\n")
        with self.assertRaisesRegex(ValueError, "Unresolved Google BBR conflict"):
            transplant(self.root, base, tip, self.diff)
        self.assertFalse(self.diff.exists())

    # Compare every file in the selected range with the reviewed port and check that a clean
    # release accepts the effective patch.
    # https://git-scm.com/docs/git-diff.html#_options
    # https://git-scm.com/docs/git-apply.html#_options
    def test_reviewed_port_must_account_for_each_google_file(self) -> None:
        other: Path = self.file.with_name("tcp_input.c")
        other.write_text("upstream\n", newline="\n")
        tip: str = self.commit(V3)
        git(self.root, "checkout", "-q", "--detach", self.base)
        port: Path = self.root / "reviewed.patch"
        port.write_text(
            git(self.root, "diff", self.base, tip, "--", "net/ipv4/tcp_bbr.c"), newline="\n"
        )
        with self.assertRaisesRegex(ValueError, "omitted Google changes: net/ipv4/tcp_input.c"):
            transplant(self.root, self.base, tip, self.diff, port)
        self.assertFalse(self.diff.exists())
        git(self.root, "checkout", self.base, "--", "net/ipv4/tcp_bbr.c")
        other.write_text("upstream\n", newline="\n")
        self.assertEqual(transplant(self.root, self.base, tip, self.diff, port)["name"], "bbr")

    def test_effective_patch_replays_on_clean_source(self) -> None:
        info: BBR = transplant(self.root, self.base, self.tip, self.diff)
        self.assertEqual(info["name"], "bbr")
        self.assertNotIn("gce-install", self.diff.read_text())
        git(self.root, "reset", "--hard", self.base)
        git(self.root, "apply", str(self.diff))
        self.assertEqual(algorithm(self.root), info)

    # Exercise patch application from a nested tree and reject conflicts instead of shipping
    # partial output.
    # https://git-scm.com/docs/git-apply.html#_options
    def test_build_replays_artifact_outside_enclosing_checkout(self) -> None:
        src: Path = self.root / "source"
        src.mkdir()
        diff: Path = src / "bbr.patch"
        info: BBR = transplant(self.root, self.base, self.tip, diff)
        git(self.root, "reset", "--hard", self.base)
        archive: Path = src / "linux-7.3.10.tar.xz"
        with tarfile.open(archive, "w:xz", preset=0) as bundle:
            bundle.add(self.file, arcname="linux-7.3.10/net/ipv4/tcp_bbr.c")
        archive.with_suffix(".sign").touch()
        metadata: SourceManifest = {
            **SOURCE,
            "bbr": info,
            "source_sha256": source_hashes(archive),
        }
        dest: Path = self.root / "work/linux"
        unpack(src, dest, metadata)
        self.assertEqual(algorithm(dest), info)
        self.assertEqual(self.file.read_text(), "original\n")
        diff.write_text(diff.read_text().replace("BBR_VERSION 3", "BBR_VERSION 1"), newline="\n")
        with self.assertRaisesRegex(ValueError, "prepared inputs"):
            unpack(src, self.root / "another", metadata)
        self.assertFalse((self.root / "another").exists())
        metadata["source_sha256"] = source_hashes(archive)
        with self.assertRaisesRegex(ValueError, "BBR v3"):
            unpack(src, self.root / "another", metadata)

    def test_conflict_is_fatal(self) -> None:
        self.commit("incompatible stable edit\n")
        with self.assertRaisesRegex(ValueError, "Unresolved Google BBR conflict"):
            transplant(self.root, self.base, self.tip, self.diff)
        self.assertFalse(self.diff.exists())

    # Require the actual version and registration. Field names and comments alone cannot identify
    # the implementation.
    # https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L75
    # https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L2204-L2210
    def test_registration_does_not_depend_on_private_field_names(self) -> None:
        self.file.write_text('#define BBR_VERSION 3\n.name = "bbr",\n')
        self.assertEqual(algorithm(self.root), {"name": "bbr", "file": "tcp_bbr.c"})

    # A leading 3 or a matching string prefix is insufficient. Keep ordinary comments
    # and formatting compatible with the native and split upstream layouts.
    # https://gcc.gnu.org/onlinedocs/cpp/Object-like-Macros.html
    # https://gcc.gnu.org/onlinedocs/cpp/Initial-processing.html
    def test_require_literal_v3_and_complete_tcp_name(self) -> None:
        for source in (
            V3.replace("VERSION 3", "VERSION 1"),
            V3.replace("VERSION 3", "VERSION 3 + 1"),
            V3 + "#undef BBR_VERSION\n#define BBR_VERSION 1\n",
            V3.replace('"bbr"', '"bbr" "x"'),
        ):
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.file.write_text(source)
                algorithm(self.root)
        for comment in (" /* upstream */", " // upstream"):
            self.file.write_text(V3.replace("VERSION 3", "VERSION\t3" + comment))
            self.assertEqual(algorithm(self.root)["name"], "bbr")

    # Require an exact match for split-source wiring and test that native layouts only need a
    # registration edit.
    # https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/Makefile#L45-L50
    # https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/Kconfig#L666-L701
    def test_split_changes_require_review(self) -> None:
        source: Path = self.file.with_name("tcp_bbr3.c")
        self.file.with_name("Kconfig").write_text(NATIVE)
        self.file.with_name("Makefile").write_text(BBR_RULE)
        base: str = self.commit("original\n")
        source.write_text(V3.replace('"bbr"', '"bbr3"'))
        for config, rule in (
            (SPLIT + '\tdefault "reno" if DEFAULT_BBR3\n', SPLIT_RULE),
            (SPLIT.replace("\thelp", "\tdepends on FUTURE\n\thelp"), SPLIT_RULE),
            (SPLIT, SPLIT_RULE * 2),
        ):
            self.file.with_name("Kconfig").write_text(config)
            self.file.with_name("Makefile").write_text(BBR_RULE + rule)
            tip: str = self.commit("original\n")
            git(self.root, "checkout", "-q", "--detach", base)
            with self.assertRaisesRegex(ValueError, "Review split"):
                transplant(self.root, base, tip, self.diff)
            self.assertEqual(self.file.read_text(), "original\n")
            self.assertFalse(self.diff.exists())
            source.write_text(V3.replace('"bbr"', '"bbr3"'))
        source.unlink()
        self.file.write_text(V3 + V3)
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            algorithm(self.root)

    def test_native_file_only_changes_the_registered_name(self) -> None:
        v3: str = V3 + '/* "bbr3" */\n'
        tip: str = self.commit(v3.replace('"bbr"', '"bbr3"'))
        git(self.root, "checkout", "-q", "--detach", self.base)
        transplant(self.root, self.base, tip, self.diff)
        self.assertEqual(self.file.read_text(), v3)

    # Reject commented version constants and ambiguous Makefile wiring before the positive
    # split-layout case.
    # https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L75
    # https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/Makefile#L45-L50
    def test_commented_version_and_ambiguous_kbuild_are_rejected(self) -> None:
        self.file.write_text("// " + V3)
        with self.assertRaisesRegex(ValueError, "BBR v3"):
            algorithm(self.root)
        self.file.write_text(V3)
        rule: str = "obj-$(CONFIG_TCP_CONG_BBR) += tcp_bbr.o\n"
        for text in ("# " + rule, rule * 2, rule.rstrip() + ".extra\n"):
            self.file.with_name("Makefile").write_text(text)
            with self.assertRaisesRegex(ValueError, "Kbuild"):
                configure_bbr(self.root, algorithm(self.root))

    def test_split_google_layout(self) -> None:
        self.file.with_name("tcp_bbr3.c").write_text(V3.replace('"bbr"', '"bbr3"'))
        self.file.with_name("Makefile").write_text("obj-$(CONFIG_TCP_CONG_BBR3) += tcp_bbr3.o\n")
        with self.assertRaisesRegex(ValueError, "single native"):
            algorithm(self.root)
        with self.assertRaisesRegex(ValueError, "overlapping"):
            transplant(self.root, self.base, self.tip, self.diff)
        self.assertFalse(self.diff.exists())
