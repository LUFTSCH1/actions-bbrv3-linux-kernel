# 构建输入、版本与软件源

[发布流程](../maintainers/release.md) · [本地复现](../maintainers/build.md) · [下载验证](../install/verify.md)

## 更新规则

- 试构建、手动发布和定时轮询[共用一个队列](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency#example-queueing-multiple-pending-runs)。一次执行一轮，最多另有 100 轮等待。新轮询不会替换排队中的手动任务。部署前仍核对默认分支头、标签与上一正式版，过期计划会停止。
- 官方 Actions 跟踪维护者的[主版本标签](https://docs.github.com/en/actions/how-tos/create-and-publish-actions/release-and-maintain-actions)。同一主版本可随标签更新。标签可移动，[安全性与固定提交不同](https://docs.github.com/en/actions/reference/security/secure-use)。依赖主版本升级由 Dependabot 提议，签名凭据只传给正式签名步骤。
- [检测程序](../../ci/upstream/planning.py) 只跟踪 [kernel.org](https://www.kernel.org/releases.json) 的 `latest_stable.version`。新发布的正式版即使仍标为 `mainline` 也会入选。LTS 和 RC 的更新不会触发构建。字段缺失、版本无效、明细不符或版本回退时，停止本轮发布，等待下次轮询。源码版本 `7.4` 对应包版本 `7.4.0`。
- 跟踪 [Google 的 `v3`](https://github.com/google/bbr/blob/v3/README.md) 与最新的日期分支或标签。识别 `bbr-v3-YYYY-MM-DD-NN` 和 `bbrv3-YYYY-MM-DD` 两种命名，同日按序号排序。同名分支和标签指向不同提交时两者都参与检测。剥离附注标签后，先在已获取的历史中排除其他候选的祖先，再按提交时间选择。旧日期分支和实验分支不参与检测。
- 受监测的 Google 引用、Linux 版本或构建配方变化会触发构建。配方覆盖 `LICENSE`、`ci/`、`config/`、`packaging/`、`patches/`、`setup/` 和发布工作流。版本附加递增秒级修订号，同一个 Linux 版本换补丁也会更新 ABI。`force=true` 可重新构建相同输入。
- 试构建和正式发布仅在确定要编译内核时[解析 LLVM](../../ci/upstream/llvm.py)。以 [LLVM 最新正式发布](https://github.com/llvm/llvm-project/releases/latest)为准，自动跟进新主版本，排除草稿和预发布版本。六个任务使用[同一个正式标签和工具链来源](../maintainers/build.md#llvm-版本与构建中断)。LLVM 更新本身不触发构建。
- `plan` 在 `ubuntu-latest` 上记录本轮 Ubuntu 版本（`llvm.ubuntu`）。六个编译任务按同一版本使用 [GitHub 的原生镜像](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)，amd64 使用 `ubuntu-<版本>`，arm64 使用 `ubuntu-<版本>-arm`。这样即使 `latest` 正在分批切换，也能避免混用不同代的 Ubuntu 构建环境。
- [准备源码](../../ci/jobs/source.py) 按 [kernel.org 签名说明](https://www.kernel.org/signature.html) 验证解压后的 tar，校验签名者完整主密钥指纹。公钥依次从 WKD、[kernel.org 开发者公钥库](https://korg.docs.kernel.org/pgpkeys.html#importing-keys) 和 Ubuntu 公钥服务器查找。通过 HTTPS 获取 Google 仓库，按完整提交 ID 固定版本，并验证[补丁基线](../maintainers/build.md#补丁基线)可从目标 Linux 标签追溯。Google 提交不强制验证 GPG 签名。
- `source` 任务核对 Google 变更范围，在临时 Git 索引中统一 BBR 的注册名和构建目标，再与 Linux 稳定版做三方合并。合并结果必须改动 `tcp_bbr.c`。省略的文件必须与转换后的目标内容一致。最终差异保存在 `bbr.patch`，供全部构建任务共用。
- [编译](../../ci/kernel/build.py) 和 [打包](../../ci/packaging/native.py) 无发布密钥。[download-artifact v8](https://github.com/actions/download-artifact/releases/tag/v8.0.0) 在传输摘要不符时终止任务。`manifest.json` 和六份构建记录中的 `source_sha256` 列出 Linux 压缩包、分离签名和 `bbr.patch` 的摘要。解包前和签名前分别重算。签名任务核对原始计划、Google 提交、签名者、构建矩阵和签名前的包摘要，再用 `kernel.config` 与启动日志复核[构建署名](kernel.md#构建署名与二进制清理)、[工具链与内存记录](kernel.md#编译器与内存)。只有部署任务持有 Pages 写权限，只有最后归档任务持有 Release 写权限。
- Alpine 构建任务交付未签名的 APK。签名任务核对构建清单和包的 SHA-256 后，仅在 `apk adbsign` 首次签名时允许读取未签名输入。随后用仓库公钥验包，再生成签名索引。遇到 `UNTRUSTED signature` 时，按日志中的步骤区分签名、验包和索引错误。客户端必须保持验签。
- 仅将本工作流创建的正式版本标为 latest。请保留正文中的构建标记。下一次调度会重新检查未归档的更新。

## 命名与升级

DEB 和 RPM 每种架构各有七个包，分别为内核镜像、[AMD 计算模块](../install/amdgpu.md)、[NVIDIA 计算模块](../install/nvidia.md)、三者各自的跟踪包以及共享的 DRM 核心模块。两种架构共 28 个常规包，另有 2 个 APK。普通安装只拉取内核及其跟踪包。

[命名规则](../../ci/core/naming.py)对两个架构和三种格式统一生效。以下文件名使用示例版本和摘要。

```text
linux-image-amd64-7.3.10-1797700000-luft-linux-bbrv3-server-a1b2c3d4e5f6.deb
linux-meta-x86_64-7.3.10-1797700000-luft-linux-bbrv3-server-a1b2c3d4e5f6.rpm
linux-image-aarch64-7.3.10-1797700000-luft-linux-bbrv3-server-a1b2c3d4e5f6.apk
```

- 末尾 12 位取自 Linux 版本、所跟踪的 Google 引用及其完整对象 ID 和构建配方摘要的 SHA-256。LLVM 版本单独记录，不参与更新判断和短摘要计算。仅修改 README 或 `docs/` 不触发重编。`ci/publish/templates/release.md` 属于构建配方。强制重编相同输入时，短摘要不变，数字修订号递增。
- `manifest.json` 中的 `identity` 是上面的 64 位十六进制摘要，`commit` 是项目提交，`google_tip` 是实际使用的 Google 提交。Google 源码在独立 Git 对象库中处理。验证文件内容使用已签名的 `SHA256SUMS`。
- Release 标签为 `v<内核版本>-<修订号>-luft-linux-bbrv3-server-<12 位摘要>`。DEB 和 RPM 的 `uname -r` 使用去掉 `v` 的值。Alpine 在其后追加 `-kvmnet`，[mkinitfs](https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L15-L25) 据此识别固定的启动文件名。
- 软件源遵循各包管理器的文件命名规则。`builds[].packages` 记录从仓库相对路径到 Release 附件名的映射。两个架构的 APK 在软件源中分目录存放，归档时文件名附带架构。附件和对应的仓库包字节相同。

| 发行格式 | `luft-linux-bbrv3-server` 的示例版本 | 安装内容 |
| --- | --- | --- |
| [DEB](https://www.debian.org/doc/debian-policy/ch-controlfields.html#version) | `7.3.10-1797700000` | 精确依赖 `linux-image-<ABI>` |
| [RPM](https://rpm.org/docs/6.0.x/man/rpm-version.7) | `7.3.10-1797700000` | 精确依赖 `kvmnet-image-<ABI>` |
| [APK](https://man.archlinux.org/man/apk-package.5.en) | `7.3.10.1797700000-r0` | 单包原位升级 |

## 站点布局与验签

在 Actions 中，[签名任务](../../ci/jobs/sign.py)通过 `EXPECTED_PLAN` 接收 `plan` 任务的输出，逐字段核对源码清单中的构建计划。仅本地试签可省略 `EXPECTED_PLAN`。计划不一致、清单缺少必填字段、含有其他阶段的字段或出现重复键时，签名中止。

签名前逐条核对 APT 索引中的包名、版本、架构、路径、大小和 SHA-256。RPM 元数据清单取自 `repomd.xml`。上传 Pages 前再次核对站点文件集合，拒绝缺失项、额外文件、符号链接和硬链接。部署后按同一构建清单逐个核对公网文件。

| 路径 | 验证方式 |
| --- | --- |
| `apt/dists/stable/` | APT 验证 InRelease 或 Release.gpg，再按索引校验两个架构的包。离线 DEB 通过双签名校验清单验证 |
| `rpm/{x86_64,aarch64}/` | rpmsign 签署每个 RPM，主索引、文件清单和变更记录用 gzip 压缩，单独签署 `repodata/repomd.xml` |
| `apk/{x86_64,aarch64}/` | apk-tools 3 使用 ECDSA P-384 签署软件包和 `Packages.adb` |
| `keys/` | `archive.asc` 供 APT、RPM 和发布清单使用，`kvmnet.ec.pub` 供 APK 使用，`kvmnet.mldsa.pub` 供发布清单使用 |
| `manifest.json` 与 `SHA256SUMS` | 前者有 OpenPGP 签名。后者覆盖构建清单及其签名、公钥、软件包、安装脚本、许可证、源码归档和单独提供的源码文件，须同时验证 Ed25519 和 ML-DSA-65 |

签名任务将同一个 OpenPGP 完整指纹传给 [RPM 4.20](https://rpm.org/docs/4.20.x/man/rpmsign.8.html) 的 `%_gpg_name` 和 [RPM 6](https://rpm.org/docs/6.0.x/man/rpmsign.1) 的 `%_openpgp_sign_id`。每个包都必须在只导入本次公钥的独立密钥库中通过 `rpmkeys` 校验，才能生成仓库索引。

[验签步骤与兼容范围](../install/verify.md)包括完整发布、单个附件和试跑报告的验证方法。工作流会拒绝不匹配的算法或公钥。

## 许可证与源码归档

发布前核对[许可证与对应源码](licensing.md)。签名任务用 `git archive` 从计划指定的提交生成项目源码包。Pages 的 `source/` 与 Release 的 `source.tar` 提供相同的源码、补丁、最终配置和模块清单，均可按 `SHA256SUMS` 验证。源码占用站点空间，不随包安装。保留完整的 Release，避免旧版对应源码随 Pages 更新而失去下载入口。

升级驱动或改变模块拆分时，根据源文件头和构建清单复核 [DEB 版权文件](https://www.debian.org/doc/debian-policy/ch-docs.html#copyright-information)、[RPM 分包许可](https://docs.fedoraproject.org/en-US/legal/license-field/) 和 [APK 许可表达式](https://github.com/alpinelinux/abuild/blob/master/APKBUILD.5.scd)。[通知收集脚本](../../ci/upstream/licenses.py)保留上游注释，不能替代新增依赖的许可审查。
