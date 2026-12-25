"""Public downloads for one signed release. Never archive a whole runner directory."""

import re
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from ci.models import Plan, SigningIdentity
from ci.naming import ARCHES, FORMATS, package_files

# Online installation uses just the script and the verification material. Keep native
# packages individually downloadable alongside the complete corresponding source.
# https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases#about-releases
# https://github.com/torvalds/linux/blob/v7.4/LICENSES/preferred/GPL-2.0#L153-L189
ASSET_NAME: Final = r"[a-zA-Z0-9_][a-zA-Z0-9_.+-]*"
PAYLOADS: Final[tuple[str, ...]] = ("install.sh", "source.tar")
SIGNATURES: Final[tuple[str, ...]] = ("SHA256SUMS", "SHA256SUMS.asc", "SHA256SUMS.mldsa")
PUBLIC_KEYS: Final[tuple[str, ...]] = ("archive.asc", "kvmnet.ec.pub", "kvmnet.mldsa.pub")
MANIFEST: Final = ("manifest.json", "manifest.json.asc")
VERIFICATION: Final = (*SIGNATURES, *PUBLIC_KEYS, *MANIFEST)

# Both the Pages writer and the read-back job use the same root files. The keys
# live under keys/ online and alongside the manifest in the CI artifacts.
# https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts
SITE_FILES: Final = (*MANIFEST, "install.sh", "LICENSE", *SIGNATURES)
EVIDENCE: Final = tuple(
    f"{fmt}-{arch}-{part}"
    for fmt in FORMATS
    for arch in ARCHES
    for part in ("kernel.config", "modules.txt")
)
PUBLISHER_FILES: Final = (*PAYLOADS, *VERIFICATION, "LICENSE")
TRIAL_FILES: Final = (*SITE_FILES, *PUBLIC_KEYS, "project-source.tar.gz", *EVIDENCE)


# Derive the offline set from the plan, never from files found in the signing workspace.
# https://docs.github.com/en/rest/releases/assets#upload-a-release-asset
def package_downloads(plan: Plan) -> list[str]:
    return [
        name
        for fmt in FORMATS
        for arch in ARCHES
        for name in package_files(plan, fmt, arch).values()
    ]


# upload-artifact fails on an empty match set, not on a missing individual file.
# Pass exact sibling paths so the common root stays assets/. The prefixed paths
# cannot equal the delimiter on a line of their own.
# https://github.com/actions/upload-artifact/blob/cf430e030ddbb5b0abf93d22962f4752f3646cd9/README.md#L149-L176
# https://github.com/actions/upload-artifact/blob/cf430e030ddbb5b0abf93d22962f4752f3646cd9/README.md#L213-L226
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#multiline-strings
def upload_paths(plan: Plan, output: Path) -> None:
    lines: list[str] = []
    publisher = (*PUBLISHER_FILES, *package_downloads(plan))
    for key, names in (("trial", TRIAL_FILES), ("publisher", publisher)):
        lines.append(f"{key}<<END_PATHS")
        for name in names:
            path = Path("assets") / name
            if not re.fullmatch(ASSET_NAME, name) or path.is_symlink() or not path.is_file():
                raise ValueError(f"Invalid {key} artifact input: {name}")
            lines.append(path.as_posix())
        lines.append("END_PATHS")
    with output.open("a", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")


# Publish the complete primary fingerprint as recommended by apt-secure and used by kernel.org.
# A new self-signature changes the exported file digest even when the fingerprint is stable.
# Pass only full hex values and a UTC date to both templates, never the signing environment.
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#REPOSITORY_CONFIGURATION
# https://www.kernel.org/category/signatures.html#important-fingerprints
# https://www.rfc-editor.org/rfc/rfc9580.html#section-5.5.4
# https://manpages.debian.org/trixie/gpg/gpg.1.en.html#export-minimal
# https://docs.python.org/3.11/library/datetime.html#datetime.datetime.fromtimestamp
def key_fields(identity: SigningIdentity) -> dict[str, str]:
    keys: dict[str, str] = identity["keys"]
    if (
        not re.fullmatch(r"[0-9A-F]{40}(?:[0-9A-F]{24})?", identity["fingerprint"])
        or set(keys) != set(PUBLIC_KEYS)
        or not all(re.fullmatch(r"[0-9a-f]{64}", value) for value in keys.values())
    ):
        raise ValueError("Invalid public signing identity")
    expires: datetime = datetime.fromtimestamp(identity["gpg_expires"], UTC)
    return {
        "gpg_fingerprint": identity["fingerprint"],
        "gpg_expiry": expires.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "archive_sha256": keys["archive.asc"],
        "apk_sha256": keys["kvmnet.ec.pub"],
        "mldsa_sha256": keys["kvmnet.mldsa.pub"],
    }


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
        match: re.Match[str] | None = re.fullmatch(rf"[0-9a-f]{{64}}  ({ASSET_NAME})", row)
        if not match or match[1] in names or match[1] in SIGNATURES:
            raise ValueError("Invalid signed checksum list")
        names.add(match[1])
    return names
