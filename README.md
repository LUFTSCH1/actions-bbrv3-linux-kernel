# actions-bbrv3-linux-kernel

`luft-cloud-bbrv3` 基于 Linux 最新稳定版和 Google TCP BBR v3，面向小型 KVM，DEB 和 RPM 另含常见独立服务器驱动。支持 amd64 和 arm64，提供签名的 APT、DNF 和 APK 仓库。

[模块与驱动取舍](docs/drivers.md) · [Debian 与 Ubuntu](docs/apt.md) · [Fedora 与 Rocky Linux](docs/dnf.md) · [Alpine Linux](docs/apk.md)

首次安装用[安装脚本](setup/install.sh)注册软件源。之后由 APT、DNF 或 APK 更新 `linux-luft-cloud-bbrv3`，管理员安排重启。每版 [Release](https://github.com/LUFTSCH1/actions-bbrv3-linux-kernel/releases) 附最终配置和按包划分的模块清单。

[NVIDIA](docs/nvidia.md) 和 [AMD](docs/amdgpu.md) 显卡驱动仅供 DEB 和 RPM 用户选装。Alpine 轻量内核不包含这两类驱动。

[内核配置与验证](docs/kernel.md) · [构建与发布](docs/release.md) · [恢复与卸载](docs/recovery.md) · [许可证与对应源码](docs/licensing.md) · [开发与审查](CONTRIBUTING.md)

项目自有文件采用 [MIT 许可证](LICENSE)。Linux、Google BBR 和驱动沿用各自的上游条款。
