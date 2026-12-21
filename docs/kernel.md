# 内核配置与验证

每个架构分别构建 DEB、RPM 和 APK。[Kconfig](https://docs.kernel.org/kbuild/kconfig.html) 通过 `KCONFIG_ALLCONFIG` 和 `make alldefconfig` 合成配置。未知选项和被依赖关系改写的值会出现在日志中。构建程序根据最终 `.config` 判断关键能力是否齐全。

| 范围 | 保留内容 | 取舍 |
| --- | --- | --- |
| 启动 | BIOS 或 UEFI、ACPI、PCI、串口、VirtIO PCI 与 MMIO、virtio-blk、virtio-scsi、AHCI、NVMe | 无宿主虚拟化、USB、无线、多媒体或 32 位兼容层 |
| 文件系统 | ext4、XFS、VFAT、tmpfs、overlay、FUSE、设备映射、dm-crypt | deb 与 rpm 另有 Btrfs、MD RAID 和 SquashFS |
| 网络 | IPv4、IPv6、策略路由、TCP BBR v3、CUBIC、fq、fq_codel、CAKE、TUN、WireGuard、VLAN、桥接、veth | 数据包队列与额外隧道尽量按需加载 |
| 转发与观测 | nftables inet、DNAT、SNAT、TPROXY、flowtable、tc、eBPF、BTF、XDP、cgroup 与网络命名空间 | 不写入防火墙和转发策略，保留管理员原有配置 |
| 内存 | 空闲时停止调度时钟、swap、zram、VirtIO 内存气球 | 不自动划分交换空间，不统一扩大 TCP 缓冲区或 conntrack 表 |
| 安全 | seccomp、命名空间、审计、LSM | deb 使用 AppArmor，rpm 使用 SELinux。apk 不包含这两个大型策略模块 |

[通用配置](../config/guest.config) · [网络配置](../config/network.config) · [x86_64](../config/x86_64.config) · [aarch64](../config/aarch64.config) · [常规配置](../config/host.config) · [小内存配置](../config/apk.config) · [构建检查](../ci/validation.py)

## 裁剪依据

- 以 Linux 的 [KVM 客户机配置](https://github.com/torvalds/linux/blob/v7.4/kernel/configs/kvm_guest.config) 为启动参考，结合 [systemd 的内核要求](https://github.com/systemd/systemd/blob/main/README) 和 Alpine 的 [amd64](https://github.com/alpinelinux/aports/blob/master/main/linux-lts/virt.x86_64.config)、[arm64](https://github.com/alpinelinux/aports/blob/master/main/linux-lts/virt.aarch64.config) 虚拟机配置。目标是从本地磁盘启动的无头 KVM，省去 9p 根文件系统、虚拟 GPU 和宿主机虚拟化功能。
- 保留 ACPI 电源按钮和虚拟 PMU，amd64 还保留 CPU 热插拔。去掉电池、交流电源、风扇、温区驱动以及 ACPI、PnP 的调试输出。amd64 另去掉物理封装能耗、空闲状态、uncore 计数器驱动和 FPU 调试检查。保留 `perf`、动态 ftrace 和 eBPF。
- 两种架构使用 250 Hz、[空闲时停止调度时钟](https://docs.kernel.org/timers/no_hz.html)和[调度器控制的抢占](https://github.com/torvalds/linux/blob/v7.4/kernel/Kconfig.preempt)。Linux 7.4 的 x86_64 和 arm64 默认选择 `PREEMPT_LAZY`。保留 [x86](https://docs.kernel.org/virt/kvm/x86/msr.html) 和 [arm64](https://docs.kernel.org/virt/kvm/arm/pvtime.html) 的被抢占时间记账，实际数据取决于宿主机提供的接口。
- DEB 和 RPM 的 Lockdown 会选中模块签名。Kbuild 在 `modules_install` 时先剥离调试信息，再用本次构建的 [ECDSA P-384 密钥](https://docs.kernel.org/admin-guide/module-signing.html)和 SHA-384 签署模块。APK 配置关闭内核模块签名。三类软件包和仓库仍按[发布签名方案](signing.md)验证。

## 编译器与内存

每次确定需要构建后，[解析器](../ci/llvm.py)选择 [LLVM 最新正式版](https://github.com/llvm/llvm-project/releases/latest)。六个任务使用同一版本的 [Clang、LLD 与 LLVM 工具](https://docs.kernel.org/kbuild/llvm.html)，包括相同的 APT 软件包修订号。LLVM 单独更新不会触发内核构建。

CPU 指令集基线不随构建机变化。ARM64 采用 4 KiB 页。内核保留 BTF 供 CO-RE 探针使用，模块剥离调试符号。

| 配置 | 全局优化 | 逻辑 CPU 上限 | 启动测试内存 |
| --- | --- | ---: | ---: |
| DEB、RPM | `-O2` 和 ThinLTO | 32 | 512 MiB |
| APK | `-Os`，关闭 LTO | 8 | 192 MiB |

[Linux 6.19 的对比测试](https://www.phoronix.com/review/linux-kernel-llvm-clang-lto/3)中，Clang 配合 Full LTO 在 Sockperf 吞吐和延迟上领先。该测试使用高端 x86 工作站，无法据此确定小型 KVM 上的收益。常规配置采用 [ThinLTO](https://clang.llvm.org/docs/ThinLTO.html) 做跨编译单元优化，降低完整 LTO 对构建机内存的要求。Alpine 优先控制代码体积，避免额外的跨文件内联。

### amd64 网络路径

[CachyOS](https://github.com/CachyOS/linux-cachyos/blob/master/linux-cachyos/PKGBUILD) 提供全局 `-O3`、高时钟频率和完全抢占等选项。本项目只对三个网络文件提高优化级别。这是待实测的性能取舍，Linux 上游没有针对小型 KVM 推荐这组组合。DEB 和 RPM 从 `-O2` 提到 `-O3`，Alpine 从 `-Os` 提到 `-O2`。aarch64 保持全局设置。

| 文件 | 适用负载 |
| --- | --- |
| `drivers/net/virtio_net.c` | VirtIO 网卡收发 |
| `net/netfilter/nf_flow_table_ip.c` | 启用 nftables flowtable 的 IPv4 和 IPv6 转发 |
| `net/ipv4/tcp_bbr3.c` 或 `tcp_bbr.c` | 使用 Google BBR v3 的本机 TCP 发送端 |

[构建程序](../ci/build.py)在解包后的临时目录中追加 [Kbuild 逐文件选项](https://docs.kernel.org/kbuild/makefiles.html#compilation-flags)，用 `CFLAGS_REMOVE_<文件>.o` 移除全局优化级别，再用 `CFLAGS_<文件>.o` 设定目标级别，保留其余上游选项。按 Kbuild 记录的实际命令检查最终优化级别和 `-march=x86-64`。这些设置由项目构建脚本管理，单独重放 `bbr.patch` 不会启用它们。

- [QEMU 的 CPU 模型](https://www.qemu.org/docs/master/system/i386/cpu.html)可能隐藏宿主机指令。保留通用 x86-64 基线，避免全局启用 `-march=native`、x86-64-v3 或 AVX2。检查内核选中的 AES、GF128、SHA-2、ChaCha 和 Poly1305 架构实现，由内核按客户机可见特性选择。用户态程序仍需自行支持相应指令。
- [KVM 半虚拟化](https://github.com/torvalds/linux/blob/master/arch/x86/Kconfig)支持等待锁时让出 vCPU，并在调度时计入宿主机占用的时间。前者主要影响多 vCPU 竞争，后者有少量记账开销。实际效果取决于宿主机暴露的 KVM 能力和争用情况。
- [AutoFDO](https://docs.kernel.org/dev-tools/autofdo.html) 和 [Propeller](https://docs.kernel.org/dev-tools/propeller.html) 需要有代表性的采样数据。尚无覆盖转发、TLS 与小包收发的 KVM 样本，暂不启用。保留内核默认的安全缓解措施。

### 如何比较结果

发布清单的 `llvm.ubuntu`、`llvm.version` 和 `llvm.package` 分别记录本轮构建使用的 Ubuntu 版本、LLVM 上游版本和 APT 完整版本。`builds[]` 记录各组构建数据。

- `toolchain` 中的版本、全局优化和 LTO 模式取自最终 Kconfig。`network_cflags` 列出逐文件覆盖项。
- `sections_bytes` 记录 `vmlinux` 的主要 ELF 节。`image_bytes` 是启动镜像大小，`payload_bytes` 是打包前的文件总量。这些值不能直接换算成运行时内存。
- amd64 Alpine 的 `network_text_bytes` 对比同一份源码和配置下三个目标文件的 `.text` 与 `.text.*` 节，`delta` 是 `-O2` 总字节数减去 `-Os` 总字节数。ThinLTO 此时生成的是 LLVM 位码，常规包只比较最终镜像。
- `boot_memory_kib` 取自双 vCPU 来宾完成网络检查后的 `/proc/meminfo`，包含可用内存、Slab、内核栈、页表和每 CPU 分配量。amd64 的 `qemu64_memory_kib` 另记单 vCPU 兼容性测试。测试用 initramfs 仍驻留在内存中。比较时保持架构、配置、来宾内存和采样时机一致。

评估编译器变更时，在同一台 KVM 上交替引导相同 Linux 与 BBR 提交的两套内核。固定 vCPU、网卡队列、MTU、RTT 和并发度，分别记录本机 TCP 吞吐、转发 PPS、P99 延迟、软中断 CPU 时间和负载下的最低 `MemAvailable`。重复多轮，报告中位数与波动范围。QEMU TCG 仅用于功能验证。

## 适用边界

安装前应确认自有 KVM 内核、提供商控制台、独立的可启动备用内核和适配的磁盘控制器。不要用于 OpenVZ、容器、宿主机、定制云引导、Secure Boot、DKMS、ZFS、外部驱动、USB 系统盘或要求发行版 kABI 的工作负载。发行版的额外补丁、认证和技术支持范围不随本包继承。仓库签名不能用作 UEFI 签名。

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
2. [启动测试](../tests/boot.sh) 在 QEMU TCG 中以 512 MiB 或 192 MiB 引导生成的镜像和小型 initramfs，检查 VirtIO 设备、BTF、TUN、双栈 TCP 收发及 nftables 转发规则。使用 iproute2 的 `tc` 设置并回读 `eth0` 的根队列，确认 `fq` 生效。采集内存数据后，从打包目录取出 `sch_pie` 和 `sch_fq_pie` 模块依次加载，检查[模块签名异常标记](https://docs.kernel.org/admin-guide/tainted-kernels.html)，再切换到 `fq_pie`。结果保存在 `boot.log`。amd64 还要用单 vCPU 的 `qemu64` 模型重跑整套检查，`boot-qemu64.log` 须显示未暴露 AES、AVX 和 AVX2。
3. [仓库测试](../tests/repositories.sh) 在五个发行版的容器内读取签名索引并检查各架构的包。它不会修改容器引导项。
4. 推广前在同类备用 VPS 上完成一次安装、重启、再次升级和手动回退。记录服务正常运行时的可用内存、磁盘峰值、吞吐、重传和高分位延迟。使用相同的路由、带宽、RTT 和并发数与原厂内核比较。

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
