import gzip
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Final
from unittest.mock import patch

from ci.core.models import LLVM, BuildPlan, Plan
from ci.jobs import llvm as llvm_job
from ci.jobs import plan
from ci.upstream import llvm, planning
from ci.upstream.kernel_org import signed_tar
from ci.upstream.planning import PreviousRelease

# Use synthetic future versions so this suite tests provider contracts without tracking the moving
# latest release.
# https://docs.github.com/en/rest/releases/releases#get-the-latest-release
# https://manpages.debian.org/trixie/dpkg-dev/deb-version.7.en.html#DESCRIPTION
RELEASE: Final[dict[str, object]] = {
    "tag_name": "llvmorg-24.1.0",
    "draft": False,
    "prerelease": False,
}
PACKAGE: Final[str] = "1:24.1.0~++20270301012345+abc123def456-1~exp1~20270301.1"
UBUNTU: Final[dict[str, str]] = {
    "ID": "ubuntu",
    "VERSION_ID": "26.04",
    "VERSION_CODENAME": "resolute",
}
COMMIT: Final[str] = "abc123def456" + "a" * 28
PIN: Final[LLVM] = {"ubuntu": "26.04", "version": "24.1.0", "commit": COMMIT, "package": PACKAGE}
ARCHIVE: Final[LLVM] = {
    "ubuntu": "26.04",
    "version": "24.1.0",
    "commit": COMMIT,
    "sha256": {"x86_64": "a" * 64, "aarch64": "b" * 64},
}


# Model complete and missing architecture entries from a signed checksum list.
# https://www.kernel.org/category/signatures.html#kernel-org-checksum-autosigner-and-sha256sums-asc
def sums(arm: bool = True) -> str:
    entries: str = "a" * 64 + "  llvm-24.1.0-x86_64.tar.xz\n"
    if arm:
        entries += "b" * 64 + "  llvm-24.1.0-aarch64.tar.xz\n"
    return (
        "-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n"
        + entries
        + "-----BEGIN PGP SIGNATURE-----\nfixture\n-----END PGP SIGNATURE-----\n"
    )


# Represent APT metadata as field paragraphs so corrupt or incomplete versions can be tested
# without a native package repository.
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#syntax-of-control-files
def index(
    arch: str, package: str = PACKAGE, tools: tuple[str, ...] = ("clang", "lld", "llvm")
) -> str:
    return "\n\n".join(
        f"Package: {tool}-24\nVersion: {package}\nArchitecture: {arch}\nDescription: compiler tools"
        for tool in tools
    )


# Select one stable tag. Prefer the signed archive pair and differentiate a missing provider from
# inconsistent metadata.
# https://docs.github.com/en/rest/releases/releases#get-the-latest-release
# https://www.kernel.org/pub/tools/llvm/
class Toolchain(unittest.TestCase):
    def test_only_official_stable_releases(self) -> None:
        self.assertEqual(llvm.stable_version(RELEASE), "24.1.0")
        for invalid in (
            {"draft": True},
            {"prerelease": True},
            {"tag_name": "llvmorg-24.1.0-rc1"},
            {"tag_name": "llvmorg-25-init"},
            {"tag_name": "24.1.0"},
            {"tag_name": "llvmorg-24.1.0\nmore"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                llvm.stable_version(RELEASE | invalid)

    def test_signed_archives_avoid_the_rolling_apt_index(self) -> None:
        for commit in (COMMIT, "b" * 64):
            with (
                self.subTest(commit=commit),
                patch("platform.freedesktop_os_release", return_value=UBUNTU),
                patch("ci.core.http.urlopen") as fetch,
            ):
                fetch.side_effect = [
                    io.BytesIO(json.dumps(RELEASE).encode()),
                    io.BytesIO(json.dumps({"sha": commit}).encode()),
                    io.BytesIO(sums().encode()),
                ]
                self.assertEqual(llvm.resolve(), ARCHIVE | {"commit": commit})
                self.assertEqual(
                    [c.args[0].full_url for c in fetch.call_args_list],
                    [
                        llvm.LATEST,
                        f"{llvm.PROJECT}/commits/llvmorg-24.1.0",
                        f"{llvm.FILES}/sha256sums.asc",
                    ],
                )

    def test_inconsistent_archive_metadata_does_not_switch_providers(self) -> None:
        for bad in (
            "",
            sums()[:120],
            sums().replace("a" * 64, "g" * 64),
            sums().replace("aarch64", "x86_64"),
        ):
            with (
                self.subTest(index=bad),
                patch("platform.freedesktop_os_release", return_value=UBUNTU),
                patch("ci.upstream.llvm.read_json", side_effect=[RELEASE, {"sha": COMMIT}]),
                patch("ci.upstream.llvm.fetch", return_value=bad.encode()),
                patch("ci.upstream.llvm.apt_revision") as apt,
                self.assertRaises(ValueError),
            ):
                llvm.resolve()
            apt.assert_not_called()

    # Exercise whole-matrix fallback only. A partial package pin or mixed pair cannot represent
    # one release.
    # https://apt.llvm.org/
    # https://docs.kernel.org/kbuild/llvm.html#the-llvm-argument
    def test_incomplete_archives_require_apt_for_the_entire_matrix(self) -> None:
        with (
            patch("platform.freedesktop_os_release", return_value=UBUNTU),
            patch("ci.upstream.llvm.read_json", side_effect=[RELEASE, {"sha": COMMIT}]),
            patch("ci.upstream.llvm.fetch", return_value=sums(arm=False).encode()),
            patch("ci.upstream.llvm.apt_revision", return_value=PACKAGE) as apt,
        ):
            self.assertEqual(llvm.resolve(), PIN)
            apt.assert_called_once_with("resolute", "24.1.0", COMMIT)

    def test_reject_mixed_or_incomplete_pins_before_installation(self) -> None:
        cases: tuple[LLVM, ...] = (
            {**ARCHIVE, "package": PACKAGE},
            {**ARCHIVE, "sha256": {"x86_64": "a" * 64}},
            {**ARCHIVE, "commit": COMMIT[:12]},
            {**ARCHIVE, "version": "24.1.0-rc1"},
        )
        for bad in cases:
            with self.subTest(fields=bad), self.assertRaises(ValueError):
                llvm.validate(bad)
        with self.assertRaises(ValueError):
            llvm.validate({**PIN, "commit": "d" * 40})

    # Simulate failed verification and digest mismatches. Neither extraction nor a silent provider
    # switch is permitted after such a failure.
    # https://www.kernel.org/category/signatures.html#the-scripted-version
    def test_archive_verification_precedes_extraction_and_never_retries_with_apt(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("ci.upstream.llvm.native_arch", return_value="aarch64"),
            patch("ci.upstream.llvm.Path.cwd", return_value=Path(tmp)),
            patch("ci.upstream.llvm.signed_tar", side_effect=ValueError("bad signature")) as verify,
            patch("ci.upstream.llvm.subprocess.run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "bad signature"):
                llvm.install(ARCHIVE)
            self.assertEqual(verify.call_args.args[1], "llvm-24.1.0-aarch64.tar")
            self.assertEqual(verify.call_args.kwargs["sha256"], "b" * 64)
            run.assert_not_called()
            self.assertFalse(llvm.build_tools(ARCHIVE).exists())

    def test_mismatched_archive_stops_before_unpacking(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("ci.upstream.kernel_org.download_input"),
            patch("ci.upstream.kernel_org.subprocess.Popen") as unpack,
        ):
            (Path(tmp) / "llvm.tar.xz").write_bytes(b"different archive")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                signed_tar(llvm.FILES, "llvm.tar", Path(tmp), llvm.SIGNERS, sha256="0" * 64)
            unpack.assert_not_called()

    # An empty keyring cannot authenticate any archive. Reject it before starting
    # the decompressor, even if the download itself succeeded.
    # https://www.kernel.org/signature.html#using-gnupg-to-verify-kernel-signatures
    def test_no_pinned_key_stops_before_decompression(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("ci.upstream.kernel_org.download_input"),
            patch("ci.upstream.kernel_org.load_key", return_value=False),
            patch("ci.upstream.kernel_org.subprocess.Popen") as unpack,
        ):
            with self.assertRaisesRegex(ValueError, "pinned kernel.org"):
                signed_tar(llvm.FILES, "llvm.tar", Path(tmp), llvm.SIGNERS)
            unpack.assert_not_called()

    # Vary compiler and linker identities separately. The release banner alone can be identical
    # across different source revisions.
    # https://github.com/torvalds/linux/blob/v7.4/Makefile#L744-L751
    # https://github.com/torvalds/linux/blob/v7.4/scripts/ld-version.sh#L24-L53
    def test_clang_and_lld_must_report_the_release_commit_and_version(self) -> None:
        clang: str = f"ClangBuiltLinux clang version 24.1.0 (https://github.com/llvm/llvm-project.git {COMMIT})"
        lld: str = f"ClangBuiltLinux LLD 24.1.0 (https://github.com/llvm/llvm-project.git {COMMIT})"
        with patch("ci.upstream.llvm.subprocess.check_output", side_effect=[clang, lld]):
            llvm.check_tools(Path("tools/bin"), ARCHIVE)
        for tool, linker in (
            (clang, lld.replace(COMMIT, "b" * 40)),
            (clang.replace("24.1.0", "24.1.01"), lld),
            (clang.replace(COMMIT, COMMIT[:12]), lld),
        ):
            with (
                self.subTest(clang=tool, lld=linker),
                patch("ci.upstream.llvm.subprocess.check_output", side_effect=[tool, linker]),
                self.assertRaises(ValueError),
            ):
                llvm.check_tools(Path("tools/bin"), ARCHIVE)

    # Exercise independently advancing architecture indexes. Only a common stable package revision
    # qualifies.
    # https://apt.llvm.org/
    # https://manpages.debian.org/trixie/dpkg-dev/deb-version.7.en.html#Sorting_algorithm
    def test_both_architectures_require_the_same_stable_revision(self) -> None:
        amd: str = index("amd64")
        arm: str = index("arm64")
        # Both nightly indexes can roll forward before the next patch release.
        ahead: str = PACKAGE.replace("24.1.0", "24.1.1")
        for x86_index, arm_index, pending in (
            (amd, arm, False),
            (amd + "\n\n" + index("amd64", ahead), arm.replace("\n", "\r\n"), False),
            (amd, index("arm64", PACKAGE + ".2"), True),
            (amd, arm.replace(PACKAGE, PACKAGE + ".2", 1), True),
            (index("amd64", ahead), index("arm64", ahead), True),
            (amd, index("arm64", PACKAGE.replace("24.1.0", "24.0.9")), True),
            (amd.replace(COMMIT[:12], "0" * 12), arm.replace(COMMIT[:12], "0" * 12), True),
        ):
            with (
                self.subTest(amd64=x86_index, arm64=arm_index),
                patch("ci.core.http.urlopen") as fetch,
            ):
                fetch.side_effect = [
                    io.BytesIO(gzip.compress(x86_index.encode())),
                    io.BytesIO(gzip.compress(arm_index.encode())),
                ]
                if pending:
                    with self.assertRaisesRegex(llvm.PackagesPending, "24.1.0") as result:
                        llvm.apt_revision("resolute", "24.1.0", COMMIT)
                    self.assertIn("arm64/clang-24", str(result.exception))
                    self.assertIn("amd64/lld-24", str(result.exception))
                else:
                    self.assertEqual(llvm.apt_revision("resolute", "24.1.0", COMMIT), PACKAGE)
                for call, arch in zip(fetch.call_args_list, ("amd64", "arm64"), strict=True):
                    self.assertEqual(
                        call.args[0].full_url,
                        "https://apt.llvm.org/resolute/dists/llvm-toolchain-resolute-24"
                        f"/main/binary-{arch}/Packages.gz",
                    )

    # Read only the selected distribution index and reject incomplete package records before
    # installation.
    # https://www.debian.org/doc/debian-policy/ch-controlfields.html#syntax-of-control-files
    # https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
    def test_package_index_follows_the_planning_runner(self) -> None:
        noble: dict[str, str] = {"ID": "ubuntu", "VERSION_ID": "24.04", "VERSION_CODENAME": "noble"}
        with (
            patch("platform.freedesktop_os_release", return_value=noble),
            patch("ci.core.http.urlopen") as fetch,
        ):
            fetch.side_effect = [
                io.BytesIO(json.dumps(RELEASE).encode()),
                io.BytesIO(json.dumps({"sha": COMMIT}).encode()),
                io.BytesIO(sums(arm=False).encode()),
                io.BytesIO(gzip.compress(index("amd64").encode())),
                io.BytesIO(gzip.compress(index("arm64").encode())),
            ]
            self.assertEqual(llvm.resolve()["ubuntu"], "24.04")
            for call in fetch.call_args_list[3:]:
                self.assertIn("/noble/dists/llvm-toolchain-noble-24/", call.args[0].full_url)

    def test_corrupt_or_incomplete_indexes_are_not_a_pending_release(self) -> None:
        for arm in (
            "",
            index("amd64"),
            index("arm64", tools=("clang", "llvm")),
            index("arm64").replace("Version:", "Unknown:"),
            index("arm64", "1:24.1.0~rc1-1"),
            index("arm64", "1:25.1.0-1"),
        ):
            with self.subTest(arm=arm), self.assertRaisesRegex(ValueError, "index for arm64"):
                llvm.package_versions(arm, "arm64", "24.1.0")

    def test_reject_other_versions_even_if_both_indexes_agree(self) -> None:
        for package in ("1:24.1.0~rc1-1", "1:24.1.0~git123-1", "1:24.1.1-1", "1:24.1.00-1"):
            with self.subTest(package=package):
                self.assertFalse(llvm.matches_release(package, "24.1.0", COMMIT))

    # Use dpkg for Debian revision ordering on systems where it is installed, including epochs and
    # tilde suffixes.
    # https://manpages.debian.org/trixie/dpkg-dev/deb-version.7.en.html#Sorting_algorithm
    @unittest.skipUnless(shutil.which("dpkg"), "requires Debian version comparison")
    def test_latest_common_debian_revision(self) -> None:
        versions: list[str] = ["1:24.1.0-9", "1:24.1.0-10", "1:24.1.0-10~exp1"]
        self.assertEqual(llvm.newest_package(versions), "1:24.1.0-10")

    # Distinguish resolving the latest upstream release from installing the frozen toolchain
    # carried by the build job.
    # https://docs.github.com/en/rest/releases/releases#get-the-latest-release
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idoutputs
    def test_latest_cli_uses_the_official_release(self) -> None:
        with (
            patch("sys.argv", ["ci.jobs.llvm", "--latest"]),
            patch("ci.upstream.llvm.resolve", return_value=PIN) as resolve,
            redirect_stdout(io.StringIO()) as output,
        ):
            llvm_job.main()
        resolve.assert_called_once_with()
        self.assertEqual(json.loads(output.getvalue()), PIN)

    def test_native_install_reads_only_the_frozen_manifest(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("platform.freedesktop_os_release", return_value=UBUNTU),
            patch("ci.upstream.llvm.resolve") as resolve,
        ):
            path: Path = Path(tmp) / "manifest.json"
            path.write_text(json.dumps({"llvm": PIN}))
            args: list[str] = ["ci.jobs.llvm", "--manifest", str(path)]
            with patch("sys.argv", args), redirect_stdout(io.StringIO()) as output:
                llvm_job.main()
            self.assertEqual(json.loads(output.getvalue()), PIN)
            with (
                patch("sys.argv", [*args, "--install"]),
                patch("ci.upstream.llvm.subprocess.run") as run,
                redirect_stdout(io.StringIO()),
            ):
                llvm_job.main()
                run.assert_called_once_with(
                    ["sh", Path("ci/scripts/install-llvm-apt.sh").resolve(), PACKAGE], check=True
                )
            resolve.assert_not_called()
            path.write_text(json.dumps({"llvm": PIN | {"ubuntu": "24.04"}}))
            with patch("sys.argv", args), self.assertRaisesRegex(ValueError, "Ubuntu 24.04"):
                llvm_job.main()
            path.write_text(json.dumps({"llvm": PIN | {"version": "25.1.0"}}))
            with patch("sys.argv", args), self.assertRaises(ValueError):
                llvm_job.main()

    # Only a scheduled poll can defer an unavailable package pair. A requested build needs a
    # definite result, and an unchanged plan should not contact LLVM.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule
    # https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch
    def test_only_a_scheduled_build_can_wait_for_packages(self) -> None:
        pending: llvm.PackagesPending = llvm.PackagesPending("No common LLVM 24.1.0")
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                os.environ, GITHUB_OUTPUT=str(Path(tmp) / "output"), GITHUB_REPOSITORY="a/b"
            ),
            patch("sys.argv", ["ci.jobs.plan", "--publish"]),
            patch(
                "ci.jobs.plan.checkout",
                return_value={"commit": "1" * 64, "object_format": "sha256"},
            ),
            patch("ci.jobs.plan.read_json", return_value={}),
            patch("ci.jobs.plan.stable", return_value="7.4"),
            patch("ci.jobs.plan.recipe", return_value="recipe"),
            patch(
                "ci.jobs.plan.subprocess.check_output", return_value="1" * 40 + "\trefs/heads/v3"
            ),
            patch("ci.jobs.plan.last_release", return_value=None),
            patch(
                "ci.upstream.llvm.resolve",
                side_effect=[pending, ValueError("bad index"), pending, PIN],
            ),
            redirect_stdout(io.StringIO()) as log,
        ):
            output: Path = Path(tmp) / "output"
            summary: Path = Path(tmp) / "summary"
            os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
            os.environ["GITHUB_EVENT_NAME"] = "workflow_dispatch"
            with self.assertRaisesRegex(SystemExit, "No common LLVM"):
                plan.main()
            os.environ["GITHUB_EVENT_NAME"] = "schedule"
            with self.assertRaisesRegex(ValueError, "bad index"):
                plan.main()
            self.assertFalse(output.exists())
            plan.main()
            self.assertEqual(output.read_text().splitlines(), ["build=false", "plan=null"])
            self.assertIn("Build deferred", log.getvalue())
            self.assertIn("No common LLVM 24.1.0", summary.read_text())
            self.assertNotIn("Already published", log.getvalue())
            output.unlink()
            plan.main()
            self.assertIn("build=true", output.read_text())
            self.assertIn("ubuntu=26.04", output.read_text())

    def test_only_a_requested_build_resolves_llvm(self) -> None:
        tip: str = "a" * 40
        old: Plan = planning.plan("7.3.10", {"v3": tip}, "recipe", None, 100)
        previous: PreviousRelease = old["version"], old["serial"], old["identity"]
        for linux, head, force, build in (
            ("7.3.10", tip, False, False),
            ("7.3.11", tip, False, True),
            ("7.3.10", "b" * 40, False, True),
            ("7.3.10", tip, True, True),
        ):
            feed: dict[str, object] = {
                "latest_stable": {"version": linux},
                "releases": [{"moniker": "stable", "version": linux}],
            }
            args: list[str] = ["ci.jobs.plan", "--publish"] + (["--force"] if force else [])
            with (
                self.subTest(linux=linux, head=head, force=force),
                tempfile.TemporaryDirectory() as tmp,
                patch.dict(
                    os.environ, GITHUB_OUTPUT=str(Path(tmp) / "output"), GITHUB_REPOSITORY="a/b"
                ),
                patch("sys.argv", args),
                patch(
                    "ci.jobs.plan.checkout",
                    return_value={"commit": "1" * 64, "object_format": "sha256"},
                ),
                patch("ci.jobs.plan.read_json", return_value=feed),
                patch("ci.jobs.plan.recipe", return_value="recipe"),
                patch(
                    "ci.jobs.plan.subprocess.check_output", return_value=f"{head}\trefs/heads/v3"
                ),
                patch("ci.jobs.plan.last_release", return_value=previous),
                patch("ci.upstream.llvm.resolve", return_value=PIN) as resolve,
                redirect_stdout(io.StringIO()),
            ):
                plan.main()
                lines: list[str] = (Path(tmp) / "output").read_text().splitlines()
                outputs: dict[str, str] = dict(line.split("=", 1) for line in lines)
                self.assertEqual(outputs["build"], "true" if build else "false")
                result: BuildPlan | None = json.loads(outputs["plan"])
                if build:
                    resolve.assert_called_once_with()
                    assert result is not None
                    self.assertEqual(result["llvm"], PIN)
                    self.assertEqual(outputs["ubuntu"], PIN["ubuntu"])
                    if force:
                        self.assertEqual(result["identity"], old["identity"])
                else:
                    resolve.assert_not_called()
                    self.assertNotIn("ubuntu", outputs)
                    self.assertIsNone(result)
