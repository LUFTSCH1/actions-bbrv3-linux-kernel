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
from pathlib import Path
from typing import Final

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
    SourceManifest,
    Toolchain,
)
from ci.naming import ARCHES, FORMATS, NVIDIA_VERSION, kernel_abi, package_files, release_id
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
from ci.validation import boot_samples, check_config, network_text_delta

SITE: Final[Path] = Path("site")
ASSETS: Final[Path] = Path("assets")


def run(*args: str | Path, cwd: Path | None = None) -> None:
    subprocess.run(args, check=True, cwd=cwd)


def output(*args: str | Path, cwd: Path | None = None) -> bytes:
    return subprocess.check_output(args, cwd=cwd)


def save(path: Path, data: bytes) -> None:
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(data)


def package_folders(arch: Arch) -> dict[PackageFormat, str]:
    return {"deb": f"apt/pool/{ARCHES[arch]}", "rpm": f"rpm/{arch}", "apk": f"apk/{arch}"}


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
    results: list[PackagedBuild] = []
    for arch in ARCHES:
        for fmt, folder in package_folders(arch).items():
            label: str = f"{fmt}-{arch}"
            src: Path = Path("out") / label
            result: BuildResult = json.loads((src / "result.json").read_text())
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
            dest: Path = SITE / folder
            dest.mkdir(parents=True)
            for name in files:
                shutil.copyfile(src / name, dest / name)
            packages: dict[str, str] = {f"{folder}/{name}": asset for name, asset in files.items()}
            evidence: list[str] = ["boot.log", "kernel.config"]
            if "qemu64" in samples:
                evidence.append("boot-qemu64.log")
            if fmt != "apk":
                evidence.append("boot-amdgpu.log")
            for name in evidence:
                shutil.copyfile(src / name, ASSETS / f"{label}-{name}")
            results.append({**result, "packages": packages})
    return {**plan, "builds": results}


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
    archive: Path = linux_archive(ASSETS, plan)
    files: list[Path] = [
        snapshot,
        archive,
        archive.with_suffix(".sign"),
        ASSETS / "bbr.patch",
        ASSETS / NVIDIA_SOURCE,
        ASSETS / NVIDIA_PATCH.name,
        *(ASSETS / f"{fmt}-{arch}-kernel.config" for fmt in FORMATS for arch in ARCHES),
    ]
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
            "<p>Original archives, applied patches, build scripts and final configurations. "
            'Verify the files against the signed <a href="../SHA256SUMS">SHA256SUMS</a>.</p>'
            f"<ul>{links}</ul>"
        ).encode(),
    )


def signing_key(listing: str) -> str:
    rows: list[list[str]] = [line.split(":") for line in listing.splitlines()]
    secrets: list[list[str]] = [row for row in rows if row[0] in ("sec", "ssb")]
    # GnuPG --with-colons fields 4, 12 and 17 are algorithm, capabilities and curve.
    if (
        len(secrets) != 1
        or len(secrets[0]) < 17
        or secrets[0][0] != "sec"
        or secrets[0][3] != "22"
        or "s" not in secrets[0][11]
        or secrets[0][16] != "ed25519"
    ):
        raise ValueError("Expected one Ed25519 OpenPGP signing key without subkeys")
    (fingerprint,) = (row[9] for row in rows if row[0] == "fpr")
    return fingerprint


def export_public(private: Path, public: Path, algorithm: str) -> None:
    run("openssl", "pkey", "-in", private, "-passin", "pass:", "-pubout", "-out", public)
    info: str = output("openssl", "pkey", "-pubin", "-in", public, "-text_pub", "-noout").decode()
    if algorithm not in info.splitlines():
        raise ValueError(f"Unexpected signing algorithm for {public.name}")


def prepare_keys(home: Path, production: bool) -> tuple[str, Path, Path]:
    keys: Path = SITE / "keys"
    keys.mkdir()
    private: Path = home / "private"
    if production:
        private.mkdir(mode=0o700)
        for name, variable in (
            ("archive.secret", "RELEASE_GPG_B64"),
            ("kvmnet.ec", "RELEASE_APK_B64"),
            ("kvmnet.mldsa", "RELEASE_MLDSA_B64"),
        ):
            path: Path = private / name
            path.write_bytes(base64.b64decode(os.environ.pop(variable), validate=True))
            path.chmod(0o600)
    else:
        # Exercise exactly the same key generation and import as an offline release.
        run("sh", Path(__file__).with_name("new-keys.sh").resolve(), "--trial", "private", cwd=home)
    run("gpg", "--batch", "--import", private / "archive.secret")
    listing: str = output("gpg", "--batch", "--with-colons", "--list-secret-keys").decode()
    key: str = signing_key(listing)
    save(keys / "archive.asc", output("gpg", "--no-emit-version", "--armor", "--export", key))
    ec: Path = private / "kvmnet.ec"
    pq: Path = private / "kvmnet.mldsa"
    export_public(ec, keys / "kvmnet.ec.pub", "ASN1 OID: secp384r1")
    export_public(pq, keys / "kvmnet.mldsa.pub", "ML-DSA-65 Public-Key:")
    if production and (
        key != os.environ["GPG_FINGERPRINT"]
        or digest(keys / "kvmnet.ec.pub") != os.environ["APK_PUBLIC_SHA256"]
        or digest(keys / "kvmnet.mldsa.pub") != os.environ["MLDSA_PUBLIC_SHA256"]
    ):
        raise ValueError("Release keys do not match the pinned identities")
    return key, ec, pq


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


def apt(key: str) -> None:
    repo: Path = SITE / "apt"
    dist: Path = repo / "dists/stable"
    for arch in ARCHES.values():
        idx: Path = dist / f"main/binary-{arch}/Packages"
        data: bytes = output("apt-ftparchive", "-a", arch, "packages", f"pool/{arch}", cwd=repo)
        if data.count(b"Package: ") != 7:
            raise ValueError(f"APT package count for {arch}")
        save(idx, data)
        save(idx.with_suffix(".gz"), gzip.compress(data, mtime=0))
    args: list[str] = []
    for field, value in {
        "Origin": "actions-bbrv3-linux-kernel",
        "Label": "kvmnet",
        "Suite": "stable",
        "Codename": "stable",
        "Architectures": "amd64 arm64",
        "Components": "main",
    }.items():
        args.extend(["-o", f"APT::FTPArchive::Release::{field}={value}"])
    release: Path = dist / "Release"
    save(release, output("apt-ftparchive", *args, "release", dist))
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


def rpm(home: Path, key: str) -> None:
    db: Path = home / "rpmdb"
    db.mkdir()
    rpmkeys: list[str | Path] = ["rpmkeys", "--dbpath", db, "--define", "_keyring rpmdb"]
    run(*rpmkeys, "--import", SITE / "keys/archive.asc")
    for arch in ARCHES:
        repo: Path = SITE / "rpm" / arch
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
        # --compress-type only affects additional metadata, not the primary index.
        run("createrepo_c", "--checksum", "sha256", "--general-compress-type", "gz", repo)
        detached(repo / "repodata/repomd.xml", key)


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


def package_assets(plan: RepositoryManifest, key: str) -> None:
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
        dest: Path = ASSETS / name
        shutil.copyfile(SITE / path, dest)
        if dest.suffix == ".deb":
            detached(dest, key)


def sign_checksums(directory: Path, key: str, pq: Path) -> None:
    # Both detached signatures cover exactly the same bytes, including final RPM/APK signatures.
    sums: Path = directory / "SHA256SUMS"
    entries: Iterator[str] = (f"{digest(p)}  {p.name}\n" for p in sorted(directory.iterdir()))
    save(sums, "".join(entries).encode())
    detached(sums, key)
    signature: Path = directory / "SHA256SUMS.mldsa"
    run("openssl", "pkeyutl", "-sign", "-rawin", "-inkey", pq, "-in", sums, "-out", signature)


def publish_files(plan: RepositoryManifest, key: str, pq: Path) -> ReleaseManifest:
    for path in (SITE / "keys").iterdir():
        shutil.copyfile(path, ASSETS / path.name)
    # Bind repository index roots as well as individually downloadable release assets.
    roots: list[str] = [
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
    manifest: ReleaseManifest = {
        **plan,
        "fingerprint": key,
        "keys": {p.name: digest(p) for p in (SITE / "keys").iterdir()},
        "repository_sha256": {name: digest(SITE / name) for name in roots},
    }
    package_assets(plan, key)
    shutil.copyfile(PROJECT, ASSETS / "LICENSE")
    shutil.copyfile("setup/install.sh", ASSETS / "install.sh")
    save(ASSETS / "manifest.json", (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())
    detached(ASSETS / "manifest.json", key)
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
    save(
        SITE / "index.html",
        (
            '<!doctype html><meta charset="utf-8"><title>actions-bbrv3-linux-kernel</title>'
            f'<h1>actions-bbrv3-linux-kernel {plan["tag"]}</h1><a href="manifest.json">Manifest</a> · '
            '<a href="LICENSE">Project license</a> · <a href="source/">Corresponding source</a> · '
            '<a href="SHA256SUMS">SHA-256</a> · <a href="SHA256SUMS.asc">OpenPGP</a>'
            ' · <a href="SHA256SUMS.mldsa">ML-DSA-65</a>'
        ).encode(),
    )
    if sum(p.stat().st_size for p in SITE.rglob("*") if p.is_file()) > 950_000_000:
        raise ValueError("Repository exceeds Pages budget")
    print(json.dumps(manifest, indent=2))
    return manifest


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser()
    parser.add_argument("--production", action="store_true")
    options: argparse.Namespace = parser.parse_args()
    os.environ["LC_ALL"] = "C"
    SITE.mkdir()
    ASSETS.mkdir()
    plan: RepositoryManifest = collect()
    stage_sources(plan)
    with tempfile.TemporaryDirectory() as tmp:
        home: Path = Path(tmp)
        os.environ["GNUPGHOME"] = tmp
        try:
            key, ec, pq = prepare_keys(home, options.production)
            apt(key)
            rpm(home, key)
            apk(ec)
            publish_files(plan, key, pq)
        finally:
            subprocess.run(["gpgconf", "--kill", "gpg-agent"])


if __name__ == "__main__":
    main()
