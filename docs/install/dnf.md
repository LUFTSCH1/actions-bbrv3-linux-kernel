# Fedora 与 Rocky Linux

## 仓库安装

适用于 x86_64 和 aarch64，使用 GRUB 2、BLS 和 grubby。首次安装前从发行版 `kernel-core` 启动，确认独立的 `/boot` 已挂载、Secure Boot 已关闭、控制台能选择备用内核。依赖第三方 kmod 或 DKMS 的系统请保留原厂内核。[检查驱动与空间](#系统要求)

DNF 4 和 DNF 5 使用同一份配置。以 root 身份执行以下命令。提示输入 `archive.asc SHA-256` 时，粘贴[公钥页](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)上 `archive.asc` 的 **文件 SHA-256**（64 位十六进制）。DNF 可能两次提示导入公钥，分别用于元数据和软件包。每次都要核对完整指纹。[首次信任](verify.md#首次信任)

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
BASE=https://luftsch1.github.io/linux-kernel-bbrv3-server
dnf install ca-certificates grubby dracut
command -v curl >/dev/null || dnf install curl
default=$(grubby --default-kernel)
test -s "$default"

printf 'archive.asc SHA-256: '
read -r PIN
[ "${#PIN}" -eq 64 ] || { echo 'Expected a 64-digit SHA-256.' >&2; exit 1; }
case "$PIN" in *[!0-9A-Fa-f]*) echo 'Invalid SHA-256.' >&2; exit 1 ;; esac
key=$(mktemp)
trap 'rm -f "$key"' EXIT
curl --disable -fsSL --proto '=https' --connect-timeout 15 --max-time 60 --retry 3 "$BASE/keys/archive.asc" -o "$key"
printf '%s  %s\n' "$PIN" "$key" | sha256sum -c -
install -Dm644 "$key" /etc/pki/rpm-gpg/KVMNET
mkdir -p /etc/yum.repos.d
cat > /etc/yum.repos.d/kvmnet.repo <<EOF
[kvmnet]
name=linux-kernel-bbrv3-server
baseurl=$BASE/rpm/\$basearch
enabled=1
gpgcheck=1
repo_gpgcheck=1
gpgkey=file:///etc/pki/rpm-gpg/KVMNET
includepkgs=luft-linux-bbrv3-server,luft-linux-bbrv3-server-nvidia-*,luft-linux-bbrv3-server-amdgpu,kvmnet-image-*,kvmnet-drm-*,kvmnet-nvidia-*,kvmnet-amdgpu-*
metadata_expire=1h
EOF

dnf --refresh --setopt=kvmnet.skip_if_unavailable=false --best install luft-linux-bbrv3-server
kvmnet status
grubby --default-kernel
)
```

**已添加软件源**时，直接运行 `dnf --refresh --setopt=kvmnet.skip_if_unavailable=false --best install luft-linux-bbrv3-server`。

## 重启与验证

检查 `kvmnet status` 与 `grubby --default-kernel`。`selected` 应与 `installed` 一致，默认路径应为 `/boot/vmlinuz-<installed>`。用 `grubby --info=ALL` 确认该内核与 `fallback` 所指的发行版内核都有匹配的 initramfs。若登记失败，先[修复启动项](#修复启动项)。

确认无误后执行 `systemctl reboot`。重新登录后运行以下命令，`running`、`installed` 和 `selected` 应一致。

```sh
kvmnet status
getenforce
rpm -q luft-linux-bbrv3-server kernel-core
```

## 更新

```sh
dnf upgrade --refresh --setopt=kvmnet.skip_if_unavailable=false
```

安装与更新命令要求项目源[刷新成功](https://dnf5.readthedocs.io/en/latest/dnf5.conf.5.html#skip-if-unavailable-options-label)，仅对本次命令生效。确认已选装的 GPU 驱动与内核一起更新。升级后按[重启与验证](#重启与验证)检查。发行版内核沿用 DNF 的 `installonly_limit`。项目镜像按 ABI 单独命名，清理时保留正在运行的内核、待验证的新内核、可启动的发行版内核及各自的模块。

只检查更新可用 [DNF 4 的 `dnf --refresh check-update luft-linux-bbrv3-server`](https://dnf.readthedocs.io/en/latest/command_ref.html#check-update-command) 或 [DNF 5 的 `dnf5 --refresh check-upgrade luft-linux-bbrv3-server`](https://dnf5.readthedocs.io/en/latest/commands/check-upgrade.8.html)。退出码 100 表示有更新，0 表示没有更新。

## 其他安装方式

- 需要自动检查启动环境时，可用 [Release 安装器](verify.md#使用-release-安装器)。
- 计算节点可选装 [NVIDIA](nvidia.md) 或 [AMD](amdgpu.md) 驱动。
- 无法访问软件源时，从 [Release](https://github.com/LUFTSCH1/linux-kernel-bbrv3-server/releases/latest) 下载同一架构的 RPM 基础包并[验签](verify.md#验证下载)。

## 系统要求

支持 KVM 和[硬件匹配的独立服务器](../reference/kernel.md#独立服务器)，使用 kernel-install 和 dracut。保留 SELinux 与 Btrfs。rpm-ostree、UKI 和厂商托管引导不适用。核对[模块与驱动](../reference/drivers.md)，根分区至少留出 160 MiB，`/boot` 至少留出 64 MiB。另计 dracut 与 DNF 缓存。[测试的发行版](../maintainers/release.md#软件源测试范围)

[DNF 4](https://dnf.readthedocs.io/en/latest/conf_ref.html#repo-gpgcheck-label) 和 [DNF 5](https://dnf5.readthedocs.io/en/latest/dnf5.conf.5.html#repo-gpgcheck-options-label) 分别校验软件包与仓库元数据。保留命令中 `\$basearch` 的反斜杠，让 [DNF 按架构选源](https://dnf.readthedocs.io/en/latest/conf_ref.html#variable-basearch-label)。`includepkgs` 仅允许项目内核、可选 GPU 模块和各自的跟踪包。RPM 数据库中的公钥由整个系统信任。

## 核对模块与许可证

与 [Linux 的 RPM 打包脚本](https://github.com/torvalds/linux/blob/master/scripts/package/kernel.spec) 一样，镜像包保留 `modules.order`、`modules.builtin` 等 Kbuild 文件。由 `depmod` 生成的索引按 [RPM 文件规则](https://rpm.org/docs/latest/manual/spec.html) 记为 `%ghost`，安装、增删驱动时在目标系统更新。仅解包检查时，缺少 `modules.dep` 属于预期行为。

```sh
abi=$(cat /usr/lib/kvmnet/abi) &&
test -n "$abi" &&
rpm -q --licensefiles "kvmnet-image-$abi" &&
modprobe -S "$abi" --show-depends sch_fq_pie
```

## 启动钩子

首次安装时，RPM 在[各包解包前](https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#Package_scripts)检查本机的 DKMS 登记。仅安装工具不影响安装。发现登记或检查失败时停止安装该包。[同一事务中的其他包仍可能继续安装](https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#EXIT_STATUS)。

镜像包在 [RPM 事务末尾](https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#Transaction_scripts) 调用 [kernel-install add](https://man7.org/linux/man-pages/man8/kernel-install.8.html#COMMANDS)。系统插件生成模块索引、initramfs 和 BLS 条目。镜像直接安装到 `/boot`，节省一份常驻副本。卸载时由 `kernel-install remove` 清理对应版本。镜像包拒绝移除正在运行或仍为默认项的内核。如果原厂备用内核损坏，先修复并确认能从它启动，再重试卸载。

GRUB 插件会先于 RPM 删除 `vmlinuz`、`config` 和 `System.map`。这三个文件使用 [`%missingok`](https://rpm.org/docs/latest/manual/spec.html#missingok-since-rpm--414-in-standalone-form)，因此仅凭 `rpm -V` 无法判断它们是否缺失。重启前还要检查磁盘上的镜像和 initramfs。

如果发行版自动选中了刚登记的镜像，镜像包会先恢复原默认项。跟踪包核对项目与备用条目的镜像、initramfs 和已订阅的驱动后，再选中项目内核。原厂内核更新时，`99-kvmnet.install` 会在系统插件之后恢复项目选择。执行 `kvmnet restore` 后，更新不会自动切回项目内核。`/etc/sysconfig/kernel` 中的 `UPDATEDEFAULT` 保持原值。

## 修复启动项

登记失败时不要重启。先修复系统插件或空间问题，再重装对应的镜像包和跟踪包。这样会重新执行镜像登记和启动选择，首次安装未写入启动策略时也能重试。软件源须仍提供该版本。以下命令适用于已安装跟踪包的系统。

```sh
abi=$(cat /usr/lib/kvmnet/abi) &&
test -n "$abi" &&
dnf --refresh --setopt=kvmnet.skip_if_unavailable=false reinstall "kvmnet-image-$abi" luft-linux-bbrv3-server &&
grubby --info=ALL
```

核实两套启动文件后，需要启用项目内核时执行 `kvmnet select` 并再次检查默认项。

[网络设置](../reference/kernel.md) · [启动失败或卸载](recovery.md) · [维护自己的仓库](../maintainers/release.md) · [首页](../../README.md)
