# 文档

## 安装与恢复

| 任务 | 指南 |
| --- | --- |
| 添加软件源并安装 | [Debian / Ubuntu](install/apt.md) · [Fedora / Rocky Linux](install/dnf.md) · [Alpine](install/apk.md) |
| 使用 Release 安装器或验证离线包 | [下载与验签](install/verify.md) |
| 为 DEB 或 RPM 选装驱动 | [NVIDIA](install/nvidia.md) · [AMD](install/amdgpu.md) |
| 切回发行版内核、排查启动失败或卸载 | [恢复与卸载](install/recovery.md) |

## 技术参考

- [模块和驱动](reference/drivers.md)列出各构建支持的设备和功能。
- [内核配置与验证](reference/kernel.md)说明默认值、配置片段和验证范围。
- [构建输入、版本与软件源](reference/pipeline.md)说明何时发布更新、包如何命名以及站点提供哪些文件。
- [许可证与对应源码](reference/licensing.md)列出各组件的许可和源码获取方式。

## 维护

[开发与审查](../CONTRIBUTING.md) · [本地构建与故障排查](maintainers/build.md) · [试构建与正式发布](maintainers/release.md) · [实机性能对照](maintainers/benchmark.md)
