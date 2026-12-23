"""Check the release signatures without building a kernel or using production keys."""

import base64
import gzip
import os
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import chdir
from pathlib import Path
from typing import Final
from unittest.mock import patch

from fixtures import SOURCE, build_result, driver_fixture, kernel_fixture

from ci import package, repository
from ci.models import PackagedBuild, ReleaseManifest, RepositoryManifest, SourceManifest
from ci.naming import ARCHES, kernel_abi, package_files
from ci.source import digest

SIGNING: Final[bool] = os.environ.get("KVMNET_TEST_SIGNING") == "1"


class SignaturePolicy(unittest.TestCase):
    def test_rpm_uses_the_same_fingerprint_on_both_signers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            repo: Path = repository.SITE / "rpm/x86_64"
            repo.mkdir(parents=True)
            pkg: Path = repo / "sample.rpm"
            pkg.touch()
            key: str = "A1" * 20
            with patch.object(repository, "run") as run, patch.object(repository, "detached"):
                repository.rpm(Path(tmp), key)
            commands = [call.args for call in run.call_args_list]
            (sign,) = [args for args in commands if args[0] == "rpmsign"]
            self.assertIn(f"_gpg_name {key}", sign)
            self.assertIn(f"_openpgp_sign_id {key}", sign)
            (verify,) = [args for args in commands if "--checksig" in args]
            self.assertEqual(verify[-1], pkg)
            self.assertIn("_pkgverify_level all", verify)

    def test_only_one_ed25519_signing_key(self) -> None:
        sec: str = "sec:u:255:22:DEAD:100:200::u:::scSC:::::ed25519:::"
        listing: str = f"{sec}\nfpr:::::::::FINGERPRINT:\n"
        self.assertEqual(repository.signing_key(listing), "FINGERPRINT")
        for wrong in (
            "",
            listing * 2,
            listing.replace(":22:", ":1:"),
            listing.replace("scSC", "cC"),
            listing + sec.replace("sec:", "ssb:"),
        ):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                repository.signing_key(wrong)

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
            repository.export_public(key, pub, "ML-DSA-65 Public-Key:")
            with self.assertRaisesRegex(ValueError, "algorithm"):
                repository.export_public(key, Path("wrong.pub"), "ASN1 OID: secp384r1")
            (assets / "payload").write_bytes(b"signed package")
            # The complete OpenPGP path is exercised separately on the signing runner.
            with patch.object(repository, "detached") as gpg:
                repository.sign_checksums(assets, "test", key)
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


def tiny_packages(metadata: SourceManifest) -> RepositoryManifest:
    builds: list[PackagedBuild] = []
    for arch, deb_arch in ARCHES.items():
        for fmt, folder in repository.package_folders(arch).items():
            dest: Path = repository.SITE / folder
            dest.mkdir(parents=True)
            with tempfile.TemporaryDirectory() as tmp:
                root, meta = Path(tmp) / "root", Path(tmp) / "meta"
                (root / "boot").mkdir(parents=True)
                abi: str = kernel_abi(metadata, fmt)
                package.tools(root if fmt == "apk" else meta, fmt, abi)
                if fmt != "apk":
                    driver_fixture(root, abi, fmt)
                if fmt == "apk":
                    kernel_fixture(root, abi, fmt)
                    (root / "boot/vmlinuz-kvmnet").write_text(arch)
                    # mkpkg runs as root. Hand the signer fresh user-owned copies, like collect().
                    unsigned: Path = Path(tmp) / "unsigned"
                    unsigned.mkdir()
                    package.alpine(root, unsigned, metadata, arch)
                    for apk in unsigned.glob("*.apk"):
                        shutil.copyfile(apk, dest / apk.name)
                elif fmt == "deb":
                    (root / "boot" / f"vmlinuz-{abi}").write_text(arch)
                    package.debian(root, meta, dest, metadata, deb_arch)
                else:
                    for name in ("vmlinuz", "config", "System.map"):
                        (root / "boot" / f"{name}-{abi}").write_text(arch)
                    for name in (f"lib/modules/{abi}", f"share/licenses/kvmnet-image-{abi}"):
                        directory: Path = root / "usr" / name
                        directory.mkdir(parents=True, exist_ok=True)
                        (directory / "fixture").touch()
                    package.rpm(root, meta, dest, metadata, arch)
            files: dict[str, str] = package_files(metadata, fmt, arch)
            builds.append(
                {
                    **build_result(arch, fmt),
                    "packages": {f"{folder}/{path}": name for path, name in files.items()},
                }
            )
    return {**metadata, "builds": builds}


@unittest.skipUnless(SIGNING, "requires the Ubuntu signing toolchain and Docker")
class SigningIntegration(unittest.TestCase):
    def test_signed_repositories_and_independent_verification(self) -> None:
        root: str = self.enterContext(tempfile.TemporaryDirectory())
        for directory in ("setup", "packaging", "tests"):
            shutil.copytree(directory, Path(root) / directory)
        self.enterContext(chdir(root))
        self.enterContext(patch.dict(os.environ, LC_ALL="C"))
        Path("work").mkdir()
        repository.SITE.mkdir()
        repository.ASSETS.mkdir()
        metadata: RepositoryManifest = tiny_packages(SOURCE)
        with tempfile.TemporaryDirectory() as tmp:
            home: Path = Path(tmp)
            os.environ["GNUPGHOME"] = tmp
            try:
                key, ec, pq = repository.prepare_keys(home, production=False)
                repository.apt(key)
                repository.rpm(home, key)
                repository.apk(ec)
                manifest: ReleaseManifest = repository.publish_files(metadata, key, pq)
            finally:
                subprocess.run(["gpgconf", "--kill", "gpg-agent"])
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
            with (
                tempfile.TemporaryDirectory() as fresh,
                patch.dict(os.environ, env, GNUPGHOME=fresh),
            ):
                site: Path = Path(fresh) / "site"
                site.mkdir()
                try:
                    with patch.object(repository, "SITE", site):
                        imported, _, _ = repository.prepare_keys(Path(fresh), production=True)
                    self.assertEqual(imported, key)
                    self.assertEqual({p.name: digest(p) for p in (site / "keys").iterdir()}, pins)
                finally:
                    subprocess.run(["gpgconf", "--kill", "gpg-agent"])

        for arch in ARCHES:
            repo: Path = repository.SITE / "rpm" / arch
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

        subprocess.run(["sh", "tests/repositories.sh"], check=True)
        with chdir(repository.ASSETS):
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
