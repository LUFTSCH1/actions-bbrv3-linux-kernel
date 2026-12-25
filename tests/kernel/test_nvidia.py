"""The optional compute package must match the kernel that passed the boot gate."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ci.core.naming import NVIDIA_VERSION, PROJECT_NAME, build_user
from ci.kernel import nvidia


# Model an external-module build against the target tree. Keep the selected compiler and generated
# ABI metadata consistent.
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/kernel-open/Makefile#L21-L67
# https://docs.kernel.org/kbuild/modules.html#module-versioning
class ComputeModules(unittest.TestCase):
    def setUp(self) -> None:
        self.directory: Path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.reference: Path = self.directory.parent / "sch_pie.ko"
        self.abi: str = "7.4.0-test"
        self.fields: dict[str, dict[str, str]] = {}
        for name in ("sch_pie", "nvidia", "nvidia-uvm"):
            self.fields[name] = {
                "name": name.replace("-", "_"),
                "version": NVIDIA_VERSION,
                "sig_key": "ec-key",
                "sig_hashalgo": "sha384",
                "vermagic": self.abi + " SMP",
                "depends": "nvidia" if name == "nvidia-uvm" else "",
            }
            if name != "sch_pie":
                (self.directory / f"{name}.ko").touch()
        # The resource manager stores a separate NUL-terminated identifier in nvidia.ko.
        # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/utils.mk#L558-L569
        self.banner: bytes = f"nvidia id: NVIDIA ({build_user()}@{PROJECT_NAME})\x00".encode()
        (self.directory / "nvidia.ko").write_bytes(self.banner)
        self.enterContext(patch.object(nvidia, "field", side_effect=self.field))

    def field(self, module: Path, name: str) -> str:
        return self.fields[module.stem][name]

    def test_module_compiler_matches_the_kbuild_release_and_revision(self) -> None:
        (self.directory / ".config").write_text(
            'CONFIG_CC_VERSION_TEXT="clang version 23.1.8 (1)"\n'
        )
        with patch(
            "subprocess.check_output", return_value="clang version 23.1.8 (1)\nTarget: x86_64"
        ):
            nvidia.check_compiler(self.directory, Path("tools"))
        with patch("subprocess.check_output", return_value="clang version 23.1.8 (2)\n"):
            with self.assertRaisesRegex(ValueError, "compiler"):
                nvidia.check_compiler(self.directory, Path("tools"))

    # Check the resource manager build separately from module compilation so unsupported target
    # features cannot enter the fallback path.
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/Makefile#L10-L44
    def test_resource_manager_inherits_the_architecture_branch_protections(self) -> None:
        record: Path = self.directory / "net/sched/.sch_pie.o.cmd"
        record.parent.mkdir(parents=True)
        config: Path = self.directory / ".config"
        for key, flags in (
            ("MITIGATION_RETHUNK", "-mretpoline-external-thunk -mfunction-return=thunk-extern"),
            ("ARM64_BTI_KERNEL", "-mbranch-protection=pac-ret+bti"),
        ):
            with self.subTest(key=key):
                config.write_text(f"CONFIG_{key}=y\n")
                flags += " -fno-delete-null-pointer-checks -fno-strict-overflow"
                record.write_text(f"savedcmd := clang -O2 -flto=thin {flags} -mfentry; objtool\n")
                self.assertEqual(nvidia.resource_flags(self.directory), flags.split())
                record.write_text("savedcmd := clang -mbranch-protection=none\n")
                with self.assertRaisesRegex(ValueError, key):
                    nvidia.resource_flags(self.directory)

    # Correct modinfo cannot vouch for the vendor string. Reject the default runner identity
    # even if an unrelated string elsewhere includes the expected owner.
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/utils.mk#L109-L117
    def test_driver_banner_requires_the_repository_identity(self) -> None:
        for bad in (
            b"",
            b"nvidia id: NVIDIA (runner@vm)\x00" + self.banner.removeprefix(b"nvidia id: "),
        ):
            (self.directory / "nvidia.ko").write_bytes(bad)
            with self.assertRaisesRegex(ValueError, "NVIDIA build identity"):
                nvidia.verify(self.directory, self.reference, self.abi)

    # Permit only signed compute modules in the payload. Never post-process the signed bytes.
    # https://github.com/torvalds/linux/blob/v7.4/scripts/Makefile.modinst#L99-L110
    # https://docs.kernel.org/admin-guide/module-signing.html#signed-modules-and-stripping
    def test_only_the_signed_compute_pair_is_accepted(self) -> None:
        nvidia.verify(self.directory, self.reference, self.abi)
        for name, field, value in (
            ("nvidia", "sig_key", ""),
            ("nvidia-uvm", "sig_key", "other-key"),
            ("nvidia", "sig_hashalgo", "unknown"),
            ("nvidia", "version", "other"),
            ("nvidia-uvm", "vermagic", "7.4.0-other SMP"),
            ("nvidia-uvm", "depends", ""),
            ("sch_pie", "sig_key", ""),
        ):
            with (
                self.subTest(name=name, field=field),
                patch.dict(self.fields[name], {field: value}),
                self.assertRaises(ValueError),
            ):
                nvidia.verify(self.directory, self.reference, self.abi)
        (self.directory / "nvidia-drm.ko").touch()
        with self.assertRaisesRegex(ValueError, "module set"):
            nvidia.verify(self.directory, self.reference, self.abi)
