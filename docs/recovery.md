# 回退与卸载

首次切换前保留服务商 VNC、串行控制台或救援系统。记录原厂内核版本、启动项和磁盘布局。脚本不会重启机器，也没有引导失败次数计数器。只有新内核能启动并且定时维护实际运行后，旧版才会进入清理流程。

## 仍能登录

```sh
kvmnet status
kvmnet restore
```

以上命令需要 root。`restore` 停止项目自动维护，选择同风味的最新发行版内核。检查启动菜单后手动重启。此后更新项目包和原厂内核都不会自动切回项目内核。要再次默认启动项目内核，可运行 `kvmnet select`。要同时启用定时维护，可运行 `kvmnet enable`。

`kvmnet status` 中，`selected` 记录最近一次成功选择的项目版本或临时备用风味，`maintenance` 表示是否启用定时维护。回退后不再显示 `selected`。手动修改过引导菜单时，以引导器的实际配置为准。

## 无法通过 SSH 登录

通过服务商控制台重启，在 GRUB 的高级选项、BLS 菜单或 Extlinux 中选择原厂内核。首次安装时记录的 ABI 存在 `/etc/kvmnet/original`。它用于识别内核风味，原版本可能已被后续的发行版更新替代。登录后先执行 `kvmnet restore`。

只能进入救援系统时，按实际磁盘布局挂载根、独立 `/boot` 和 ESP，绑定 `/dev`、`/proc`、`/sys` 与 `/run` 后进入 chroot。检查目标系统的 `/boot` 目录和原厂 initramfs。移除 `/etc/kvmnet/selected` 和 `/etc/kvmnet/enabled`，停止自动选择和定时维护。在 GRUB 系统停用 `/etc/grub.d/09_kvmnet` 并重新生成菜单，在 BLS 系统用 `grubby --set-default=/boot/vmlinuz-实际版本`，在 Extlinux 系统把 `/etc/update-extlinux.conf` 中的 `default` 改回 `virt` 或 `lts` 并运行 `update-extlinux`。救援环境中的 `uname -r` 不能用来确定目标系统正在使用哪个包。

## 确认回退后卸载

**先执行 `uname -r`，确认已经从发行版内核启动。** 以下命令在目标系统以 root 执行。逐项检查列出的项目内核，删除时使用查到的完整包名。保留发行版跟踪包与内核。不要用通配符直接卸载内核。

安装过 GPU 模块的节点先移除项目跟踪包，再按完整包名移除对应的版本化模块。DNF 使用 `remove --noautoremove`。保留原厂内核、固件和用户态库。

| 驱动 | 跟踪包 | DEB 模块 | RPM 模块 |
| --- | --- | --- | --- |
| [AMD](amdgpu.md) | `linux-luft-cloud-bbrv3-amdgpu` | `linux-amdgpu-<ABI>` | `kvmnet-amdgpu-<ABI>` |
| [NVIDIA](nvidia.md) | `linux-luft-cloud-bbrv3-nvidia-<驱动版本>` | `linux-nvidia-<ABI>` | `kvmnet-nvidia-<ABI>` |

两种驱动共享 `linux-drm-<ABI>` 或 `kvmnet-drm-<ABI>`。仅在这个 ABI 的两个驱动包都已移除后删除共享包。

### Debian 与 Ubuntu

```sh
dpkg-query -W 'linux-image-*-luft-cloud-bbrv3-*'
apt-get purge linux-luft-cloud-bbrv3
```

用 `apt-get purge 完整包名` 删除上一步列出的项目镜像。检查 `/etc/grub.d/09_kvmnet` 含项目管理标记后移除该文件。移除 `/etc/apt/sources.list.d/kvmnet.sources` 和 `/etc/apt/keyrings/kvmnet.asc`，执行 `update-grub`、`apt-get update` 和 `systemctl daemon-reload`。

### Fedora 与 Rocky Linux

```sh
rpm -qa 'kvmnet-image-*'
dnf remove --noautoremove linux-luft-cloud-bbrv3
```

用 `dnf remove --noautoremove 完整包名` 逐个卸载项目镜像。检查 `grubby --default-kernel`。移除 `/etc/yum.repos.d/kvmnet.repo` 与 `/etc/pki/rpm-gpg/KVMNET`，执行 `systemctl daemon-reload`。已导入 RPM 数据库的公钥需另行按指纹确认归属，只在没有其他软件源使用时删除。

### Alpine Linux

```sh
apk del linux-luft-cloud-bbrv3
```

移除 `/etc/apk/repositories.d/kvmnet.list` 和 `/etc/apk/keys/kvmnet.ec.pub`。使用 GRUB 时移除带项目管理标记的 `/etc/grub.d/09_kvmnet`，再执行 `grub-mkconfig -o /boot/grub/grub.cfg`。使用 Extlinux 时确认 `default` 为原厂风味并执行 `update-extlinux`。其他周期任务可能共用 crond，应保留该服务。

各平台卸载完成后，可以清理 `/etc/kvmnet` 中的 `family`、`original`、`selected` 和 `enabled`。最后检查原厂启动项与 initramfs 成对存在。

[首页](../README.md) · [配置与验证](kernel.md)
