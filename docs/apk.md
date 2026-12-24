# Alpine Linux

适用于 Alpine 3.23 起、使用 apk-tools 3 的 x86_64 与 aarch64 磁盘安装系统。支持 Extlinux 或 GRUB 2。CI 使用最近两个稳定分支[验证软件源](release.md#软件源测试范围)。

每台机器最多 8 个逻辑 CPU。模块用 gzip 压缩。两种架构都保留[内核加密加速](kernel.md#网络与加密)，CPU 特性由宿主机决定。依赖 RAID 或特定网卡的机器请先核对[模块与驱动取舍](drivers.md)。

**本项目的 Alpine 内核不提供 NVIDIA 或 AMD 显卡驱动。** 为减小镜像和模块体积，两种架构均关闭 `CONFIG_DRM`，跳过 NVIDIA 显卡驱动、AMDGPU 和 KFD 的编译，保留通用帧缓冲和串口控制台。

安装脚本在 Alpine 上会拒绝 `--nvidia=版本号` 和 `--amdgpu`。需要 GPU 计算时，请使用 DEB 或 RPM，按 [NVIDIA](nvidia.md) 或 [AMD](amdgpu.md) 指南选装驱动。

## 安装前

- 从 `linux-virt` 或 `linux-lts` 启动。首次安装会记录当前内核变体，后续保留该变体作为备用。例如，从 `linux-virt` 安装就要保留该包及非空的 `/boot/vmlinuz-virt` 和 `/boot/initramfs-virt`。另装 `linux-lts` 不能替代它。
- 可用根文件系统包括 ext4 和 XFS。小内存配置去掉了 Btrfs、软件 RAID 与 SquashFS。diskless、USB 根盘及依赖外部模块的系统不适用。
- 根分区至少留出 64 MiB，`/boot` 至少留出 32 MiB。它们是脚本的最低检查值。另计现有 initramfs、缓存、临时文件和业务数据。尤其需要检查原始 ARM64 Image 大小。
- 192 MiB 是 QEMU 测试的客户机内存。安装包解压、mkinitfs、守护进程与连接跟踪都会消耗额外内存。首次更新时保留控制台，暂停高耗内存任务，检查 `df -h`、`free -m` 与 `/tmp` 所在文件系统。

## 安装与重启

已配好项目签名源的系统可直接运行 `apk add luft-linux-bbrv3-server@kvmnet`。软件包会记录原厂内核变体并选择项目内核。

以下命令在可信版本的项目根目录执行。若使用[验签后的 Release 附件](signing.md#验证下载)，将 `setup/install.sh` 换为 `./install.sh`。`BASE` 为 Pages 根地址。按[首次信任说明](signing.md#验证下载)核对[软件源首页](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)的 `kvmnet.ec.pub` 文件 SHA-256，将 64 位十六进制值填入 `PIN`。APK v3 使用 ECDSA P-384 验证包和索引。下载 Release 附件时可在另一台机器上[同时验证传统签名与后量子签名](signing.md)。

```sh
apk add --no-cache ca-certificates curl
apk --version
uname -r
BASE=https://luftsch1.github.io/linux-kernel-bbrv3-server
PIN=REPLACE_WITH_KVMNET_EC_PUB_SHA256
sh setup/install.sh "$BASE" "$PIN"
kvmnet status
ls -lh /boot/vmlinuz-* /boot/initramfs-*
```

安装后，公钥位于 `/etc/apk/keys/kvmnet.ec.pub`，带 `@kvmnet` 标签的 v3 源位于 `/etc/apk/repositories.d/kvmnet.list`。标签约束选包，apk 的公钥目录仍是全局信任区。安装脚本会刷新索引，避免换钥后继续读取旧签名。换钥时应先独立核对新公钥的摘要。

## 重启前检查

GRUB 选择与镜像和 initramfs 匹配的启动项。Extlinux 根据 `/usr/share/kernel/kvmnet/kernel.release` 生成 `LABEL kvmnet`。软件包在 `/etc/update-extlinux.conf` 设置 `default=kvmnet`。使用菜单时，`/boot/extlinux.conf` 的顶层 `DEFAULT` 仍指向 `menu.c32` 或 `vesamenu.c32`。确认 `MENU DEFAULT` 位于目标标签下，项目和原厂条目各有匹配的 `LINUX` 与 `INITRD`。

用待启动版本检查引导元数据。升级后，`uname -r` 仍显示正在运行的旧版本。

```sh
abi=$(cat /usr/share/kernel/kvmnet/kernel.release)
grep -Fx -- '-kvmnet' "/lib/modules/$abi/kernel-suffix"
grep -Fx -- '-kvmnet' "/lib/modules/$abi/initramfs-suffix"
test -s /boot/initramfs-kvmnet
```

确认备用项可用后执行 `reboot`。重新登录后检查以下结果。

```sh
kvmnet status
apk policy luft-linux-bbrv3-server
```

## 使用 Podman

重启后先检查 `/sys/fs/cgroup/cgroup.controllers`。如果文件不存在，按 [Alpine 的 Podman 安装提示](https://github.com/alpinelinux/aports/blob/3.24-stable/community/podman/podman.post-install) 挂载控制组，再检查可用的控制器。

```sh
rc-service --ifnotstarted cgroups start
cat /sys/fs/cgroup/cgroup.controllers
```

需要每次启动都挂载时，执行 `rc-update add cgroups default`。使用无特权容器还需为运行用户配置 `/etc/subuid` 和 `/etc/subgid`。内核安装脚本不会修改这些设置。

## 更新

执行 `apk update` 和 [`apk policy luft-linux-bbrv3-server`](https://man.archlinux.org/man/apk-policy.8.en)，核对候选版本及来源。保留 `/etc/apk/world` 中的 `luft-linux-bbrv3-server@kvmnet` 约束，后续由 apk 处理更新。

运行 `apk upgrade` 前，根据 `/etc/kvmnet/original` 识别原厂内核变体，确认原厂内核包、镜像和 initramfs 齐全。检查 `/etc/mkinitfs/mkinitfs.conf` 中的触发器仍然启用。单独更新项目包可用 `apk add --upgrade luft-linux-bbrv3-server@kvmnet`。

Extlinux 根据 `/etc/update-extlinux.conf` 的 `default=kvmnet` [重新生成菜单](https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L182-L213)，GRUB 使用 `/etc/grub.d/09_kvmnet`。两个引导器都使用固定的内核变体名 `kvmnet`。发行版触发器生成的菜单已匹配默认项、备用项及各自的 initramfs 时，项目钩子会沿用现有菜单。更新后按上文检查两套启动项。

`uname -r` 以 `-luft-linux-bbrv3-server-<12 位摘要>-kvmnet` 结尾。[mkinitfs 触发脚本](https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L12-L46) 读取模块目录中的 `kernel-suffix`，固定写入 `/boot/initramfs-kvmnet`。安装、更新和卸载都由发行版触发器处理。`initramfs-suffix` 在生成镜像前写入。

包内的 [post-commit 钩子](https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/commit.c#L504-L509) 在发行版触发器结束后检查包状态、当前 ABI 的标记和两套启动文件。项目升级会原地替换镜像。如果新 initramfs 生成失败，钩子会尝试将默认项切到原厂内核，修复后再选回项目内核。执行 `kvmnet restore` 明确回退后，升级不再自动切回。

`apk` [可能在 `post-commit` 报错后仍返回成功](https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/commit.c#L503-L544)。若看到钩子报错，或 `mkinitfs` 触发器失败，不要重启。先排除空间或配置问题，再执行 `apk fix mkinitfs`，留意它会重建所有已装内核的 initramfs。确认命令成功，按上文核对项目和原厂两套文件。用 `kvmnet status` 检查 `selected` 和 `installed` 是否一致，并复查实际菜单。若首次使用安装脚本时中断，重跑安装脚本。

同名包滚动替换 `vmlinuz-kvmnet`、`initramfs-kvmnet` 和模块目录。升级后旧内核可继续运行，尚未加载的旧版模块可能已不可用。应尽快安排重启。引导所需的 VirtIO 和常用根文件系统已编进内核。若同时装有 `linux-virt` 和 `linux-lts`，脚本会保留这两种内核变体。

[配置与网络](kernel.md) · [启动失败或卸载](recovery.md) · [维护自己的仓库](release.md) · [首页](../README.md)
