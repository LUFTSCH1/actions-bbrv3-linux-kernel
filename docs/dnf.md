# Fedora 与 Rocky Linux

面向 x86_64、aarch64 的 KVM 及[硬件匹配的独立服务器](kernel.md#独立服务器)，使用 DNF、kernel-install、dracut、GRUB 2、BLS 和 grubby。CI 使用 Fedora 最新稳定版和 Rocky Linux 最近两个主版本的默认 `dnf` [验证软件源](release.md#软件源测试范围)。内核保留 SELinux 与 Btrfs。原子桌面、rpm-ostree、UKI 和厂商托管引导不在此流程内。

## 安装

先通过服务商控制台确认可以选择原厂启动项。当前系统须从发行版 `kernel-core` 启动。检查 [模块与驱动取舍](drivers.md)，尤其是 Secure Boot、第三方 kmod 与内核 ABI。为根分区预留至少 160 MiB，为 `/boot` 预留至少 64 MiB。dracut 及 DNF 缓存可能需要更多空间。

已配好项目签名源的系统可直接运行 `sudo dnf install luft-linux-bbrv3-server`。跟踪包会记录原厂内核并设置默认启动项。

以下命令在可信版本的项目根目录执行。若使用[验签后的 Release 附件](signing.md#验证下载)，将 `setup/install.sh` 换为 `./install.sh`。`BASE` 为 Pages 根地址。按[首次信任说明](signing.md#验证下载)核对[软件源首页](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)的 `archive.asc` 文件 SHA-256，将 64 位十六进制值填入 `PIN`。

```sh
sudo dnf install -y ca-certificates curl grubby dracut
sudo grubby --default-kernel
BASE=https://luftsch1.github.io/linux-kernel-bbrv3-server
PIN=REPLACE_WITH_ARCHIVE_ASC_SHA256
sudo sh setup/install.sh "$BASE" "$PIN"
sudo grubby --default-kernel
sudo grubby --info=ALL
```

`/etc/yum.repos.d/kvmnet.repo` 启用软件包与仓库元数据两级验签，仅允许项目内核、可选 GPU 模块和各自的跟踪包。公钥放在 `/etc/pki/rpm-gpg/KVMNET`。DNF 可能分别导入元数据和软件包公钥。RPM 数据库中的公钥信任范围是系统级的。

普通安装不包含显卡驱动。计算节点可按需加上 [AMD 的 `--amdgpu`](amdgpu.md) 或 [NVIDIA 的 `--nvidia=版本号`](nvidia.md)，两个选项可同时使用。

DNF 使用 Ed25519 验证 RPM 包和仓库元数据。下载 Release 附件时可在另一台机器上[同时验证传统签名与后量子签名](signing.md)。

## 核对模块与许可证

与 [Linux 的 RPM 打包脚本](https://github.com/torvalds/linux/blob/master/scripts/package/kernel.spec) 一样，镜像包保留 `modules.order`、`modules.builtin` 等 Kbuild 文件。由 `depmod` 生成的索引按 [RPM 文件规则](https://rpm.org/docs/latest/manual/spec.html) 记为 `%ghost`，安装、增删驱动时在目标系统更新。仅解包检查时，缺少 `modules.dep` 属于预期行为。

```sh
abi=$(cat /usr/lib/kvmnet/abi)
rpm -q --licensefiles "kvmnet-image-$abi"
modprobe -S "$abi" --show-depends sch_fq_pie
```

## 重启与更新

确认 `dnf repolist` 中有 `kvmnet`。执行 [`sudo dnf --refresh check-update luft-linux-bbrv3-server`](https://dnf.readthedocs.io/en/latest/command_ref.html#check-update-command)，使用 DNF5 时可执行 [`sudo dnf5 --refresh check-upgrade luft-linux-bbrv3-server`](https://dnf5.readthedocs.io/en/latest/commands/check-upgrade.8.html)。退出码 100 表示有更新，0 表示没有更新。

确认新旧启动项的内核路径和 initramfs 正确后，执行 `sudo systemctl reboot`。重启后检查以下结果。

```sh
sudo kvmnet status
getenforce
rpm -q luft-linux-bbrv3-server kernel-core
```

`running` 和 `installed` 应相同。`fallback` 应仍是发行版提供的内核。核对 [网络设置](kernel.md)。

镜像包在 [RPM 事务末尾](https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#Transaction_scripts) 调用 [kernel-install add](https://man7.org/linux/man-pages/man8/kernel-install.8.html#COMMANDS)。系统插件生成模块索引、initramfs 和 BLS 条目。镜像直接安装到 `/boot`，节省一份常驻副本。卸载时由 `kernel-install remove` 清理对应版本。

GRUB 插件会先于 RPM 删除 `vmlinuz`、`config` 和 `System.map`。这三个文件使用 [`%missingok`](https://rpm.org/docs/latest/manual/spec.html#missingok-since-rpm--414-in-standalone-form)，因此仅凭 `rpm -V` 无法判断它们是否缺失。重启前还要检查磁盘上的镜像和 initramfs。

如果发行版自动选中了刚登记的镜像，镜像包会先恢复原默认项。跟踪包核对项目与备用条目的镜像、initramfs 和已订阅的驱动后，再选中项目内核。原厂内核更新时，`99-kvmnet.install` 会在系统插件之后恢复项目选择。执行 `sudo kvmnet restore` 后，更新不会自动切回项目内核。`/etc/sysconfig/kernel` 中的 `UPDATEDEFAULT` 保持原值。

更新后运行 `sudo grubby --default-kernel`，返回路径应为 `/boot/vmlinuz-<installed>`，版本取自 `sudo kvmnet status`。如果登记失败，先不要重启。根据报错修复系统插件或空间问题，再重装对应的镜像包。以下命令适用于已安装跟踪包的系统。

```sh
abi=$(cat /usr/lib/kvmnet/abi)
sudo dnf reinstall "kvmnet-image-$abi"
sudo grubby --info=ALL
```

核实两套启动文件后，需要启用项目内核时执行 `sudo kvmnet select` 并再次检查默认项。

使用 `sudo dnf upgrade --refresh` 更新系统。若安装了 GPU 跟踪包，确认它们与内核一起更新。发行版内核沿用 DNF 的 `installonly_limit`。项目镜像按 ABI 单独命名，软件包不会自行删除旧版本。清理前保留正在运行的内核、尚待验证的镜像和可用的原厂备用内核及其模块。

[启动失败或卸载](recovery.md) · [维护自己的仓库](release.md) · [首页](../README.md)
