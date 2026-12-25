"""Run repository tools and write generated repository files."""

import subprocess
from pathlib import Path


# Pass argv directly. Let nonzero tool exits abort publication and preserve raw output when it
# becomes a signed file.
# https://docs.python.org/3.11/library/subprocess.html#subprocess.run
# https://docs.python.org/3.11/library/subprocess.html#subprocess.check_output
def run(*args: str | Path, cwd: Path | None = None) -> None:
    subprocess.run(args, check=True, cwd=cwd)


# Keep stdout as bytes. The same output can be archived, hashed or interpreted as machine-readable
# metadata.
# https://docs.python.org/3.11/library/subprocess.html#subprocess.check_output
def output(*args: str | Path, cwd: Path | None = None) -> bytes:
    return subprocess.check_output(args, cwd=cwd)


# Write exact bytes. Text mode can change line endings and invalidate checksums shared by
# different clients.
# https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.write_bytes
def save(path: Path, data: bytes) -> None:
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(data)
