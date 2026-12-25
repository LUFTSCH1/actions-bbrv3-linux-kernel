"""Enumerate the checkout once per check, including files in a fresh Git archive."""

import argparse
import subprocess
from pathlib import Path


# Include tracked and new files, even in a fresh archive with an empty index. Use NUL to keep
# whitespace inside a path from changing membership.
# https://git-scm.com/docs/git-ls-files.html#_options
def project_files() -> list[Path]:
    names: bytes = subprocess.check_output(["git", "ls-files", "-co", "--exclude-standard", "-z"])
    return [Path(name) for name in names.decode("utf8").split("\0") if name]


# Include both sourced libraries and extensionless package hooks. File names are separate
# argv entries even for checkouts under a path with whitespace.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_01
# https://docs.python.org/3.11/library/subprocess.html#frequently-used-arguments
def shell_scripts() -> list[Path]:
    scripts: list[Path] = []
    for path in project_files():
        if not path.is_file() or path.is_symlink():
            continue
        with path.open("rb") as stream:
            if path.suffix == ".sh" or stream.readline(64).strip() == b"#!/bin/sh":
                scripts.append(path)
    if not scripts:
        raise ValueError("No POSIX scripts found in the checkout")
    return scripts


# Use one inventory for the local syntax gate and CI. sh -n parses without executing hooks.
# ShellCheck -x follows our source directives even when a runtime path depends on the target.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#set
# https://www.shellcheck.net/wiki/SC1091
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--shellcheck", action="store_true")
    options = parser.parse_args()
    scripts = [f"./{p.as_posix()}" for p in shell_scripts()]
    if options.shellcheck:
        subprocess.run(["shellcheck", "-S", "error", "-x", "-s", "sh", *scripts], check=True)
    else:
        for path in scripts:
            subprocess.run(["sh", "-n", path], check=True)


if __name__ == "__main__":
    main()
