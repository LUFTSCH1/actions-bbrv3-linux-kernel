"""Stage payloads and write native packages."""

# Load a package writer without staging files or running the native package manager.
# https://docs.python.org/3.11/reference/import.html#regular-packages

from typing import Final

from ci.core.artifacts import ROOT

# Take all package inputs from this checkout. A staging directory may be empty or
# contain stale hooks. Never let the process working directory select boot policy.
# https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.resolve
PACKAGING: Final = ROOT / "packaging"
COMMON: Final = PACKAGING / "common"
