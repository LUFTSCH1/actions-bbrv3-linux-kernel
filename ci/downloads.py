"""Public downloads for one signed release. Never archive a whole runner directory."""

import re
import tarfile
from pathlib import Path
from typing import Final

# Online installation uses just the script and the verification material. Keep native
# packages individually downloadable alongside the complete corresponding source.
# https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases#about-releases
# https://github.com/torvalds/linux/blob/v7.4/LICENSES/preferred/GPL-2.0#L153-L189
PAYLOADS: Final[tuple[str, ...]] = ("install.sh", "source.tar")
SIGNATURES: Final[tuple[str, ...]] = ("SHA256SUMS", "SHA256SUMS.asc", "SHA256SUMS.mldsa")
VERIFICATION: Final[tuple[str, ...]] = (
    *SIGNATURES,
    "archive.asc",
    "kvmnet.ec.pub",
    "kvmnet.mldsa.pub",
    "manifest.json",
    "manifest.json.asc",
)


# Only synthetic regular-file entries are allowed. Keep UIDs, modes and timestamps independent
# of the runner and stream the already compressed inputs without a second compression pass.
# https://docs.python.org/3.11/library/tarfile.html#tarfile.TarFile.addfile
# https://docs.python.org/3.11/library/tarfile.html#tarfile.TarInfo
# https://reproducible-builds.org/docs/archives/#file-ordering
def bundle(target: Path, files: dict[str, Path], serial: int) -> None:
    with tarfile.open(target, "x") as archive:
        for name, path in sorted(files.items()):
            if (
                not name
                or name != Path(name).as_posix()
                or name.startswith(("/", "-"))
                or ".." in Path(name).parts
                or path.is_symlink()
                or not path.is_file()
            ):
                raise ValueError(f"Invalid release member: {name}")
            header: tarfile.TarInfo = tarfile.TarInfo(name)
            header.size = path.stat().st_size
            header.mtime = serial
            with path.open("rb") as stream:
                archive.addfile(header, stream)


# Match the text-mode sha256sum output produced by the signing job. Duplicates make the digest
# for a download ambiguous. No signed entry may name a path outside the flat staging directory.
# https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
def signed_names(directory: Path) -> set[str]:
    names: set[str] = set()
    for row in (directory / "SHA256SUMS").read_text(encoding="ascii").splitlines():
        match: re.Match[str] | None = re.fullmatch(
            r"[0-9a-f]{64}  ([a-zA-Z0-9_][a-zA-Z0-9_.+-]*)", row
        )
        if not match or match[1] in names or match[1] in SIGNATURES:
            raise ValueError("Invalid signed checksum list")
        names.add(match[1])
    return names
