"""Sign an entire tested matrix on a fresh runner. Never run kernel build code here."""

import argparse
import base64
import gzip
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from html import escape
from pathlib import Path
from string import Template
from typing import Final

from ci.downloads import PUBLIC_KEYS, bundle, key_fields
from ci.licenses import PROJECT
from ci.models import (
    Arch,
    BuildResult,
    Checkout,
    NetworkSizes,
    PackagedBuild,
    PackageFormat,
    ReleaseManifest,
    RepositoryManifest,
    SigningIdentity,
    SourceManifest,
    Toolchain,
)
from ci.naming import (
    ARCHES,
    FORMATS,
    NVIDIA_VERSION,
    PROJECT_NAME,
    homepage,
    kernel_abi,
    package_files,
    release_id,
)
from ci.package import ALPINE
from ci.plan import checkout
from ci.source import (
    NVIDIA_COMMIT,
    NVIDIA_PATCH,
    NVIDIA_SOURCE,
    SIGNERS,
    digest,
    linux_archive,
    nvidia_archive,
    source_hashes,
)
from ci.validation import boot_samples, check_config, check_kernel_sizes, network_text_delta

SITE: Final[Path] = Path("site")
ASSETS: Final[Path] = Path("assets")


# Pass argv directly. Let nonzero tool exits abort publication and preserve raw output when it
# becomes a signed file.
# https://docs.python.org/3.11/library/subprocess.html#subprocess.run
# https://docs.python.org/3.11/library/subprocess.html#subprocess.check_output
def run(*args: str | Path, cwd: Path | None = None) -> None:
    subprocess.run(args, check=True, cwd=cwd)


# Keep stdout as bytes. The same output can be archived, hashed or interpreted as machine-readable
# metadata.
# https://docs.python.org/3.11/library/subprocess.html#subprocess.check_output
def output(*args: str | Path, cwd: Path | None = None) -> bytes:
    return subprocess.check_output(args, cwd=cwd)


# Write exact bytes. Text mode can change line endings and invalidate checksums shared by
# different clients.
# https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.write_bytes
def save(path: Path, data: bytes) -> None:
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(data)


# APT separates pool paths from suite indexes and uses Debian architecture names. The RPM and APK
# clients resolve native architecture directories.
# https://manpages.debian.org/trixie/apt-utils/apt-ftparchive.1.en.html#DESCRIPTION
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-repositories.5.scd#L8-L28
def package_folders(arch: Arch) -> dict[PackageFormat, str]:
    return {"deb": f"apt/pool/{ARCHES[arch]}", "rpm": f"rpm/{arch}", "apk": f"apk/{arch}"}


# Treat downloaded artifacts as inputs. Bind their claims to the planner output and independently
# recheck source identities before any key import.
# https://github.com/actions/download-artifact/blob/9000827ccba6bdab643e8b6fd33ac0654aef8333/README.md#L73-L78
# https://docs.github.com/en/actions/reference/security/secure-use#using-third-party-actions
def collect() -> RepositoryManifest:
    source: Path = Path("out/source")
    plan: SourceManifest = json.loads((source / "manifest.json").read_text())
    if "EXPECTED_PLAN" in os.environ:
        expected: dict[str, object] = json.loads(os.environ["EXPECTED_PLAN"])
        if any(plan.get(key) != value for key, value in expected.items()):
            raise ValueError("Manifest differs from the original release plan")
    abi: str = release_id(plan["version"], plan["serial"], plan["identity"])
    if plan["abi"] != abi or plan["tag"] != f"v{abi}":
        raise ValueError("Inconsistent release name")
    if plan["google_tip"] not in plan["google"].values():
        raise ValueError("Google tip is outside the release plan")
    if plan["linux_signer"] not in SIGNERS:
        raise ValueError("Unrecognized kernel.org signer in manifest")
    archive: Path = linux_archive(source, plan)
    if source_hashes(archive) != plan["source_sha256"]:
        raise ValueError("Source archive or BBR patch differs from the prepared inputs")
    for path in (
        archive,
        archive.with_suffix(".sign"),
        source / "bbr.patch",
        nvidia_archive(source),
        NVIDIA_PATCH,
    ):
        shutil.copyfile(path, ASSETS / path.name)
    # Require each planned architecture and package format exactly once. Recompute the checks from
    # the logs and config, including the CPU fallback where required.
    # https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/run-job-variations#handling-failures
    # https://docs.python.org/3.11/library/json.html#json.loads
    results: list[PackagedBuild] = []
    for arch in ARCHES:
        for fmt, folder in package_folders(arch).items():
            label: str = f"{fmt}-{arch}"
            src: Path = Path("out") / label
            result: BuildResult = json.loads((src / "result.json").read_text())
            check_kernel_sizes(result)
            files: dict[str, str] = package_files(plan, fmt, arch)
            abi = kernel_abi(plan, fmt)
            samples: dict[str, dict[str, int]] = boot_samples(
                src, arch, fmt, abi, plan["bbr"]["name"]
            )
            config: Path = src / "kernel.config"
            toolchain: Toolchain = check_config(
                config.read_text(),
                arch,
                fmt,
                plan["bbr"],
                plan["llvm"],
                sources=result["toolchain"].get("network_cflags"),
            )
            if (
                {p.name for p in src.glob(f"*.{fmt}")} != set(files)
                or not (src / "modules.txt").is_file()
                or result["modules_sha256"] != digest(src / "modules.txt")
                or result["unsigned_sha256"] != {name: digest(src / name) for name in files}
                or result["identity"] != plan["identity"]
                or result.get("source_sha256") != plan["source_sha256"]
                or result["arch"] != arch
                or result["format"] != fmt
                or result["abi"] != abi
                or result.get("toolchain") != toolchain
                or result.get("boot_memory_kib") != samples["max"]
                or result.get("qemu64_memory_kib") != samples.get("qemu64")
                or result["ram_mib"] != (192 if fmt == "apk" else 512)
            ):
                raise ValueError(f"Incomplete or inconsistent artifact: {label}")
            # The Alpine size comparison depends on a different optimization flag. Keep that
            # evidence separate from driver checks on regular builds.
            # https://docs.kernel.org/kbuild/kbuild.html#kcflags
            if fmt == "apk":
                if "nvidia" in result or "amdgpu" in result:
                    raise ValueError("Unexpected GPU driver in Alpine build")
                sizes: NetworkSizes | None = result.get("network_text_bytes")
                if sizes is None or sizes["delta"] != network_text_delta(
                    sizes["-Os"], sizes["-O2"], toolchain["network_cflags"]
                ):
                    raise ValueError("Inconsistent network code size comparison")
            elif (
                "nvidia" not in result
                or result["nvidia"]["version"] != NVIDIA_VERSION
                or result["nvidia"]["commit"] != NVIDIA_COMMIT
                or result["nvidia"]["payload_bytes"] <= 0
            ):
                raise ValueError(f"Missing or inconsistent NVIDIA build: {label}")
            elif (
                "amdgpu" not in result
                or result["amdgpu"]["module_count"] < 2
                or not 0 < result["amdgpu"]["shared_drm_bytes"] < result["amdgpu"]["payload_bytes"]
            ):
                raise ValueError(f"Missing or inconsistent AMDGPU build: {label}")
            # Copy only plan-derived package and evidence paths. An unrelated file in a downloaded
            # artifact has no place in the signed repository.
            # https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.is_file
            dest: Path = SITE / folder
            dest.mkdir(parents=True)
            for name in files:
                shutil.copyfile(src / name, dest / name)
            packages: dict[str, str] = {f"{folder}/{name}": asset for name, asset in files.items()}
            # Boot checks above consume the original logs. Only CI needs those diagnostics.
            # https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts
            for name in ("kernel.config", "modules.txt"):
                shutil.copyfile(src / name, ASSETS / f"{label}-{name}")
            results.append({**result, "packages": packages})
    return {**plan, "builds": results}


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
        *(
            ASSETS / f"{fmt}-{arch}-{part}"
            for fmt in FORMATS
            for arch in ARCHES
            for part in ("kernel.config", "modules.txt")
        ),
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


# Parse GnuPG's colon records, including algorithm, curve and capabilities. The project accepts
# one usable Ed25519 signer so the fingerprint and actual signer agree.
# https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L128-L134
# https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L195-L211
# https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L250-L255
def signing_key(listing: str) -> str:
    rows: list[list[str]] = [line.split(":") for line in listing.splitlines()]
    secrets: list[list[str]] = [row for row in rows if row[0] in ("sec", "ssb")]
    if (
        len(secrets) != 1
        or len(secrets[0]) < 17
        or secrets[0][0] != "sec"
        or secrets[0][3] != "22"
        or "s" not in secrets[0][11]
        or "S" not in secrets[0][11]
        or "D" in secrets[0][11]
        or secrets[0][16] != "ed25519"
    ):
        raise ValueError("Expected one Ed25519 OpenPGP signing key without subkeys")
    # With subkeys excluded exactly one fpr record must identify the primary key in field 10.
    # https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L64-L65
    (fingerprint,) = (row[9] for row in rows if row[0] == "fpr")
    return fingerprint


# Derive public material from the actual private key and check the algorithm before publishing or
# pinning the resulting file.
# https://docs.openssl.org/3.5/man1/openssl-pkey/#output-options
def export_public(private: Path, public: Path, algorithm: str) -> None:
    run("openssl", "pkey", "-in", private, "-passin", "pass:", "-pubout", "-out", public)
    info: str = output("openssl", "pkey", "-pubin", "-in", public, "-text_pub", "-noout").decode()
    if algorithm not in info.splitlines():
        raise ValueError(f"Unexpected signing algorithm for {public.name}")


# Decode protected inputs strictly in the temporary signing home. Trial jobs generate disposable
# keys and then follow the same import and verification path.
# https://docs.python.org/3.11/library/base64.html#base64.b64decode
# https://docs.python.org/3.11/library/tempfile.html#tempfile.TemporaryDirectory
def prepare_keys(home: Path, secrets: dict[str, str] | None) -> tuple[SigningIdentity, Path, Path]:
    keys: Path = SITE / "keys"
    keys.mkdir()
    private: Path = home / "private"
    if secrets is not None:
        private.mkdir(mode=0o700)
        for name, value in secrets.items():
            path: Path = private / name
            path.write_bytes(base64.b64decode(value, validate=True))
            path.chmod(0o600)
    else:
        # Exercise exactly the same key generation and import as an offline release.
        run("sh", Path(__file__).with_name("new-keys.sh").resolve(), "--trial", "private", cwd=home)
    run("gpg", "--batch", "--import", private / "archive.secret")
    listing: str = output("gpg", "--batch", "--with-colons", "--list-secret-keys").decode()
    key: str = signing_key(listing)
    # Match the offline digest and export only the current self-signature after a renewal.
    # https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#USER_CONFIGURATION
    save(
        keys / "archive.asc",
        output(
            "gpg",
            "--no-emit-version",
            "--armor",
            "--export-options",
            "export-minimal",
            "--export",
            key,
        ),
    )
    ec: Path = private / "kvmnet.ec"
    pq: Path = private / "kvmnet.mldsa"
    export_public(ec, keys / "kvmnet.ec.pub", "ASN1 OID: secp384r1")
    export_public(pq, keys / "kvmnet.mldsa.pub", "ML-DSA-65 Public-Key:")
    # Report the primary key's actual expiration time (field seven), including after renewal.
    # https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L149-L153
    listing = output("gpg", "--batch", "--with-colons", "--list-keys", key).decode()
    (expires,) = (row.split(":")[6] for row in listing.splitlines() if row.startswith("pub:"))
    identity: SigningIdentity = {
        "gpg_expires": int(expires),
        "fingerprint": key,
        "keys": {name: digest(keys / name) for name in PUBLIC_KEYS},
    }
    # Bind the public fields once, immediately after export. Production must match all
    # three configured identities before making the first signature. The archive digest
    # follows the exported certificate on renewal without a fourth environment variable.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#vars-context
    # https://manpages.debian.org/trixie/gpg/gpg.1.en.html#export-minimal
    # https://docs.github.com/en/actions/reference/security/secure-use#use-secrets-for-sensitive-information
    # https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
    if secrets is not None and (
        key != os.environ["GPG_FINGERPRINT"]
        or identity["keys"]["kvmnet.ec.pub"] != os.environ["APK_PUBLIC_SHA256"]
        or identity["keys"]["kvmnet.mldsa.pub"] != os.environ["MLDSA_PUBLIC_SHA256"]
    ):
        raise ValueError("Release keys do not match the pinned identities")
    return identity, ec, pq


# Name both the detached signature and its exact input during verification to avoid inference from
# file extensions.
# https://manpages.debian.org/trixie/gpg/gpg.1.en.html#verify
def detached(path: Path, key: str, suffix: str = ".asc") -> None:
    sig: str = str(path) + suffix
    run(
        "gpg",
        "--batch",
        "--local-user",
        key,
        "--digest-algo",
        "SHA256",
        "--armor",
        "--output",
        sig,
        "--detach-sign",
        path,
    )
    run("gpg", "--batch", "--verify", sig, path)


# Build one Packages index per Debian architecture. Count actual Package fields, ignoring words in
# continuation lines and descriptions.
# https://manpages.debian.org/trixie/apt-utils/apt-ftparchive.1.en.html#DESCRIPTION
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#syntax-of-control-files
def apt(key: str) -> None:
    repo: Path = SITE / "apt"
    dist: Path = repo / "dists/stable"
    for arch in ARCHES.values():
        idx: Path = dist / f"main/binary-{arch}/Packages"
        data: bytes = output("apt-ftparchive", "-a", arch, "packages", f"pool/{arch}", cwd=repo)
        if sum(line.startswith(b"Package: ") for line in data.splitlines()) != 7:
            raise ValueError(f"APT package count for {arch}")
        save(idx, data)
        save(idx.with_suffix(".gz"), gzip.compress(data, mtime=0))
    # Generate Release after writing every index so the signed hashes cover both compressed and
    # uncompressed variants.
    # https://manpages.debian.org/trixie/apt-utils/apt-ftparchive.1.en.html#DESCRIPTION
    # https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
    args: list[str] = []
    for field, value in {
        "Origin": PROJECT_NAME,
        "Label": "kvmnet",
        "Suite": "stable",
        "Codename": "stable",
        "Architectures": "amd64 arm64",
        "Components": "main",
    }.items():
        args.extend(["-o", f"APT::FTPArchive::Release::{field}={value}"])
    release: Path = dist / "Release"
    save(release, output("apt-ftparchive", *args, "release", dist))
    # Produce detached and inline signatures over the same Release file. Verify both forms before
    # publishing.
    # https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
    # https://manpages.debian.org/trixie/gpg/gpg.1.en.html#verify
    detached(release, key, ".gpg")
    run(
        "gpg",
        "--batch",
        "--local-user",
        key,
        "--digest-algo",
        "SHA256",
        "--output",
        dist / "InRelease",
        "--clearsign",
        release,
    )
    run("gpg", "--batch", "--verify", dist / "InRelease")


# Use a private RPM database to check packages against just this release key. A trusted runner key
# must not make verification pass.
# https://rpm.org/docs/6.1.x/man/rpmkeys.8#OPTIONS
# https://dnf.readthedocs.io/en/latest/conf_ref.html#gpgcheck-label
def rpm(home: Path, key: str) -> None:
    db: Path = home / "rpmdb"
    db.mkdir()
    rpmkeys: list[str | Path] = ["rpmkeys", "--dbpath", db, "--define", "_keyring rpmdb"]
    run(*rpmkeys, "--import", SITE / "keys/archive.asc")
    for arch in ARCHES:
        repo: Path = SITE / "rpm" / arch
        # Select the full fingerprint and retain the signing macros used by the supported RPM
        # generations. Check each signed package before indexing it.
        # https://rpm.org/docs/6.1.x/man/rpmsign.1#CONFIGURATION
        # https://rpm.org/docs/6.1.x/man/rpmsign.1#OPERATIONS
        # https://rpm.org/docs/4.20.x/man/rpmsign.8.html#configuring-signing-keys
        for pkg in repo.glob("*.rpm"):
            run(
                "rpmsign",
                "--define",
                f"_openpgp_sign_id {key}",
                # RPM 4 reads only the GnuPG-specific macro. Pin both to the same key.
                "--define",
                f"_gpg_name {key}",
                "--define",
                "_openpgp_sign gpg",
                "--define",
                "__gpg /usr/bin/gpg",
                "--define",
                "_gpg_digest_algo sha256",
                "--addsign",
                pkg,
            )
            run(*rpmkeys, "--define", "_pkgverify_level all", "--checksig", pkg)
        # Generate repodata after signing changes the RPM bytes. DNF verifies repository metadata
        # separately from package signatures.
        # https://manpages.debian.org/trixie/createrepo-c/createrepo_c.8.en.html#OPTIONS
        # https://dnf.readthedocs.io/en/latest/conf_ref.html#repo-gpgcheck-label
        # --compress-type only affects additional metadata, not the primary index.
        run("createrepo_c", "--checksum", "sha256", "--general-compress-type", "gz", repo)
        detached(repo / "repodata/repomd.xml", key)


# Sign the v3 packages in isolation, index the final bytes and verify both package and index with
# the mounted public key.
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-adbsign.8.scd#L11-L22
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkndx.8.scd#L13-L45
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-verify.8.scd#L9-L21
def apk(ec: Path) -> None:
    # Only adbsign may read the unsigned mkpkg output checked by collect().
    # Reopen the result with the project public key before indexing it.
    public: Path = SITE / "keys/kvmnet.ec.pub"
    run(
        "docker",
        "run",
        "--rm",
        "--network=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-v",
        f"{(SITE / 'apk').resolve()}:/repo",
        "-v",
        f"{ec.resolve()}:/key:ro",
        "-v",
        f"{public.resolve()}:/public/kvmnet.ec.pub:ro",
        ALPINE,
        "sh",
        "-ec",
        """
        for dir in /repo/x86_64 /repo/aarch64; do
            cd "$dir"
            echo "Signing APK in $dir"
            apk adbsign --allow-untrusted --reset-signatures --sign-key /key ./*.apk
            echo "Verifying signed APK in $dir"
            apk verify --keys-dir /public ./*.apk
            echo "Creating signed index in $dir"
            apk mkndx --keys-dir /public --sign-key /key -o Packages.adb ./*.apk
        done
        """,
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


# Both signatures cover the identical sorted checksum file. ML-DSA consumes the message bytes
# directly with raw input mode.
# https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
# https://docs.openssl.org/3.5/man1/openssl-pkeyutl/#ml-dsa-44-ml-dsa-65-and-ml-dsa-87-algorithms
def sign_checksums(directory: Path, key: str, pq: Path) -> None:
    # Both detached signatures cover exactly the same bytes, including final RPM/APK signatures.
    sums: Path = directory / "SHA256SUMS"
    entries: Iterator[str] = (f"{digest(p)}  {p.name}\n" for p in sorted(directory.iterdir()))
    save(sums, "".join(entries).encode())
    detached(sums, key)
    signature: Path = directory / "SHA256SUMS.mldsa"
    run("openssl", "pkeyutl", "-sign", "-rawin", "-inkey", pq, "-in", sums, "-out", signature)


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
    template: Template = Template(
        Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    )
    return template.substitute(
        project=escape(PROJECT_NAME),
        tag=escape(plan["tag"]),
        guide=escape(f"{homepage()}/blob/{plan['commit']}/docs/signing.md"),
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
    shutil.copyfile("setup/install.sh", ASSETS / "install.sh")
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
    for name in (
        "manifest.json",
        "manifest.json.asc",
        "install.sh",
        "LICENSE",
        "SHA256SUMS",
        "SHA256SUMS.asc",
        "SHA256SUMS.mldsa",
    ):
        shutil.copyfile(ASSETS / name, SITE / name)
    # Leave space below the Pages limit for publishing overhead. The 950 MB threshold includes
    # source downloads.
    # https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits#usage-limits
    if sum(p.stat().st_size for p in SITE.rglob("*") if p.is_file()) > 950_000_000:
        raise ValueError("Repository exceeds Pages budget")
    print(json.dumps(manifest, indent=2))
    return manifest


# Remove private inputs from the environment before collection. Git subprocesses inherit it by
# default. Only the later signing step needs the encoded keys.
# https://docs.python.org/3.11/library/os.html#os.environ
# https://docs.python.org/3.11/library/subprocess.html#subprocess.run
# https://docs.github.com/en/actions/reference/security/secure-use#use-secrets-for-sensitive-information
def take_signing_keys(production: bool) -> dict[str, str] | None:
    variables: dict[str, str] = {
        "archive.secret": "RELEASE_GPG_B64",
        "kvmnet.ec": "RELEASE_APK_B64",
        "kvmnet.mldsa": "RELEASE_MLDSA_B64",
    }
    if production:
        return {name: os.environ.pop(variable) for name, variable in variables.items()}
    for variable in variables.values():
        os.environ.pop(variable, None)
    return None


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser()
    parser.add_argument("--production", action="store_true")
    options: argparse.Namespace = parser.parse_args()
    secrets: dict[str, str] | None = take_signing_keys(options.production)
    os.environ["LC_ALL"] = "C"
    SITE.mkdir()
    ASSETS.mkdir()
    plan: RepositoryManifest = collect()
    stage_sources(plan)
    # Keep agent state out of the runner's personal keyring. Stop the agent before the temporary
    # directory is removed, even if signing fails.
    # https://docs.python.org/3.11/library/tempfile.html#tempfile.TemporaryDirectory
    # https://manpages.debian.org/trixie/gpg/gpg.1.en.html#GNUPGHOME
    with tempfile.TemporaryDirectory() as tmp:
        home: Path = Path(tmp)
        os.environ["GNUPGHOME"] = tmp
        try:
            identity, ec, pq = prepare_keys(home, secrets)
            del secrets
            apt(identity["fingerprint"])
            rpm(home, identity["fingerprint"])
            apk(ec)
            publish_files(plan, identity, pq)
        finally:
            subprocess.run(["gpgconf", "--kill", "gpg-agent"])


if __name__ == "__main__":
    main()
