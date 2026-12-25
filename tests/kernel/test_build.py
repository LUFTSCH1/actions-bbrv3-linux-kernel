"""Exercise native Kbuild targets, environments and install paths."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ci.core.naming import FORMATS, kernel_abi
from ci.kernel import build
from ci.kernel.validation import check_config
from tests.fixtures import BBR3, LLVM_PIN, SOURCE, generated_config


# Simulate calling the native build from a different make project. The child owns its output
# and config paths. Ordinary environment settings and the parent process must survive.
# https://docs.kernel.org/kbuild/kbuild.html#kbuild-output
# https://www.gnu.org/software/make/manual/html_node/Options_002fRecursion.html
class NativeBuildTests(unittest.TestCase):
    def test_native_environment_is_local_to_each_target(self) -> None:
        unrelated = {
            "MAKEFLAGS": "O=elsewhere",
            "GNUMAKEFLAGS": "-e",
            "MAKEFILES": "local.mk",
            "KBUILD_OUTPUT": "elsewhere",
            "KBUILD_EXTMOD": "other/source",
            "KBUILD_EXTMOD_OUTPUT": "other/build",
            "KCONFIG_CONFIG": "other.cfg",
            "KCONFIG_AUTOHEADER": "other.h",
            "CONFIG_": "LOCAL_",
        }
        with (
            patch.dict(os.environ, unrelated, TMPDIR="kept"),
            patch("ci.kernel.build.llvm.build_tools", return_value=Path("/opt/llvm/bin")),
            patch("ci.kernel.build.os.sched_getaffinity", return_value={0, 4}),
            patch("ci.kernel.build.subprocess.run") as run,
        ):
            for arch in build.ARCH:
                for fmt in FORMATS:
                    tree = Path("work/linux")
                    kernel = build.KernelBuild(tree, SOURCE, arch, fmt)
                    kernel.make("alldefconfig")
                    run.assert_called_with(
                        ["make", "-C", tree, "alldefconfig"], env=kernel.env, check=True
                    )
                    self.assertTrue(unrelated.keys().isdisjoint(kernel.env))
                    self.assertEqual(kernel.env["TMPDIR"], "kept")
                    self.assertEqual(
                        kernel.env["KCONFIG_ALLCONFIG"],
                        str((tree.parent / "guest.config").resolve()),
                    )
                    self.assertEqual(kernel.env["ARCH"], "arm64" if arch == "aarch64" else "x86_64")
                    self.assertEqual(kernel.env["LLVM"], "/opt/llvm/bin/")
                    self.assertEqual(kernel.env["SOURCE_DATE_EPOCH"], str(SOURCE["serial"]))
                    self.assertEqual(
                        SOURCE["version"] + kernel.env["LOCALVERSION"], kernel_abi(SOURCE, fmt)
                    )
                    self.assertEqual(kernel.jobs, "-j2")
            self.assertEqual({key: os.environ[key] for key in unrelated}, unrelated)

    # For Alpine, compare the same native objects before and after tuning. ThinLTO profiles
    # skip the baseline and link the platform image directly.
    # https://docs.kernel.org/kbuild/makefiles.html#command-change-detection
    def test_target_commands(self) -> None:
        for arch in build.ARCH:
            for fmt in FORMATS:
                with self.subTest(arch=arch, fmt=fmt), tempfile.TemporaryDirectory() as tmp:
                    tree = Path(tmp) / "linux"
                    config = generated_config(arch, fmt)
                    tools = check_config(config, arch, fmt, BBR3, LLVM_PIN)
                    kernel = build.KernelBuild(tree, SOURCE, arch, fmt)
                    target = (
                        "arch/x86/boot/bzImage" if arch == "x86_64" else "arch/arm64/boot/Image"
                    )
                    flags = tools["network_cflags"]
                    with (
                        patch.object(kernel, "make") as make,
                        patch("ci.kernel.build.tune_network"),
                        patch("ci.kernel.build.check_network_commands") as commands,
                        patch(
                            "ci.kernel.build.network_text_sizes",
                            side_effect=[dict.fromkeys(flags, 2), dict.fromkeys(flags, 3)],
                        ),
                    ):
                        sizes = kernel.compile(tools)
                        self.assertEqual(make.call_count, 2 if fmt == "apk" else 1)
                        make.assert_called_with(kernel.jobs, Path(target).name, "modules")
                        commands.assert_called_with(tree, arch, flags)
                        if fmt == "apk":
                            self.assertEqual(
                                commands.call_args_list[0].args[2], dict.fromkeys(flags, "-Os")
                            )
                            self.assertEqual(sizes and sizes["delta"], len(flags))
                        else:
                            self.assertIsNone(sizes)

    # Check the linked release before installing any module. Emulate the two build tree
    # links left by modules_install and verify they are removed before packaging.
    # https://github.com/torvalds/linux/blob/v7.4/scripts/Makefile.modinst#L14-L52
    # https://docs.kernel.org/kbuild/kbuild.html#install-mod-path
    def test_staged_images(self) -> None:
        for arch in build.ARCH:
            for fmt in FORMATS:
                with self.subTest(arch=arch, fmt=fmt), tempfile.TemporaryDirectory() as tmp:
                    tree = Path(tmp) / "linux"
                    root = Path(tmp) / "root"
                    config = generated_config(arch, fmt)
                    kernel = build.KernelBuild(tree, SOURCE, arch, fmt)
                    image = kernel.image
                    image.parent.mkdir(parents=True)
                    image.write_bytes(b"kernel")
                    (tree / ".config").write_text(config)
                    (tree / "System.map").write_text("symbols")
                    release = tree / "include/config/kernel.release"
                    release.parent.mkdir(parents=True)
                    release.write_text("wrong")
                    with (
                        patch.object(kernel, "make") as make,
                        patch("ci.kernel.build.check_staged_modules") as verify,
                        patch("ci.kernel.build.index_modules") as index,
                    ):
                        with self.assertRaisesRegex(ValueError, "kernel ABI"):
                            kernel.stage(root)
                        make.assert_not_called()
                        release.write_text(kernel.abi)
                        modules = root / "lib/modules" / kernel.abi
                        modules.mkdir(parents=True)
                        for name in ("source", "build"):
                            (modules / name).symlink_to(tree)
                        staged = kernel.stage(root)
                        self.assertEqual(list(modules.iterdir()), [])
                        make.assert_called_once_with(
                            "modules_install", "DEPMOD=true", f"INSTALL_MOD_PATH={root.resolve()}"
                        )
                        verify.assert_called_once_with(modules, kernel.tools, tree, fmt)
                        index.assert_called_once_with(root, tree / "System.map", kernel.abi, fmt)
                        suffix = "kvmnet" if fmt == "apk" else kernel.abi
                        self.assertEqual(staged, root / "boot" / f"vmlinuz-{suffix}")
                        self.assertEqual(staged.read_bytes(), b"kernel")
                        self.assertEqual((root / "boot" / f"config-{suffix}").read_text(), config)
                        self.assertEqual(
                            (root / "boot" / f"System.map-{suffix}").exists(), fmt != "apk"
                        )
