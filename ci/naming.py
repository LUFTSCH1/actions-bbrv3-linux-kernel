"""Names shared by the planner, native package builders and signing job."""

import os
import platform
import re
from typing import Final

from ci.models import Arch, PackageFormat, Plan

BRAND: Final[str] = "luft-cloud-bbrv3"
PACKAGE: Final[str] = f"linux-{BRAND}"
NVIDIA_VERSION: Final[str] = "620.85.02"
NVIDIA_PACKAGE: Final[str] = f"{PACKAGE}-nvidia-{NVIDIA_VERSION}"
AMDGPU_PACKAGE: Final[str] = f"{PACKAGE}-amdgpu"
FORMATS: Final[tuple[PackageFormat, ...]] = ("deb", "rpm", "apk")
ARCHES: Final[dict[Arch, str]] = {"x86_64": "amd64", "aarch64": "arm64"}
GIT_OID: Final[re.Pattern[str]] = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
TAG: Final[re.Pattern[str]] = re.compile(
    rf"v([0-9]+\.[0-9]+\.[0-9]+)-([0-9]+)-{BRAND}-([0-9a-f]{{12}})"
)


def homepage() -> str:
    repository: str = os.environ.get("GITHUB_REPOSITORY", "LUFTSCH1/actions-bbrv3-linux-kernel")
    return f"https://github.com/{repository}"


def native_arch() -> Arch:
    arch: str = platform.machine()
    for supported in ARCHES:
        if arch == supported:
            return supported
    raise ValueError(f"Unsupported build architecture: {arch}")


def release_id(version: str, serial: int, identity: str) -> str:
    abi: str = f"{version}-{serial}-{BRAND}-{identity[:12]}"
    if not TAG.fullmatch("v" + abi) or len(abi + "-kvmnet") > 64:
        raise ValueError(f"Invalid kernel release: {abi}")
    return abi


def kernel_abi(plan: Plan, fmt: PackageFormat) -> str:
    # Preserve the Alpine flavour suffix in uname -r.
    return plan["abi"] + ("-kvmnet" if fmt == "apk" else "")


def package_version(plan: Plan, fmt: PackageFormat) -> str:
    # Keep hashes out of version ordering. RPM and Debian use a separate revision.
    version, serial = plan["version"], plan["serial"]
    if fmt == "apk":
        return f"{version}.{serial}-r0"
    return f"{version}-{serial}"


def package_files(plan: Plan, fmt: PackageFormat, arch: Arch) -> dict[str, str]:
    """Map native filenames to unambiguous, signed Release attachment names."""
    abi: str = plan["abi"]
    version: str = package_version(plan, fmt)
    deb_arch: str = ARCHES[arch]
    if fmt == "deb":
        return {
            f"linux-image-{abi}_{version}_{deb_arch}.deb": f"linux-image-{deb_arch}-{abi}.deb",
            f"linux-drm-{abi}_{version}_{deb_arch}.deb": f"linux-drm-{deb_arch}-{abi}.deb",
            f"{PACKAGE}_{version}_{deb_arch}.deb": f"linux-meta-{deb_arch}-{abi}.deb",
            f"linux-nvidia-{abi}_{version}_{deb_arch}.deb": f"linux-nvidia-{deb_arch}-{abi}.deb",
            f"{NVIDIA_PACKAGE}_{version}_{deb_arch}.deb": f"linux-nvidia-meta-{deb_arch}-{abi}.deb",
            f"linux-amdgpu-{abi}_{version}_{deb_arch}.deb": f"linux-amdgpu-{deb_arch}-{abi}.deb",
            f"{AMDGPU_PACKAGE}_{version}_{deb_arch}.deb": f"linux-amdgpu-meta-{deb_arch}-{abi}.deb",
        }
    if fmt == "rpm":
        return {
            f"kvmnet-image-{abi}-{version}.{arch}.rpm": f"linux-image-{arch}-{abi}.rpm",
            f"kvmnet-drm-{abi}-{version}.{arch}.rpm": f"linux-drm-{arch}-{abi}.rpm",
            f"{PACKAGE}-{version}.{arch}.rpm": f"linux-meta-{arch}-{abi}.rpm",
            f"kvmnet-nvidia-{abi}-{version}.{arch}.rpm": f"linux-nvidia-{arch}-{abi}.rpm",
            f"{NVIDIA_PACKAGE}-{version}.{arch}.rpm": f"linux-nvidia-meta-{arch}-{abi}.rpm",
            f"kvmnet-amdgpu-{abi}-{version}.{arch}.rpm": f"linux-amdgpu-{arch}-{abi}.rpm",
            f"{AMDGPU_PACKAGE}-{version}.{arch}.rpm": f"linux-amdgpu-meta-{arch}-{abi}.rpm",
        }
    if fmt == "apk":
        return {f"{PACKAGE}-{version}.apk": f"linux-image-{arch}-{abi}.apk"}
    raise ValueError(f"Unsupported package format: {fmt}")
