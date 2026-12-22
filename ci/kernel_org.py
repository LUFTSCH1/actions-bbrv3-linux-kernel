"""Download kernel.org archives and verify signatures over the uncompressed tar."""

import hashlib
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path


def valid_signer(status: str, signers: Mapping[str, str]) -> str:
    for line in status.splitlines():
        fields: list[str] = line.split()
        if fields[:2] == ["[GNUPG:]", "VALIDSIG"] and fields[-1] in signers:
            return fields[-1]
    raise ValueError("Signature did not match a kernel.org release key")


def signed_tar(
    base: str, name: str, dest: Path, signers: Mapping[str, str], *, sha256: str | None = None
) -> str:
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
    if sha256 is not None:
        with archive.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != sha256:
                raise ValueError(f"{archive.name} differs from the planned SHA-256")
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
        with subprocess.Popen(["xz", "-dc", archive], stdout=subprocess.PIPE) as stream:
            status: str = subprocess.check_output(
                [*gpg, "--status-fd", "1", "--verify", signature, "-"],
                stdin=stream.stdout,
                text=True,
            )
            if stream.wait() != 0:
                raise ValueError("Corrupt kernel.org archive")
        return valid_signer(status, signers)
