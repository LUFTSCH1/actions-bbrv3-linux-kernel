"""Validate the same Kconfig and guest evidence before packaging and signing."""

import re
from collections.abc import Collection, Mapping
from functools import cache
from pathlib import Path
from typing import Final

from ci.llvm import matches_revision
from ci.llvm import validate as validate_llvm
from ci.models import BBR, LLVM, Arch, BuildResult, PackageFormat, Toolchain
from ci.naming import PROJECT_NAME, build_user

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


# Use the checkout's fragments for both KCONFIG_ALLCONFIG and the independent signing check.
# Select host drivers by package format and keep distribution policy last.
# https://docs.kernel.org/kbuild/kconfig.html#environment-variables
# https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.resolve
# Each job has a fixed checkout and only six immutable profiles. Read each one once
# even when multiple test cases exercise different outcomes of the same request.
# https://docs.python.org/3.11/library/functools.html#functools.cache
@cache
def config_inputs(arch: Arch, fmt: PackageFormat) -> str:
    config: Path = Path(__file__).resolve().parents[1] / "config"
    parts: list[str] = ["guest", "network", "netfilter", arch]
    if fmt != "apk":
        parts.append("host")
    if arch == "x86_64":
        parts.append("apk-x86_64" if fmt == "apk" else "host-x86_64")
    parts.append(fmt)
    return "\n".join((config / f"{name}.config").read_text() for name in parts)


# Kconfig writes disabled symbols as comments. Accept both spellings used by merge_config.sh
# and keep strings and numeric settings intact.
# https://github.com/torvalds/linux/blob/v7.4/scripts/kconfig/merge_config.sh#L296-L325
# https://github.com/torvalds/linux/blob/v7.4/scripts/kconfig/merge_config.sh#L350-L360
def config_values(text: str) -> dict[str, str]:
    entries: list[tuple[str, str, str]] = re.findall(
        r"^(?:CONFIG_(\w+)=(.*)|# CONFIG_(\w+) is not set)$", text, re.MULTILINE
    )
    return {key or disabled: "n" if disabled else value for key, value, disabled in entries}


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
    requested: dict[str, str] = config_values(config_inputs(arch, fmt))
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
    # Check hidden architecture capabilities after dependency resolution. Requesting a hidden
    # symbol directly would not prove the platform selected it.
    # https://docs.kernel.org/kbuild/kconfig-language.html#menu-attributes
    extra: dict[str, list[str]] = {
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
    required.update(dict.fromkeys(extra[arch] + extra[fmt], "y"))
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
