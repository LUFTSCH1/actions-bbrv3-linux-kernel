"""Native build, configuration contract and QEMU boot gate."""

import argparse
import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterable, Mapping
from email.utils import formatdate
from pathlib import Path
from typing import Final

from ci import amdgpu, llvm, nvidia
from ci.licenses import kernel_notices
from ci.models import (
    BBR,
    AmdgpuModules,
    Arch,
    BuildResult,
    NetworkSizes,
    NvidiaModules,
    PackageFormat,
    SourceManifest,
    Toolchain,
)
from ci.naming import BRAND, FORMATS, kernel_abi, native_arch, package_files
from ci.package import ALPINE, package
from ci.source import algorithm, digest, linux_archive, source_hashes
from ci.validation import boot_samples, check_config, network_cflags, network_text_delta

ARCH: Final[dict[Arch, tuple[str, str]]] = {
    "x86_64": ("x86_64", "arch/x86/boot/bzImage"),
    "aarch64": ("arm64", "arch/arm64/boot/Image"),
}


def config_inputs(arch: Arch, fmt: PackageFormat) -> str:
    parts: list[str] = ["guest", "network", "netfilter", arch]
    if fmt != "apk":
        parts.append("host")
    if arch == "x86_64":
        parts.append("apk-x86_64" if fmt == "apk" else "host-x86_64")
    parts.append(fmt)
    return "\n".join(Path(f"config/{name}.config").read_text() for name in parts)


def configure_bbr(tree: Path, bbr: BBR) -> str:
    makefile: str = (tree / "net/ipv4/Makefile").read_text()
    obj: str = re.escape(bbr["file"][:-2]) + r"\.o\b"
    rules: list[str] = re.findall(
        r"^[ \t]*obj-\$\(CONFIG_(TCP_CONG_BBR3?)\)[ \t]*\+=[ \t]*" + obj + r"(?=[ \t#]|$)",
        makefile,
        re.M,
    )
    if len(rules) != 1:
        raise ValueError("Expected exactly one Google BBR Kbuild rule")
    symbol: str = rules[0]
    choice: str = symbol.replace("TCP_CONG_", "DEFAULT_")
    return f"CONFIG_{symbol}=y\nCONFIG_{choice}=y\n"


def unpack(src: Path, tree: Path, plan: SourceManifest) -> None:
    archive: Path = linux_archive(src, plan)
    if source_hashes(archive) != plan["source_sha256"]:
        raise ValueError("Source archive or BBR patch differs from the prepared inputs")
    patch: Path = src / "bbr.patch"
    tree.mkdir(parents=True)
    subprocess.run(["tar", "-xJf", archive, "--strip-components=1", "-C", tree], check=True)
    # Avoid Git discovering the outer checkout and silently skipping paths.
    subprocess.run(
        ["git", "apply", "--no-index", str(patch.resolve())],
        cwd=tree,
        env={**os.environ, "GIT_CEILING_DIRECTORIES": str(tree.parent.resolve())},
        check=True,
    )
    if algorithm(tree) != plan["bbr"]:
        raise ValueError("The applied TCP implementation differs from the prepared tree")


def network_sources(tree: Path, arch: Arch, fmt: PackageFormat, bbr: BBR) -> set[str]:
    sources: set[str] = set()
    for name in network_cflags(arch, fmt, bbr["file"]):
        path: Path = tree / name
        if path.is_file() and (path.parent / "Makefile").is_file():
            sources.add(name)
        elif path.name == bbr["file"]:
            raise ValueError(f"Missing BBR build target: {name}")
        else:
            print(f"Skipping unavailable optimization target: {name}", flush=True)
    return sources


def tune_network(tree: Path, flags: Mapping[str, str], default_level: str) -> None:
    # Append to upstream per-object flags in the disposable tree. Never override
    # architecture flags, sanitizer exclusions or the global Kbuild optimization.
    for source, level in flags.items():
        path: Path = tree / source
        makefile: Path = path.parent / "Makefile"
        with makefile.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(f"\nCFLAGS_REMOVE_{path.stem}.o += {default_level}\n")
            stream.write(f"CFLAGS_{path.stem}.o += {level}\n")


def check_network_commands(tree: Path, arch: Arch, flags: Mapping[str, str]) -> None:
    for source, expected in flags.items():
        path: Path = tree / source
        record: Path = path.with_name(f".{path.stem}.o.cmd")
        with record.open() as stream:
            command: list[str] = stream.readline().partition(";")[0].split()
        levels: list[str] = [arg for arg in command if re.fullmatch(r"-O[0-3gsz]|-Ofast", arg)]
        targets: list[str] = [arg for arg in command if arg.startswith("-march=")]
        # arm64 Kbuild normally uses the compiler baseline and sets -Wa,-march
        # separately for the assembler. Never infer ISA features from the runner.
        baseline: str = "-march=x86-64" if arch == "x86_64" else "-march=armv8-a"
        if (
            not levels
            or levels[-1] != expected
            or any(target != baseline for target in targets)
            or "-mcpu=native" in command
        ):
            raise ValueError(f"Unexpected Kbuild flags for {source}: {targets} {levels}")
        print(f"{source}: {arch} {levels[-1]}", flush=True)


def network_text_sizes(tree: Path, tools: Path, flags: Iterable[str]) -> dict[str, int]:
    sizes: dict[str, int] = {}
    for source in flags:
        obj: Path = (tree / source).with_suffix(".o")
        sections: dict[str, int] = elf_sections(obj, tools)
        sizes[source] = sum(
            size for name, size in sections.items() if name == ".text" or name.startswith(".text.")
        )
        if sizes[source] <= 0:
            raise ValueError(f"No native text in {obj}")
    return sizes


def index_modules(root: Path, symbols: Path, abi: str, fmt: PackageFormat) -> None:
    if fmt != "apk":
        subprocess.run(["depmod", "-b", root, "-F", symbols, abi], check=True)
        return

    # Ubuntu's kmod can lack zlib. Index the gzip modules with Alpine's own
    # tools and resolve a dependency chain without loading anything on the host.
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


def build(
    src: Path, tree: Path, root: Path, plan: SourceManifest, arch: Arch, fmt: PackageFormat
) -> tuple[Path, Toolchain, NetworkSizes | None, NvidiaModules | None]:
    karch, filename = ARCH[arch]
    fragment: Path = tree.parent / "guest.config"
    fragment.write_text(config_inputs(arch, fmt) + configure_bbr(tree, plan["bbr"]))
    abi: str = kernel_abi(plan, fmt)
    # Use one LLVM installation for Kconfig probes, kernel and module stripping.
    tools: Path = llvm.build_tools(plan["llvm"])
    env: dict[str, str] = dict(
        os.environ,
        ARCH=karch,
        LLVM=f"{tools}/",
        PATH=f"{tools}:{os.environ['PATH']}",
        KBUILD_BUILD_USER=BRAND,
        KBUILD_BUILD_HOST="github",
        KBUILD_BUILD_VERSION="1",
        KBUILD_BUILD_TIMESTAMP=formatdate(plan["serial"], usegmt=True),
        SOURCE_DATE_EPOCH=str(plan["serial"]),
        KCONFIG_ALLCONFIG=str(fragment.resolve()),
        LOCALVERSION=abi[len(plan["version"]) :],
        GIT_CEILING_DIRECTORIES=str(tree.parent.resolve()),
    )

    def make(*args: str) -> None:
        subprocess.run(["make", "-C", tree, *args], env=env, check=True)

    # Surface upstream renames and changed dependencies without making every
    # optional symbol a release blocker. Check the resolved guest ABI below.
    make("KCONFIG_WARN_UNKNOWN_SYMBOLS=1", "KCONFIG_WARN_CHANGED_INPUT=1", "alldefconfig")
    config: Path = tree / ".config"
    toolchain: Toolchain = check_config(
        config.read_text(),
        arch,
        fmt,
        plan["bbr"],
        plan["llvm"],
        sources=network_sources(tree, arch, fmt, plan["bbr"]),
    )
    print("Kernel toolchain:", toolchain, flush=True)
    jobs: str = f"-j{len(os.sched_getaffinity(0))}"
    flags: dict[str, str] = toolchain["network_cflags"]
    baseline: dict[str, int] | None = None
    comparison: NetworkSizes | None = None
    if flags and fmt == "apk":
        # Alpine uses native ELF objects. ThinLTO builds have bitcode at this stage.
        make(jobs, *(str(Path(src).with_suffix(".o")) for src in flags))
        check_network_commands(tree, arch, dict.fromkeys(flags, "-Os"))
        baseline = network_text_sizes(tree, tools, flags)
    tune_network(tree, flags, toolchain["optimization"])
    make(jobs, Path(filename).name, "modules")
    check_network_commands(tree, arch, flags)
    if baseline is not None:
        optimized: dict[str, int] = network_text_sizes(tree, tools, flags)
        comparison = {
            "-Os": baseline,
            "-O2": optimized,
            "delta": network_text_delta(baseline, optimized, flags),
        }
        print("Network object text bytes:", comparison, flush=True)
    if (tree / "include/config/kernel.release").read_text().strip() != abi:
        raise ValueError("Unexpected kernel ABI")
    # Kbuild normally runs the host depmod. Index once with a compatible kmod.
    make(
        "modules_install",
        "DEPMOD=true",
        "INSTALL_MOD_STRIP=1",
        f"INSTALL_MOD_PATH={root.resolve()}",
    )
    mods: Path = root / "lib/modules" / abi
    for name in ("source", "build"):
        (mods / name).unlink(missing_ok=True)
    if any(path.is_symlink() for path in root.rglob("*")):
        raise ValueError("Unexpected symlink in the module tree")
    index_modules(root, tree / "System.map", abi, fmt)
    boot: Path = root / "boot"
    boot.mkdir()
    suffix: str = "kvmnet" if fmt == "apk" else abi
    image: Path = boot / f"vmlinuz-{suffix}"
    shutil.copyfile(tree / filename, image)
    shutil.copyfile(config, boot / f"config-{suffix}")
    driver: NvidiaModules | None = None
    if fmt != "apk":
        shutil.copyfile(tree / "System.map", boot / f"System.map-{suffix}")
        driver = nvidia.build(src, tree, root, abi, env)
    return image, toolchain, comparison, driver


def elf_sections(binary: Path, tools: Path) -> dict[str, int]:
    output: str = subprocess.check_output([tools / "llvm-size", "-A", "-d", binary], text=True)
    return {k: int(v) for k, v in re.findall(r"^[ \t]*(\.\S+)[ \t]+(\d+)\b", output, re.M)}


def section_sizes(tree: Path, tools: Path) -> dict[str, int]:
    # Exclude the build's DWARF and symbol tables.
    sections: dict[str, int] = elf_sections(tree / "vmlinux", tools)
    return {k: v for k, v in sections.items() if k in (".text", ".rodata", ".data", ".bss", ".BTF")}


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser()
    parser.add_argument("format", choices=FORMATS)
    fmt: PackageFormat = parser.parse_args().format
    arch: Arch = native_arch()
    src: Path = Path("out/source")
    plan: SourceManifest = json.loads((src / "manifest.json").read_text())
    tree: Path = Path("work/linux-build")
    root: Path = Path("work/root")
    dest: Path = Path("out") / f"{fmt}-{arch}"
    dest.mkdir(parents=True)
    unpack(src, tree, plan)
    try:
        image, toolchain, comparison, driver = build(src, tree, root, plan, arch, fmt)
    finally:
        if (tree / ".config").is_file():
            shutil.copyfile(tree / ".config", dest / "kernel.config")
    abi: str = kernel_abi(plan, fmt)
    ram: int = 192 if fmt == "apk" else 512
    subprocess.run(
        [
            "sh",
            "tests/boot.sh",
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
    amd: AmdgpuModules | None = None
    if fmt != "apk":
        amd = amdgpu.split(tree, root, abi)
        # Validate the base index after splitting. RPM regenerates it at install.
        index_modules(root, tree / "System.map", abi, fmt)
    kernel_notices(tree, root, fmt, abi)
    size: int = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
    package(root, dest, plan, arch, fmt)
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
    (dest / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(result)


if __name__ == "__main__":
    main()
