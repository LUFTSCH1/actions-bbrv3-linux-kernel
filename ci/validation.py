"""Validate the same Kconfig and guest evidence before packaging and signing."""

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from ci.models import BBR, Arch, PackageFormat, Toolchain

BUILTIN: Final[list[str]] = """
CC_IS_CLANG LD_IS_LLD 64BIT SMP EFI EFI_STUB EFI_PARTITION PCI PCI_MSI ACPI DEVTMPFS BLK_DEV_INITRD
RD_GZIP RD_XZ RD_ZSTD VIRTIO_PCI VIRTIO_BLK VIRTIO_NET VIRTIO_CONSOLE
VIRTIO_BALLOON HW_RANDOM_VIRTIO SCSI_VIRTIO BLK_DEV_SD BLK_DEV_NVME SATA_AHCI
RPS XPS BQL PARAVIRT_TIME_ACCOUNTING NO_HZ_IDLE HIGH_RES_TIMERS PREEMPT_LAZY
CRYPTO_LIB_AES_ARCH CRYPTO_LIB_GF128HASH_ARCH CRYPTO_LIB_SHA256_ARCH
CRYPTO_LIB_SHA512_ARCH CRYPTO_LIB_CHACHA_ARCH CRYPTO_LIB_POLY1305_ARCH
EXT4_FS XFS_FS VFAT_FS TMPFS TMPFS_POSIX_ACL BLK_DEV_DM SWAP
CGROUPS MEMCG CGROUP_PIDS USER_NS PID_NS NET_NS SECCOMP SECCOMP_FILTER
INOTIFY_USER FHANDLE AUTOFS_FS SECURITY SECURITYFS BPF_SYSCALL BPF_JIT BPF_EVENTS
DEBUG_INFO_BTF CGROUP_BPF NET_CLS_BPF NET_ACT_BPF NET_SCH_INGRESS XDP_SOCKETS
INET IPV6 IP_MULTIPLE_TABLES IPV6_MULTIPLE_TABLES SYN_COOKIES INET_TCP_DIAG
TUN NET_SCH_FQ NET_SCH_FQ_CODEL TCP_CONG_CUBIC NF_TABLES NF_TABLES_INET
NF_TABLES_NETDEV NF_CONNTRACK NF_NAT NFT_NAT NFT_CT NFT_MASQ NFT_REDIR
NFT_SOCKET NFT_TPROXY NETFILTER_INGRESS NF_FLOW_TABLE NF_FLOW_TABLE_INET
NFT_FLOW_OFFLOAD NFT_LIMIT NFT_REJECT_INET
""".split()
AVAILABLE: Final[list[str]] = (
    "WIREGUARD VETH VLAN_8021Q BRIDGE OVERLAY_FS ZRAM NET_SCH_CAKE DM_CRYPT".split()
)
EXCLUDE: Final[list[str]] = (
    "X86_NATIVE_CPU KVM WLAN BT USB_SUPPORT DRM SOUND MEDIA_SUPPORT HIBERNATION KASAN".split()
)


def network_cflags(arch: Arch, fmt: PackageFormat, bbr_file: str) -> dict[str, str]:
    if arch != "x86_64":
        return {}
    if bbr_file not in ("tcp_bbr.c", "tcp_bbr3.c"):
        raise ValueError("Unrecognized BBR translation unit")
    # Keep generic x86-64. Only these files get a higher optimization level.
    sources: tuple[str, ...] = (
        "drivers/net/virtio_net.c",
        "net/netfilter/nf_flow_table_ip.c",
        f"net/ipv4/{bbr_file}",
    )
    return dict.fromkeys(sources, "-O2" if fmt == "apk" else "-O3")


def network_text_delta(
    baseline: Mapping[str, int], optimized: Mapping[str, int], sources: Mapping[str, str]
) -> int:
    for level, sizes in (("-Os", baseline), ("-O2", optimized)):
        if sizes.keys() != sources.keys() or any(
            type(n) is not int or n <= 0 for n in sizes.values()
        ):
            raise ValueError(f"Invalid {level} network object sizes")
    return sum(optimized.values()) - sum(baseline.values())


def check_config(
    text: str, arch: Arch, fmt: PackageFormat, bbr: BBR, llvm_version: str
) -> Toolchain:
    name: str = bbr["name"]
    cfg: dict[str, str] = dict(re.findall(r"^CONFIG_(\w+)=(.*)$", text, re.MULTILINE))
    required: dict[str, str] = dict.fromkeys(BUILTIN, "y")
    required.update(
        DEFAULT_TCP_CONG=f'"{name}"', DEFAULT_NET_SCH='"fq"', NR_CPUS="8" if fmt == "apk" else "32"
    )
    extra: dict[str, list[str]] = {
        # The crypto library selects these arch backends internally. Validate the
        # generated configuration instead of setting hidden symbols in a fragment.
        "x86_64": [
            "KVM_GUEST",
            "SERIAL_8250_CONSOLE",
            "PARAVIRT_SPINLOCKS",
            "PARAVIRT_CLOCK",
            "CRYPTO_AES_NI_INTEL",
        ],
        "aarch64": [
            "ARM64_4K_PAGES",
            "SERIAL_AMBA_PL011_CONSOLE",
            "PCI_HOST_GENERIC",
            "CRYPTO_AES_ARM64_CE_BLK",
            "CRYPTO_GHASH_ARM64_CE",
        ],
        "deb": ["SECURITY_APPARMOR", "BTRFS_FS"],
        "rpm": ["SECURITY_SELINUX", "BTRFS_FS"],
        "apk": ["CC_OPTIMIZE_FOR_SIZE"],
    }
    if fmt == "apk":
        required["LTO_NONE"] = "y"
    else:
        required.update(
            CC_OPTIMIZE_FOR_PERFORMANCE="y",
            LTO_CLANG_THIN="y",
            MODULE_SIG_ALL="y",
            MODULE_SIG_KEY_TYPE_ECDSA="y",
        )
    required.update(dict.fromkeys(extra[arch] + extra[fmt], "y"))
    problems: list[str] = [
        f"{key} expected {value}, got {cfg.get(key, 'n')}"
        for key, value in required.items()
        if cfg.get(key) != value
    ]
    problems.extend(f"missing {k}" for k in AVAILABLE if cfg.get(k) not in ("m", "y"))
    problems.extend(f"unwanted {k}" for k in EXCLUDE if cfg.get(k) in ("m", "y"))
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
        "network_cflags": network_cflags(arch, fmt, bbr["file"]),
    }


def check_boot(log: str, abi: str, name: str) -> dict[str, int]:
    if f"KVMNET-OK {abi} {name}" not in log.splitlines() or re.search(
        r"KVMNET-FAIL|Kernel panic|BUG:|Out of memory:|Oops:", log
    ):
        raise ValueError("Guest boot did not complete cleanly")
    # /proc/meminfo reports KiB. Keep the sample separate from image and package sizes.
    sample: dict[str, int] = {
        k: int(v) for k, v in re.findall(r"^(\w+):[ \t]+(\d+) kB\r?$", log, re.M)
    }
    if not {"MemTotal", "MemAvailable", "Slab", "KernelStack"} <= sample.keys():
        raise ValueError("Missing guest memory sample")
    return sample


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


def boot_samples(directory: Path, arch: Arch, abi: str, name: str) -> dict[str, dict[str, int]]:
    """Read the same evidence before packaging and again before signing."""
    samples: dict[str, dict[str, int]] = {}
    models: tuple[str, ...] = ("max", "qemu64") if arch == "x86_64" else ("max",)
    for model in models:
        filename: str = "boot.log" if model == "max" else "boot-qemu64.log"
        log: str = (directory / filename).read_text(errors="replace")
        # SeaBIOS may prefix the first guest line with a reset (ESC c) and CSI
        # sequences. Strip display controls only in memory, keeping the raw log.
        log = re.sub(r"\x1b(?:c|\[[0-?]*[ -/]*[@-~])", "", log)
        samples[model] = check_boot(log, abi, name)
        if model == "qemu64":
            check_fallback_cpu(log)
    return samples
