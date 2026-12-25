"""Validate the same Kconfig and guest evidence before packaging and signing."""

import re
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Final

from ci.kconfig import config_values, feature_problems
from ci.llvm import matches_revision
from ci.llvm import validate as validate_llvm
from ci.models import BBR, LLVM, Arch, BuildResult, PackageFormat, Toolchain
from ci.naming import PROJECT_NAME, build_user

# This project targets a short list of networking translation units to bound text growth. No
# per-file override may change Kbuild's ISA choice.
# https://docs.kernel.org/kbuild/makefiles.html#compilation-flags
# https://clang.llvm.org/docs/CommandGuide/clang.html#cmdoption-O3
# Kbuild controls ISA selection and assembly. Only tune C translation units.
NETWORK_CORE: Final[tuple[str, ...]] = (
    "drivers/net/virtio_net.c",
    "net/netfilter/nf_flow_table_ip.c",
)
# On Alpine keep size optimization globally and measure the trade-off for packet processing,
# software TLS and crypto hot paths.
# https://clang.llvm.org/docs/CommandGuide/clang.html#cmdoption-Os
# https://docs.kernel.org/networking/tls.html#creating-a-tls-connection
APK_HOT_PATHS: Final[tuple[str, ...]] = (
    "net/core/dev.c",
    "net/core/gro.c",
    "net/core/skbuff.c",
    "net/ipv4/tcp_input.c",
    "net/ipv4/tcp_output.c",
    "net/sched/sch_fq.c",
    "net/tls/tls_sw.c",
    "crypto/gcm.c",
    "lib/crypto/aes.c",
    "lib/crypto/gf128hash.c",
    "lib/crypto/chacha.c",
    "lib/crypto/poly1305.c",
    "lib/crypto/chacha20poly1305.c",
    "drivers/net/wireguard/send.c",
    "drivers/net/wireguard/receive.c",
)
AES_GCM_GLUE: Final[dict[Arch, str]] = {
    "x86_64": "arch/x86/crypto/aesni-intel_glue.c",
    "aarch64": "arch/arm64/crypto/ghash-ce-glue.c",
}


# Regular arm64 keeps the baseline. Test O3 for selected x86 objects and O2 for Alpine. Measure
# throughput before changing these profile choices.
# https://clang.llvm.org/docs/CommandGuide/clang.html#cmdoption-O2
# https://clang.llvm.org/docs/CommandGuide/clang.html#cmdoption-O3
def network_cflags(
    arch: Arch, fmt: PackageFormat, bbr_file: str, sources: Collection[str] | None = None
) -> dict[str, str]:
    if bbr_file != "tcp_bbr.c":
        raise ValueError("Unrecognized BBR translation unit")
    if arch == "aarch64" and fmt != "apk":
        return {}
    level: str = "-O2" if fmt == "apk" else "-O3"
    candidates: tuple[str, ...] = NETWORK_CORE
    if fmt == "apk":
        candidates += (*APK_HOT_PATHS, AES_GCM_GLUE[arch])
    # The BBR file is identified from the applied patch. Other paths are hints:
    # an upstream rename must not prevent an otherwise valid kernel from booting.
    flags: dict[str, str] = {f"net/ipv4/{bbr_file}": level}
    for name in candidates:
        if sources is None or name in sources:
            flags[name] = level
    return flags


# Require identical source coverage and positive native text sizes. Store signed byte deltas so
# shrinkage stays visible.
# https://llvm.org/docs/CommandGuide/llvm-size.html#options
def network_text_delta(
    baseline: Mapping[str, int], optimized: Mapping[str, int], sources: Mapping[str, str]
) -> int:
    for level, sizes in (("-Os", baseline), ("-O2", optimized)):
        if sizes.keys() != sources.keys() or any(
            type(n) is not int or n <= 0 for n in sizes.values()
        ):
            raise ValueError(f"Invalid {level} network object sizes")
    return sum(optimized.values()) - sum(baseline.values())


# Check resolved output again when signing. Match the single public TCP registration and exact
# built-in versus module choices for the boot probes.
# https://docs.kernel.org/kbuild/kconfig.html#environment-variables
# https://github.com/torvalds/linux/blob/v7.4/net/ipv4/tcp_cong.c#L93-L116
def check_config(
    text: str,
    arch: Arch,
    fmt: PackageFormat,
    bbr: BBR,
    llvm: LLVM,
    *,
    sources: Collection[str] | None = None,
) -> Toolchain:
    if bbr != {"name": "bbr", "file": "tcp_bbr.c"}:
        raise ValueError("Expected BBR v3 under the native TCP name")
    cfg: dict[str, str] = config_values(text)
    problems = feature_problems(cfg, arch, fmt)
    # Use Kbuild's own numeric representation for Clang and LLD. Check compiler revision
    # separately because snapshot and release numbers can coincide.
    # https://github.com/torvalds/linux/blob/v7.4/Makefile#L744-L751
    # https://github.com/torvalds/linux/blob/v7.4/scripts/cc-version.sh#L20-L31
    # https://github.com/torvalds/linux/blob/v7.4/scripts/ld-version.sh#L12-L23
    validate_llvm(llvm)
    llvm_version: str = llvm["version"]
    if not matches_revision(cfg.get("CC_VERSION_TEXT", ""), llvm):
        problems.append("Clang revision differs from the release plan")
    # Kconfig encodes tool versions as major * 10000 + minor * 100 + patch.
    for tool in ("CLANG", "LLD"):
        major, rest = divmod(int(cfg.get(f"{tool}_VERSION", "0")), 10000)
        version: str = f"{major}.{rest // 100}.{rest % 100}"
        if version != llvm_version:
            problems.append(f"{tool} expected {llvm_version}, got {version}")
    if problems:
        raise ValueError("Kconfig contract failed:\n" + "\n".join(problems))
    return {
        "clang": llvm_version,
        "lld": llvm_version,
        "optimization": "-Os" if fmt == "apk" else "-O2",
        "lto": "none" if fmt == "apk" else "thin",
        "network_cflags": network_cflags(arch, fmt, bbr["file"], sources),
    }


# Both architectures retain BTF. Measure the five reported sections on the linked kernel
# before the architecture-specific image rules strip or compress it.
# https://llvm.org/docs/CommandGuide/llvm-size.html#options
# https://docs.kernel.org/bpf/btf.html#introduction
KERNEL_SECTIONS: Final = frozenset({".text", ".rodata", ".data", ".bss", ".BTF"})


# The base payload includes the image plus the config and installed modules.
# Recheck positive byte counts before signing. JSON booleans are integers in Python.
# https://docs.kernel.org/kbuild/modules.html#module-installation
# https://docs.python.org/3.11/library/stdtypes.html#boolean-type-bool
def check_kernel_sizes(result: BuildResult) -> None:
    sections = result["sections_bytes"]
    image, payload = result["image_bytes"], result["payload_bytes"]
    if (
        sections.keys() != KERNEL_SECTIONS
        or any(type(n) is not int or n <= 0 for n in (*sections.values(), image, payload))
        or image >= payload
    ):
        raise ValueError(f"Invalid kernel sizes for {result['format']}-{result['arch']}")


# Each serial log covers one boot. Reject conflicting or concatenated success records,
# including in the separate KFD guest. A kernel diagnostic invalidates a success line.
# https://docs.kernel.org/admin-guide/serial-console.html#linux-serial-console
def check_guest(log: str, abi: str, marker: str) -> None:
    lines = log.splitlines()
    results = [line for line in lines if line.startswith(("KVMNET-OK ", "KVMNET-KFD "))]
    if results != [marker] or re.search(r"KVMNET-FAIL|Kernel panic|BUG:|Out of memory:|Oops:", log):
        raise ValueError("Guest boot did not complete cleanly")
    # Require the guest's /proc/version prefix. Keep the actual compiler and linker strings
    # emitted by Linux for diagnosis. The kernel config records the toolchain separately.
    # https://github.com/torvalds/linux/blob/v7.4/init/version.c#L36-L39
    # https://docs.kernel.org/kbuild/reproducible-builds.html#user-host
    prefix: str = f"KVMNET-VERSION Linux version {abi} ({build_user()}@{PROJECT_NAME}) ("
    versions = [line for line in lines if line.startswith("KVMNET-VERSION ")]
    if len(versions) != 1 or not versions[0].startswith(prefix):
        raise ValueError("Unexpected kernel build identity")


# Read one /proc/meminfo sample in KiB. Never merge duplicate readings into a single
# measurement. MemAvailable estimates memory for new work and is distinct from MemFree.
# https://man7.org/linux/man-pages/man5/proc_meminfo.5.html#DESCRIPTION
def check_boot(log: str, abi: str, name: str) -> dict[str, int]:
    check_guest(log, abi, f"KVMNET-OK {abi} {name}")
    sample: dict[str, int] = {}
    for key, value in re.findall(r"^(\w+):[ \t]+(\d+) kB\r?$", log, re.M):
        if key in sample:
            raise ValueError(f"Duplicate guest memory field: {key}")
        sample[key] = int(value)
    if not {"MemTotal", "MemAvailable", "Slab", "KernelStack"} <= sample.keys():
        raise ValueError("Missing guest memory sample")
    if sample["MemTotal"] == 0 or sample["MemAvailable"] > sample["MemTotal"]:
        raise ValueError("Invalid guest memory sample")
    return sample


# Use qemu64 only as a compatibility probe. Require evidence that accelerated instructions were
# absent so this test cannot pass on the fast path alone.
# https://www.qemu.org/docs/master/system/qemu-cpu-models.html#other-non-recommended-x86-cpus
def check_fallback_cpu(log: str) -> None:
    # The single-vCPU guest prints one /proc/cpuinfo flags field.
    rows: list[str] = re.findall(r"^flags[ \t]*:([^\r\n]*)", log, re.M)
    if len(rows) != 1:
        raise ValueError(f"Expected one fallback CPU flags line, found {len(rows)}")
    features: set[str] = set(rows[0].split())
    if "sse2" not in features:
        raise ValueError("Missing sse2 in fallback CPU flags")
    unexpected: set[str] = features.intersection({"aes", "avx", "avx2"})
    if unexpected:
        raise ValueError(f"Unexpected fallback CPU flags: {', '.join(sorted(unexpected))}")


# Keep raw serial output intact for audit. Strip reset and CSI sequences only while parsing, then
# apply the same checks to the signed job inputs.
# https://www.qemu.org/docs/master/system/invocation.html#hxtool-3
# https://invisible-island.net/xterm/ctlseqs/ctlseqs.html#h2-Controls-beginning-with-ESC
# https://invisible-island.net/xterm/ctlseqs/ctlseqs.html#h2-Functions-using-CSI-_-ordered-by-the-final-character_s_
def console_log(path: Path) -> str:
    log = path.read_text(errors="replace")
    return re.sub(r"\x1b(?:c|\[[0-?]*[ -/]*[@-~])", "", log)


def boot_samples(
    directory: Path, arch: Arch, fmt: PackageFormat, abi: str, name: str
) -> dict[str, dict[str, int]]:
    """Read the same evidence before packaging and again before signing."""
    samples: dict[str, dict[str, int]] = {}
    models: tuple[str, ...] = ("max", "qemu64") if arch == "x86_64" else ("max",)
    for model in models:
        filename: str = "boot.log" if model == "max" else "boot-qemu64.log"
        log = console_log(directory / filename)
        samples[model] = check_boot(log, abi, name)
        if model == "qemu64":
            check_fallback_cpu(log)
    # The separate guest proves KFD initialization for the server kernel. Physical GPU execution
    # still needs a hardware test.
    # https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdkfd/kfd_module.c#L48-L55
    if fmt != "apk":
        log = console_log(directory / "boot-amdgpu.log")
        check_guest(log, abi, f"KVMNET-KFD {abi}")
    return samples
