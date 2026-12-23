"""Publish only after Pages deployment. The release body is the success marker."""

import json
import subprocess
from pathlib import Path

from ci.models import LLVM, Checkout, ReleaseManifest
from ci.naming import kernel_abi
from ci.plan import checkout


def release_assets(directory: Path) -> list[Path]:
    # The preceding verification step checks every listed file. Also reject
    # unlisted files that a wildcard upload would publish without signatures.
    lines: list[str] = (directory / "SHA256SUMS").read_text().splitlines()
    names: set[str] = {line.split("  ", 1)[1] for line in lines}
    expected: set[str] = names | {"SHA256SUMS", "SHA256SUMS.asc", "SHA256SUMS.mldsa"}
    paths: list[Path] = sorted(directory.iterdir())
    if (
        len(expected) != len(lines) + 3
        or {p.name for p in paths} != expected
        or any(p.is_symlink() or not p.is_file() for p in paths)
    ):
        raise ValueError("Release assets differ from the signed checksum list")
    return paths


def main() -> None:
    files: Path = Path("assets")
    plan: ReleaseManifest = json.loads((files / "manifest.json").read_text())
    project: Checkout = checkout()
    if plan["commit"] != project["commit"] or plan["object_format"] != project["object_format"]:
        raise ValueError("Release target differs from the signed manifest")
    llvm: LLVM = plan["llvm"]
    source: str = (
        f"APT `{llvm['package']}`" if "package" in llvm else "ClangBuiltLinux (kernel.org)"
    )
    notes: str = f"""Linux {plan["linux"]} · Google BBR v3 [{plan["google_tip"][:12]}](https://github.com/google/bbr/commit/{plan["google_tip"]})

Kernel release `{plan["abi"]}` · Alpine `{kernel_abi(plan, "apk")}`
Ubuntu `{llvm["ubuntu"]}` · LLVM/Clang `{llvm["version"]}` · {source} · [`{llvm["commit"][:12]}`](https://github.com/llvm/llvm-project/commit/{llvm["commit"]})
Build inputs `{plan["identity"]}`
Source `{plan["object_format"]}:{plan["commit"]}`

| Public key | SHA-256 |
| --- | --- |
| archive.asc | `{plan["keys"]["archive.asc"]}` |
| kvmnet.ec.pub | `{plan["keys"]["kvmnet.ec.pub"]}` |
| kvmnet.mldsa.pub | `{plan["keys"]["kvmnet.mldsa.pub"]}` |

OpenPGP `{plan["fingerprint"]}`

The project tools use the MIT license in `LICENSE`. The Linux and NVIDIA archives
retain their upstream terms. Corresponding source includes `project-source.tar.gz`,
the upstream archives, both patches and the six final kernel configurations.

Verify both Ed25519 and ML-DSA-65 signatures on `SHA256SUMS` using independently pinned keys.

<!-- kvmnet:{plan["identity"]} -->
"""
    subprocess.run(
        [
            "gh",
            "release",
            "create",
            plan["tag"],
            "--target",
            plan["commit"],
            "--title",
            plan["tag"],
            "--notes",
            notes,
            "--latest",
            *release_assets(files),
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
