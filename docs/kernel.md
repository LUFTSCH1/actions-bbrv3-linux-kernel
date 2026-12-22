# 内核配置与验证

每个架构分别构建 DEB、RPM 和 APK。[Kconfig](https://docs.kernel.org/kbuild/kconfig.html) 通过 `KCONFIG_ALLCONFIG` 和 `make alldefconfig` 合成配置。未知选项和被依赖关系改写的值会出现在日志中。构建程序根据最终 `.config` 判断关键能力是否齐全。

| 范围 | 两种架构、三种包共有 | DEB 与 RPM 另含 |
| --- | --- | --- |
| 启动与管理 | UEFI、ACPI、串口、USB 键盘、PCIe 热插拔、IOMMU、VirtIO PCI 与 MMIO、vsock、VMGenID、气球和内存热插拔 | IPMI、看门狗、DMI、EDAC、kdump |
| 存储 | virtio-blk、virtio-scsi、AHCI、NVMe、ext4、XFS、VFAT、overlay、FUSE、virtiofs、9p、NFS、NBD、dm-crypt | Btrfs、SquashFS、CIFS、MD RAID、硬件 RAID、设备多路径、NVMe/TCP、iSCSI 客户端 |
| 网络 | 双栈组播、策略路由、VRF、MPTCP、SCTP、BBR v3、CUBIC、fq、fq_codel、CAKE、TUN、WireGuard、OpenVPN DCO、IPsec、VLAN、bonding、桥接、Open vSwitch | 更多物理网卡、部分设备的 TLS 与 IPsec 卸载 |
| 转发与观测 | nftables、两种 iptables 后端、ipset、IPVS、NAT、TPROXY、flowtable、tc、eBPF、BTF、XDP、perf、动态 ftrace | RPM 含 SELinux 安全标记 |
| 内存与隔离 | [多代 LRU](https://docs.kernel.org/admin-guide/mm/multigen_lru.html)、swap、zram、cgroup v2、命名空间、seccomp、Landlock | NUMA、大页、可选 zswap、[调度器利用率约束](https://docs.kernel.org/scheduler/sched-util-clamp.html)、进程检查点、AppArmor（DEB）或 SELinux（RPM） |

[通用配置](../config/guest.config) · [网络](../config/network.config) · [防火墙与负载均衡](../config/netfilter.config) · [x86_64](../config/x86_64.config) · [aarch64](../config/aarch64.config) · [常规配置](../config/host.config) · [小内存配置](../config/apk.config) · [构建检查](../ci/validation.py)

## 裁剪依据

- 启动路径参照 Linux [KVM 客户机配置](https://github.com/torvalds/linux/blob/master/kernel/configs/kvm_guest.config)、[systemd 要求](https://github.com/systemd/systemd/blob/main/README)和 Alpine 的 [amd64](https://github.com/alpinelinux/aports/blob/master/main/linux-lts/virt.x86_64.config)、[arm64](https://github.com/alpinelinux/aports/blob/master/main/linux-lts/virt.aarch64.config) 配置。本地磁盘启动必需的 VirtIO 驱动内置，共享文件系统和大部分物理网卡按需加载。
- 对照 [Actions-bbr-v3 的两份 Linux 7.3.9 配置](https://github.com/byJoey/Actions-bbr-v3/tree/5aedac107dd4e994f134f9fde0780813a80f620e)时，一并检查其[构建时调整](https://github.com/byJoey/Actions-bbr-v3/blob/5aedac107dd4e994f134f9fde0780813a80f620e/scripts/prepare-kernel-config.sh)。保留传统 iptables 与多种队列，另保留 BTF 和 IPsec。沿用 Google BBR v3 的控制参数，不采用 Max 变体。该对照版本只用于说明选型，构建不依赖它。
- 提供 [VMGenID](https://www.qemu.org/docs/master/specs/vmgenid.html) 的宿主机能在克隆和快照恢复时通知内核更新随机数状态，因此驱动内置。[pvpanic](https://www.qemu.org/docs/master/specs/pvpanic.html) 供管理程序接收来宾崩溃通知。VirtIO PMEM 按需加载，DAX 内置以保留启动所需的设备映射器。
- 两种架构使用 250 Hz、[空闲时停止调度时钟](https://docs.kernel.org/timers/no_hz.html)和[延迟抢占](https://github.com/torvalds/linux/blob/master/kernel/Kconfig.preempt)。保留 [x86](https://docs.kernel.org/virt/kvm/x86/msr.html) 和 [arm64](https://docs.kernel.org/virt/kvm/arm/pvtime.html) 的被抢占时间记账，数据取决于宿主机。未统一调大 TCP 缓冲区、连接跟踪表或中断队列。
- x86 保留半虚拟化自旋锁。裸机使用原生路径。KVM 提供[独占物理 CPU 提示](https://docs.kernel.org/virt/kvm/x86/cpuid.html)或只有一个可能的 CPU 时，[内核自行关闭 PV 自旋锁](https://github.com/torvalds/linux/blob/v7.4/arch/x86/kernel/kvm.c)。无需给所有机器追加 `nopvspin`。独占套餐名称不能证明宿主机提供了该提示。
- [Steal Governor](https://docs.kernel.org/driver-api/steal-governor.html) 可在物理 CPU 争用时把负载集中到部分 vCPU。内核提供模块，安装程序不主动加载。该策略适合能协调同一宿主机上多台客户机的运营者，单台 VPS 启用可能损失并行度。
- DEB 和 RPM 在剥离调试信息后使用本轮构建的 [ECDSA P-384 密钥](https://docs.kernel.org/admin-guide/module-signing.html)与 SHA-384 签署模块。APK 关闭内核模块签名，按 Alpine 的惯例用 gzip 压缩模块。三类包与仓库均按[发布签名方案](signing.md)验证。

### 崩溃转储

DEB 和 RPM 支持 [kdump](https://docs.kernel.org/admin-guide/kdump/kdump.html) 和 `/proc/vmcore`。加载转储内核时使用 [`kexec_file_load`](https://man7.org/linux/man-pages/man8/kexec.8.html)，保留镜像签名验证能力，关闭旧的 `kexec_load` 接口。只支持旧接口的工具无法加载转储内核。APK 不含这项功能。

安装程序沿用已有的 `crashkernel=` 参数。升级前检查 `/proc/cmdline`，原先未生效的预留可能减少系统可用内存。启动后查看 [`/sys/kernel/kexec/`](https://github.com/torvalds/linux/blob/master/Documentation/ABI/testing/sysfs-kernel-kexec-kdump) 下的 `crash_size` 和 `crash_loaded`。前者是预留字节数，后者为 1 时表示转储内核已加载。预留为 0 时，先核对实际内存是否落在指定范围内。转储服务和保存位置由发行版管理。

## 编译器与内存

每次确定需要构建后，[解析器](../ci/llvm.py)选择 [LLVM 最新正式版](https://github.com/llvm/llvm-project/releases/latest)。六个任务使用同一版本的 [Clang、LLD 与 LLVM 工具](https://docs.kernel.org/kbuild/llvm.html)，包括相同的 APT 软件包修订号。LLVM 单独更新不会触发内核构建。

CPU 指令集基线不随构建机变化。ARM64 采用 4 KiB 页。内核保留 BTF 供 CO-RE 探针使用，模块剥离调试符号。

| 配置 | 全局优化 | 逻辑 CPU 上限 | 启动测试内存 |
| --- | --- | ---: | ---: |
| DEB、RPM | `-O2` 和 ThinLTO | 64 | 512 MiB |
| APK | `-Os`，关闭 LTO | 8 | 192 MiB |

[Linux 6.19 的对比测试](https://www.phoronix.com/review/linux-kernel-llvm-clang-lto/3)中，Clang 配合 Full LTO 在 Sockperf 吞吐和延迟上领先。该测试使用高端 x86 工作站，无法据此确定小型 KVM 上的收益。常规配置采用 [ThinLTO](https://clang.llvm.org/docs/ThinLTO.html) 做跨编译单元优化，降低完整 LTO 对构建机内存的要求。Alpine 优先控制代码体积，避免额外的跨文件内联。

常规配置保留 64 个逻辑 CPU 的上限，方便 64 位平台在[操作 CPU 掩码](https://github.com/torvalds/linux/blob/master/include/linux/cpumask.h)时使用单个机器字。逻辑 CPU 数量超过上限的机器请使用发行版内核。

常规配置支持 NUMA，关闭自动页迁移，默认仅对主动请求的匿名内存区域启用[透明大页](https://docs.kernel.org/admin-guide/mm/transhuge.html)。不预留 HugeTLB 池。APK 关闭 NUMA 和透明大页，避免小内存环境中的大页分配与整理。

### 网络与加密

| 配置 | 逐文件优化 |
| --- | --- |
| amd64 DEB、RPM | 仅将 VirtIO 网卡、flowtable IP 转发和当前 BBR 实现从 `-O2` 提到 `-O3` |
| arm64 DEB、RPM | 保留全局 `-O2` |
| 两种架构的 APK | 将上述路径以及收包、GRO、TCP、fq、kTLS、WireGuard、AES-GCM 和 ChaCha20-Poly1305 的部分 C 文件从 `-Os` 提到 `-O2` |

[优化列表](../ci/validation.py)仅覆盖 C 文件。[构建程序](../ci/build.py)在临时树中追加 [Kbuild 逐文件选项](https://docs.kernel.org/kbuild/makefiles.html#compilation-flags)，保留原有汇编、架构选项和安全缓解措施，复核 `.cmd` 记录的编译命令。BBR 文件由本次补丁确定。上游移走可选目标时，构建日志会提示跳过该项，其余代码仍按全局设置编译。单独重放 `bbr.patch` 不含这些优化。

- 保持通用 CPU 基线。[QEMU CPU 模型](https://www.qemu.org/docs/master/system/i386/cpu.html)可能隐藏宿主指令。x86 允许 AES-NI，arm64 允许 AES 和 PMULL。内核依实际特性选择实现，保留无加密扩展时的通用路径。`/proc/crypto` 显示注册的驱动，不能证明某个进程用了该驱动。
- [kTLS](https://docs.kernel.org/networking/tls.html) 需要应用在握手后主动启用。若要让网卡处理记录，还须支持对应的[设备卸载](https://docs.kernel.org/networking/tls-offload.html)。用户态 TLS、代理和 QUIC 使用各自的密码库，内核优化不会自动加速它们。WireGuard 使用 ChaCha20-Poly1305。
- [CachyOS](https://github.com/CachyOS/linux-cachyos/blob/master/linux-cachyos/PKGBUILD) 提供全局 `-O3`、高时钟频率、调度器补丁和按 CPU 型号编译等选项。这里保留常规包的 ThinLTO 和逐文件优化。更换调度器需要先在目标 CPU 和共享 vCPU 上做[实机对照](benchmark.md)。启用 [AutoFDO](https://docs.kernel.org/dev-tools/autofdo.html) 和 [Propeller](https://docs.kernel.org/dev-tools/propeller.html) 前需要有代表性的负载样本。

### 如何比较结果

发布清单的 `llvm.ubuntu`、`llvm.version` 和 `llvm.package` 分别记录本轮构建使用的 Ubuntu 版本、LLVM 上游版本和 APT 完整版本。`builds[]` 记录各组构建数据。

- `toolchain` 中的版本、全局优化和 LTO 模式取自最终 Kconfig。`network_cflags` 列出逐文件覆盖项。
- `sections_bytes` 记录 `vmlinux` 的主要 ELF 节。`image_bytes` 是启动镜像大小，`payload_bytes` 是打包前的文件总量。这些值不能直接换算成运行时内存。
- 两种架构的 Alpine `network_text_bytes` 对比同一份源码和配置下各优化目标的 `.text` 与 `.text.*` 节，`delta` 是 `-O2` 总字节数减去 `-Os` 总字节数。ThinLTO 此时生成的是 LLVM 位码，常规包只比较最终镜像。
- `boot_memory_kib` 取自双 vCPU 来宾完成网络检查后的 `/proc/meminfo`，包含可用内存、Slab、内核栈、页表和每 CPU 分配量。amd64 的 `qemu64_memory_kib` 另记单 vCPU 兼容性测试。测试用 initramfs 仍驻留在内存中，加入 `runc` 等工具会改变基线。比较时保持测试镜像、架构、配置、来宾内存和采样时机一致。

## Docker 与 Podman

三种包都保留 [Moby 要求的内核功能](https://github.com/moby/moby/blob/master/contrib/check-config.sh)、[OverlayFS](https://docs.kernel.org/filesystems/overlayfs.html)、FUSE、用户命名空间、seccomp、veth、桥接和双栈 NAT。运行容器时注意以下条件。

- [cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html) 由发行版挂载。检查 `/sys/fs/cgroup/cgroup.controllers` 中的 `cpu cpuset io memory pids`。子组提供 `io.max`、`io.weight` 和 `io.prio.class`。权重能否影响实际吞吐取决于块设备和控制器设置，安装脚本不修改 `io.cost.qos`。
- [Rootless Podman](https://github.com/containers/podman/blob/main/docs/tutorials/rootless_tutorial.md) 需要 `/etc/subuid` 和 `/etc/subgid` 中的 ID 映射。使用 `pasta` 时检查用户是否能访问 [`/dev/net/tun`](https://docs.kernel.org/networking/tuntap.html)。资源限额需要 cgroup 委派。保留发行版的 AppArmor 或 SELinux 策略，检查服务日志中的拒绝记录。
- [发布容器端口](https://docs.docker.com/engine/network/packet-filtering-firewalls/)会改变防火墙规则。先绑定回环地址做连通性测试，再按业务需要放行外部访问。不要清空现有 nftables 规则。
- DEB 与 RPM 启用 [CRIU 的检查点与恢复支持](https://criu.org/Linux_kernel)。使用 [Podman 检查点](https://docs.podman.io/en/latest/markdown/podman-container-checkpoint.1.html) 前需安装 CRIU，在目标机运行 `criu check`。APK 不包含检查点支持。192 MiB 是内核启动与最小 OCI 测试的内存预算，完整容器服务需单独评估。

## 独立服务器

DEB 和 RPM 适用于能自行引导内核、使用本地系统盘的无头机器。三种包都包含 Intel igb、igc、ixgbe、常见 Intel VF 和 Realtek r8169。以下模块仅随 DEB 和 RPM 提供。

| 用途 | 驱动与限制 |
| --- | --- |
| 以太网 | i40e、ice、tg3、bnx2、bnx2x、bnxt、mlx4、mlx5、cxgb4、qede、sfc |
| RDMA | ConnectX 的 mlx5_ib、Broadcom bnxt_re、AWS EFA、用户态 verbs、IPoIB 和 NVMe/RDMA。需要相应的固件、[rdma-core](https://github.com/linux-rdma/rdma-core) 与网络配置 |
| 存储 | mpt3sas、mpi3mr、megaraid_sas、hpsa、aacraid、光纤通道 qla2xxx 和 lpfc、[CephFS](https://docs.ceph.com/en/latest/cephfs/mount-using-kernel-driver/)、RBD 和 NFS 服务端。安装不会导出文件系统或启动服务 |
| x86_64 监控 | uncore、RAPL、C-state 计数器及部分 Intel 和 AMD 内存控制器的 EDAC 驱动 |

常规包允许挂载旧版 XFS。用 `xfs_info 挂载点` 检查格式，`crc=0` 表示 v4。上游已[弃用 v4](https://github.com/torvalds/linux/blob/v7.4/fs/xfs/Kconfig)，请备份并验证数据，重建为 v5 后恢复。不要依赖后续内核继续支持旧格式。

DEB 和 RPM 可以加载原始、XZ 或 Zstd 压缩的固件。[AMD](amdgpu.md) 和 [NVIDIA](nvidia.md) 计算模块单独安装，均不计入普通安装的 `payload_bytes`。签名清单中 `builds[].amdgpu.payload_bytes` 包含共享的 `drm.ko`，其中 `shared_drm_bytes` 是该文件的大小。仅装 NVIDIA 时，将 `nvidia.payload_bytes` 加上 `amdgpu.shared_drm_bytes`。同时安装时共享模块只算一次。

1. 安装前用 `lspci -nnk`、`lsblk`、`findmnt /` 和 `ethtool -i 网卡名` 确认系统盘、RAID、管理网卡及其驱动。对照本次发布的 `kernel.config`。模块需要的固件由发行版提供。
2. 首次重启前，用 `modprobe -S 新内核版本 -n -v 驱动名` 核对模块依赖。用 `lsinitramfs` 或 `lsinitrd` 检查启动所需的非内置驱动和固件。检查未通过时按[恢复文档](recovery.md)重新选择原内核。
3. 用带外控制台验证新内核和发行版备用内核均可启动。先检查磁盘、网卡、温度、CPU 调频及 NUMA 拓扑，再做[性能对照](benchmark.md)。虚拟机测试不覆盖真实硬件。

## 适用边界

不包括 KVM 宿主机、Xen 或 Hyper-V 专用设备、32 位兼容层、桌面显卡、无线和多媒体。依赖这些栈的机器请继续使用发行版内核。OpenVZ 和普通容器与宿主机共享内核，无法在内部更换内核。定制云引导、Secure Boot、DKMS、ZFS、未随仓库提供的外部驱动、USB 或网络根盘以及要求发行版 kABI 的负载也不适用。仓库签名不能用作 UEFI 签名。

## 网络检查

```sh
uname -r
cat /proc/sys/net/ipv4/tcp_available_congestion_control
cat /proc/sys/net/ipv4/tcp_congestion_control
cat /proc/sys/net/core/default_qdisc
tc qdisc show
ss -tin
```

默认拥塞控制名称按 Google 源码注册值选择，可能为 `bbr` 或 `bbr3`。发布清单的 `bbr.name`、`bbr.file` 与 `google_tip` 标识实际实现。校验补丁和源包时使用已签名的 `SHA256SUMS`。内置实现不会依赖 `modprobe tcp_bbr`。机器上的 sysctl 文件、应用的套接字选项及网卡已有队列都可能改变实效。遇到多队列网卡先查各子队列，根队列显示 `mq` 很正常。

**只有本机作为 TCP 发送端时，BBR 才直接控制发送速率。** 纯 DNAT 或 SNAT 节点不终止 TCP 连接。用户态 QUIC 也由其自身控制拥塞。转发节点应另测 PPS、软中断、丢包和 conntrack。flowtable 可能跳过后续转发钩子，部署计量探针时要核对统计位置。

## 验证层次

1. 构建程序检查源码中的 BBR v3 版本、注册名称、Kbuild 目标、默认算法与实际内核版本。关键功能缺失即失败。
2. [启动测试](../tests/boot.sh) 在 QEMU TCG 中以 512 MiB 或 192 MiB 引导生成的镜像和小型 initramfs，检查 VirtIO 设备、BTF、TUN、双栈 TCP 和 [kTLS AES-128-GCM 收发](../tests/tcp.c)以及 nftables 转发规则。使用 iproute2 的 `tc` 设置并回读 `eth0` 的根队列，确认 `fq` 生效。采集内存数据后，依次加载 `sch_pie` 和 `sch_fq_pie` 模块，检查[模块签名异常标记](https://docs.kernel.org/admin-guide/tainted-kernels.html)，再切换到 `fq_pie`。结果保存在 `boot.log`。amd64 还要用单 vCPU 的 `qemu64` 模型重跑整套检查，`boot-qemu64.log` 须显示未暴露 AES、AVX 和 AVX2。
3. [来宾程序](../tests/init.sh)验证用户命名空间和子 cgroup 的 I/O 权重读写，使用 `runc` 启动[最小 OCI 容器](../tests/oci.json)，检查 OverlayFS 写时复制、PID 隔离和 seccomp，再通过 veth 和网桥测试跨网络命名空间通信。
4. DEB 和 RPM 各自再用 `max` 模型启动，强制模块验签，加载 AMDGPU 及其依赖，检查 `/dev/kfd` 和拓扑目录。结果写入 `boot-amdgpu.log`。这次启动不参与普通内存采样，也无法验证物理显卡或 ROCm 运算。
5. [仓库测试](../tests/repositories.sh) 在五个发行版的容器内读取签名索引并检查各架构的包。它不会修改容器引导项。
6. 推广前在同类备用 VPS 上完成一次安装、重启、再次升级和手动回退。按[实机对照方法](benchmark.md)与原厂内核、参考项目比较。

QEMU 直接引导不覆盖真实 GRUB、BLS、Extlinux、发行版 initramfs、云厂商网卡、全套用户空间或高并发压力。成功启动无法证明业务在 192 MiB 下始终有足够余量。

## 在现有 Linux 上做轻量测试

在持有完整 Git 仓库的电脑上运行以下命令。需要 Python、Git 和系统 OpenSSH。普通 SSH 用户即可。

```sh
python tests/remote.py
```

按提示输入 `用户@主机` 和端口，首次连接先核对服务器指纹。认证由 OpenSSH 负责。脚本只发送当前提交中的构建与测试文件，不发送工作区修改或 Git 历史。远端使用独立临时目录，正常结束时清理。

检查包括当前内核、可用内存、磁盘、拥塞控制、模拟启动菜单与版本保留策略。具备 Python 3.11 和 Git 时运行单元测试。若有 dpkg-deb，会打包并解开测试样本，检查包依赖与钩子。若有 C 编译器，会在回环地址上测试 TCP 传输。缺少的能力会标为跳过。

该检查不安装软件、不改引导、不重启。它只能验证正在运行的内核。新内核的启动验证仍由发布工作流使用 QEMU TCG 完成，无需嵌套 KVM。

## 设计依据

- [Linux Kconfig](https://docs.kernel.org/kbuild/kconfig.html) 与 [KVM guest 配置](https://github.com/torvalds/linux/blob/master/kernel/configs/kvm_guest.config)
- [systemd 内核要求](https://github.com/systemd/systemd/blob/main/README) 与 [Linux 内核精简指南](https://docs.kernel.org/admin-guide/quickly-build-trimmed-linux.html)
- [Google BBR v3](https://github.com/google/bbr/blob/v3/README.md) 与 [分离的 tcp_bbr3.c 实现](https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c)
- [参考项目 Actions-bbr-v3](https://github.com/byJoey/Actions-bbr-v3) 和 [Netfilter flowtable](https://docs.kernel.org/networking/nf_flowtable.html)
