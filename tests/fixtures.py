"""Small, deterministic manifests shared by source, packaging and signing tests."""

import hashlib
from pathlib import Path
from typing import Final

from ci import build, licenses
from ci.models import BBR, LLVM, Arch, BuildPlan, BuildResult, PackageFormat, SourceManifest
from ci.naming import FORMATS, NVIDIA_VERSION, kernel_abi
from ci.plan import plan
from ci.source import NVIDIA_COMMIT, SIGNERS
from ci.validation import check_config

BBR3: Final[BBR] = {"name": "bbr3", "file": "tcp_bbr3.c"}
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


# Read fragments before packaging tests switch into a disposable directory.
CONFIGS: Final[dict[tuple[Arch, PackageFormat], str]] = {
    (arch, fmt): build.config_inputs(arch, fmt) for arch in build.ARCH for fmt in FORMATS
}
MEMORY: Final[dict[str, int]] = {
    "MemTotal": 174080,
    "MemAvailable": 131072,
    "Slab": 5600,
    "KernelStack": 832,
}


def generated_config(arch: Arch, fmt: PackageFormat, name: str = "bbr3") -> str:
    version: int = 230108
    # Selected by Kconfig dependencies, not configurable in fragments.
    selected: list[str] = [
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
        CONFIGS[arch, fmt]
        + implicit
        + f"CONFIG_TCP_CONG_{name.upper()}=y\nCONFIG_DEFAULT_{name.upper()}=y\n"
        + f'CONFIG_DEFAULT_TCP_CONG="{name}"\nCONFIG_DEFAULT_NET_SCH="fq"\n'
        f'CONFIG_CC_VERSION_TEXT="ClangBuiltLinux clang version 23.1.8 (llvm {LLVM_PIN["commit"]})"\n'
        "CONFIG_CC_IS_CLANG=y\nCONFIG_LD_IS_LLD=y\n"
        f"CONFIG_CLANG_VERSION={version}\nCONFIG_LLD_VERSION={version}\n"
    )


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


def build_result(arch: Arch, fmt: PackageFormat) -> BuildResult:
    config: str = generated_config(arch, fmt)
    result: BuildResult = {
        "arch": arch,
        "format": fmt,
        "identity": PLAN["identity"],
        "abi": kernel_abi(PLAN, fmt),
        "source_sha256": SOURCE["source_sha256"],
        "unsigned_sha256": {},
        "toolchain": check_config(config, arch, fmt, BBR3, LLVM_PIN),
        "boot_memory_kib": MEMORY,
        "ram_mib": 192 if fmt == "apk" else 512,
        "sections_bytes": {},
        "payload_bytes": 0,
        "image_bytes": 0,
    }
    if fmt != "apk":
        result["nvidia"] = {"version": NVIDIA_VERSION, "commit": NVIDIA_COMMIT, "payload_bytes": 14}
        result["amdgpu"] = {"module_count": 2, "payload_bytes": 14, "shared_drm_bytes": 7}
    return result
