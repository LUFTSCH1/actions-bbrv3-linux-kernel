# linux-kernel-bbrv3-server

`luft-linux-bbrv3-server` 基于 Linux 最新稳定版和 Google TCP BBR v3，面向小型 KVM，DEB 和 RPM 另含常见独立服务器驱动。支持 amd64 和 arm64。未显式覆盖时，内核默认使用 BBR v3（`bbr`）和 `fq`。

[模块与驱动取舍](docs/drivers.md) · [Debian 与 Ubuntu](docs/apt.md) · [Fedora 与 Rocky Linux](docs/dnf.md) · [Alpine Linux](docs/apk.md)

Debian 和 Ubuntu 可[添加 APT 软件源](docs/apt.md#安装)后直接安装 `luft-linux-bbrv3-server`。各发行版也可从[同一版 Release](https://github.com/LUFTSCH1/linux-kernel-bbrv3-server/releases/latest) 下载 `install.sh` 和 `verification.tar`，[验签](docs/signing.md#验证下载)后按发行版指南用[公钥摘要](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)运行安装脚本。后续由 APT、DNF 或 APK 更新，管理员安排重启。

在[正式发布](https://github.com/LUFTSCH1/linux-kernel-bbrv3-server/releases)中按包格式和架构下载离线包。对应版本的配置和模块清单收录在 [`source.tar`](docs/licensing.md#取得对应源码) 中。Actions 试跑包仅供隔离测试。

[NVIDIA](docs/nvidia.md) 和 [AMD](docs/amdgpu.md) 显卡驱动仅供 DEB 和 RPM 用户选装。Alpine 轻量内核不包含这两类驱动。

[内核配置与验证](docs/kernel.md) · [构建与发布](docs/release.md) · [恢复与卸载](docs/recovery.md) · [许可证与对应源码](docs/licensing.md) · [开发与审查](CONTRIBUTING.md)

项目自有文件采用 [MIT 许可证](LICENSE)。Linux、Google BBR 和驱动沿用各自的上游条款。
