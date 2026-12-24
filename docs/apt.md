# Debian 与 Ubuntu

适用于 amd64、arm64 的 KVM 及[硬件匹配的独立服务器](kernel.md#独立服务器)，使用 GRUB 2 和 initramfs-tools。CI 在 Debian 的 `stable`、`oldstable` 以及 Ubuntu 最新 LTS 和最新正式版上[验证软件源](release.md#软件源测试范围)。根文件系统可用 ext4、XFS 或 Btrfs。保留可启动的发行版内核。

## 安装

Debian 和 Ubuntu 可以直接从本项目的 APT 软件源安装，无需克隆仓库或下载 Release 附件。已添加软件源的机器从[安装跟踪包](#安装跟踪包)开始。以下命令以 root 执行。普通用户先运行 `sudo -i`。

首次安装前从发行版内核启动，确认能从服务商控制台选择备用内核。检查[模块与驱动取舍](drivers.md)，确认 Secure Boot 已关闭，无 DKMS 依赖。根分区至少留出 160 MiB，`/boot` 至少留出 64 MiB。若 initramfs 较大，按现有镜像大小增加余量。

### 添加 APT 软件源

先安装下载公钥所需的工具。如需在安装时选装 GPU 驱动，可改用 [Release 安装器](#使用-release-安装器可选)。

```sh
apt-get update --error-on=any
apt-get install ca-certificates curl
```

打开[软件源首页](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)，按[首次信任说明](signing.md#验证下载)核对 `archive.asc` 的**文件 SHA-256**。用这 64 位十六进制值替换下面的 `REPLACE_WITH_ARCHIVE_ASC_SHA256`。不要填 OpenPGP 指纹。

以下命令先校验公钥，再写入 [deb822 源定义](https://manpages.debian.org/trixie/apt/sources.list.5.en.html#DEB822-STYLE_FORMAT)。[`Signed-By`](https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#USER_CONFIGURATION) 将公钥限定在该源。Debian 和 Ubuntu 都使用本项目的 `stable`，无需替换为系统代号。

```sh
BASE=https://luftsch1.github.io/linux-kernel-bbrv3-server
PIN=REPLACE_WITH_ARCHIVE_ASC_SHA256
(
    set -eu
    tmp=$(mktemp -d)
    trap 'rm -f "$tmp/archive.asc" "$tmp/kvmnet.sources"; rmdir "$tmp"' EXIT
    curl -fsSL --proto '=https' --retry 3 "$BASE/keys/archive.asc" -o "$tmp/archive.asc"
    printf '%s  %s\n' "$PIN" "$tmp/archive.asc" | sha256sum -c -
    install -D -m 0644 "$tmp/archive.asc" /etc/apt/keyrings/kvmnet.asc
    cat > "$tmp/kvmnet.sources" <<EOF
Types: deb
URIs: $BASE/apt
Suites: stable
Components: main
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/kvmnet.asc
EOF
    install -D -m 0644 "$tmp/kvmnet.sources" /etc/apt/sources.list.d/kvmnet.sources
)
```

### 安装跟踪包

刷新索引，确认候选版本来自 `https://luftsch1.github.io/linux-kernel-bbrv3-server/apt` 的 `stable/main`。公钥校验或索引更新失败时请停止。

```sh
apt-get update --error-on=any
apt-cache policy luft-linux-bbrv3-server
```

安装跟踪包，APT 会自动安装对应的 `linux-image-<ABI>`。[`--no-remove`](https://manpages.debian.org/trixie/apt/apt-get.8.en.html#OPTIONS) 在需要移除现有包时中止安装。

```sh
apt-get --no-remove install luft-linux-bbrv3-server
kvmnet status
```

首次安装时，[包钩子](#启动钩子与包信息)生成 initramfs，记录原厂内核变体并设置 GRUB 默认项。安装成功后，确认 `selected` 与 `installed` 相同，`fallback` 指向可启动的原厂内核。此时 `running` 仍是原厂内核。若安装失败或备用项缺失，请先[修复启动配置](recovery.md)，不要重启。

## 重启与更新

确认安装成功、默认项与备用项正确且控制台可用后，执行 `reboot`。重新登录后检查运行版本。

```sh
uname -r
kvmnet status
```

`running`、`installed` 和 `selected` 应相同，`fallback` 应为发行版内核。核对[网络设置](kernel.md)。

后续使用 APT 更新。新 ABI 对应新的镜像包，[`--with-new-pkgs`](https://manpages.debian.org/trixie/apt/apt-get.8.en.html#OPTIONS) 允许 APT 安装新增依赖。先模拟升级，核对新增的镜像及已订阅的 GPU 驱动。

```sh
apt-get update --error-on=any
apt-get -s upgrade --with-new-pkgs
```

确认清单后运行 `apt-get upgrade --with-new-pkgs`。安装了新内核时，复查 `kvmnet status` 再安排重启。

发行版仍由原有 APT 仓库提供更新。保留原厂跟踪包，例如 `linux-image-cloud-amd64` 或 `linux-generic`。软件包不会自行升级或删除旧内核。清理前核对 APT 的操作清单，保留正在运行的内核、尚待验证的镜像和可用的原厂备用内核及其模块。

## 使用 Release 安装器（可选）

已按上文安装的用户可跳过本节。脚本会检查启动环境、添加软件源、安装跟踪包并选择默认内核。

确保已安装 `ca-certificates` 和 `curl`。从[同一版 Release](https://github.com/LUFTSCH1/linux-kernel-bbrv3-server/releases/latest) 下载 `install.sh` 和 `verification.tar`，按[验签指南](signing.md#验证下载)验证。在下载目录执行以下命令，`PIN` 使用[软件源首页](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)的 `archive.asc` 文件 SHA-256。

```sh
BASE=https://luftsch1.github.io/linux-kernel-bbrv3-server
PIN=REPLACE_WITH_ARCHIVE_ASC_SHA256
sh ./install.sh "$BASE" "$PIN"
kvmnet status
```

如果使用可信的项目检出，在仓库根目录将 `./install.sh` 换成 `setup/install.sh`。安装后按[重启与更新](#重启与更新)核对启动项。

普通安装不包含显卡驱动。计算节点可按需加上 [AMD 的 `--amdgpu`](amdgpu.md) 或 [NVIDIA 的 `--nvidia=版本号`](nvidia.md)，两个选项可同时使用。

## 启动钩子与包信息

镜像包按 [Debian 内核手册](https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks) 调用系统钩子。Debian 13 由 [linux-run-hooks](https://manpages.debian.org/trixie/linux-base/linux-run-hooks.1.en.html#DESCRIPTION) 处理 `/etc/kernel` 和 `/usr/share/kernel`。缺少该工具时，按 [Ubuntu 24.04 的单目录接口](https://manpages.ubuntu.com/manpages/noble/man8/run-parts.8.html#synopsis) 调用 `/etc/kernel` 下对应阶段的钩子。

镜像包在配置和卸载时调用 [linux-update-symlinks](https://manpages.debian.org/trixie/linux-base/linux-update-symlinks.1.en.html#DESCRIPTION)，由系统维护内核和 initramfs 的主链接及 `.old` 链接。链接位置和是否启用由 `/etc/kernel-img.conf` 控制。确认下次启动项时请以 GRUB 菜单为准。

安装或更新跟踪包以及更新原厂内核时，[dpkg 触发器](https://manpages.debian.org/trixie/dpkg-dev/deb-triggers.5.en.html#interest-noawait) 等待镜像配置和 `zz-update-grub` 完成。跟踪包核对项目内核、同一变体的最新原厂内核和两份 initramfs。已订阅 GPU 驱动时还会校验新 ABI 的模块。

`/etc/grub.d/09_kvmnet` 按菜单路径设置默认项，保留 [grub-reboot 的单次选择](https://manpages.debian.org/trixie/grub2-common/grub-reboot.8.en.html)。现有菜单和钩子符合要求时直接沿用。需要切换时，先在临时目录生成菜单，确认默认项和备用项均可定位后再替换。

重启前确认 APT 已处理完触发器。若配置中断，排除错误后运行 `dpkg --configure -a`，再用 `kvmnet status` 核对 `selected`、`installed` 和 `fallback`。执行 `kvmnet restore` 后，只要项目生成的 GRUB 钩子仍启用，更新时就会把默认项指向同一变体的最新原厂内核。

跟踪包的 `/etc/kernel/postinst.d/kvmnet` 由 dpkg 作为配置文件管理。本地改过此文件的系统升级时可能需要确认差异。镜像、驱动和跟踪包的来源与变更记录位于各自的 `/usr/share/doc/包名/` 目录。

[启动失败或卸载](recovery.md) · [维护自己的仓库](release.md) · [首页](../README.md)
