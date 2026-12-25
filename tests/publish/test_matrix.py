"""Check the complete matrix at the signing boundary."""

import json
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

from ci.core import artifacts
from ci.core.artifacts import digest
from ci.core.models import LLVM, BuildResult, RepositoryManifest
from ci.core.naming import FORMATS, kernel_abi, package_files
from ci.kernel import build
from ci.kernel.validation import check_config
from ci.publish import collect, site
from ci.upstream.archives import NVIDIA_PATCH, NVIDIA_SOURCE
from tests.fixtures import (
    BBR3,
    LLVM_PIN,
    MEMORY,
    PLAN,
    SOURCE,
    boot_log,
    build_result,
    generated_config,
    guest_version,
)


# Start with a complete artifact set so every rejection below isolates a change in one source,
# package, toolchain or boot record.
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idstrategymatrix
# https://github.com/actions/download-artifact/blob/9000827ccba6bdab643e8b6fd33ac0654aef8333/README.md#L73-L78
class SigningGate(unittest.TestCase):
    def create_fixture(self) -> None:
        source: Path = Path("out/source")
        source.mkdir(parents=True)
        (source / "manifest.json").write_text(json.dumps(SOURCE))
        (source / NVIDIA_SOURCE).write_bytes(b"open driver fixture")
        self.enterContext(
            patch("ci.upstream.archives.NVIDIA_SHA256", digest(source / NVIDIA_SOURCE))
        )
        for file in ("linux-7.3.10.tar.xz", "linux-7.3.10.tar.sign", "bbr.patch"):
            (source / file).touch()
        artifacts.SITE.mkdir()
        artifacts.ASSETS.mkdir()
        for fmt in FORMATS:
            for arch in build.ARCH:
                root: Path = Path("out") / f"{fmt}-{arch}"
                root.mkdir()
                abi: str = kernel_abi(PLAN, fmt)
                config: str = generated_config(arch, fmt)
                (root / "boot.log").write_bytes(boot_log(abi).encode())
                if fmt != "apk":
                    (root / "boot-amdgpu.log").write_text(
                        guest_version(abi) + f"KVMNET-KFD {abi}\n"
                    )
                (root / "kernel.config").write_text(config)
                (root / "modules.txt").write_bytes(b"image\tkernel/test.ko\n")
                result: BuildResult = build_result(arch, fmt)
                if arch == "x86_64":
                    (root / "boot-qemu64.log").write_bytes(
                        ("flags : fpu sse sse2\n" + boot_log(abi)).encode()
                    )
                    result["qemu64_memory_kib"] = MEMORY
                if fmt == "apk":
                    files: dict[str, str] = result["toolchain"]["network_cflags"]
                    result["network_text_bytes"] = {
                        "-Os": dict.fromkeys(files, 100),
                        "-O2": dict.fromkeys(files, 105),
                        "delta": 5 * len(files),
                    }
                for name in package_files(PLAN, fmt, arch):
                    (root / name).write_bytes(arch.encode())
                    result["unsigned_sha256"][name] = digest(root / name)
                (root / "result.json").write_text(json.dumps(result))

    # Require the full source offer and bind every result to its exact source digests before
    # signing.
    # https://www.gnu.org/licenses/old-licenses/gpl-2.0.en.html#SEC3
    # https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
    def test_signer_requires_source_files_for_release(self) -> None:
        for filename in ("linux-7.3.10.tar.xz", "linux-7.3.10.tar.sign", "bbr.patch"):
            with self.subTest(file=filename), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                (Path("out/source") / filename).unlink()
                with self.assertRaises(FileNotFoundError):
                    collect.collect()

    def test_signer_binds_every_build_to_the_prepared_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            Path("out/source/bbr.patch").write_bytes(b"unexpected")
            with self.assertRaisesRegex(ValueError, "prepared inputs"):
                collect.collect()
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            path: Path = Path("out/apk-aarch64/result.json")
            result: BuildResult = json.loads(path.read_text())
            result["source_sha256"]["bbr.patch"] = "0" * 64
            path.write_text(json.dumps(result))
            with self.assertRaisesRegex(ValueError, "inconsistent artifact"):
                collect.collect()

    # Reject unknown driver sources, impossible payload measurements and KFD logs from another
    # boot or kernel.
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L16-L21
    # https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdkfd/Kconfig#L6-L13
    def test_signer_checks_compute_source_and_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            (Path("out/source") / NVIDIA_SOURCE).write_bytes(b"unexpected")
            with self.assertRaisesRegex(ValueError, "NVIDIA source"):
                collect.collect()
        for fmt in FORMATS:
            with self.subTest(fmt=fmt), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                path: Path = Path("out") / f"{fmt}-aarch64/result.json"
                data: dict[str, object] = json.loads(path.read_text())
                data["nvidia"] = {"version": "wrong"}
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, "NVIDIA|GPU"):
                    collect.collect()

    def test_signer_checks_amdgpu_payload(self) -> None:
        for fmt in FORMATS:
            with self.subTest(fmt=fmt), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                path: Path = Path("out") / f"{fmt}-x86_64/result.json"
                data: dict[str, object] = json.loads(path.read_text())
                data["amdgpu"] = {"module_count": 1, "payload_bytes": 0}
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, "GPU"):
                    collect.collect()

    def test_signer_requires_a_clean_kfd_boot_for_the_exact_kernel(self) -> None:
        for log in (None, "KVMNET-KFD old\n", f"Oops: test\nKVMNET-KFD {PLAN['abi']}\n"):
            with self.subTest(log=log), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                path: Path = Path("out/deb-aarch64/boot-amdgpu.log")
                if log is None:
                    path.unlink()
                    with self.assertRaises(FileNotFoundError):
                        collect.collect()
                else:
                    path.write_text(log)
                    with self.assertRaisesRegex(ValueError, "Guest boot"):
                        collect.collect()

    # A matching KFD marker by itself cannot identify the guest that produced it.
    # https://docs.kernel.org/kbuild/reproducible-builds.html#user-host
    def test_signer_checks_kfd_build_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            path = Path("out/deb-aarch64/boot-amdgpu.log")
            path.write_text(guest_version("old") + f"KVMNET-KFD {PLAN['abi']}\n")
            with self.assertRaisesRegex(ValueError, "kernel build identity"):
                collect.collect()

    # Exercise the JSON boundary. True compares equal to 1 in Python but cannot be a
    # measured byte count. Retained BTF must also appear in the section report.
    # https://docs.python.org/3.11/library/stdtypes.html#boolean-type-bool
    # https://docs.kernel.org/bpf/btf.html#introduction
    def test_signer_rejects_incomplete_kernel_sizes(self) -> None:
        for field, value in (
            ("sections_bytes", {".text": 42}),
            ("image_bytes", True),
            ("image_bytes", 0),
            ("payload_bytes", 256),
        ):
            with (
                self.subTest(field=field, value=value),
                tempfile.TemporaryDirectory() as tmp,
                chdir(tmp),
            ):
                self.create_fixture()
                path = Path("out/deb-x86_64/result.json")
                data = json.loads(path.read_text())
                data[field] = value
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, "Invalid kernel sizes"):
                    collect.collect()

    # A report copied from a larger guest can agree with the log and still exceed QEMU -m.
    # https://www.qemu.org/docs/master/system/invocation.html#hxtool-0
    # https://man7.org/linux/man-pages/man5/proc_meminfo.5.html#DESCRIPTION
    def test_signer_limits_usable_memory_on_both_cpu_models(self) -> None:
        for label, filename, field, limit in (
            ("apk-aarch64", "boot.log", "boot_memory_kib", 192),
            ("deb-x86_64", "boot-qemu64.log", "qemu64_memory_kib", 512),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                root = Path("out") / label
                path = root / "result.json"
                data = json.loads(path.read_text())
                total = limit * 1024 + 1
                data[field]["MemTotal"] = total
                path.write_text(json.dumps(data))
                log = root / filename
                log.write_text(log.read_text().replace(str(MEMORY["MemTotal"]), str(total)))
                with self.assertRaisesRegex(ValueError, "guest RAM"):
                    collect.collect()

    # Python equality treats True and 1, or 2.0 and 2, as interchangeable. Artifact dimensions
    # and optional fields must match the native format and CPU, including absent fields.
    # https://docs.python.org/3.11/library/stdtypes.html#numeric-types-int-float-complex
    # https://docs.python.org/3.11/library/typing.html#typing.NotRequired
    def test_signer_rejects_inconsistent_report_fields(self) -> None:
        for field, subfield, value in (
            ("ram_mib", None, 512.0),
            ("qemu64_memory_kib", None, None),
            ("network_text_bytes", None, {}),
            ("nvidia", "payload_bytes", True),
            ("amdgpu", "unknown", 42),
            ("amdgpu", "module_count", 2.5),
            ("amdgpu", "shared_drm_bytes", True),
            ("boot_memory_kib", "Slab", float(MEMORY["Slab"])),
            ("packages", None, {}),
        ):
            with (
                self.subTest(field=field, key=subfield),
                tempfile.TemporaryDirectory() as tmp,
                chdir(tmp),
            ):
                self.create_fixture()
                path = Path("out/deb-aarch64/result.json")
                data = json.loads(path.read_text())
                if subfield is None:
                    data[field] = value
                else:
                    data[field][subfield] = value
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    collect.collect()

    # A builder is not a publisher. Do not propagate fields that belong to a later stage.
    # https://docs.python.org/3.11/library/typing.html#typing.TypedDict
    def test_source_cannot_supply_release_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            path = Path("out/source/manifest.json")
            path.write_text(json.dumps({**SOURCE, "builds": []}))
            with self.assertRaisesRegex(ValueError, "manifest fields"):
                collect.collect()

    # Reject duplicate keys before a parser silently picks a winner, even in nested objects.
    # https://docs.python.org/3.11/library/json.html#repeated-names-within-an-object
    def test_reject_duplicate_evidence(self) -> None:
        for name, key in (("source/manifest.json", "version"), ("deb-x86_64/result.json", "Slab")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                path = Path("out") / name
                path.write_text(path.read_text().replace(f'"{key}":', f'"{key}": 0, "{key}":', 1))
                with self.assertRaisesRegex(ValueError, "Duplicate"):
                    collect.collect()

    # Validate identities against the planned job as well as the full success path across both
    # architectures.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idoutputs
    def test_signer_rejects_unplanned_source_identities(self) -> None:
        for field in ("google_tip", "linux_signer"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                manifest: Path = Path("out/source/manifest.json")
                manifest.write_text(json.dumps({**SOURCE, field: "e" * 40}))
                with self.assertRaisesRegex(ValueError, "Google tip|kernel.org signer"):
                    collect.collect()

    # A flattened file set hides repeated rows and files exchanged between builds.
    # The signed matrix must account for each combination exactly once.
    # https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/run-job-variations#adding-a-matrix-strategy-to-your-workflow-job
    def test_package_paths_belong_to_their_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            result = collect.collect()
            first, second, *rest = result["builds"]
            result["builds"].append(first)
            with self.assertRaisesRegex(ValueError, "matrix"):
                site.package_assets(result)
            result["builds"] = [first, second, *rest]
            first["packages"], second["packages"] = second["packages"], first["packages"]
            with self.assertRaisesRegex(ValueError, "matrix"):
                site.package_assets(result)

    def test_full_matrix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            result: RepositoryManifest = collect.collect()
            self.assertEqual(len(result["builds"]), 6)
            self.assertEqual(digest(artifacts.ASSETS / NVIDIA_PATCH.name), digest(NVIDIA_PATCH))
            for item in result["builds"]:
                label: str = f"{item['format']}-{item['arch']}"
                directory: Path = Path("out") / label
                self.assertEqual(
                    item["modules_sha256"], digest(artifacts.ASSETS / f"{label}-modules.txt")
                )
                self.assertEqual(
                    item["unsigned_sha256"],
                    {p.name: digest(p) for p in directory.glob(f"*.{item['format']}")},
                )
            # APT authenticates its indexes. The common signed checksums cover offline DEBs.
            # https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
            # https://www.debian.org/CD/verify
            site.package_assets(result)
            self.assertFalse(list(artifacts.ASSETS.glob("*.deb.asc")))
            for fmt in FORMATS:
                files: list[Path] = list(artifacts.ASSETS.glob(f"*.{fmt}"))
                self.assertEqual(len(files), 2 if fmt == "apk" else 14)
                for path in files:
                    self.assertTrue(
                        path.stem.endswith("-luft-linux-bbrv3-server-" + PLAN["identity"][:12])
                    )
                    arch: str = path.read_bytes().decode()
                    expected_arch: str = (
                        {"x86_64": "amd64", "aarch64": "arm64"}[arch] if fmt == "deb" else arch
                    )
                    self.assertIn(expected_arch, path.name)
            apk: list[Path] = list(artifacts.ASSETS.glob("*.apk"))
            self.assertEqual({p.read_bytes() for p in apk}, {b"x86_64", b"aarch64"})

    # Check artifact names and recompute compiler evidence. Even internally consistent records
    # cannot supersede the planned revision.
    # https://github.com/torvalds/linux/blob/v7.4/Makefile#L744-L751
    # https://manpages.debian.org/trixie/dpkg-dev/deb-version.7.en.html#DESCRIPTION
    def test_old_package_or_wrong_architecture_is_rejected(self) -> None:
        for fmt in FORMATS:
            with self.subTest(fmt=fmt), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                path: Path = next(Path(f"out/{fmt}-aarch64").glob(f"*.{fmt}"))
                path.rename(path.with_name("stale." + fmt))
                with self.assertRaisesRegex(ValueError, "artifact"):
                    collect.collect()

    def test_signer_rechecks_compiler_and_memory_against_artifacts(self) -> None:
        for field in ("toolchain", "boot_memory_kib"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                result: Path = Path("out/deb-x86_64/result.json")
                data: dict[str, object] = json.loads(result.read_text())
                data[field] = {}
                result.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, "artifact"):
                    collect.collect()

    def test_signer_rejects_same_version_from_another_llvm_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            config: Path = Path("out/deb-x86_64/kernel.config")
            config.write_text(config.read_text().replace(LLVM_PIN["commit"], "f" * 40))
            with self.assertRaisesRegex(ValueError, "Clang revision"):
                collect.collect()

    def test_ubuntu_clang_requires_the_planned_apt_revision(self) -> None:
        revision: str = "++20261220093723+" + LLVM_PIN["commit"][:12] + "-1~exp1~42"
        text: str = generated_config("aarch64", "rpm").replace(
            f"ClangBuiltLinux clang version 23.1.8 (llvm {LLVM_PIN['commit']})",
            f"Ubuntu clang version 23.1.8 ({revision})",
        )
        apt: LLVM = {
            "ubuntu": "26.04",
            "version": "23.1.8",
            "commit": LLVM_PIN["commit"],
            "package": f"1:23.1.8~{revision}",
        }
        check_config(text, "aarch64", "rpm", BBR3, apt)
        with self.assertRaisesRegex(ValueError, "Clang revision"):
            check_config(text.replace("~42", "~43"), "aarch64", "rpm", BBR3, apt)

    def test_consistent_artifact_with_wrong_llvm_patch_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            root: Path = Path("out/apk-aarch64")
            config: Path = root / "kernel.config"
            config.write_text(config.read_text().replace("230108", "230107"))
            result: Path = root / "result.json"
            data: BuildResult = json.loads(result.read_text())
            data["toolchain"].update({"clang": "23.1.7", "lld": "23.1.7"})
            result.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "CLANG expected 23.1.8"):
                collect.collect()

    # Use the guest CPU report after firmware reset. Reject partial logs, guest faults and
    # unintended accelerated features on the fallback boot. Keep logs in CI after validation.
    # https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts
    # https://www.qemu.org/docs/master/system/invocation.html#hxtool-0
    # https://docs.kernel.org/admin-guide/serial-console.html#linux-serial-console
    def test_signer_reads_fallback_flags_after_seabios_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            raw: bytes = (
                b"Booting from ROM...\r\n\x1bc\x1b[?7l\x1b[2Jflags\t\t: fpu sse sse2 syscall nx lm\r\n"
                + boot_log(kernel_abi(PLAN, "apk")).encode()
            )
            Path("out/apk-x86_64/boot-qemu64.log").write_bytes(raw)
            collect.collect()
            self.assertFalse(list(artifacts.ASSETS.glob("*.log")))

    def test_signer_requires_a_clean_fallback_boot_without_aes_or_avx(self) -> None:
        for prefix in (
            "",
            "diagnostic: flags : fpu sse2\n",
            "flags : fpu sse\n",
            "flags : fpu sse2 aes\n",
            "flags : fpu sse2 avx\n",
            "\x1bc\x1b[?7l\x1b[2Jflags : fpu sse2 avx2\n",
            "flags : fpu sse2\nflags : fpu sse2 avx\n",
        ):
            with self.subTest(prefix=prefix), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                log: Path = Path("out/apk-x86_64/boot-qemu64.log")
                log.write_bytes((prefix + boot_log(kernel_abi(PLAN, "apk"))).encode())
                with self.assertRaisesRegex(ValueError, "fallback CPU"):
                    collect.collect()

    # Only accept reviewed source moves and actual size evidence for the Alpine comparison.
    # https://docs.kernel.org/kbuild/makefiles.html#compilation-flags
    # https://llvm.org/docs/CommandGuide/llvm-size.html#options
    def test_signer_accepts_moved_sources_but_rejects_unknown_overrides(self) -> None:
        for valid in (True, False):
            with self.subTest(valid=valid), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                path: Path = Path("out/deb-x86_64/result.json")
                report: BuildResult = json.loads(path.read_text())
                flags: dict[str, str] = report["toolchain"]["network_cflags"]
                del flags["drivers/net/virtio_net.c"]
                if not valid:
                    flags["kernel/sched/core.c"] = "-O3"
                path.write_text(json.dumps(report))
                if valid:
                    collect.collect()
                else:
                    with self.assertRaisesRegex(ValueError, "artifact"):
                        collect.collect()

    def test_signer_checks_alpine_code_size_comparison(self) -> None:
        for arch in build.ARCH:
            with self.subTest(arch=arch), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                path: Path = Path(f"out/apk-{arch}/result.json")
                report: BuildResult = json.loads(path.read_text())
                report["network_text_bytes"]["delta"] = 0
                path.write_text(json.dumps(report))
                with self.assertRaisesRegex(ValueError, "size comparison"):
                    collect.collect()

    # Substitute packages and mix jobs after staging. A missing or different artifact must stop
    # the signer before private key import.
    # https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idneeds
    def test_package_replaced_after_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            next(Path("out/rpm-x86_64").glob("*.rpm")).write_bytes(b"wrong payload")
            with self.assertRaisesRegex(ValueError, "artifact"):
                collect.collect()

    def test_manifest_bound_to_original_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            with self.assertRaisesRegex(ValueError, "original release plan"):
                collect.collect({**PLAN, "commit": "other"})
            # Native equality considers an exactly representable float equal to the
            # integer serial. JSON preserves the producer's numeric representation.
            # https://docs.python.org/3.11/library/json.html#json.dumps
            source = Path("out/source/manifest.json")
            source.write_text(json.dumps({**SOURCE, "serial": float(PLAN["serial"])}))
            with self.assertRaisesRegex(ValueError, "original release plan"):
                collect.collect(PLAN)
            source.write_text(json.dumps(SOURCE))
            self.assertEqual(collect.collect(PLAN)["abi"], PLAN["abi"])

    def test_mixed_or_partial_builds_fail_before_key_import(self) -> None:
        apk: str = next(iter(package_files(PLAN, "apk", "aarch64")))
        for name in ("kernel.config", "modules.txt", "boot.log", apk, "result.json"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                path: Path = Path("out/apk-aarch64") / name
                if name.endswith(".apk"):
                    path.unlink()
                elif name == "result.json":
                    obj: dict[str, object] = json.loads(path.read_text())
                    obj["identity"] = "other"
                    path.write_text(json.dumps(obj))
                else:
                    path.write_text("different")
                with self.assertRaises(ValueError):
                    collect.collect()
