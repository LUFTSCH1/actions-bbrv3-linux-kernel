"""The AMD package must be removable without breaking a base driver."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ci import amdgpu


# Exercise the split with a small dependency graph. Module moves must preserve signed bytes and
# leave all base-image dependencies available.
# https://manpages.debian.org/trixie/kmod/depmod.8.en.html#DESCRIPTION
# https://docs.kernel.org/admin-guide/module-signing.html#signed-modules-and-stripping
class AmdgpuPackage(unittest.TestCase):
    def setUp(self) -> None:
        directory: Path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root: Path = directory / "image"
        self.tree: Path = directory / "linux"
        self.abi: str = "7.4.0-test"
        self.modules: Path = self.root / "lib/modules" / self.abi
        self.drm: Path = self.modules / amdgpu.DRM
        self.driver: Path = self.drm / "amd/amdgpu/amdgpu.ko"
        self.driver.parent.mkdir(parents=True)
        self.driver.write_bytes(b"gpu")
        (self.drm / "drm.ko").write_bytes(b"drm")
        self.dep: Path = self.modules / "modules.dep"
        self.dep.write_text(
            "kernel/drivers/gpu/drm/amd/amdgpu/amdgpu.ko: kernel/drivers/gpu/drm/drm.ko "
            "kernel/drivers/i2c/i2c-core.ko\n"
            "kernel/drivers/i2c/i2c-core.ko:\n"
        )

    def test_preserves_signed_bytes_and_kbuild_paths(self) -> None:
        with patch("ci.amdgpu.subprocess.run") as verify:
            result = amdgpu.split(self.tree, self.root, self.abi)
            verify.assert_called_once_with(
                [
                    "sh",
                    "ci/verify-modules.sh",
                    self.tree,
                    self.tree,
                    self.driver,
                    self.drm / "drm.ko",
                ],
                check=True,
            )
        self.assertEqual(result, {"module_count": 2, "payload_bytes": 6, "shared_drm_bytes": 3})
        self.assertFalse(self.drm.exists())
        target: Path = self.root.parent / "amdgpu" / self.driver.relative_to(self.root)
        self.assertEqual(target.read_bytes(), b"gpu")

    # Reject a partial GPU split or an edge from a mandatory module to an optional one. Permit
    # cross-driver dependencies only on the shared DRM core.
    # https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/Kconfig#L8-L15
    # https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdgpu/Kconfig#L3-L37
    def test_dependency_on_optional_module_prevents_split(self) -> None:
        self.dep.write_text("kernel/drivers/net/foo.ko: kernel/drivers/gpu/drm/drm.ko\n")
        with self.assertRaisesRegex(ValueError, "foo.ko"):
            amdgpu.split(self.tree, self.root, self.abi)
        self.assertTrue(self.driver.is_file())

    def test_missing_driver_prevents_split(self) -> None:
        self.driver.unlink()
        with self.assertRaisesRegex(ValueError, "Missing AMDGPU"):
            amdgpu.split(self.tree, self.root, self.abi)

    def test_nvidia_can_only_rely_on_the_shared_drm_core(self) -> None:
        path: Path = self.root.parent / "nvidia/lib/modules" / self.abi / "updates/nvidia"
        path.mkdir(parents=True)
        (path / "nvidia.ko").touch()
        (self.drm / "gpu-sched.ko").touch()
        with patch.object(amdgpu, "field", return_value="drm,gpu_sched,i2c-core"):
            with self.assertRaisesRegex(ValueError, "AMD-only"):
                amdgpu.split(self.tree, self.root, self.abi)

    def test_shared_core_cannot_depend_on_the_amd_package(self) -> None:
        self.dep.write_text("kernel/drivers/gpu/drm/drm.ko: kernel/drivers/gpu/drm/drm_exec.ko\n")
        with self.assertRaisesRegex(ValueError, "drm.ko"):
            amdgpu.split(self.tree, self.root, self.abi)
