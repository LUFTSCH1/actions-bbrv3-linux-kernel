# 验证发布文件

每版 `SHA256SUMS` 有两份独立签名。`SHA256SUMS.asc` 使用 OpenPGP Ed25519，`SHA256SUMS.mldsa` 使用 [ML-DSA-65](https://csrc.nist.gov/pubs/fips/204/final)。两份签名覆盖同一文件，任一缺失或无效都会停止发布。这套检查验证来源和完整性，不提供机密性，也不能单独判断版本是否最新。

## 验证下载

在可信的工作站上准备 GnuPG、`gpgv`、`sha256sum` 和支持 [ML-DSA 的 OpenSSL 3.5+](https://docs.openssl.org/3.5/man1/openssl-pkeyutl/)。从可信检出取得[验证脚本](../setup/verify-release.sh)，从独立渠道确认 `archive.asc`、`kvmnet.mldsa.pub` 两个公钥文件的 SHA-256。Release 正文列出的值便于比对。

下载同一版本的这两个公钥、`SHA256SUMS`、`SHA256SUMS.asc`、`SHA256SUMS.mldsa` 和要验证的附件。进入下载目录执行以下命令。

```sh
VERIFY=/path/to/actions-bbrv3-linux-kernel/setup/verify-release.sh
ARCHIVE_PIN=REPLACE_WITH_ARCHIVE_ASC_SHA256
PQ_PIN=REPLACE_WITH_MLDSA_PUBLIC_SHA256
sh "$VERIFY" "$ARCHIVE_PIN" "$PQ_PIN" manifest.json
```

- 检查单个包时，把 `manifest.json` 换为附件原名。可以一次列出多个文件。请求的文件必须在清单中恰好出现一次。
- 下载了完整 Release 时，省略两个哈希之后的文件名，逐项校验全部附件。试跑报告只含部分文件，可指定 `manifest.json` 和 `manifest.json.asc` 复核，临时密钥只用于该次试跑。
- `manifest.json` 中的 `repository_sha256` 覆盖 Pages 的 APT 发布文件、RPM 元数据入口与签名、APK 索引。`builds[].packages` 将软件源中的包映射到同一内容的 Release 附件。核对镜像时使用最终附件哈希，`unsigned_sha256` 只用于构建阶段。

## 包管理器的信任范围

一键安装和系统自动更新使用原生签名，不调用上述双签名检查。无需在 192 MiB 的客户机上常驻额外服务。双签名适用于发布归档和显式验证过的文件，不能给随后重新下载的内容背书。

| 客户端 | 原生验证 | 兼容范围 |
| --- | --- | --- |
| Debian 13、Ubuntu 24.04 | OpenPGP Ed25519 验证 APT 发布文件，索引逐级校验包 | [APT 信任链](https://manpages.debian.org/stable/apt/apt-secure.8.en.html)和 [Ubuntu 公钥要求](https://discourse.ubuntu.com/t/ubuntu-24-04-lts-noble-numbat-release-notes/39890/1) |
| Fedora 44、Rocky Linux 9 和 10 | OpenPGP Ed25519 验证 RPM v4 和 `repomd.xml` | [RPM v4 签名算法](https://rpm.org/docs/6.0.x/man/rpmsign.1)。[RHEL 9.7 的后量子验证](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/security_hardening/verifying-rpm-packages-with-post-quantum-signatures_security-hardening)需要额外的 DNF 插件和密钥策略 |
| Alpine 3.23 起 | ECDSA P-384 验证 APK v3 和 `Packages.adb` | 使用 [apk-tools 的 PEM 公钥](https://man.archlinux.org/man/extra/apk-tools/apk-keys.5.en)，通过[原生客户端](../tests/apk-repository.sh)检查两个架构 |

三套私钥在同一个受保护的签名任务中使用。双签名无法防御签名环境整体失陷。生成、部署与轮换见[构建与发布](release.md)。发行版策略若禁止 Ed25519，例如部分 FIPS 环境，请保留发行版内核并检查策略。
