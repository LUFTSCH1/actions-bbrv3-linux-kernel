"""Public downloads for one signed release. Never archive a whole runner directory."""

import re
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from string import Template
from typing import Final

from ci.core.artifacts import ASSETS, digest, package_folders
from ci.core.models import (
    Arch,
    PackageFormat,
    Plan,
    ReleaseManifest,
    RepositoryManifest,
    SigningIdentity,
)
from ci.core.naming import (
    ARCHES,
    FORMATS,
    download_name,
    homepage,
    package_arch,
    package_files,
    package_names,
)
from ci.publish import TEMPLATES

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
def package_matrix(plan: Plan) -> dict[tuple[PackageFormat, Arch], dict[str, str]]:
    return {
        (fmt, arch): {
            f"{package_folders(arch)[fmt]}/{name}": asset
            for name, asset in package_files(plan, fmt, arch).items()
        }
        for fmt in FORMATS
        for arch in ARCHES
    }


# Release assets share one flat namespace, including APKs from separate repositories.
# https://docs.github.com/en/rest/releases/assets#upload-a-release-asset
def package_downloads(plan: Plan) -> list[str]:
    return [name for row in package_matrix(plan).values() for name in row.values()]


# Both the signer and the independent read-back job resolve native paths to Release
# assets. A dict alone could hide a duplicate matrix row or a repeated destination.
# https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts
# https://docs.github.com/en/rest/releases/assets#upload-a-release-asset
def repository_packages(plan: RepositoryManifest) -> dict[str, str]:
    expected = package_matrix(plan)
    actual = {(b["format"], b["arch"]): b["packages"] for b in plan["builds"]}
    if actual != expected or len(actual) != len(plan["builds"]):
        raise ValueError("Package paths differ from the planned matrix")
    paths = {path: name for row in expected.values() for path, name in row.items()}
    if len(set(paths.values())) != sum(map(len, expected.values())):
        raise ValueError("Expected distinct package files for the entire matrix")
    return paths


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
            path = ASSETS / name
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


# Derive the public package list from the plan, never from a staging directory or glob.
# Extra signing inputs (e.g. a configuration served by Pages) are not release downloads.
# https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases#about-releases
# https://cli.github.com/manual/gh_release_create#options
def release_assets(directory: Path, output: Path, plan: ReleaseManifest) -> list[Path]:
    names: set[str] = signed_names(directory)
    # A signed list alone does not guarantee that all six builds supplied their final Kconfig
    # and inventory. Require both even though they travel inside the source download.
    # https://docs.kernel.org/kbuild/kbuild.html#modules-builtin
    # https://github.com/torvalds/linux/blob/v7.4/LICENSES/preferred/GPL-2.0#L153-L189
    if missing := set(EVIDENCE) - names:
        raise ValueError(f"Missing release attachments: {sorted(missing)}")
    packages = package_downloads(plan)
    payloads = [*PAYLOADS, *packages]
    required = {*PUBLISHER_FILES, *packages}
    paths: list[Path] = list(directory.iterdir())
    complete: set[str] = names.union(SIGNATURES)
    # Full offline verification follows every signed package name. Reject even a signed
    # extra package if the plan has no matching download. The signing job has all inputs,
    # while the publisher receives only the selected subset and the Pages license.
    # https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts
    if (
        len(set(packages)) != len(packages)
        or {n for n in names if n.endswith((".deb", ".rpm", ".apk"))} != set(packages)
        or not required <= complete
        or {p.name for p in paths} not in (complete, required)
        or any(p.is_symlink() or not p.is_file() for p in paths)
    ):
        raise ValueError("Release assets differ from the signed checksum list")
    # The signed manifest supplies the displayed digests. Check them against the exact files
    # entering this tag's verification bundle, independently of the current Pages deployment.
    # https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
    if plan["keys"] != {name: digest(directory / name) for name in PUBLIC_KEYS}:
        raise ValueError("Public keys differ from the release manifest")
    verification: Path = output / "verification.tar"
    bundle(verification, {name: directory / name for name in VERIFICATION}, plan["serial"])
    return [*(directory / name for name in payloads), verification]


# Link to this tag's download URLs. A latest-release link in an older release could mix
# incompatible ABIs. Group the split packages by installation choice, keeping shared DRM
# separate so users installing both GPU stacks download it once.
# https://docs.github.com/en/rest/releases/assets#get-a-release-asset
# https://docs.github.com/en/get-started/writing-on-github/working-with-advanced-formatting/organizing-information-with-tables#creating-a-table
def package_table(plan: ReleaseManifest, base: str) -> str:
    groups: tuple[dict[str, str], ...] = (
        {"image": "镜像", "meta": "跟踪包"},
        {"drm": "DRM"},
        {"nvidia": "模块", "nvidia-meta": "跟踪包"},
        {"amdgpu": "模块", "amdgpu-meta": "跟踪包"},
    )
    rows: list[str] = []
    for fmt in FORMATS:
        names = package_names(plan["abi"], fmt)
        for arch in ARCHES:
            machine = package_arch(fmt, arch)
            cells: list[str] = [fmt.upper(), machine]
            for group in groups:
                links: list[str] = [
                    f"[{label}]({base}/{download_name(plan, fmt, arch, role)})"
                    for role, label in group.items()
                    if role in names
                ]
                cells.append(" · ".join(links) or "—")
            rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows)


# Publish one stable path in both the Release and Pages templates. Each caller pins
# the link to the checkout that produced the packages, even if main reorganizes its docs.
# https://docs.github.com/en/repositories/working-with-files/using-files/getting-permanent-links-to-files#press-y-to-permalink-to-a-file-in-a-specific-commit
VERIFICATION_GUIDE: Final = "docs/install/verify.md#验证下载"


# Link to the exact instructions used by this build, even in previews before the tag exists.
# Strict substitution catches unknown fields. Keep both planner markers outside the template.
# https://docs.github.com/en/repositories/working-with-files/using-files/getting-permanent-links-to-files#press-y-to-permalink-to-a-file-in-a-specific-commit
# https://docs.python.org/3.11/library/string.html#template-strings
def release_notes(plan: ReleaseManifest) -> str:
    template: Template = Template((TEMPLATES / "release.md").read_text(encoding="utf-8"))
    base: str = f"{homepage()}/releases/download/{plan['tag']}"
    body: str = template.substitute(
        tag=plan["tag"],
        packages=package_table(plan, base),
        repo=homepage().removeprefix("https://github.com/"),
        commit=plan["commit"],
        guide=VERIFICATION_GUIDE,
        **key_fields(plan),
    )
    return (
        f"{body}\n<!-- kvmnet-gpg-expires:{plan['gpg_expires']} -->\n"
        f"<!-- kvmnet:{plan['identity']} -->\n"
    )
