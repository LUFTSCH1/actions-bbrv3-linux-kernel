"""Check the release signatures without building a kernel or using production keys."""

import base64
import gzip
import hashlib
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from contextlib import chdir
from pathlib import Path
from typing import Final
from unittest.mock import patch

from ci.core import artifacts
from ci.core.artifacts import digest
from ci.core.models import (
    PackagedBuild,
    ReleaseManifest,
    RepositoryManifest,
    SigningIdentity,
    SourceManifest,
)
from ci.core.naming import ARCHES, PACKAGE, kernel_abi, package_files, package_version
from ci.jobs import sign
from ci.packaging import alpine, debian, payload, rpm
from ci.publish import indexes, keys, pages, site
from ci.publish.downloads import (
    PAYLOADS,
    PUBLIC_KEYS,
    VERIFICATION,
    key_fields,
    release_assets,
    release_notes,
)
from tests.fixtures import SOURCE, build_result, driver_fixture, kernel_fixture

# Require explicit opt-in for the full repository round trip. The policy tests below use only
# synthetic inputs and temporary keys.
# https://docs.python.org/3.11/library/unittest.html#unittest.skipUnless
SIGNING: Final[bool] = os.environ.get("KVMNET_TEST_SIGNING") == "1"


# Test the process boundary for both trial and production. Child processes must not inherit
# encoded signing inputs and production cannot silently use trial keys.
# https://docs.python.org/3.11/library/os.html#os.environ
# https://docs.python.org/3.11/library/subprocess.html#subprocess.run
class SignaturePolicy(unittest.TestCase):
    # Hide the parent from Git. The script must stop before creating GNUPGHOME even via
    # a symlink into a checkout. Stub the provider probe so CI needs no real signing keys.
    # https://git-scm.com/docs/git#Documentation/git.txt-GITCEILINGDIRECTORIES
    # https://git-scm.com/docs/gitrepository-layout#_description
    def test_key_destination_checks_physical_parents(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        repo = root / "repo"
        (repo / "nested").mkdir(parents=True)
        link = root / "link"
        link.symlink_to(repo / "nested")
        for cmd, body in (("openssl", "echo ML-DSA-65"), ("gpg", "exit 97"), ("gpgconf", ":")):
            (root / cmd).write_text(f"#!/bin/sh\n{body}\n")
            (root / cmd).chmod(0o755)
        env = {"PATH": f"{root}:{os.environ['PATH']}", "GIT_CEILING_DIRECTORIES": str(repo)}
        subprocess.run(["git", "init", "-q", repo], check=True, env=env)
        for kind in ("checkout", "gitfile"):
            if kind == "gitfile":
                (repo / ".git").rename(root / "metadata")
                (repo / ".git").write_text("gitdir: ../metadata\n")
            with self.subTest(kind=kind):
                target = link / kind
                result = subprocess.run(
                    ["sh", "ci/scripts/new-keys.sh", "--trial", target],
                    capture_output=True,
                    text=True,
                    env=env,
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("inside a checkout", result.stderr)
                self.assertFalse((target / "gnupg").exists())

    # Neither template should accept truncated pins, extra keys or unchecked markup.
    # https://www.rfc-editor.org/rfc/rfc9580.html#section-5.5.4
    # https://docs.python.org/3.11/library/re.html#re.fullmatch
    def test_public_signing_fields(self) -> None:
        pins: dict[str, str] = {k: hashlib.sha256(k.encode()).hexdigest() for k in PUBLIC_KEYS}
        identity: SigningIdentity = {
            "fingerprint": "AB" * 20,
            "keys": pins,
            "gpg_expires": 1893456000,
        }
        for length in (40, 64):
            identity["fingerprint"] = "F" * length
            self.assertEqual(key_fields(identity)["gpg_fingerprint"], "F" * length)
        for invalid_keys in ({}, {**pins, "other": "0" * 64}, {**pins, "archive.asc": "a" * 63}):
            with self.assertRaisesRegex(ValueError, "Invalid public signing identity"):
                key_fields({**identity, "keys": invalid_keys})
        for fingerprint in ("A" * 16, "A" * 39 + "<"):
            with self.assertRaisesRegex(ValueError, "Invalid public signing identity"):
                key_fields({**identity, "fingerprint": fingerprint})

    def test_signing_inputs_are_private_before_collecting_artifacts(self) -> None:
        variables: dict[str, str] = {
            "RELEASE_GPG_B64": "one",
            "RELEASE_APK_B64": "two",
            "RELEASE_MLDSA_B64": "three",
        }
        for production in (True, False):
            with patch.dict(os.environ, variables):
                secrets = keys.take_signing_keys(production)
                self.assertTrue(variables.keys().isdisjoint(os.environ))
                if production:
                    self.assertEqual(
                        secrets,
                        {"archive.secret": "one", "kvmnet.ec": "two", "kvmnet.mldsa": "three"},
                    )
                else:
                    self.assertIsNone(secrets)
        # A missing secret can be absent or empty. Neither representation may leave
        # other production secrets in a long-lived caller's environment.
        # https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets#using-secrets-in-a-workflow
        for name in variables:
            for value in (None, ""):
                with self.subTest(name=name, value=value), patch.dict(os.environ, variables):
                    if value is None:
                        del os.environ[name]
                    else:
                        os.environ[name] = value
                    with self.assertRaisesRegex(KeyError, name):
                        keys.take_signing_keys(True)
                    self.assertTrue(variables.keys().isdisjoint(os.environ))

    # A trial on Actions must verify the independent plan just like a production job.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/variables#default-environment-variables
    def test_actions_trial_requires_plan(self) -> None:
        with (
            patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}, clear=True),
            patch("sys.argv", ["sign"]),
            patch.object(Path, "mkdir") as mkdir,
            patch("ci.jobs.sign.collect") as collect,
        ):
            with self.assertRaisesRegex(ValueError, "EXPECTED_PLAN"):
                sign.main()
            mkdir.assert_not_called()
            collect.assert_not_called()

    # Require the full workflow output before processing any production artifacts.
    # Exercise the real argument parser with dummy credentials and no signer.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#needs-context
    # https://docs.python.org/3.11/library/json.html#repeated-names-within-an-object
    def test_production_requires_unambiguous_plan(self) -> None:
        for raw in (
            None,
            "{}",
            '{"commit":"only"}',
            '{"llvm":{"a":1,"a":2}}',
            '{"serial":NaN}',
            "[]",
        ):
            with (
                self.subTest(plan=raw),
                patch.dict(
                    os.environ,
                    {
                        "RELEASE_GPG_B64": "one",
                        "RELEASE_APK_B64": "two",
                        "RELEASE_MLDSA_B64": "three",
                    },
                    clear=True,
                ),
                patch("sys.argv", ["sign", "--production"]),
                patch("ci.jobs.sign.collect") as collect,
                patch("ci.jobs.sign.signing_home") as home,
                patch.object(Path, "mkdir") as mkdir,
            ):
                if raw is not None:
                    os.environ["EXPECTED_PLAN"] = raw
                with self.assertRaises(ValueError):
                    sign.main()
                collect.assert_not_called()
                home.assert_not_called()
                mkdir.assert_not_called()

    # A failure inside the generator resumes it at yield. Restore prior settings
    # whether the parent had a local GnuPG home or no environment at all.
    # https://docs.python.org/3.11/library/contextlib.html#contextlib.contextmanager
    def test_signing_home_cleanup(self) -> None:
        for old in ({}, {"GNUPGHOME": "/existing", "LC_ALL": "C.UTF-8"}):
            with (
                patch.dict(os.environ, old, clear=True),
                patch("ci.publish.keys.subprocess.run") as stop,
            ):
                with self.assertRaisesRegex(ValueError, "interrupted"), keys.signing_home() as home:
                    self.assertEqual(os.environ["LC_ALL"], "C")
                    self.assertEqual(os.environ["GNUPGHOME"], str(home))
                    self.assertTrue(home.is_dir())
                    raise ValueError("interrupted")
                self.assertFalse(home.exists())
                self.assertEqual(dict(os.environ), old)
                stop.assert_called_once_with(
                    ["gpgconf", "--homedir", str(home), "--kill", "gpg-agent"], check=True
                )

    # Build a complete two-architecture Packages fixture, then alter only one field.
    # Description continuations cannot add records. Corruption must stop signing even
    # when the new index has exactly as many Package fields as the original.
    # https://www.debian.org/doc/debian-policy/ch-controlfields.html#syntax-of-control-files
    # https://wiki.debian.org/DebianRepository/Format#Filename
    def test_apt_matches_each_planned_binary_before_signing(self) -> None:
        builds: list[PackagedBuild] = []
        rows: dict[str, list[str]] = {}
        for arch, machine in ARCHES.items():
            files = package_files(SOURCE, "deb", arch)
            hashes = {name: hashlib.sha256(name.encode()).hexdigest() for name in files}
            builds.append(
                {**build_result(arch, "deb"), "unsigned_sha256": hashes, "packages": files}
            )
            rows[machine] = [
                f"Package: {name.split('_')[0]}\nVersion: {package_version(SOURCE, 'deb')}\n"
                f"Architecture: {machine}\nFilename: pool/{machine}/{name}\nSize: {len(name)}\nSHA256: {pin}\n"
                "Description: example\n Package: prose\n"
                for name, pin in hashes.items()
            ]
        plan: RepositoryManifest = {**SOURCE, "builds": builds}
        amd = rows["amd64"]
        valid = "\n".join(amd)
        with (
            tempfile.TemporaryDirectory() as tmp,
            chdir(tmp),
            patch.object(
                indexes,
                "output",
                side_effect=[valid.encode(), "\n".join(rows["arm64"]).encode(), b"Release"],
            ) as output,
            patch.object(indexes, "run"),
            patch.object(indexes, "detached") as sign,
        ):
            for build in builds:
                pool = artifacts.SITE / artifacts.package_folders(build["arch"])["deb"]
                pool.mkdir(parents=True)
                for filename in build["unsigned_sha256"]:
                    (pool / filename).write_bytes(filename.encode())
            indexes.apt(plan, "trial")
            sign.assert_called_once()
            sign.reset_mock()
            output.side_effect = None
            for invalid in (
                "\n".join(amd[1:]),
                "\n".join([amd[1], *amd[1:]]),
                valid.replace("Architecture: amd64", "Architecture: arm64", 1),
                valid.replace("Version: ", "Version: 0", 1),
                valid.replace("Filename: pool/", "Filename: other/", 1),
                valid.replace("Size: ", "Size: 1", 1),
                valid.replace("SHA256: ", "SHA256: 0", 1),
                valid.replace("\nDescription:", "\n extra\nDescription:", 1),
                valid.replace("SHA256: ", "sha256: duplicate\nSHA256: ", 1),
            ):
                output.return_value = invalid.encode()
                with self.assertRaisesRegex(ValueError, "APT"):
                    indexes.apt(plan, "trial")
                sign.assert_not_called()

    # Read location elements in the repository namespace. Optional records are
    # legitimate inputs. Directory traversal and incomplete catalogues are not.
    # https://github.com/rpm-software-management/createrepo_c/blob/7085e047dc9f58a1de6ee6f3faf733826e60b963/src/xml_dump_repomd.c#L76-L84
    def test_rpm_catalogue_drives_site_inventory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "repomd.xml"
            kinds = ("primary", "filelists", "other", "updateinfo")
            rows = [
                f'<data type="{kind}"><location href="repodata/{kind}.xml.zst"/></data>'
                for kind in kinds
            ]
            valid = (
                '<repomd xmlns="http://linux.duke.edu/metadata/repo">' + "".join(rows) + "</repomd>"
            )
            index.write_text(valid)
            self.assertEqual(
                indexes.rpm_metadata(index), {f"repodata/{kind}.xml.zst" for kind in kinds}
            )
            for broken in (
                valid.replace(rows[0], ""),
                valid.replace("repodata/", "../", 1),
                valid.replace(rows[3], rows[2]),
            ):
                index.write_text(broken)
                with self.assertRaisesRegex(ValueError, "RPM metadata"):
                    indexes.rpm_metadata(index)

    # Check the upload boundary with real filesystem entries, including a dangling
    # symlink. An empty manifest must not make an unknown entry disappear.
    # https://github.com/actions/upload-pages-artifact#artifact-validation
    def test_pages_upload_contains_only_listed_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / "site"
            tree.mkdir()
            page = tree / "index.html"
            page.write_text("fixture")
            allowed = {"index.html"}
            site.check_site(tree, allowed)
            for expected in (set(), allowed | {"missing"}):
                with self.assertRaisesRegex(ValueError, "Pages file set"):
                    site.check_site(tree, expected)
            link = tree / "link"
            link.hardlink_to(page)
            with self.assertRaisesRegex(ValueError, "Unsupported Pages"):
                site.check_site(tree, allowed)
            link.unlink()
            link.symlink_to("missing")
            with self.assertRaisesRegex(ValueError, "Unsupported Pages"):
                site.check_site(tree, allowed)

    # Confirm that both RPM macro generations resolve to the same full signing fingerprint.
    # https://rpm.org/docs/4.20.x/man/rpmsign.8.html#configuring-signing-keys
    # https://rpm.org/docs/6.1.x/man/rpmsign.1#CONFIGURATION
    def test_rpm_uses_the_same_fingerprint_on_both_signers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            repo: Path = artifacts.SITE / "rpm/x86_64"
            repo.mkdir(parents=True)
            pkg: Path = repo / "sample.rpm"
            pkg.touch()
            key: str = "A1" * 20
            with patch.object(indexes, "run") as run, patch.object(indexes, "detached"):
                indexes.rpm(Path(tmp), key)
            commands = [call.args for call in run.call_args_list]
            (sign,) = [args for args in commands if args[0] == "rpmsign"]
            self.assertIn(f"_gpg_name {key}", sign)
            self.assertIn(f"_openpgp_sign_id {key}", sign)
            (verify,) = [args for args in commands if "--checksig" in args]
            self.assertEqual(verify[-1], pkg)
            self.assertIn("_pkgverify_level all", verify)

    # Exercise machine-readable key records with wrong algorithms, capabilities or extra keys.
    # Only one supported signer is expected.
    # https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L128-L134
    # https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L195-L211
    # https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L250-L255
    def test_only_one_ed25519_signing_key(self) -> None:
        sec: str = "sec:u:255:22:DEAD:100:200::u:::scSC:::::ed25519:::"
        listing: str = f"{sec}\nfpr:::::::::FINGERPRINT:\n"
        self.assertEqual(keys.signing_key(listing), "FINGERPRINT")
        for wrong in (
            "",
            listing * 2,
            listing.replace(":22:", ":1:"),
            listing.replace("scSC", "cC"),
            listing.replace("scSC", "sc"),
            listing.replace("scSC", "scSCD"),
            listing + sec.replace("sec:", "ssb:"),
        ):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                keys.signing_key(wrong)

    # Verify the detached signature against the exact checksum bytes and ensure a modified message
    # fails verification.
    # https://docs.openssl.org/3.5/man1/openssl-pkeyutl/#ml-dsa-44-ml-dsa-65-and-ml-dsa-87-algorithms
    def test_post_quantum_signature_on_exact_checksum_bytes(self) -> None:
        if not SIGNING and (
            not shutil.which("openssl")
            or "ML-DSA-65" not in subprocess.getoutput("openssl list -signature-algorithms")
        ):
            self.skipTest("requires OpenSSL 3.5+")
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            assets: Path = Path("assets")
            assets.mkdir()
            key: Path = Path("secret")
            pub: Path = assets / "kvmnet.mldsa.pub"
            subprocess.run(
                ["openssl", "genpkey", "-algorithm", "ML-DSA-65", "-out", key], check=True
            )
            keys.export_public(key, pub, "ML-DSA-65 Public-Key:")
            with self.assertRaisesRegex(ValueError, "algorithm"):
                keys.export_public(key, Path("wrong.pub"), "ASN1 OID: secp384r1")
            (assets / "payload").write_bytes(b"signed package")
            # The complete OpenPGP path is exercised separately on the signing runner.
            with patch.object(keys, "detached") as gpg:
                keys.sign_checksums(assets, "test", key)
                gpg.assert_called_once_with(assets / "SHA256SUMS", "test")
            sums: Path = assets / "SHA256SUMS"
            verify: list[str | Path] = [
                "openssl",
                "pkeyutl",
                "-verify",
                "-rawin",
                "-pubin",
                "-inkey",
                pub,
                "-in",
                sums,
                "-sigfile",
                assets / "SHA256SUMS.mldsa",
            ]
            subprocess.run(verify, check=True, capture_output=True)
            sums.write_bytes(sums.read_bytes() + b"\n")
            self.assertNotEqual(subprocess.run(verify, capture_output=True).returncode, 0)


# Build minimal native packages so the signing test exercises real index writers without compiling
# Linux.
# https://manpages.debian.org/trixie/apt-utils/apt-ftparchive.1.en.html#DESCRIPTION
# https://manpages.debian.org/trixie/createrepo-c/createrepo_c.8.en.html#OPTIONS
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkndx.8.scd#L13-L45
def tiny_packages(metadata: SourceManifest) -> RepositoryManifest:
    builds: list[PackagedBuild] = []
    for arch, deb_arch in ARCHES.items():
        for fmt, folder in artifacts.package_folders(arch).items():
            dest: Path = artifacts.SITE / folder
            dest.mkdir(parents=True)
            with tempfile.TemporaryDirectory() as tmp:
                root, meta = Path(tmp) / "root", Path(tmp) / "meta"
                (root / "boot").mkdir(parents=True)
                abi: str = kernel_abi(metadata, fmt)
                payload.tools(root if fmt == "apk" else meta, fmt, abi)
                if fmt != "apk":
                    driver_fixture(root, abi, fmt)
                if fmt == "apk":
                    kernel_fixture(root, abi, fmt)
                    (root / "boot/vmlinuz-kvmnet").write_text(arch)
                    # mkpkg runs as root. Hand the signer fresh user-owned copies, like collect().
                    unsigned: Path = Path(tmp) / "unsigned"
                    unsigned.mkdir()
                    alpine.build(root, unsigned, metadata, arch)
                    for apk in unsigned.glob("*.apk"):
                        shutil.copyfile(apk, dest / apk.name)
                elif fmt == "deb":
                    (root / "boot" / f"vmlinuz-{abi}").write_text(arch)
                    debian.build(root, meta, dest, metadata, deb_arch)
                else:
                    for name in ("vmlinuz", "config", "System.map"):
                        (root / "boot" / f"{name}-{abi}").write_text(arch)
                    for name in (f"lib/modules/{abi}", f"share/licenses/kvmnet-image-{abi}"):
                        directory: Path = root / "usr" / name
                        directory.mkdir(parents=True, exist_ok=True)
                        (directory / "fixture").touch()
                    rpm.build(root, meta, dest, metadata, arch)
            files: dict[str, str] = package_files(metadata, fmt, arch)
            builds.append(
                {
                    **build_result(arch, fmt),
                    "unsigned_sha256": {name: digest(dest / name) for name in files},
                    "packages": {f"{folder}/{path}": name for path, name in files.items()},
                }
            )
    return {**metadata, "builds": builds}


# Test signing and verification independently. Reimport only the disposable trial inputs in a
# fresh home to exercise the production decoding and pin checks.
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
# https://dnf.readthedocs.io/en/latest/conf_ref.html#repo-gpgcheck-label
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-verify.8.scd#L9-L21
@unittest.skipUnless(SIGNING, "requires the Ubuntu signing toolchain and Docker")
class SigningIntegration(unittest.TestCase):
    # Use throwaway directories, not a maintainer's keyring. GnuPG self-signatures have
    # second precision, so advance past the initial signature before requesting a later expiry.
    # https://www.gnupg.org/documentation/manuals/gnupg/OpenPGP-Key-Management.html#index-quick_002dset_002dexpire
    # https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L149-L153
    def test_offline_renewal_preserves_signers(self) -> None:
        make: list[str] = ["sh", str(Path("ci/scripts/new-keys.sh").resolve())]
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            # An exported search path must never redirect the generator or the
            # renewal input into a pre-existing directory of the same name.
            # https://manpages.debian.org/trixie/dash/dash.1.en.html#Builtins
            other = Path(tmp) / "elsewhere"
            (other / "old").mkdir(parents=True)
            env = {**os.environ, "CDPATH": str(other)}
            subprocess.run([*make, "old"], check=True, env=env)
            self.assertFalse(any((other / "old").iterdir()))
            previous: bytes = Path("old/archive.secret").read_bytes()
            time.sleep(2)
            subprocess.run([*make, "--renew", "old", "next"], check=True, env=env)
            self.assertEqual(Path("old/archive.secret").read_bytes(), previous)
            self.assertNotEqual(Path("next/archive.secret").read_bytes(), previous)
            self.assertNotEqual(
                Path("next/archive.asc").read_bytes(), Path("old/archive.asc").read_bytes()
            )
            for name in ("kvmnet.ec", "kvmnet.mldsa", "kvmnet.ec.pub", "kvmnet.mldsa.pub"):
                self.assertEqual(
                    (Path("old") / name).read_bytes(), (Path("next") / name).read_bytes()
                )
            old, new = (Path(d, "gnupg/listing").read_text() for d in ("old", "next"))
            # Renewal accepts one package-specific UID. Check field ten of the uid records so
            # a repository rename cannot silently change that identity in the shell generator.
            # https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L149-L184
            for listing in (old, new):
                users: list[str] = [
                    row.split(":")[9] for row in listing.splitlines() if row.startswith("uid:")
                ]
                self.assertEqual(users, [f"{PACKAGE} archive"])
            self.assertEqual(
                old.split("fpr:")[1].splitlines()[0], new.split("fpr:")[1].splitlines()[0]
            )
            self.assertGreater(
                int(new.split("pub:")[1].split(":")[5]), int(old.split("pub:")[1].split(":")[5])
            )
            subprocess.run([*make, "--trial", "trial"], check=True)
            with self.assertRaises(subprocess.CalledProcessError):
                subprocess.run([*make, "--renew", "trial", "forbidden"], check=True)

    def test_signed_repositories_and_independent_verification(self) -> None:
        root: str = self.enterContext(tempfile.TemporaryDirectory())
        for directory in ("setup", "tests"):
            shutil.copytree(directory, Path(root) / directory)
        self.enterContext(chdir(root))
        Path("work").mkdir()
        artifacts.SITE.mkdir()
        artifacts.ASSETS.mkdir()
        metadata: RepositoryManifest = tiny_packages(SOURCE)
        # Exercise the same complete source list as the real matrix. The archive content
        # and git export are tested separately in test_licenses.
        # https://github.com/torvalds/linux/blob/v7.4/LICENSES/preferred/GPL-2.0#L153-L189
        sources: Path = artifacts.SITE / "source"
        sources.mkdir()
        (sources / "index.html").write_text("Test sources")
        for asset in site.source_files(metadata):
            asset.write_text(asset.name)
            shutil.copyfile(asset, sources / asset.name)
        with keys.signing_home() as home:
            identity, ec, pq = keys.prepare_keys(home, None)
            key: str = identity["fingerprint"]
            indexes.apt(metadata, key)
            indexes.rpm(home, key)
            indexes.apk(ec)
            # The Pages artifact publishes the entire directory. No additional key
            # material may be staged even when the release bundle would filter it out.
            # https://github.com/actions/upload-pages-artifact#artifact-validation
            extra: Path = artifacts.SITE / "keys/unexpected"
            extra.touch()
            with self.assertRaisesRegex(ValueError, "Unexpected public key files"):
                site.publish_files(metadata, identity, pq)
            extra.unlink()
            certificate: Path = artifacts.SITE / "keys/archive.asc"
            exported: bytes = certificate.read_bytes()
            certificate.write_bytes(exported + b"\n")
            with self.assertRaisesRegex(ValueError, "Invalid public key file"):
                site.publish_files(metadata, identity, pq)
            certificate.write_bytes(exported)
            manifest: ReleaseManifest = site.publish_files(metadata, identity, pq)
            self.assertGreater(manifest["gpg_expires"], time.time())
            # Match the visible values to the actual exports and keep historical notes
            # independent of the current signing environment and Pages deployment.
            # https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#REPOSITORY_CONFIGURATION
            html: str = (artifacts.SITE / "index.html").read_text(encoding="utf-8")
            with patch.dict(os.environ, GPG_FINGERPRINT="different"):
                notes: str = release_notes(manifest)
            for value in (key, key_fields(manifest)["gpg_expiry"]):
                self.assertIn(value, html)
                self.assertIn(value, notes)
            for name in PUBLIC_KEYS:
                pin: str = digest(artifacts.SITE / "keys" / name)
                self.assertIn(f'href="keys/{name}"', html)
                self.assertIn(f"<code>{pin}</code>", html)
                self.assertIn(f"| `{name}` | `{pin}` |", notes)
            # Ensure Pages verification covers every published package and transitive index.
            # https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
            checks: dict[str, str] = pages.published_files(artifacts.ASSETS)
            self.assertEqual(
                checks,
                {
                    p.relative_to(artifacts.SITE).as_posix(): digest(p)
                    for p in artifacts.SITE.rglob("*")
                    if p.is_file()
                },
            )
            # Re-import the same disposable keys through the production path.
            private: Path = home / "private"
            pins: dict[str, str] = manifest["keys"]
            env: dict[str, str] = dict(
                GPG_FINGERPRINT=key,
                APK_PUBLIC_SHA256=pins["kvmnet.ec.pub"],
                MLDSA_PUBLIC_SHA256=pins["kvmnet.mldsa.pub"],
            )
            for name, variable in (
                ("archive.secret", "RELEASE_GPG_B64"),
                ("kvmnet.ec", "RELEASE_APK_B64"),
                ("kvmnet.mldsa", "RELEASE_MLDSA_B64"),
            ):
                env[variable] = base64.b64encode((private / name).read_bytes()).decode()
            # Exercise each independent variable through the production entry point.
            # No release may proceed with a mismatched pin, even if the other two match.
            # https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#vars-context
            for mismatch in (None, "GPG_FINGERPRINT", "APK_PUBLIC_SHA256", "MLDSA_PUBLIC_SHA256"):
                with (
                    self.subTest(mismatch=mismatch),
                    patch.dict(os.environ, env),
                    keys.signing_home() as fresh,
                    patch.object(keys, "SITE", fresh / "site") as trial_site,
                ):
                    trial_site.mkdir()
                    secrets = keys.take_signing_keys(True)
                    if mismatch is not None:
                        os.environ[mismatch] = "wrong"
                        with self.assertRaisesRegex(ValueError, "pinned identities"):
                            keys.prepare_keys(fresh, secrets)
                    else:
                        imported, _, _ = keys.prepare_keys(fresh, secrets)
                        self.assertEqual(imported, identity)

        for arch in ARCHES:
            repo: Path = artifacts.SITE / "rpm" / arch
            (primary,) = (repo / "repodata").glob("*-primary.xml.gz")
            packages: ET.Element = ET.fromstring(gzip.decompress(primary.read_bytes()))
            self.assertEqual(len(packages), 7)
            for entry in packages:
                location: ET.Element | None = entry.find("{*}location")
                assert location is not None
                rpm: Path = repo / location.attrib["href"]
                license_tag: str = subprocess.check_output(
                    ["rpm", "-qp", "--qf", "%{LICENSE}", rpm], text=True
                )
                self.assertEqual(entry.findtext("{*}format/{*}license"), license_tag)
                self.assertEqual(entry.findtext("{*}checksum"), digest(rpm))

        # Recreate the reduced publisher artifact. Pages must still be able to check every
        # native download. Validate both the installer-only and complete public distributions.
        # https://github.com/actions/upload-artifact/blob/cf430e030ddbb5b0abf93d22962f4752f3646cd9/README.md#L80-L100
        # https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
        publisher, downloads = Path("publisher"), Path("downloads")
        publisher.mkdir()
        downloads.mkdir()
        native: list[str] = [
            name for build in manifest["builds"] for name in build["packages"].values()
        ]
        for filename in (*PAYLOADS, *VERIFICATION, "LICENSE", *native):
            shutil.copyfile(artifacts.ASSETS / filename, publisher / filename)
        self.assertEqual(pages.published_files(publisher), checks)
        files: list[Path] = release_assets(publisher, downloads, manifest)
        self.assertEqual(len(files), 33)
        verify: list[str] = [
            "sh",
            "../setup/verify-release.sh",
            pins["archive.asc"],
            pins["kvmnet.mldsa.pub"],
        ]
        samples: list[str] = [
            next(name for name in native if name.endswith(suffix))
            for suffix in (".deb", ".rpm", ".apk")
        ]
        with chdir(downloads):
            for filename in ("install.sh", *samples):
                shutil.copyfile(Path("../publisher") / filename, filename)
                subprocess.run([*verify, filename], check=True)
            self.assertNotEqual(subprocess.run(verify, capture_output=True).returncode, 0)
            for filename in ("source.tar", *native):
                shutil.copyfile(Path("../publisher") / filename, filename)
            subprocess.run(verify, check=True)
            for filename in (*PAYLOADS, *samples, "verification.tar"):
                with self.subTest(public=filename):
                    damaged: Path = Path(filename)
                    original: bytes = damaged.read_bytes()
                    damaged.write_bytes(b"damaged")
                    self.assertNotEqual(subprocess.run(verify, capture_output=True).returncode, 0)
                    damaged.write_bytes(original)
            # Preserve archive structure while corrupting the signed manifest. An installer-only
            # check must also reject the damaged metadata.
            # https://docs.python.org/3.11/library/tarfile.html#tarfile.TarFile.getnames
            container: Path = Path("verification.tar")
            with tarfile.open(container) as archive:
                self.assertEqual(archive.getnames(), sorted(VERIFICATION))
            content: bytes = container.read_bytes()
            record: bytes = Path("../publisher/manifest.json").read_bytes()
            container.write_bytes(content.replace(record, b"x" * len(record)))
            self.assertNotEqual(
                subprocess.run([*verify, "install.sh"], capture_output=True).returncode, 0
            )
            container.write_bytes(content)
        # Check the exact corresponding-source set independently against the signed Pages
        # copies without extracting any member onto the filesystem.
        # https://docs.python.org/3.11/library/tarfile.html#tarfile.TarFile.extractfile
        # https://docs.python.org/3.11/library/hashlib.html#hashlib.hash.hexdigest
        # https://github.com/torvalds/linux/blob/v7.4/LICENSES/preferred/GPL-2.0#L153-L189
        expected: dict[str, str] = {
            path: pin
            for path, pin in checks.items()
            if path.startswith("source/") and not path.endswith("index.html")
        }
        expected["source/LICENSE"] = checks["LICENSE"]
        with tarfile.open(downloads / "source.tar") as archive:
            self.assertEqual(len(expected), 19)
            self.assertEqual(archive.getnames(), sorted(expected))
            for member in archive:
                self.assertTrue(member.isfile())
                stream = archive.extractfile(member)
                assert stream is not None
                self.assertEqual(hashlib.sha256(stream.read()).hexdigest(), expected[member.name])
        subprocess.run(["sh", "tests/publish/repositories.sh"], check=True)
        with chdir(artifacts.ASSETS):
            cmd: list[str] = [
                "sh",
                "../setup/verify-release.sh",
                pins["archive.asc"],
                pins["kvmnet.mldsa.pub"],
            ]
            subprocess.run(cmd, check=True)
            subprocess.run([*cmd, "manifest.json", "LICENSE"], check=True)
            self.assertEqual(Path("LICENSE").read_bytes(), Path("../site/LICENSE").read_bytes())
            for args in ([*cmd[:3], "0" * 64], [*cmd, "absent.deb"], [*cmd, "../manifest.json"]):
                self.assertNotEqual(subprocess.run(args, capture_output=True).returncode, 0)
            for name in (
                "SHA256SUMS.asc",
                "SHA256SUMS.mldsa",
                "SHA256SUMS",
                "manifest.json",
                "LICENSE",
            ):
                with self.subTest(name=name):
                    file: Path = Path(name)
                    data: bytes = file.read_bytes()
                    file.unlink()
                    self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
                    file.write_bytes(b"tampered")
                    self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
                    file.write_bytes(data)
