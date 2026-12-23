"""Validate the same Kconfig and guest evidence before packaging and signing."""

import re
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Final

from ci.llvm import matches_revision
from ci.llvm import validate as validate_llvm
from ci.models import BBR, LLVM, Arch, PackageFormat, Toolchain

BUILTIN: Final[list[str]] = """
CC_IS_CLANG LD_IS_LLD MODULES 64BIT SMP EFI EFI_STUB EFI_PARTITION PCI PCI_MSI ACPI DEVTMPFS BLK_DEV_INITRD
RD_GZIP RD_XZ RD_ZSTD VIRTIO_PCI VIRTIO_BLK VIRTIO_NET VIRTIO_CONSOLE
VIRTIO_BALLOON HW_RANDOM_VIRTIO SCSI_VIRTIO BLK_DEV_SD BLK_DEV_NVME SATA_AHCI
RPS XPS BQL RFS_ACCEL PARAVIRT_TIME_ACCOUNTING NO_HZ_IDLE HIGH_RES_TIMERS PREEMPT_LAZY
CRYPTO_AES CRYPTO_CTR CRYPTO_GCM CRYPTO_LIB_AES_ARCH CRYPTO_LIB_GF128HASH_ARCH CRYPTO_LIB_SHA256_ARCH
CRYPTO_LIB_SHA512_ARCH CRYPTO_LIB_CHACHA_ARCH CRYPTO_LIB_POLY1305_ARCH
EXT4_FS XFS_FS VFAT_FS TMPFS TMPFS_POSIX_ACL BLK_DEV_DM SWAP
NAMESPACES USER_NS PID_NS UTS_NS IPC_NS NET_NS KEYS POSIX_MQUEUE UNIX98_PTYS
CGROUPS MEMCG CGROUP_PIDS CGROUP_SCHED CPUSETS CFS_BANDWIDTH FAIR_GROUP_SCHED
BLK_CGROUP BLK_DEV_THROTTLING BLK_CGROUP_IOCOST BLK_CGROUP_IOPRIO
SECCOMP SECCOMP_FILTER TMPFS_XATTR EXT4_FS_SECURITY EXT4_FS_POSIX_ACL XFS_POSIX_ACL
INOTIFY_USER FHANDLE AUTOFS_FS SECURITY SECURITYFS BPF_SYSCALL BPF_JIT BPF_EVENTS
DEBUG_INFO_BTF CGROUP_BPF NET_CLS_BPF NET_ACT_BPF NET_SCH_INGRESS XDP_SOCKETS
INET IPV6 IP_MULTICAST IP_MULTIPLE_TABLES IPV6_MULTIPLE_TABLES SYN_COOKIES INET_TCP_DIAG
TUN NET_SCH_FQ NET_SCH_FQ_CODEL TCP_CONG_CUBIC NF_TABLES NF_TABLES_INET
NF_TABLES_NETDEV NF_CONNTRACK NF_NAT NFT_NAT NFT_CT NFT_MASQ NFT_REDIR
NFT_SOCKET NFT_TPROXY NETFILTER_INGRESS NF_FLOW_TABLE NF_FLOW_TABLE_INET
NFT_FLOW_OFFLOAD NFT_LIMIT NFT_REJECT_INET TLS_DEVICE
VMGENID HOTPLUG_PCI_PCIE PCI_IOV LRU_GEN LRU_GEN_ENABLED RANDOMIZE_BASE
""".split()
AVAILABLE: Final[list[str]] = """
WIREGUARD VETH VLAN_8021Q BRIDGE BRIDGE_NETFILTER OVERLAY_FS FUSE_FS ZRAM NET_SCH_CAKE DM_CRYPT
VXLAN MACVLAN IPVLAN NFT_COMPAT NETFILTER_XT_MATCH_ADDRTYPE NETFILTER_XT_MATCH_CONNTRACK
IP_NF_FILTER IP_NF_NAT IP_NF_RAW IP_NF_MANGLE IP_NF_TARGET_MASQUERADE
IP6_NF_FILTER IP6_NF_NAT IP6_NF_RAW IP6_NF_MANGLE IP6_NF_TARGET_MASQUERADE
CRYPTO_CHACHA20POLY1305 NET_VRF BONDING VIRTIO_VSOCKETS VIRTIO_MEM 9P_FS
IP_SET IP_VS IP_NF_IPTABLES_LEGACY IP6_NF_IPTABLES_LEGACY NETFILTER_XT_MATCH_SOCKET
IGB IGC IXGBE I40EVF R8169 USB_HID
""".split()
EXCLUDE: Final[list[str]] = (
    "LOCALVERSION_AUTO X86_NATIVE_CPU KVM KEXEC WLAN BT SOUND MEDIA_SUPPORT HIBERNATION KASAN "
    "DRM_RADEON DRM_NOUVEAU DRM_I915 DRM_XE".split()
)
HOST_MODULES: Final[list[str]] = """
SCSI_AACRAID SCSI_QLA_FC SCSI_LPFC NFSD CEPH_FS BLK_DEV_RBD CHELSIO_T4 QEDE SFC
INFINIBAND INFINIBAND_USER_ACCESS INFINIBAND_USER_MAD INFINIBAND_IPOIB
MLX5_INFINIBAND INFINIBAND_BNXT_RE INFINIBAND_EFA NVME_RDMA
DRM DRM_AMDGPU
""".split()


# Kbuild controls ISA selection and assembly. Only tune C translation units.
NETWORK_CORE: Final[tuple[str, ...]] = (
    "drivers/net/virtio_net.c",
    "net/netfilter/nf_flow_table_ip.c",
)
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


def network_cflags(
    arch: Arch, fmt: PackageFormat, bbr_file: str, sources: Collection[str] | None = None
) -> dict[str, str]:
    if bbr_file not in ("tcp_bbr.c", "tcp_bbr3.c"):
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
    cfg: dict[str, str] = dict(re.findall(r"^CONFIG_(\w+)=(.*)$", text, re.MULTILINE))
    required: dict[str, str] = dict.fromkeys(BUILTIN, "y")
    required.update(
        TCP_CONG_BBR="y",
        DEFAULT_BBR="y",
        DEFAULT_TCP_CONG='"bbr"',
        DEFAULT_NET_SCH='"fq"',
        NR_CPUS="8" if fmt == "apk" else "64",
        # The boot test loads these from the installed module tree.
        TLS="m",
        NET_SCH_PIE="m",
        NET_SCH_FQ_PIE="m",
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
        "apk": [
            "CC_OPTIMIZE_FOR_SIZE",
            "MODULE_COMPRESS",
            "MODULE_COMPRESS_GZIP",
            "MODULE_DECOMPRESS",
        ],
    }
    if fmt == "apk":
        required["LTO_NONE"] = "y"
    else:
        # arm64 selects Image verification by default when PE support is enabled.
        image: str = "BZIMAGE" if arch == "x86_64" else "IMAGE"
        required[f"KEXEC_{image}_VERIFY_SIG"] = "y"
        required.update(dict.fromkeys(HOST_MODULES, "m"))
        required.update(
            CC_OPTIMIZE_FOR_PERFORMANCE="y",
            LTO_CLANG_THIN="y",
            KEXEC_FILE="y",
            KEXEC_SIG="y",
            CRASH_DUMP="y",
            PROC_VMCORE="y",
            MODULE_SIG="y",
            MODULE_SIG_ALL="y",
            MODULE_SIG_SHA384="y",
            MODULE_SIG_KEY_TYPE_ECDSA="y",
            FW_LOADER_COMPRESS_XZ="y",
            FW_LOADER_COMPRESS_ZSTD="y",
            NUMA="y",
            CHECKPOINT_RESTORE="y",
            USERFAULTFD="y",
            UCLAMP_TASK_GROUP="y",
            MLX5_CORE_EN="y",
            MLX5_EN_TLS="y",
            XFS_SUPPORT_V4="y",
            NFSD_V4="y",
            PCI_P2PDMA="y",
            DEVICE_PRIVATE="y",
            DEVICE_MIGRATION="y",
            HMM_MIRROR="y",
            DMA_SHARED_BUFFER="y",
            INFINIBAND_ON_DEMAND_PAGING="y",
            DRM_AMD_DC="y",
            DRM_AMDGPU_USERPTR="y",
            HSA_AMD="y",
            HSA_AMD_SVM="y",
            HSA_AMD_P2P="y",
        )
    required.update(dict.fromkeys(extra[arch] + extra[fmt], "y"))
    problems: list[str] = [
        f"{key} expected {value}, got {cfg.get(key, 'n')}"
        for key, value in required.items()
        if cfg.get(key) != value
    ]
    available: list[str] = AVAILABLE.copy()
    excluded: list[str] = [*EXCLUDE, "TCP_CONG_BBR3", "DEFAULT_BBR3"]
    if fmt == "apk":
        excluded.extend(
            [
                "KEXEC_FILE",
                "CRASH_DUMP",
                "MODULE_SIG",
                "ZONE_DEVICE",
                "HSA_AMD",
                "HSA_AMD_SVM",
                "HSA_AMD_P2P",
                *HOST_MODULES,
            ]
        )
    else:
        excluded.append("MODULE_COMPRESS")
        available.extend(["I40E", "ICE", "MLX5_CORE", "BNXT", "SCSI_MPT3SAS", "MEGARAID_SAS"])
    problems.extend(f"missing {k}" for k in available if cfg.get(k) not in ("m", "y"))
    problems.extend(f"unwanted {k}" for k in excluded if cfg.get(k) in ("m", "y"))
    # A branch snapshot may report the same version number as the tagged build.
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


def check_guest(log: str, marker: str) -> None:
    if marker not in log.splitlines() or re.search(
        r"KVMNET-FAIL|Kernel panic|BUG:|Out of memory:|Oops:", log
    ):
        raise ValueError("Guest boot did not complete cleanly")


def check_boot(log: str, abi: str, name: str) -> dict[str, int]:
    check_guest(log, f"KVMNET-OK {abi} {name}")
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


def boot_samples(
    directory: Path, arch: Arch, fmt: PackageFormat, abi: str, name: str
) -> dict[str, dict[str, int]]:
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
    if fmt != "apk":
        log = (directory / "boot-amdgpu.log").read_text(errors="replace")
        check_guest(log, f"KVMNET-KFD {abi}")
    return samples
