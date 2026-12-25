"""Inspect installed modules and build the format-specific module index."""

import gzip
import os
import re
import subprocess
from pathlib import Path
from typing import Final

from ci.core.artifacts import ALPINE, SCRIPTS
from ci.core.models import PackageFormat

# The inventory and packaging gate must agree on the suffix Kbuild installs. Alpine enables
# automatic gzip compression. The signed server profiles ship plain ELF modules.
# https://github.com/torvalds/linux/blob/v7.4/kernel/module/Kconfig#L340-L390
MODULE_SUFFIX: Final[dict[PackageFormat, str]] = {"apk": ".ko.gz", "deb": ".ko", "rpm": ".ko"}


# Use section headers to distinguish metadata from string literals in code. Read Alpine's
# gzip payload in memory and never rewrite a signed module. Check the actual staged modules,
# including the shared DRM and both compute drivers, before splitting or packaging them.
# https://github.com/torvalds/linux/blob/v7.4/scripts/Makefile.modinst#L145-L156
# https://docs.python.org/3.11/library/gzip.html#gzip.decompress
# https://llvm.org/docs/CommandGuide/llvm-readelf.html#options
def check_modules(directory: Path, tools: Path, work: Path, fmt: PackageFormat) -> list[Path]:
    files: list[Path] = sorted(directory.rglob("*.ko*"))
    if not files:
        raise ValueError(f"No installed modules in {directory}")
    prefix: bytes = os.fsencode(work.resolve()) + b"/"
    for path in files:
        if not path.name.endswith(MODULE_SUFFIX[fmt]):
            raise ValueError(f"Unexpected module format: {path}")
        data: bytes = path.read_bytes()
        if fmt == "apk":
            data = gzip.decompress(data)
        if prefix in data:
            raise ValueError(f"Build path in {path}")
        headers: bytes = subprocess.check_output(
            [tools / "llvm-readelf", "--wide", "--sections", "-"], input=data
        )
        # Linux requires a symbol table. Our modules also carry metadata and a build ID.
        # Relocation names vary with the target section, so test resolution on real objects
        # instead of requiring a .rela.text section in data-only modules.
        # https://github.com/torvalds/linux/blob/v7.4/kernel/module/main.c#L2094-L2118
        # https://github.com/torvalds/linux/blob/v7.4/kernel/module/main.c#L2195-L2215
        # https://github.com/torvalds/linux/blob/v7.4/Makefile#L1229-L1231
        # https://github.com/torvalds/linux/blob/v7.4/kernel/module/main.c#L1633-L1653
        names: set[str] = set(re.findall(r"^ *\[ *\d+\] +(\.\S+)", headers.decode(), re.M))
        missing: set[str] = {".symtab", ".modinfo", ".note.gnu.build-id"} - names
        if missing:
            raise ValueError(f"Missing module sections in {path}: {sorted(missing)}")
        extra: set[str] = {name for name in names if name.startswith((".debug", ".zdebug"))}
        extra.update(names & {".comment", ".llvm_addrsig"})
        if extra:
            raise ValueError(f"Unstripped sections in {path}: {sorted(extra)}")
    return files


# Verify the same installed objects we inspected, before a split can hide a missing signature.
# CONFIG_MODULE_SIG_ALL asks Kbuild to sign at install time. A trailer alone does not prove the
# signature is valid, and external sign-file failures can be nonfatal. APK deliberately ships
# unsigned gzip modules. Separate output trees keep the extractor in source and the key in certs.
# https://docs.kernel.org/admin-guide/module-signing.html#signed-modules-and-stripping
# https://github.com/torvalds/linux/blob/v7.4/scripts/Makefile.modinst#L99-L110
# https://docs.kernel.org/kbuild/kbuild.html#kbuild-output
def check_staged_modules(directory: Path, tools: Path, tree: Path, fmt: PackageFormat) -> None:
    files: list[Path] = check_modules(directory, tools, tree.parent, fmt)
    if fmt != "apk":
        source: Path = tree / "source" if (tree / "source").is_symlink() else tree
        subprocess.run(["sh", SCRIPTS / "verify-modules.sh", source, tree, *files], check=True)


# Index the staged tree against its System.map and explicit ABI. The running build host may have a
# different kernel.
# https://manpages.debian.org/trixie/kmod/depmod.8.en.html#OPTIONS
# https://docs.kernel.org/kbuild/kbuild.html#install-mod-path
def index_modules(root: Path, symbols: Path, abi: str, fmt: PackageFormat) -> None:
    if fmt != "apk":
        subprocess.run(["depmod", "-b", root, "-F", symbols, abi], check=True)
        return

    # The runner may lack zlib support. Index the gzip modules with Alpine's own kmod and
    # resolve a real dependency chain in show-only mode without loading host modules.
    # https://github.com/torvalds/linux/blob/v7.4/kernel/module/Kconfig#L346-L398
    # https://manpages.debian.org/trixie/kmod/modprobe.8.en.html#OPTIONS
    modules: Path = root / "lib/modules" / abi
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{modules.resolve()}:/lib/modules/{abi}",
            "-v",
            f"{symbols.resolve()}:/System.map:ro",
            ALPINE,
            "sh",
            "-ec",
            "apk add --no-cache kmod\n"
            '/sbin/depmod -a -F /System.map "$1"\n'
            '/sbin/modprobe -S "$1" --show-depends sch_fq_pie',
            "index-modules",
            abi,
        ],
        check=True,
    )


# Kbuild lists the built-in modules separately. Inventory loadable files after the package
# split so compressed names, out-of-tree modules and the shared DRM owner match the payloads.
# https://docs.kernel.org/kbuild/kbuild.html#modules-builtin
# https://docs.kernel.org/kbuild/modules.html#module-installation
def module_inventory(root: Path, abi: str, fmt: PackageFormat) -> str:
    relative: Path = Path("lib/modules" if fmt == "apk" else "usr/lib/modules") / abi
    base: Path = root / relative
    groups: dict[str, list[str]] = {"builtin": (base / "modules.builtin").read_text().splitlines()}
    owners: dict[str, Path] = {"image": base}
    if fmt != "apk":
        for name in ("drm", "amdgpu", "nvidia"):
            owners[name] = root.parent / name / relative
    for name, directory in owners.items():
        groups[name] = [
            p.relative_to(directory).as_posix()
            for p in directory.rglob(f"*{MODULE_SUFFIX[fmt]}")
            if p.is_file()
        ]
    if not all(groups.values()):
        raise ValueError("Empty kernel module inventory group")
    return "".join(f"{role}\t{path}\n" for role, paths in groups.items() for path in sorted(paths))


# Read fields from the exact staged file to avoid resolving modules for the running host.
# https://manpages.debian.org/trixie/kmod/modinfo.8.en.html#OPTIONS
def field(module: Path, name: str) -> str:
    return subprocess.check_output(["modinfo", "-F", name, module], text=True).strip()
