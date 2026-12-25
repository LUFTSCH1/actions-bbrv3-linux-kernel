# 验证发布文件

每版 `SHA256SUMS` 有两份独立签名。`SHA256SUMS.asc` 使用 OpenPGP Ed25519，`SHA256SUMS.mldsa` 使用 [ML-DSA-65](https://csrc.nist.gov/pubs/fips/204/final)。两份签名覆盖同一文件，任一缺失或无效都会停止发布。这套检查验证来源和完整性，不提供机密性，也不能单独判断版本是否最新。

## 从软件源安装

按 [APT](apt.md#仓库安装)、[DNF](dnf.md#仓库安装) 或 [APK](apk.md#仓库安装) 指南安装。包管理器使用[原生签名](#包管理器的信任范围)，无需下载 Release 附件。

## 首次信任

从[公钥页](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)复制**文件 SHA-256**。APT、DNF 选 `archive.asc`，APK 选 `kvmnet.ec.pub`。安装命令用 [`sha256sum -c`](https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION) 校验下载的公钥。校验失败时，不会写入公钥和源配置。

Release 和 Pages 由同一工作流发布。首次直接采用页面上的值，信任就建立在该 GitHub 项目及其发布流程上。需要独立验证发布者身份时，请与预先保存或通过独立可信渠道取得的指纹和摘要比对。已固定的值发生变化时，先查明[续期或换钥](../maintainers/release.md#续期与换钥)原因。

## 验证下载

在可信的工作站上准备 GnuPG、`gpgv`、`tar`、`sha256sum` 和支持 [ML-DSA 的 OpenSSL 3.5+](https://docs.openssl.org/3.5/man1/openssl-pkeyutl/)。从可信检出取得[验证脚本](../../setup/verify-release.sh)。

按[首次信任](#首次信任)核对目标版本 Release 正文中的签名公钥。将 `archive.asc` 的文件 SHA-256 填入 `ARCHIVE_PIN`，将 `kvmnet.mldsa.pub` 的文件 SHA-256 填入 `PQ_PIN`。[软件源首页](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)显示当前版本的公钥。验证旧版时使用旧版的摘要和归档。

从同一版 Release 下载 `verification.tar` 和所需附件，放到空目录中，保留原文件名。进入该目录执行以下命令。脚本会读取归档中的校验清单、签名、公钥和构建清单，无需手动解包。

```sh
VERIFY=/path/to/linux-kernel-bbrv3-server/setup/verify-release.sh
ARCHIVE_PIN=REPLACE_WITH_ARCHIVE_ASC_SHA256
PQ_PIN=REPLACE_WITH_MLDSA_PUBLIC_SHA256
sh "$VERIFY" "$ARCHIVE_PIN" "$PQ_PIN" install.sh
```

- **使用 Release 安装器**时，下载 `install.sh` 和 `verification.tar`，按上例验证。
- **离线安装**按 Release 表格选择格式和架构，下载基础包一栏的全部文件。选装 GPU 时另取同一行的 DRM 和对应驱动栏的全部文件。把命令末尾的 `install.sh` 换成下载的一个或多个包文件名。提前备齐发行版依赖、所需公钥及外部固件，按发行版指南检查启动条件和备用内核。
- **核对源码**时将 `install.sh` 换为 `source.tar`。
- **整版归档**需下载全部软件包和三个配套文件。省略两个摘要之后的文件名，脚本按签名清单检查所有软件包、`install.sh` 和 `source.tar`。

验证通过后执行 `tar -xOf verification.tar manifest.json` 查看构建清单。`keys` 记录公钥 SHA-256，`fingerprint` 记录 OpenPGP 指纹，`gpg_expires` 记录到期时间（Unix 时间戳）。

`repository_sha256` 覆盖 Pages 首页、`source/` 下的文件及目录页、APT 发布文件及索引、RPM 全部仓库元数据与签名、APK 索引。`builds[].packages` 将软件源中的包映射到同一内容的 Release 附件。核对镜像时使用最终附件哈希，`unsigned_sha256` 只用于构建阶段。

## 使用 Release 安装器

需要自动检查启动环境时，从[同一版 Release](https://github.com/LUFTSCH1/linux-kernel-bbrv3-server/releases/latest) 下载 `install.sh` 和 `verification.tar`，按[验证下载](#验证下载)核对安装器。脚本安装软件源中的项目内核，重新运行会重新选择项目内核。首次安装中断时先检查包管理器的记录，修复报错后重跑安装器。已有的回退选择会保留至显式选择成功。

在目标机安装 `ca-certificates` 和 `curl`，Fedora 和 Rocky Linux 还需 `grubby` 和 `dracut`。进入已验证的 `install.sh` 所在目录，以 root 执行。提示输入 `PIN` 时，粘贴[对应公钥的文件 SHA-256](#首次信任)。

```sh
(
set -eu
BASE=https://luftsch1.github.io/linux-kernel-bbrv3-server
printf 'PIN (SHA-256): '
read -r PIN
sh ./install.sh "$BASE" "$PIN"
kvmnet status
)
```

使用可信检出时，在仓库根目录将 `./install.sh` 换为 `setup/install.sh`。DEB 和 RPM 可加 [`--amdgpu`](amdgpu.md) 或 [`--nvidia=版本号`](nvidia.md)，也可同时指定。重启前按 [APT](apt.md#重启与验证)、[DNF](dnf.md#重启与验证) 或 [APK](apk.md#重启与验证) 核对默认项和备用项。

## 验证试跑报告

在 GitHub Actions 中确认运行所属仓库、提交和工作流，从该次运行下载 `trial-report`。它只含部分附件。进入解压目录，用上文的 `VERIFY` 路径执行以下命令。

```sh
(
set -eu
archive=$(sha256sum archive.asc)
pq=$(sha256sum kvmnet.mldsa.pub)
ARCHIVE_PIN=${archive%% *}
PQ_PIN=${pq%% *}
sh "$VERIFY" "$ARCHIVE_PIN" "$PQ_PIN" install.sh manifest.json manifest.json.asc \
    kvmnet.ec.pub project-source.tar.gz *-kernel.config *-modules.txt
)
```

此处信任来自已核对的 Actions 运行。将验证过的 `install.sh` 复制到测试机，配合同次运行的 `trial-repository` 使用。临时公钥只用于本次隔离测试。正式发布的公钥见[验证下载](#验证下载)。

## 包管理器的信任范围

一键安装和系统自动更新使用原生签名，不调用上述双签名检查。无需在 192 MiB 的客户机上常驻额外服务。双签名适用于发布归档和显式验证过的文件，不能给随后重新下载的内容背书。

| [客户端](../maintainers/release.md#软件源测试范围) | 原生验证 | 兼容范围 |
| --- | --- | --- |
| Debian、Ubuntu | OpenPGP Ed25519 验证 APT 发布文件，索引逐级校验包 | [APT 信任链](https://manpages.debian.org/stable/apt/apt-secure.8.en.html)和 [Ubuntu 公钥要求](https://discourse.ubuntu.com/t/ubuntu-24-04-lts-noble-numbat-release-notes/39890/1) |
| Fedora、Rocky Linux | OpenPGP Ed25519 验证 RPM v4 和 `repomd.xml` | [RPM v4 签名算法](https://rpm.org/docs/6.0.x/man/rpmsign.1)。[RHEL 9.7 的后量子验证](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/security_hardening/verifying-rpm-packages-with-post-quantum-signatures_security-hardening)需要额外的 DNF 插件和密钥策略 |
| Alpine 3.23 起 | ECDSA P-384 验证 APK v3 和 `Packages.adb` | 使用 [apk-tools 的 PEM 公钥](https://man.archlinux.org/man/extra/apk-tools/apk-keys.5.en)，通过[原生客户端](../../tests/publish/apk-repository.sh)检查两个架构 |

三套私钥在同一个受保护的签名任务中使用。双签名无法防御签名环境整体失陷。生成、部署与轮换见[构建与发布](../maintainers/release.md)。发行版策略若禁止 Ed25519，例如部分 FIPS 环境，请保留发行版内核并检查策略。

## 更新已有客户端的公钥

[同一把 OpenPGP 密钥续期](../maintainers/release.md#续期与换钥)后，指纹保持不变。新的自签名写入了新的到期时间，`archive.asc` 的 SHA-256 随之改变。已安装的公钥副本仍记录旧期限。请在旧期限结束前完成更新。Alpine 的 APK 公钥不受这次续期影响。

确认维护者已[发布续期后签署的新索引](../maintainers/release.md#续期与换钥)，再从[软件源首页](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)下载新的 `archive.asc`。在文件所在目录核对新文件的 SHA-256、此前保存的完整指纹和新的到期时间。任何一项不符都应停止。确认后在同一终端、同一目录中执行对应发行版的命令。

```sh
PIN=REPLACE_WITH_NEW_ARCHIVE_ASC_SHA256
check_archive() {
    test "${#PIN}" -eq 64 || return 1
    case "$PIN" in *[!0-9A-Fa-f]*) return 1 ;; esac
    printf '%s  archive.asc\n' "$PIN" | sha256sum -c -
}
check_archive && gpg --show-keys --fingerprint archive.asc
```

**Debian 与 Ubuntu** 只替换该源的 [`Signed-By` 公钥](https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#USER_CONFIGURATION)，保留原软件源定义和启动选择。

```sh
check_archive &&
sudo install -m 0644 archive.asc /etc/apt/keyrings/kvmnet.asc &&
sudo apt-get update --error-on=any &&
apt-cache policy luft-linux-bbrv3-server
```

**Fedora 与 Rocky Linux** 的 [DNF 4](https://dnf.readthedocs.io/en/latest/conf_ref.html#repo-gpgcheck-label) 和 [DNF5](https://dnf5.readthedocs.io/en/latest/dnf5.conf.5.html#repo-gpgcheck-options-label) 分开保存元数据密钥和 RPM 包签名密钥。备份旧公钥，暂停其他包管理事务。刷新时[禁止跳过不可用的项目源](https://dnf5.readthedocs.io/en/latest/dnf5.conf.5.html#skip-if-unavailable-options-label)。出现导入提示时比对完整指纹。

```sh
check_archive &&
sudo install -m 0644 archive.asc /etc/pki/rpm-gpg/KVMNET &&
sudo rpmkeys --import /etc/pki/rpm-gpg/KVMNET &&
sudo dnf --repo=kvmnet --setopt=kvmnet.skip_if_unavailable=false --refresh makecache
```

支持 [`rpmkeys --export`](https://rpm-software-management.github.io/rpm/man/rpmkeys.8) 的系统可用以下命令确认 RPM 保存的期限。再下载该源中的新 RPM，用 `rpmkeys --checksig 包文件.rpm` 验签。

```sh
FPR=REPLACE_WITH_FULL_OPENPGP_FINGERPRINT
rpmkeys --export "$FPR" | gpg --show-keys --fingerprint
```

### RPM 和 DNF 仍显示旧期限

旧期限内刷新成功，仍需核对两处保存的到期时间。以下为同指纹续期后执行上述命令的隔离测试结果。[RPM 6 起支持更新已导入的密钥](https://rpm.org/releases/6.0.0)。

| 系统 | RPM 包签名密钥 | DNF 元数据密钥 |
| --- | --- | --- |
| Fedora 45 | RPM 6.1.0 更新期限 | DNF5 5.4.6.0 保留旧期限 |
| Rocky Linux 10.3 | RPM 4.19.1.1 保留旧期限 | DNF 4.20.0 保留旧期限 |
| Rocky Linux 9.9 | RPM 4.16.1.3 保留旧期限 | DNF 4.14.0 保留旧期限 |

1. **RPM 4 使用 rpmdb 存储公钥时**，用 `rpm -qa 'gpg-pubkey*'` 列出完整包名。将候选名赋给 `OLD`。用下列命令核对指纹，不能只凭短 ID 选择密钥。

   ```sh
   rpm -q --qf '%{DESCRIPTION}' "$OLD" | gpg --show-keys --fingerprint
   ```

   仅当指纹完全一致、仍显示旧期限且新公钥已备妥时，执行 `sudo rpm -e "$OLD"`，随即执行 `sudo rpmkeys --import /etc/pki/rpm-gpg/KVMNET`。重新列出包名并核对期限。Rocky Linux 9 上公钥包名的最后一段可能变化。[其他密钥存储后端](https://rpm-software-management.github.io/rpm/man/rpmkeys.8)使用本机版本的密钥管理命令。

2. **DNF 元数据**。[DNF 4](https://github.com/rpm-software-management/dnf/blob/4.20.0/dnf/repo.py#L477-L478) 和 [DNF5](https://github.com/rpm-software-management/dnf5/blob/5.4.6.0/libdnf5/repo/repo_pgp.hpp#L57) 使用各仓库缓存中的 `pubring`。默认缓存根目录通常为 `/var/cache/dnf` 或 `/var/cache/libdnf5`。确认实际生效的 `kvmnet-<摘要>/pubring` 绝对路径和所属仓库。存在多个候选且无法确认时停止。

   对 [`.pub` 文件](https://github.com/rpm-software-management/librepo/blob/1.20.0/librepo/gpg_rpm.c#L304-L316)使用 `sudo cat 完整公钥路径 | gpg --show-keys --fingerprint`。对含 `pubring.kbx` 的 GnuPG 目录使用 `sudo gpg --homedir "$RING" --list-keys --fingerprint`，其中 `RING` 为已核对的目录。确认仅有本项目的完整指纹、仍显示旧期限且 `gpgkey` 指向已验证的 `file:///etc/pki/rpm-gpg/KVMNET`。

   将该项目源的 `pubring` 目录改名备份到尚不存在的同级路径，再运行上面的 `makecache` 命令，让 DNF 重新导入。复查新目录内的指纹和期限。若导入失败，保留故障目录并恢复备份。

最后用 `sudo dnf --repo=kvmnet repoquery --available luft-linux-bbrv3-server` 确认候选版本。不要清空系统密钥库或关闭 `gpgcheck` 和 `repo_gpgcheck`。更新公钥无需重跑安装脚本，后者会重新选择项目内核。
