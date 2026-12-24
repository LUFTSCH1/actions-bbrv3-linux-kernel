# Debian 与 Ubuntu

适用于 amd64、arm64 的 KVM 及[硬件匹配的独立服务器](kernel.md#独立服务器)，使用 GRUB 2 和 initramfs-tools。CI 在 Debian 的 `stable`、`oldstable` 以及 Ubuntu 最新 LTS 和最新正式版上[验证软件源](release.md#软件源测试范围)。根文件系统可用 ext4、XFS 或 Btrfs。保留可启动的发行版内核。

## 安装

首次安装前从发行版内核启动，确认能从服务商控制台选择备用内核。检查 [模块与驱动取舍](drivers.md)，确认 Secure Boot 已关闭，无 DKMS 依赖。根分区至少留出 160 MiB，`/boot` 至少留出 64 MiB。若 initramfs 较大，按现有镜像大小增加余量。

已配好项目签名源的系统可直接运行 `sudo apt-get update && sudo apt-get install luft-linux-bbrv3-server`。跟踪包会记录原厂内核变体并选择项目内核。

以下命令在可信版本的项目根目录执行。若使用[验签后的 Release 附件](signing.md#验证下载)，将 `setup/install.sh` 换为 `./install.sh`。`BASE` 为 Pages 根地址。按[首次信任说明](signing.md#验证下载)核对[软件源首页](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)的 `archive.asc` 文件 SHA-256，将 64 位十六进制值填入 `PIN`。

```sh
sudo apt-get update
sudo apt-get install ca-certificates curl
BASE=https://luftsch1.github.io/linux-kernel-bbrv3-server
PIN=REPLACE_WITH_ARCHIVE_ASC_SHA256
sudo sh setup/install.sh "$BASE" "$PIN"
sudo kvmnet status
```

安装脚本创建 `/etc/apt/sources.list.d/kvmnet.sources`。`Signed-By` 仅指向 `/etc/apt/keyrings/kvmnet.asc`。APT 先验证 InRelease，再按索引校验包。跟踪包 `luft-linux-bbrv3-server` 精确依赖配套的 `linux-image-<ABI>`，内核钩子生成 initramfs。GRUB 按实际菜单项选择镜像，同时检查备用项。恢复模式菜单项不能用作默认项或备用项。

普通安装不包含显卡驱动。计算节点可按需加上 [AMD 的 `--amdgpu`](amdgpu.md) 或 [NVIDIA 的 `--nvidia=版本号`](nvidia.md)，两个选项可同时使用。

APT 使用 Ed25519 验证仓库。下载 Release 附件时可在另一台机器上[同时验证传统签名与后量子签名](signing.md)。

## 重启与更新

检查软件源和候选版本。[`apt-cache policy`](https://manpages.debian.org/trixie/apt/apt-cache.8.en.html#DESCRIPTION) 应列出项目源的 `stable/main`。模拟升级时核对新增的镜像及对应的 GPU 依赖。

```sh
sudo apt-get update --error-on=any
apt-cache policy luft-linux-bbrv3-server
apt-get -s upgrade --with-new-pkgs
```

在控制台准备好后执行 `sudo reboot`。重新登录后检查以下结果。

```sh
sudo kvmnet status
apt-cache policy luft-linux-bbrv3-server
```

`running` 和 `installed` 应相同，`fallback` 应为发行版内核。核对 [网络设置](kernel.md)。新 ABI 对应新的镜像包。更新时运行 `sudo apt-get update` 和 [`sudo apt-get upgrade --with-new-pkgs`](https://manpages.debian.org/trixie/apt/apt-get.8.en.html#OPTIONS)，允许 APT 安装新增依赖。若安装了 GPU 跟踪包，确认它们在同一笔事务中更新。

发行版仍由原有 APT 仓库提供更新。保留原厂跟踪包，例如 `linux-image-cloud-amd64` 或 `linux-generic`。软件包不会自行升级或删除旧内核。清理前核对 APT 的操作清单，保留正在运行的内核、尚待验证的镜像和可用的原厂备用内核及其模块。

## 启动钩子与包信息

镜像包按 [Debian 内核手册](https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks) 调用系统钩子。Debian 13 由 [linux-run-hooks](https://manpages.debian.org/trixie/linux-base/linux-run-hooks.1.en.html#DESCRIPTION) 处理 `/etc/kernel` 和 `/usr/share/kernel`。缺少该工具时，按 [Ubuntu 24.04 的单目录接口](https://manpages.ubuntu.com/manpages/noble/man8/run-parts.8.html#synopsis) 调用 `/etc/kernel` 下对应阶段的钩子。

镜像包在配置和卸载时调用 [linux-update-symlinks](https://manpages.debian.org/trixie/linux-base/linux-update-symlinks.1.en.html#DESCRIPTION)，由系统维护内核和 initramfs 的主链接及 `.old` 链接。链接位置和是否启用由 `/etc/kernel-img.conf` 控制。确认下次启动项时请以 GRUB 菜单为准。

安装或更新跟踪包以及更新原厂内核时，[dpkg 触发器](https://manpages.debian.org/trixie/dpkg-dev/deb-triggers.5.en.html#interest-noawait) 等待镜像配置和 `zz-update-grub` 完成。跟踪包核对项目内核、同一变体的最新原厂内核和两份 initramfs。已订阅 GPU 驱动时还会校验新 ABI 的模块。

`/etc/grub.d/09_kvmnet` 按菜单路径设置默认项，保留 [grub-reboot 的单次选择](https://manpages.debian.org/trixie/grub2-common/grub-reboot.8.en.html)。现有菜单和钩子符合要求时直接沿用。需要切换时，先在临时目录生成菜单，确认默认项和备用项均可定位后再替换。

重启前确认 APT 已处理完触发器。若配置中断，排除错误后运行 `sudo dpkg --configure -a`，再用 `sudo kvmnet status` 核对 `selected`、`installed` 和 `fallback`。执行 `sudo kvmnet restore` 后，只要项目生成的 GRUB 钩子仍启用，更新时就会把默认项指向同一变体的最新原厂内核。

跟踪包的 `/etc/kernel/postinst.d/kvmnet` 由 dpkg 作为配置文件管理。本地改过此文件的系统升级时可能需要确认差异。镜像、驱动和跟踪包的来源与变更记录位于各自的 `/usr/share/doc/包名/` 目录。

[启动失败或卸载](recovery.md) · [维护自己的仓库](release.md) · [首页](../README.md)
