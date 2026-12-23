"""Build only the open compute modules against a fully linked native kernel."""

import os
import subprocess
from pathlib import Path
from typing import Final

from ci.licenses import nvidia_notice
from ci.models import NvidiaModules
from ci.naming import NVIDIA_VERSION
from ci.source import NVIDIA_COMMIT, NVIDIA_PATCH, nvidia_archive

MODULES: Final[tuple[str, ...]] = ("nvidia", "nvidia-uvm")


def field(module: Path, name: str) -> str:
    return subprocess.check_output(["modinfo", "-F", name, module], text=True).strip()


def check_compiler(tree: Path, tools: Path) -> None:
    # NVIDIA's GCC probe compares __GNUC__ with the Clang release number.
    # Compare the full Clang identification that Kbuild saved instead.
    output: str = subprocess.check_output([tools / "clang", "--version"], text=True)
    version: str = output.splitlines()[0]
    if f'CONFIG_CC_VERSION_TEXT="{version}"' not in (tree / ".config").read_text().splitlines():
        raise ValueError("NVIDIA compiler differs from the kernel compiler")


def resource_flags(tree: Path) -> list[str]:
    # The resource manager is linked into nvidia.ko but built outside Kbuild.
    # Match a real kernel module without copying LTO, include or tracing flags.
    record: Path = tree / "net/sched/.sch_pie.o.cmd"
    with record.open() as stream:
        command: list[str] = stream.readline().partition(";")[0].split()
    x86: dict[str, str] = {
        "MITIGATION_RETPOLINE": "-mretpoline-external-thunk",
        "MITIGATION_RETHUNK": "-mfunction-return=thunk-extern",
        "MITIGATION_SLS": "-mharden-sls=all",
        "X86_KERNEL_IBT": "-fcf-protection=branch",
    }
    config: set[str] = set((tree / ".config").read_text().splitlines())
    for key, flag in x86.items():
        if f"CONFIG_{key}=y" in config and flag not in command:
            raise ValueError(f"Missing Kbuild flag for {key}")
    arm: str = next((a for a in command if a.startswith("-mbranch-protection=")), "")
    modes: list[str] = arm.partition("=")[2].split("+")
    for key, mode in (("ARM64_BTI_KERNEL", "bti"), ("ARM64_PTR_AUTH_KERNEL", "pac-ret")):
        if f"CONFIG_{key}=y" in config and mode not in modes and "standard" not in modes:
            raise ValueError(f"Missing Kbuild flag for {key}")
    allowed: set[str] = {
        *x86.values(),
        "-mindirect-branch-cs-prefix",
        "-fno-delete-null-pointer-checks",
        "-fno-strict-overflow",
        arm,
    }
    return [arg for arg in command if arg in allowed]


def verify(directory: Path, reference: Path, abi: str) -> None:
    if {p.name for p in directory.iterdir()} != {f"{name}.ko" for name in MODULES}:
        raise ValueError("Unexpected NVIDIA module set")
    # Match the signing key and vermagic of a module from the boot test.
    key: str = field(reference, "sig_key")
    magic: str = field(reference, "vermagic")
    if not key or not magic.startswith(abi + " "):
        raise ValueError("Invalid in-tree module reference")
    for name in MODULES:
        module: Path = directory / f"{name}.ko"
        if (
            module.is_symlink()
            or field(module, "name") != name.replace("-", "_")
            or field(module, "version") != NVIDIA_VERSION
            or field(module, "vermagic") != magic
            or field(module, "sig_key") != key
            or field(module, "sig_hashalgo") != "sha384"
        ):
            raise ValueError(f"Wrong driver version, ABI or signature: {name}")
    if "nvidia" not in field(directory / "nvidia-uvm.ko", "depends").split(","):
        raise ValueError("Missing NVIDIA UVM dependency")


def build(source: Path, tree: Path, root: Path, abi: str, env: dict[str, str]) -> NvidiaModules:
    archive: Path = nvidia_archive(source)
    if not (tree / "Module.symvers").stat().st_size:
        raise ValueError("Missing kernel exports")
    driver: Path = tree.parent / "open-gpu-kernel-modules"
    driver.mkdir()
    subprocess.run(["tar", "-xzf", archive, "--strip-components=1", "-C", driver], check=True)
    subprocess.run(
        ["git", "apply", "--no-index", NVIDIA_PATCH],
        cwd=driver,
        env={**env, "GIT_CEILING_DIRECTORIES": str(driver.parent.resolve())},
        check=True,
    )
    tools: Path = Path(env["LLVM"])
    check_compiler(tree, tools)
    env = {**env, "IGNORE_CC_MISMATCH": "1"}
    make: list[str] = [
        "make",
        f"-j{len(os.sched_getaffinity(0))}",
        f"CC={tools}/clang",
        f"LD={tools}/ld.lld",
        f"OBJDUMP={tools}/llvm-objdump",
    ]
    # The default top-level target also builds the display engine. Build the
    # OS-independent resource manager, then use NVIDIA's Kbuild entry point.
    extra: str = " ".join(resource_flags(tree))
    subprocess.run(
        [*make, f"EXTRA_CFLAGS={extra}", "kernel-open/nvidia/nv-kernel.o_binary"],
        cwd=driver,
        env=env,
        check=True,
    )
    # An out-of-tree kernel build has a source symlink in its output directory.
    kernel: Path = tree / "source" if (tree / "source").is_symlink() else tree
    interface: list[str] = [
        *make,
        "-C",
        str(driver / "kernel-open"),
        f"SYSSRC={kernel.resolve()}",
        f"SYSOUT={tree.resolve()}",
        f"KERNEL_UNAME={abi}",
        "NV_KERNEL_MODULES=" + " ".join(MODULES),
    ]
    subprocess.run([*interface, "modules"], env=env, check=True)
    target: Path = root.parent / "nvidia"
    subprocess.run(
        [
            *interface,
            "modules_install",
            "DEPMOD=true",
            "INSTALL_MOD_STRIP=1",
            "INSTALL_MOD_DIR=updates/nvidia",
            f"INSTALL_MOD_PATH={target.resolve()}",
        ],
        env=env,
        check=True,
    )
    modules: Path = Path("lib/modules") / abi
    installed: Path = target / modules / "updates/nvidia"
    verify(installed, root / modules / "kernel/net/sched/sch_pie.ko", abi)
    subprocess.run(
        ["sh", "ci/verify-modules.sh", kernel, tree, *sorted(installed.iterdir())], check=True
    )
    (target / "COPYING").write_bytes(nvidia_notice(driver))
    return {
        "version": NVIDIA_VERSION,
        "commit": NVIDIA_COMMIT,
        "payload_bytes": sum(p.stat().st_size for p in installed.iterdir()),
    }
