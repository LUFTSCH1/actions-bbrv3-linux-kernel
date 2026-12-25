"""Paths, checksums and manifest readers shared across workflow jobs."""

import hashlib
import json
from pathlib import Path
from typing import Final, Never, TypeVar, cast, is_typeddict

from ci.core.models import Arch, PackageFormat
from ci.core.naming import ARCHES

# Resolve versioned inputs next to the package, even when tests build in a temporary working
# directory. Job outputs stay relative to that working directory.
# https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.resolve
# https://docs.github.com/en/actions/reference/workflows-and-actions/variables#default-environment-variables
ROOT: Final = Path(__file__).resolve().parents[2]
SITE: Final[Path] = Path("site")
ASSETS: Final[Path] = Path("assets")
OUTPUT: Final = Path("out")
SOURCE: Final = OUTPUT / "source"
PLAN: Final = Path("work/plan.json")
SCRIPTS: Final = ROOT / "ci/scripts"

# Kbuild and both native packagers must identify the same in-tree DRM subtree.
# https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/Makefile#L1-L18
DRM: Final[Path] = Path("kernel/drivers/gpu/drm")

# Write APK v3 with the oldest supported toolchain. The two newest stable branches read
# the same archive in tests/publish/apk-repository.sh and roll forward independently.
# https://alpinelinux.org/posts/alpine-3.23.0-released/#apk-tools-v3
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkpkg.8.scd#L11-L29
ALPINE: Final[str] = "alpine:3.23"


# Stream large inputs and bind the exact compressed bytes. All runners compare these digests
# before extracting files.
# https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


# APT separates pool paths from suite indexes and uses Debian architecture names. The RPM and APK
# clients resolve native architecture directories.
# https://manpages.debian.org/trixie/apt-utils/apt-ftparchive.1.en.html#DESCRIPTION
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-repositories.5.scd#L8-L28
def package_folders(arch: Arch) -> dict[PackageFormat, str]:
    return {"deb": f"apt/pool/{ARCHES[arch]}", "rpm": f"rpm/{arch}", "apk": f"apk/{arch}"}


Record = TypeVar("Record")


# Reject duplicate names at every depth before json.loads silently keeps the last one.
# https://docs.python.org/3.11/library/json.html#repeated-names-within-an-object
# https://docs.python.org/3.11/library/json.html#json.load
def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate field in workflow input")
    return result


# Python's decoder also accepts NaN and infinities. RFC 8259 excludes all three.
# https://docs.python.org/3.11/library/json.html#infinite-and-nan-number-values
# https://www.rfc-editor.org/rfc/rfc8259#section-6
def invalid_number(value: str) -> Never:
    raise ValueError(f"Invalid JSON number: {value}")


# Check the top-level envelope against the producing job's TypedDict. The consuming
# stage still verifies the values, nested types and files. Keep annotations eager
# in models.py so inherited required and optional keys are available at runtime.
# https://docs.python.org/3.11/library/typing.html#typing.TypedDict
# https://docs.python.org/3.11/library/typing.html#typing.is_typeddict
def read_record(data: str, schema: type[Record], *, field: str | None = None) -> Record:
    if not is_typeddict(schema):
        raise TypeError("Expected a TypedDict schema")
    record: object = json.loads(
        data, object_pairs_hook=unique_fields, parse_constant=invalid_number
    )
    if field is not None and isinstance(record, dict):
        record = record.get(field)
    if not isinstance(record, dict):
        raise ValueError(f"Expected a JSON object for {schema.__name__}")
    # TypedDict adds these attributes dynamically. Use its public introspection API
    # rather than declaring a second list of required fields beside each model.
    # https://docs.python.org/3.11/library/typing.html#typing.TypedDict.__required_keys__
    # https://docs.python.org/3.11/library/functions.html#getattr
    required: frozenset[str] = getattr(schema, "__required_keys__")
    optional: frozenset[str] = getattr(schema, "__optional_keys__")
    missing = required - record.keys()
    extra = record.keys() - required - optional
    if missing or extra:
        raise ValueError(
            f"Invalid {schema.__name__} manifest fields: missing={sorted(missing)}, unexpected={sorted(extra)}"
        )
    return cast(Record, record)
