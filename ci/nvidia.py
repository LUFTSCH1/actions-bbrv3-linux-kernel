"""Build only the open compute modules against a fully linked native kernel."""

import re
import subprocess
from pathlib import Path
from typing import Final

from ci.licenses import nvidia_notice
from ci.models import NvidiaModules
from ci.naming import NVIDIA_VERSION, PROJECT_NAME, build_user
from ci.source import NVIDIA_COMMIT, NVIDIA_PATCH, nvidia_archive

MODULES: Final[tuple[str, ...]] = ("nvidia", "nvidia-uvm")


# Read fields from the exact staged file to avoid resolving modules for the running host.
# https://manpages.debian.org/trixie/kmod/modinfo.8.en.html#OPTIONS
def field(module: Path, name: str) -> str:
    return subprocess.check_output(["modinfo", "-F", name, module], text=True).strip()


# NVIDIA requires a matching toolchain. Its GCC compatibility probe can disagree for Clang, so
# require equality with the full saved compiler banner before bypassing that probe.
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/kernel-open/conftest.sh#L5923-L5988
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L66-L73
def check_compiler(tree: Path, tools: Path) -> None:
    # NVIDIA's GCC probe compares __GNUC__ with the Clang release number.
    # Compare the full Clang identification that Kbuild saved instead.
    output: str = subprocess.check_output([tools / "clang", "--version"], text=True)
    version: str = output.splitlines()[0]
    if f'CONFIG_CC_VERSION_TEXT="{version}"' not in (tree / ".config").read_text().splitlines():
        raise ValueError("NVIDIA compiler differs from the kernel compiler")


# The resource manager bypasses Kbuild. Use a regular module's actual command to transfer only
# required hardening switches. Copying include paths or ThinLTO flags here would change its build
# contract.
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/Makefile#L10-L44
# https://github.com/torvalds/linux/blob/v7.4/scripts/Kbuild.include#L165-L207
def resource_flags(tree: Path) -> list[str]:
    # The resource manager is linked into nvidia.ko but built outside Kbuild.
    # Match a real kernel module without copying LTO, include or tracing flags.
    record: Path = tree / "net/sched/.sch_pie.o.cmd"
    with record.open() as stream:
        command: list[str] = stream.readline().partition(";")[0].split()
    # For x86 require the mitigations selected in the final config to appear in the reference
    # command. A missing compiler switch is a build failure.
    # https://github.com/torvalds/linux/blob/v7.4/arch/x86/Makefile#L15-L31
    # https://github.com/torvalds/linux/blob/v7.4/arch/x86/Makefile#L217-L236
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
    # The arm64 compiler may encode BTI and return-address signing together in one
    # branch-protection option. Preserve the complete option.
    # https://github.com/torvalds/linux/blob/v7.4/arch/arm64/Makefile#L76-L98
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


# Reject missing or extra drivers. Compare vermagic and key ID with an in-tree module before
# independently verifying the installed bytes.
# https://github.com/torvalds/linux/blob/v7.4/include/linux/vermagic.h#L10-L45
# https://docs.kernel.org/admin-guide/module-signing.html#signed-modules-and-stripping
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
    # A vendor makefile change must not silently restore whoami and hostname. Check the final
    # resource manager string, which is independent of Kbuild's vermagic and modinfo fields.
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/utils.mk#L558-L569
    banner: re.Match[bytes] | None = re.search(
        rb"nvidia id: [^\x00\r\n]+", (directory / "nvidia.ko").read_bytes()
    )
    if not banner or f"({build_user()}@{PROJECT_NAME})".encode() not in banner[0]:
        raise ValueError("Unexpected NVIDIA build identity")


# Build against the full kernel output and its symbol CRCs. Apply our reviewed UVM fix only to the
# exact driver archive it targets.
# https://docs.kernel.org/kbuild/modules.html#module-versioning
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/kernel-open/nvidia-uvm/uvm_devmem.h#L192-L249
def build(
    source: Path, tree: Path, root: Path, abi: str, env: dict[str, str], *, jobs: str
) -> NvidiaModules:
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
    # Limit IGNORE_CC_MISMATCH to this driver subprocess environment after the exact Clang check.
    # Pass the matching linker and inspection tools explicitly.
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/kernel-open/conftest.sh#L5923-L5988
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L66-L73
    tools: Path = Path(env["LLVM"])
    check_compiler(tree, tools)
    # The resource manager generates its own C version string. Supply the same owner, logical
    # host and UTC epoch as Linux through the vendor's make defaults, scoped to this driver.
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/utils.mk#L109-L117
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/utils.mk#L558-L569
    # https://manpages.debian.org/trixie/coreutils/date.1.en.html#DESCRIPTION
    # https://manpages.debian.org/trixie/coreutils/date.1.en.html#EXAMPLES
    env = dict(
        env,
        IGNORE_CC_MISMATCH="1",
        NV_BUILD_USER=env["KBUILD_BUILD_USER"],
        NV_BUILD_HOST=env["KBUILD_BUILD_HOST"],
        DATE=f"LC_ALL=C date -u -d @{int(env['SOURCE_DATE_EPOCH'])}",
    )
    # NVIDIA compiles the resource manager with EXTRA_CFLAGS and the kernel interfaces with
    # Kbuild. Map the driver root in both. For O=, also cover the separate source headers.
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/utils.mk#L84-L90
    # https://docs.kernel.org/kbuild/reproducible-builds.html#absolute-filenames
    # https://clang.llvm.org/docs/ClangCommandLineReference.html#cmdoption-clang-ffile-prefix-map
    kernel: Path = tree / "source" if (tree / "source").is_symlink() else tree
    driver_map: str = f"-ffile-prefix-map={driver.resolve()}=."
    for key in ("KCFLAGS", "KAFLAGS"):
        env[key] += f" {driver_map}"
        if kernel != tree:
            env[key] += f" -ffile-prefix-map={kernel.resolve()}=."
    # Use the kernel job's CPU affinity limit for both native make invocations.
    # https://www.gnu.org/software/make/manual/html_node/Parallel.html
    make: list[str] = [
        "make",
        jobs,
        f"CC={tools}/clang",
        f"LD={tools}/ld.lld",
        f"OBJDUMP={tools}/llvm-objdump",
    ]
    # Build only the compute resource manager and the requested interfaces. Headless training does
    # not require the display engine.
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/Makefile#L10-L44
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/kernel-open/Makefile#L104-L126
    extra: str = " ".join([*resource_flags(tree), driver_map])
    subprocess.run(
        [*make, f"EXTRA_CFLAGS={extra}", "kernel-open/nvidia/nv-kernel.o_binary"],
        cwd=driver,
        env=env,
        check=True,
    )
    # Give NVIDIA separate source and output paths when Kbuild used O=. The target ABI must never
    # default to the CI host.
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/kernel-open/Makefile#L21-L67
    # https://docs.kernel.org/kbuild/modules.html#building-external-modules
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
    # Stage in updates/nvidia using Kbuild's own strip and signing order. Index at install time
    # when the matching base and DRM packages are present.
    # https://docs.kernel.org/kbuild/modules.html#install-mod-dir
    # https://github.com/torvalds/linux/blob/v7.4/scripts/Makefile.modinst#L76-L125
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/kernel-open/Makefile#L117-L132
    target: Path = root.parent / "nvidia"
    subprocess.run(
        [
            *interface,
            "modules_install",
            "DEPMOD=true",
            "INSTALL_MOD_DIR=updates/nvidia",
            f"INSTALL_MOD_PATH={target.resolve()}",
        ],
        env=env,
        check=True,
    )
    # Check driver-specific metadata here. The common staging check verifies the signed bytes
    # of every installed module, including both external objects.
    # https://github.com/torvalds/linux/blob/v7.4/scripts/Makefile.modinst#L99-L110
    # https://docs.openssl.org/3.5/man1/openssl-cms/#verification-options
    modules: Path = Path("lib/modules") / abi
    installed: Path = target / modules / "updates/nvidia"
    verify(installed, root / modules / "kernel/net/sched/sch_pie.ko", abi)
    (target / "COPYING").write_bytes(nvidia_notice(driver))
    return {
        "version": NVIDIA_VERSION,
        "commit": NVIDIA_COMMIT,
        "payload_bytes": sum(p.stat().st_size for p in installed.iterdir()),
    }
