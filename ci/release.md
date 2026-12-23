Linux **$linux** · [Google BBR v3 `$google_short`](https://github.com/google/bbr/commit/$google_tip) · x86_64 / aarch64

$site

## 安装与升级

[Debian / Ubuntu](https://github.com/$repo/blob/$tag/docs/apt.md) · [Fedora / Rocky Linux](https://github.com/$repo/blob/$tag/docs/dnf.md) · [Alpine](https://github.com/$repo/blob/$tag/docs/apk.md) · [回退与卸载](https://github.com/$repo/blob/$tag/docs/recovery.md)

首次安装前，核对系统盘、根文件系统、管理网卡和备用内核。保留控制台访问。此版本不支持 UEFI Secure Boot、DKMS 和 ZFS。

安装器注册软件源并安装 `$package`。已接入的主机直接用包管理器升级。在维护窗口重启，执行 `uname -r` 和 `kvmnet status` 核对结果。

| 格式 | 升级命令 | 目标 `uname -r` |
| --- | --- | --- |
| DEB | `apt update && apt upgrade` | `$abi` |
| RPM | `dnf --refresh upgrade` | `$abi` |
| APK | `apk update && apk upgrade` | `$apk_abi` |

## 内核默认值

| 项目 | 默认值 | 说明 |
| --- | --- | --- |
| `net.ipv4.tcp_congestion_control` | `bbr` | 实现为 Google BBR v3，另可选 `cubic` |
| `net.core.default_qdisc` | `fq` | 另内置 `fq_codel` |
| 调度 | `HZ=250`、`PREEMPT_LAZY` | 两种架构相同 |
| 内存回收 | MGLRU 开启 | DEB 和 RPM 的透明大页策略为 `madvise` |

软件包不写入 sysctl 配置。用 `sysctl net.ipv4.tcp_congestion_control net.core.default_qdisc` 查看系统当前默认值，用 `tc qdisc show` 查看接口实际队列。

## 模块与驱动

| 范围 | 主要功能 |
| --- | --- |
| 全部内置 | VirtIO 网卡、块设备与 SCSI，AHCI、NVMe、ext4、XFS v5、VFAT，IPv4/IPv6、MPTCP、nftables、NAT、eBPF、AF_XDP |
| 全部基础包 | `ena`、`gve`、`vmxnet3`、`iavf`、`ixgbe`，veth、网桥、VXLAN、IPVS、WireGuard、IPsec、内核 TLS、CAKE、HTB，OverlayFS、FUSE、NFS 客户端、dm-crypt |
| DEB / RPM | 最多 64 个逻辑 CPU。增加 NUMA、Btrfs、MD RAID、多路径、SAS、NVMe/TCP、RDMA、`i40e`、`ice`、`mlx5_core`、`bnxt_en` 和 kdump。DEB 内置 AppArmor，RPM 内置 SELinux |
| DEB / RPM 选装 | [NVIDIA $nvidia](https://github.com/$repo/blob/$tag/docs/nvidia.md) 和 [AMDGPU / KFD](https://github.com/$repo/blob/$tag/docs/amdgpu.md) 共用独立的 DRM 包。固件和用户态库另装 |
| APK | 最多 8 个逻辑 CPU。模块使用 gzip 压缩。省去硬件 RAID、RDMA 和两套 GPU 驱动 |

每份清单按归属列出模块相对路径。`builtin` 表示编入内核，`image` 表示基础包，`drm`、`nvidia`、`amdgpu` 表示选装包。[驱动取舍与检查方法](https://github.com/$repo/blob/$tag/docs/drivers.md)

| 格式 | x86_64 | aarch64 |
| --- | --- | --- |
$artifacts

## 构建与验证

- Ubuntu `$ubuntu` · LLVM/Clang `$llvm` · $toolchain · [LLVM 提交 `$llvm_short`](https://github.com/llvm/llvm-project/commit/$llvm_commit)
- 项目提交 `$object_format:$commit`
- 构建标识 `$identity`
- OpenPGP 指纹 `$fingerprint`，有效期至 **$expiry UTC**。

| 公钥 | SHA-256 |
| --- | --- |
| `archive.asc`（APT、DNF） | `$archive_pin` |
| `kvmnet.ec.pub`（APK） | `$apk_pin` |
| `kvmnet.mldsa.pub`（附件） | `$mldsa_pin` |

首次信任前，从独立渠道核对公钥摘要。按[验签指南](https://github.com/$repo/blob/$tag/docs/signing.md)验证 `SHA256SUMS` 的 Ed25519 和 ML-DSA-65 签名，再校验附件。

对应源码包括 `project-source.tar.gz`、Linux 和 NVIDIA 源码包、两份补丁及六份最终配置。项目工具使用 [MIT 许可证](https://github.com/$repo/blob/$tag/LICENSE)，Linux 和 NVIDIA 代码遵循各自的上游许可。
