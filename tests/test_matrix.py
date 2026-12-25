import gzip
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from typing import Final
from unittest.mock import patch

from fixtures import (
    BBR3,
    LLVM_PIN,
    MEMORY,
    PLAN,
    SOURCE,
    build_result,
    driver_fixture,
    generated_config,
    kernel_fixture,
)

from ci import build, licenses, llvm, package, repository
from ci.models import BBR as BBRInfo
from ci.models import LLVM, Arch, BuildResult, PackageFormat, RepositoryManifest, Toolchain
from ci.naming import (
    AMDGPU_PACKAGE,
    ARCHES,
    FORMATS,
    NVIDIA_PACKAGE,
    NVIDIA_VERSION,
    PACKAGE,
    PROJECT_NAME,
    build_user,
    homepage,
    kernel_abi,
    native_arch,
    package_files,
)
from ci.source import NVIDIA_PATCH, NVIDIA_SOURCE, digest
from ci.validation import check_boot, check_config, config_inputs, network_cflags


# The boot payload is a closed list. Debian and RPM store the ABI on the tracker, while
# Alpine already has a native release file for update-extlinux.
# https://www.debian.org/doc/debian-policy/ch-docs.html#copyright-information
# https://rpm.org/docs/latest/manual/spec.html#license-since-rpm--411
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L182-L205
def boot_files(fmt: str, abi: str) -> set[str]:
    common = {"usr/sbin/kvmnet", "usr/lib/kvmnet/boot.sh", "usr/lib/kvmnet/fallback.sh"}
    if fmt != "rpm":
        common.add("usr/lib/kvmnet/menu.awk")
    if fmt == "apk":
        return common | {
            "lib/apk/commit_hooks.d/kvmnet",
            f"lib/modules/{abi}/kernel-suffix",
            "usr/share/kernel/kvmnet/kernel.release",
        }
    common.update({"usr/lib/kvmnet/abi", "usr/share/man/man8/kvmnet.8.gz"})
    if fmt == "deb":
        return common | {"etc/kernel/postinst.d/kvmnet", f"usr/share/doc/{PACKAGE}/copyright"}
    return common | {"etc/kernel/install.d/99-kvmnet.install", f"usr/share/licenses/{PACKAGE}/MIT"}


# Keep the upstream split-source identity distinct from the installed name.
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L2204-L2210
SPLIT: Final[BBRInfo] = {"name": "bbr3", "file": "tcp_bbr3.c"}


# Model the CRLF serial stream, /proc/version and memory sample that reach the signer.
# https://github.com/torvalds/linux/blob/v7.4/init/version.c#L36-L39
# https://docs.kernel.org/admin-guide/serial-console.html#linux-serial-console
# https://man7.org/linux/man-pages/man5/proc_meminfo.5.html#DESCRIPTION
def boot_log(abi: str) -> str:
    return (
        f"KVMNET-VERSION Linux version {abi} ({build_user()}@{PROJECT_NAME}) (Clang, LLD) #1\r\n"
        + "".join(f"{key}:    {value} kB\r\n" for key, value in MEMORY.items())
        + f"KVMNET-OK {abi} bbr\r\n"
    )


# Require disjoint fragments and the intended architecture and package overlays before evaluating
# their effective combinations.
# https://docs.kernel.org/kbuild/kconfig.html#environment-variables
# https://docs.kernel.org/kbuild/kconfig-language.html#menu-attributes
class ConfigTests(unittest.TestCase):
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
                        check_config(base + "CONFIG_DRM=y\n", arch, fmt, BBR3, LLVM_PIN)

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
                            check_config(
                                base + f"CONFIG_{key}={wrong}\n", arch, fmt, BBR3, LLVM_PIN
                            )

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
                        check_config(config + f"CONFIG_{key}=y\n", arch, fmt, BBR3, LLVM_PIN)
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
                    check_config(config + "CONFIG_KEXEC=y\n", arch, fmt, BBR3, LLVM_PIN)
                if fmt == "apk":
                    for key in ("KEXEC_FILE", "CRASH_DUMP"):
                        with (
                            self.subTest(arch=arch, key=key),
                            self.assertRaisesRegex(ValueError, f"unwanted {key}"),
                        ):
                            check_config(config + f"CONFIG_{key}=y\n", arch, fmt, BBR3, LLVM_PIN)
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
                        build.module_inventory(root, "test", fmt)
                    for name in ("drm", "amdgpu", "nvidia"):
                        owner: Path = root.parent / name / relative
                        owner.mkdir(parents=True)
                        (owner / f"{name}.ko").touch()
                        expected += f"{name}\t{name}.ko\n"
                self.assertEqual(build.module_inventory(root, "test", fmt), expected)

    # Exercise the target module compression choices independently of which decoders happen to be
    # installed on the test host.
    # https://manpages.debian.org/trixie/kmod/depmod.8.en.html#OPTIONS
    # https://github.com/torvalds/linux/blob/v7.4/kernel/module/Kconfig#L346-L398
    def test_module_index_uses_the_target_compression_support(self) -> None:
        root: Path = Path("root")
        symbols: Path = Path("linux/System.map")
        abi: str = "7.4.0-test"
        with patch("ci.build.subprocess.run") as run:
            for fmt in FORMATS:
                with self.subTest(fmt=fmt):
                    build.index_modules(root, symbols, abi, fmt)
                    args: list[str | Path] = run.call_args.args[0]
                    if fmt == "apk":
                        self.assertEqual(args[:2], ["docker", "run"])
                        self.assertIn(package.ALPINE, args)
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
            log.replace("MemAvailable", "Other"),
            log.replace("kernel bbr", "kernel bbr3"),
            log.replace(f"({build_user()}@{PROJECT_NAME})", "(runner@build-vm)"),
            log.replace("Linux version kernel", "Linux version old"),
            log + "Kernel panic - not syncing",
            "KVMNET-FAIL stage=fq status=1\n" + log,
        ):
            with self.assertRaises(ValueError):
                check_boot(bad, "kernel", "bbr")

    # Measure selected ELF sections independently of DWARF growth. Native object tests require the
    # matching LLVM utilities.
    # https://llvm.org/docs/CommandGuide/llvm-size.html#options
    def test_elf_section_sizes_ignore_build_debug_info(self) -> None:
        output: str = (
            "vmlinux  :\nsection     size        addr\n.text  1048576 0\n"
            ".debug_info 9876543 10\n.BTF 512 20\n.data 256 30\n.bss 16 40\n"
        )
        with patch("ci.build.subprocess.check_output", return_value=output):
            self.assertEqual(
                build.section_sizes(Path("kernel"), llvm.bin_dir(LLVM_PIN["version"])),
                {".text": 1048576, ".BTF": 512, ".data": 256, ".bss": 16},
            )

    def test_llvm_linux_targets(self) -> None:
        # Use the actual linker and size utility without building a kernel or sysroot.
        if os.environ.get("KVMNET_TEST_NATIVE") == "1":
            tools: Path = llvm.bin_dir(os.environ["KVMNET_LLVM_VERSION"])
        else:
            # Local checkouts can use a complete LLVM installation on PATH.
            executable: str | None = shutil.which("clang")
            if not executable:
                self.skipTest("requires Clang")
            tools = Path(executable).parent
            for name in ("ld.lld", "llvm-size", "llvm-strip", "llvm-readelf"):
                if not shutil.which(name, path=str(tools)):
                    self.skipTest(f"missing {name} alongside Clang")
        clang: Path = tools / "clang"
        machines: dict[Arch, int] = {"x86_64": 62, "aarch64": 183}
        for arch, machine in machines.items():
            for fmt in FORMATS:
                with self.subTest(arch=arch, fmt=fmt), tempfile.TemporaryDirectory() as tmp:
                    tree: Path = Path(tmp)
                    (tree / "main.c").write_text(
                        "extern int f(int); int start(void) {return f(1);}\n"
                    )
                    (tree / "other.c").write_text("int f(int n) {return n * 2;}\n")
                    info: Toolchain = check_config(
                        generated_config(arch, fmt), arch, fmt, BBR3, LLVM_PIN
                    )
                    flags: list[str] = [info["optimization"]]
                    if info["lto"] == "thin":
                        flags.append("-flto=thin")
                    base: list[str | Path] = [
                        clang,
                        f"--target={arch}-linux-gnu",
                        *flags,
                        "-g",
                        "-ffreestanding",
                    ]
                    extra: list[str] = []
                    if arch == "x86_64":
                        base.extend(["-march=x86-64", "-mno-sse", "-mno-red-zone"])
                    if info["network_cflags"]:
                        extra = [info["network_cflags"]["net/ipv4/tcp_bbr.c"]]
                    variants: tuple[list[str], ...] = (
                        ([], extra) if extra and fmt == "apk" else (extra,)
                    )
                    for override in variants:
                        subprocess.run(
                            [*base, *override, "-c", "other.c", "-o", "other.o"],
                            cwd=tree,
                            check=True,
                        )
                        if fmt == "apk":
                            sizes: dict[str, int] = build.network_text_sizes(
                                tree, tools, ["other.c"]
                            )
                            self.assertGreater(sizes["other.c"], 0)
                    subprocess.run(
                        [
                            *base,
                            "-static",
                            "-nostdlib",
                            "-fuse-ld=lld",
                            "-Wl,-e,start",
                            "main.c",
                            "other.o",
                            "-o",
                            "vmlinux",
                        ],
                        cwd=tree,
                        check=True,
                    )
                    header: bytes = (tree / "vmlinux").read_bytes()[:20]
                    self.assertEqual(header[:6], b"\x7fELF\x02\x01")
                    self.assertEqual(int.from_bytes(header[18:20], "little"), machine)
                    self.assertGreater(build.section_sizes(tree, tools)[".text"], 0)
                    self.check_module_strip(tree, tools, base, fmt)

    # Link a relocatable object with a real undefined reference, modinfo and a
    # build ID. Exercise the release options on both ELF64 targets and on gzip
    # input. Missing symbols and leaked build paths must fail before packaging.
    # https://manpages.debian.org/trixie/lld-19/ld.lld-19.1.en.html#OPTIONS
    # https://llvm.org/docs/CommandGuide/llvm-readelf.html#options
    # https://llvm.org/docs/CommandGuide/llvm-strip.html#cmdoption-llvm-strip-remove-section
    # https://clang.llvm.org/docs/ClangCommandLineReference.html#cmdoption-clang-ffile-prefix-map
    # https://github.com/torvalds/linux/blob/v7.4/kernel/module/main.c#L2195-L2215
    def check_module_strip(
        self, tree: Path, tools: Path, base: list[str | Path], fmt: PackageFormat
    ) -> None:
        src: Path = tree / "probe.c"
        src.write_text(
            '__attribute__((section(".modinfo"))) const char name[] = "name=probe";\n'
            'const char file[] = "file=" __FILE__;\n'
            "extern int f(int); int init_module(void) {return f(42);}\n"
        )
        module: Path = tree / "probe.ko"
        subprocess.run(
            [*base, f"-ffile-prefix-map={tree}=.", "-c", src, "-o", tree / "probe.o"],
            cwd=tree,
            check=True,
        )
        subprocess.run(
            [tools / "ld.lld", "-r", "--build-id=sha1", "probe.o", "-o", module],
            cwd=tree,
            check=True,
        )
        with self.assertRaisesRegex(ValueError, "Unstripped"):
            build.check_modules(tree, tools, tree, "deb")
        subprocess.run([tools / "llvm-strip", *build.MODULE_STRIP.split(), module], check=True)
        raw: bytes = module.read_bytes()
        self.assertRegex(raw, rb"file=(?:\./)?probe\.c\x00")
        relocs: str = subprocess.check_output(
            [tools / "llvm-readelf", "--relocations", "--wide", module], text=True
        )
        self.assertRegex(relocs, r"\bf\b")
        # Alpine's inventory can only describe compressed modules. Reject an uncompressed
        # object even when the ELF inside it would otherwise pass.
        # https://github.com/torvalds/linux/blob/v7.4/scripts/Makefile.modinst#L145-L156
        if fmt == "apk":
            with self.assertRaisesRegex(ValueError, "Unexpected module format"):
                build.check_modules(tree, tools, tree, fmt)
            module.unlink()
            module = tree / "probe.ko.gz"
            module.write_bytes(gzip.compress(raw))
        staged: bytes = module.read_bytes()
        build.check_modules(tree, tools, tree, fmt)
        self.assertEqual(module.read_bytes(), staged)
        if fmt != "apk":
            # A mapped driver can still include an unmapped kernel header. Exercise the
            # path check independently of the ELF section names.
            # https://docs.kernel.org/kbuild/reproducible-builds.html#absolute-filenames
            module.write_bytes(raw + os.fsencode(tree / "include/linux/module.h"))
            with self.assertRaisesRegex(ValueError, "Build path"):
                build.check_modules(tree, tools, tree, fmt)
            # A blind strip defaults to --strip-all, which breaks module loading.
            # https://llvm.org/docs/CommandGuide/llvm-strip.html#description
            module.write_bytes(raw)
            subprocess.run([tools / "llvm-strip", module], check=True)
            with self.assertRaisesRegex(ValueError, "Missing module"):
                build.check_modules(tree, tools, tree, fmt)

    # Compare complete file sets so an unrelated helper, unit or configuration fails the test.
    # The tracker owns boot selection. Only GRUB users need the menu parser.
    # https://www.debian.org/doc/debian-policy/ch-docs.html#manual-pages
    # https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks
    # https://man7.org/linux/man-pages/man8/kernel-install.8.html#DESCRIPTION
    # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L15-L29
    def test_package_templates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ):
            for fmt in FORMATS:
                root: Path = Path(tmp) / fmt
                root.mkdir()
                abi: str = kernel_abi(PLAN, fmt)
                package.tools(root, fmt, abi)
                self.assertEqual(
                    {f.relative_to(root).as_posix() for f in root.rglob("*") if f.is_file()},
                    boot_files(fmt, abi),
                )
                manual: Path = root / "usr/share/man/man8/kvmnet.8.gz"
                self.assertEqual(manual.is_file(), fmt != "apk")
                if fmt != "apk":
                    self.assertEqual(
                        gzip.decompress(manual.read_bytes()),
                        Path("packaging/kvmnet.8").read_bytes(),
                    )
                    self.assertEqual(
                        (root / "usr/lib/kvmnet/abi").read_bytes(), (abi + "\n").encode()
                    )
                else:
                    release: Path = root / "usr/share/kernel/kvmnet/kernel.release"
                    suffix: Path = root / "lib/modules" / abi / "kernel-suffix"
                    self.assertEqual(release.read_bytes(), (abi + "\n").encode())
                    self.assertEqual(suffix.read_bytes(), b"-kvmnet\n")
            spec: Path = Path(tmp) / "kernel.spec"
            package.template(
                "packaging/rpm/kvmnet.spec.in",
                spec,
                ABI=PLAN["abi"],
                VERSION=PLAN["version"],
                SERIAL=PLAN["serial"],
                PACKAGE=PACKAGE,
                URL=homepage(),
                ROOT="r",
                META="m",
                NVIDIA="d",
                TRACKING="t",
                NVIDIA_PACKAGE=NVIDIA_PACKAGE,
                NVIDIA_VERSION=NVIDIA_VERSION,
                AMDGPU="a",
                DRM="s",
                AMDGPU_META="b",
                AMDGPU_PACKAGE=AMDGPU_PACKAGE,
                PREFLIGHT=Path("packaging/preflight").read_text().replace("%", "%%"),
            )
            self.assertNotRegex(spec.read_text(), "@[A-Z_]+@")
            self.assertIn("kvmnet-image-%{abi}", spec.read_text())
            self.assertIn("%posttrans\n/usr/sbin/kvmnet configure rpm", spec.read_text())
            for stage in ("preinst", "postinst", "prerm", "postrm"):
                hook: Path = Path(tmp) / stage
                package.template("packaging/deb/hook", hook, ABI=PLAN["abi"], STAGE=stage)
                self.assertIn(f"stage='{stage}'", hook.read_text())
                self.assertIn(PLAN["abi"], hook.read_text())


# Use actual dpkg tooling when available. Replace the hook dispatchers in a private tree to check
# arguments and the legacy protocol without modifying the host.
# https://manpages.debian.org/trixie/linux-base/linux-run-hooks.1.en.html#SYNOPSIS
# https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks
@unittest.skipUnless(
    platform.system() == "Linux"
    and shutil.which("dpkg-gencontrol")
    and platform.machine() in build.ARCH,
    "requires native dpkg-dev",
)
class DebianPackageTests(unittest.TestCase):
    def test_kernel_hook_protocol(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base: Path = Path(tmp)
            hook: Path = base / "preinst"
            abi: str = PLAN["abi"]
            image: str = f"/boot/vmlinuz-{abi}"
            package.template("packaging/deb/hook", hook, ABI=abi, STAGE="preinst")
            hook.write_text(
                hook.read_text()
                .replace("/etc/kernel/", f"{base}/etc/")
                .replace("/usr/share/kernel/", f"{base}/share/")
            )
            for directory in ("etc", "share"):
                (base / directory / "preinst.d").mkdir(parents=True)
            env: dict[str, str] = {"PATH": tmp, "STATUS": "0"}
            args: list[str | Path] = [hook, "upgrade", "7.3-1", "7.4-2"]
            for program in ("run-parts", "linux-run-hooks"):
                stub: Path = base / program
                stub.write_text(
                    "#!/bin/sh\n"
                    "if read -r line; then exit 1; fi\n"
                    'echo "$INITRD $*"\n'
                    'echo "$DEB_MAINT_PARAMS"\n'
                    'exit "$STATUS"\n'
                )
                stub.chmod(0o755)
                result: subprocess.CompletedProcess[str] = subprocess.run(
                    args, env=env, check=True, text=True, capture_output=True, input="debconf\n"
                )
                self.assertFalse(result.stdout)
                if program == "linux-run-hooks":
                    self.assertIn(
                        f"Yes image preinst {abi} {image} -- upgrade 7.3-1 7.4-2\n",
                        result.stderr,
                    )
                else:
                    # With both directories present, Noble's single-directory run-parts
                    # must still receive exactly the directory used by its official image.
                    # https://manpages.ubuntu.com/manpages/noble/en/man8/run-parts.8.html#synopsis
                    self.assertEqual(
                        result.stderr,
                        f"Yes --report --exit-on-error --arg={abi} --arg={image} "
                        f"{base}/etc/preinst.d\nupgrade 7.3-1 7.4-2\n",
                    )
                failed: subprocess.CompletedProcess[bytes] = subprocess.run(
                    args, env={**env, "STATUS": "5"}, capture_output=True
                )
                self.assertEqual(failed.returncode, 5)
                self.assertEqual(failed.stderr.count(b"Yes "), 1)

    # Keep the linux-base call ahead of the boot loader hooks. A reinstall must not
    # promote the kernel again, and an old postrm must never retire the new links.
    # https://manpages.debian.org/trixie/linux-base/linux-update-symlinks.1.en.html#DESCRIPTION
    # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-mscriptsinstact
    def test_image_link_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base: Path = Path(tmp)
            abi: str = PLAN["abi"]
            image: str = f"/boot/vmlinuz-{abi}"
            hook: Path = base / "hook"
            for tool in ("depmod", "linux-update-symlinks", "linux-run-hooks"):
                stub: Path = base / tool
                stub.write_text('#!/bin/sh\necho "' + tool + ' $*"\n')
                stub.chmod(0o755)
            (base / f"initrd.img-{abi}").write_text("init")
            for stage, args, change in (
                ("postinst", ["configure"], "install"),
                ("postinst", ["configure", "7.4-1"], "upgrade"),
                ("postrm", ["remove"], "remove"),
                ("postrm", ["purge"], "remove"),
                ("postrm", ["upgrade", "7.4-2"], ""),
            ):
                package.template("packaging/deb/hook", hook, ABI=abi, STAGE=stage)
                hook.write_text(
                    hook.read_text()
                    .replace("/boot/initrd.", f"{base}/initrd.")
                    .replace("/usr/lib/modules/", f"{base}/modules/")
                )
                result: subprocess.CompletedProcess[str] = subprocess.run(
                    [hook, *args], env={"PATH": tmp}, text=True, capture_output=True, check=True
                )
                expected: list[str] = [f"depmod -a {abi}"] if stage == "postinst" else []
                if change:
                    expected.extend(
                        [
                            f"linux-update-symlinks {change} {abi} {image}",
                            f"linux-run-hooks image {stage} {abi} {image} -- {' '.join(args)}",
                        ]
                    )
                self.assertEqual(result.stderr.splitlines(), expected)
                self.assertFalse(result.stdout)

            # A failing link update must stop dispatch. A later purge can run
            # without linux-base after dependencies have already been removed.
            # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-mscriptsinstact
            package.template("packaging/deb/hook", hook, ABI=abi, STAGE="postrm")
            hook.write_text(hook.read_text().replace("/usr/lib/modules/", f"{base}/modules/"))
            links: Path = base / "linux-update-symlinks"
            links.write_text("#!/bin/sh\nexit 5\n")
            failed: subprocess.CompletedProcess[bytes] = subprocess.run(
                [hook, "remove"], env={"PATH": tmp}, capture_output=True
            )
            self.assertEqual(failed.returncode, 5)
            self.assertFalse(failed.stderr)
            links.unlink()
            result = subprocess.run(
                [hook, "purge"], env={"PATH": tmp}, text=True, capture_output=True, check=True
            )
            self.assertEqual(
                result.stderr, f"linux-run-hooks image postrm {abi} {image} -- purge\n"
            )

    # A failed uname must block removal before dispatch. Only purge retires depmod
    # output, and the Debian postrm protocol allows a repeat after partial cleanup.
    # https://manpages.debian.org/trixie/linux-base/linux-check-removal.1.en.html#DESCRIPTION
    # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-removedetails
    # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-idempotency
    def test_image_removal_guards_and_index_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root: Path = Path(tmp)
            abi: str = PLAN["abi"]
            hook: Path = root / "hook"
            called: Path = root / "trace"
            for program in ("linux-run-hooks", "uname"):
                script: Path = root / program
                script.write_text(
                    '#!/bin/sh\necho "$*" >> "$TRACE"\n'
                    if program == "linux-run-hooks"
                    else '#!/bin/sh\necho "$RUNNING"\nexit "$STATUS"\n'
                )
                script.chmod(0o755)
            for tool in ("rm", "rmdir"):
                (root / tool).symlink_to(f"/usr/bin/{tool}")
            env: dict[str, str] = {"PATH": tmp, "TRACE": str(called)}
            package.template("packaging/deb/hook", hook, ABI=abi, STAGE="prerm")
            for running, status in ((abi, "0"), ("", "0"), ("stock", "2"), ("stock", "0")):
                result = subprocess.run(
                    [hook, "remove"],
                    env={**env, "RUNNING": running, "STATUS": status},
                    capture_output=True,
                )
                allowed: bool = running == "stock" and status == "0"
                self.assertEqual(result.returncode == 0, allowed)
                self.assertEqual(called.exists(), allowed)
            package.template("packaging/deb/hook", hook, ABI=abi, STAGE="postrm")
            hook.write_text(hook.read_text().replace("/usr/lib/modules/", f"{root}/"))
            modules: Path = root / abi
            modules.mkdir()
            for index in (*package.DEPMOD_INDEXES, "local.bin"):
                (modules / f"modules.{index}").touch()
            subprocess.run([hook, "remove"], env=env, check=True)
            self.assertTrue((modules / "modules.dep.bin").exists())
            subprocess.run([hook, "purge"], env=env, check=True)
            self.assertEqual(list(modules.iterdir()), [modules / "modules.local.bin"])
            (modules / "modules.local.bin").unlink()
            subprocess.run([hook, "purge"], env=env, check=True)
            self.assertFalse(modules.exists())
            modules.symlink_to(root, target_is_directory=True)
            (root / "modules.dep").touch()
            subprocess.run([hook, "purge"], env=env, check=True)
            self.assertTrue((root / "modules.dep").exists())

    # Unpack native binaries and compare their actual control fields, license files, manuals and
    # maintainer modes with the staging contract.
    # https://manpages.debian.org/trixie/dpkg/dpkg-deb.1.en.html#OPTIONS
    # https://www.debian.org/doc/debian-policy/ch-controlfields.html#installed-size
    # https://www.debian.org/doc/debian-policy/ch-docs.html#manual-pages
    def test_image_and_tracking_package(self) -> None:
        # Build and unpack a tiny fixture without registering it or running its hooks.
        with tempfile.TemporaryDirectory() as tmp:
            base: Path = Path(tmp)
            arch: str = ARCHES[native_arch()]
            abi: str = PLAN["abi"]
            image: str = f"linux-image-{abi}"
            root, meta = base / "root", base / "meta"
            (root / "boot").mkdir(parents=True)
            (root / "boot" / f"vmlinuz-{abi}").write_bytes(b"test fixture")
            package.tools(meta, "deb", abi)
            driver_fixture(root, abi, "deb")
            # Target depmod owns mutable indexes. Kbuild owns its module metadata.
            # https://docs.kernel.org/kbuild/kbuild.html#modules-builtin
            # https://manpages.debian.org/trixie/kmod/depmod.8.en.html#DESCRIPTION
            modules: Path = root / "usr/lib/modules" / abi
            modules.mkdir(parents=True)
            for suffix in (*package.DEPMOD_INDEXES, "order", "builtin", "builtin.modinfo"):
                (modules / f"modules.{suffix}").touch()
            package.debian(root, meta, base, PLAN, arch)
            self.assertEqual(
                {file.name for file in base.glob("*.deb")},
                set(package_files(PLAN, "deb", native_arch())),
            )
            # Inspect the actual control archive of every package. dpkg can keep unpacking
            # independent archives after the image's preinst has rejected the transaction.
            # https://manpages.debian.org/trixie/dpkg/dpkg-deb.1.en.html#OPTIONS
            # https://manpages.debian.org/trixie/dpkg/dpkg.1.en.html#abort
            guard: bytes = Path("packaging/preflight").read_bytes()
            for file in base.glob("*.deb"):
                name: str = file.name.split("_", 1)[0]
                data: Path = base / name
                subprocess.run(["dpkg-deb", "-x", file, data], check=True)
                if name == image:
                    self.assertEqual(
                        {p.name for p in (data / "usr/lib/modules" / abi).glob("modules.*")},
                        {"modules.order", "modules.builtin", "modules.builtin.modinfo"},
                    )
                scripts: Path = base / f"{name}.control"
                subprocess.run(["dpkg-deb", "-e", file, scripts], check=True)
                preinst: Path = scripts / "preinst"
                self.assertTrue(os.access(preinst, os.X_OK))
                self.assertTrue(preinst.read_bytes().startswith(guard))
                subprocess.run(["sh", "-n", preinst], check=True)
                doc: Path = data / f"usr/share/doc/{name}"
                copyright_text: bytes = (doc / "copyright").read_bytes()
                self.assertIn(licenses.PROJECT.read_bytes(), copyright_text)
                if name in (PACKAGE, NVIDIA_PACKAGE, AMDGPU_PACKAGE):
                    self.assertNotIn(b"fixture", copyright_text)
                elif name.startswith("linux-nvidia-"):
                    self.assertIn(b"NVIDIA fixture", copyright_text)
                    self.assertNotIn(b"Linux fixture", copyright_text)
                else:
                    for license_file in licenses.LINUX_FILES:
                        self.assertIn(license_file.encode(), copyright_text)
                    self.assertEqual(
                        b"Permission for AMD" in copyright_text, name.startswith("linux-amdgpu-")
                    )
                    self.assertEqual(
                        b"Permission for DRM" in copyright_text, name.startswith("linux-drm-")
                    )
                log: bytes = gzip.decompress((doc / "changelog.Debian.gz").read_bytes())
                self.assertIn(abi.encode(), log)
                self.assertIn(
                    f"{PACKAGE} ({PLAN['version']}-{PLAN['serial']}) stable;".encode(), log
                )
                fields: str = subprocess.check_output(["dpkg-deb", "-f", file], text=True)
                if name != PACKAGE:
                    self.assertIn(f"Source: {PACKAGE}\n", fields)
                size: int = 1 + sum(
                    1 if p.is_dir() else (p.stat().st_size + 1023) // 1024 for p in data.rglob("*")
                )
                self.assertIn(f"Installed-Size: {size}\n", fields)

            pkg: Path = next(base.glob(f"{PACKAGE}_*_{arch}.deb"))
            subprocess.run(["dpkg-deb", "-e", pkg, base / "meta-control"], check=True)
            self.assertEqual(
                (base / "meta-control/conffiles").read_text(), "/etc/kernel/postinst.d/kvmnet\n"
            )
            self.assertEqual(
                (base / "meta-control/triggers").read_text(), "interest-noawait kvmnet-select\n"
            )
            deps: str = subprocess.check_output(["dpkg-deb", "-f", pkg, "Depends"], text=True)
            self.assertIn(f"{image} (= {PLAN['version']}-{PLAN['serial']})", deps)
            self.assertNotIn("nvidia", deps)
            self.assertNotIn("amdgpu", deps)
            self.assertNotIn("linux-drm-", deps)
            tracker: Path = next(base.glob(f"{NVIDIA_PACKAGE}_*.deb"))
            driver: Path = next(base.glob(f"linux-nvidia-{abi}_*.deb"))
            version: str = f"{PLAN['version']}-{PLAN['serial']}"
            self.assertEqual(
                subprocess.check_output(["dpkg-deb", "-f", tracker, "Depends"], text=True).strip(),
                f"{PACKAGE} (= {version}), linux-nvidia-{abi} (= {version})",
            )
            self.assertIn(
                f"{image} (= {version})",
                subprocess.check_output(["dpkg-deb", "-f", driver, "Depends"], text=True),
            )
            subprocess.run(["dpkg-deb", "-x", driver, base / "optional"], check=True)
            self.assertTrue(
                (base / "optional/usr/lib/modules" / abi / "updates/nvidia/nvidia-uvm.ko").is_file()
            )
            amd: Path = next(base.glob(f"linux-amdgpu-{abi}_*.deb"))
            amd_meta: Path = next(base.glob(f"{AMDGPU_PACKAGE}_*.deb"))
            self.assertEqual(
                subprocess.check_output(["dpkg-deb", "-f", amd_meta, "Depends"], text=True).strip(),
                f"{PACKAGE} (= {version}), linux-amdgpu-{abi} (= {version})",
            )
            self.assertIn(
                f"{image} (= {version})",
                subprocess.check_output(["dpkg-deb", "-f", amd, "Depends"], text=True),
            )
            shared: Path = next(base.glob(f"linux-drm-{abi}_*.deb"))
            for file in (driver, amd):
                self.assertIn(
                    f"linux-drm-{abi} (= {version})",
                    subprocess.check_output(["dpkg-deb", "-f", file, "Depends"], text=True),
                )
            for file in (amd, amd_meta, shared):
                subprocess.run(["dpkg-deb", "-x", file, base / "amd"], check=True)
            self.assertTrue(
                (base / "amd/usr/lib/modules" / abi / "kernel/drivers/gpu/drm/drm.ko").is_file()
            )
            self.assertEqual((base / "amd/usr/share/kvmnet/amdgpu-abi").read_text().strip(), abi)
            self.assertTrue(
                (
                    base
                    / "amd/usr/lib/modules"
                    / abi
                    / "kernel/drivers/gpu/drm/amd/amdgpu/amdgpu.ko"
                ).is_file()
            )
            self.assertFalse(any((base / "amd").rglob("nvidia*.ko")))
            tree: Path = base / "unpacked"
            subprocess.run(["dpkg-deb", "-x", pkg, tree], check=True)
            self.assertEqual((tree / "usr/lib/kvmnet/abi").read_text().strip(), abi)
            self.assertTrue(os.access(tree / "usr/sbin/kvmnet", os.X_OK))
            self.assertTrue((tree / "usr/share/man/man8/kvmnet.8.gz").is_file())
            # Check the built binary separately. dpkg-gencontrol also sees the Debian changelog.
            # https://www.debian.org/doc/debian-policy/ch-docs.html#changelog-files-and-release-notes
            # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-removedetails
            self.assertEqual(
                {f.relative_to(tree).as_posix() for f in tree.rglob("*") if f.is_file()},
                boot_files("deb", abi) | {f"usr/share/doc/{PACKAGE}/changelog.Debian.gz"},
            )
            # Check both halves of the ordinary-file transition in the built tracker.
            # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-unpackphase
            for stage in ("preinst", "postrm"):
                script: Path = base / "meta-control" / stage
                self.assertTrue(os.access(script, os.X_OK))
                expected: bytes = (Path("packaging/deb") / stage).read_bytes()
                if stage == "preinst":
                    expected = guard + b"\n" + expected.removeprefix(b"#!/bin/sh\n")
                self.assertEqual(script.read_bytes(), expected)
            kernel: Path = next(base.glob(f"{image}_*_{arch}.deb"))
            # Image configuration needs linux-base even on systems without linux-run-hooks.
            # https://manpages.debian.org/trixie/linux-base/linux-update-symlinks.1.en.html#DESCRIPTION
            self.assertIn(
                "linux-base",
                subprocess.check_output(["dpkg-deb", "-f", kernel, "Depends"], text=True),
            )
            control: Path = base / "control"
            subprocess.run(["dpkg-deb", "-e", kernel, control], check=True)
            for stage in ("preinst", "postinst", "prerm", "postrm"):
                hook: Path = control / stage
                self.assertTrue(os.access(hook, os.X_OK))
                self.assertIn(abi, hook.read_text())
                subprocess.run(["sh", "-n", hook], check=True)


# Gate the native packaging tests on an explicit tools environment. The other unit tests require
# no container daemon.
# https://rpm.org/docs/6.1.x/man/rpmbuild.1#OPERATIONS
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkpkg.8.scd#L13-L34
@unittest.skipUnless(os.environ.get("KVMNET_TEST_NATIVE") == "1", "requires CI package tools")
class NativePackageTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp: str = self.enterContext(tempfile.TemporaryDirectory())
        for directory in ("setup", "packaging"):
            shutil.copytree(directory, Path(tmp) / directory)
        self.client: Path = Path("tests/apk-repository.sh").resolve()
        self.enterContext(chdir(tmp))
        self.root: Path = Path("root")
        (self.root / "boot").mkdir(parents=True)
        Path("work").mkdir()
        Path("out").mkdir()

    # Query the resulting RPM headers for unique file ownership, generated state, protected
    # configuration and license flags.
    # https://rpm.org/docs/latest/manual/spec.html#ghost
    # https://rpm.org/docs/latest/manual/spec.html#config
    # https://rpm.org/docs/latest/manual/spec.html#license-since-rpm--411
    def test_rpm_filenames(self) -> None:
        abi: str = kernel_abi(PLAN, "rpm")
        for name in ("vmlinuz", "config", "System.map"):
            (self.root / "boot" / f"{name}-{abi}").write_bytes(b"fixture")
        for name in (f"lib/modules/{abi}", f"share/licenses/kvmnet-image-{abi}"):
            directory: Path = self.root / "usr" / name
            directory.mkdir(parents=True)
            (directory / "fixture").touch()
        modules: Path = self.root / f"usr/lib/modules/{abi}"
        for entry in ("modules.dep", "modules.dep.bin", "modules.builtin", "modules.order"):
            (modules / entry).write_bytes(b"fixture")
        meta, dest = Path("meta"), Path("out")
        package.tools(meta, "rpm", abi)
        driver_fixture(self.root, abi, "rpm")
        package.rpm(self.root, meta, dest, PLAN, native_arch())
        self.assertEqual(
            {p.name for p in dest.iterdir()}, set(package_files(PLAN, "rpm", native_arch()))
        )
        # A failed pre stops a single RPM. Check the expanded script in every header,
        # including literal printf formats that go through the RPM macro processor.
        # https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#EXIT_STATUS
        # https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
        guard: str = Path("packaging/preflight").read_text().strip()
        for archive in dest.glob("*.rpm"):
            # Query the actual header. A misspelled --define silently leaves the host defaults.
            # https://github.com/rpm-software-management/rpm/blob/rpm-6.1.0-release/docs/man/rpmbuild-config.5.scd#L147-L161
            stamp: str = subprocess.check_output(
                ["rpm", "-qp", "--qf", "%{BUILDHOST} %{BUILDTIME}", archive], text=True
            )
            self.assertEqual(stamp, f"{PROJECT_NAME} {PLAN['serial']}", archive.name)
            pre: str = subprocess.check_output(
                ["rpm", "-qp", "--qf", "%{PREIN}", archive], text=True
            )
            self.assertTrue(pre.startswith(guard), archive.name)
            subprocess.run(["sh", "-n"], input=pre, text=True, check=True)
        image: Path = next(dest.glob("kvmnet-image-*.rpm"))
        driver: Path = next(dest.glob("kvmnet-nvidia-*.rpm"))
        amd: Path = next(dest.glob("kvmnet-amdgpu-*.rpm"))
        tracker: Path = next(dest.glob(f"{AMDGPU_PACKAGE}-*.rpm"))
        shared: Path = next(dest.glob("kvmnet-drm-*.rpm"))
        policy: Path = next(dest.glob(f"{PACKAGE}-{PLAN['version']}-*.rpm"))
        flags: str = subprocess.check_output(
            ["rpm", "-qp", "--qf", "[%{FILEFLAGS:fflags} %{FILENAMES}\\n]", image], text=True
        )
        # Verify the scriptlet phases and dependency in the built header. The native
        # plugins own boot entry creation and removal, including the optional Type 1 flag.
        # https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
        # https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#Transaction_scripts
        # https://man7.org/linux/man-pages/man8/kernel-install.8.html#OPTIONS
        post, preun = subprocess.check_output(
            ["rpm", "-qp", "--qf", "%{POSTTRANS}\n---\n%{PREUN}", image], text=True
        ).split("\n---\n")
        self.assertIn(f'kernel-install add {abi} "$source"', post)
        self.assertIn(f"set -- remove {abi}", preun)
        self.assertIn("--entry-type type1", preun)
        self.assertNotIn("grubby --add-kernel", post)
        self.assertNotIn("grubby --remove-kernel", preun)
        self.assertIn(
            "/usr/bin/kernel-install", subprocess.check_output(["rpm", "-qpR", image], text=True)
        )
        # Allow the distribution's preun plugins to remove the boot payload before
        # RPM erases the files. Only the pending marker and generated outputs are ghosts.
        # https://rpm.org/docs/latest/manual/spec.html#missingok-since-rpm--414-in-standalone-form
        # https://rpm.org/docs/latest/manual/spec.html#ghost
        for name in ("vmlinuz", "config", "System.map"):
            self.assertIn(f"m /boot/{name}-{abi}\n", flags)
        # Ghosts without a buildroot file otherwise verify against mode 0000.
        # Query all their recorded modes, including indexes absent from this fixture.
        # https://rpm.org/docs/latest/manual/spec.html#attrmode-user-group-filedirectory
        # https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
        modes: str = subprocess.check_output(
            ["rpm", "-qp", "--qf", "[%{FILEMODES:perms} %{FILENAMES}\\n]", image], text=True
        )
        self.assertIn(f"g /boot/initramfs-{abi}.img\n", flags)
        self.assertIn(f"g /var/lib/rpm-state/kvmnet-{abi}\n", flags)
        for entry in ("modules.dep", "modules.dep.bin", "modules.weakdep"):
            self.assertIn(f"g /usr/lib/modules/{abi}/{entry}\n", flags)
        for line in flags.splitlines():
            if line.startswith("g "):
                path = line[2:]
                expected = "-rw-------" if path.startswith("/boot/") else "-rw-r--r--"
                self.assertIn(f"{expected} {path}\n", modes)
        for entry in ("modules.builtin", "modules.order"):
            self.assertIn(f"\n /usr/lib/modules/{abi}/{entry}\n", flags)
        for payload in dest.glob("*.rpm"):
            license_files: str = subprocess.check_output(
                ["rpm", "-qp", "--licensefiles", payload], text=True
            )
            expression: str = subprocess.check_output(
                ["rpm", "-qp", "--qf", "%{LICENSE}", payload], text=True
            )
            self.assertIn("/MIT\n", license_files)
            if payload in (image, shared, driver, amd):
                self.assertIn("/copyright\n", license_files)
                self.assertIn("GPL-2.0-only", expression)
                self.assertIn("MIT", expression)
                self.assertEqual("BSD-3-Clause" in expression, payload == driver)
            else:
                self.assertEqual(expression, "MIT")
                self.assertNotIn("/copyright", license_files)
        listing: dict[Path, list[str]] = {
            file: subprocess.check_output(["rpm", "-qpl", file], text=True).splitlines()
            for file in dest.glob("*.rpm")
        }
        # rpm -qpl includes explicitly owned directories as well as files. Account for every
        # entry, including the directory shared by the optional GPU tracking packages.
        # https://rpm.org/docs/latest/manual/spec.html#dir
        # https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
        self.assertEqual(
            {name.removeprefix("/") for name in listing[policy]},
            boot_files("rpm", abi)
            | {"usr/share/kvmnet", "usr/lib/kvmnet", f"usr/share/licenses/{PACKAGE}"},
        )
        for owned_dir, owner in (
            ("/usr/share/kvmnet", policy),
            ("/usr/share/man/man8/kvmnet.8.gz", policy),
            (f"/usr/lib/modules/{abi}/kernel/drivers/gpu/drm", shared),
        ):
            self.assertEqual(
                [file for file, paths in listing.items() if owned_dir in paths], [owner]
            )
        for file in (driver, amd):
            self.assertIn(
                f"kvmnet-drm-{abi} =", subprocess.check_output(["rpm", "-qpR", file], text=True)
            )
            self.assertNotIn("/drm.ko", subprocess.check_output(["rpm", "-qpl", file], text=True))
        self.assertIn("/drm.ko", subprocess.check_output(["rpm", "-qpl", shared], text=True))
        self.assertNotIn("/gpu/drm", subprocess.check_output(["rpm", "-qpl", image], text=True))
        self.assertIn("amdgpu.ko", subprocess.check_output(["rpm", "-qpl", amd], text=True))
        self.assertIn(
            f"kvmnet-image-{abi} =", subprocess.check_output(["rpm", "-qpR", amd], text=True)
        )
        self.assertIn(
            f"kvmnet-amdgpu-{abi} =", subprocess.check_output(["rpm", "-qpR", tracker], text=True)
        )
        self.assertNotIn("/updates", subprocess.check_output(["rpm", "-qpl", image], text=True))
        self.assertIn("nvidia-uvm.ko", subprocess.check_output(["rpm", "-qpl", driver], text=True))
        self.assertIn(
            f"kvmnet-image-{abi} =", subprocess.check_output(["rpm", "-qpR", driver], text=True)
        )

    # Produce a small signed repository and use both Alpine client versions to check origin,
    # architecture and payload.
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-repositories.5.scd#L41-L50
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-verify.8.scd#L9-L21
    def test_signed_apk_repositories(self) -> None:
        # Follow the unsigned build -> isolated signer -> fresh client path with tiny packages.
        abi: str = kernel_abi(PLAN, "apk")
        kernel_fixture(self.root, abi, "apk")
        package.tools(self.root, "apk", abi)
        for arch in ARCHES:
            (self.root / "boot/vmlinuz-kvmnet").write_text(arch)
            dest: Path = Path("out") / arch
            dest.mkdir()
            package.alpine(self.root, dest, PLAN, arch)
            self.assertEqual(
                {p.name for p in dest.iterdir()}, set(package_files(PLAN, "apk", arch))
            )
            shutil.copytree(dest, repository.SITE / "apk" / arch, copy_function=shutil.copyfile)

        ec: Path = Path("work/test.ec")
        public: Path = repository.SITE / "keys/kvmnet.ec.pub"
        public.parent.mkdir()
        subprocess.run(
            [
                "openssl",
                "genpkey",
                "-algorithm",
                "EC",
                "-pkeyopt",
                "ec_paramgen_curve:P-384",
                "-out",
                ec,
            ],
            check=True,
        )
        subprocess.run(["openssl", "pkey", "-in", ec, "-pubout", "-out", public], check=True)
        repository.apk(ec)
        shutil.copyfile(licenses.PROJECT, repository.SITE / "LICENSE")
        subprocess.run(["sh", self.client, abi], check=True)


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
        self.enterContext(patch("ci.source.NVIDIA_SHA256", digest(source / NVIDIA_SOURCE)))
        for file in ("linux-7.3.10.tar.xz", "linux-7.3.10.tar.sign", "bbr.patch"):
            (source / file).touch()
        repository.SITE.mkdir()
        repository.ASSETS.mkdir()
        for fmt in FORMATS:
            for arch in build.ARCH:
                root: Path = Path("out") / f"{fmt}-{arch}"
                root.mkdir()
                abi: str = kernel_abi(PLAN, fmt)
                config: str = generated_config(arch, fmt)
                (root / "boot.log").write_bytes(boot_log(abi).encode())
                if fmt != "apk":
                    (root / "boot-amdgpu.log").write_text(f"KVMNET-KFD {abi}\n")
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
                    repository.collect()

    def test_signer_binds_every_build_to_the_prepared_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            Path("out/source/bbr.patch").write_bytes(b"unexpected")
            with self.assertRaisesRegex(ValueError, "prepared inputs"):
                repository.collect()
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            path: Path = Path("out/apk-aarch64/result.json")
            result: BuildResult = json.loads(path.read_text())
            result["source_sha256"]["bbr.patch"] = "0" * 64
            path.write_text(json.dumps(result))
            with self.assertRaisesRegex(ValueError, "inconsistent artifact"):
                repository.collect()

    # Reject unknown driver sources, impossible payload measurements and KFD logs from another
    # boot or kernel.
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L16-L21
    # https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdkfd/Kconfig#L6-L13
    def test_signer_checks_compute_source_and_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            (Path("out/source") / NVIDIA_SOURCE).write_bytes(b"unexpected")
            with self.assertRaisesRegex(ValueError, "NVIDIA source"):
                repository.collect()
        for fmt in FORMATS:
            with self.subTest(fmt=fmt), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                path: Path = Path("out") / f"{fmt}-aarch64/result.json"
                data: dict[str, object] = json.loads(path.read_text())
                data["nvidia"] = {"version": "wrong"}
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, "NVIDIA|GPU"):
                    repository.collect()

    def test_signer_checks_amdgpu_payload(self) -> None:
        for fmt in FORMATS:
            with self.subTest(fmt=fmt), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                path: Path = Path("out") / f"{fmt}-x86_64/result.json"
                data: dict[str, object] = json.loads(path.read_text())
                data["amdgpu"] = {"module_count": 1, "payload_bytes": 0}
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, "GPU"):
                    repository.collect()

    def test_signer_requires_a_clean_kfd_boot_for_the_exact_kernel(self) -> None:
        for log in (None, "KVMNET-KFD old\n", f"Oops: test\nKVMNET-KFD {PLAN['abi']}\n"):
            with self.subTest(log=log), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                path: Path = Path("out/deb-aarch64/boot-amdgpu.log")
                if log is None:
                    path.unlink()
                    with self.assertRaises(FileNotFoundError):
                        repository.collect()
                else:
                    path.write_text(log)
                    with self.assertRaisesRegex(ValueError, "Guest boot"):
                        repository.collect()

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
                    repository.collect()

    def test_full_matrix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            result: RepositoryManifest = repository.collect()
            self.assertEqual(len(result["builds"]), 6)
            self.assertEqual(digest(repository.ASSETS / NVIDIA_PATCH.name), digest(NVIDIA_PATCH))
            for item in result["builds"]:
                label: str = f"{item['format']}-{item['arch']}"
                directory: Path = Path("out") / label
                self.assertEqual(
                    item["modules_sha256"], digest(repository.ASSETS / f"{label}-modules.txt")
                )
                self.assertEqual(
                    item["unsigned_sha256"],
                    {p.name: digest(p) for p in directory.glob(f"*.{item['format']}")},
                )
            # APT authenticates its indexes. The common signed checksums cover offline DEBs.
            # https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
            # https://www.debian.org/CD/verify
            repository.package_assets(result)
            self.assertFalse(list(repository.ASSETS.glob("*.deb.asc")))
            for fmt in FORMATS:
                files: list[Path] = list(repository.ASSETS.glob(f"*.{fmt}"))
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
            apk: list[Path] = list(repository.ASSETS.glob("*.apk"))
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
                    repository.collect()

    def test_signer_rechecks_compiler_and_memory_against_artifacts(self) -> None:
        for field in ("toolchain", "boot_memory_kib"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                result: Path = Path("out/deb-x86_64/result.json")
                data: dict[str, object] = json.loads(result.read_text())
                data[field] = {}
                result.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, "artifact"):
                    repository.collect()

    def test_signer_rejects_same_version_from_another_llvm_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            config: Path = Path("out/deb-x86_64/kernel.config")
            config.write_text(config.read_text().replace(LLVM_PIN["commit"], "f" * 40))
            with self.assertRaisesRegex(ValueError, "Clang revision"):
                repository.collect()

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
                repository.collect()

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
            repository.collect()
            self.assertFalse(list(repository.ASSETS.glob("*.log")))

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
                    repository.collect()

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
                    repository.collect()
                else:
                    with self.assertRaisesRegex(ValueError, "artifact"):
                        repository.collect()

    def test_signer_checks_alpine_code_size_comparison(self) -> None:
        for arch in build.ARCH:
            with self.subTest(arch=arch), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                self.create_fixture()
                path: Path = Path(f"out/apk-{arch}/result.json")
                report: BuildResult = json.loads(path.read_text())
                report["network_text_bytes"]["delta"] = 0
                path.write_text(json.dumps(report))
                with self.assertRaisesRegex(ValueError, "size comparison"):
                    repository.collect()

    # Substitute packages and mix jobs after staging. A missing or different artifact must stop
    # the signer before private key import.
    # https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idneeds
    def test_package_replaced_after_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            next(Path("out/rpm-x86_64").glob("*.rpm")).write_bytes(b"wrong payload")
            with self.assertRaisesRegex(ValueError, "artifact"):
                repository.collect()

    def test_manifest_bound_to_original_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.create_fixture()
            with patch.dict(os.environ, EXPECTED_PLAN=json.dumps(dict(PLAN, commit="other"))):
                with self.assertRaisesRegex(ValueError, "original release plan"):
                    repository.collect()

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
                    repository.collect()
