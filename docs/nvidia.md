# NVIDIA 计算节点

适用于使用本地系统盘、最多 64 个逻辑 CPU 的无头 DEB 或 RPM 服务器。设备须在 [NVIDIA 620.85.02 支持列表](https://download.nvidia.com/XFree86/Linux-x86_64/620.85.02/README/supportedchips.html)内，并支持[开放内核模块](https://download.nvidia.com/XFree86/Linux-x86_64/620.85.02/README/kernel_open.html)。虚拟机还需要完整的 PCIe 透传。普通安装和 Alpine 均不安装显卡驱动。

| 组件 | 由谁提供 |
| --- | --- |
| `nvidia.ko`、`nvidia-uvm.ko` | 项目可选包，随每个内核 ABI 编译、剥离调试信息并签名 |
| `drm.ko` | 项目自动安装的共享核心模块，也由 [AMD 计算模块](amdgpu.md)使用 |
| GSP 固件、用户态驱动、`nvidia-smi` | NVIDIA，**完整驱动版本必须和模块一致** |
| CUDA Toolkit、容器工具、NCCL | 根据框架与[驱动兼容矩阵](https://docs.nvidia.com/deploy/cuda-compatibility/)选择 |

不包含图形输出、Nouveau、vGPU、DKMS、Secure Boot 或 NVSwitch 管理软件。超过 CPU 上限、需要其他驱动版本或依赖厂商整机认证的节点请保留厂商支持的内核。

## 安装和检查

1. 先在备用节点确认 `lspci -nnk` 能看到 GPU，留好带外控制台和原厂内核。根分区至少留出 256 MiB，另计 CUDA、固件和驱动库。核对本次签名清单中相应架构的 `builds[].nvidia.version`。
2. 按 [NVIDIA 的安装说明](https://download.nvidia.com/XFree86/Linux-x86_64/620.85.02/README/kernel_open.html)准备相同版本的用户态驱动和固件。使用官方 `.run` 文件时指定 `--no-kernel-modules`。已有发行版驱动的节点先核实包归属，避免混用安装方式或让其他模块包接管同一个 ABI。安装脚本不下载厂商二进制文件，不更改原厂内核的驱动。
3. 按 [APT](apt.md#仓库安装) 或 [DNF](dnf.md#仓库安装) 加源，在安装命令的 `luft-linux-bbrv3-server` 后追加 `luft-linux-bbrv3-server-nvidia-620.85.02`。使用 [Release 安装器](signing.md#使用-release-安装器)时，给 `install.sh` 加上 `--nvidia=620.85.02`。

重启前核对目标 ABI、依赖和固件目录。`modinfo -F firmware` 列出多款芯片的固件，只需匹配实际设备。

```sh
abi=$(cat /usr/lib/kvmnet/abi) &&
test -n "$abi" &&
modinfo -k "$abi" -F version nvidia &&
modinfo -k "$abi" -F firmware nvidia &&
modprobe -S "$abi" --show-depends nvidia_uvm &&
sudo kvmnet status
```

重启后检查 `uname -r` 和 `kvmnet status`，再执行以下命令。

```sh
sudo modprobe nvidia_uvm
nvidia-smi -L
nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv
nvidia-smi topo -m
```

用 [CUDA Samples](https://github.com/NVIDIA/cuda-samples) 的 `deviceQuery` 和实际训练或推理任务验证显存分配、计算和结果。多卡任务再用 [nccl-tests](https://github.com/NVIDIA/nccl-tests) 对照原厂内核的吞吐、通信延迟和错误计数。固定 GPU 型号、拓扑、驱动、功耗上限、批量和框架版本。没有 GPU 的 QEMU 启动测试无法验证这些指标。

## 内存和多机通信

常规内核保留 [HMM 和设备内存迁移](https://developer.nvidia.com/blog/simplifying-gpu-application-development-with-heterogeneous-memory-management)。实际能力取决于平台和 CUDA 设备属性。RDMA 支持用户态 verbs、ConnectX 和 DMA-BUF。按 [NVIDIA 的 GPUDirect 指南](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/gpu-operator-rdma.html)优先使用 DMA-BUF，不提供旧的 `nvidia-peermem`。检查 `ibv_devinfo`、PCIe 拓扑和 NCCL 日志，确认传输路径。不要为通过测试关闭 IOMMU 或 ACS。

## 更新和回退

跟踪包 `luft-linux-bbrv3-server-nvidia-620.85.02` 精确依赖同一修订的内核跟踪包和版本化模块包。通过 APT 或 DNF 同时更新内核与驱动跟踪包。首次启动新内核前保留旧内核及其模块。出现驱动版本错误时先停止升级，核对 `modinfo`、`journalctl -k -b`、固件路径和用户态库版本。需要恢复时按[回退流程](recovery.md)启动发行版内核。

更换驱动版本前先排空任务，回到发行版内核并确认可用。移除旧的 NVIDIA 跟踪包，保留原厂驱动和内核，配套更换固件及用户态库后用新版本号重新安装。不要用强制卸载或忽略依赖的方式跨版本升级。
