import os
import unittest
from email.message import Message
from pathlib import Path
from typing import Final
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from ci.core.models import PackageFormat, Plan
from ci.core.naming import kernel_abi, package_version, release_id
from ci.upstream.archives import SIGNERS
from ci.upstream.kernel_org import load_key, valid_signer
from ci.upstream.llvm import SIGNERS as LLVM_SIGNERS
from ci.upstream.planning import (
    PreviousRelease,
    google_refs,
    last_release,
    plan,
    stable,
    version_key,
)

# Use fixed-length object IDs for simulated references so no test depends on the local repository
# format.
# https://git-scm.com/docs/git-ls-remote.html#_output
SHA: Final[str] = "a" * 40


# Treat the kernel.org recommendation as a distinct input. Reject missing, inconsistent and
# non-final versions instead of substituting an LTS update.
# https://www.kernel.org/category/releases.html#releases-faq
# https://www.kernel.org/releases.json
class Planning(unittest.TestCase):
    def test_no_fallback_when_latest_stable_is_missing(self) -> None:
        releases: list[dict[str, str]] = [
            {"moniker": "stable", "version": "7.3.10"},
            {"moniker": "longterm", "version": "6.18.70"},
        ]
        with self.assertRaisesRegex(ValueError, "latest_stable"):
            stable({"releases": releases})
        with self.assertRaisesRegex(ValueError, "latest_stable"):
            stable({"releases": releases, "latest_stable": {}})

    def test_final_mainline_requires_kernel_org_recommendation(self) -> None:
        releases: list[dict[str, object]] = [
            {"moniker": "mainline", "version": "7.4", "iseol": False},
            {"moniker": "stable", "version": "7.3.10", "iseol": False},
        ]
        selected: str = stable({"releases": releases, "latest_stable": {"version": "7.4"}})
        self.assertEqual(selected, "7.4")
        self.assertEqual(plan(selected, {"v3": SHA}, "recipe", None, 1)["version"], "7.4.0")
        releases[0]["version"] = "7.5-rc1"
        releases.append({"moniker": "stable", "version": "7.4.1"})
        self.assertEqual(
            stable({"releases": releases, "latest_stable": {"version": "7.4.1"}}), "7.4.1"
        )

    def test_lts_updates_do_not_trigger_a_build(self) -> None:
        lts: dict[str, str] = {"moniker": "longterm", "version": "6.18.70"}
        feed: dict[str, object] = {
            "latest_stable": {"version": "7.4.1"},
            "releases": [lts, {"moniker": "stable", "version": "7.4.1"}],
        }
        first: Plan = plan(stable(feed), {"v3": SHA}, "recipe", None, 100)
        previous: PreviousRelease = (first["version"], first["serial"], first["identity"])
        lts["version"] = "6.18.71"
        self.assertIsNone(plan(stable(feed), {"v3": SHA}, "recipe", previous, 101))

    def test_distrust_inconsistent_kernel_org_recommendations(self) -> None:
        releases: list[dict[str, object]] = [
            {"moniker": "mainline", "version": "7.4-rc7"},
            {"moniker": "stable", "version": "7.3.10"},
            {"moniker": "stable", "version": "7.3.11", "iseol": True},
            {"moniker": "longterm", "version": "7.5.1"},
        ]
        for version in ("7.4-rc7", "7.3.11", "7.5.1", "7.6", None):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "latest_stable"):
                stable({"releases": releases, "latest_stable": {"version": version}})

    def test_reject_malformed_versions(self) -> None:
        for v in ("../7.1", "7", "v7.2.0", "7.5-rc1", "7.1\nmore"):
            with self.assertRaises(ValueError):
                version_key(v)

    # Cover branch names, tags and peeled refs. A tag can share its short name with a branch while
    # pointing at another commit.
    # https://git-scm.com/docs/git-ls-remote.html#_output
    # https://git-scm.com/docs/git-ls-remote.html#_examples
    def test_branch_filter(self) -> None:
        refs: list[str] = [
            "v3",
            "v3-experiment",
            "bbr-v3-2026-09-16-01",
            "bbr-v3-2026-10-01-02",
            "bbr-v3-2026-11-01-01-test",
        ]
        actual: dict[str, str] = google_refs("\n".join(f"{SHA}\trefs/heads/{ref}" for ref in refs))
        self.assertEqual(set(actual), {"v3", "bbr-v3-2026-10-01-02"})

    def test_google_also_publishes_unserialised_bbrv3_tags(self) -> None:
        refs: list[str] = [
            f"{SHA}\trefs/heads/v3",
            f"{'b' * 40}\trefs/heads/bbr-v3-2024-02-22-01",
            f"{'c' * 40}\trefs/tags/bbrv3-2025-03-18",
            f"{'d' * 40}\trefs/heads/bbr-v3-upstream-prep-2026-02-19-01",
        ]
        self.assertEqual(google_refs("\n".join(refs)), {"v3": SHA, "bbrv3-2025-03-18": "c" * 40})
        refs.append(f"{'e' * 40}\trefs/heads/bbr-v3-2026-09-16-01")
        self.assertEqual(
            google_refs("\n".join(refs)), {"v3": SHA, "bbr-v3-2026-09-16-01": "e" * 40}
        )

    def test_dated_tag_and_branch_are_independent_inputs(self) -> None:
        name: str = "bbr-v3-2026-10-01-10"
        refs: list[str] = [
            f"{SHA}\trefs/heads/v3",
            f"{SHA}\trefs/heads/bbr-v3-2026-10-01-9",
            f"{'b' * 40}\trefs/heads/{name}",
            f"{'c' * 40}\trefs/tags/{name}",
        ]
        peeled: str = f"{'d' * 40}\trefs/tags/{name}^{{}}"
        expected: dict[str, str] = {"v3": SHA, name: "b" * 40, f"refs/tags/{name}": "d" * 40}
        for lines in (refs + [peeled], [peeled] + refs):
            self.assertEqual(google_refs("\n".join(lines)), expected)
        self.assertEqual(google_refs("\n".join(refs[:2] + [peeled])), {"v3": SHA, name: "d" * 40})
        same: list[str] = refs + [f"{'b' * 40}\trefs/tags/{name}^{{}}"]
        self.assertEqual(google_refs("\n".join(same)), {"v3": SHA, name: "b" * 40})

    # Compare source and recipe changes separately. A forced retry must receive an increasing
    # package serial even within one clock tick.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#onworkflow_dispatchinputs
    # https://www.debian.org/doc/debian-policy/ch-controlfields.html#version
    def test_independent_rebuilds_and_retry(self) -> None:
        inputs: tuple[str, dict[str, str], str] = ("7.3.10", {"v3": SHA}, "recipe")
        first: Plan = plan(*inputs, None, 100)
        previous: PreviousRelease = (first["version"], first["serial"], first["identity"])
        self.assertIsNone(plan(*inputs, previous, 102))
        forced: Plan | None = plan(*inputs, previous, 90, force=True)
        assert forced is not None
        self.assertEqual(forced["serial"], 101)
        changes: tuple[tuple[str, dict[str, str], str], ...] = (
            ("7.4", {"v3": SHA}, "recipe"),
            ("7.3.10", {"v3": "b" * 40}, "recipe"),
            ("7.3.10", {"v3": SHA}, "new"),
        )
        for args in changes:
            update: Plan | None = plan(*args, previous, 110)
            assert update is not None
            self.assertNotEqual(first["identity"], update["identity"])
            self.assertNotEqual(first["abi"], update["abi"])
            retry: Plan | None = plan(*args, previous, 111)
            assert retry is not None
            self.assertEqual(retry["identity"], update["identity"])
        with self.assertRaises(ValueError):
            plan("7.2.9", {"v3": SHA}, "recipe", previous, 120)

    # Check object widths and release suffixes independently. Updating a patch for the same Linux
    # version must yield a distinct ABI.
    # https://git-scm.com/docs/git-init.html#Documentation/git-init.txt---object-formatformat
    # https://github.com/torvalds/linux/blob/v7.4/Makefile#L1450-L1457
    def test_google_object_ids(self) -> None:
        for length in (40, 64):
            oid: str = "e" * length
            self.assertEqual(google_refs(f"{oid}\trefs/heads/v3"), {"v3": oid})
        for length in (12, 39, 41, 63, 65):
            with self.assertRaises(ValueError):
                google_refs("e" * length + "\trefs/heads/v3")

    def test_same_kernel_updated_patch_has_a_distinct_suffix(self) -> None:
        old: Plan = plan("7.4", {"v3": SHA}, "recipe", None, 100)
        prior: PreviousRelease = (old["version"], old["serial"], old["identity"])
        new: Plan | None = plan("7.4", {"v3": "e" * 40}, "recipe", prior, 99)
        assert new is not None
        self.assertEqual(new["abi"], "7.4.0-101-luft-linux-bbrv3-server-" + new["identity"][:12])
        self.assertNotEqual(new["abi"][-12:], old["abi"][-12:])
        forced: Plan | None = plan("7.4", {"v3": SHA}, "recipe", prior, 99, force=True)
        assert forced is not None
        self.assertEqual(forced["identity"], old["identity"])
        self.assertNotEqual(forced["abi"], old["abi"])
        self.assertEqual(package_version(new, "apk"), "7.4.0.101-r0")
        split_formats: tuple[PackageFormat, ...] = ("deb", "rpm")
        for fmt in split_formats:
            self.assertEqual(package_version(new, fmt), "7.4.0-101")
            self.assertEqual(kernel_abi(new, fmt), new["abi"])
        self.assertEqual(kernel_abi(new, "apk"), new["abi"] + "-kvmnet")

    # With the full package name and a ten-digit revision, the longest of the three kernel
    # releases must still fit Kbuild's 64-byte limit. Reject the first excess byte at plan time.
    # https://github.com/torvalds/linux/blob/v7.4/Makefile#L1450-L1457
    def test_release_length_includes_alpine_suffix(self) -> None:
        build: Plan = plan("10.12.345", {"v3": SHA}, "recipe", None, 1797700000)
        self.assertEqual(len(kernel_abi(build, "apk").encode("ascii")), 64)
        with self.assertRaisesRegex(ValueError, "kernel release"):
            release_id("10.12.3456", build["serial"], build["identity"])

    # Only a genuinely absent previous release permits bootstrap. A malformed marker must not
    # reset the monotonic version check.
    # https://docs.github.com/en/rest/releases/releases#get-the-latest-release
    @patch.dict(os.environ, GH_TOKEN="test")
    @patch("ci.upstream.planning.read_json")
    def test_release_marker_round_trip(self, read_json: Mock) -> None:
        build: Plan = plan("7.3.10", {"v3": SHA}, "recipe", None, 100)
        read_json.return_value = {
            "tag_name": build["tag"],
            "body": f"<!-- kvmnet:{build['identity']} -->",
        }
        self.assertEqual(last_release("owner/repo"), ("7.3.10", 100, build["identity"]))
        read_json.return_value["body"] = f"<!-- kvmnet:{'0' * 64} -->"
        with self.assertRaisesRegex(ValueError, "not managed"):
            last_release("owner/repo")

    @patch.dict(os.environ, GH_TOKEN="test")
    @patch("ci.upstream.planning.read_json")
    def test_only_a_missing_release_allows_bootstrap(self, read_json: Mock) -> None:
        for status in (401, 403, 404, 429, 500):
            with self.subTest(status=status):
                error: HTTPError = HTTPError(
                    "https://example.invalid", status, "test", Message(), None
                )
                self.addCleanup(error.close)
                read_json.side_effect = error
                if status == 404:
                    self.assertIsNone(last_release("owner/repo"))
                    self.assertTrue(error.closed)
                else:
                    with self.assertRaises(HTTPError):
                        last_release("owner/repo")

    # A WKD lookup or file import can succeed without providing the requested key.
    # The filename uses a long key ID, all checks and HKPS requests use the full fingerprint.
    # https://korg.docs.kernel.org/pgpkeys.html#importing-keys
    # https://www.gnupg.org/documentation/manuals/gnupg/Specify-a-User-ID.html
    @patch("ci.upstream.kernel_org.subprocess.run")
    def test_kernel_key_lookup_checks_each_source(self, run: Mock) -> None:
        key: str = next(iter(SIGNERS))
        name: str = f"{key[-16:]}.asc"
        url: str = f"https://git.kernel.org/pub/scm/docs/kernel/pgpkeys.git/plain/keys/{name}"
        for codes, success in (
            ([0, 0], True),  # WKD
            ([1, 0, 0, 0], True),  # developer keyring
            ([0, 1, 0, 0, 1, 0, 0], True),  # only HKPS has the pinned key
            ([1, 1, 0, 1], False),  # HKPS returns success but imports nothing
        ):
            with self.subTest(codes=codes):
                run.reset_mock()
                run.side_effect = [Mock(returncode=code) for code in codes]
                self.assertEqual(load_key(["gpg"], Path("home"), key, SIGNERS[key]), success)
                commands: list[list[str]] = [c.args[0] for c in run.call_args_list]
                self.assertEqual(len(commands), len(codes))
                self.assertEqual(commands[0][-2:], ["--locate-keys", f"{SIGNERS[key]}@kernel.org"])
                self.assertEqual(commands[-1][-2:], ["--list-keys", key])
                if len(commands) > 2:
                    self.assertIn(url, next(c for c in commands if c[0] == "curl"))
                if len(commands) > 4 or not success:
                    self.assertEqual(commands[-2][-2:], ["--recv-keys", key])

    # Use the primary fingerprint in VALIDSIG when a signing subkey produced the signature.
    # https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L537-L568
    def test_signer_primary_fingerprint(self) -> None:
        key: str = next(iter(SIGNERS))
        self.assertEqual(valid_signer(f"[GNUPG:] VALIDSIG subkey 0 0 {key}", SIGNERS), key)
        with self.assertRaises(ValueError):
            valid_signer(f"[GNUPG:] VALIDSIG subkey 0 0 {key}", LLVM_SIGNERS)
        with self.assertRaises(ValueError):
            valid_signer(f"[GNUPG:] VALIDSIG subkey 0 0 {next(iter(LLVM_SIGNERS))}", SIGNERS)
        for invalid in (f"GOODSIG {key}", f"[GNUPG:] VALIDSIG {key} 1 untrusted", ""):
            with self.assertRaises(ValueError):
                valid_signer(invalid, SIGNERS)
