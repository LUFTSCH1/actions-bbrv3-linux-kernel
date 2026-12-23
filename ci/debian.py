"""Generate binary package metadata with dpkg-dev before adding control files."""

import gzip
import os
import subprocess
import tempfile
from email.utils import formatdate
from pathlib import Path

from ci.models import Plan
from ci.naming import PACKAGE, homepage, package_version


def binary_control(
    root: Path, plan: Plan, arch: str, name: str, depends: str, synopsis: str
) -> Path:
    owner: str = os.environ.get("GITHUB_REPOSITORY_OWNER", "local-build")
    maintainer: str = f"{PACKAGE} <{owner}@users.noreply.github.com>"
    version: str = package_version(plan, "deb")
    date: str = formatdate(plan["serial"], usegmt=True).replace("GMT", "+0000")
    changelog: str = f"""{PACKAGE} ({version}) stable; urgency=medium

  * Build Linux {plan["linux"]} with Google TCP BBR v3.
  * Kernel ABI {plan["abi"]}.

 -- {maintainer}  {date}
"""
    doc: Path = root / f"usr/share/doc/{name}"
    (doc / "changelog.Debian.gz").write_bytes(
        gzip.compress(changelog.encode(), compresslevel=9, mtime=0)
    )
    control: str = f"""Source: {PACKAGE}
Section: kernel
Priority: optional
Maintainer: {maintainer}
Homepage: {homepage()}

Package: {name}
Architecture: any
Depends: {depends}
Description: {synopsis}
 This package targets kernel ABI {plan["abi"]}.
"""
    # dpkg-gencontrol computes Installed-Size from the data archive tree.
    # Keep the input files, substvars and DEBIAN directory out of that tree.
    with tempfile.TemporaryDirectory() as directory:
        work: Path = Path(directory)
        (work / "control").write_text(control)
        (work / "changelog").write_text(changelog)
        fields: bytes = subprocess.check_output(
            [
                "dpkg-gencontrol",
                "-ccontrol",
                "-lchangelog",
                f"-p{name}",
                f"-P{root.resolve()}",
                "-O",
            ],
            cwd=work,
            env=dict(os.environ, DEB_HOST_ARCH=arch),
        )
    scripts: Path = root / "DEBIAN"
    scripts.mkdir()
    (scripts / "control").write_bytes(fields)
    return scripts
