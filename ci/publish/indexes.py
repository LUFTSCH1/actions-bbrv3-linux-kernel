"""Create and verify the signed APT, RPM and APK indexes."""

import gzip
import os
from pathlib import Path

from ci.core.artifacts import ALPINE, SITE
from ci.core.naming import ARCHES, PROJECT_NAME
from ci.publish.keys import detached
from ci.publish.tools import output, run, save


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
