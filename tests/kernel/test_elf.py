"""LLVM target, ELF metadata and module staging checks."""

import gzip
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ci.core.models import Arch, PackageFormat, Toolchain
from ci.core.naming import FORMATS
from ci.kernel import build, modules
from ci.kernel.validation import check_config
from ci.upstream import llvm
from tests.fixtures import BBR3, LLVM_PIN, generated_config


# Use the same file list for ELF inspection and detached signature verification. The base
# image, private AMD helpers, shared DRM and external NVIDIA modules all need coverage.
# https://docs.kernel.org/admin-guide/module-signing.html#signed-modules-and-stripping
class ElfTests(unittest.TestCase):
    def test_staged_module_coverage(self) -> None:
        tree: Path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tools: Path = tree / "tools"
        payload: Path = tree / "payload"
        files: list[Path] = [payload / f"{name}.ko" for name in ("veth", "amdgpu", "drm")]
        for fmt in FORMATS:
            with (
                self.subTest(fmt=fmt),
                patch("ci.kernel.modules.check_modules", return_value=files) as inspect,
                patch("ci.kernel.modules.subprocess.run") as verify,
            ):
                modules.check_staged_modules(payload, tools, tree, fmt)
                inspect.assert_called_once_with(payload, tools, tree.parent, fmt)
                if fmt == "apk":
                    verify.assert_not_called()
                else:
                    verify.assert_called_once_with(
                        ["sh", Path("ci/scripts/verify-modules.sh").resolve(), tree, tree, *files],
                        check=True,
                    )

    # With separate Kbuild output, use the source extractor and the output certificate. A
    # verification failure must stop the build before packaging even if make succeeded.
    # https://docs.kernel.org/kbuild/kbuild.html#kbuild-output
    # https://docs.python.org/3.11/library/subprocess.html#subprocess.run
    def test_external_signature_failure_stops_staging(self) -> None:
        tree: Path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tree / "source").symlink_to(tree.parent, target_is_directory=True)
        files: list[Path] = [tree / "nvidia.ko", tree / "nvidia-uvm.ko"]
        with (
            patch("ci.kernel.modules.check_modules", return_value=files),
            patch(
                "ci.kernel.modules.subprocess.run",
                side_effect=subprocess.CalledProcessError(1, "sh"),
            ) as verify,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            modules.check_staged_modules(tree / "nvidia", tree / "tools", tree, "rpm")
        verify.assert_called_once_with(
            ["sh", Path("ci/scripts/verify-modules.sh").resolve(), tree / "source", tree, *files],
            check=True,
        )

    # Measure selected ELF sections independently of DWARF growth. Native object tests require the
    # matching LLVM utilities.
    # https://llvm.org/docs/CommandGuide/llvm-size.html#options
    def test_elf_section_sizes_ignore_build_debug_info(self) -> None:
        output: str = (
            "vmlinux  :\nsection     size        addr\n.text  1048576 0\n"
            ".debug_info 9876543 10\n.BTF 512 20\n.data 256 30\n.bss 16 40\n"
        )
        with patch("ci.kernel.build.subprocess.check_output", return_value=output):
            self.assertEqual(
                build.section_sizes(Path("kernel"), llvm.bin_dir(LLVM_PIN["version"])),
                {".text": 1048576, ".BTF": 512, ".data": 256, ".bss": 16},
            )

    def test_llvm_linux_targets(self) -> None:
        # Use the actual linker and size utility without building a kernel or sysroot.
        if os.environ.get("KVMNET_TEST_NATIVE") == "1":
            tools: Path = llvm.bin_dir(os.environ["KVMNET_LLVM_VERSION"])
        else:
            # Local checkouts can use a complete LLVM installation on PATH.
            executable: str | None = shutil.which("clang")
            if not executable:
                self.skipTest("requires Clang")
            tools = Path(executable).parent
            for name in ("ld.lld", "llvm-size", "llvm-strip", "llvm-readelf"):
                if not shutil.which(name, path=str(tools)):
                    self.skipTest(f"missing {name} alongside Clang")
        clang: Path = tools / "clang"
        machines: dict[Arch, int] = {"x86_64": 62, "aarch64": 183}
        for arch, machine in machines.items():
            for fmt in FORMATS:
                with self.subTest(arch=arch, fmt=fmt), tempfile.TemporaryDirectory() as tmp:
                    tree: Path = Path(tmp)
                    (tree / "main.c").write_text(
                        "extern int f(int); int start(void) {return f(1);}\n"
                    )
                    (tree / "other.c").write_text("int f(int n) {return n * 2;}\n")
                    info: Toolchain = check_config(
                        generated_config(arch, fmt), arch, fmt, BBR3, LLVM_PIN
                    )
                    flags: list[str] = [info["optimization"]]
                    if info["lto"] == "thin":
                        flags.append("-flto=thin")
                    base: list[str | Path] = [
                        clang,
                        f"--target={arch}-linux-gnu",
                        *flags,
                        "-g",
                        "-ffreestanding",
                    ]
                    extra: list[str] = []
                    if arch == "x86_64":
                        base.extend(["-march=x86-64", "-mno-sse", "-mno-red-zone"])
                    if info["network_cflags"]:
                        extra = [info["network_cflags"]["net/ipv4/tcp_bbr.c"]]
                    variants: tuple[list[str], ...] = (
                        ([], extra) if extra and fmt == "apk" else (extra,)
                    )
                    for override in variants:
                        subprocess.run(
                            [*base, *override, "-c", "other.c", "-o", "other.o"],
                            cwd=tree,
                            check=True,
                        )
                        if fmt == "apk":
                            sizes: dict[str, int] = build.network_text_sizes(
                                tree, tools, ["other.c"]
                            )
                            self.assertGreater(sizes["other.c"], 0)
                    subprocess.run(
                        [
                            *base,
                            "-static",
                            "-nostdlib",
                            "-fuse-ld=lld",
                            "-Wl,-e,start",
                            "main.c",
                            "other.o",
                            "-o",
                            "vmlinux",
                        ],
                        cwd=tree,
                        check=True,
                    )
                    header: bytes = (tree / "vmlinux").read_bytes()[:20]
                    self.assertEqual(header[:6], b"\x7fELF\x02\x01")
                    self.assertEqual(int.from_bytes(header[18:20], "little"), machine)
                    self.assertGreater(build.section_sizes(tree, tools)[".text"], 0)
                    self.check_module_strip(tree, tools, base, fmt)

    # Link a relocatable object with a real undefined reference, modinfo and a
    # build ID. Exercise the release options on both ELF64 targets and on gzip
    # input. Missing symbols and leaked build paths must fail before packaging.
    # https://manpages.debian.org/trixie/lld-19/ld.lld-19.1.en.html#OPTIONS
    # https://llvm.org/docs/CommandGuide/llvm-readelf.html#options
    # https://llvm.org/docs/CommandGuide/llvm-strip.html#cmdoption-llvm-strip-remove-section
    # https://clang.llvm.org/docs/ClangCommandLineReference.html#cmdoption-clang-ffile-prefix-map
    # https://github.com/torvalds/linux/blob/v7.4/kernel/module/main.c#L2195-L2215
    def check_module_strip(
        self, tree: Path, tools: Path, base: list[str | Path], fmt: PackageFormat
    ) -> None:
        src: Path = tree / "probe.c"
        src.write_text(
            '__attribute__((section(".modinfo"))) const char name[] = "name=probe";\n'
            'const char file[] = "file=" __FILE__;\n'
            "extern int f(int); int init_module(void) {return f(42);}\n"
        )
        module: Path = tree / "probe.ko"
        subprocess.run(
            [*base, f"-ffile-prefix-map={tree}=.", "-c", src, "-o", tree / "probe.o"],
            cwd=tree,
            check=True,
        )
        subprocess.run(
            [tools / "ld.lld", "-r", "--build-id=sha1", "probe.o", "-o", module],
            cwd=tree,
            check=True,
        )
        with self.assertRaisesRegex(ValueError, "Unstripped"):
            modules.check_modules(tree, tools, tree, "deb")
        subprocess.run([tools / "llvm-strip", *build.MODULE_STRIP.split(), module], check=True)
        raw: bytes = module.read_bytes()
        self.assertRegex(raw, rb"file=(?:\./)?probe\.c\x00")
        relocs: str = subprocess.check_output(
            [tools / "llvm-readelf", "--relocations", "--wide", module], text=True
        )
        self.assertRegex(relocs, r"\bf\b")
        # Alpine's inventory can only describe compressed modules. Reject an uncompressed
        # object even when the ELF inside it would otherwise pass.
        # https://github.com/torvalds/linux/blob/v7.4/scripts/Makefile.modinst#L145-L156
        if fmt == "apk":
            with self.assertRaisesRegex(ValueError, "Unexpected module format"):
                modules.check_modules(tree, tools, tree, fmt)
            module.unlink()
            module = tree / "probe.ko.gz"
            module.write_bytes(gzip.compress(raw))
        staged: bytes = module.read_bytes()
        self.assertEqual(modules.check_modules(tree, tools, tree, fmt), [module])
        self.assertEqual(module.read_bytes(), staged)
        if fmt != "apk":
            # A mapped driver can still include an unmapped kernel header. Exercise the
            # path check independently of the ELF section names.
            # https://docs.kernel.org/kbuild/reproducible-builds.html#absolute-filenames
            module.write_bytes(raw + os.fsencode(tree / "include/linux/module.h"))
            with self.assertRaisesRegex(ValueError, "Build path"):
                modules.check_modules(tree, tools, tree, fmt)
            # A blind strip defaults to --strip-all, which breaks module loading.
            # https://llvm.org/docs/CommandGuide/llvm-strip.html#description
            module.write_bytes(raw)
            subprocess.run([tools / "llvm-strip", module], check=True)
            with self.assertRaisesRegex(ValueError, "Missing module"):
                modules.check_modules(tree, tools, tree, fmt)
