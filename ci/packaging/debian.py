"""Write Debian binary control data, maintainer scripts and archives."""

import gzip
import os
import subprocess
import tempfile
from email.utils import formatdate
from pathlib import Path

from ci.core.models import Plan
from ci.core.naming import (
    NVIDIA_VERSION,
    PACKAGE,
    build_user,
    homepage,
    package_names,
    package_version,
)
from ci.packaging import COMMON, PACKAGING
from ci.packaging.payload import DEPMOD_INDEXES, drm_payload, gpu_payload, install, template


# Emit one binary package per call. The project owner and release serial supply stable contact and
# changelog fields.
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#maintainer
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#version
def binary_control(
    root: Path, plan: Plan, arch: str, name: str, depends: str, synopsis: str
) -> Path:
    maintainer: str = f"{PACKAGE} <{build_user()}@users.noreply.github.com>"
    version: str = package_version(plan, "deb")
    # Debian changelog entries require a numeric zone. Compress the installed packaging changelog
    # with level nine and omit the gzip clock.
    # https://www.debian.org/doc/debian-policy/ch-source.html#debian-changelog-debian-changelog
    # https://www.debian.org/doc/debian-policy/ch-docs.html#changelog-files-and-release-notes
    # https://docs.python.org/3.11/library/gzip.html#gzip.compress
    date: str = formatdate(plan["serial"], usegmt=True).replace("GMT", "+0000")
    changelog: str = f"""{PACKAGE} ({version}) stable; urgency=medium

  * Build Linux {plan["linux"]} with Google TCP BBR v3.
  * Kernel ABI {plan["abi"]}.

 -- {maintainer}  {date}
"""
    doc: Path = root / f"usr/share/doc/{name}"
    (doc / "changelog.Debian.gz").write_bytes(
        gzip.compress(changelog.encode(), compresslevel=9, mtime=0)
    )
    # Create separate source and binary paragraphs. The indented continuation is the long
    # description. dpkg resolves any against DEB_HOST_ARCH.
    # https://www.debian.org/doc/debian-policy/ch-controlfields.html#syntax-of-control-files
    # https://www.debian.org/doc/debian-policy/ch-controlfields.html#architecture
    control: str = f"""Source: {PACKAGE}
Section: kernel
Priority: optional
Maintainer: {maintainer}
Homepage: {homepage()}

Package: {name}
Architecture: any
Depends: {depends}
Description: {synopsis}
 This package targets kernel ABI {plan["abi"]}.
"""
    # dpkg-gencontrol computes Installed-Size from the data archive tree.
    # Keep the input files, substvars and DEBIAN directory out of that tree.
    # Delegate Installed-Size and architecture fields to dpkg-gencontrol. Pass the actual staging
    # directory and capture the final control paragraph on stdout.
    # https://www.debian.org/doc/debian-policy/ch-controlfields.html#installed-size
    # https://manpages.debian.org/trixie/dpkg-dev/dpkg-gencontrol.1.en.html#OPTIONS
    with tempfile.TemporaryDirectory() as directory:
        work: Path = Path(directory)
        (work / "control").write_text(control)
        (work / "changelog").write_text(changelog)
        fields: bytes = subprocess.check_output(
            [
                "dpkg-gencontrol",
                "-ccontrol",
                "-lchangelog",
                f"-p{name}",
                f"-P{root.resolve()}",
                "-O",
            ],
            cwd=work,
            # Keep generated control metadata on the planned release clock even when
            # packaging is invoked directly or another build set a different epoch.
            # https://reproducible-builds.org/docs/source-date-epoch/
            # https://docs.python.org/3.11/library/subprocess.html#subprocess.check_output
            env=dict(os.environ, DEB_HOST_ARCH=arch, SOURCE_DATE_EPOCH=str(plan["serial"])),
        )
    # Add control metadata only after calculating payload size. DEBIAN is the builder's control
    # tree and must never count as installed data.
    # https://manpages.debian.org/trixie/dpkg/dpkg-deb.1.en.html#DESCRIPTION
    scripts: Path = root / "DEBIAN"
    scripts.mkdir()
    (scripts / "control").write_bytes(fields)
    return scripts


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
            template(PACKAGING / "deb/hook", scripts / stage, ABI=abi, STAGE=stage)
    elif role in ("drm", "nvidia", "amdgpu"):
        for stage in ("postinst", "postrm"):
            template(PACKAGING / "deb/gpu", scripts / stage, ABI=abi)
    # Let dpkg protect local changes to the postinst hook. Re-select through a deferred
    # trigger to avoid reading a half-configured distribution kernel.
    # https://manpages.debian.org/trixie/dpkg-dev/deb-conffiles.5.en.html#DESCRIPTION
    # https://manpages.debian.org/trixie/dpkg-dev/deb-triggers.5.en.html#interest-noawait
    elif role == "meta":
        (scripts / "conffiles").write_text("/etc/kernel/postinst.d/kvmnet\n")
        (scripts / "triggers").write_text("interest-noawait kvmnet-select\n")
        # Only preinst can check the previous ordinary hook against the old file index.
        # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-unpackphase
        install(PACKAGING / "deb/preinst", scripts / "preinst", 0o755)
        install(PACKAGING / "deb/select", scripts / "postinst", 0o755)
        # dpkg calls postrm after removing the helpers and again on purge. Keep those
        # paths independent of the files and dependencies of the removed tracker.
        # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-removedetails
        install(PACKAGING / "deb/postrm", scripts / "postrm", 0o755)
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
def build(root: Path, meta: Path, dest: Path, plan: Plan, arch: str) -> None:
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
    guard: str = (COMMON / "preflight").read_text()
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
