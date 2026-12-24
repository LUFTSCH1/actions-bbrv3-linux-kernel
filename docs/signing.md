# 验证发布文件

每版 `SHA256SUMS` 有两份独立签名。`SHA256SUMS.asc` 使用 OpenPGP Ed25519，`SHA256SUMS.mldsa` 使用 [ML-DSA-65](https://csrc.nist.gov/pubs/fips/204/final)。两份签名覆盖同一文件，任一缺失或无效都会停止发布。这套检查验证来源和完整性，不提供机密性，也不能单独判断版本是否最新。

## 验证下载

在可信的工作站上准备 GnuPG、`gpgv`、`sha256sum` 和支持 [ML-DSA 的 OpenSSL 3.5+](https://docs.openssl.org/3.5/man1/openssl-pkeyutl/)。从可信检出取得[验证脚本](../setup/verify-release.sh)，从独立渠道确认 `archive.asc`、`kvmnet.mldsa.pub` 两个公钥文件的 SHA-256。

从同一版 Release 下载上述两个公钥、`SHA256SUMS`、`SHA256SUMS.asc`、`SHA256SUMS.mldsa` 和要验证的附件。以下示例在下载目录里验证安装脚本和发布清单。

```sh
VERIFY=/path/to/linux-kernel-bbrv3-server/setup/verify-release.sh
ARCHIVE_PIN=REPLACE_WITH_ARCHIVE_ASC_SHA256
PQ_PIN=REPLACE_WITH_MLDSA_PUBLIC_SHA256
sh "$VERIFY" "$ARCHIVE_PIN" "$PQ_PIN" install.sh manifest.json
```

- 检查单个包时，把 `install.sh manifest.json` 换为附件原名。可以一次列出多个文件。请求的文件必须在清单中恰好出现一次。
- 下载了完整 Release 时，省略两个哈希之后的文件名，逐项校验全部附件。
- 验签通过后，可在 `manifest.json` 中核对 `keys` 记录的公钥 SHA-256、`fingerprint` 记录的 OpenPGP 指纹和 `gpg_expires` 记录的到期时间（Unix 时间戳）。
- `manifest.json` 中的 `repository_sha256` 覆盖 Pages 首页、`source/` 下的源码及目录页、APT 发布文件及索引、RPM 全部仓库元数据与签名、APK 索引。`builds[].packages` 将软件源中的包映射到同一内容的 Release 附件。核对镜像时使用最终附件哈希，`unsigned_sha256` 只用于构建阶段。

## 验证试跑报告

在 GitHub Actions 中确认运行所属仓库、提交和工作流，从该次运行下载 `trial-report`。它只含部分附件。进入解压目录，用上文的 `VERIFY` 路径执行以下命令。

```sh
ARCHIVE_PIN=$(sha256sum archive.asc | cut -d' ' -f1)
PQ_PIN=$(sha256sum kvmnet.mldsa.pub | cut -d' ' -f1)
sh "$VERIFY" "$ARCHIVE_PIN" "$PQ_PIN" install.sh manifest.json manifest.json.asc \
    kvmnet.ec.pub project-source.tar.gz *-kernel.config *-modules.txt
```

此处信任来自已核对的 Actions 运行。将验证过的 `install.sh` 复制到测试机，配合同次运行的 `trial-repository` 使用。临时公钥只用于本次隔离测试。正式发布时须通过独立渠道确认公钥摘要。

## 包管理器的信任范围

一键安装和系统自动更新使用原生签名，不调用上述双签名检查。无需在 192 MiB 的客户机上常驻额外服务。双签名适用于发布归档和显式验证过的文件，不能给随后重新下载的内容背书。

| [客户端](release.md#软件源测试范围) | 原生验证 | 兼容范围 |
| --- | --- | --- |
| Debian、Ubuntu | OpenPGP Ed25519 验证 APT 发布文件，索引逐级校验包 | [APT 信任链](https://manpages.debian.org/stable/apt/apt-secure.8.en.html)和 [Ubuntu 公钥要求](https://discourse.ubuntu.com/t/ubuntu-24-04-lts-noble-numbat-release-notes/39890/1) |
| Fedora、Rocky Linux | OpenPGP Ed25519 验证 RPM v4 和 `repomd.xml` | [RPM v4 签名算法](https://rpm.org/docs/6.0.x/man/rpmsign.1)。[RHEL 9.7 的后量子验证](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/security_hardening/verifying-rpm-packages-with-post-quantum-signatures_security-hardening)需要额外的 DNF 插件和密钥策略 |
| Alpine 3.23 起 | ECDSA P-384 验证 APK v3 和 `Packages.adb` | 使用 [apk-tools 的 PEM 公钥](https://man.archlinux.org/man/extra/apk-tools/apk-keys.5.en)，通过[原生客户端](../tests/apk-repository.sh)检查两个架构 |

三套私钥在同一个受保护的签名任务中使用。双签名无法防御签名环境整体失陷。生成、部署与轮换见[构建与发布](release.md)。发行版策略若禁止 Ed25519，例如部分 FIPS 环境，请保留发行版内核并检查策略。

## 更新已有客户端的公钥

[同一把 OpenPGP 密钥续期](release.md#续期与换钥)后，指纹保持不变。新的自签名写入了新的到期时间，`archive.asc` 的 SHA-256 随之改变。已安装的公钥副本仍记录旧期限。请在旧期限结束前完成更新。Alpine 的 APK 公钥不受这次续期影响。

从独立渠道取得新的 `archive.asc` 和 SHA-256，在文件所在目录执行以下命令。先核对摘要、原有完整指纹和新到期时间。任何一项不符都应停止。

```sh
PIN=REPLACE_WITH_NEW_ARCHIVE_ASC_SHA256
printf '%s  archive.asc\n' "$PIN" | sha256sum -c -
gpg --show-keys --fingerprint archive.asc
```

**Debian 与 Ubuntu** 只替换该源的 [`Signed-By` 公钥](https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#USER_CONFIGURATION)，保留原软件源定义和启动选择。

```sh
sudo install -m 0644 archive.asc /etc/apt/keyrings/kvmnet.asc
sudo apt-get update --error-on=any
apt-cache policy luft-linux-bbrv3-server
```

**Fedora 与 Rocky Linux** 的 [DNF 元数据密钥与 RPM 包签名密钥分开存储](https://dnf.readthedocs.io/en/latest/conf_ref.html#repo-gpgcheck-label)。更新本地文件后，分别检查两个密钥库。导入提示出现时比对完整指纹。

```sh
sudo install -m 0644 archive.asc /etc/pki/rpm-gpg/KVMNET
sudo rpmkeys --import /etc/pki/rpm-gpg/KVMNET
sudo dnf --refresh --repo=kvmnet makecache
```

支持 [`rpmkeys --export`](https://rpm-software-management.github.io/rpm/man/rpmkeys.8) 的系统可用以下命令确认 RPM 保存的期限。再下载该源中的新 RPM，用 `rpmkeys --checksig 包文件.rpm` 验签。

```sh
FPR=REPLACE_WITH_FULL_OPENPGP_FINGERPRINT
rpmkeys --export "$FPR" | gpg --show-keys --fingerprint
```

### RPM 和 DNF 仍显示旧期限

在 RPM 4.20.1 和 DNF 4.23 的隔离测试中，`rpmkeys --import` 和 `dnf --refresh makecache` 都保留了旧期限。下面两项分别处理包签名和元数据签名。操作前先备份旧公钥，验证新公钥的 SHA-256、完整指纹与期限。暂停其他包管理事务。

1. **RPM 4 使用 rpmdb 存储公钥时**，用 `rpm -qa 'gpg-pubkey*'` 列出完整包名。将候选名赋给 `OLD`。用下列命令核对指纹，不能只凭短 ID 选择密钥。

   ```sh
   rpm -q --qf '%{DESCRIPTION}' "$OLD" | gpg --show-keys --fingerprint
   ```

   仅当指纹完全一致、旧期限仍在且新公钥已备妥时，执行 `sudo rpm -e "$OLD"`，随即执行 `sudo rpmkeys --import /etc/pki/rpm-gpg/KVMNET`。重新查询期限。[其他密钥存储后端](https://rpm-software-management.github.io/rpm/man/rpmkeys.8)使用本机版本的密钥管理命令。

2. **DNF 4** 将[元数据公钥](https://github.com/rpm-software-management/dnf/blob/4.23.0/dnf/repo.py#L440-L441)保存在对应仓库缓存的 `pubring` 下。用 `sudo dnf -v repoinfo kvmnet` 确认缓存根目录与仓库。将 `RING` 设为该源实际的 `kvmnet-<摘要>/pubring` 绝对路径。确认目录由系统管理、存在且仅对应项目源。将 `FPR` 设为完整项目指纹。先核对旧指纹，再向该目录[导入](https://www.gnupg.org/documentation/manuals/gnupg/Operational-GPG-Commands.html#index-import)更新的自签名并复查。

   ```sh
   sudo gpg --homedir "$RING" --list-keys "$FPR"
   sudo gpg --homedir "$RING" --import /etc/pki/rpm-gpg/KVMNET
   sudo gpg --homedir "$RING" --list-keys "$FPR"
   sudo dnf --refresh --repo=kvmnet makecache
   ```

DNF5 的[密钥处理](https://github.com/rpm-software-management/dnf5/issues/2354)随版本变化，不套用 DNF 4 的缓存路径。不要清空系统密钥库或关闭 `gpgcheck` 和 `repo_gpgcheck`。更新公钥无需重跑安装脚本，后者会重新选择项目内核。
