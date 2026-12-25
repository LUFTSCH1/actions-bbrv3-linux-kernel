"""Inspect or install the exact LLVM version for a native job."""

import argparse
import json
from pathlib import Path

from ci.core.artifacts import read_record
from ci.core.models import LLVM
from ci.jobs import job_parser
from ci.upstream import llvm


# Separate explicit local discovery from manifest replay. Reject a different host release before
# installing native binaries.
# https://docs.python.org/3.11/library/argparse.html#argparse.ArgumentParser.add_mutually_exclusive_group
# https://man7.org/linux/man-pages/man5/os-release.5.html#OPTIONS
def main() -> None:
    parser: argparse.ArgumentParser = job_parser(__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--latest", action="store_true", help="resolve the current release")
    source.add_argument("--manifest", type=Path, help="use the frozen release plan")
    parser.add_argument("--install", action="store_true", help="install the selected native tools")
    options: argparse.Namespace = parser.parse_args()
    pin: LLVM
    if options.latest:
        try:
            pin = llvm.resolve()
        except llvm.PackagesPending as error:
            raise SystemExit(str(error)) from error
    else:
        # This command accepts both planner and source manifests. Validate their shared
        # LLVM subrecord and reject ambiguous input before the installer runs.
        # https://docs.python.org/3.11/library/json.html#json.load
        pin = read_record(options.manifest.read_text(), LLVM, field="llvm")
        host: str = llvm.ubuntu_release()["VERSION_ID"]
        if host != pin["ubuntu"]:
            raise ValueError(f"LLVM tools require Ubuntu {pin['ubuntu']}, found {host}")
    if options.install:
        llvm.install(pin)
    else:
        llvm.validate(pin)
    print(json.dumps(pin, indent=2))


if __name__ == "__main__":
    main()
