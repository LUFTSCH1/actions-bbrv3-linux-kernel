"""Produce native packages without installing anything on the build host."""

import gzip
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Final, Literal

from ci import licenses
from ci.amdgpu import DRM
from ci.debian import binary_control
from ci.models import Arch, PackageFormat, Plan
from ci.naming import (
    AMDGPU_PACKAGE,
    ARCHES,
    NVIDIA_PACKAGE,
    NVIDIA_VERSION,
    PACKAGE,
    PROJECT_NAME,
    homepage,
    kernel_abi,
    package_names,
    package_version,
)

# Write APK v3 with the oldest supported toolchain. The two newest stable branches read
# the same archive in tests/apk-repository.sh and roll forward independently.
# https://alpinelinux.org/posts/alpine-3.23.0-released/#apk-tools-v3
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkpkg.8.scd#L11-L29
ALPINE: Final[str] = "alpine:3.23"

# depmod rewrites these files on the target, including after GPU module changes.
# Share one allowlist between the DEB purge hook and RPM ghosts. Leave Kbuild's
# modules.order, modules.builtin and modules.builtin.modinfo in the image payload.
# https://manpages.debian.org/trixie/kmod/depmod.8.en.html#DESCRIPTION
# https://docs.kernel.org/kbuild/kbuild.html#modules-builtin
# https://salsa.debian.org/kernel-team/linux/-/blob/debian/6.12.118-1/debian/templates/image.postrm.in#L18-30
DEPMOD_INDEXES: Final[tuple[str, ...]] = (
    "alias",
    "alias.bin",
    "builtin.alias.bin",
    "builtin.bin",
    "dep",
    "dep.bin",
    "devname",
    "softdep",
    "symbols",
    "symbols.bin",
    "weakdep",
)


# Substitute only explicit markers. Shell variables and RPM macros must survive expansion, and
# Debian maintainer scripts must be executable.
# https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#introduction-to-package-maintainer-scripts
# https://rpm.org/docs/latest/manual/spec.html#macros
def template(source: str, dest: Path, **values: str | Path | int) -> None:
    # Match the template once per substitution, never rescan inserted paths or hook
    # bodies. Reject a misspelled or obsolete input before writing an executable.
    # https://docs.python.org/3.11/library/re.html#re.sub
    text = Path(source).read_text()
    markers = re.compile(r"@([A-Za-z_][A-Za-z_0-9]*)@")
    fields = set(markers.findall(text))
    if "DEPMOD_INDEXES" in fields:
        values["DEPMOD_INDEXES"] = " ".join(DEPMOD_INDEXES)
    if fields != values.keys():
        raise ValueError(f"Template inputs differ in {source}: {sorted(fields ^ values.keys())}")
    dest.write_text(markers.sub(lambda match: str(values[match[1]]), text), newline="\n")
    dest.chmod(0o755)


# Set packaged modes explicitly instead of inheriting permissions and executable bits from a
# developer checkout.
# https://www.debian.org/doc/debian-policy/ch-files.html#permissions-and-owners
# https://docs.python.org/3.11/library/shutil.html#shutil.copyfile
def install(source: str | Path, dest: Path, mode: int = 0o644) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)
    dest.chmod(mode)


# Keep the admin command and private helpers under usr. The tracking package owns shared tools so
# parallel kernel ABIs do not compete for them.
# https://www.debian.org/doc/debian-policy/ch-opersys.html#s-fhs
def tools(root: Path, fmt: PackageFormat, abi: str) -> None:
    if fmt != "apk":
        licenses.install(root, fmt, PACKAGE)
        # Debian Policy 12.1 recommends a gzip -9 manual for each command. Share it with
        # RPM and omit the build clock so repeated packaging yields the same bytes.
        # https://www.debian.org/doc/debian-policy/ch-docs.html#manual-pages
        # https://docs.python.org/3.11/library/gzip.html#gzip.compress
        manual: Path = root / "usr/share/man/man8/kvmnet.8.gz"
        manual.parent.mkdir(parents=True, exist_ok=True)
        manual.write_bytes(
            gzip.compress(Path("packaging/kvmnet.8").read_bytes(), compresslevel=9, mtime=0)
        )
    install("setup/kvmnet", root / "usr/sbin/kvmnet", 0o755)
    # List each runtime helper explicitly. BLS uses grubby directly, so only GRUB hosts need
    # the menu parser. Local files in setup/lib must never become part of a binary package.
    # https://www.debian.org/doc/debian-policy/ch-opersys.html#s-fhs
    # https://github.com/rhboot/grubby/blob/c01b0d5bb182bde35b464d14996acf354a3ada2e/grubby.8#L141-L148
    for name in ("boot.sh", "fallback.sh"):
        install(Path("setup/lib") / name, root / "usr/lib/kvmnet" / name)
    if fmt != "rpm":
        install("setup/lib/menu.awk", root / "usr/lib/kvmnet/menu.awk")
    # Extlinux finds the label through kernel.release and mkinitfs reads kernel-suffix. Provide
    # both so a changing ABI keeps one boot filename.
    # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L182-L212
    # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L12-L41
    if fmt == "apk":
        release: Path = root / "usr/share/kernel/kvmnet/kernel.release"
        release.parent.mkdir(parents=True, exist_ok=True)
        release.write_text(abi + "\n", newline="\n")
        # mkinitfs otherwise splits the ABI after the last digit followed by a dash.
        modules: Path = root / "lib/modules" / abi
        modules.mkdir(parents=True, exist_ok=True)
        (modules / "kernel-suffix").write_text("-kvmnet\n", newline="\n")
        # Check the generated initramfs after native triggers finish. A post-install script
        # would run before mkinitfs.
        # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk.8.scd#L448-L461
        # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/commit.c#L500-L511
        install("packaging/apk/refresh", root / "lib/apk/commit_hooks.d/kvmnet", 0o755)
    else:
        (root / "usr/lib/kvmnet/abi").write_text(abi + "\n", newline="\n")
        # Install the hook in the native kernel event directory. The tools own the selection
        # policy and the image package only registers its own boot files.
        # https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks
        # https://man7.org/linux/man-pages/man8/kernel-install.8.html#DESCRIPTION
        if fmt == "deb":
            install("packaging/deb/refresh", root / "etc/kernel/postinst.d/kvmnet", 0o755)
        else:
            install("packaging/rpm/refresh", root / "etc/kernel/install.d/99-kvmnet.install", 0o755)


# Keep the driver ABI versioned while the small tracker owns its subscription marker. NVIDIA
# additionally pins the user-space release.
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L16-L21
# https://www.debian.org/doc/debian-policy/ch-relationships.html#binary-dependencies-depends-recommends-suggests-enhances-pre-depends
def gpu_payload(
    root: Path, fmt: PackageFormat, abi: str, name: Literal["nvidia", "amdgpu"]
) -> tuple[Path, Path]:
    driver: Path = root.parent / name
    tracking: Path = root.parent / f"{name}-meta"
    (driver / "usr").mkdir(exist_ok=True)
    (driver / "lib").rename(driver / "usr/lib")
    marker: Path = tracking / "usr/share/kvmnet"
    marker.mkdir(parents=True)
    if name == "nvidia":
        notice: Path = driver / "COPYING"
        licenses.install(driver, fmt, package_names(abi, fmt)["nvidia"], notice.read_bytes())
        notice.unlink()
        licenses.install(tracking, fmt, NVIDIA_PACKAGE)
        (marker / "nvidia-version").write_text(NVIDIA_VERSION + "\n")
    else:
        licenses.install(tracking, fmt, AMDGPU_PACKAGE)
        (marker / "amdgpu-abi").write_text(abi + "\n")
    return driver, tracking


# Give drm.ko one package owner so either driver can be installed first and the two can coexist.
# https://www.debian.org/doc/debian-policy/ch-relationships.html#binary-dependencies-depends-recommends-suggests-enhances-pre-depends
def drm_payload(amd: Path, abi: str) -> Path:
    # The NVIDIA and AMD packages must not own the same file.
    shared: Path = amd.parent / "drm"
    relative: Path = Path("usr/lib/modules") / abi / DRM / "drm.ko"
    (shared / relative).parent.mkdir(parents=True)
    (amd / relative).rename(shared / relative)
    return shared


# Only images participate in all four kernel hooks. Driver changes merely rebuild the
# matching module index.
# https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#summary-of-ways-maintainer-scripts-are-called
# https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks
# Keep maintainer script dispatch separate from archive creation, following Martin
# Fowler's advice to extract the intent of a self-contained block.
# https://martinfowler.com/bliki/FunctionLength.html
def debian_hooks(scripts: Path, role: str, abi: str, guard: str) -> None:
    if role == "image":
        for stage in ("preinst", "postinst", "prerm", "postrm"):
            template("packaging/deb/hook", scripts / stage, ABI=abi, STAGE=stage)
    elif role in ("drm", "nvidia", "amdgpu"):
        for stage in ("postinst", "postrm"):
            template("packaging/deb/gpu", scripts / stage, ABI=abi)
    # Let dpkg protect local changes to the postinst hook. Re-select through a deferred
    # trigger to avoid reading a half-configured distribution kernel.
    # https://manpages.debian.org/trixie/dpkg-dev/deb-conffiles.5.en.html#DESCRIPTION
    # https://manpages.debian.org/trixie/dpkg-dev/deb-triggers.5.en.html#interest-noawait
    elif role == "meta":
        (scripts / "conffiles").write_text("/etc/kernel/postinst.d/kvmnet\n")
        (scripts / "triggers").write_text("interest-noawait kvmnet-select\n")
        # Only preinst can check the previous ordinary hook against the old file index.
        # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-unpackphase
        install("packaging/deb/preinst", scripts / "preinst", 0o755)
        install("packaging/deb/select", scripts / "postinst", 0o755)
        # dpkg calls postrm after removing the helpers and again on purge. Keep those
        # paths independent of the files and dependencies of the removed tracker.
        # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-removedetails
        install("packaging/deb/postrm", scripts / "postrm", 0o755)
    # dpkg continues to unpack other archives after one preinst fails. Depends only
    # orders configuration, so guard every member of a first install, including optional
    # modules. Keep the image hook and tracker migration after the shared check.
    # https://manpages.debian.org/trixie/dpkg/dpkg.1.en.html#abort
    # https://www.debian.org/doc/debian-policy/ch-relationships.html#binary-dependencies-depends-recommends-suggests-enhances-pre-depends
    preinst: Path = scripts / "preinst"
    body: str = ""
    if preinst.exists():
        body = "\n" + preinst.read_text().removeprefix("#!/bin/sh\n")
    preinst.write_text(guard + body, newline="\n")
    preinst.chmod(0o755)


# Use exact binary version relations for image, DRM and compute modules. This prevents an upgrade
# from pairing drivers with a different ABI.
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#version
# https://www.debian.org/doc/debian-policy/ch-relationships.html#binary-dependencies-depends-recommends-suggests-enhances-pre-depends
def debian(root: Path, meta: Path, dest: Path, plan: Plan, arch: str) -> None:
    abi: str = plan["abi"]
    version: str = package_version(plan, "deb")
    dest.mkdir(exist_ok=True)
    names = package_names(abi, "deb")
    # All internal dependency edges use the same exact version, including the two
    # optional trackers. Let dpkg-gencontrol serialize the resulting control fields.
    # https://www.debian.org/doc/debian-policy/ch-relationships.html#syntax-of-relationship-fields
    exact = {role: f"{name} (= {version})" for role, name in names.items()}
    driver, tracking = gpu_payload(root, "deb", abi, "nvidia")
    amd, amd_tracking = gpu_payload(root, "deb", abi, "amdgpu")
    gpu_deps = f"{exact['image']}, {exact['drm']}, kmod"
    # Keep the build-time dependency check, then drop its machine-generated
    # indexes before computing Installed-Size and the dpkg file checksums.
    # https://manpages.debian.org/trixie/dpkg-dev/deb-md5sums.5.en.html#DESCRIPTION
    # https://www.debian.org/doc/debian-policy/ch-controlfields.html#installed-size
    for index in DEPMOD_INDEXES:
        (root / "usr/lib/modules" / abi / f"modules.{index}").unlink(missing_ok=True)
    # Preinst must be self-contained: the new tracker and its helpers are not available yet.
    # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#summary-of-ways-maintainer-scripts-are-called
    guard: str = Path("packaging/preflight").read_text()
    for path, role, depends, description in (
        # linux-base supplies linux-update-symlinks for configuration and removal.
        # https://manpages.debian.org/trixie/linux-base/linux-update-symlinks.1.en.html#DESCRIPTION
        (
            root,
            "image",
            "kmod, initramfs-tools, debianutils, linux-base",
            "Linux with Google TCP BBR v3",
        ),
        (meta, "meta", f"{exact['image']}, grub-common", "Server kernel and boot policy"),
        (
            drm_payload(amd, abi),
            "drm",
            f"{exact['image']}, kmod",
            "Shared DRM core for the server kernel",
        ),
        (
            driver,
            "nvidia",
            gpu_deps,
            f"NVIDIA {NVIDIA_VERSION} compute modules for the server kernel",
        ),
        (
            tracking,
            "nvidia-meta",
            f"{exact['meta']}, {exact['nvidia']}",
            f"Track server kernels with NVIDIA {NVIDIA_VERSION}",
        ),
        (amd, "amdgpu", gpu_deps, "AMD GPU compute modules for the server kernel"),
        (
            amd_tracking,
            "amdgpu-meta",
            f"{exact['meta']}, {exact['amdgpu']}",
            "Track server kernels with AMD GPU compute support",
        ),
    ):
        name = names[role]
        scripts = binary_control(path, plan, arch, name, depends, description)
        debian_hooks(scripts, role, abi, guard)
        # Set archive ownership without root and choose xz level 6 for supported dpkg readers. All
        # payload files here are root-owned. Give dpkg-deb an existing directory so the
        # filename comes from the control fields and can be checked against the plan.
        # https://manpages.debian.org/trixie/dpkg/dpkg-deb.1.en.html#COMMANDS
        # https://manpages.debian.org/trixie/dpkg/dpkg-deb.1.en.html#OPTIONS
        # https://manpages.debian.org/trixie/dpkg/dpkg-deb.1.en.html#ENVIRONMENT
        # https://docs.python.org/3.11/library/subprocess.html#subprocess.run
        subprocess.run(
            [
                "dpkg-deb",
                "--root-owner-group",
                "-Zxz",
                "-z6",
                "--build",
                path,
                dest,
            ],
            env=dict(os.environ, SOURCE_DATE_EPOCH=str(plan["serial"])),
            check=True,
        )


# Use one spec for the seven related binary packages so their versions and dependency edges are
# evaluated together.
# https://rpm.org/docs/latest/manual/spec.html#package--nname
# https://rpm.org/docs/latest/manual/spec.html#install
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
        DRM=drm_payload(amd, plan["abi"]).resolve(),
        AMDGPU_META=amd_tracking.resolve(),
        AMDGPU_PACKAGE=AMDGPU_PACKAGE,
        # Spec expansion precedes scriptlet execution. Quote literal percentages so the
        # installed pre script receives the same printf formats as the Debian preinst.
        # https://rpm.org/docs/6.1.x/man/rpm-macros.7#EXPANSION
        PREFLIGHT=Path("packaging/preflight").read_text().replace("%", "%%"),
    )
    # Request format 4 for Rocky 9 consumers. Build binary packages only under an isolated topdir
    # and copy the resulting RPM files.
    # https://rpm.org/docs/6.1.x/manual/format_v4.html
    # https://rpm.org/docs/6.1.x/man/rpmbuild.1#OPERATIONS
    subprocess.run(
        [
            "rpmbuild",
            "-bb",
            "--target",
            arch,
            "--define",
            "_rpmformat 4",
            # RPM otherwise records gethostname() and wall time. Match the logical Kbuild host
            # and release epoch for every subpackage, including direct rpmbuild test runs.
            # https://github.com/rpm-software-management/rpm/blob/rpm-6.1.0-release/docs/man/rpmbuild-config.5.scd#L147-L161
            # https://github.com/rpm-software-management/rpm/blob/rpm-4.20.1-release/build/build.c#L38-L70
            "--define",
            f"_buildhost {PROJECT_NAME}",
            "--define",
            "use_source_date_epoch_as_buildtime 1",
            "--define",
            f"_topdir {top}",
            spec,
        ],
        env=dict(os.environ, SOURCE_DATE_EPOCH=str(plan["serial"])),
        check=True,
    )
    for path in (top / "RPMS").glob("*/*.rpm"):
        shutil.copyfile(path, dest / path.name)


# Use apk's native v3 metadata writer offline with a read-only payload. Depend on mkinitfs and
# avoid a second initramfs builder.
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkpkg.8.scd#L13-L34
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L12-L46
# https://docs.docker.com/reference/cli/docker/container/run/#options
def alpine(root: Path, dest: Path, plan: Plan, arch: Arch) -> None:
    version: str = package_version(plan, "apk")
    # Only final removal needs a script. apk purges the payload before post-deinstall and
    # skips this path on replacement. Keep the script outside the installed filesystem.
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkpkg.8.scd#L39-L42
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/database.c#L3224-L3236
    cleanup: Path = Path("packaging/apk/post-deinstall").resolve()
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "-v",
            f"{root.resolve()}:/payload:ro",
            "-v",
            f"{cleanup}:/post-deinstall:ro",
            "-v",
            f"{dest.resolve()}:/out",
            ALPINE,
            "apk",
            "mkpkg",
            "--files",
            "/payload",
            "--script",
            "post-deinstall:/post-deinstall",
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
            "license:GPL-2.0-only AND MIT",
            "-I",
            f"description:{PACKAGE} Linux kernel for KVM guests",
            "-I",
            "depends:mkinitfs",
            "-o",
            f"/out/{PACKAGE}-{version}.apk",
        ],
        check=True,
    )


# Use the planned release time for reproducible tool inputs. APK archives carry the numeric owners
# of the staged files.
# https://reproducible-builds.org/docs/source-date-epoch/
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkpkg.8.scd#L21-L32
def package(root: Path, dest: Path, plan: Plan, arch: Arch, fmt: PackageFormat) -> None:
    if fmt == "apk":
        tools(root, fmt, kernel_abi(plan, fmt))
        # mkpkg records numeric owners. Supply a root-owned staging tree.
        subprocess.run(["sudo", "chown", "-R", "0:0", root], check=True)
        alpine(root, dest, plan, arch)
        return
    # DEB and RPM target merged-usr systems. Move the staged module subtree once before splitting
    # it among binary owners.
    # https://www.debian.org/doc/debian-policy/ch-opersys.html#s-fhs
    # https://github.com/torvalds/linux/blob/v7.4/scripts/package/kernel.spec#L107-L117
    (root / "usr").mkdir(exist_ok=True)
    (root / "lib").rename(root / "usr/lib")
    meta: Path = Path("work/meta")
    tools(meta, fmt, plan["abi"])
    if fmt == "deb":
        debian(root, meta, dest, plan, ARCHES[arch])
    else:
        rpm(root, meta, dest, plan, arch)
