# 许可证与对应源码

Copyright (c) 2026 LUFTSCH1

本项目自行编写的构建和打包脚本、安装工具、配置、测试与文档按 [MIT](../../LICENSE) 授权。复制或分发这些文件及其实质部分时，请保留版权和许可声明。单独分发的安装与验签脚本已内嵌全文。

## 上游组件

| 组件 | 适用范围 |
| --- | --- |
| Linux 内核 | 整体按 [GPL-2.0-only](https://docs.kernel.org/process/license-rules.html) 分发。`Linux-syscall-note` 涉及用户空间接口，不能套用到整个内核或所有驱动。 |
| Google TCP BBR v3 | 以所选 Google 提交的文件头为准。当前 [tcp_bbr3.c](https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c) 标有 `GPL-2.0 OR BSD-3-Clause`。本项目将它作为 Linux 的一部分按 GPLv2 分发。 |
| DRM、AMDGPU、KFD | 来自同版 Linux，随包保留内核条款和相应驱动目录中的作者及许可声明。 |
| NVIDIA 计算模块 | [NVIDIA COPYING](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/f6913565e860631c94879f463d0f3e0a7e7da9e2/COPYING) 区分单个源文件与链接后的模块。链接后的模块可选 MIT 或 GPLv2。资源管理器所含第三方代码仍保留各自的声明，包括 BSD-3-Clause、HPND-sell-variant 和 Zlib。 |

补丁中引用的上游内容沿用原文件条款。项目许可证不授予第三方固件、CUDA 或 ROCm 的分发权。软件源不提供这些组件。

## 在已安装系统上查阅

| 包格式 | 在哪里查 |
| --- | --- |
| DEB | `/usr/share/doc/<包名>/copyright` 汇总项目与对应上游声明，`changelog.Debian.gz` 记录构建版本。 |
| RPM | `rpm -q --licensefiles <包名>` 列出随包安装的许可文件。`rpm -q --qf '%{LICENSE}\n' <包名>` 查看许可表达式。 |
| APK | `/usr/share/licenses/luft-linux-bbrv3-server/` 包含项目 MIT、Linux COPYING、GPLv2 正文和系统调用例外。 |

跟踪包提供启动策略或版本标记，许可为 MIT。内核和驱动包另含上游载荷。Alpine 把项目工具与内核放在同一包中，标为 `GPL-2.0-only AND MIT`。在 [SPDX 表达式](https://spdx.github.io/spdx-spec/v2.3/SPDX-license-expressions/) 中，`AND` 表示多项条款同时适用，`OR` 表示可选其一。

## 取得对应源码

先用 `kvmnet status` 确定要核对的版本。软件源首页的 **Corresponding source** 提供与当前软件源对应的文件。旧版请查找相同 ABI 的 GitHub Release。标签为 `v<ABI>`，Alpine 先去掉 ABI 末尾的 `-kvmnet`。

下载同一版的 `source.tar` 和 `verification.tar`，按[验签说明](../install/verify.md#验证下载)校验 `source.tar`。归档中的 `source/` 目录包含以下文件。

- Linux 原始压缩包与分离签名、实际应用的 `bbr.patch`、六组最终配置和模块清单。
- NVIDIA 原始压缩包及本版本的 UVM 兼容补丁。
- 项目 `LICENSE` 和 `project-source.tar.gz`。后者包含该提交的构建脚本、打包规则、配置、安装工具、测试和许可证。

`verification.tar` 内的 `manifest.json` 记录项目提交 `commit`、Google 提交 `google_tip` 和修订时间 `serial`。更换软件源版本时，请同时保留旧二进制所对应的源码和签名。
