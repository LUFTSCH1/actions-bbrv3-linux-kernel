"""Split the signed, in-tree DRM modules from the regular server image."""

import subprocess
from pathlib import Path
from typing import Final

from ci.models import AmdgpuModules
from ci.nvidia import field

DRM: Final[Path] = Path("kernel/drivers/gpu/drm")


def check_dependencies(modules: Path) -> None:
    # depmod lists transitive dependencies. Do not strand a base driver if a
    # future kernel starts sharing a helper with the optional DRM stack.
    prefix: str = DRM.as_posix() + "/"
    for line in (modules / "modules.dep").read_text().splitlines():
        name, _, dependencies = line.partition(":")
        if any(dep.startswith(prefix) for dep in dependencies.split()):
            if not name.startswith(prefix) or name == prefix + "drm.ko":
                raise ValueError(f"Unexpected dependency on optional DRM modules: {name}")


def split(tree: Path, root: Path, abi: str) -> AmdgpuModules:
    relative: Path = Path("lib/modules") / abi
    modules: Path = root / relative
    directory: Path = modules / DRM
    files: list[Path] = sorted(directory.rglob("*.ko"))
    if not {"drm.ko", "amdgpu.ko"} <= {p.name for p in files}:
        raise ValueError("Missing AMDGPU or DRM module")
    check_dependencies(modules)
    # NVIDIA's compute module can use DRM when it is enabled in Kconfig.
    # Only drm.ko is shared by the two independently installable stacks.
    private: set[str] = {p.stem.replace("-", "_") for p in files} - {"drm"}
    for module in (root.parent / "nvidia" / relative / "updates/nvidia").glob("*.ko"):
        deps: set[str] = set(field(module, "depends").replace("-", "_").split(","))
        if deps & private:
            raise ValueError(f"{module.name} depends on AMD-only helpers: {sorted(deps & private)}")
    source: Path = tree / "source" if (tree / "source").is_symlink() else tree
    subprocess.run(["sh", "ci/verify-modules.sh", source, tree, *files], check=True)
    result: AmdgpuModules = {
        "module_count": len(files),
        "payload_bytes": sum(p.stat().st_size for p in files),
        "shared_drm_bytes": (directory / "drm.ko").stat().st_size,
    }
    # Preserve Kbuild paths so depmod can still use the original modules.order.
    target: Path = root.parent / "amdgpu" / relative / DRM
    target.parent.mkdir(parents=True)
    directory.rename(target)
    return result
