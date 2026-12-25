"""Native build, configuration contract and QEMU boot gate."""

import argparse
import gzip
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
from ci.kconfig import config_inputs, config_values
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
from ci.naming import FORMATS, PROJECT_NAME, build_user, kernel_abi, native_arch, package_files
from ci.package import ALPINE, package
from ci.source import algorithm, digest, linux_archive, source_hashes
from ci.validation import (
    BOOT_RAM_MIB,
    KERNEL_SECTIONS,
    boot_samples,
    check_build_result,
    check_config,
    network_cflags,
    network_text_delta,
)

# Use the bootable x86 bzImage and uncompressed arm64 Image. The latter must be loadable without a
# decompressor in firmware. Both image rules already invoke objcopy -S and remove .comment.
# Preserve their boot headers, runtime symbols and BTF. Never run strip on the final images.
# https://github.com/torvalds/linux/blob/v7.4/arch/x86/boot/compressed/Makefile#L119-L121
# https://github.com/torvalds/linux/blob/v7.4/arch/arm64/boot/Makefile#L17-L23
# https://docs.kernel.org/arch/x86/boot.html#the-real-mode-kernel-header
# https://docs.kernel.org/arch/arm64/booting.html#booting-aarch64-linux
ARCH: Final[dict[Arch, tuple[str, str]]] = {
    "x86_64": ("x86_64", "arch/x86/boot/bzImage"),
    "aarch64": ("arm64", "arch/arm64/boot/Image"),
}


# Kbuild uses these options on the installed copy before signing or compression. After final
# module linking, drop producer comments and Clang's link-time address-significance table.
# Bare llvm-strip defaults to --strip-all and loses the symbol table required by the loader.
# https://docs.kernel.org/kbuild/kbuild.html#install-mod-strip
# https://github.com/torvalds/linux/blob/v7.4/scripts/package/builddeb#L35-L40
# https://github.com/torvalds/linux/blob/v7.4/scripts/Makefile.modinst#L76-L125
# https://docs.kernel.org/admin-guide/module-signing.html#signed-modules-and-stripping
# https://llvm.org/docs/CommandGuide/llvm-strip.html#cmdoption-llvm-strip-strip-debug
# https://llvm.org/docs/CommandGuide/llvm-strip.html#cmdoption-llvm-strip-remove-section
# https://gabi.xinuos.com/elf/03-sheader.html#special-sections
# https://llvm.org/docs/Extensions.html#sht-llvm-addrsig-section-address-significance-table
MODULE_STRIP: Final[str] = "--strip-debug --remove-section=.comment --remove-section=.llvm_addrsig"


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
        subprocess.run(["sh", "ci/verify-modules.sh", source, tree, *files], check=True)


# Require exactly one native object mapping before asking Kconfig to build BBR in. A stale second
# target would leak a second public algorithm.
# https://docs.kernel.org/kbuild/makefiles.html#goal-definitions
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/Makefile#L47-L48
def configure_bbr(tree: Path, bbr: BBR) -> str:
    makefile: str = (tree / "net/ipv4/Makefile").read_text()
    rules: list[str] = re.findall(
        r"^[ \t]*obj-\$\(CONFIG_TCP_CONG_BBR\)[ \t]*\+=[ \t]*tcp_bbr\.o[ \t]*(?:#.*)?$",
        makefile,
        re.M,
    )
    if bbr != {"name": "bbr", "file": "tcp_bbr.c"} or len(rules) != 1 or "tcp_bbr3.o" in makefile:
        raise ValueError("Expected one native BBR v3 Kbuild rule")
    return "CONFIG_TCP_CONG_BBR=y\nCONFIG_DEFAULT_BBR=y\n"


# Recheck all prepared inputs in the receiving job. Strip only the outer kernel directory from the
# verified tar.
# https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
# https://manpages.debian.org/trixie/tar/tar.1.en.html#OPTIONS
def unpack(src: Path, tree: Path, plan: SourceManifest) -> None:
    archive: Path = linux_archive(src, plan)
    if source_hashes(archive) != plan["source_sha256"]:
        raise ValueError("Source archive or BBR patch differs from the prepared inputs")
    patch: Path = src / "bbr.patch"
    tree.mkdir(parents=True)
    subprocess.run(["tar", "-xJf", archive, "--strip-components=1", "-C", tree], check=True)
    # A tar tree below a checkout has no index of its own. Stop Git discovery at the parent so
    # patch paths are relative to the extracted Linux tree.
    # https://git-scm.com/docs/git-apply.html#_options
    # https://git-scm.com/docs/git.html#Documentation/git.txt-GITCEILINGDIRECTORIES
    subprocess.run(
        ["git", "apply", "--no-index", str(patch.resolve())],
        cwd=tree,
        env={**os.environ, "GIT_CEILING_DIRECTORIES": str(tree.parent.resolve())},
        check=True,
    )
    if algorithm(tree) != plan["bbr"]:
        raise ValueError("The applied TCP implementation differs from the prepared tree")


# Per-object flags belong to the directory that builds the object. Only the negotiated BBR target
# is mandatory across upstream renames.
# https://docs.kernel.org/kbuild/makefiles.html#compilation-flags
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


# Use Kbuild's per-file removal and addition rules. Do not change optimization, ISA or assembler
# flags globally.
# https://docs.kernel.org/kbuild/makefiles.html#compilation-flags
def tune_network(tree: Path, flags: Mapping[str, str], default_level: str) -> None:
    # Append to upstream per-object flags in the disposable tree. Never override
    # architecture flags, sanitizer exclusions or the global Kbuild optimization.
    for source, level in flags.items():
        path: Path = tree / source
        makefile: Path = path.parent / "Makefile"
        with makefile.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(f"\nCFLAGS_REMOVE_{path.stem}.o += {default_level}\n")
            stream.write(f"CFLAGS_{path.stem}.o += {level}\n")


# Check the saved compile command after all flag layers. Reject a lost optimization override or a
# CPU target tied to the hosted runner.
# https://github.com/torvalds/linux/blob/v7.4/scripts/Kbuild.include#L165-L207
# https://clang.llvm.org/docs/CommandGuide/clang.html#code-generation-options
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


# Count executable text and its named subsections in native objects. A file size would also
# include debug info, relocations and symbols.
# https://llvm.org/docs/CommandGuide/llvm-size.html#options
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


# This job builds in one fresh source tree. Other make invocations can export O=, M= or a
# different Kconfig path. Do not inherit their command-line assignments or redirect our output.
# Keep ordinary environment settings such as the executable search path and temporary directory.
# https://www.gnu.org/software/make/manual/html_node/Options_002fRecursion.html
# https://www.gnu.org/software/make/manual/html_node/MAKEFILES-Variable.html
# https://github.com/torvalds/linux/blob/v7.4/Makefile#L135-L206
# https://docs.kernel.org/kbuild/kbuild.html#kbuild-output
# https://docs.kernel.org/kbuild/kconfig.html#environment-variables
# https://github.com/torvalds/linux/blob/v7.4/scripts/kconfig/confdata.c#L273-L302
BUILD_OVERRIDES: Final = frozenset(
    {
        "MAKEFLAGS",
        "GNUMAKEFLAGS",
        "MAKEFILES",
        "MAKEOVERRIDES",
        "KBUILD_OUTPUT",
        "KBUILD_EXTMOD",
        "KBUILD_EXTMOD_OUTPUT",
        "KBUILD_KCONFIG",
        "KCONFIG_CONFIG",
        "KCONFIG_DEFCONFIG_LIST",
        "KCONFIG_AUTOCONFIG",
        "KCONFIG_AUTOHEADER",
        "KCONFIG_RUSTCCFG",
        "CONFIG_",
    }
)


# Share one native target and toolchain across configuration, the optional size comparison,
# the final link and module staging. Each make invocation receives the same isolated environment.
# https://docs.kernel.org/kbuild/llvm.html#the-llvm-argument
# https://docs.python.org/3.11/library/subprocess.html#subprocess.run
class KernelBuild:
    def __init__(self, tree: Path, plan: SourceManifest, arch: Arch, fmt: PackageFormat) -> None:
        self.tree = tree
        self.plan = plan
        self.arch = arch
        self.fmt = fmt
        self.abi = kernel_abi(plan, fmt)
        self.image = tree / ARCH[arch][1]
        self.fragment = tree.parent / "guest.config"
        self.tools = llvm.build_tools(plan["llvm"])
        self.env = self.environment()
        # Limit parallel compilation to CPUs available to the current process, including on
        # constrained runners.
        # https://docs.python.org/3.11/library/os.html#os.sched_getaffinity
        # https://www.gnu.org/software/make/manual/html_node/Parallel.html
        self.jobs: str = f"-j{len(os.sched_getaffinity(0))}"

    def environment(self) -> dict[str, str]:
        inherited = {key: value for key, value in os.environ.items() if key not in BUILD_OVERRIDES}
        # Use the trailing slash for a tool directory. Stamp every matrix target with the same release
        # time and build identity instead of ephemeral runner details.
        # https://docs.kernel.org/kbuild/llvm.html#the-llvm-argument
        # https://docs.kernel.org/kbuild/reproducible-builds.html#timestamps
        # https://docs.kernel.org/kbuild/reproducible-builds.html#user-host
        # https://github.com/torvalds/linux/blob/v7.4/scripts/mkcompile_h#L8-L27
        # The release serial already distinguishes rebuilds. Pin the UTS build counter to #1
        # so intermediate links cannot change the banner. Use one LLVM installation throughout.
        # https://github.com/torvalds/linux/blob/v7.4/init/Makefile#L24-L38
        # Map __FILE__ and DWARF for C and preprocessed assembly. Keep DWARF until pahole has
        # produced the kernel's BTF. The external driver adds its own source directory below.
        # https://docs.kernel.org/kbuild/reproducible-builds.html#absolute-filenames
        # https://clang.llvm.org/docs/ClangCommandLineReference.html#cmdoption-clang-ffile-prefix-map
        # https://github.com/torvalds/linux/blob/v7.4/Makefile#L1226-L1227
        # https://github.com/torvalds/linux/blob/v7.4/scripts/gen-btf.sh#L5-L15
        prefix_map: str = f"-ffile-prefix-map={self.tree.resolve()}=."
        return dict(
            inherited,
            ARCH=ARCH[self.arch][0],
            LLVM=f"{self.tools}/",
            PATH=f"{self.tools}:{inherited['PATH']}",
            KCFLAGS=prefix_map,
            KAFLAGS=prefix_map,
            INSTALL_MOD_STRIP=MODULE_STRIP,
            KBUILD_BUILD_USER=build_user(),
            KBUILD_BUILD_HOST=PROJECT_NAME,
            KBUILD_BUILD_VERSION="1",
            KBUILD_BUILD_TIMESTAMP=formatdate(self.plan["serial"], usegmt=True),
            SOURCE_DATE_EPOCH=str(self.plan["serial"]),
            KCONFIG_ALLCONFIG=str(self.fragment.resolve()),
            LOCALVERSION=self.abi[len(self.plan["version"]) :],
            GIT_CEILING_DIRECTORIES=str(self.tree.parent.resolve()),
        )

    # Keep the workspace argument separate from target names and variable assignments.
    # https://www.gnu.org/software/make/manual/html_node/Options-Summary.html
    def make(self, *args: str) -> None:
        subprocess.run(["make", "-C", self.tree, *args], env=self.env, check=True)

    # Pass a single miniconfig to alldefconfig and check the resolved architecture.
    # https://docs.kernel.org/kbuild/kconfig.html#environment-variables
    # https://docs.kernel.org/kbuild/kbuild.html#arch
    def configure(self) -> Toolchain:
        tree, plan, arch, fmt = self.tree, self.plan, self.arch, self.fmt
        # Validate the complete request before Kconfig can collapse an override. Keep
        # the appended TCP choices on separate lines even after a fragment lost its LF.
        # https://github.com/torvalds/linux/blob/v7.4/scripts/kconfig/confdata.c#L538-L547
        requested = config_inputs(arch, fmt).rstrip("\n") + "\n" + configure_bbr(tree, plan["bbr"])
        config_values(requested)
        self.fragment.write_text(requested)
        # Preserve upstream diagnostics, then check the resolved values here and again at signing.
        # A removed option explicitly set to n may legitimately disappear from .config.
        # https://docs.kernel.org/kbuild/kconfig.html#environment-variables
        self.make("KCONFIG_WARN_UNKNOWN_SYMBOLS=1", "KCONFIG_WARN_CHANGED_INPUT=1", "alldefconfig")
        toolchain: Toolchain = check_config(
            (self.tree / ".config").read_text(),
            arch,
            fmt,
            plan["bbr"],
            plan["llvm"],
            sources=network_sources(tree, arch, fmt, plan["bbr"]),
        )
        print("Kernel toolchain:", toolchain, flush=True)
        return toolchain

    def compile(self, toolchain: Toolchain) -> NetworkSizes | None:
        tree, arch = self.tree, self.arch
        flags: dict[str, str] = toolchain["network_cflags"]
        baseline: dict[str, int] | None = None
        # Measure stock and tuned objects in one tree. Changing a saved command invalidates its
        # object. ThinLTO intermediates contain IR and cannot supply native section sizes.
        # https://clang.llvm.org/docs/ThinLTO.html#clang-llvm
        # https://docs.kernel.org/kbuild/makefiles.html#command-change-detection
        if flags and self.fmt == "apk":
            # Alpine uses native ELF objects. ThinLTO builds have bitcode at this stage.
            self.make(self.jobs, *(str(Path(src).with_suffix(".o")) for src in flags))
            check_network_commands(tree, arch, dict.fromkeys(flags, "-Os"))
            baseline = network_text_sizes(tree, self.tools, flags)
        tune_network(tree, flags, toolchain["optimization"])
        self.make(self.jobs, self.image.name, "modules")
        check_network_commands(tree, arch, flags)
        if baseline is None:
            return None
        optimized = network_text_sizes(tree, self.tools, flags)
        comparison: NetworkSizes = {
            "-Os": baseline,
            "-O2": optimized,
            "delta": network_text_delta(baseline, optimized, flags),
        }
        print("Network object text bytes:", comparison, flush=True)
        return comparison

    def stage(self, root: Path) -> Path:
        tree, abi, fmt = self.tree, self.abi, self.fmt
        # Verify the release before staging. Kbuild strips debug symbols before signing. Defer
        # indexing to the format-specific kmod above.
        # https://github.com/torvalds/linux/blob/v7.4/Makefile#L1450-L1457
        # https://github.com/torvalds/linux/blob/v7.4/scripts/Makefile.modinst#L74-L125
        if (tree / "include/config/kernel.release").read_text().strip() != abi:
            raise ValueError("Unexpected kernel ABI")
        # Kbuild normally runs the host depmod. Index once with a compatible kmod.
        self.make(
            "modules_install",
            "DEPMOD=true",
            f"INSTALL_MOD_PATH={root.resolve()}",
        )
        # Remove build-tree links only. Reject unexpected links before packaging and preserve Kbuild's
        # own ordering and built-in inventories.
        # https://github.com/torvalds/linux/blob/v7.4/scripts/Makefile.modinst#L14-L52
        # https://docs.kernel.org/kbuild/kbuild.html#modules-order
        mods: Path = root / "lib/modules" / abi
        for name in ("source", "build"):
            (mods / name).unlink(missing_ok=True)
        if any(path.is_symlink() for path in root.rglob("*")):
            raise ValueError("Unexpected symlink in the module tree")
        check_staged_modules(mods, self.tools, tree, fmt)
        index_modules(root, tree / "System.map", abi, fmt)
        # Alpine derives its boot names from a stable flavour. Other formats keep a separate image and
        # map per ABI for parallel installs.
        # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L15-L32
        # https://docs.kernel.org/kbuild/modules.html#module-installation
        boot: Path = root / "boot"
        boot.mkdir()
        suffix: str = "kvmnet" if fmt == "apk" else abi
        image: Path = boot / f"vmlinuz-{suffix}"
        shutil.copyfile(self.image, image)
        shutil.copyfile(tree / ".config", boot / f"config-{suffix}")
        if fmt != "apk":
            shutil.copyfile(tree / "System.map", boot / f"System.map-{suffix}")
        return image


# Build external modules only after staging the exact kernel and checking its release.
# https://docs.kernel.org/kbuild/modules.html#module-versioning
def build(
    src: Path, tree: Path, root: Path, plan: SourceManifest, arch: Arch, fmt: PackageFormat
) -> tuple[Path, Toolchain, NetworkSizes | None, NvidiaModules | None]:
    kernel = KernelBuild(tree, plan, arch, fmt)
    toolchain = kernel.configure()
    comparison = kernel.compile(toolchain)
    image = kernel.stage(root)
    driver: NvidiaModules | None = None
    if fmt != "apk":
        driver = nvidia.build(src, tree, root, kernel.abi, kernel.env, jobs=kernel.jobs)
        check_staged_modules(root.parent / "nvidia", kernel.tools, tree, fmt)
    return image, toolchain, comparison, driver


# Use decimal System V section output consistently. Report selected linked sections separately
# from compressed boot files.
# https://llvm.org/docs/CommandGuide/llvm-size.html#options
def elf_sections(binary: Path, tools: Path) -> dict[str, int]:
    output: str = subprocess.check_output([tools / "llvm-size", "-A", "-d", binary], text=True)
    return {k: int(v) for k, v in re.findall(r"^[ \t]*(\.\S+)[ \t]+(\d+)\b", output, re.M)}


# Track the selected loadable sections and BTF separately from debug and symbol tables. A change
# to DWARF alone should not change this comparison.
# https://llvm.org/docs/CommandGuide/llvm-size.html#options
# https://docs.kernel.org/bpf/btf.html#introduction
def section_sizes(tree: Path, tools: Path) -> dict[str, int]:
    sections: dict[str, int] = elf_sections(tree / "vmlinux", tools)
    return {k: v for k, v in sections.items() if k in KERNEL_SECTIONS}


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


# Use the runner's architecture and the frozen manifest. Do not rediscover or mix upstream sources
# in a matrix worker.
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idstrategymatrix
# https://docs.kernel.org/kbuild/llvm.html#the-llvm-argument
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
    # Require evidence for the same fixed guest memory budget we report before packaging.
    # https://www.qemu.org/docs/master/system/invocation.html#hxtool-0
    ram: int = BOOT_RAM_MIB[fmt]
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
