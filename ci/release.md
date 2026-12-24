适用于 x86_64 和 aarch64 的 KVM 虚拟机。DEB 和 RPM 也适用于硬件兼容的独立服务器，最多支持 64 个逻辑 CPU。Alpine 轻量版最多支持 8 个逻辑 CPU，其不含 GPU 驱动。

安装指南 · [Debian / Ubuntu（DEB）](https://github.com/$repo/blob/$commit/docs/apt.md) · [Fedora / Rocky Linux（RPM）](https://github.com/$repo/blob/$commit/docs/dnf.md) · [Alpine（APK）](https://github.com/$repo/blob/$commit/docs/apk.md) · [模块与驱动取舍](https://github.com/$repo/blob/$commit/docs/drivers.md)

| 附件 | 用途 |
| --- | --- |
| `install.sh` | 注册软件源并安装内核 |
| `linux-image-*.deb`、`linux-image-*.rpm` | 内核镜像和基础模块 |
| `linux-meta-*.deb`、`linux-meta-*.rpm` | 内核跟踪包，升级时拉取新镜像 |
| `linux-image-*.apk` | Alpine 内核和基础模块，原位升级 |
| `linux-nvidia-*.deb`、`linux-nvidia-*.rpm` | NVIDIA 计算模块，带 `-meta-` 的为跟踪包 |
| `linux-amdgpu-*.deb`、`linux-amdgpu-*.rpm` | AMD 计算模块，带 `-meta-` 的为跟踪包 |
| `linux-drm-*.deb`、`linux-drm-*.rpm` | 两种 GPU 驱动共用的 DRM 模块 |
| `*-kernel.config`、`*-modules.txt`、`*-boot*.log` | 最终配置、模块清单和 QEMU 测试日志 |
| `project-source.tar.gz`、`LICENSE` | 项目源码和许可证 |
| `linux-*.tar.xz`、`linux-*.tar.sign`、`bbr.patch` | Linux 源码、上游签名和 BBR v3 补丁 |
| `open-gpu-kernel-modules-*.tar.gz`、`uvm-*.patch` | NVIDIA 模块源码和 UVM 补丁 |
| `manifest.json`、`SHA256SUMS` | 构建记录和附件校验和 |
| `*.deb.asc`、`manifest.json.asc`、`SHA256SUMS.asc` | 对应文件的 OpenPGP 签名 |
| `SHA256SUMS.mldsa` | 校验和文件的 ML-DSA 签名 |
| `archive.asc`、`kvmnet.ec.pub`、`kvmnet.mldsa.pub` | OpenPGP、APK 和 ML-DSA 验签公钥 |
