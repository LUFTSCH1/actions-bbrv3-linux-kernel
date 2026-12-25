"""Create and verify the signed APT, RPM and APK indexes."""

import gzip
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from ci.core.artifacts import ALPINE, SITE
from ci.core.models import Arch, RepositoryManifest
from ci.core.naming import ARCHES, PROJECT_NAME, native_filename, package_names, package_version
from ci.publish.keys import detached
from ci.publish.tools import output, run, save


# Policy §5.1 uses empty lines between stanzas, case-insensitive field names and
# indented continuations. Inspect the scalar fields of apt-ftparchive output only.
# A repeated package can hide a missing one in a count. Match each planned name once
# and bind the index to the original DEB bytes before signing the Release file.
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#syntax-of-control-files
# https://wiki.debian.org/DebianRepository/Format#Filename
# https://wiki.debian.org/DebianRepository/Format#Size.2C_MD5sum.2C_SHA1.2C_SHA256.2C_SHA512
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
def check_apt_index(plan: RepositoryManifest, arch: Arch, data: bytes) -> None:
    machine = ARCHES[arch]
    (build,) = (b for b in plan["builds"] if b["format"] == "deb" and b["arch"] == arch)
    pending = set(package_names(plan["abi"], "deb").values())
    scalars = {"package", "architecture", "version", "filename", "size", "sha256"}
    for stanza in data.decode("utf-8").rstrip("\n").split("\n\n"):
        fields: dict[str, str] = {}
        field = ""
        for line in stanza.split("\n"):
            if line.startswith((" ", "\t")):
                if not field or field in scalars:
                    raise ValueError(f"Invalid APT continuation for {machine}: {field}")
                continue
            field, sep, value = line.partition(":")
            field = field.lower()
            if not sep or not field or field in fields:
                raise ValueError(f"Invalid APT field for {machine}: {field}")
            fields[field] = value.strip(" \t")
        name = fields.get("package", "")
        if name not in pending:
            raise ValueError(f"Unexpected or repeated APT package for {machine}: {name}")
        pending.remove(name)
        filename = native_filename(plan, "deb", arch, name)
        relative = f"pool/{machine}/{filename}"
        if (
            fields.get("architecture") != machine
            or fields.get("version") != package_version(plan, "deb")
            or fields.get("filename") != relative
            or fields.get("size") != str((SITE / "apt" / relative).stat().st_size)
            or fields.get("sha256") != build["unsigned_sha256"][filename]
        ):
            raise ValueError(f"APT index differs from build for {machine}: {name}")
    if pending:
        raise ValueError(f"Missing APT packages for {machine}: {sorted(pending)}")


# Write one index per native Debian architecture, using the same map for Release.
# https://manpages.debian.org/trixie/apt-utils/apt-ftparchive.1.en.html#DESCRIPTION
def apt(plan: RepositoryManifest, key: str) -> None:
    repo: Path = SITE / "apt"
    dist: Path = repo / "dists/stable"
    for native, arch in ARCHES.items():
        idx: Path = dist / f"main/binary-{arch}/Packages"
        data: bytes = output("apt-ftparchive", "-a", arch, "packages", f"pool/{arch}", cwd=repo)
        check_apt_index(plan, native, data)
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
        "Architectures": " ".join(ARCHES.values()),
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
        for dir do
            cd "$dir"
            echo "Signing APK in $dir"
            apk adbsign --allow-untrusted --reset-signatures --sign-key /key ./*.apk
            echo "Verifying signed APK in $dir"
            apk verify --keys-dir /public ./*.apk
            echo "Creating signed index in $dir"
            apk mkndx --keys-dir /public --sign-key /key -o Packages.adb ./*.apk
        done
        """,
        # With sh -c the first operand is $0. Pass architectures separately as "$@"
        # so the loop sees the same targets as the build and collection phases.
        # https://pubs.opengroup.org/onlinepubs/9799919799/utilities/sh.html#tag_20_110_05
        # https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_09_04_03
        "sign-apk",
        *(f"/repo/{arch}" for arch in ARCHES),
    )


# createrepo_c names the primary, file lists and other metadata in repomd.xml.
# Take the paths from the signed index so compression changes or optional records
# work without admitting unrelated files under repodata/. Read only local names.
# https://github.com/rpm-software-management/createrepo_c/blob/7085e047dc9f58a1de6ee6f3faf733826e60b963/src/createrepo_c.c#L1761-L1766
# https://github.com/rpm-software-management/createrepo_c/blob/7085e047dc9f58a1de6ee6f3faf733826e60b963/src/xml_dump_repomd.c#L76-L84
# https://docs.python.org/3.11/library/xml.etree.elementtree.html#supported-xpath-syntax
def rpm_metadata(index: Path) -> set[str]:
    paths: set[str] = set()
    kinds: set[str] = set()
    for record in ET.parse(index).getroot().findall("{*}data"):
        location = record.find("{*}location")
        href = location.get("href", "") if location is not None else ""
        if not re.fullmatch(r"repodata/[A-Za-z0-9_][A-Za-z0-9_.+-]*", href) or href in paths:
            raise ValueError(f"Invalid RPM metadata location: {href}")
        paths.add(href)
        kinds.add(record.get("type", ""))
    if not {"primary", "filelists", "other"} <= kinds:
        raise ValueError(f"Incomplete RPM metadata: {index}")
    return paths


# APT writes two representations of each Packages file. APK uses a single signed
# Packages.adb. Follow RPM's signed metadata catalogue instead of globbing the tree.
# https://wiki.debian.org/DebianRepository/Format#Filename
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkndx.8.scd#L13-L45
def repository_indexes() -> set[str]:
    dist = "apt/dists/stable"
    paths = {f"{dist}/{name}" for name in ("InRelease", "Release", "Release.gpg")}
    for arch, machine in ARCHES.items():
        packages = f"{dist}/main/binary-{machine}/Packages"
        rpm_root = f"rpm/{arch}"
        index = f"{rpm_root}/repodata/repomd.xml"
        paths.update(
            (packages, packages + ".gz", f"apk/{arch}/Packages.adb", index, index + ".asc")
        )
        paths.update(f"{rpm_root}/{path}" for path in rpm_metadata(SITE / index))
    return paths
