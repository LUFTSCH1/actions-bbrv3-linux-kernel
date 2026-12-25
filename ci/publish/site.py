"""Stage corresponding source and the signed public repository."""

import json
import shutil
from html import escape
from pathlib import Path
from string import Template

from ci.core.artifacts import ASSETS, ROOT, SITE, digest, package_folders
from ci.core.models import (
    Checkout,
    ReleaseManifest,
    RepositoryManifest,
    SigningIdentity,
    SourceManifest,
)
from ci.core.naming import ARCHES, PROJECT_NAME, homepage, package_files
from ci.publish import TEMPLATES
from ci.publish.downloads import (
    EVIDENCE,
    PUBLIC_KEYS,
    SITE_FILES,
    VERIFICATION_GUIDE,
    bundle,
    key_fields,
)
from ci.publish.keys import detached, sign_checksums
from ci.publish.tools import run, save
from ci.upstream.archives import NVIDIA_PATCH, NVIDIA_SOURCE, linux_archive
from ci.upstream.licenses import PROJECT
from ci.upstream.planning import checkout


# The source offer includes the scripts, input archives, applied patches and final Kconfig
# for each target. Enumerate them from the plan so a missing copy cannot shrink the check.
# https://github.com/torvalds/linux/blob/v7.4/LICENSES/preferred/GPL-2.0#L153-L189
def source_files(plan: SourceManifest) -> list[Path]:
    archive: Path = linux_archive(ASSETS, plan)
    return [
        ASSETS / "project-source.tar.gz",
        archive,
        archive.with_suffix(".sign"),
        ASSETS / "bbr.patch",
        ASSETS / NVIDIA_SOURCE,
        ASSETS / NVIDIA_PATCH.name,
        *(ASSETS / name for name in EVIDENCE),
    ]


# GPLv2 section 3 permits equivalent source access alongside binary downloads. Include the exact
# tracked build scripts, source archives and applied changes on both channels.
# https://www.gnu.org/licenses/old-licenses/gpl-2.0.en.html#SEC3
# https://git-scm.com/docs/git-archive.html#_description
def stage_sources(plan: SourceManifest) -> None:
    """Offer the corresponding source beside both binary download paths."""
    project: Checkout = checkout()
    if project["commit"] != plan["commit"] or project["object_format"] != plan["object_format"]:
        raise ValueError("Project source differs from the release plan")
    # Archive the committed tree. The signing workspace also contains
    # downloaded artifacts that do not belong in the project sources.
    snapshot: Path = ASSETS / "project-source.tar.gz"
    run(
        "git",
        "archive",
        "--format=tar.gz",
        "--prefix=project/",
        f"--output={snapshot}",
        project["commit"],
    )
    files: list[Path] = source_files(plan)
    directory: Path = SITE / "source"
    directory.mkdir()
    for path in files:
        shutil.copyfile(path, directory / path.name)
    links: str = "".join(f'<li><a href="{path.name}">{path.name}</a></li>' for path in files)
    save(
        directory / "index.html",
        (
            '<!doctype html><meta charset="utf-8"><title>Corresponding source</title>'
            f"<h1>Corresponding source for {plan['tag']}</h1>"
            "<p>Original archives, patches, build scripts, configurations and module lists. "
            'Verify the files against the signed <a href="../SHA256SUMS">SHA256SUMS</a>.</p>'
            f"<ul>{links}</ul>"
        ).encode(),
    )


# Keep all native packages directly downloadable. Like Debian's image team, sign a common
# checksum list for offline verification. Native APT clients still authenticate InRelease.
# https://www.debian.org/CD/verify
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
def package_assets(plan: RepositoryManifest) -> None:
    # APK uses the same basename in separate architecture directories. Release
    # assets share one directory, so every attachment names its architecture.
    packages: dict[str, str] = {
        path: name for build in plan["builds"] for path, name in build["packages"].items()
    }
    expected: dict[str, str] = {
        f"{folder}/{name}": asset
        for arch in ARCHES
        for fmt, folder in package_folders(arch).items()
        for name, asset in package_files(plan, fmt, arch).items()
    }
    if packages != expected or len(set(packages.values())) != len(expected):
        raise ValueError("Expected distinct package files for the entire matrix")
    for path, name in packages.items():
        shutil.copyfile(SITE / path, ASSETS / name)


# GPLv2 section 3 allows equivalent access at the binary download site. Our release policy
# requires byte-identical downloads on Pages and Releases, including the build scripts.
# https://github.com/torvalds/linux/blob/v7.4/LICENSES/preferred/GPL-2.0#L153-L189
# https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
def source_checksums(plan: SourceManifest) -> dict[str, str]:
    checks: dict[str, str] = {}
    for asset in source_files(plan):
        name: str = f"source/{asset.name}"
        checks[name] = digest(asset)
        if digest(SITE / name) != checks[name]:
            raise ValueError(f"Corresponding source differs from release asset: {name}")
    return checks


# Keep all links to live repository files relative for project Pages and custom domains.
# Escape the project metadata and reject missing template fields before signing the page.
# https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages#types-of-github-pages-sites
# https://docs.python.org/3.11/library/html.html#html.escape
# https://docs.python.org/3.11/library/string.html#template-strings
def index_page(plan: RepositoryManifest, identity: SigningIdentity) -> str:
    template: Template = Template((TEMPLATES / "index.html").read_text(encoding="utf-8"))
    return template.substitute(
        project=escape(PROJECT_NAME),
        tag=escape(plan["tag"]),
        guide=escape(f"{homepage()}/blob/{plan['commit']}/{VERIFICATION_GUIDE}"),
        **key_fields(identity),
    )


# Record the repository roots checked by each native client and the exact public keys in the
# manifest before computing release checksums.
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
# https://dnf.readthedocs.io/en/latest/conf_ref.html#repo-gpgcheck-label
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkndx.8.scd#L13-L45
def publish_files(plan: RepositoryManifest, identity: SigningIdentity, pq: Path) -> ReleaseManifest:
    key: str = identity["fingerprint"]
    # The entire site is deployed. Refuse unexpected files even if the release archive would
    # have omitted them. The three exports are the only public files allowed in keys/.
    # https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages#configuring-the-upload-pages-artifact-action
    keys: Path = SITE / "keys"
    if {p.name for p in keys.iterdir()} != set(PUBLIC_KEYS):
        raise ValueError("Unexpected public key files")
    for name in PUBLIC_KEYS:
        path: Path = keys / name
        if path.is_symlink() or not path.is_file() or digest(path) != identity["keys"][name]:
            raise ValueError(f"Invalid public key file: {name}")
        shutil.copyfile(path, ASSETS / name)
    # Render before hashing the site. Both landing pages are covered by the signed manifest,
    # so the deployment check also detects stale keys or links on the live page.
    # https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
    save(SITE / "index.html", index_page(plan, identity).encode())
    roots: list[str] = [
        "index.html",
        "source/index.html",
        "apt/dists/stable/InRelease",
        "apt/dists/stable/Release",
        "apt/dists/stable/Release.gpg",
    ]
    for arch in ARCHES:
        roots.extend(
            [
                f"rpm/{arch}/repodata/repomd.xml",
                f"rpm/{arch}/repodata/repomd.xml.asc",
                f"apk/{arch}/Packages.adb",
            ]
        )
    # Include the files fetched after the signed roots. createrepo_c chooses the compression
    # and checksum prefixes. Derive these names from its output instead of assuming gzip.
    # https://manpages.debian.org/trixie/createrepo-c/createrepo_c.8.en.html#OPTIONS
    # https://manpages.debian.org/trixie/apt-utils/apt-ftparchive.1.en.html#DESCRIPTION
    indexes: set[str] = set(roots)
    for pattern in ("apt/dists/**/*", "rpm/*/repodata/*"):
        indexes.update(p.relative_to(SITE).as_posix() for p in SITE.glob(pattern) if p.is_file())
    manifest: ReleaseManifest = {
        **plan,
        **identity,
        "repository_sha256": {
            **{name: digest(SITE / name) for name in sorted(indexes)},
            **source_checksums(plan),
        },
    }
    # Serialize the manifest once and sign those bytes. Finish copying all release assets before
    # enumerating them for SHA256SUMS.
    # https://docs.python.org/3.11/library/json.html#json.dumps
    # https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
    package_assets(plan)
    shutil.copyfile(PROJECT, ASSETS / "LICENSE")
    shutil.copyfile(ROOT / "setup/install.sh", ASSETS / "install.sh")
    save(ASSETS / "manifest.json", (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())
    detached(ASSETS / "manifest.json", key)
    # GitHub's automatic tag snapshots omit Linux and the driver sources. Keep the complete
    # source offer beside each historical binary release, independent of the live Pages site.
    # https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases#about-releases
    # https://github.com/torvalds/linux/blob/v7.4/LICENSES/preferred/GPL-2.0#L153-L189
    sources: dict[str, Path] = {f"source/{p.name}": p for p in source_files(plan)}
    sources["source/LICENSE"] = ASSETS / "LICENSE"
    bundle(ASSETS / "source.tar", sources, plan["serial"])
    sign_checksums(ASSETS, key, pq)
    for name in SITE_FILES:
        shutil.copyfile(ASSETS / name, SITE / name)
    # Leave space below the Pages limit for publishing overhead. The 950 MB threshold includes
    # source downloads.
    # https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits#usage-limits
    if sum(p.stat().st_size for p in SITE.rglob("*") if p.is_file()) > 950_000_000:
        raise ValueError("Repository exceeds Pages budget")
    print(json.dumps(manifest, indent=2))
    return manifest
