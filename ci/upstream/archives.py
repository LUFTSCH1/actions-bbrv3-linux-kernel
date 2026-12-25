"""Pin the Linux and NVIDIA inputs shared by source, build and signing jobs."""

from pathlib import Path
from typing import Final

from ci.core.artifacts import ROOT, digest
from ci.core.models import BuildPlan, SourceManifest
from ci.core.naming import NVIDIA_VERSION
from ci.upstream.kernel_org import signed_tar
from ci.upstream.planning import version_key

# Pin kernel.org release principals by primary fingerprint. The mailbox selects a WKD lookup. It
# does not authorize a new signer.
# https://www.kernel.org/category/signatures.html#important-fingerprints
# https://www.kernel.org/category/signatures.html#using-the-web-key-directory
SIGNERS: Final[dict[str, str]] = {
    "ABAF11C65A2970B130ABE3C479BE3E4300411886": "torvalds",
    "647F28654894E3BD457199BE38DBBDC86092693E": "gregkh",
    "E27E5D8A3403A2EF66873BBCDEA66FF797772CDC": "sashal",
}


# Pin the source commit and compressed archive digest. GitHub can regenerate archives, so review
# changed bytes even for the same tree.
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L16-L22
# https://docs.github.com/en/repositories/working-with-files/using-files/downloading-source-code-archives#stability-of-source-code-archives
# Keep the compute driver in the reviewed recipe. Its firmware and user space
# must match the complete driver version, including the patch component.
NVIDIA_COMMIT: Final[str] = "f6913565e860631c94879f463d0f3e0a7e7da9e2"
NVIDIA_SHA256: Final[str] = "9080b037628855914531017babc5e66d04ce77cf32383fd11ce20de7c53daecb"
NVIDIA_SOURCE: Final[str] = f"open-gpu-kernel-modules-{NVIDIA_VERSION}.tar.gz"
NVIDIA_PATCH: Final[Path] = ROOT / "patches/nvidia" / f"uvm-{NVIDIA_VERSION}.patch"


# Check the exact reviewed NVIDIA archive digest again at each consumption point. A filename alone
# cannot attest to its contents.
# https://docs.github.com/en/repositories/working-with-files/using-files/downloading-source-code-archives#stability-of-source-code-archives
# https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
def nvidia_archive(directory: Path) -> Path:
    archive: Path = directory / NVIDIA_SOURCE
    if digest(archive) != NVIDIA_SHA256:
        raise ValueError("NVIDIA source differs from the pinned archive")
    return archive


# Use the upstream archive spelling even for an x.y release. The normalized x.y.0 is only for
# package versions.
# https://www.kernel.org/category/releases.html#releases-faq
def linux_archive(directory: Path, manifest: SourceManifest) -> Path:
    version_key(manifest["linux"])
    return directory / f"linux-{manifest['linux']}.tar.xz"


# Keep the same tar, detached signature and effective diff together across all six artifact
# downloads.
# https://github.com/actions/upload-artifact/blob/cf430e030ddbb5b0abf93d22962f4752f3646cd9/README.md#L80-L100
# https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
def source_hashes(archive: Path) -> dict[str, str]:
    """Bind the verified tarball and effective port to the full build matrix."""
    return {
        path.name: digest(path)
        for path in (archive, archive.with_suffix(".sign"), archive.with_name("bbr.patch"))
    }


# Fetch from the matching kernel.org major directory and require a valid signature over the
# uncompressed tar.
# https://www.kernel.org/category/signatures.html#using-gnupg-to-verify-kernel-signatures
def download(plan: BuildPlan, dest: Path) -> tuple[Path, str]:
    major, _, _ = version_key(plan["linux"])
    name: str = f"linux-{plan['linux']}.tar"
    base: str = f"https://cdn.kernel.org/pub/linux/kernel/v{major}.x"
    signer: str = signed_tar(base, name, dest, SIGNERS)
    return dest / (name + ".xz"), signer
