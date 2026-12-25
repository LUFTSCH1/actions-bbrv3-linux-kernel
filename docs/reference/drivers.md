# 内核模块与驱动取舍

换内核前，先确认**系统盘控制器、根文件系统和管理网卡**。即使同为 KVM，服务商也可能提供不同的虚拟网卡或直通设备。关键驱动缺失、依赖项目未提供的外部模块或无法从控制台回退时，保留发行版内核。

## 选择安装包

| 使用场景 | 适用范围 |
| --- | --- |
| 小内存 Alpine KVM | [APK](../install/apk.md)，最多 8 个逻辑 CPU。保留 VirtIO、容器和网络转发功能，压缩模块，精简物理网卡驱动，省去硬件 RAID、RDMA 和显卡计算栈 |
| Debian、Ubuntu、Fedora、Rocky Linux 的 KVM 或无头独服 | [DEB](../install/apt.md) 和 [RPM](../install/dnf.md)，最多 64 个逻辑 CPU。额外覆盖常见服务器网卡、存储控制器、NUMA 和崩溃转储 |
| GPU 计算节点 | DEB 或 RPM 另装 [NVIDIA](../install/nvidia.md) 或 [AMD](../install/amdgpu.md) 模块。虚拟机需要设备透传，实卡还需匹配的固件与用户态运行库 |

**内置**对应 `CONFIG_…=y`，启动时即可使用。**模块**对应 `=m`，文件随基础包安装，由系统按需加载。**选装**需安装同一内核版本的额外包。**—** 表示该配置不提供。

`lsmod` 只显示已加载的模块。[内置驱动](https://docs.kernel.org/kbuild/kbuild.html#modules-builtin)不出现在其中。未加载的模块也占用磁盘，模块目录大小不能直接换算为运行时内存。

## 启动与存储

本地系统盘的常用驱动和文件系统内置，减少对早期用户空间的依赖。若根盘还经过加密、阵列或多路径，必须逐层核对。

| 设备或功能 | DEB / RPM | APK |
| --- | --- | --- |
| UEFI、ACPI、串口、通用帧缓冲控制台 | 内置 | 内置 |
| PCIe 热插拔、SR-IOV、VirtIO IOMMU、VMGenID、内存热插拔 | 内置 | 内置 |
| VirtIO PCI、MMIO、块设备、SCSI、网卡、控制台、气球、随机数设备 | 内置 | 内置 |
| VirtIO 内存热插拔设备、持久内存、vsock、virtiofs、9p | 模块 | 模块 |
| AHCI、ATA PIIX、本地 NVMe、SCSI 磁盘、设备映射器核心 | 内置 | 内置 |
| ext4、XFS v5、VFAT、tmpfs | 内置 | 内置 |
| Btrfs、[旧版 XFS v4](kernel.md#独立服务器) | 内置 | — |
| OverlayFS、FUSE、ISO 9660、NFS 客户端、loop、NBD | 模块 | 模块 |
| dm-crypt、dm-verity、dm-integrity、精简置备 | 模块 | 模块 |
| MD RAID 0、1、4、5、6、10，dm-raid、dm-multipath | 模块 | — |
| `mpt3sas`、`mpi3mr`、`megaraid_sas`、`hpsa`、`aacraid` | 模块 | — |
| 光纤通道 `qla2xxx`、`lpfc`，iSCSI 客户端、NVMe/TCP、NVMe/RDMA | 模块 | — |
| SquashFS、CIFS、[CephFS](https://docs.ceph.com/en/latest/cephfs/mount-using-kernel-driver/)、RBD、NFS 服务端 | 模块 | — |
| USB 键盘 | 模块 | 模块 |
| USB 大容量存储、UAS | 模块 | — |

例如，三种包都能直接识别 VirtIO 磁盘上的普通 ext4 根分区。若根盘接在 MegaRAID 控制器上，需选 DEB 或 RPM，并确认 `megaraid_sas` 及其依赖已进入 [initramfs](https://docs.kernel.org/filesystems/ramfs-rootfs-initramfs.html)。USB 和网络存储模块用于系统启动后访问数据，不支持用作根盘。

## 网卡与网络功能

| 设备或功能 | DEB / RPM | APK |
| --- | --- | --- |
| `virtio_net`、`e1000`、TUN/TAP | 内置 | 内置 |
| `e1000e`、`igb`、`igc`、`ixgbe`、`r8169`、`8139cp`、`8139too` | 模块 | 模块 |
| Intel 虚拟功能 `igbvf`、`ixgbevf`、`iavf`，云网卡 `ena`、`gve`、`vmxnet3` | 模块 | 模块 |
| `i40e`、`ice`、`tg3`、`bnx2`、`bnx2x`、`bnxt_en`、`mlx4_en`、`mlx5_core`、`cxgb4`、`qede`、`sfc` | 模块 | — |
| RDMA verbs、IPoIB、`mlx5_ib`、`bnxt_re`、AWS EFA | 模块 | — |
| IPv4/IPv6、双栈组播、策略路由、MPTCP、BBR v3、CUBIC、fq、fq_codel | 内置 | 内置 |
| nftables 核心、连接跟踪、NAT、TPROXY、flowtable、eBPF JIT、内核 BTF、AF_XDP | 内置 | 内置 |
| iptables 兼容与传统后端、ipset、IPVS、CAKE、HTB、netem | 模块 | 模块 |
| veth、VLAN、网桥、bonding、VRF、VXLAN、Geneve、Open vSwitch | 模块 | 模块 |
| WireGuard、OpenVPN DCO、IPsec ESP、内核 TLS、MACsec、SCTP | 模块 | 模块 |

先用 `ethtool -i 网卡名` 查驱动。例如 Intel SR-IOV 虚拟功能使用 `iavf` 时可用 APK，物理功能使用 `i40e` 时需 DEB 或 RPM。常规包的 `mlx5_core` 支持 TLS 和 IPsec 卸载，实际能力取决于网卡和固件。RDMA 用户态应用通常还需 [rdma-core](https://github.com/linux-rdma/rdma-core)。

## 内存、管理与计算

| 功能 | DEB / RPM | APK |
| --- | --- | --- |
| [多代 LRU](https://docs.kernel.org/admin-guide/mm/multigen_lru.html)、swap、cgroup v2、命名空间、seccomp、Landlock、perf、动态 ftrace | 内置 | 内置 |
| zram、pvpanic 的 PCI 和 MMIO 驱动 | 模块 | 模块 |
| NUMA、HugeTLB、按需透明大页、zswap（默认关闭）、[调度器利用率约束](https://docs.kernel.org/scheduler/sched-util-clamp.html) | 内置 | — |
| DMI 表的 sysfs 接口、[进程检查点](kernel.md#docker-与-podman)、[kdump](kernel.md#崩溃转储) | 内置 | — |
| IPMI、软件看门狗、EDAC，部分 x86 服务器的 uncore、RAPL、C-state 计数器 | 模块 | — |
| AppArmor 与 SELinux | DEB 内置 AppArmor，RPM 内置 SELinux 和连接跟踪安全标记 | — |
| NVIDIA 计算模块、AMDGPU 与 KFD、共享的 `drm.ko` | 选装 | — |

x86_64 保留 KVM 半虚拟化、AES-NI 和串口控制台。aarch64 使用 4 KiB 页，保留 PL011、SMMUv3 和 ARM 加密扩展支持。实际加速能力取决于 CPU 及虚拟机暴露的指令集。

GPU 模块不随普通安装下载。KFD 编入 `amdgpu.ko`。仅安装 NVIDIA 也会拉取共享的 `drm.ko`，无需安装 AMDGPU。常规包支持加载 XZ 和 Zstd 压缩的固件，驱动所需的固件由发行版提供。

## 哪些机器应保留发行版内核

- 用作 KVM 宿主机，依赖 VFIO、vhost、Xen 或 Hyper-V 专用设备，或需要 32 位兼容层。
- 需要桌面显卡栈、无线网卡、蓝牙、音频、摄像头、USB 网卡、休眠或挂起。
- 依赖 Secure Boot、厂商 kABI、DKMS、ZFS 或其他未随项目提供的[外部模块](https://docs.kernel.org/process/stable-api-nonsense.html)。仓库签名与模块签名不能替代 UEFI 签名。
- 使用受服务商管理的引导链，或运行在共享宿主机内核的容器内。

## 如何核对自己的机器

**安装前**，用 `lspci -nnk`、`lsblk -f`、`findmnt /` 和 `ethtool -i 网卡名` 查明设备与驱动。上表列出常见选择。当前版本的最终配置和模块清单可从软件源的 [`source/`](https://luftsch1.github.io/linux-kernel-bbrv3-server/source/) 单独下载。指定版本请查看对应 Release 的 [`source.tar`](licensing.md#取得对应源码)，例如 `source/deb-x86_64-kernel.config` 和 `source/deb-x86_64-modules.txt`。

清单以制表符分隔归属和相对路径。`builtin` 来自 Kbuild 的 `modules.builtin`，`image` 是基础包内的模块，`drm`、`nvidia`、`amdgpu` 分别对应三个选装包。编译进内核的其他功能以最终配置为准。

项目不提供[外部模块构建目录](https://docs.kernel.org/kbuild/modules.html#how-to-build-external-modules)。首次安装要求 [`dkms status`](https://manpages.debian.org/trixie/dkms/dkms.8.en.html#ACTIONS) 没有输出，且 `/var/lib/dkms` 中没有 `dkms.conf`。仅安装 DKMS 工具且没有登记模块时，可以继续。

- `DKMS detected` 表示发现登记记录。即使模块尚未加载或只为原厂内核编译，也要先确认其用途。仍需这些模块时保留发行版内核。[处理 APT 首次安装中断](../install/recovery.md#首次安装时提示-dkms-detected)
- `Cannot inspect DKMS` 表示查询失败。检查 `dkms status` 的报错和 `/var/lib/dkms` 的访问权限。

**安装后、重启前**，读取目标内核的 ABI。`uname -r` 此时仍指向正在运行的内核。以下示例核对磁盘、网卡和加密支持。

```sh
if test -r /usr/share/kernel/kvmnet/kernel.release; then
    abi=$(cat /usr/share/kernel/kvmnet/kernel.release) &&
    cfg=/boot/config-kvmnet
else
    abi=$(cat /usr/lib/kvmnet/abi) &&
    cfg=/boot/config-$abi
fi &&
test -n "$abi" &&
grep -E '^CONFIG_(VIRTIO_BLK|SCSI_VIRTIO|VIRTIO_NET|EXT4_FS|DM_CRYPT|MEGARAID_SAS)=' "$cfg"
```

对模块使用 [kmod](https://man7.org/linux/man-pages/man8/modprobe.8.html) 核对文件和依赖。以下命令只查询，不加载。Alpine 的 BusyBox 工具可能不支持版本参数，请使用 `kmod` 提供的命令。

```sh
test -n "${abi:-}" &&
modinfo -k "$abi" -F filename dm_crypt &&
modprobe -S "$abi" --show-depends dm_crypt
```

**最后检查 initramfs**。根盘需要的模块、固件和解锁工具应包含在内。内置驱动无需再找对应的 `.ko` 文件。

| 安装包 | 列出启动镜像中的文件 |
| --- | --- |
| DEB | `lsinitramfs "/boot/initrd.img-$abi"` |
| RPM | `lsinitrd "/boot/initramfs-$abi.img"` |
| APK，默认 gzip 压缩 | `gzip -dc /boot/initramfs-kvmnet \| cpio -it` |

Alpine 若更改过 `mkinitfs` 压缩方式，请使用相应的解压命令。缺少启动必需项时，重启前[恢复原厂默认启动项](../install/recovery.md)。

[配置依据与实测范围](kernel.md) · [恢复与卸载](../install/recovery.md) · [首页](../../README.md)
