# 回退与卸载

首次切换前保留服务商 VNC、串行控制台或救援系统。记录原厂内核版本、启动项和磁盘布局。脚本不会重启机器，也没有引导失败次数计数器。软件包只负责安装、引导和卸载。更新与旧版本清理由系统包管理器处理。

## 首次安装时提示 DKMS detected

以下步骤适用于 Debian 和 Ubuntu。**先不要重启**。镜像包可能已经更新 GRUB，而跟踪包尚未记录启动策略。此时 `kvmnet restore` 还没有可用的原厂内核记录。用 root 检查当前状态，保留原厂内核。

```sh
uname -r
dpkg --audit
dpkg-query -W -f='${db:Status-Abbrev} ${binary:Package}\n' luft-linux-bbrv3-server 'linux-image-*'
```

如果在解包前中止，两个项目包都未装入，且 [`dpkg --audit`](https://manpages.debian.org/trixie/dpkg/dpkg.1.en.html#ACTIONS) 没有输出，无需卸载。

如果跟踪包为 `iF`、项目镜像为 `ii`，先确认正在运行发行版内核，再从以下两种方式中选一种。已用项目内核启动时，先从控制台选择发行版内核。

### 保留 DKMS 模块

仍需外部模块或无法确定其用途时，保留发行版内核和模块。[模拟移除](https://manpages.debian.org/trixie/apt/apt-get.8.en.html#OPTIONS)这次新增的两个项目包。

```sh
abi=$(cat /usr/lib/kvmnet/abi) &&
test -n "$abi" &&
apt-get -s purge luft-linux-bbrv3-server "linux-image-$abi"
```

确认 `abi` 是本次安装的项目版本，清单只移除这两个包，再在同一终端执行。若还涉及其他包，先停止并核对依赖。

```sh
apt-get purge luft-linux-bbrv3-server "linux-image-${abi:?}" &&
dpkg --audit &&
apt-get check
```

确认没有包管理错误，GRUB 默认项、内核和 initramfs 均对应发行版内核。不要为通过检查清空 `/var/lib/dkms`。

### 继续安装项目内核

仅当所有[已登记的模块](../reference/drivers.md#如何核对自己的机器)在当前和备用内核上都不再需要时，才考虑移除它们。检查启动配置和按需加载的任务，单看 `lsmod` 无法判断后续需求。

对由 APT 管理的模块，先用 `apt-get -s remove 模块包名` 核对计划。确认只移除目标模块包、保留原厂内核和 DKMS 工具，再用 `apt-get remove 模块包名` 执行。APT 可能在同一事务中继续配置跟踪包。

确认 `dkms status` 已无输出。如果跟踪包仍是 `iF`，执行 [`dpkg --configure luft-linux-bbrv3-server`](https://manpages.debian.org/trixie/dpkg/dpkg.1.en.html#ACTIONS)。确认 `dpkg --audit` 无输出、`apt-get check` 成功，再按[重启与验证](apt.md#重启与验证)核对两套启动项。

## 仍能登录

```sh
kvmnet status
kvmnet restore
```

以上命令需要 root。`restore` 按首次安装时记录的内核变体，选择已安装的最新原厂内核。检查启动菜单后手动重启。此后更新项目包和原厂内核都不会自动切回项目内核。在 Debian 和 Ubuntu 上，保持项目的 GRUB 钩子启用，默认项会随原厂内核更新。要再次默认启动项目内核，可运行 `kvmnet select`。

`kvmnet status` 中，`selected` 记录最近一次成功选择的项目版本或临时备用的内核变体。回退后不再显示 `selected`。手动修改过引导菜单时，以引导器的实际配置为准。

## 无法通过 SSH 登录

通过服务商控制台重启，在 GRUB 的高级选项、BLS 菜单或 Extlinux 中选择原厂内核。首次安装时记录的 ABI 存在 `/etc/kvmnet/original`。它用于识别内核变体，原版本可能已被后续的发行版更新替代。登录后先执行 `kvmnet restore`。

只能进入救援系统时，按实际磁盘布局挂载根、独立 `/boot` 和 ESP，绑定 `/dev`、`/proc`、`/sys` 与 `/run` 后进入 chroot。检查目标系统的 `/boot` 目录和原厂 initramfs。移除 `/etc/kvmnet/selected`，停止自动选择。在 GRUB 系统停用 `/etc/grub.d/09_kvmnet` 并重新生成菜单，在 BLS 系统用 `grubby --set-default=/boot/vmlinuz-实际版本`，在 Extlinux 系统把 `/etc/update-extlinux.conf` 中的 `default` 改回 `virt` 或 `lts` 并运行 `update-extlinux`。救援环境中的 `uname -r` 不能用来确定目标系统正在使用哪个包。

## 确认回退后卸载

**先执行 `uname -r`，确认已经从发行版内核启动。** 以下命令在目标系统以 root 执行。逐项检查列出的项目内核，删除时使用查到的完整包名。保留发行版跟踪包与内核。不要用通配符直接卸载内核。

安装过 GPU 模块的节点先移除项目跟踪包，再按完整包名移除对应的版本化模块。DNF 使用 `remove --noautoremove`。保留原厂内核、固件和用户态库。

| 驱动 | 跟踪包 | DEB 模块 | RPM 模块 |
| --- | --- | --- | --- |
| [AMD](amdgpu.md) | `luft-linux-bbrv3-server-amdgpu` | `linux-amdgpu-<ABI>` | `kvmnet-amdgpu-<ABI>` |
| [NVIDIA](nvidia.md) | `luft-linux-bbrv3-server-nvidia-<驱动版本>` | `linux-nvidia-<ABI>` | `kvmnet-nvidia-<ABI>` |

两种驱动共享 `linux-drm-<ABI>` 或 `kvmnet-drm-<ABI>`。仅在这个 ABI 的两个驱动包都已移除后删除共享包。

### Debian 与 Ubuntu

```sh
dpkg-query -W 'linux-image-*-luft-linux-bbrv3-server-*' &&
apt-get purge luft-linux-bbrv3-server
```

移除跟踪包后，GRUB 恢复系统默认规则，排在首位的镜像可能仍是项目内核。重启前用 `apt-get purge 完整包名` 删除上一步列出的项目镜像，检查最终菜单。[`remove` 保留配置](https://www.debian.org/doc/debian-policy/ch-files.html#behavior)，`purge` 清理项目状态和带管理标记的 `/etc/grub.d/09_kvmnet`。移除 `/etc/apt/sources.list.d/kvmnet.sources` 和 `/etc/apt/keyrings/kvmnet.asc` 后执行 `apt-get update`。

### Fedora 与 Rocky Linux

```sh
rpm -qa 'kvmnet-image-*' &&
dnf remove --noautoremove luft-linux-bbrv3-server
```

用 `dnf remove --noautoremove 完整包名` 逐个卸载项目镜像。跟踪包卸载时仅在默认项仍指向记录的项目镜像时切回原厂内核。检查 `grubby --default-kernel`。移除 `/etc/yum.repos.d/kvmnet.repo` 与 `/etc/pki/rpm-gpg/KVMNET`。已导入 RPM 数据库的公钥需另行按指纹确认归属，只在没有其他软件源使用时删除。

### Alpine Linux

[apk 在卸载前脚本失败后仍会删除文件](https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/database.c#L3224-L3233)。卸载前核对 `uname -r` 以 `-virt` 或 `-lts` 结尾，并确认[默认启动项](apk.md#检查引导菜单)指向该原厂内核。

```sh
(
set -eu
running=$(uname -r)
case "$running" in
    *-virt|*-lts) fallback=${running##*-} ;;
    *) echo 'Boot linux-virt or linux-lts first.' >&2; exit 1 ;;
esac
test ! -s /etc/kvmnet/selected || { echo 'Run kvmnet restore first.' >&2; exit 1; }
status=$(apk query --installed --fields status "linux-$fallback")
test "$status" = 'Status: installed'
test -s "/boot/vmlinuz-$fallback"
test -s "/boot/initramfs-$fallback"
apk del luft-linux-bbrv3-server
)
```

卸载时，Extlinux 的 `default=kvmnet` 会改回记录的原厂内核变体名，GRUB 的项目钩子随包清理。发行版的 `/boot` 触发器负责刷新菜单。如果禁用了触发器，重启前手动执行 `update-extlinux` 或 `update-grub`。核对菜单后移除 `/etc/apk/repositories.d/kvmnet.list` 和 `/etc/apk/keys/kvmnet.ec.pub`。

各平台卸载完成后，确认原厂镜像与 initramfs 成对存在，并核对下一次启动的默认项。

[首页](../../README.md) · [配置与验证](../reference/kernel.md)
