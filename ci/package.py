"""Produce native packages without installing anything on the build host."""

import os
import shutil
import subprocess
from pathlib import Path
from typing import Final, Literal

from ci.amdgpu import DRM
from ci.debian import binary_control
from ci.models import Arch, PackageFormat, Plan
from ci.naming import (
    AMDGPU_PACKAGE,
    ARCHES,
    NVIDIA_PACKAGE,
    NVIDIA_VERSION,
    PACKAGE,
    homepage,
    kernel_abi,
    package_version,
)

ALPINE: Final[str] = "alpine:3.23"


def template(source: str, dest: Path, **values: str | Path | int) -> None:
    text: str = Path(source).read_text()
    for name, value in values.items():
        text = text.replace(f"@{name}@", str(value))
    dest.write_text(text, newline="\n")
    dest.chmod(0o755)


def install(source: str | Path, dest: Path, mode: int = 0o644) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)
    dest.chmod(mode)


def tools(root: Path, fmt: PackageFormat, abi: str) -> None:
    install("setup/kvmnet", root / "usr/sbin/kvmnet", 0o755)
    for file in Path("setup/lib").iterdir():
        install(file, root / "usr/lib/kvmnet" / file.name)
    (root / "usr/lib/kvmnet/abi").write_text(abi + "\n", newline="\n")
    if fmt == "apk":
        # update-extlinux derives the stable LABEL from the kernel.release directory.
        install(root / "usr/lib/kvmnet/abi", root / "usr/share/kernel/kvmnet/kernel.release")
        # mkinitfs otherwise splits the ABI after the last digit followed by a dash.
        modules: Path = root / "lib/modules" / abi
        modules.mkdir(parents=True, exist_ok=True)
        (modules / "kernel-suffix").write_text("-kvmnet\n", newline="\n")
        install("packaging/apk/daily", root / "etc/periodic/daily/kvmnet", 0o755)
    else:
        for path in Path("packaging/systemd").iterdir():
            install(path, root / "usr/lib/systemd/system" / path.name)
        if fmt == "deb":
            install("packaging/deb/refresh", root / "etc/kernel/postinst.d/kvmnet", 0o755)
        else:
            install("packaging/rpm/refresh", root / "etc/kernel/install.d/99-kvmnet.install", 0o755)


def gpu_payload(
    root: Path, fmt: PackageFormat, abi: str, name: Literal["nvidia", "amdgpu"]
) -> tuple[Path, Path]:
    driver: Path = root.parent / name
    tracking: Path = root.parent / f"{name}-meta"
    prefix: str = "doc/linux" if fmt == "deb" else "licenses/kvmnet"
    (driver / "usr").mkdir()
    (driver / "lib").rename(driver / "usr/lib")
    notices: Path = driver / "usr/share" / f"{prefix}-{name}-{abi}"
    marker: Path = tracking / "usr/share/kvmnet"
    marker.mkdir(parents=True)
    if name == "nvidia":
        notices.mkdir(parents=True)
        (driver / "COPYING").rename(notices / "copyright")
        (marker / "nvidia-version").write_text(NVIDIA_VERSION + "\n")
    else:
        # The AMD modules are part of the Linux source archive.
        shutil.copytree(root / "usr/share" / f"{prefix}-image-{abi}", notices)
        (marker / "amdgpu-abi").write_text(abi + "\n")
    return driver, tracking


def drm_payload(amd: Path, fmt: PackageFormat, abi: str) -> Path:
    # The NVIDIA and AMD packages must not own the same file.
    shared: Path = amd.parent / "drm"
    relative: Path = Path("usr/lib/modules") / abi / DRM / "drm.ko"
    (shared / relative).parent.mkdir(parents=True)
    (amd / relative).rename(shared / relative)
    prefix: str = "usr/share/doc/linux" if fmt == "deb" else "usr/share/licenses/kvmnet"
    shutil.copytree(amd / f"{prefix}-amdgpu-{abi}", shared / f"{prefix}-drm-{abi}")
    return shared


def debian(root: Path, meta: Path, dest: Path, plan: Plan, arch: str) -> None:
    abi: str = plan["abi"]
    version: str = package_version(plan, "deb")
    image: str = f"linux-image-{abi}"
    modules: str = f"linux-nvidia-{abi}"
    amd_modules: str = f"linux-amdgpu-{abi}"
    driver, tracking = gpu_payload(root, "deb", abi, "nvidia")
    amd, amd_tracking = gpu_payload(root, "deb", abi, "amdgpu")
    drm: str = f"linux-drm-{abi}"
    gpu_deps: str = f"{image} (= {version}), {drm} (= {version}), kmod"
    for tracker, name, payload, target in (
        (meta, PACKAGE, root, image),
        (tracking, NVIDIA_PACKAGE, driver, modules),
        (amd_tracking, AMDGPU_PACKAGE, amd, amd_modules),
    ):
        install(
            payload / f"usr/share/doc/{target}/copyright",
            tracker / f"usr/share/doc/{name}/copyright",
        )
    for path, name, depends, description in (
        (root, image, "kmod, initramfs-tools, debianutils", "Linux with Google TCP BBR v3"),
        (meta, PACKAGE, f"{image} (= {version}), grub-common", "Cloud kernel and boot policy"),
        (
            drm_payload(amd, "deb", abi),
            drm,
            f"{image} (= {version}), kmod",
            "Shared DRM core for the cloud kernel",
        ),
        (
            driver,
            modules,
            gpu_deps,
            f"NVIDIA {NVIDIA_VERSION} compute modules for the cloud kernel",
        ),
        (
            tracking,
            NVIDIA_PACKAGE,
            f"{PACKAGE} (= {version}), {modules} (= {version})",
            f"Track cloud kernels with NVIDIA {NVIDIA_VERSION}",
        ),
        (amd, amd_modules, gpu_deps, "AMD GPU compute modules for the cloud kernel"),
        (
            amd_tracking,
            AMDGPU_PACKAGE,
            f"{PACKAGE} (= {version}), {amd_modules} (= {version})",
            "Track cloud kernels with AMD GPU compute support",
        ),
    ):
        scripts: Path = binary_control(path, plan, arch, name, depends, description)
        if name == image:
            for stage in ("preinst", "postinst", "prerm", "postrm"):
                template("packaging/deb/hook", scripts / stage, ABI=abi, STAGE=stage)
        elif name in (drm, modules, amd_modules):
            for stage in ("postinst", "postrm"):
                template("packaging/deb/gpu", scripts / stage, ABI=abi)
        elif name == PACKAGE:
            (scripts / "conffiles").write_text("/etc/kernel/postinst.d/kvmnet\n")
            install("packaging/deb/select", scripts / "postinst", 0o755)
        subprocess.run(
            [
                "dpkg-deb",
                "--root-owner-group",
                "-Zxz",
                "-z6",
                "--build",
                path,
                dest / f"{name}_{version}_{arch}.deb",
            ],
            check=True,
        )


def rpm(root: Path, meta: Path, dest: Path, plan: Plan, arch: Arch) -> None:
    top: Path = Path(f"work/rpmbuild-{arch}").resolve()
    top.mkdir()
    spec: Path = top / "kvmnet.spec"
    driver, tracking = gpu_payload(root, "rpm", plan["abi"], "nvidia")
    amd, amd_tracking = gpu_payload(root, "rpm", plan["abi"], "amdgpu")
    template(
        "packaging/rpm/kvmnet.spec.in",
        spec,
        ABI=plan["abi"],
        VERSION=plan["version"],
        SERIAL=plan["serial"],
        PACKAGE=PACKAGE,
        URL=homepage(),
        ROOT=root.resolve(),
        META=meta.resolve(),
        NVIDIA=driver.resolve(),
        TRACKING=tracking.resolve(),
        NVIDIA_PACKAGE=NVIDIA_PACKAGE,
        NVIDIA_VERSION=NVIDIA_VERSION,
        AMDGPU=amd.resolve(),
        DRM=drm_payload(amd, "rpm", plan["abi"]).resolve(),
        AMDGPU_META=amd_tracking.resolve(),
        AMDGPU_PACKAGE=AMDGPU_PACKAGE,
    )
    # Keep the package readable by Rocky 9 even when testing with RPM 6.
    subprocess.run(
        [
            "rpmbuild",
            "-bb",
            "--target",
            arch,
            "--define",
            "_rpmformat 4",
            "--define",
            f"_topdir {top}",
            spec,
        ],
        check=True,
    )
    for path in (top / "RPMS").glob("*/*.rpm"):
        shutil.copyfile(path, dest / path.name)


def alpine(root: Path, dest: Path, plan: Plan, arch: Arch) -> None:
    version: str = package_version(plan, "apk")
    # mkinitfs handles install, upgrade and removal via the modules trigger.
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "-v",
            f"{root.resolve()}:/payload:ro",
            "-v",
            f"{dest.resolve()}:/out",
            ALPINE,
            "apk",
            "mkpkg",
            "--files",
            "/payload",
            "-I",
            f"name:{PACKAGE}",
            "-I",
            f"version:{version}",
            "-I",
            f"arch:{arch}",
            "-I",
            f"origin:{PACKAGE}",
            "-I",
            f"url:{homepage()}",
            "-I",
            f"build-time:{plan['serial']}",
            "-I",
            "license:GPL-2.0-only",
            "-I",
            "description:luft-cloud-bbrv3 Linux kernel for KVM guests",
            "-I",
            "depends:mkinitfs",
            "-o",
            f"/out/{PACKAGE}-{version}.apk",
        ],
        check=True,
    )


def kernel_notices(tree: Path, root: Path, fmt: PackageFormat, abi: str) -> None:
    if fmt == "deb":
        doc: Path = root / f"usr/share/doc/linux-image-{abi}"
        doc.mkdir(parents=True)
        (doc / "copyright").write_bytes(
            b"\n".join(
                (tree / name).read_bytes()
                for name in (
                    "COPYING",
                    "LICENSES/preferred/GPL-2.0",
                    "LICENSES/exceptions/Linux-syscall-note",
                )
            )
        )
        return
    elif fmt == "rpm":
        doc = root / f"usr/share/licenses/kvmnet-image-{abi}"
    else:
        doc = root / "usr/share/licenses" / PACKAGE
    install(tree / "COPYING", doc / "copyright")
    install(tree / "LICENSES/preferred/GPL-2.0", doc / "GPL-2.0")
    install(tree / "LICENSES/exceptions/Linux-syscall-note", doc / "Linux-syscall-note")


def package(root: Path, dest: Path, plan: Plan, arch: Arch, fmt: PackageFormat) -> None:
    os.environ["SOURCE_DATE_EPOCH"] = str(plan["serial"])
    if fmt == "apk":
        tools(root, fmt, kernel_abi(plan, fmt))
        # mkpkg records numeric owners. Supply a root-owned staging tree.
        subprocess.run(["sudo", "chown", "-R", "0:0", root], check=True)
        alpine(root, dest, plan, arch)
        return
    (root / "usr").mkdir(exist_ok=True)
    (root / "lib").rename(root / "usr/lib")
    meta: Path = Path("work/meta")
    tools(meta, fmt, plan["abi"])
    if fmt == "deb":
        debian(root, meta, dest, plan, ARCHES[arch])
    else:
        rpm(root, meta, dest, plan, arch)
