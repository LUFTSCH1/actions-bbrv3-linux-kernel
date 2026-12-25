"""Generate binary package metadata with dpkg-dev before adding control files."""

import gzip
import os
import subprocess
import tempfile
from email.utils import formatdate
from pathlib import Path

from ci.models import Plan
from ci.naming import PACKAGE, build_user, homepage, package_version


# Emit one binary package per call. The project owner and release serial supply stable contact and
# changelog fields.
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#maintainer
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#version
def binary_control(
    root: Path, plan: Plan, arch: str, name: str, depends: str, synopsis: str
) -> Path:
    maintainer: str = f"{PACKAGE} <{build_user()}@users.noreply.github.com>"
    version: str = package_version(plan, "deb")
    # Debian changelog entries require a numeric zone. Compress the installed packaging changelog
    # with level nine and omit the gzip clock.
    # https://www.debian.org/doc/debian-policy/ch-source.html#debian-changelog-debian-changelog
    # https://www.debian.org/doc/debian-policy/ch-docs.html#changelog-files-and-release-notes
    # https://docs.python.org/3.11/library/gzip.html#gzip.compress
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
    # Create separate source and binary paragraphs. The indented continuation is the long
    # description. dpkg resolves any against DEB_HOST_ARCH.
    # https://www.debian.org/doc/debian-policy/ch-controlfields.html#syntax-of-control-files
    # https://www.debian.org/doc/debian-policy/ch-controlfields.html#architecture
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
    # Delegate Installed-Size and architecture fields to dpkg-gencontrol. Pass the actual staging
    # directory and capture the final control paragraph on stdout.
    # https://www.debian.org/doc/debian-policy/ch-controlfields.html#installed-size
    # https://manpages.debian.org/trixie/dpkg-dev/dpkg-gencontrol.1.en.html#OPTIONS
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
            # Keep generated control metadata on the planned release clock even when
            # packaging is invoked directly or another build set a different epoch.
            # https://reproducible-builds.org/docs/source-date-epoch/
            # https://docs.python.org/3.11/library/subprocess.html#subprocess.check_output
            env=dict(os.environ, DEB_HOST_ARCH=arch, SOURCE_DATE_EPOCH=str(plan["serial"])),
        )
    # Add control metadata only after calculating payload size. DEBIAN is the builder's control
    # tree and must never count as installed data.
    # https://manpages.debian.org/trixie/dpkg/dpkg-deb.1.en.html#DESCRIPTION
    scripts: Path = root / "DEBIAN"
    scripts.mkdir()
    (scripts / "control").write_bytes(fields)
    return scripts
