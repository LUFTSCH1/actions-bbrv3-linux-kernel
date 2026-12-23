# Debian 与 Ubuntu

适用于 amd64、arm64 的 KVM 及[硬件匹配的独立服务器](kernel.md#独立服务器)，使用 GRUB 2 和 initramfs-tools。CI 用 Debian 13、Ubuntu 24.04 检查仓库。根文件系统可用 ext4、XFS 或 Btrfs。需要 systemd 和可用的发行版内核。

## 安装

首次安装前从发行版内核启动，确认能从服务商控制台选择备用内核。检查 [模块与驱动取舍](drivers.md)，确认 Secure Boot 已关闭，无 DKMS 依赖。根分区至少留出 160 MiB，`/boot` 至少留出 64 MiB。若 initramfs 较大，按现有镜像大小增加余量。

已配好项目签名源的系统可直接运行 `sudo apt-get update && sudo apt-get install linux-luft-cloud-bbrv3`。跟踪包会记录原厂风味并选择项目内核。仅装包不会开启定时升级和清理。需要这两项功能时运行 `sudo kvmnet enable`。

首次配置软件源并启用定时维护，请从可信的项目版本取得 [安装脚本](../setup/install.sh)。`BASE` 为 Pages 根地址，`PIN` 为维护者通过可信渠道发布的 `archive.asc` 文件 SHA-256。这个值有 64 位，和 OpenPGP 指纹不同。

```sh
sudo apt-get update
sudo apt-get install ca-certificates curl
BASE=https://luftsch1.github.io/actions-bbrv3-linux-kernel
PIN=REPLACE_WITH_ARCHIVE_ASC_SHA256
sudo sh setup/install.sh "$BASE" "$PIN"
sudo kvmnet status
```

安装脚本创建 `/etc/apt/sources.list.d/kvmnet.sources`。`Signed-By` 仅指向 `/etc/apt/keyrings/kvmnet.asc`。APT 先验证 InRelease，再按索引校验包。跟踪包 `linux-luft-cloud-bbrv3` 精确依赖配套的 `linux-image-<ABI>`，内核钩子生成 initramfs。GRUB 按实际菜单项选择镜像，同时检查备用项。

普通安装不包含显卡驱动。计算节点可按需加上 [AMD 的 `--amdgpu`](amdgpu.md) 或 [NVIDIA 的 `--nvidia=版本号`](nvidia.md)，两个选项可同时使用。

APT 使用 Ed25519 验证仓库。自动更新使用原生验签。下载 Release 附件时可在另一台机器上[同时验证传统签名与后量子签名](signing.md)。

## 重启与更新

在控制台准备好后执行 `sudo systemctl reboot`。重新登录后检查以下结果。

```sh
sudo kvmnet status
apt-cache policy linux-luft-cloud-bbrv3
systemctl list-timers kvmnet.timer
sudo journalctl -u kvmnet.service -n 40
```

`running` 和 `installed` 应相同，`fallback` 应为发行版内核。核对 [网络设置](kernel.md)。启用维护后，使用 `sudo kvmnet maintain` 立即执行一次维护，使用 `sudo kvmnet prune` 只清理旧版。包名随 ABI 变化，单独使用拒绝安装新依赖的升级模式可能会保留旧版跟踪包。

发行版仍由原有 APT 仓库提供更新。保留原厂跟踪包，例如 `linux-image-cloud-amd64` 或 `linux-generic`。清理只处理首次安装时运行的同类内核。其他风味、独立安装的头文件、被其他包依赖的模块可能继续占用磁盘。

## 启动钩子与包信息

镜像包按 [Debian 内核手册](https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html) 调用系统钩子。优先使用 [linux-run-hooks](https://manpages.debian.org/trixie/linux-base/linux-run-hooks.1.en.html)，旧系统通过 `run-parts` 调用已有目录下的钩子。钩子失败或缺少对应的 initramfs 时，先修复报错，再完成包配置和重启。

安装或更新跟踪包时，以及选用项目内核后更新原厂镜像时，系统通过 [dpkg 触发器](https://manpages.debian.org/trixie/dpkg-dev/deb-triggers.5.en.html) 请求重新选择启动项。这样可以先完成镜像配置和 `zz-update-grub`，再按实际菜单核对项目内核、同风味最新原厂内核和两份 initramfs。已订阅 GPU 驱动时还会校验新 ABI 的模块。受管的 `/etc/grub.d/09_kvmnet` 按菜单路径选择内核，并保留 [`grub-reboot` 的单次选择](https://manpages.debian.org/trixie/grub2-common/grub-reboot.8.en.html)。

重启前确认 APT 已处理完触发器。若配置中断，排除错误后运行 `sudo dpkg --configure -a`，再用 `sudo kvmnet status` 核对 `selected`、`installed` 和 `fallback`。执行 `sudo kvmnet restore` 后，更新不会重新选择项目内核。

跟踪包的 `/etc/kernel/postinst.d/kvmnet` 由 dpkg 作为配置文件管理。本地改过此文件的系统升级时可能需要确认差异。镜像、驱动和跟踪包的来源与变更记录位于各自的 `/usr/share/doc/包名/` 目录。

[启动失败或卸载](recovery.md) · [维护自己的仓库](release.md) · [首页](../README.md)
