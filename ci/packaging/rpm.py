"""Build the related RPMs together from a single spec."""

import os
import shutil
import subprocess
from pathlib import Path

from ci.core.models import Arch, Plan
from ci.core.naming import (
    AMDGPU_PACKAGE,
    NVIDIA_PACKAGE,
    NVIDIA_VERSION,
    PACKAGE,
    PROJECT_NAME,
    homepage,
)
from ci.packaging import COMMON, PACKAGING
from ci.packaging.payload import drm_payload, gpu_payload, template


# Use one spec for the seven related binary packages so their versions and dependency edges are
# evaluated together.
# https://rpm.org/docs/latest/manual/spec.html#package--nname
# https://rpm.org/docs/latest/manual/spec.html#install
def build(root: Path, meta: Path, dest: Path, plan: Plan, arch: Arch) -> None:
    top: Path = Path(f"work/rpmbuild-{arch}").resolve()
    top.mkdir()
    spec: Path = top / "kvmnet.spec"
    driver, tracking = gpu_payload(root, "rpm", plan["abi"], "nvidia")
    amd, amd_tracking = gpu_payload(root, "rpm", plan["abi"], "amdgpu")
    template(
        PACKAGING / "rpm/kvmnet.spec.in",
        spec,
        ABI=plan["abi"],
        VERSION=plan["version"],
        SERIAL=plan["serial"],
        PACKAGE=PACKAGE,
        URL=homepage(),
        ROOT=root.resolve(),
        META=meta.resolve(),
        NVIDIA=driver.resolve(),
        TRACKING=tracking.resolve(),
        NVIDIA_PACKAGE=NVIDIA_PACKAGE,
        NVIDIA_VERSION=NVIDIA_VERSION,
        AMDGPU=amd.resolve(),
        DRM=drm_payload(amd, plan["abi"]).resolve(),
        AMDGPU_META=amd_tracking.resolve(),
        AMDGPU_PACKAGE=AMDGPU_PACKAGE,
        # Spec expansion precedes scriptlet execution. Quote literal percentages so the
        # installed pre script receives the same printf formats as the Debian preinst.
        # https://rpm.org/docs/6.1.x/man/rpm-macros.7#EXPANSION
        PREFLIGHT=(COMMON / "preflight").read_text().replace("%", "%%"),
    )
    # Request format 4 for Rocky 9 consumers. Build binary packages only under an isolated topdir
    # and copy the resulting RPM files.
    # https://rpm.org/docs/6.1.x/manual/format_v4.html
    # https://rpm.org/docs/6.1.x/man/rpmbuild.1#OPERATIONS
    subprocess.run(
        [
            "rpmbuild",
            "-bb",
            "--target",
            arch,
            "--define",
            "_rpmformat 4",
            # RPM otherwise records gethostname() and wall time. Match the logical Kbuild host
            # and release epoch for every subpackage, including direct rpmbuild test runs.
            # https://github.com/rpm-software-management/rpm/blob/rpm-6.1.0-release/docs/man/rpmbuild-config.5.scd#L147-L161
            # https://github.com/rpm-software-management/rpm/blob/rpm-4.20.1-release/build/build.c#L38-L70
            "--define",
            f"_buildhost {PROJECT_NAME}",
            "--define",
            "use_source_date_epoch_as_buildtime 1",
            "--define",
            f"_topdir {top}",
            spec,
        ],
        env=dict(os.environ, SOURCE_DATE_EPOCH=str(plan["serial"])),
        check=True,
    )
    for path in (top / "RPMS").glob("*/*.rpm"):
        shutil.copyfile(path, dest / path.name)
