"""Download kernel.org archives and verify signatures over the uncompressed tar."""

import hashlib
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path


# Parse machine-readable VALIDSIG only after gpg succeeds. The last OpenPGP field identifies the
# primary key even when a signing subkey was used.
# https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L537-L568
# https://www.kernel.org/category/signatures.html#important-fingerprints
def valid_signer(status: str, signers: Mapping[str, str]) -> str:
    for line in status.splitlines():
        fields: list[str] = line.split()
        if fields[:2] == ["[GNUPG:]", "VALIDSIG"] and fields[-1] in signers:
            return fields[-1]
    raise ValueError("Signature did not match a kernel.org release key")


def signed_tar(
    base: str, name: str, dest: Path, signers: Mapping[str, str], *, sha256: str | None = None
) -> str:
    # Fetch both files over HTTPS. The kernel.org .sign file authenticates the tar stream after
    # decompression.
    # https://www.kernel.org/category/signatures.html#using-gnupg-to-verify-kernel-signatures
    # https://curl.se/docs/manpage.html#--proto
    for suffix in (".xz", ".sign"):
        url: str = f"{base}/{name}{suffix}"
        subprocess.run(
            [
                "curl",
                "-fsSL",
                "--proto",
                "=https",
                "--retry",
                "4",
                "-o",
                dest / (name + suffix),
                url,
            ],
            check=True,
        )
    archive: Path = dest / (name + ".xz")
    signature: Path = dest / (name + ".sign")
    # The optional checksum binds the compressed LLVM download to the plan. The maintainer
    # signature below is an independent requirement.
    # https://www.kernel.org/category/signatures.html#kernel-org-checksum-autosigner-and-sha256sums-asc
    # https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
    if sha256 is not None:
        with archive.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != sha256:
                raise ValueError(f"{archive.name} differs from the planned SHA-256")
    # Use a fresh keyring to avoid ambient trust. WKD or a keyserver can supply the key, but its
    # pinned full fingerprint determines acceptance.
    # https://www.kernel.org/category/signatures.html#using-the-web-key-directory
    # https://manpages.debian.org/trixie/gpg/gpg.1.en.html#Ephemeral_home_directories
    with tempfile.TemporaryDirectory() as home:
        gpg: list[str] = ["gpg", "--batch", "--homedir", home]
        # WKD, then a fingerprint-specific fallback. Never trust a short key ID.
        for key, owner in signers.items():
            result: subprocess.CompletedProcess[bytes] = subprocess.run(
                [*gpg, "--auto-key-locate", "clear,wkd", "--locate-keys", f"{owner}@kernel.org"]
            )
            if result.returncode or subprocess.run([*gpg, "--list-keys", key]).returncode:
                subprocess.run(
                    [*gpg, "--keyserver", "hkps://keyserver.ubuntu.com", "--recv-keys", key]
                )
        # Connect xz directly to gpg and check both exits. A decompression error must fail even if
        # the bytes already emitted happened to verify.
        # https://www.kernel.org/category/signatures.html#the-scripted-version
        # https://docs.python.org/3.11/library/subprocess.html#replacing-shell-pipeline
        with subprocess.Popen(["xz", "-dc", archive], stdout=subprocess.PIPE) as stream:
            status: str = subprocess.check_output(
                [*gpg, "--status-fd", "1", "--verify", signature, "-"],
                stdin=stream.stdout,
                text=True,
            )
            if stream.wait() != 0:
                raise ValueError("Corrupt kernel.org archive")
        return valid_signer(status, signers)
