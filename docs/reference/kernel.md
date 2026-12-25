# 内核配置与验证

每个架构分别构建 DEB、RPM 和 APK。[构建程序](../../ci/kernel/build.py)在独立源码树中运行 `make alldefconfig`，通过 [`KCONFIG_ALLCONFIG`](https://docs.kernel.org/kbuild/kconfig.html#environment-variables) 传入合并后的配置。构建时忽略外层 Make 传入的选项、[外部输出目录](https://docs.kernel.org/kbuild/kbuild.html#kbuild-output)和自定义配置路径。

合并后的配置和最终的 `.config` 各自只允许每个选项出现一次。构建和签名前都核对架构和显式配置，内置与模块严格区分。按 [Linux 合并脚本](https://github.com/torvalds/linux/blob/v7.4/scripts/kconfig/merge_config.sh#L317-L360)的规则，显式关闭的选项在最终配置中可写成 `# CONFIG_… is not set` 或省略。

安装前请先看[内核模块与驱动取舍](drivers.md)，对照系统盘、网卡和应用依赖。下文说明各项配置的选择依据和验证方法。

[通用配置](../../config/common/guest.config) · [网络](../../config/common/network.config) · [防火墙与负载均衡](../../config/common/netfilter.config) · [x86_64](../../config/arch/x86_64.config) · [aarch64](../../config/arch/aarch64.config) · [常规配置](../../config/server/common.config) · [小内存配置](../../config/alpine/common.config) · [配置检查](../../ci/kernel/kconfig.py) · [构建与启动检查](../../ci/kernel/validation.py)

## 裁剪依据

- 启动路径参照 Linux [KVM 客户机配置](https://github.com/torvalds/linux/blob/master/kernel/configs/kvm_guest.config)、[systemd 要求](https://github.com/systemd/systemd/blob/main/README)和 Alpine 的 [amd64](https://github.com/alpinelinux/aports/blob/master/main/linux-lts/virt.x86_64.config)、[arm64](https://github.com/alpinelinux/aports/blob/master/main/linux-lts/virt.aarch64.config) 配置。本地磁盘启动必需的 VirtIO 驱动内置，共享文件系统和大部分物理网卡按需加载。
- 对照 [Actions-bbr-v3 的两份 Linux 7.3.9 配置](https://github.com/byJoey/Actions-bbr-v3/tree/5aedac107dd4e994f134f9fde0780813a80f620e)时，一并检查其[构建时调整](https://github.com/byJoey/Actions-bbr-v3/blob/5aedac107dd4e994f134f9fde0780813a80f620e/scripts/prepare-kernel-config.sh)。保留传统 iptables 与多种队列，另保留 BTF 和 IPsec。沿用 Google BBR v3 的控制参数，不采用 Max 变体。该对照版本只用于说明选型，构建不依赖它。
- 提供 [VMGenID](https://www.qemu.org/docs/master/specs/vmgenid.html) 的宿主机能在克隆和快照恢复时通知内核更新随机数状态，因此驱动内置。[pvpanic](https://www.qemu.org/docs/master/specs/pvpanic.html) 供管理程序接收来宾崩溃通知。VirtIO PMEM 按需加载，DAX 内置以保留启动所需的设备映射器。
- 两种架构使用 250 Hz、[空闲时停止调度时钟](https://docs.kernel.org/timers/no_hz.html)和[延迟抢占](https://github.com/torvalds/linux/blob/master/kernel/Kconfig.preempt)。保留 [x86](https://docs.kernel.org/virt/kvm/x86/msr.html) 和 [arm64](https://docs.kernel.org/virt/kvm/arm/pvtime.html) 的被抢占时间记账，数据取决于宿主机。未统一调大 TCP 缓冲区、连接跟踪表或中断队列。
- x86 保留半虚拟化自旋锁。裸机使用原生路径。KVM 提供[独占物理 CPU 提示](https://docs.kernel.org/virt/kvm/x86/cpuid.html)或只有一个可能的 CPU 时，[内核自行关闭 PV 自旋锁](https://github.com/torvalds/linux/blob/v7.4/arch/x86/kernel/kvm.c)。无需给所有机器追加 `nopvspin`。独占套餐名称不能证明宿主机提供了该提示。
- [Steal Governor](https://docs.kernel.org/driver-api/steal-governor.html) 可在物理 CPU 争用时把负载集中到部分 vCPU。内核提供模块，安装程序不主动加载。该策略适合能协调同一宿主机上多台客户机的运营者，单台 VPS 启用可能损失并行度。

### 崩溃转储

DEB 和 RPM 支持 [kdump](https://docs.kernel.org/admin-guide/kdump/kdump.html) 和 `/proc/vmcore`。加载转储内核时使用 [`kexec_file_load`](https://man7.org/linux/man-pages/man8/kexec.8.html)，保留镜像签名验证能力，关闭旧的 `kexec_load` 接口。只支持旧接口的工具无法加载转储内核。APK 不含这项功能。

安装程序沿用已有的 `crashkernel=` 参数。升级前检查 `/proc/cmdline`，原先未生效的预留可能减少系统可用内存。启动后查看 [`/sys/kernel/kexec/`](https://github.com/torvalds/linux/blob/master/Documentation/ABI/testing/sysfs-kernel-kexec-kdump) 下的 `crash_size` 和 `crash_loaded`。前者是预留字节数，后者为 1 时表示转储内核已加载。预留为 0 时，先核对实际内存是否落在指定范围内。转储服务和保存位置由发行版管理。

## 编译器与内存

每次确定需要构建后，[解析器](../../ci/upstream/llvm.py)选择 [LLVM 最新正式版](https://github.com/llvm/llvm-project/releases/latest)。六个任务使用同一版本的 [Clang、LLD 与 LLVM 工具](https://docs.kernel.org/kbuild/llvm.html)，[统一锁定源码提交和双架构归档摘要或 APT 修订](../maintainers/build.md#llvm-版本与构建中断)。LLVM 单独更新不会触发内核构建。

CPU 指令集基线不随构建机变化。ARM64 采用 4 KiB 页。内核保留 BTF 供 CO-RE 探针使用。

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

[优化列表](../../ci/kernel/validation.py)仅覆盖 C 文件。[构建程序](../../ci/kernel/build.py)在临时树中追加 [Kbuild 逐文件选项](https://docs.kernel.org/kbuild/makefiles.html#compilation-flags)，保留原有汇编、架构选项和安全缓解措施，复核 `.cmd` 记录的编译命令。BBR 文件由本次补丁确定。上游移走可选目标时，构建日志会提示跳过该项，其余代码仍按全局设置编译。单独重放 `bbr.patch` 不含这些优化。

- 保持通用 CPU 基线。[QEMU CPU 模型](https://www.qemu.org/docs/master/system/i386/cpu.html)可能隐藏宿主指令。x86 允许 AES-NI，arm64 允许 AES 和 PMULL。内核依实际特性选择实现，保留无加密扩展时的通用路径。`/proc/crypto` 显示注册的驱动，不能证明某个进程用了该驱动。
- [kTLS](https://docs.kernel.org/networking/tls.html) 需要应用在握手后主动启用。若要让网卡处理记录，还须支持对应的[设备卸载](https://docs.kernel.org/networking/tls-offload.html)。用户态 TLS、代理和 QUIC 使用各自的密码库，内核优化不会自动加速它们。WireGuard 使用 ChaCha20-Poly1305。
- [CachyOS](https://github.com/CachyOS/linux-cachyos/blob/master/linux-cachyos/PKGBUILD) 提供全局 `-O3`、高时钟频率、调度器补丁和按 CPU 型号编译等选项。这里保留常规包的 ThinLTO 和逐文件优化。更换调度器需要先在目标 CPU 和共享 vCPU 上做[实机对照](../maintainers/benchmark.md)。启用 [AutoFDO](https://docs.kernel.org/dev-tools/autofdo.html) 和 [Propeller](https://docs.kernel.org/dev-tools/propeller.html) 前需要有代表性的负载样本。

### 如何比较结果

发布清单的 `llvm.ubuntu`、`llvm.version` 和 `llvm.commit` 分别记录 Ubuntu 版本、LLVM 正式版本和标签对应的源码提交。使用 kernel.org 归档时，`llvm.sha256` 记录两个架构的归档摘要。使用 APT 时，`llvm.package` 记录共同的软件包修订号。`builds[]` 记录各组构建数据。

- `toolchain` 中的版本、全局优化和 LTO 模式取自最终 Kconfig。`network_cflags` 列出逐文件覆盖项。
- `sections_bytes` 记录 `vmlinux` 的 `.text`、`.rodata`、`.data`、`.bss` 和 `.BTF` 五个节的字节数。`image_bytes` 是启动镜像大小，`payload_bytes` 是拆出可选驱动后、打包前的基础文件总量。这些值不能直接换算成运行时内存。
- 两种架构的 Alpine `network_text_bytes` 对比同一份源码和配置下各优化目标的 `.text` 与 `.text.*` 节，`delta` 是 `-O2` 总字节数减去 `-Os` 总字节数。ThinLTO 此时生成的是 LLVM 位码，常规包只比较最终镜像。
- `boot_memory_kib` 取自双 vCPU 来宾完成网络检查后的 `/proc/meminfo`，包含可用内存、Slab、内核栈、页表和每 CPU 分配量。amd64 的 `qemu64_memory_kib` 另记单 vCPU 兼容性测试。测试用 initramfs 仍驻留在内存中，加入 `runc` 等工具会改变基线。比较时保持测试镜像、架构、配置、来宾内存和采样时机一致。

### 构建署名与二进制清理

`cat /proc/version` 可查看[构建署名](https://docs.kernel.org/kbuild/reproducible-builds.html#user-host)、Clang 与 LLD 版本。官方构建署名为 `LUFTSCH1@linux-kernel-bbrv3-server`。`KBUILD_BUILD_USER` 取自 Actions 的 [`GITHUB_REPOSITORY_OWNER`](https://docs.github.com/en/actions/reference/workflows-and-actions/variables#default-environment-variables)，本地未设置时使用 `local-build`。`KBUILD_BUILD_HOST` 使用项目名。NVIDIA 驱动沿用内核署名，RPM 的 `BUILDHOST` 使用同一项目名。三者的构建时间取自发布计划的 `serial`。

- Kbuild 生成 [x86_64 bzImage](https://github.com/torvalds/linux/blob/v7.4/arch/x86/boot/compressed/Makefile#L119-L121) 和 [arm64 Image](https://github.com/torvalds/linux/blob/v7.4/arch/arm64/boot/Makefile#L17-L23) 时移除普通调试信息和 `.comment`。内核保留运行时符号和 BTF。
- Kbuild 按 [`INSTALL_MOD_STRIP`](https://docs.kernel.org/kbuild/kbuild.html#install-mod-strip) 清理暂存目录中的模块，移除调试信息、`.comment` 和链接器使用的 `.llvm_addrsig`，保留符号表、重定位、`.modinfo` 和构建 ID。打包前逐个检查 ELF 节和构建目录残留。
- DEB 和 RPM 使用本轮生成的 ECDSA P-384 密钥和 SHA-384，在清理后[签署模块](https://docs.kernel.org/admin-guide/module-signing.html#signed-modules-and-stripping)。打包前用本轮构建证书逐个验证基础模块、共享 DRM、AMDGPU 和 NVIDIA 模块。任一验签失败即停止。APK 以 gzip 压缩模块，关闭模块签名。三种格式的软件包和仓库按[发布签名方案](../install/verify.md)验证。

## Docker 与 Podman

三种包都保留 [Moby 要求的内核功能](https://github.com/moby/moby/blob/master/contrib/check-config.sh)、[OverlayFS](https://docs.kernel.org/filesystems/overlayfs.html)、FUSE、用户命名空间、seccomp、veth、桥接和双栈 NAT。运行容器时注意以下条件。

- [cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html) 由发行版挂载。检查 `/sys/fs/cgroup/cgroup.controllers` 中的 `cpu cpuset io memory pids`。子组提供 `io.max`、`io.weight` 和 `io.prio.class`。权重能否影响实际吞吐取决于块设备和控制器设置，安装脚本不修改 `io.cost.qos`。
- [Rootless Podman](https://github.com/containers/podman/blob/main/docs/tutorials/rootless_tutorial.md) 需要 `/etc/subuid` 和 `/etc/subgid` 中的 ID 映射。使用 `pasta` 时检查用户是否能访问 [`/dev/net/tun`](https://docs.kernel.org/networking/tuntap.html)。资源限额需要 cgroup 委派。保留发行版的 AppArmor 或 SELinux 策略，检查服务日志中的拒绝记录。
- [发布容器端口](https://docs.docker.com/engine/network/packet-filtering-firewalls/)会改变防火墙规则。先绑定回环地址做连通性测试，再按业务需要放行外部访问。不要清空现有 nftables 规则。
- DEB 与 RPM 启用 [CRIU 的检查点与恢复支持](https://criu.org/Linux_kernel)。使用 [Podman 检查点](https://docs.podman.io/en/latest/markdown/podman-container-checkpoint.1.html) 前需安装 CRIU，在目标机运行 `criu check`。APK 不包含检查点支持。192 MiB 是内核启动与最小 OCI 测试的内存预算，完整容器服务需单独评估。

## 独立服务器

DEB 和 RPM 面向能自行引导内核、使用本地系统盘的无头服务器。安装前[核对存储控制器、管理网卡和启动镜像](drivers.md#如何核对自己的机器)。安装 NFS 服务端模块不会自动导出文件系统。

常规包允许挂载旧版 XFS。用 `xfs_info 挂载点` 检查格式，`crc=0` 表示 v4。上游已[弃用 v4](https://github.com/torvalds/linux/blob/v7.4/fs/xfs/Kconfig)，请备份并验证数据，重建为 v5 后恢复。不要依赖后续内核继续支持旧格式。

DEB 和 RPM 可以加载原始、XZ 或 Zstd 压缩的固件。[AMD](../install/amdgpu.md) 和 [NVIDIA](../install/nvidia.md) 计算模块单独安装，均不计入普通安装的 `payload_bytes`。签名清单中 `builds[].amdgpu.payload_bytes` 包含共享的 `drm.ko`，其中 `shared_drm_bytes` 是该文件的大小。仅装 NVIDIA 时，将 `nvidia.payload_bytes` 加上 `amdgpu.shared_drm_bytes`。同时安装时共享模块只算一次。

用带外控制台验证新内核和发行版备用内核均可启动。先检查磁盘、网卡、温度、CPU 调频及 NUMA 拓扑，再做[性能对照](../maintainers/benchmark.md)。虚拟机测试不覆盖真实硬件。

## 适用边界

[不适用的设备与部署方式](drivers.md#哪些机器应保留发行版内核)包括 KVM 宿主机、网络根盘以及依赖厂商模块或 Secure Boot 的机器。OpenVZ 和普通容器共享宿主机内核，无法在内部更换内核。

## 网络检查

```sh
uname -r
cat /proc/sys/net/ipv4/tcp_available_congestion_control
cat /proc/sys/net/ipv4/tcp_congestion_control
cat /sys/module/tcp_bbr/version
ss -tin
```

未被发行版或管理员配置覆盖时，内核默认使用 BBR v3（`bbr`）和 [`fq`](https://docs.kernel.org/admin-guide/sysctl/net.html#default-qdisc)。多队列网卡通常以 `mq` 为根队列，默认算法用于各发送队列。

`/sys/module/tcp_bbr/version` 应为 `3`。`ss` 显示当前连接使用的拥塞控制算法。

需要显式指定时，sysctl 使用 `net.ipv4.tcp_congestion_control=bbr`，应用向 `TCP_CONGESTION` 传入 `bbr`，iperf3 使用 `-C bbr`。系统默认值只影响新建套接字。已有监听套接字可能继续传递原设置。切回提供 `bbr` 的发行版内核后，相同配置选用该内核自带的实现。

**只有本机作为 TCP 发送端时，BBR 才直接控制发送速率。** 纯 DNAT 或 SNAT 节点不终止 TCP 连接。用户态 QUIC 也由其自身控制拥塞。转发节点应另测 PPS、软中断、丢包和 conntrack。flowtable 可能跳过后续转发钩子，部署计量探针时要核对统计位置。

## 验证层次

1. 构建程序检查源码中的 BBR v3 版本、注册名称、Kbuild 目标、默认算法与实际内核版本。关键功能缺失即失败。
2. [启动测试](../../tests/guest/boot.sh) 在 QEMU TCG 中引导内核和小型 initramfs。DEB 和 RPM 分配 512 MiB，APK 分配 192 MiB。各次启动记录的 [`MemTotal`](https://man7.org/linux/man-pages/man5/proc_meminfo.5.html#DESCRIPTION) 须在对应上限内。客户机验证 VirtIO 设备、BTF、TUN、双栈 TCP、[kTLS AES-128-GCM 收发](../../tests/guest/tcp.c)和 nftables 转发规则。采集内存数据后加载可选模块，检查[模块签名异常标记](https://docs.kernel.org/admin-guide/tainted-kernels.html)。结果保存在 Actions 构建制品的 `boot.log` 中。amd64 还要用单 vCPU 的 `qemu64` 模型重跑整套检查，`boot-qemu64.log` 须显示未暴露 AES、AVX 和 AVX2。
3. [来宾程序](../../tests/guest/init.sh)验证用户命名空间和子 cgroup 的 I/O 权重读写，使用 `runc` 启动[最小 OCI 容器](../../tests/guest/oci.json)，检查 OverlayFS 写时复制、PID 隔离和 seccomp，再通过 veth 和网桥测试跨网络命名空间通信。
4. DEB 和 RPM 各自再用 `max` 模型启动，强制模块验签，加载 AMDGPU 及其依赖，检查 `/dev/kfd` 和拓扑目录。结果写入 `boot-amdgpu.log`。这次启动不参与普通内存采样，也无法验证物理显卡或 ROCm 运算。
5. [仓库测试](../../tests/publish/repositories.sh) 在五个发行版的容器内读取签名索引并检查各架构的包。它不会修改容器引导项。
6. 推广前在同类备用 VPS 上完成一次安装、重启、再次升级和手动回退。按[实机对照方法](../maintainers/benchmark.md)与原厂内核、参考项目比较。

QEMU 直接引导不覆盖真实 GRUB、BLS、Extlinux、发行版 initramfs、云厂商网卡、全套用户空间或高并发压力。成功启动无法证明业务在 192 MiB 下始终有足够余量。

## 在现有 Linux 上做轻量测试

在持有完整 Git 仓库的电脑上运行以下命令。需要 Python、Git 和系统 OpenSSH。普通 SSH 用户即可。

```sh
python tests/remote.py
```

按提示输入 `用户@主机` 和端口，首次连接先核对服务器指纹。认证由 OpenSSH 负责。脚本只发送当前提交中的构建与测试文件，不发送工作区修改或 Git 历史。远端使用独立临时目录，正常结束时清理。

检查包括当前内核、可用内存、磁盘、拥塞控制、模拟启动菜单与备用内核选择。具备 Python 3.11 和 Git 时运行单元测试。若有 dpkg-deb，会打包并解开测试样本，检查包依赖与钩子。若有 C 编译器，会在回环地址上测试 TCP 传输。缺少的能力会标为跳过。

该检查不安装软件、不改引导、不重启。它只能验证正在运行的内核。新内核的启动验证仍由发布工作流使用 QEMU TCG 完成，无需嵌套 KVM。

## 设计依据

- [Linux Kconfig](https://docs.kernel.org/kbuild/kconfig.html) 与 [KVM guest 配置](https://github.com/torvalds/linux/blob/master/kernel/configs/kvm_guest.config)
- [systemd 内核要求](https://github.com/systemd/systemd/blob/main/README) 与 [Linux 内核精简指南](https://docs.kernel.org/admin-guide/quickly-build-trimmed-linux.html)
- [Google BBR v3](https://github.com/google/bbr/blob/v3/README.md) 与 [分离的 tcp_bbr3.c 实现](https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c)
- [参考项目 Actions-bbr-v3](https://github.com/byJoey/Actions-bbr-v3) 和 [Netfilter flowtable](https://docs.kernel.org/networking/nf_flowtable.html)
