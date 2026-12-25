"""Small, deterministic manifests shared by source, packaging and signing tests."""

import hashlib
from pathlib import Path
from typing import Final

from ci.core.models import BBR, LLVM, Arch, BuildPlan, BuildResult, PackageFormat, SourceManifest
from ci.core.naming import NVIDIA_VERSION, PROJECT_NAME, build_user, kernel_abi
from ci.kernel.kconfig import config_inputs
from ci.kernel.validation import BOOT_RAM_MIB, check_config
from ci.upstream import licenses
from ci.upstream.archives import NVIDIA_COMMIT, SIGNERS
from ci.upstream.planning import plan

# Keep a synthetic release plan and source evidence with the expected normalized Linux
# registration. No fixture should query a live release endpoint.
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L75
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L2204-L2210
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idoutputs
BBR3: Final[BBR] = {"name": "bbr", "file": "tcp_bbr.c"}
PLAN: Final[BuildPlan] = {
    **plan("7.3.10", {"v3": "0" * 40}, "recipe", None, 1797700000),
    "commit": "d" * 64,
    "object_format": "sha256",
    "llvm": {
        "ubuntu": "26.04",
        "version": "23.1.8",
        "commit": "e" * 40,
        "sha256": {"x86_64": "a" * 64, "aarch64": "b" * 64},
    },
}
SOURCE: Final[SourceManifest] = {
    **PLAN,
    "bbr": BBR3,
    "google_tip": PLAN["google"]["v3"],
    "google_base": "1" * 40,
    "linux_signer": next(iter(SIGNERS)),
    "port": None,
    "source_sha256": dict.fromkeys(
        ("linux-7.3.10.tar.xz", "linux-7.3.10.tar.sign", "bbr.patch"),
        hashlib.sha256(b"").hexdigest(),
    ),
}
LLVM_PIN: Final[LLVM] = PLAN["llvm"]


# Keep the same KiB units across all guest profiles.
# https://man7.org/linux/man-pages/man5/proc_meminfo.5.html#DESCRIPTION
MEMORY: Final[dict[str, int]] = {
    "MemTotal": 174080,
    "MemAvailable": 131072,
    "Slab": 5600,
    "KernelStack": 832,
}


# Model generated Kconfig output, including the observed tool banners. Allow the tests to replace
# individual values without invoking Kbuild.
# https://github.com/torvalds/linux/blob/v7.4/scripts/cc-version.sh#L20-L31
# https://docs.kernel.org/kbuild/kbuild.html#kbuild-build-timestamp
def generated_config(arch: Arch, fmt: PackageFormat, name: str = "bbr") -> str:
    version: int = 230108
    # Selected by Kconfig dependencies, not configurable in fragments.
    selected: list[str] = [
        # Each architecture selects its own identity even in a minimal configuration.
        # https://github.com/torvalds/linux/blob/v7.4/arch/x86/Kconfig#L23-L27
        # https://github.com/torvalds/linux/blob/v7.4/arch/arm64/Kconfig#L2-L7
        "X86_64" if arch == "x86_64" else "ARM64",
        "SECCOMP_FILTER",
        "BPF_EVENTS",
        "XPS",
        "INET_TCP_DIAG",
        "NFT_REJECT_INET",
    ]
    if arch == "x86_64":
        selected.extend(["PARAVIRT_CLOCK", "RANDOMIZE_BASE"])
    elif fmt != "apk":
        selected.append("KEXEC_IMAGE_VERIFY_SIG")
    if fmt != "apk":
        selected.extend(
            [
                "MODULE_SIG",
                "DMA_SHARED_BUFFER",
                "HMM_MIRROR",
                "DEVICE_MIGRATION",
                "DRM_AMDGPU_USERPTR",
            ]
        )
    for algo in ("AES", "GF128HASH", "SHA256", "SHA512", "CHACHA", "POLY1305"):
        selected.append(f"CRYPTO_LIB_{algo}_ARCH")
    implicit: str = "".join(f"CONFIG_{symbol}=y\n" for symbol in selected)
    return (
        config_inputs(arch, fmt)
        + implicit
        + "CONFIG_HZ=250\n"
        + f"CONFIG_TCP_CONG_{name.upper()}=y\nCONFIG_DEFAULT_{name.upper()}=y\n"
        + f'CONFIG_DEFAULT_TCP_CONG="{name}"\nCONFIG_DEFAULT_NET_SCH="fq"\n'
        f'CONFIG_CC_VERSION_TEXT="ClangBuiltLinux clang version 23.1.8 (llvm {LLVM_PIN["commit"]})"\n'
        "CONFIG_CC_IS_CLANG=y\nCONFIG_LD_IS_LLD=y\n"
        f"CONFIG_CLANG_VERSION={version}\nCONFIG_LLD_VERSION={version}\n"
    )


# Create only the boot files and module hierarchy the packager consumes. The fixture tests layout
# and has no executable kernel.
# https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L15-L29
def kernel_fixture(root: Path, abi: str, fmt: PackageFormat) -> None:
    tree: Path = root.parent / "linux"
    for name in ("COPYING", *licenses.LINUX_FILES):
        path: Path = tree / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(f"Linux fixture {name}\n")
    if fmt != "apk":
        drm: Path = tree / "drivers/gpu/drm"
        (drm / "amd").mkdir(parents=True)
        (drm / "drm_drv.c").write_text("/* Copyright DRM. Permission for DRM. */")
        (drm / "amd/gpu.c").write_text("/* Copyright AMD. Permission for AMD. */")
    licenses.kernel_notices(tree, root, fmt, abi)


# Stage disjoint optional module trees with one shared DRM object to test package ownership and
# dependency boundaries.
# https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdgpu/Kconfig#L3-L37
# https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/Kconfig#L8-L15
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L16-L21
def driver_fixture(root: Path, abi: str, fmt: PackageFormat) -> None:
    modules: Path = root.parent / "nvidia/lib/modules" / abi / "updates/nvidia"
    modules.mkdir(parents=True)
    for name in ("nvidia", "nvidia-uvm"):
        (modules / f"{name}.ko").write_bytes(b"fixture")
    (root.parent / "nvidia/COPYING").write_text("NVIDIA fixture")
    drm: Path = root.parent / "amdgpu/lib/modules" / abi / "kernel/drivers/gpu/drm"
    (drm / "amd/amdgpu").mkdir(parents=True)
    (drm / "amd/amdgpu/amdgpu.ko").write_bytes(b"fixture")
    (drm / "drm.ko").write_bytes(b"fixture")
    kernel_fixture(root, abi, fmt)


# Generate a matching result record per matrix cell so each negative test can isolate one
# inconsistent artifact.
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idstrategymatrix
def build_result(arch: Arch, fmt: PackageFormat) -> BuildResult:
    config: str = generated_config(arch, fmt)
    result: BuildResult = {
        "arch": arch,
        "format": fmt,
        "identity": PLAN["identity"],
        "abi": kernel_abi(PLAN, fmt),
        "source_sha256": SOURCE["source_sha256"],
        "unsigned_sha256": {},
        "modules_sha256": hashlib.sha256(b"image\tkernel/test.ko\n").hexdigest(),
        "toolchain": check_config(config, arch, fmt, BBR3, LLVM_PIN),
        "boot_memory_kib": MEMORY,
        "ram_mib": BOOT_RAM_MIB[fmt],
        "sections_bytes": {".text": 128, ".rodata": 16, ".BTF": 64, ".data": 32, ".bss": 8},
        "payload_bytes": 512,
        "image_bytes": 256,
    }
    if fmt != "apk":
        result["nvidia"] = {"version": NVIDIA_VERSION, "commit": NVIDIA_COMMIT, "payload_bytes": 14}
        result["amdgpu"] = {"module_count": 2, "payload_bytes": 14, "shared_drm_bytes": 7}
    return result


# Model the CRLF serial stream, /proc/version and memory sample that reach the signer.
# https://github.com/torvalds/linux/blob/v7.4/init/version.c#L36-L39
# https://docs.kernel.org/admin-guide/serial-console.html#linux-serial-console
# https://man7.org/linux/man-pages/man5/proc_meminfo.5.html#DESCRIPTION
def guest_version(abi: str) -> str:
    return f"KVMNET-VERSION Linux version {abi} ({build_user()}@{PROJECT_NAME}) (Clang, LLD) #1\r\n"


def boot_log(abi: str) -> str:
    return (
        guest_version(abi)
        + "".join(f"{key}:    {value} kB\r\n" for key, value in MEMORY.items())
        + f"KVMNET-OK {abi} bbr\r\n"
    )
