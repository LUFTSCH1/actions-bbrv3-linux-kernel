"""Check the resolved kernel profiles, toolchain and boot probes."""

import os
import re
import tempfile
import unittest
from pathlib import Path
from typing import Final
from unittest.mock import patch

from ci.core import artifacts
from ci.core.models import BBR as BBRInfo
from ci.core.models import Toolchain
from ci.core.naming import FORMATS, PROJECT_NAME, build_user
from ci.kernel import build, modules
from ci.kernel.kconfig import config_inputs, config_values
from ci.kernel.validation import check_boot, check_config, network_cflags
from tests.fixtures import (
    BBR3,
    LLVM_PIN,
    MEMORY,
    boot_log,
    generated_config,
    guest_version,
)

# Keep the upstream split-source identity distinct from the installed name.
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L2204-L2210
SPLIT: Final[BBRInfo] = {"name": "bbr3", "file": "tcp_bbr3.c"}


# Change one resolved value, including a previously absent option. Appending a
# duplicate would exercise the parser instead of the driver or boot requirement.
# https://github.com/torvalds/linux/blob/v7.4/scripts/kconfig/confdata.c#L538-L547
def set_symbol(text: str, key: str, value: str) -> str:
    line = f"CONFIG_{key}={value}"
    changed, count = re.subn(
        rf"^(?:CONFIG_{key}=.*|# CONFIG_{key} is not set)$", line, text, flags=re.M
    )
    return changed if count else text + line + "\n"


# Require disjoint fragments and the intended architecture and package overlays before evaluating
# their effective combinations.
# https://docs.kernel.org/kbuild/kconfig.html#environment-variables
# https://docs.kernel.org/kbuild/kconfig-language.html#menu-attributes
class ConfigTests(unittest.TestCase):
    # Kconfig warns on a second assignment. Check both forms of a disabled symbol,
    # including the case where the final value would pass all other constraints.
    # https://github.com/torvalds/linux/blob/v7.4/scripts/kconfig/confdata.c#L538-L547
    def test_reject_conflicting_and_repeated_symbols(self) -> None:
        base = generated_config("x86_64", "deb")
        for earlier in ("CONFIG_HZ=1000", "CONFIG_HZ=250", "# CONFIG_IPV6 is not set"):
            with self.subTest(earlier=earlier), self.assertRaisesRegex(ValueError, "Duplicate"):
                check_config(earlier + "\n" + base, "x86_64", "deb", BBR3, LLVM_PIN)
        with self.assertRaisesRegex(ValueError, "Malformed"):
            config_values("CONFIG_IPV6 y\n")
        self.assertEqual(config_values('CONFIG_CMDLINE="test=1"'), {"CMDLINE": '"test=1"'})

    def test_config_layers_are_disjoint(self) -> None:
        for arch in build.ARCH:
            for fmt in FORMATS:
                with self.subTest(arch=arch, fmt=fmt):
                    text: str = config_inputs(arch, fmt)
                    pairs: list[tuple[str, str]] = re.findall("^CONFIG_(\\w+)=(.*)$", text, re.M)
                    self.assertEqual(len(pairs), len(dict(pairs)))
                    base: str = generated_config(arch, fmt)
                    with self.assertRaisesRegex(ValueError, "HZ"):
                        check_config(base.replace("HZ=250", "HZ=1000"), arch, fmt, BBR3, LLVM_PIN)
                    info: Toolchain = check_config(base, arch, fmt, BBR3, LLVM_PIN)
                    self.assertEqual(info["clang"], LLVM_PIN["version"])
                    self.assertEqual(info["optimization"], "-Os" if fmt == "apk" else "-O2")
                    self.assertEqual(info["lto"], "none" if fmt == "apk" else "thin")
                    for key in (
                        "TCP_CONG_BBR",
                        "DEFAULT_BBR",
                        "MODULES",
                        "MODULE_COMPRESS" if fmt == "apk" else "MODULE_SIG_SHA384",
                        "NFT_FLOW_OFFLOAD",
                        "VIRTIO_BLK",
                        "BPF_JIT",
                        "IPV6",
                        "PARAVIRT_TIME_ACCOUNTING",
                        "BLK_DEV_DM",
                        "VMGENID",
                        "CRYPTO_LIB_AES_ARCH",
                        "NO_HZ_IDLE",
                        "PREEMPT_LAZY" if fmt == "apk" else "TRANSPARENT_HUGEPAGE_MADVISE",
                    ):
                        broken: str = base.replace(f"CONFIG_{key}=y", f"CONFIG_{key}=n")
                        with self.assertRaisesRegex(ValueError, key):
                            check_config(broken, arch, fmt, BBR3, LLVM_PIN)
                    with self.assertRaisesRegex(ValueError, "DEFAULT_TCP_CONG"):
                        check_config(generated_config(arch, fmt, "bbr3"), arch, fmt, BBR3, LLVM_PIN)
                    with self.assertRaisesRegex(ValueError, "native"):
                        check_config(base, arch, fmt, SPLIT, LLVM_PIN)
                    with self.assertRaisesRegex(ValueError, "TCP_CONG_BBR3"):
                        check_config(base + "CONFIG_TCP_CONG_BBR3=m\n", arch, fmt, BBR3, LLVM_PIN)
                    with self.assertRaisesRegex(ValueError, "DRM"):
                        check_config(set_symbol(base, "DRM", "y"), arch, fmt, BBR3, LLVM_PIN)

    # Kconfig can silently revise a fragment when dependencies change. Cover choices
    # outside the minimum boot set and the two valid representations of a disabled symbol.
    # https://github.com/torvalds/linux/blob/v7.4/scripts/kconfig/merge_config.sh#L317-L360
    def test_final_config_preserves_fragment_choices(self) -> None:
        for arch in build.ARCH:
            for fmt in FORMATS:
                base: str = generated_config(arch, fmt)
                target: str = "X86_64" if arch == "x86_64" else "ARM64"
                for key, old, new in (
                    (target, "y", "n"),
                    ("E1000", "y", "m"),
                    ("DM_INTEGRITY", "m", "y"),
                    ("SQUASHFS", "n" if fmt == "apk" else "m", "y"),
                    ("LOCALVERSION_AUTO", "n", "y"),
                ):
                    broken: str = base.replace(f"CONFIG_{key}={old}", f"CONFIG_{key}={new}")
                    with (
                        self.subTest(arch=arch, fmt=fmt, key=key),
                        self.assertRaisesRegex(ValueError, key),
                    ):
                        check_config(broken, arch, fmt, BBR3, LLVM_PIN)
                for line in ("# CONFIG_LOCALVERSION_AUTO is not set", ""):
                    check_config(
                        base.replace("CONFIG_LOCALVERSION_AUTO=n", line), arch, fmt, BBR3, LLVM_PIN
                    )

    # Check the two optional compute stacks and the deliberate Alpine exclusions as one package
    # contract.
    # https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdgpu/Kconfig#L3-L37
    # https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdkfd/Kconfig#L6-L13
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L16-L21
    def test_compute_driver_contract(self) -> None:
        for arch in build.ARCH:
            for fmt in FORMATS:
                base: str = generated_config(arch, fmt)
                for key in ("DRM_AMDGPU", "HSA_AMD", "HSA_AMD_SVM", "HSA_AMD_P2P"):
                    with self.subTest(arch=arch, fmt=fmt, key=key):
                        wrong: str = "y" if fmt == "apk" else "n"
                        with self.assertRaisesRegex(ValueError, key):
                            check_config(set_symbol(base, key, wrong), arch, fmt, BBR3, LLVM_PIN)

    # Exercise accelerated x86 configurations alongside the guest baseline so optional
    # instructions do not become an unconditional requirement.
    # https://github.com/torvalds/linux/blob/v7.4/arch/x86/Kconfig#L829-L841
    # https://github.com/torvalds/linux/blob/v7.4/arch/x86/crypto/Kconfig#L5-L28
    def test_x86_runtime_acceleration_and_guest_scheduling(self) -> None:
        config: str = generated_config("x86_64", "apk")
        for key in (
            "PARAVIRT_CLOCK",
            "PARAVIRT_SPINLOCKS",
            "PARAVIRT_TIME_ACCOUNTING",
            "CRYPTO_AES_NI_INTEL",
            "CRYPTO_LIB_GF128HASH_ARCH",
            "CRYPTO_LIB_CHACHA_ARCH",
        ):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                check_config(
                    config.replace(f"{key}=y", f"{key}=n"), "x86_64", "apk", BBR3, LLVM_PIN
                )
        with self.assertRaisesRegex(ValueError, "X86_NATIVE_CPU"):
            check_config(
                config.replace("NATIVE_CPU=n", "NATIVE_CPU=y"), "x86_64", "apk", BBR3, LLVM_PIN
            )

    # Verify architecture-specific choices and module verification support independently of x86
    # defaults.
    # https://docs.kernel.org/admin-guide/module-signing.html#loading-signed-modules
    # https://github.com/torvalds/linux/blob/v7.4/arch/arm64/Kconfig#L2-L263
    def test_arm64_crypto_and_module_signing(self) -> None:
        config: str = generated_config("aarch64", "rpm")
        for key in (
            "MODULE_SIG_KEY_TYPE_ECDSA",
            "CRYPTO_AES_ARM64_CE_BLK",
            "CRYPTO_GHASH_ARM64_CE",
        ):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                check_config(
                    config.replace(f"{key}=y", f"{key}=n"), "aarch64", "rpm", BBR3, LLVM_PIN
                )

    # Require the cloud device and networking baseline on every profile, including the compact
    # images.
    # https://github.com/torvalds/linux/blob/v7.4/drivers/net/Kconfig#L443-L451
    # https://github.com/torvalds/linux/blob/v7.4/net/sched/Kconfig#L299-L311
    # https://docs.kernel.org/networking/ip-sysctl.html#tcp-variables
    def test_cloud_driver_and_network_contract(self) -> None:
        for arch in build.ARCH:
            for fmt in FORMATS:
                config: str = generated_config(arch, fmt)
                keys: list[str] = ["TLS", "CRYPTO_GCM", "IP_SET", "IP_VS", "IGB", "VIRTIO_MEM"]
                if fmt == "apk":
                    keys.extend(["MODULE_COMPRESS_GZIP", "MODULE_DECOMPRESS"])
                    self.assertNotIn("CONFIG_ICE=m", config)
                else:
                    keys.extend(
                        [
                            "NUMA",
                            "MLX5_EN_TLS",
                            "ICE",
                            "SCSI_MPT3SAS",
                            "FW_LOADER_COMPRESS_XZ",
                            "FW_LOADER_COMPRESS_ZSTD",
                        ]
                    )
                for key in keys:
                    with (
                        self.subTest(arch=arch, fmt=fmt, key=key),
                        self.assertRaisesRegex(ValueError, key),
                    ):
                        check_config(
                            config.replace(f"CONFIG_{key}=", "# absent "),
                            arch,
                            fmt,
                            BBR3,
                            LLVM_PIN,
                        )

    # Test optional storage and RDMA as removable modules and check that the Alpine overlay does
    # not pull them into its payload.
    # https://github.com/torvalds/linux/blob/v7.4/drivers/infiniband/Kconfig#L2-L14
    # https://github.com/torvalds/linux/blob/v7.4/drivers/scsi/Kconfig#L21-L45
    def test_storage_and_rdma_stay_modular_and_out_of_alpine(self) -> None:
        for arch in build.ARCH:
            for fmt in FORMATS:
                config: str = generated_config(arch, fmt)
                for key in ("NFSD", "CEPH_FS", "BLK_DEV_RBD", "INFINIBAND", "MLX5_INFINIBAND"):
                    with (
                        self.subTest(arch=arch, fmt=fmt, key=key),
                        self.assertRaisesRegex(ValueError, key),
                    ):
                        check_config(set_symbol(config, key, "y"), arch, fmt, BBR3, LLVM_PIN)
                if fmt != "apk":
                    for key in ("DEVICE_PRIVATE", "DMA_SHARED_BUFFER", "HMM_MIRROR"):
                        with self.assertRaisesRegex(ValueError, key):
                            check_config(
                                config.replace(f"CONFIG_{key}=y", ""), arch, fmt, BBR3, LLVM_PIN
                            )

    # Require the file-based capture path only on regular hosts and keep the Alpine size exception
    # explicit.
    # https://docs.kernel.org/admin-guide/kdump/kdump.html#system-kernel-config-options
    # https://github.com/torvalds/linux/blob/v7.4/kernel/Kconfig.kexec#L38-L47
    def test_kdump_uses_the_file_loader_on_regular_hosts(self) -> None:
        for arch in build.ARCH:
            for fmt in FORMATS:
                config: str = generated_config(arch, fmt)
                with (
                    self.subTest(arch=arch, fmt=fmt),
                    self.assertRaisesRegex(ValueError, "unwanted KEXEC$"),
                ):
                    check_config(set_symbol(config, "KEXEC", "y"), arch, fmt, BBR3, LLVM_PIN)
                if fmt == "apk":
                    for key in ("KEXEC_FILE", "CRASH_DUMP"):
                        with (
                            self.subTest(arch=arch, key=key),
                            self.assertRaisesRegex(ValueError, f"unwanted {key}"),
                        ):
                            check_config(set_symbol(config, key, "y"), arch, fmt, BBR3, LLVM_PIN)
                    continue
                image: str = (
                    "KEXEC_BZIMAGE_VERIFY_SIG" if arch == "x86_64" else "KEXEC_IMAGE_VERIFY_SIG"
                )
                for key in ("KEXEC_FILE", "KEXEC_SIG", image, "CRASH_DUMP", "PROC_VMCORE"):
                    with (
                        self.subTest(arch=arch, fmt=fmt, key=key),
                        self.assertRaisesRegex(ValueError, f"{key} expected y"),
                    ):
                        broken: str = config.replace(
                            f"CONFIG_{key}=y", f"# CONFIG_{key} is not set"
                        )
                        check_config(broken, arch, fmt, BBR3, LLVM_PIN)

    # Check container prerequisites as a group. Enabling namespaces alone would miss controller
    # and filesystem dependencies.
    # https://docs.kernel.org/admin-guide/cgroup-v2.html#controlling-controllers
    # https://docs.kernel.org/filesystems/overlayfs.html#upper-and-lower
    def test_container_host_requirements(self) -> None:
        for fmt in FORMATS:
            config: str = generated_config("x86_64", fmt)
            required: list[str] = [
                "BLK_CGROUP_IOCOST",
                "BLK_CGROUP_IOPRIO",
                "CFS_BANDWIDTH",
                "CPUSETS",
                "IPC_NS",
                "TMPFS_XATTR",
                "OVERLAY_FS",
                "FUSE_FS",
                "BRIDGE_NETFILTER",
                "NETFILTER_XT_MATCH_ADDRTYPE",
                "IP6_NF_TARGET_MASQUERADE",
            ]
            if fmt != "apk":
                required.extend(["CHECKPOINT_RESTORE", "USERFAULTFD", "UCLAMP_TASK_GROUP"])
            for key in required:
                with self.subTest(fmt=fmt, key=key), self.assertRaisesRegex(ValueError, key):
                    check_config(
                        config.replace(f"CONFIG_{key}=", "# absent "),
                        "x86_64",
                        fmt,
                        BBR3,
                        LLVM_PIN,
                    )

    # Keep separate throughput and size goals for the two network builds. Test the effective
    # selection on both architectures.
    # https://clang.llvm.org/docs/CommandGuide/clang.html#cmdoption-Os
    # https://clang.llvm.org/docs/CommandGuide/clang.html#cmdoption-O2
    def test_network_optimization_profiles(self) -> None:
        for arch in build.ARCH:
            for fmt in FORMATS:
                flags: dict[str, str] = network_cflags(arch, fmt, BBR3["file"])
                if arch == "aarch64" and fmt != "apk":
                    self.assertEqual(flags, {})
                    continue
                self.assertIn(f"net/ipv4/{BBR3['file']}", flags)
                self.assertIn("net/netfilter/nf_flow_table_ip.c", flags)
                self.assertIn("drivers/net/virtio_net.c", flags)
                self.assertEqual(set(flags.values()), {"-O2" if fmt == "apk" else "-O3"})
                if fmt == "apk":
                    self.assertIn("net/tls/tls_sw.c", flags)
                    self.assertIn("lib/crypto/chacha20poly1305.c", flags)
                    self.assertIn("drivers/net/wireguard/receive.c", flags)
                    self.assertEqual(
                        "arch/arm64/crypto/ghash-ce-glue.c" in flags, arch == "aarch64"
                    )
                    self.assertEqual(
                        "arch/x86/crypto/aesni-intel_glue.c" in flags, arch == "x86_64"
                    )
        with self.assertRaisesRegex(ValueError, "BBR"):
            network_cflags("x86_64", "deb", SPLIT["file"])
        with self.assertRaisesRegex(ValueError, "BBR"):
            network_cflags("x86_64", "deb", "../other.c")

    # Inspect the generated command file so an accepted config cannot mask a later flag override
    # or an unreviewed source move.
    # https://github.com/torvalds/linux/blob/v7.4/scripts/Kbuild.include#L165-L207
    # https://docs.kernel.org/kbuild/makefiles.html#compilation-flags
    def test_effective_kbuild_flags_and_upstream_file_moves(self) -> None:
        for arch in build.ARCH:
            with self.subTest(arch=arch), tempfile.TemporaryDirectory() as tmp:
                tree: Path = Path(tmp)
                directory: Path = tree / "net/ipv4"
                directory.mkdir(parents=True)
                makefile: Path = directory / "Makefile"
                makefile.write_text("ccflags-y += -Wall\n")
                with self.assertRaisesRegex(ValueError, "Missing BBR"):
                    build.network_sources(tree, arch, "apk", BBR3)
                (directory / "tcp_bbr.c").touch()
                (directory / "tcp_input.c").touch()
                sources: set[str] = build.network_sources(tree, arch, "apk", BBR3)
                flags: dict[str, str] = network_cflags(arch, "apk", BBR3["file"], sources)
                self.assertEqual(
                    flags, {"net/ipv4/tcp_bbr.c": "-O2", "net/ipv4/tcp_input.c": "-O2"}
                )
                build.tune_network(tree, flags, "-Os")
                self.assertTrue(makefile.read_text().startswith("ccflags-y += -Wall\n"))
                target: str = "-march=x86-64" if arch == "x86_64" else "-Wa,-march=armv8.5-a"
                for source in flags:
                    stem: str = Path(source).stem
                    self.assertIn(f"CFLAGS_REMOVE_{stem}.o += -Os\n", makefile.read_text())
                    self.assertIn(f"CFLAGS_{stem}.o += -O2\n", makefile.read_text())
                    record: Path = directory / f".{stem}.o.cmd"
                    command: str = f"savedcmd_{stem}.o := clang {target} -O2"
                    record.write_text(f"{command} -c {source}; objtool --link\n")
                build.check_network_commands(tree, arch, flags)
                for bad in ("-Os", "-march=native", "-mcpu=native", "-march=x86-64-v3"):
                    record.write_text(f"{command} {bad}")
                    with self.assertRaisesRegex(ValueError, "Kbuild flags"):
                        build.check_network_commands(tree, arch, flags)

    # Check the user-facing paths after splitting optional drivers, including compressed APK
    # modules. A missing shared DRM payload must not produce a plausible inventory.
    # https://docs.kernel.org/kbuild/kbuild.html#modules-builtin
    # https://docs.kernel.org/kbuild/modules.html#module-installation
    def test_inventory_follows_packaged_module_owners(self) -> None:
        for fmt in FORMATS:
            with self.subTest(fmt=fmt), tempfile.TemporaryDirectory() as tmp:
                root: Path = Path(tmp) / "root"
                relative: str = "lib/modules/test" if fmt == "apk" else "usr/lib/modules/test"
                base: Path = root / relative
                (base / "kernel").mkdir(parents=True)
                (base / "modules.builtin").write_text("kernel/virtio_net.ko\n")
                suffix: str = ".ko.gz" if fmt == "apk" else ".ko"
                (base / "kernel" / f"wireguard{suffix}").touch()
                expected: str = f"builtin\tkernel/virtio_net.ko\nimage\tkernel/wireguard{suffix}\n"
                if fmt != "apk":
                    with self.assertRaisesRegex(ValueError, "Empty kernel module"):
                        modules.module_inventory(root, "test", fmt)
                    for name in ("drm", "amdgpu", "nvidia"):
                        owner: Path = root.parent / name / relative
                        owner.mkdir(parents=True)
                        (owner / f"{name}.ko").touch()
                        expected += f"{name}\t{name}.ko\n"
                self.assertEqual(modules.module_inventory(root, "test", fmt), expected)

    # Exercise the target module compression choices independently of which decoders happen to be
    # installed on the test host.
    # https://manpages.debian.org/trixie/kmod/depmod.8.en.html#OPTIONS
    # https://github.com/torvalds/linux/blob/v7.4/kernel/module/Kconfig#L346-L398
    def test_module_index_uses_the_target_compression_support(self) -> None:
        root: Path = Path("root")
        symbols: Path = Path("linux/System.map")
        abi: str = "7.4.0-test"
        with patch("ci.kernel.modules.subprocess.run") as run:
            for fmt in FORMATS:
                with self.subTest(fmt=fmt):
                    modules.index_modules(root, symbols, abi, fmt)
                    args: list[str | Path] = run.call_args.args[0]
                    if fmt == "apk":
                        self.assertEqual(args[:2], ["docker", "run"])
                        self.assertIn(artifacts.ALPINE, args)
                        self.assertIn(f"{symbols.resolve()}:/System.map:ro", args)
                        self.assertIn(
                            f"{(root / 'lib/modules' / abi).resolve()}:/lib/modules/{abi}", args
                        )
                        self.assertIn("--show-depends", str(args[-3]))
                    else:
                        self.assertEqual(args, ["depmod", "-b", root, "-F", symbols, abi])

    # Reject a different tool revision or LTO mode before trusting guest results.
    # https://docs.kernel.org/kbuild/llvm.html#the-llvm-argument
    # https://github.com/torvalds/linux/blob/v7.4/Makefile#L744-L751
    def test_wrong_compiler_or_lto_is_rejected(self) -> None:
        for fmt in FORMATS:
            raw: str = generated_config("aarch64", fmt)
            lto: str = "LTO_NONE" if fmt == "apk" else "LTO_CLANG_THIN"
            for key in ("CLANG_VERSION", "LLD_VERSION", "CC_IS_CLANG", "LD_IS_LLD", lto):
                with (
                    self.subTest(fmt=fmt, key=key),
                    self.assertRaisesRegex(ValueError, key.removesuffix("_VERSION")),
                ):
                    broken: str = raw.replace(f"CONFIG_{key}=", "# absent ")
                    check_config(broken, "aarch64", fmt, BBR3, LLVM_PIN)

    def test_wrong_llvm_patch_is_rejected(self) -> None:
        raw: str = generated_config("aarch64", "apk")
        for tool in ("CLANG", "LLD"):
            with self.subTest(tool=tool), self.assertRaisesRegex(ValueError, tool):
                broken: str = raw.replace(f"{tool}_VERSION=230108", f"{tool}_VERSION=230107")
                check_config(broken, "aarch64", "apk", BBR3, LLVM_PIN)

    # A fork must use its own owner. Local jobs must be independent of the login name and
    # reject values unsafe in the C banner or the resource manager's make recipe.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/variables#default-environment-variables
    # https://github.com/torvalds/linux/blob/v7.4/scripts/mkcompile_h#L8-L27
    def test_build_user(self) -> None:
        with patch.dict(os.environ, {"USER": "runner"}, clear=True):
            self.assertEqual(build_user(), "local-build")
            os.environ["GITHUB_REPOSITORY_OWNER"] = "Example-Org"
            self.assertEqual(build_user(), "Example-Org")
            for invalid in ("", "owner/repo", 'owner"', "owner\n", "$(USER)"):
                os.environ["GITHUB_REPOSITORY_OWNER"] = invalid
                with self.assertRaises(ValueError):
                    build_user()

    # Check complete boot evidence and guest memory fields, including failures mixed into an
    # otherwise plausible log.
    # https://docs.kernel.org/admin-guide/serial-console.html#linux-serial-console
    # https://man7.org/linux/man-pages/man5/proc_meminfo.5.html#DESCRIPTION
    def test_boot_requires_real_sample_and_clean_exit(self) -> None:
        log: str = boot_log("kernel")
        self.assertEqual(check_boot(log, "kernel", "bbr"), MEMORY)
        for bad in (
            log + log,
            guest_version("old") + log,
            "KVMNET-KFD old\n" + log,
            log + "Slab: 123 kB\n",
            log.replace(str(MEMORY["MemTotal"]), "0"),
            log.replace(str(MEMORY["MemAvailable"]), "999999"),
            log.replace("MemAvailable", "Other"),
            log.replace("kernel bbr", "kernel bbr3"),
            log.replace(f"({build_user()}@{PROJECT_NAME})", "(runner@build-vm)"),
            log.replace("Linux version kernel", "Linux version old"),
            log + "Kernel panic - not syncing",
            "KVMNET-FAIL stage=fq status=1\n" + log,
        ):
            with self.assertRaises(ValueError):
                check_boot(bad, "kernel", "bbr")
