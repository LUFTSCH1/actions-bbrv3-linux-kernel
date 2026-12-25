"""Names shared by the planner, native package builders and signing job."""

import os
import platform
import re
from typing import Final

from ci.models import Arch, PackageFormat, Plan

# Keep the archive origin stable across forks. APT requires confirmation of Release identity
# changes. Only the package homepage follows the checkout that produced the build.
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#INFORMATION_CHANGES
PROJECT_NAME: Final[str] = "linux-kernel-bbrv3-server"
# Use the same lowercase name for the tracker, the APK and the kernel release marker. Encode the
# NVIDIA release in its tracker so a kernel upgrade cannot silently switch user-space driver series.
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#package
# https://rpm.org/docs/latest/manual/spec.html#name
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L16-L21
PACKAGE: Final[str] = "luft-linux-bbrv3-server"
NVIDIA_VERSION: Final[str] = "620.85.02"
NVIDIA_PACKAGE: Final[str] = f"{PACKAGE}-nvidia-{NVIDIA_VERSION}"
AMDGPU_PACKAGE: Final[str] = f"{PACKAGE}-amdgpu"
FORMATS: Final[tuple[PackageFormat, ...]] = ("deb", "rpm", "apk")
# Translate Linux machine names to Debian architecture names at the package boundary. Keep the
# native names for RPM and APK.
# https://docs.python.org/3.11/library/platform.html#platform.machine
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#architecture
ARCHES: Final[dict[Arch, str]] = {"x86_64": "amd64", "aarch64": "arm64"}
# Accept full hexadecimal object IDs from either supported Git repository format. The project tag
# suffix is only an abbreviated build identity.
# https://git-scm.com/docs/git-init.html#Documentation/git-init.txt---object-formatformat
GIT_OID: Final[re.Pattern[str]] = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
TAG: Final[re.Pattern[str]] = re.compile(
    rf"v([0-9]+\.[0-9]+\.[0-9]+)-([0-9]+)-{PACKAGE}-([0-9a-f]{{12}})"
)


# Use the repository owner, never the runner login or the user who triggered this run. The
# local default also supplies the Debian contact. Restrict this token before mkcompile_h and
# NVIDIA interpolate it into C literals and shell recipes without escaping it.
# https://docs.github.com/en/actions/reference/workflows-and-actions/variables#default-environment-variables
# https://github.com/torvalds/linux/blob/v7.4/scripts/mkcompile_h#L8-L27
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/utils.mk#L558-L569
def build_user() -> str:
    owner: str = os.environ.get("GITHUB_REPOSITORY_OWNER", "local-build")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", owner):
        raise ValueError("Invalid repository owner for build metadata")
    return owner


# Use the repository that ran the build as the package homepage, including on forks.
# https://docs.github.com/en/actions/reference/workflows-and-actions/variables#default-environment-variables
def homepage() -> str:
    repository: str = os.environ.get("GITHUB_REPOSITORY", f"LUFTSCH1/{PROJECT_NAME}")
    return f"https://github.com/{repository}"


# Match the native runner machine against the supported set before translating to distribution
# architecture labels.
# https://docs.python.org/3.11/library/platform.html#platform.machine
def native_arch() -> Arch:
    arch: str = platform.machine()
    for supported in ARCHES:
        if arch == supported:
            return supported
    raise ValueError(f"Unsupported build architecture: {arch}")


# Kbuild caps KERNELRELEASE at 64 bytes. Reserve space for Alpine's stable suffix even when
# planning a DEB or RPM job. The tag grammar restricts the ABI to ASCII.
# https://github.com/torvalds/linux/blob/v7.4/Makefile#L1450-L1457
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L15-L22
def release_id(version: str, serial: int, identity: str) -> str:
    abi: str = f"{version}-{serial}-{PACKAGE}-{identity[:12]}"
    if not TAG.fullmatch("v" + abi) or len(abi + "-kvmnet") > 64:
        raise ValueError(f"Invalid kernel release: {abi}")
    return abi


# Append the Alpine flavour in uname -r while retaining the same release identity for all formats.
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L15-L25
def kernel_abi(plan: Plan, fmt: PackageFormat) -> str:
    # Preserve the Alpine flavour suffix in uname -r.
    return plan["abi"] + ("-kvmnet" if fmt == "apk" else "")


# DEB and RPM advance the release component. APK needs a numeric version component before its
# packaging revision for each newly built kernel.
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#version
# https://rpm.org/docs/latest/manual/spec.html#release
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/version.c#L164-L209
def package_version(plan: Plan, fmt: PackageFormat) -> str:
    # Keep hashes out of version ordering. RPM and Debian use a separate revision.
    version, serial = plan["version"], plan["serial"]
    if fmt == "apk":
        return f"{version}.{serial}-r0"
    return f"{version}-{serial}"


# Share each role's public filename with the offline download table. APK packages for the
# two architectures have identical native filenames, but GitHub assets must have unique names.
# https://docs.github.com/en/rest/releases/assets#upload-a-release-asset
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#architecture
def download_name(plan: Plan, fmt: PackageFormat, arch: Arch, role: str) -> str:
    machine: str = ARCHES[arch] if fmt == "deb" else arch
    return f"linux-{role}-{machine}-{plan['abi']}.{fmt}"


# Use an explicit filename set for artifact checks. Versioned images coexist on DEB and RPM while
# Alpine upgrades one fixed package in place.
# https://manpages.debian.org/trixie/dpkg/dpkg-deb.1.en.html#OPTIONS
# https://rpm.org/docs/latest/manual/spec.html#files-section
def package_files(plan: Plan, fmt: PackageFormat, arch: Arch) -> dict[str, str]:
    """Map native filenames to unambiguous, signed Release attachment names."""
    abi: str = plan["abi"]
    version: str = package_version(plan, fmt)
    deb_arch: str = ARCHES[arch]
    if fmt == "deb":
        return {
            f"linux-image-{abi}_{version}_{deb_arch}.deb": download_name(plan, fmt, arch, "image"),
            f"linux-drm-{abi}_{version}_{deb_arch}.deb": download_name(plan, fmt, arch, "drm"),
            f"{PACKAGE}_{version}_{deb_arch}.deb": download_name(plan, fmt, arch, "meta"),
            f"linux-nvidia-{abi}_{version}_{deb_arch}.deb": download_name(
                plan, fmt, arch, "nvidia"
            ),
            f"{NVIDIA_PACKAGE}_{version}_{deb_arch}.deb": download_name(
                plan, fmt, arch, "nvidia-meta"
            ),
            f"linux-amdgpu-{abi}_{version}_{deb_arch}.deb": download_name(
                plan, fmt, arch, "amdgpu"
            ),
            f"{AMDGPU_PACKAGE}_{version}_{deb_arch}.deb": download_name(
                plan, fmt, arch, "amdgpu-meta"
            ),
        }
    if fmt == "rpm":
        return {
            f"kvmnet-image-{abi}-{version}.{arch}.rpm": download_name(plan, fmt, arch, "image"),
            f"kvmnet-drm-{abi}-{version}.{arch}.rpm": download_name(plan, fmt, arch, "drm"),
            f"{PACKAGE}-{version}.{arch}.rpm": download_name(plan, fmt, arch, "meta"),
            f"kvmnet-nvidia-{abi}-{version}.{arch}.rpm": download_name(plan, fmt, arch, "nvidia"),
            f"{NVIDIA_PACKAGE}-{version}.{arch}.rpm": download_name(plan, fmt, arch, "nvidia-meta"),
            f"kvmnet-amdgpu-{abi}-{version}.{arch}.rpm": download_name(plan, fmt, arch, "amdgpu"),
            f"{AMDGPU_PACKAGE}-{version}.{arch}.rpm": download_name(plan, fmt, arch, "amdgpu-meta"),
        }
    if fmt == "apk":
        return {f"{PACKAGE}-{version}.apk": download_name(plan, fmt, arch, "image")}
    raise ValueError(f"Unsupported package format: {fmt}")
