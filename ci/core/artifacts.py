"""Locations and checksums shared across independently executed jobs."""

import hashlib
from pathlib import Path
from typing import Final

from ci.core.models import Arch, PackageFormat
from ci.core.naming import ARCHES

# Resolve versioned inputs next to the package, even when tests build in a temporary working
# directory. Job outputs stay relative to that working directory.
# https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.resolve
# https://docs.github.com/en/actions/reference/workflows-and-actions/variables#default-environment-variables
ROOT: Final = Path(__file__).resolve().parents[2]
SITE: Final[Path] = Path("site")
ASSETS: Final[Path] = Path("assets")
OUTPUT: Final = Path("out")
SOURCE: Final = OUTPUT / "source"
PLAN: Final = Path("work/plan.json")
TEMPLATES: Final = ROOT / "ci/publish/templates"

# Kbuild and both native packagers must identify the same in-tree DRM subtree.
# https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/Makefile#L1-L18
DRM: Final[Path] = Path("kernel/drivers/gpu/drm")

# Write APK v3 with the oldest supported toolchain. The two newest stable branches read
# the same archive in tests/publish/apk-repository.sh and roll forward independently.
# https://alpinelinux.org/posts/alpine-3.23.0-released/#apk-tools-v3
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkpkg.8.scd#L11-L29
ALPINE: Final[str] = "alpine:3.23"


# Stream large inputs and bind the exact compressed bytes. All runners compare these digests
# before extracting files.
# https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


# APT separates pool paths from suite indexes and uses Debian architecture names. The RPM and APK
# clients resolve native architecture directories.
# https://manpages.debian.org/trixie/apt-utils/apt-ftparchive.1.en.html#DESCRIPTION
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-repositories.5.scd#L8-L28
def package_folders(arch: Arch) -> dict[PackageFormat, str]:
    return {"deb": f"apt/pool/{ARCHES[arch]}", "rpm": f"rpm/{arch}", "apk": f"apk/{arch}"}
