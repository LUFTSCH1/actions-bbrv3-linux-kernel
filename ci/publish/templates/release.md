适用于 x86_64 和 aarch64 的 KVM 虚拟机。DEB 和 RPM 也支持硬件兼容的独立服务器，最多 64 个逻辑 CPU。Alpine 轻量版最多 8 个逻辑 CPU，不含 GPU 驱动。

**在线安装**　下载 [install.sh](https://github.com/$repo/releases/download/$tag/install.sh) 和 [verification.tar](https://github.com/$repo/releases/download/$tag/verification.tar)，[验签](https://github.com/$repo/blob/$commit/$guide)后按发行版指南安装软件源中的最新版。后续更新由包管理器处理。

[Debian / Ubuntu](https://github.com/$repo/blob/$commit/docs/install/apt.md) · [Fedora / Rocky Linux](https://github.com/$repo/blob/$commit/docs/install/dnf.md) · [Alpine](https://github.com/$repo/blob/$commit/docs/install/apk.md) · [模块与驱动取舍](https://github.com/$repo/blob/$commit/docs/reference/drivers.md)

**离线下载**　选择对应行，下载基础包一栏的全部文件。选装显卡驱动时，另取同一行的 DRM 和对应驱动栏的全部文件。用本版 `verification.tar` 验签。

| 格式 | 架构 | 基础包 | 显卡共用 | NVIDIA | AMD |
| --- | --- | --- | --- | --- | --- |
$packages

[source.tar](https://github.com/$repo/releases/download/$tag/source.tar)　对应源码、补丁、构建脚本、最终配置与模块清单。

**本版签名公钥**　文件均在 `verification.tar` 中。OpenPGP 主密钥指纹为 `$gpg_fingerprint`，到期时间为 $gpg_expiry。

| 用途 | 公钥文件 | 文件 SHA-256 |
| --- | --- | --- |
| APT、DNF、Release（OpenPGP） | `archive.asc` | `$archive_sha256` |
| APK | `kvmnet.ec.pub` | `$apk_sha256` |
| Release（ML-DSA-65） | `kvmnet.mldsa.pub` | `$mldsa_sha256` |
