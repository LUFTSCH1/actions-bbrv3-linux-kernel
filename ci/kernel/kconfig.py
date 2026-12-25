"""Resolve disjoint kernel fragments and check the effective feature set."""

import re
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Final

from ci.core.artifacts import ROOT
from ci.core.models import Arch, PackageFormat

# Our boot contract requires built-in root, console and networking support even in a minimal
# guest. Check actual tristates, including dependencies selected indirectly.
# https://docs.kernel.org/kbuild/kconfig-language.html#menu-attributes
# https://www.qemu.org/docs/master/system/arm/virt.html#linux-guest-kernel-configuration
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
# Late services can autoload these features. Accept either built-in or modular support for
# overlay, firewall, tunnelling and offload users.
# https://docs.kernel.org/kbuild/kconfig-language.html#menu-attributes
# https://docs.kernel.org/networking/nf_flowtable.html#example-configuration
AVAILABLE: Final[list[str]] = """
WIREGUARD VETH VLAN_8021Q BRIDGE BRIDGE_NETFILTER OVERLAY_FS FUSE_FS ZRAM NET_SCH_CAKE DM_CRYPT
VXLAN MACVLAN IPVLAN NFT_COMPAT NETFILTER_XT_MATCH_ADDRTYPE NETFILTER_XT_MATCH_CONNTRACK
IP_NF_FILTER IP_NF_NAT IP_NF_RAW IP_NF_MANGLE IP_NF_TARGET_MASQUERADE
IP6_NF_FILTER IP6_NF_NAT IP6_NF_RAW IP6_NF_MANGLE IP6_NF_TARGET_MASQUERADE
CRYPTO_CHACHA20POLY1305 NET_VRF BONDING VIRTIO_VSOCKETS VIRTIO_MEM 9P_FS
IP_SET IP_VS IP_NF_IPTABLES_LEGACY IP6_NF_IPTABLES_LEGACY NETFILTER_XT_MATCH_SOCKET
IGB IGC IXGBE I40EVF R8169 USB_HID
""".split()
# These exclusions define the supported guest and server profiles. Keep host-specific tuning,
# legacy graphics and instrumentation outside the default image.
# https://docs.kernel.org/kbuild/kconfig-language.html#menu-attributes
# https://docs.kernel.org/dev-tools/kasan.html#usage
EXCLUDE: Final[list[str]] = (
    "LOCALVERSION_AUTO X86_NATIVE_CPU KVM KEXEC WLAN BT SOUND MEDIA_SUPPORT HIBERNATION KASAN "
    "DRM_RADEON DRM_NOUVEAU DRM_I915 DRM_XE".split()
)
# Use loadable server drivers and keep DRM separable. A built-in GPU driver cannot be removed from
# the base package.
# https://docs.kernel.org/kbuild/modules.html#module-installation
# https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdgpu/Kconfig#L3-L37
HOST_MODULES: Final[list[str]] = """
SCSI_AACRAID SCSI_QLA_FC SCSI_LPFC NFSD CEPH_FS BLK_DEV_RBD CHELSIO_T4 QEDE SFC
INFINIBAND INFINIBAND_USER_ACCESS INFINIBAND_USER_MAD INFINIBAND_IPOIB
MLX5_INFINIBAND INFINIBAND_BNXT_RE INFINIBAND_EFA NVME_RDMA
DRM DRM_AMDGPU
""".split()


# Check hidden architecture capabilities after dependency resolution. Requesting a hidden
# symbol directly would not prove the platform selected it.
# https://docs.kernel.org/kbuild/kconfig-language.html#menu-attributes
EXTRA: Final[dict[str, list[str]]] = {
    # The crypto library selects these arch backends internally. Validate the
    # generated configuration instead of setting hidden symbols in a fragment.
    # Check the target itself as well as the individual paravirtual and crypto options.
    # https://github.com/torvalds/linux/blob/v7.4/arch/x86/Kconfig#L23-L27
    # https://github.com/torvalds/linux/blob/v7.4/arch/arm64/Kconfig#L2-L7
    "x86_64": [
        "X86_64",
        "KVM_GUEST",
        "SERIAL_8250_CONSOLE",
        "PARAVIRT_SPINLOCKS",
        "PARAVIRT_CLOCK",
        "CRYPTO_AES_NI_INTEL",
    ],
    "aarch64": [
        "ARM64",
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


# Use the checkout's fragments for both KCONFIG_ALLCONFIG and the independent signing check.
# Select host drivers by package format and keep distribution policy last.
# https://docs.kernel.org/kbuild/kconfig.html#environment-variables
# https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.resolve
# Each job has a fixed checkout and only six immutable profiles. Read each one once
# even when multiple test cases exercise different outcomes of the same request.
# https://docs.python.org/3.11/library/functools.html#functools.cache
@cache
def config_inputs(arch: Arch, fmt: PackageFormat) -> str:
    config: Path = ROOT / "config"
    # Keep the order of fragments explicit. Server drivers precede the x86 additions and
    # each format's final policy. Alpine omits the server layer on both architectures.
    # https://docs.kernel.org/kbuild/kconfig.html#environment-variables
    parts = ["common/guest", "common/network", "common/netfilter", f"arch/{arch}"]
    if fmt == "apk":
        if arch == "x86_64":
            parts.append("alpine/x86_64")
        parts.append("alpine/common")
    else:
        parts.append("server/common")
        if arch == "x86_64":
            parts.append("server/x86_64")
        parts.append(f"server/{fmt}")
    return "\n".join((config / f"{name}.config").read_text() for name in parts)


# Reassignment is a Kconfig warning. Our input layers must be disjoint, and a
# resolved .config must describe one value per symbol even if both values agree.
# https://github.com/torvalds/linux/blob/v7.4/scripts/kconfig/confdata.c#L538-L547
# Kconfig writes disabled symbols as comments. Accept both spellings used by merge_config.sh
# and keep strings and numeric settings intact.
# https://github.com/torvalds/linux/blob/v7.4/scripts/kconfig/merge_config.sh#L296-L325
# https://github.com/torvalds/linux/blob/v7.4/scripts/kconfig/merge_config.sh#L350-L360
def config_values(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        match = re.fullmatch(r"(?:CONFIG_(\w+)=(.*)|# CONFIG_(\w+) is not set)", line)
        if not match:
            if line.startswith("CONFIG_"):
                raise ValueError(f"Malformed kernel assignment: {line}")
            continue
        key = match[1] or match[3]
        if key in values:
            raise ValueError(f"Duplicate kernel assignment: CONFIG_{key}")
        values[key] = "n" if match[3] else match[2]
    return values


# Separate the required tristates and values from the comparison itself. Following
# Martin Fowler, keep each policy readable without tracing the error reporting code.
# https://martinfowler.com/bliki/FunctionLength.html
# https://docs.kernel.org/kbuild/kconfig-language.html#menu-attributes
def required_values(arch: Arch, fmt: PackageFormat) -> dict[str, str]:
    required: dict[str, str] = dict.fromkeys(BUILTIN, "y")
    required.update(
        TCP_CONG_BBR="y",
        DEFAULT_BBR="y",
        DEFAULT_TCP_CONG='"bbr"',
        DEFAULT_NET_SCH='"fq"',
        NR_CPUS="8" if fmt == "apk" else "64",
        # Check the timer frequency Kconfig resolved from the requested HZ_250 choice.
        # https://github.com/torvalds/linux/blob/v7.4/kernel/Kconfig.hz#L51-L56
        HZ="250",
        # The boot test loads these from the installed module tree.
        TLS="m",
        NET_SCH_PIE="m",
        NET_SCH_FQ_PIE="m",
    )
    # Alpine trades LTO, file-based kexec and optional drivers for size. Server profiles require
    # signed modules and a file-based crash kernel.
    # https://github.com/torvalds/linux/blob/v7.4/kernel/module/Kconfig#L346-L398
    # https://docs.kernel.org/admin-guide/module-signing.html#configuring-module-signing
    # https://docs.kernel.org/admin-guide/kdump/kdump.html#build-the-system-and-dump-capture-kernels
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
            # Regular builds advertise THP for mappings that opt in with MADV_HUGEPAGE.
            # https://github.com/torvalds/linux/blob/v7.4/mm/Kconfig#L861-L874
            TRANSPARENT_HUGEPAGE_MADVISE="y",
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
    required.update(dict.fromkeys(EXTRA[arch] + EXTRA[fmt], "y"))
    return required


# Check the original requests and the independent runtime requirements together.
# https://docs.kernel.org/kbuild/kconfig.html#environment-variables
def feature_problems(cfg: Mapping[str, str], arch: Arch, fmt: PackageFormat) -> list[str]:
    requested = config_values(config_inputs(arch, fmt))
    required = required_values(arch, fmt)
    # KCONFIG_ALLCONFIG still obeys dependencies. Fail this build if an explicit choice
    # was lost, including m becoming y. Compare pairs so a fragment cannot override the
    # independent boot requirements. A missing disabled option is harmless.
    # https://docs.kernel.org/kbuild/kconfig.html#environment-variables
    # https://github.com/torvalds/linux/blob/v7.4/scripts/kconfig/merge_config.sh#L317-L360
    problems: list[str] = [
        f"{key} expected {value}, got {cfg.get(key, 'n')}"
        for key, value in sorted(requested.items() | required.items())
        if cfg.get(key, "n") != value
    ]
    # Test negative requirements as well as selected features. A new reverse dependency must not
    # reintroduce GPU modules into the Alpine builds.
    # https://docs.kernel.org/kbuild/kconfig-language.html#menu-attributes
    # https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdgpu/Kconfig#L3-L37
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
    return problems
