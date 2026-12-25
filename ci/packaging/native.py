"""Select the native layout and archive writer for a staged kernel."""

import subprocess
from pathlib import Path

from ci.core.models import Arch, PackageFormat, Plan
from ci.core.naming import ARCHES, FORMATS, kernel_abi
from ci.packaging import alpine, debian, rpm
from ci.packaging.payload import tools


# Use the planned release time for reproducible tool inputs. APK archives carry the numeric owners
# of the staged files.
# https://reproducible-builds.org/docs/source-date-epoch/
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkpkg.8.scd#L21-L32
def package(root: Path, dest: Path, plan: Plan, arch: Arch, fmt: PackageFormat) -> None:
    # Direct callers can bypass argparse. Validate both axes before moving files or
    # changing ownership. Literal annotations only constrain the static type checker.
    # https://docs.python.org/3.11/library/typing.html#typing.Literal
    if fmt not in FORMATS or arch not in ARCHES:
        raise ValueError(f"Unsupported package target: {fmt}-{arch}")
    if fmt == "apk":
        tools(root, fmt, kernel_abi(plan, fmt))
        # mkpkg records numeric owners. Supply a root-owned staging tree.
        subprocess.run(["sudo", "chown", "-R", "0:0", root], check=True)
        alpine.build(root, dest, plan, arch)
        return
    # DEB and RPM target merged-usr systems. Move the staged module subtree once before splitting
    # it among binary owners.
    # https://www.debian.org/doc/debian-policy/ch-opersys.html#s-fhs
    # https://github.com/torvalds/linux/blob/v7.4/scripts/package/kernel.spec#L107-L117
    (root / "usr").mkdir(exist_ok=True)
    (root / "lib").rename(root / "usr/lib")
    meta: Path = Path("work/meta")
    tools(meta, fmt, plan["abi"])
    if fmt == "deb":
        debian.build(root, meta, dest, plan, ARCHES[arch])
    else:
        rpm.build(root, meta, dest, plan, arch)
