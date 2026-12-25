# Debian 与 Ubuntu

## 仓库安装

适用于 amd64 和 arm64，使用 GRUB 2 和 initramfs-tools。首次安装前从发行版内核启动，确认独立的 `/boot` 已挂载、Secure Boot 已关闭、控制台能选择备用内核。[检查驱动与空间](#系统要求)

首次安装要求 [DKMS 登记为空](../reference/drivers.md#如何核对自己的机器)。如果已经遇到 `DKMS detected`，先[检查安装状态](recovery.md#首次安装时提示-dkms-detected)。

以 root 身份执行以下命令。提示输入 `archive.asc SHA-256` 时，粘贴[公钥页](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)上 `archive.asc` 的 **文件 SHA-256**（64 位十六进制）。[首次信任](verify.md#首次信任)

```sh
(
set -eu
umask 022
registrations=
modules=
if [ -d /var/lib/dkms ]; then registrations=$(find /var/lib/dkms -name dkms.conf -print); fi
if command -v dkms >/dev/null; then modules=$(dkms status </dev/null); fi
if [ -n "$registrations$modules" ]; then
    printf 'DKMS detected. Keep the distribution kernel.\n%s\n%s\n' "$registrations" "$modules" >&2
    exit 1
fi
arch=$(dpkg --print-architecture)
case "$arch" in amd64|arm64) ;; *) echo 'Unsupported dpkg architecture.' >&2; exit 1 ;; esac
BASE=https://luftsch1.github.io/linux-kernel-bbrv3-server
apt-get update --error-on=any
apt-get --no-remove install ca-certificates curl

printf 'archive.asc SHA-256: '
read -r PIN
[ "${#PIN}" -eq 64 ] || { echo 'Expected a 64-digit SHA-256.' >&2; exit 1; }
case "$PIN" in *[!0-9A-Fa-f]*) echo 'Invalid SHA-256.' >&2; exit 1 ;; esac
key=$(mktemp)
trap 'rm -f "$key"' EXIT
curl --disable -fsSL --proto '=https' --connect-timeout 15 --max-time 60 --retry 3 "$BASE/keys/archive.asc" -o "$key"
printf '%s  %s\n' "$PIN" "$key" | sha256sum -c -
install -Dm644 "$key" /etc/apt/keyrings/kvmnet.asc
mkdir -p /etc/apt/sources.list.d
cat > /etc/apt/sources.list.d/kvmnet.sources <<EOF
Types: deb
URIs: $BASE/apt
Suites: stable
Components: main
Architectures: $arch
Signed-By: /etc/apt/keyrings/kvmnet.asc
EOF

apt-get update --error-on=any
apt-get --no-remove install luft-linux-bbrv3-server
kvmnet status
)
```

**已添加软件源**时，直接运行 `apt-get update --error-on=any && apt-get --no-remove install luft-linux-bbrv3-server`。跟踪包会拉取对应的 `linux-image-<ABI>` 并设置 GRUB 默认项。

## 重启与验证

运行 `kvmnet status`，确认 `selected` 与 `installed` 一致，`fallback` 指向可启动的发行版内核。此时 `running` 仍是原内核。若安装报错或备用项缺失，先[修复启动配置](recovery.md)。

确认无误后执行 `reboot`。重新登录后运行以下命令，`running`、`installed` 和 `selected` 应一致。

```sh
uname -r
kvmnet status
```

## 更新

```sh
apt-get update --error-on=any &&
apt-get upgrade --with-new-pkgs
```

新 ABI 需要新的镜像包。[`--with-new-pkgs`](https://manpages.debian.org/trixie/apt/apt-get.8.en.html#OPTIONS) 允许新增依赖。确认清单中包含所需的镜像和已选装的驱动。升级后按[重启与验证](#重启与验证)检查。

保留发行版跟踪包，如 `linux-image-cloud-amd64` 或 `linux-generic`。清理旧包前，保留正在运行的内核、待验证的新内核、可启动的发行版内核及各自的模块。

## 其他安装方式

- 需要自动检查启动环境时，可用 [Release 安装器](verify.md#使用-release-安装器)。
- 计算节点可选装 [NVIDIA](nvidia.md) 或 [AMD](amdgpu.md) 驱动。
- 无法访问软件源时，从 [Release](https://github.com/LUFTSCH1/linux-kernel-bbrv3-server/releases/latest) 下载同一架构的 DEB 基础包并[验签](verify.md#验证下载)。

## 系统要求

支持 KVM 和[硬件匹配的独立服务器](../reference/kernel.md#独立服务器)，根文件系统可用 ext4、XFS 或 Btrfs。核对[模块与驱动](../reference/drivers.md)，根分区至少留出 160 MiB，`/boot` 至少留出 64 MiB。按现有 initramfs 大小增加余量。[测试的发行版](../maintainers/release.md#软件源测试范围)

Debian 和 Ubuntu 都使用本项目的 `stable/main`。[deb822](https://manpages.debian.org/trixie/apt/sources.list.5.en.html#DEB822-STYLE_FORMAT) 中的 [`Signed-By`](https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#USER_CONFIGURATION) 将公钥限定在这个源。运行 `apt-cache policy luft-linux-bbrv3-server` 可核对候选版本与来源。[`--error-on=any` 和 `--no-remove`](https://manpages.debian.org/trixie/apt/apt-get.8.en.html#OPTIONS) 分别在索引更新失败和安装需要移除其他包时中止操作。

## 启动钩子与包信息

在能找到当前启动镜像、尚无项目启动策略的主机上，DEB 在 [解包前](https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-unpackphase)检查 DKMS。发现登记记录时，中止安装并保留原启动项。仅安装 `dkms` 工具不影响安装。

镜像包按 [Debian 内核手册](https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks) 调用系统钩子。Debian 13 由 [linux-run-hooks](https://manpages.debian.org/trixie/linux-base/linux-run-hooks.1.en.html#DESCRIPTION) 处理 `/etc/kernel` 和 `/usr/share/kernel`。缺少该工具时，按 [Ubuntu 24.04 的单目录接口](https://manpages.ubuntu.com/manpages/noble/man8/run-parts.8.html#synopsis) 调用 `/etc/kernel` 下对应阶段的钩子。

镜像包保留 Kbuild 的 `modules.order`、`modules.builtin` 和 `modules.builtin.modinfo`。目标机在配置镜像或增删驱动时运行 [depmod](https://manpages.debian.org/trixie/kmod/depmod.8.en.html#DESCRIPTION) 生成索引。仅解包时没有 `modules.dep`。彻底清除镜像时只删除该 ABI 的已知索引，保留本地添加的模块。

镜像包在配置和卸载时调用 [linux-update-symlinks](https://manpages.debian.org/trixie/linux-base/linux-update-symlinks.1.en.html#DESCRIPTION)，由系统维护内核和 initramfs 的主链接及 `.old` 链接。链接位置和是否启用由 `/etc/kernel-img.conf` 控制。确认下次启动项时请以 GRUB 菜单为准。

安装或更新跟踪包以及更新原厂内核时，[dpkg 触发器](https://manpages.debian.org/trixie/dpkg-dev/deb-triggers.5.en.html#interest-noawait) 等待镜像配置和 `zz-update-grub` 完成。跟踪包核对项目内核、同一变体的最新原厂内核和两份 initramfs。已订阅 GPU 驱动时还会校验新 ABI 的模块。

`/etc/grub.d/09_kvmnet` 按菜单路径设置默认项，保留 [grub-reboot 的单次选择](https://manpages.debian.org/trixie/grub2-common/grub-reboot.8.en.html)。现有菜单和钩子符合要求时直接沿用。需要切换时，先在临时目录生成菜单，确认默认项和备用项均可定位后再替换。

重启前确认 APT 已处理完触发器。若配置中断，排除错误后运行 `dpkg --configure -a`，再用 `kvmnet status` 核对 `selected`、`installed` 和 `fallback`。执行 `kvmnet restore` 后，只要项目生成的 GRUB 钩子仍启用，更新时就会把默认项指向同一变体的最新原厂内核。

跟踪包的 `/etc/kernel/postinst.d/kvmnet` 由 dpkg 作为配置文件管理。本地改过此文件的系统升级时可能需要确认差异。镜像、驱动和跟踪包的来源与变更记录位于各自的 `/usr/share/doc/包名/` 目录。

[网络设置](../reference/kernel.md) · [启动失败或卸载](recovery.md) · [维护自己的仓库](../maintainers/release.md) · [首页](../../README.md)
