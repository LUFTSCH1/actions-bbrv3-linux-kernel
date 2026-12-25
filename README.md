# linux-kernel-bbrv3-server

`luft-linux-bbrv3-server` 基于 Linux 最新稳定版和 Google TCP BBR v3，面向小型 KVM，DEB 和 RPM 另含常见独立服务器驱动。支持 amd64 和 arm64。未显式覆盖时，内核默认使用 BBR v3（`bbr`）和 `fq`。

## 仓库安装

按发行版选择指南，以 root 身份执行命令（使用 sudo 时先运行 `sudo -i`）。准备好[公钥摘要](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)，核对[模块与驱动](docs/reference/drivers.md)，保留可从控制台启动的发行版内核。

| 发行版 | 首次安装 | 已添加软件源 |
| --- | --- | --- |
| Debian、Ubuntu | [APT 加源与安装](docs/install/apt.md#仓库安装) | `apt-get update --error-on=any && apt-get --no-remove install luft-linux-bbrv3-server` |
| Fedora、Rocky Linux | [DNF 加源与安装](docs/install/dnf.md#仓库安装) | `dnf --refresh install luft-linux-bbrv3-server` |
| Alpine Linux | [APK 加源与安装](docs/install/apk.md#仓库安装) | `apk add luft-linux-bbrv3-server@kvmnet` |

首次安装会设置默认启动项。运行 `kvmnet status`，确认 `selected` 与 `installed` 一致、`fallback` 是可启动的发行版内核，再手动重启。重启后 `running` 应与 `installed` 一致。后续更新由包管理器处理。

## 其他安装方式

- [Release 安装器](docs/install/verify.md#使用-release-安装器)会检查启动环境、配置软件源并安装内核。
- [离线安装](docs/install/verify.md#验证下载)从[正式发布](https://github.com/LUFTSCH1/linux-kernel-bbrv3-server/releases)下载对应格式和架构的软件包。配置与模块清单收录在 [`source.tar`](docs/reference/licensing.md#取得对应源码) 中。Actions 试跑包仅供隔离测试。
- [NVIDIA](docs/install/nvidia.md) 和 [AMD](docs/install/amdgpu.md) 驱动仅限 DEB 和 RPM 用户选装。Alpine 轻量版不包含显卡驱动。

[文档索引](docs/README.md) · [恢复与卸载](docs/install/recovery.md) · [许可证与对应源码](docs/reference/licensing.md) · [开发与审查](CONTRIBUTING.md)

项目自有文件采用 [MIT 许可证](LICENSE)。Linux、Google BBR 和驱动沿用各自的上游条款。
