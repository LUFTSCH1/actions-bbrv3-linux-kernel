# Alpine Linux

## 仓库安装

适用于 Alpine 3.23 起的 x86_64 和 aarch64 磁盘安装，使用 apk-tools 3，引导器为 Extlinux 或 GRUB 2。最多 8 个逻辑 CPU，无显卡驱动。首次安装前从 `linux-virt` 或 `linux-lts` 启动，确认控制台能选择备用内核，已关闭 Secure Boot，且已启用 mkinitfs 触发器。[检查驱动与空间](#系统要求)

[apk 的安装前脚本报错后仍可继续解包](https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/database.c#L2710-L2715)。下面的命令在 `apk add` 前检查 [DKMS 登记](../reference/drivers.md#如何核对自己的机器)、[备用内核](#系统要求)和 [mkinitfs 触发器](https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L3-L9)。

以 root 身份执行以下命令。提示输入 `kvmnet.ec.pub SHA-256` 时，粘贴[公钥页](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)上 `kvmnet.ec.pub` 的 **文件 SHA-256**（64 位十六进制）。[首次信任](verify.md#首次信任)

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
if [ -f /etc/mkinitfs/mkinitfs.conf ]; then
    disabled=$(set +u; . /etc/mkinitfs/mkinitfs.conf >/dev/null; printf %s "${disable_trigger:-}")
    case "$disabled" in
        yes|YES|true|TRUE|1) echo 'Enable the mkinitfs trigger before installing.' >&2; exit 1 ;;
    esac
fi
running=$(uname -r)
case "$running" in
    *-virt|*-lts) fallback=${running##*-} ;;
    *) echo 'Boot linux-virt or linux-lts first.' >&2; exit 1 ;;
esac
status=$(apk query --installed --fields status "linux-$fallback")
test "$status" = 'Status: installed'
test -s "/boot/vmlinuz-$fallback"
test -s "/boot/initramfs-$fallback"
BASE=https://luftsch1.github.io/linux-kernel-bbrv3-server
apk add --no-cache ca-certificates curl

printf 'kvmnet.ec.pub SHA-256: '
read -r PIN
[ "${#PIN}" -eq 64 ] || { echo 'Expected a 64-digit SHA-256.' >&2; exit 1; }
case "$PIN" in *[!0-9A-Fa-f]*) echo 'Invalid SHA-256.' >&2; exit 1 ;; esac
key=$(mktemp)
trap 'rm -f "$key"' EXIT
curl --disable -fsSL --proto '=https' --connect-timeout 15 --max-time 60 --retry 3 "$BASE/keys/kvmnet.ec.pub" -o "$key"
printf '%s  %s\n' "$PIN" "$key" | sha256sum -c -
mkdir -p /etc/apk/keys /etc/apk/repositories.d
cp "$key" /etc/apk/keys/kvmnet.ec.pub
chmod 644 /etc/apk/keys/kvmnet.ec.pub
repo=/etc/apk/repositories.d/kvmnet.list
printf 'v3 @kvmnet %s/apk\n' "$BASE" > "$repo"

apk --repositories-file "$repo" --force-refresh update
apk --no-cache-packages add --upgrade luft-linux-bbrv3-server@kvmnet
kvmnet status
)
```

**已添加软件源**且已完成上述检查时，运行 `apk add luft-linux-bbrv3-server@kvmnet`。保留 [`@kvmnet` 标签](https://man.archlinux.org/man/extra/apk-tools/apk-repositories.5.en#FILE_FORMAT)，使 apk 只按需从此源选包。APK v3 用 ECDSA P-384 验证索引和软件包，[公钥目录](https://man.archlinux.org/man/extra/apk-tools/apk-keys.5.en#DESCRIPTION)由整个系统信任。

## 重启与验证

**先检查安装日志。** [apk 可能在钩子报错后仍返回成功](https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/commit.c#L503-L544)。若 mkinitfs 或项目钩子报错，先[修复启动项](#修复启动项)，不要重启。

用 `kvmnet status` 确认 `selected` 与 `installed` 一致，`fallback` 是原厂内核变体。检查[引导菜单](#检查引导菜单)以及两套镜像和 initramfs。

```sh
ls -lh /boot/vmlinuz-* /boot/initramfs-*
```

确认无误后执行 `reboot`。重新登录后运行以下命令，`running`、`installed` 和 `selected` 应一致。

```sh
kvmnet status
apk policy luft-linux-bbrv3-server
```

## 更新

```sh
apk update &&
apk upgrade
```

仅更新项目内核可执行 `apk add --upgrade luft-linux-bbrv3-server@kvmnet`。保留 `/etc/apk/world` 中的 `luft-linux-bbrv3-server@kvmnet`。用 [`apk policy luft-linux-bbrv3-server`](https://man.archlinux.org/man/apk-policy.8.en) 检查版本和来源。

升级前检查 `/etc/kvmnet/original` 对应的原厂包、镜像和 initramfs，确认 `/etc/mkinitfs/mkinitfs.conf` 中的触发器仍启用。升级会原地替换项目内核和模块，旧内核尚未加载的模块可能已不可用。升级后按[重启与验证](#重启与验证)检查，尽快安排重启。

## 其他安装方式

- 需要自动检查启动环境时，可用 [Release 安装器](verify.md#使用-release-安装器)。
- 无法访问软件源时，从 [Release](https://github.com/LUFTSCH1/linux-kernel-bbrv3-server/releases/latest) 下载同一架构的 APK 基础包并[验签](verify.md#验证下载)。

## 系统要求

- 首次安装会记录当前内核变体，后续保留该变体作为备用。例如，从 `linux-virt` 安装就要保留该包及非空的 `/boot/vmlinuz-virt` 和 `/boot/initramfs-virt`。另装 `linux-lts` 后仍须保留 `linux-virt`。
- 可用根文件系统包括 ext4 和 XFS。小内存配置去掉了 Btrfs、软件 RAID 与 SquashFS。diskless、USB 根盘及依赖外部模块的系统不适用。
- 根分区至少留出 64 MiB，`/boot` 至少留出 32 MiB。另计现有 initramfs、缓存、临时文件和业务数据。尤其需要检查原始 ARM64 Image 大小。
- 192 MiB 是 QEMU 测试的客户机内存。安装包解压、mkinitfs、守护进程与连接跟踪都会消耗额外内存。首次更新时保留控制台，暂停高耗内存任务，检查 `df -h`、`free -m` 与 `/tmp` 所在文件系统。

模块用 gzip 压缩，保留[内核加密加速](../reference/kernel.md#网络与加密)。核对[模块与驱动](../reference/drivers.md)及[测试的发行版](../maintainers/release.md#软件源测试范围)。

**Alpine 轻量版不提供 NVIDIA 和 AMD 显卡驱动。** 两种架构都关闭 `CONFIG_DRM`，省去 NVIDIA、AMDGPU 和 KFD，保留通用帧缓冲和串口控制台。安装器拒绝 `--nvidia=版本号` 与 `--amdgpu`。GPU 节点可选 DEB 或 RPM，参见 [NVIDIA](nvidia.md) 和 [AMD](amdgpu.md)。

## 检查引导菜单

GRUB 选择与镜像和 initramfs 匹配的启动项。Extlinux 根据 `/usr/share/kernel/kvmnet/kernel.release` 生成 `LABEL kvmnet`。软件包在 `/etc/update-extlinux.conf` 设置 `default=kvmnet`。使用菜单时，`/boot/extlinux.conf` 的顶层 `DEFAULT` 仍指向 `menu.c32` 或 `vesamenu.c32`。确认 `MENU DEFAULT` 位于目标标签下，项目和原厂条目各有匹配的 `LINUX` 与 `INITRD`。

用待启动版本检查引导元数据。升级后，`uname -r` 仍显示正在运行的旧版本。

```sh
abi=$(cat /usr/share/kernel/kvmnet/kernel.release) &&
test -n "$abi" &&
grep -Fx -- '-kvmnet' "/lib/modules/$abi/kernel-suffix" &&
grep -Fx -- '-kvmnet' "/lib/modules/$abi/initramfs-suffix" &&
test -s /boot/initramfs-kvmnet
```

Extlinux 根据 `/etc/update-extlinux.conf` 的 `default=kvmnet` [重新生成菜单](https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L182-L213)，GRUB 使用 `/etc/grub.d/09_kvmnet`。两个引导器都使用固定的内核变体名 `kvmnet`。发行版触发器生成的菜单已匹配默认项、备用项及各自的 initramfs 时，项目钩子会沿用现有菜单。

`uname -r` 以 `-luft-linux-bbrv3-server-<12 位摘要>-kvmnet` 结尾。[mkinitfs 触发脚本](https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L12-L46) 读取模块目录中的 `kernel-suffix`，固定写入 `/boot/initramfs-kvmnet`。安装、更新和卸载都由发行版触发器处理。`initramfs-suffix` 在生成镜像前写入。

包内的 [post-commit 钩子](https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/commit.c#L504-L509) 在发行版触发器结束后检查项目包、mkinitfs、当前 ABI 的标记和启动文件。同一 ABI 的 initramfs 重建也会触发检查。检查通过且 ABI 未变时，保留当前菜单。重建失败时，钩子会尝试切到包状态正常、启动文件齐全的原厂内核，修复后再选回项目内核。执行 `kvmnet restore` 明确回退后，升级和修复均保留回退选择。

## 修复启动项

用 `apk query --installed --fields name,status mkinitfs luft-linux-bbrv3-server` [检查包状态](https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-query.8.scd#L114-L120)。排除空间或配置问题，确认触发器已启用，再执行 `apk fix mkinitfs`。此命令会重建所有已装内核的 initramfs。

临时回退后，当前 ABI 的 `initramfs-suffix` 修改时间必须晚于 `/etc/kvmnet/selected` 的回退记录。禁用触发器时，`apk fix` 可以成功结束并清除错误标记，旧 initramfs 仍在磁盘上。时间相同或系统时钟回拨时，保留原厂默认项，校准时间后再次执行 `apk fix mkinitfs`。

确认命令成功，按上文核对项目和原厂两套文件。用 `kvmnet status` 检查 `selected` 和 `installed` 是否一致，并复查实际菜单。若首次使用安装脚本时中断，重跑安装脚本。

## 使用 Podman

重启后先检查 `/sys/fs/cgroup/cgroup.controllers`。如果文件不存在，按 [Alpine 的 Podman 安装提示](https://github.com/alpinelinux/aports/blob/3.24-stable/community/podman/podman.post-install) 挂载控制组，再检查可用的控制器。

```sh
rc-service --ifnotstarted cgroups start
cat /sys/fs/cgroup/cgroup.controllers
```

需要每次启动都挂载时，执行 `rc-update add cgroups default`。使用无特权容器还需为运行用户配置 `/etc/subuid` 和 `/etc/subgid`。内核安装脚本不会修改这些设置。

[配置与网络](../reference/kernel.md) · [启动失败或卸载](recovery.md) · [维护自己的仓库](../maintainers/release.md) · [首页](../../README.md)
