"""Keep upstream notices with their payload and the project license with its tools."""

import mmap
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from ci.models import PackageFormat
from ci.naming import PACKAGE, homepage
from ci.source import NVIDIA_COMMIT

# Scope MIT to project work. Keep Linux's own licence text and syscall exception together with
# upstream notices.
# https://opensource.org/license/mit
# https://docs.kernel.org/process/license-rules.html#kernel-licensing
# https://docs.kernel.org/process/license-rules.html#exceptions

PROJECT: Final[Path] = Path(__file__).resolve().parents[1] / "LICENSE"
LINUX_FILES: Final[tuple[str, ...]] = (
    "LICENSES/preferred/GPL-2.0",
    "LICENSES/exceptions/Linux-syscall-note",
)


# Debian requires an uncompressed, readable copyright file for each binary package. RPM keeps
# separate licence files and marks them in the spec.
# https://www.debian.org/doc/debian-policy/ch-docs.html#copyright-information
# https://rpm.org/docs/latest/manual/spec.html#license-since-rpm--411
def install(
    root: Path, fmt: PackageFormat, name: str, upstream: bytes = b"", *, linux: Path | None = None
) -> None:
    """Use one uncompressed Debian copyright file or individual RPM/APK license files."""
    directory: str = "doc" if fmt == "deb" else "licenses"
    doc: Path = root / "usr/share" / directory / name
    doc.mkdir(parents=True, exist_ok=True)
    project: bytes = PROJECT.read_bytes()
    if fmt == "deb":
        upstream = (
            f"Project files and packaging: {homepage()}\n\n".encode() + project + b"\n" + upstream
        )
    else:
        (doc / "MIT").write_bytes(project)
    if linux is not None:
        for path in LINUX_FILES:
            license_file: Path = linux / path
            if fmt == "deb":
                upstream += b"\n" + license_file.read_bytes()
            else:
                (doc / license_file.name).write_bytes(license_file.read_bytes())
    if upstream:
        (doc / "copyright").write_bytes(upstream)


# Preserve the complete initial notice blocks, including third-party terms and disclaimers.
# Different notices from the same company are not interchangeable.
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/COPYING#L1-L24
# https://www.debian.org/doc/debian-policy/ch-docs.html#copyright-information
COMMENT: Final[re.Pattern[bytes]] = re.compile(
    rb"\s*(/\*.*?\*/|//[^\n]*(?:\n[ \t]*//[^\n]*)*)", re.DOTALL
)
NOTICE: Final[re.Pattern[bytes]] = re.compile(
    rb"copyright|permission (?:is |to )|redistribution and use|you can do whatever", re.I
)


# Scan the selected source set without loading the whole driver at once. Deduplicate only
# identical blocks and reject empty or non-UTF-8 output.
# https://www.debian.org/doc/debian-policy/ch-docs.html#copyright-information
# https://docs.python.org/3.11/library/os.html#os.stat
def source_notices(files: Iterable[Path]) -> bytes:
    """Keep verbatim notice blocks, including distinct vendor disclaimers."""
    notices: set[bytes] = set()
    for path in files:
        if path.suffix not in (".c", ".h") or not path.is_file() or not path.stat().st_size:
            continue
        # Map large generated headers so only the leading comments are read.
        with (
            path.open("rb") as handle,
            mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data,
        ):
            offset: int = 0
            while match := COMMENT.match(data, offset):
                if NOTICE.search(match[1]):
                    notices.add(match[1])
                offset = match.end()
    if not notices:
        raise ValueError("Missing source license notices")
    joined: bytes = b"\n\n".join(sorted(notices)) + b"\n"
    joined.decode("utf8")  # Debian copyright files must be UTF-8.
    return joined


# Cover the resource manager, UVM, kernel interface and their common headers. Review this
# allowlist and the credit checks whenever the pinned release changes.
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/Makefile#L10-L44
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/COPYING#L1-L24
def nvidia_notice(driver: Path) -> bytes:
    # The linked modules and individual sources have different terms.
    # Include notices from the resource manager, UVM and shared headers.
    directories: tuple[str, ...] = (
        "kernel-open/common",
        "kernel-open/nvidia",
        "kernel-open/nvidia-uvm",
        "src/common/inc",
        "src/common/src",
        "src/common/uproc/os",
        "src/nvidia",
    )
    notices: bytes = source_notices(
        path for directory in directories for path in (driver / directory).rglob("*")
    )
    # Review changes to the pinned source list and its third-party terms
    # before accepting a driver update.
    for credit in (
        b"NVIDIA",
        b"Olivier Gay",
        b"SciTech Software",
        b"Jean-loup Gailly",
        b"Rich Felker",
        b"Simon Kallweit",
    ):
        if credit not in notices:
            raise ValueError(f"Missing NVIDIA source credit for {credit.decode()}")
    source: str = f"https://github.com/NVIDIA/open-gpu-kernel-modules/tree/{NVIDIA_COMMIT}"
    return b"\n".join(
        [
            f"NVIDIA open kernel modules: {source}\n".encode(),
            (driver / "COPYING").read_bytes(),
            notices,
        ]
    )


# Pass through upstream notices in the package that carries the kernel. Keep optional GPU notices
# with their respective binary payloads.
# https://github.com/torvalds/linux/blob/v7.4/COPYING#L1-L17
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/README.md#L13-L17
# https://www.gnu.org/licenses/old-licenses/gpl-2.0.en.html#SEC1
def kernel_notices(tree: Path, root: Path, fmt: PackageFormat, abi: str) -> None:
    linux: bytes = b"Linux: https://www.kernel.org/\n\n" + (tree / "COPYING").read_bytes()
    bbr: bytes = b"Google TCP BBR: https://github.com/google/bbr\n\n"
    if fmt == "apk":
        install(root, fmt, PACKAGE, bbr + linux, linux=tree)
        return
    prefix: str = "linux" if fmt == "deb" else "kvmnet"
    install(root, fmt, f"{prefix}-image-{abi}", bbr + linux, linux=tree)
    # Split common DRM headers and core notices from the AMD-specific helpers. Both packages must
    # remain independently attributable.
    # https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdgpu/Kconfig#L3-L37
    # https://www.debian.org/doc/debian-policy/ch-docs.html#copyright-information
    drm: Path = tree / "drivers/gpu/drm"
    common: bytes = source_notices([*drm.iterdir(), *(tree / "include/drm").glob("*.h")])
    amd: bytes = source_notices(
        path
        for subdir in ("amd", "clients", "display", "scheduler", "ttm")
        for path in (drm / subdir).rglob("*")
    )
    for name, notices in (("drm", common), ("amdgpu", amd)):
        install(
            root.parent / name,
            fmt,
            f"{prefix}-{name}-{abi}",
            linux + b"\n" + notices,
            linux=tree,
        )
