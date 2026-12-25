# AMD 计算节点

面向有 AMD Instinct 或兼容 Radeon 独显的无头 DEB、RPM 主机。虚拟机需要完整的 PCIe 设备透传。本项目常规内核最多使用 64 个逻辑 CPU。先核对 [ROCm 兼容矩阵](https://rocm.docs.amd.com/en/latest/compatibility/compatibility-matrix.html)中的 GPU、CPU 架构、发行版与运行库。

| 组件 | 来源 |
| --- | --- |
| [AMDGPU](https://docs.kernel.org/gpu/amdgpu/index.html)、DRM 依赖、[KFD 计算接口](https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdkfd/Kconfig) | 项目选装包，从 Linux 源码构建并签名。KFD 编入 `amdgpu.ko` |
| GPU 固件 | 发行版固件包，通常安装在 `/lib/firmware/amdgpu` |
| HIP、ROCm、AMD SMI 和 RCCL | 按 [AMD 安装指南](https://rocm.docs.amd.com/en/latest/install/rocm.html)选择所需的用户态软件 |

保留内核自带的驱动。不要安装 `amdgpu-dkms` 或其他替换模块。使用支持 `--no-dkms` 的 `amdgpu-install` 时加上该选项。项目不提供桌面图形栈、旧版 Radeon 驱动、早期 GCN 的 SI 和 CIK 支持或 Alpine 显卡包。

## 安装

1. 先在备用节点用 `lspci -nnk` 核对设备和驱动，保留原厂内核与带外控制台。根分区至少留出 256 MiB，另计固件、运行库和模型文件。若还选装 NVIDIA 模块，再留 96 MiB。为 `/boot` 中可能包含固件的 initramfs 留出空间。
2. 从发行版安装或更新固件。Debian 使用 [firmware-amd-graphics](https://packages.debian.org/trixie/firmware-amd-graphics)，需启用 `non-free-firmware`。Ubuntu 使用 `linux-firmware` 或 [linux-firmware-amd-graphics](https://packages.ubuntu.com/en/resolute/linux-firmware-amd-graphics)。Fedora 和 Rocky 可用 `dnf provides '*/amdgpu/*.bin*'` 查找对应的[固件包](https://packages.fedoraproject.org/pkgs/linux-firmware/amd-gpu-firmware/index.html)。
3. 按 [APT](apt.md#仓库安装) 或 [DNF](dnf.md#仓库安装) 加源，在安装命令的 `luft-linux-bbrv3-server` 后追加 `luft-linux-bbrv3-server-amdgpu`。使用 [Release 安装器](signing.md#使用-release-安装器)时，给 `install.sh` 加上 `--amdgpu`。混合节点可同时使用 [NVIDIA 选项](nvidia.md)。

```sh
abi=$(cat /usr/lib/kvmnet/abi) &&
test -n "$abi" &&
modinfo -k "$abi" -F intree amdgpu &&
modprobe -S "$abi" --show-depends amdgpu &&
sudo kvmnet status
```

确认 `intree` 为 `Y`，依赖路径属于目标 ABI，`kvmnet status` 中 `amdgpu` 与 `installed` 一致。安装脚本会提示缺少固件目录，具体型号所需的文件以启动日志为准。

## 重启后验证

```sh
uname -r
sudo modprobe amdgpu
sudo journalctl -k -b | grep -Ei 'amdgpu|kfd|firmware'
ls -l /dev/kfd /dev/dri/renderD*
amd-smi list
rocminfo
```

确认实际 GPU 绑定到 `amdgpu`，日志没有必需固件加载失败。使用运行训练任务的账号执行最后两条命令，核对 GPU 数量和 `gfx` 架构。仅有 `/dev/kfd` 或只枚举到 CPU 不能证明显卡可用。[容器](https://rocm.docs.amd.com/projects/install-on-linux/en/docs-6.4.3/how-to/docker.html)需获准访问 `/dev/kfd` 和分配给任务的渲染节点。

多卡节点按 [Instinct 验收指南](https://instinct.docs.amd.com/projects/system-acceptance/en/latest/common/system-validation.html)检查拓扑、显存与错误计数。用 RCCL 的 `all_reduce_perf` 和实际训练任务对比原厂内核，固定模型、批量、卡数和功耗上限。已启用共享虚拟内存和 PCIe 点对点访问。实际能力取决于 GPU、BAR 空间和互连拓扑，安装器不改 IOMMU、ACS 或 XNACK 策略。

## 更新与回退

`luft-linux-bbrv3-server-amdgpu` 精确依赖同一修订的内核跟踪包和版本化模块包。两种 GPU 驱动都自动安装同一份 DRM 核心模块。通过 APT 或 DNF 同时更新内核与驱动跟踪包。确认新内核与驱动工作正常后再清理旧版本。驱动异常时排空任务，按[恢复流程](recovery.md)先启动原厂内核，再移除项目模块。
