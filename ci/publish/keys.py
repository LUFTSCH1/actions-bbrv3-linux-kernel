"""Prepare signing identities and sign detached files and manifests."""

import base64
import os
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ci.core.artifacts import ROOT, SITE, digest
from ci.core.models import SigningIdentity
from ci.publish.downloads import PUBLIC_KEYS
from ci.publish.tools import output, run, save


# Keep key imports, gpg-agent and rpmsign in one private home. Only this single-threaded
# job changes the process environment. Restore the two settings on every exit and target
# the temporary agent explicitly, even when the caller already uses its own GNUPGHOME.
# https://manpages.debian.org/trixie/gpg/gpg.1.en.html#Ephemeral_home_directories
# https://manpages.debian.org/trixie/gpgconf/gpgconf.1.en.html#homedir
# https://manpages.debian.org/trixie/gpgconf/gpgconf.1.en.html#kill
# https://docs.python.org/3.11/library/contextlib.html#contextlib.contextmanager
# https://docs.python.org/3.11/library/tempfile.html#tempfile.TemporaryDirectory
@contextmanager
def signing_home() -> Iterator[Path]:
    with tempfile.TemporaryDirectory() as tmp:
        settings = {"GNUPGHOME": tmp, "LC_ALL": "C"}
        previous = {name: os.environ.get(name) for name in settings}
        try:
            os.environ.update(settings)
            yield Path(tmp)
        finally:
            for name, old in previous.items():
                if old is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = old
            subprocess.run(["gpgconf", "--homedir", tmp, "--kill", "gpg-agent"], check=True)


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
        run("sh", ROOT / "ci/scripts/new-keys.sh", "--trial", "private", cwd=home)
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
    # GitHub substitutes an empty string for an unset secret. Consume every input first
    # so a missing variable cannot leave later ones available to a subsequent subprocess.
    # https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets#using-secrets-in-a-workflow
    values = {name: os.environ.pop(variable, "") for name, variable in variables.items()}
    if not production:
        return None
    for name, value in values.items():
        if not value:
            raise KeyError(variables[name])
    return values
