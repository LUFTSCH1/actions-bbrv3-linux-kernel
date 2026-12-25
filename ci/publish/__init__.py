"""Verify the matrix, sign repositories and assemble release files."""

# An artifact reader must not initialize a keyring on import.
# https://docs.python.org/3.11/reference/import.html#regular-packages

from pathlib import Path
from typing import Final

# Both renderers use the templates shipped alongside this package, independent of cwd.
# https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.resolve
TEMPLATES: Final = Path(__file__).resolve().parent / "templates"
