# Fedora 与 Rocky Linux

面向 x86_64、aarch64 的 KVM 及[硬件匹配的独立服务器](kernel.md#独立服务器)，使用 DNF、dracut、GRUB 2、BLS 和 grubby。CI 用 Fedora 44、Rocky Linux 9 和 10 读取仓库。内核保留 SELinux 与 Btrfs。原子桌面、rpm-ostree、UKI 和厂商托管引导不在此流程内。

## 安装

先通过服务商控制台确认可以选择原厂启动项。当前系统须从发行版 `kernel-core` 启动。检查 [模块与驱动取舍](drivers.md)，尤其是 Secure Boot、第三方 kmod 与内核 ABI。为根分区预留至少 160 MiB，为 `/boot` 预留至少 64 MiB。dracut 及 DNF 缓存可能需要更多空间。

已配好项目签名源的系统可直接运行 `sudo dnf install linux-luft-cloud-bbrv3`。跟踪包会记录原厂内核并设置默认启动项。仅装包不会开启定时升级和清理。需要这两项功能时运行 `sudo kvmnet enable`。

首次配置软件源并启用定时维护，请从可信项目版本取得 [安装脚本](../setup/install.sh)。`BASE` 为 Pages 根地址，`PIN` 为维护者独立公布的 `archive.asc` 文件 SHA-256。

```sh
sudo dnf install -y ca-certificates curl grubby dracut
sudo grubby --default-kernel
BASE=https://luftsch1.github.io/actions-bbrv3-linux-kernel
PIN=REPLACE_WITH_ARCHIVE_ASC_SHA256
sudo sh setup/install.sh "$BASE" "$PIN"
sudo grubby --default-kernel
sudo grubby --info=ALL
```

`/etc/yum.repos.d/kvmnet.repo` 启用软件包与仓库元数据两级验签，仅允许项目内核、可选 GPU 模块和各自的跟踪包。公钥放在 `/etc/pki/rpm-gpg/KVMNET`。DNF 可能分别导入元数据和软件包公钥。RPM 数据库中的公钥信任范围是系统级的。

普通安装不包含显卡驱动。计算节点可按需加上 [AMD 的 `--amdgpu`](amdgpu.md) 或 [NVIDIA 的 `--nvidia=版本号`](nvidia.md)，两个选项可同时使用。

DNF 使用 Ed25519 验证 RPM 包和仓库元数据。自动更新使用原生验签。下载 Release 附件时可在另一台机器上[同时验证传统签名与后量子签名](signing.md)。

## 核对模块与许可证

与 [Linux 的 RPM 打包脚本](https://github.com/torvalds/linux/blob/master/scripts/package/kernel.spec) 一样，镜像包保留 `modules.order`、`modules.builtin` 等 Kbuild 文件。由 `depmod` 生成的索引按 [RPM 文件规则](https://rpm.org/docs/latest/manual/spec.html) 记为 `%ghost`，安装、增删驱动时在目标系统更新。仅解包检查时，缺少 `modules.dep` 属于预期行为。

```sh
abi=$(cat /usr/lib/kvmnet/abi)
rpm -q --licensefiles "kvmnet-image-$abi"
modprobe -S "$abi" --show-depends sch_fq_pie
```

## 重启与更新

确认新旧启动项的内核路径和 initramfs 正确后，执行 `sudo systemctl reboot`。重启后检查以下结果。

```sh
sudo kvmnet status
getenforce
rpm -q linux-luft-cloud-bbrv3 kernel-core
systemctl list-timers kvmnet.timer
sudo journalctl -u kvmnet.service -n 40
```

`running` 和 `installed` 应相同。`fallback` 应仍是发行版提供的内核。核对 [网络设置](kernel.md)。

项目跟踪包通过 [`%posttrans`](https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7) 在 RPM 事务末尾选择新内核。原厂内核更新时，[kernel-install](https://man7.org/linux/man-pages/man8/kernel-install.8.html) 按文件名执行插件，`99-kvmnet.install` 在发行版更新 BLS 后重新选择项目内核。保留发行版的 `UPDATEDEFAULT` 设置。执行 `sudo kvmnet restore` 后，两个钩子都会停止选择项目内核。

选中前检查项目与备用条目的镜像、initramfs 和已订阅的项目驱动。更新后运行 `sudo grubby --default-kernel`。返回路径应为 `/boot/vmlinuz-<installed>`，版本取自 `sudo kvmnet status`。若脚本报错，先用 `sudo grubby --info=ALL` 核对两套启动文件，修复后执行 `sudo kvmnet select` 再复查。

原厂包继续随 DNF 更新。`installonly_limit` 的最小有效正数为 2，脚本保留系统配置。项目定时器在启动确认后使用 `rpm -e --test` 检查同版本的 kernel、kernel-core 和模块包，依赖允许时再精确移除。救援项、其他内核风味和第三方 kmod 不参与清理。

启用定时维护后，`sudo kvmnet maintain` 可立即执行一次维护。只安装项目更新可用 `sudo dnf upgrade --refresh linux-luft-cloud-bbrv3`。有新内核等待重启时，项目定时器暂停下一次更新。

[启动失败或卸载](recovery.md) · [维护自己的仓库](release.md) · [首页](../README.md)
