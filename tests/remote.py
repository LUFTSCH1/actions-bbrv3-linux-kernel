"""Stream the committed test sources to an independent Linux guest over OpenSSH."""

import io
import re
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Final

ROOT: Final[Path] = Path(__file__).resolve().parents[1]
# git archive limits the tree to these paths. Test discovery runs the guide examples and link
# checks too, so include their inputs and link targets without exporting the whole checkout.
# https://git-scm.com/docs/git-archive.html#_options
# https://docs.python.org/3.11/library/unittest.html#test-discovery
PATHS: Final[tuple[str, ...]] = (
    "ci",
    "config",
    "docs",
    "packaging",
    "setup",
    "tests",
    ".github/workflows",
    "CONTRIBUTING.md",
    "LICENSE",
    "README.md",
    "patches",
)
# No server-specific state, git history or untracked files are transferred.
# Create private scratch space and start tests with a clean environment, independent HOME and
# disposable Git index. No remote credentials or machine settings are inputs.
# https://man7.org/linux/man-pages/man1/mktemp.1.html#DESCRIPTION
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#trap
# https://git-scm.com/docs/git.html#_environment_variables
BOOTSTRAP: Final[str] = """set -eu
umask 077
job=$(mktemp -d /tmp/kvmnet-test.XXXXXXXX)
trap 'rm -rf "$job"' EXIT
trap 'exit 1' HUP INT TERM
mkdir "$job/src" "$job/home" "$job/tmp"
cd "$job/src"
tar -xf -
umask 022
env -i PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin LC_ALL=C \
HOME="$job/home" TMPDIR="$job/tmp" PYTHONDONTWRITEBYTECODE=1 GIT_CONFIG_NOSYSTEM=1 KVMNET_TEMP_CHECKOUT=1 \
sh tests/host.sh </dev/null
"""


# Read one immutable tree. Reject links and special members before passing the stream to the
# remote extractor.
# https://git-scm.com/docs/git-archive.html#_description
# https://docs.python.org/3.11/library/tarfile.html#tarfile.TarInfo.isfile
def bundle(root: Path, revision: str) -> bytes:
    data: bytes = subprocess.check_output(
        ["git", "archive", "--format=tar", revision, "--", *PATHS], cwd=root
    )
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        for entry in archive:
            if not (entry.isfile() or entry.isdir()):
                raise ValueError("Refusing to transfer links or special files")
        if not archive.getmember("tests/host.sh").isfile():
            raise ValueError("Missing host test")
    return data


# Treat the destination and decimal port as arguments. Disable forwarding and PTY allocation.
# Leave host authentication to the local OpenSSH client.
# https://man.openbsd.org/ssh.1#DESCRIPTION
# https://man.openbsd.org/ssh_config.5#ClearAllForwardings
# https://man.openbsd.org/ssh_config.5#StrictHostKeyChecking
def command(target: str, port: str) -> list[str]:
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9:][A-Za-z0-9:.-]*", target):
        raise ValueError("Expected user@hostname or user@IP")
    if not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError("Invalid SSH port")
    return [
        "ssh",
        "-T",
        "-a",
        "-x",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "StrictHostKeyChecking=ask",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "NumberOfPasswordPrompts=1",
        "-p",
        port,
        target,
        "sh -c " + shlex.quote(BOOTSTRAP),
    ]


# Resolve HEAD once and reserve stdin on the SSH channel for the archive. Report SSH status 255
# separately and propagate test failures.
# https://git-scm.com/docs/git-rev-parse.html#_options
# https://man.openbsd.org/ssh.1#EXIT_STATUS
# https://docs.python.org/3.11/library/subprocess.html#subprocess.run
def main() -> int:
    if len(sys.argv) != 1 or not sys.stdin.isatty():
        sys.exit("Run interactively without arguments. OpenSSH handles authentication.")
    commit: str = subprocess.check_output(
        ["git", "rev-parse", "--verify", "HEAD"], cwd=ROOT, text=True
    ).strip()
    payload: bytes = bundle(ROOT, commit)
    print(f"Testing {commit[:12]} ({len(payload)} bytes) in a temporary directory.")
    target: str = input("SSH destination (user@host): ").strip()
    port: str = input("SSH port: ").strip()
    try:
        args: list[str] = command(target, port)
    except ValueError as error:
        sys.exit(str(error))
    # Password and host-key prompts go directly through the local OpenSSH client.
    # Neither the remote shell nor a test command receives a login parameter.
    result: subprocess.CompletedProcess[bytes] = subprocess.run(args, input=payload)
    if result.returncode == 255:
        sys.exit("SSH failed. Check connectivity and host identity in the local terminal.")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
