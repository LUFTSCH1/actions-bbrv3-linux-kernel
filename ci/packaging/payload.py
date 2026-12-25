"""Stage common boot and driver files before writing native archives."""

import gzip
import re
import shutil
from pathlib import Path
from typing import Final, Literal

from ci.core.artifacts import DRM
from ci.core.models import PackageFormat
from ci.core.naming import AMDGPU_PACKAGE, NVIDIA_PACKAGE, NVIDIA_VERSION, PACKAGE, package_names
from ci.packaging import COMMON, PACKAGING
from ci.upstream import licenses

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
def template(source: str | Path, dest: Path, **values: str | Path | int) -> None:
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
            gzip.compress((COMMON / "kvmnet.8").read_bytes(), compresslevel=9, mtime=0)
        )
    install(COMMON / "kvmnet", root / "usr/sbin/kvmnet", 0o755)
    # List each runtime helper explicitly. BLS uses grubby directly, so only GRUB hosts need
    # the menu parser. Local files in packaging/common/lib must never become part of a binary package.
    # https://www.debian.org/doc/debian-policy/ch-opersys.html#s-fhs
    # https://github.com/rhboot/grubby/blob/c01b0d5bb182bde35b464d14996acf354a3ada2e/grubby.8#L141-L148
    for name in ("boot.sh", "fallback.sh"):
        install(COMMON / "lib" / name, root / "usr/lib/kvmnet" / name)
    if fmt != "rpm":
        install(COMMON / "lib/menu.awk", root / "usr/lib/kvmnet/menu.awk")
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
        install(PACKAGING / "apk/refresh", root / "lib/apk/commit_hooks.d/kvmnet", 0o755)
    else:
        (root / "usr/lib/kvmnet/abi").write_text(abi + "\n", newline="\n")
        # Install the hook in the native kernel event directory. The tools own the selection
        # policy and the image package only registers its own boot files.
        # https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks
        # https://man7.org/linux/man-pages/man8/kernel-install.8.html#DESCRIPTION
        if fmt == "deb":
            install(PACKAGING / "deb/refresh", root / "etc/kernel/postinst.d/kvmnet", 0o755)
        else:
            install(
                PACKAGING / "rpm/refresh", root / "etc/kernel/install.d/99-kvmnet.install", 0o755
            )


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
