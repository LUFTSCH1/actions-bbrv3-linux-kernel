"""Verify each build against its plan before importing signing keys."""

import json
import os
import shutil
from pathlib import Path

from ci.core.artifacts import ASSETS, OUTPUT, SITE, SOURCE, digest, package_folders
from ci.core.models import (
    Arch,
    BuildResult,
    PackagedBuild,
    PackageFormat,
    RepositoryManifest,
    SourceManifest,
    Toolchain,
)
from ci.core.naming import ARCHES, kernel_abi, package_files, release_id
from ci.kernel.validation import boot_samples, check_build_result, check_config
from ci.upstream.archives import NVIDIA_PATCH, SIGNERS, linux_archive, nvidia_archive, source_hashes


# json.loads otherwise keeps only the last occurrence of a name. Inspect every object, including
# nested measurements, while all supplied fields are still visible.
# https://docs.python.org/3.11/library/json.html#repeated-names-within-an-object
# https://docs.python.org/3.11/library/json.html#json.load
def evidence_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate field in signing evidence")
    return result


# Each matrix cell has an independently derived ABI, archive set and target directory. Verify
# against the plan and the original boot logs before staging that cell.
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idstrategymatrix
def collect_build(
    plan: SourceManifest, arch: Arch, fmt: PackageFormat, folder: str
) -> PackagedBuild:
    label: str = f"{fmt}-{arch}"
    src: Path = OUTPUT / label
    result: BuildResult = json.loads(
        (src / "result.json").read_text(), object_pairs_hook=evidence_object
    )
    files: dict[str, str] = package_files(plan, fmt, arch)
    abi = kernel_abi(plan, fmt)
    samples: dict[str, dict[str, int]] = boot_samples(src, arch, fmt, abi, plan["bbr"]["name"])
    config: Path = src / "kernel.config"
    toolchain: Toolchain = check_config(
        config.read_text(),
        arch,
        fmt,
        plan["bbr"],
        plan["llvm"],
        sources=result["toolchain"].get("network_cflags"),
    )
    if (
        {p.name for p in src.glob(f"*.{fmt}")} != set(files)
        or not (src / "modules.txt").is_file()
        or result["modules_sha256"] != digest(src / "modules.txt")
        or result["unsigned_sha256"] != {name: digest(src / name) for name in files}
        or result["identity"] != plan["identity"]
        or result.get("source_sha256") != plan["source_sha256"]
        or result["arch"] != arch
        or result["format"] != fmt
        or result["abi"] != abi
        or result.get("toolchain") != toolchain
        or result.get("boot_memory_kib") != samples["max"]
        or result.get("qemu64_memory_kib") != samples.get("qemu64")
    ):
        raise ValueError(f"Incomplete or inconsistent artifact: {label}")
    check_build_result(result)
    # Copy only plan-derived package and evidence paths. An unrelated file in a downloaded
    # artifact has no place in the signed repository.
    # https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.is_file
    dest: Path = SITE / folder
    dest.mkdir(parents=True)
    for name in files:
        shutil.copyfile(src / name, dest / name)
    packages: dict[str, str] = {f"{folder}/{name}": asset for name, asset in files.items()}
    # Boot checks above consume the original logs. Only CI needs those diagnostics.
    # https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts
    for name in ("kernel.config", "modules.txt"):
        shutil.copyfile(src / name, ASSETS / f"{label}-{name}")
    return {**result, "packages": packages}


# Treat downloaded artifacts as inputs. Bind their claims to the planner output and independently
# recheck source identities before any key import.
# https://github.com/actions/download-artifact/blob/9000827ccba6bdab643e8b6fd33ac0654aef8333/README.md#L73-L78
# https://docs.github.com/en/actions/reference/security/secure-use#using-third-party-actions
def collect() -> RepositoryManifest:
    source: Path = SOURCE
    plan: SourceManifest = json.loads(
        (source / "manifest.json").read_text(), object_pairs_hook=evidence_object
    )
    if plan.keys() != SourceManifest.__annotations__.keys():
        raise ValueError("Unexpected source manifest fields")
    if "EXPECTED_PLAN" in os.environ:
        expected: dict[str, object] = json.loads(os.environ["EXPECTED_PLAN"])
        if any(plan.get(key) != value for key, value in expected.items()):
            raise ValueError("Manifest differs from the original release plan")
    abi: str = release_id(plan["version"], plan["serial"], plan["identity"])
    if plan["abi"] != abi or plan["tag"] != f"v{abi}":
        raise ValueError("Inconsistent release name")
    if plan["google_tip"] not in plan["google"].values():
        raise ValueError("Google tip is outside the release plan")
    if plan["linux_signer"] not in SIGNERS:
        raise ValueError("Unrecognized kernel.org signer in manifest")
    archive: Path = linux_archive(source, plan)
    if source_hashes(archive) != plan["source_sha256"]:
        raise ValueError("Source archive or BBR patch differs from the prepared inputs")
    for path in (
        archive,
        archive.with_suffix(".sign"),
        source / "bbr.patch",
        nvidia_archive(source),
        NVIDIA_PATCH,
    ):
        shutil.copyfile(path, ASSETS / path.name)
    # Require each planned architecture and package format exactly once. Recompute the checks from
    # the logs and config, including the CPU fallback where required.
    # https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/run-job-variations#handling-failures
    # https://docs.python.org/3.11/library/json.html#json.loads
    results = [
        collect_build(plan, arch, fmt, folder)
        for arch in ARCHES
        for fmt, folder in package_folders(arch).items()
    ]
    return {**plan, "builds": results}
