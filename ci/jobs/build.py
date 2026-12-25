"""Build, boot and package one native matrix target."""

import argparse
import json
import shutil
import subprocess
from pathlib import Path

from ci.core.artifacts import OUTPUT, ROOT, SOURCE, digest, read_record
from ci.core.models import AmdgpuModules, Arch, BuildResult, PackageFormat, SourceManifest
from ci.core.naming import FORMATS, kernel_abi, native_arch, package_files
from ci.jobs import job_parser
from ci.kernel import amdgpu
from ci.kernel.build import build, section_sizes, unpack
from ci.kernel.modules import index_modules, module_inventory
from ci.kernel.validation import BOOT_RAM_MIB, boot_samples, check_build_result
from ci.packaging.native import package
from ci.upstream import llvm
from ci.upstream.licenses import kernel_notices


# Use the runner's architecture and the frozen manifest. Do not rediscover or mix upstream sources
# in a matrix worker.
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idstrategymatrix
# https://docs.kernel.org/kbuild/llvm.html#the-llvm-argument
def main() -> None:
    parser: argparse.ArgumentParser = job_parser(__doc__)
    parser.add_argument("format", choices=FORMATS)
    fmt: PackageFormat = parser.parse_args().format
    arch: Arch = native_arch()
    src: Path = SOURCE
    plan = read_record((src / "manifest.json").read_text(), SourceManifest)
    tree: Path = Path("work/linux-build")
    root: Path = Path("work/root")
    dest: Path = OUTPUT / f"{fmt}-{arch}"
    dest.mkdir(parents=True)
    unpack(src, tree, plan)
    try:
        image, toolchain, comparison, driver = build(src, tree, root, plan, arch, fmt)
    finally:
        if (tree / ".config").is_file():
            shutil.copyfile(tree / ".config", dest / "kernel.config")
    abi: str = kernel_abi(plan, fmt)
    # Require evidence for the same fixed guest memory budget we report before packaging.
    # https://www.qemu.org/docs/master/system/invocation.html#hxtool-0
    ram: int = BOOT_RAM_MIB[fmt]
    subprocess.run(
        [
            "sh",
            ROOT / "tests/guest/boot.sh",
            image,
            arch,
            str(ram),
            abi,
            plan["bbr"]["name"],
            dest / "boot.log",
            root,
            fmt,
        ],
        check=True,
    )
    samples: dict[str, dict[str, int]] = boot_samples(dest, arch, fmt, abi, plan["bbr"]["name"])
    # Test the in-tree GPU first, then split out the optional modules and regenerate indexes for
    # the lean base. No base dependency may point into the detached tree.
    # https://manpages.debian.org/trixie/kmod/depmod.8.en.html#OPTIONS
    # https://docs.kernel.org/kbuild/kbuild.html#modules-order
    amd: AmdgpuModules | None = None
    if fmt != "apk":
        amd = amdgpu.split(root, abi)
        # Validate the base index after splitting. RPM regenerates it at install.
        index_modules(root, tree / "System.map", abi, fmt)
    kernel_notices(tree, root, fmt, abi)
    # Check the full filename set and hash the unsigned bytes. The signing job recomputes these
    # measurements before importing keys.
    # https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
    # https://github.com/actions/upload-artifact/blob/cf430e030ddbb5b0abf93d22962f4752f3646cd9/README.md#L253-L273
    size: int = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
    package(root, dest, plan, arch, fmt)
    (dest / "modules.txt").write_text(module_inventory(root, abi, fmt))
    files: dict[str, str] = package_files(plan, fmt, arch)
    if set(files) != {p.name for p in dest.glob(f"*.{fmt}")}:
        raise ValueError(f"Unexpected {fmt} filenames, expected {list(files)}")
    result: BuildResult = {
        "identity": plan["identity"],
        "abi": abi,
        "format": fmt,
        "arch": arch,
        "source_sha256": plan["source_sha256"],
        "unsigned_sha256": {name: digest(dest / name) for name in files},
        "modules_sha256": digest(dest / "modules.txt"),
        "toolchain": toolchain,
        "boot_memory_kib": samples["max"],
        "sections_bytes": section_sizes(tree, llvm.build_tools(plan["llvm"])),
        "ram_mib": ram,
        "payload_bytes": size,
        "image_bytes": image.stat().st_size,
    }
    if comparison:
        result["network_text_bytes"] = comparison
    if driver:
        result["nvidia"] = driver
    if amd:
        result["amdgpu"] = amd
    if "qemu64" in samples:
        result["qemu64_memory_kib"] = samples["qemu64"]
    check_build_result(result)
    (dest / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(result)


if __name__ == "__main__":
    main()
