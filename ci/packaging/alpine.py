"""Write the minimal Alpine kernel package."""

import subprocess
from pathlib import Path

from ci.core.artifacts import ALPINE
from ci.core.models import Arch, Plan
from ci.core.naming import PACKAGE, homepage, native_filename, package_version
from ci.packaging import PACKAGING


# Use apk's native v3 metadata writer offline with a read-only payload. Depend on mkinitfs and
# avoid a second initramfs builder.
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkpkg.8.scd#L13-L34
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L12-L46
# https://docs.docker.com/reference/cli/docker/container/run/#options
def build(root: Path, dest: Path, plan: Plan, arch: Arch) -> None:
    version: str = package_version(plan, "apk")
    # Only final removal needs a script. apk purges the payload before post-deinstall and
    # skips this path on replacement. Keep the script outside the installed filesystem.
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkpkg.8.scd#L39-L42
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/database.c#L3224-L3236
    cleanup: Path = PACKAGING / "apk/post-deinstall"
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "-v",
            f"{root.resolve()}:/payload:ro",
            "-v",
            f"{cleanup}:/post-deinstall:ro",
            "-v",
            f"{dest.resolve()}:/out",
            ALPINE,
            "apk",
            "mkpkg",
            "--files",
            "/payload",
            "--script",
            "post-deinstall:/post-deinstall",
            "-I",
            f"name:{PACKAGE}",
            "-I",
            f"version:{version}",
            "-I",
            f"arch:{arch}",
            "-I",
            f"origin:{PACKAGE}",
            "-I",
            f"url:{homepage()}",
            "-I",
            f"build-time:{plan['serial']}",
            "-I",
            "license:GPL-2.0-only AND MIT",
            "-I",
            f"description:{PACKAGE} Linux kernel for KVM guests",
            "-I",
            "depends:mkinitfs",
            "-o",
            f"/out/{native_filename(plan, 'apk', arch, PACKAGE)}",
        ],
        check=True,
    )
