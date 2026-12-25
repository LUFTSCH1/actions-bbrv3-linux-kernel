# 构建与发布

[发布工作流](../.github/workflows/release.yml) 使用一个 GitHub 仓库、一个 Pages 站点和每版一份 GitHub Release。Pages 提供最新软件源，Release 保存二进制包、对应源码和验证记录。仓库不包含生产密钥。

## 首次试跑

本项目使用 [SHA-256 仓库](https://docs.github.com/en/repositories/creating-and-managing-repositories/about-repositories#about-sha-256-repositories)。已有本地副本时，在项目根目录运行 `git remote -v` 确认远端地址，跳过克隆步骤。

```sh
git clone https://github.com/LUFTSCH1/linux-kernel-bbrv3-server.git &&
cd ./linux-kernel-bbrv3-server &&
git rev-parse --show-object-format
```

1. 默认分支使用 `main`。检查与发布跟随 GitHub 托管的 [`ubuntu-latest`](https://github.com/actions/runner-images#available-images)。等待 **Checks** 通过。该工作流用 [Ubuntu 默认的 LLVM](https://ubuntu.com/developers/docs/reference/availability/llvm/) 编译和链接两种架构的小样本，检查 QEMU 设备、宿主架构的 initramfs 工具及 DEB、RPM、APK 打包。独立的签名检查用临时密钥签署两种架构的小样本，在五个发行版中验包，并检查漏签、篡改和错误的公钥哈希都会导致失败。整个过程无需编译内核。
2. 打开 **Actions → Kernel release → Run workflow**，选择 `main`，关闭 `publish` 和 `force`。测试修复时需新建运行，**Re-run jobs** 会沿用原提交。试跑会验签源码、移植补丁、完成六组原生编译和 QEMU 启动检查，再用临时密钥签名并测试五个发行版的软件源。无需配置生产密钥和 Pages，也不会创建 Release。
3. 在签名任务的 Summary 中查看 Release 正文预览。在 Actions 制品中查看各组的 `boot.log`、`kernel.config`、`modules.txt` 和 `result.json`。amd64 另有 `boot-qemu64.log`。`trial-report` 提供安装脚本、六份模块清单和最终配置、临时公钥、签名清单、校验和、项目许可证和对应提交的 `project-source.tar.gz`。六个构建任务上传的是签名前的包，签名后的 RPM 和 APK 校验值会变化。可用 `builds[].unsigned_sha256` 核对签名前的制品。制品保留 1 天。试跑密钥只用于本次隔离测试。

## 软件源测试范围

**Checks** 和 **Kernel release** 共用[选版规则](../tests/publish/clients.py)和[仓库测试](../tests/publish/repositories.sh)。每个客户端都在断网容器中检查 x86_64 和 aarch64 两套索引、签名、软件包和依赖。APT 和 DNF 还检查每个包的版本与架构，并逐项核对跟踪包、内核、DRM 和两种显卡驱动之间的精确版本依赖。日志记录镜像摘要、系统版本和包管理器版本。

| 发行版 | 测试版本 |
| --- | --- |
| [Fedora](https://hub.docker.com/_/fedora#user-content-fedora) | 最新稳定版，使用发行版默认的 `dnf` |
| [Rocky Linux](https://docs.rockylinux.org/releases/#current-supported-releases) | 最近两个主版本，各取该主版本的滚动镜像 |
| [Debian](https://www.debian.org/releases/) | `stable` 和 `oldstable` |
| [Alpine](https://alpinelinux.org/releases/) | 最近两个稳定分支，按 `主版本.次版本` 选取 |
| [Ubuntu](https://hub.docker.com/_/ubuntu#user-content-whats-in-this-image) | 最新 LTS（`ubuntu:latest`）和最新正式版（`ubuntu:rolling`） |

测试版本随官方镜像更新。APK 继续用 [Alpine 3.23](https://alpinelinux.org/posts/alpine-3.23.0-released/#apk-tools-v3) 打包和签名。

## 首发前的安装验证

QEMU 直接加载内核和测试用 initramfs，在来宾里运行最小 OCI 容器。实际引导菜单、安装钩子和[容器引擎](kernel.md#docker-与-podman)仍需在目标系统上验证。

1. 在 `main` 上手动试跑，关闭 `publish`，开启 `trial_repository`。下载同一次运行的 `trial-repository` 和 `trial-report`。完整测试源只保留一天，默认不上传。
2. 按[试跑验签说明](signing.md#验证试跑报告)核对报告。将 `trial-repository` 解压到隔离的 HTTPS 站点，根目录应直接包含 `apt/`、`rpm/`、`apk/`、`keys/` 和 `source/`。测试机使用该站点作为 `BASE`，从已核对的报告取得 `archive.asc` 或 `kvmnet.ec.pub` 的 SHA-256 作为 `PIN`。每次试跑都会生成新密钥，禁止将测试公钥用作生产信任根。
3. 在有快照和控制台的 KVM 客户机上，按 [APT](apt.md)、[DNF](dnf.md)、[APK](apk.md) 的说明安装。覆盖两种架构及实际使用的引导器。按目标内存测试，Alpine 为 192 MiB，其余为 512 MiB。记录安装和生成 initramfs 时的可用空间及内存，检查有无 OOM。
4. 首次重启后核对 `uname -r`、`kvmnet status`、[网络设置](kernel.md)和远程连通性。再通过控制台实际启动发行版备用内核，确认[恢复步骤](recovery.md)可用。
5. 首次正式发布先保持调度关闭。用同一套正式密钥验证下一版升级，核对包管理器的版本排序、重启前后的默认启动项和回退能力。试跑密钥每次不同，重新导入测试公钥无法验证持续信任。

## 发布配置

自行托管时，将下文的 `REPO` 和安装说明中的 `BASE` 分别换成自己的仓库与 Pages 根地址。上传密钥前确认目标仓库和环境。

### 仓库设置

| GitHub 设置 | 值 |
| --- | --- |
| Settings → Pages → Build and deployment → Source | [GitHub Actions](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages#deploying-github-pages-artifacts) |
| Settings → Environments → `signing`、`github-pages` | [Selected branches and tags](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments#creating-an-environment)，只加分支 `main`。无人值守时关闭逐次人工审批 |
| Settings → Environments → `test-signing` | 保持空环境。试跑使用一次性密钥 |
| Settings → Rules → Rulesets | 保护 `main`，禁止强推和删除，建议合并前要求 Checks 通过。重点审核工作流、`ci/`、打包与安装脚本 |
| Settings → Secrets and variables → Actions → Variables | 首发时不建 `ENABLE_RELEASES`。确认升级通过后设置为 `true` |

工作流按任务申请[最小权限](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idpermissions)。仓库默认权限可保持只读。部署前用 `contents: read` 核对分支和最新发布，部署用 `pages: write` 和 `id-token: write`，创建 Release 用 `contents: write`。无需另建个人访问令牌。若限制标签创建，确保发布任务能创建项目的 `v*` 标签。

### 生成密钥

在配有 Git、GnuPG 2.4、OpenSSL 3.5 或更高版本的可信 Linux 主机上，从项目目录外调用 [密钥生成脚本](../ci/scripts/new-keys.sh)。使用一个全新的目录。

```sh
KEYGEN=/path/to/linux-kernel-bbrv3-server/ci/scripts/new-keys.sh
cd "$HOME" &&
sh "$KEYGEN" kvmnet-signing &&
cd ./kvmnet-signing
```

脚本生成 Ed25519、ECDSA P-384 和 ML-DSA-65 三套独立密钥。OpenPGP 用户 ID 固定为 `luft-linux-bbrv3-server archive`，有效期两年。CI 需要无口令私钥。将脚本输出的完整指纹和三份公钥摘要随密钥目录一起离线加密备份，供首次发布核对。限制本地访问，不要提交或打印私钥。将[续期](#续期与换钥)加入维护日历，首次提醒设在到期前 90 天。保留初次生成的 `gnupg/openpgp-revocs.d/` 吊销证书。

### 配置签名环境

在可信工作站进入密钥目录。用已登录的 GitHub CLI 和 GNU coreutils 执行以下 Bash 命令。[三个 Secret](https://cli.github.com/manual/gh_secret_set) 存储私钥的 Base64 编码，[三个 Variable](https://cli.github.com/manual/gh_variable_set) 固定签名身份。六项均属于 `signing` 环境。先核对公钥，再完整编码每份私钥，成功后才通过标准输入交给 `gh`。在子 shell 内[关闭命令跟踪](https://www.gnu.org/software/bash/manual/html_node/The-Set-Builtin.html)，避免打印私钥。

```bash
(
set +x
set -euo pipefail
REPO=LUFTSCH1/linux-kernel-bbrv3-server
gh auth status
FPR=$(gpg --homedir "$PWD/gnupg" --batch --with-colons --show-keys archive.asc |
    awk -F: '$1=="fpr" {n++; f=$10} END {if (n!=1 || !f) exit 1; print f}')
APK_PIN=$(sha256sum kvmnet.ec.pub | cut -d' ' -f1)
PQ_PIN=$(sha256sum kvmnet.mldsa.pub | cut -d' ' -f1)
for file in archive.secret kvmnet.ec kvmnet.mldsa; do test -s "$file"; done
upload_secret() {
    local encoded
    encoded=$(base64 -w0 < "$2")
    test -n "$encoded"
    printf '%s' "$encoded" | gh secret set "$1" --env signing --repo "$REPO"
}
upload_secret RELEASE_GPG_B64 archive.secret
upload_secret RELEASE_APK_B64 kvmnet.ec
upload_secret RELEASE_MLDSA_B64 kvmnet.mldsa
gh variable set GPG_FINGERPRINT --env signing --repo "$REPO" --body "$FPR"
gh variable set APK_PUBLIC_SHA256 --env signing --repo "$REPO" --body "$APK_PIN"
gh variable set MLDSA_PUBLIC_SHA256 --env signing --repo "$REPO" --body "$PQ_PIN"
)
```

每次正式发布时，[签名任务](../.github/workflows/release.yml)读取 `signing` 环境的三个变量，与实际签名密钥逐一核对。任一不符即停止。工作流从本次导出的 `archive.asc` 计算 SHA-256，从 OpenPGP 主密钥读取到期时间，无需另设变量。

[软件源首页](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)列出当前公钥下载链接、文件摘要、完整指纹和到期时间。每版 [Release 正文](../ci/publish/templates/release.md)从该版签名清单读取相同字段，三份公钥随 `verification.tar` 一同发布。无需手工发布公钥或编辑页面。

### 首次发布与自动构建

首次发布前确认默认分支的 Checks 和完整试跑均已通过，并完成安装和回退验证。先不设置 `ENABLE_RELEASES`。

1. 在 `main` 上手动运行 **Kernel release**，设置 `publish=true`、`force=false`、`trial_repository=false`。这一步会公开软件源和 Release。检查 `pages` 和 `release` 均成功。使用离线保存的公钥摘要[验证发布清单](signing.md#验证下载)，再核对 `manifest.json` 的 `keys` 和 `fingerprint`。按 [APT](apt.md)、[DNF](dnf.md)、[APK](apk.md) 指南从正式地址安装，核对候选版本与来源。
2. 上游和构建配方未变时，以相同参数新建一次运行。应只有 `plan` 执行，输出 `Already published`。`publish=false` 的试跑始终构建，不能验证去重。
3. 验证同一签名身份下的升级后，开启自动发布。若使用 `force=true` 验证升级，它会实际发布新修订版。

```sh
REPO=LUFTSCH1/linux-kernel-bbrv3-server
gh variable set ENABLE_RELEASES --repo "$REPO" --body true
```

启用后，默认分支每小时第 23 和第 53 分钟检查 Linux 与 Google BBR v3，每天计划检查 48 次。构建输入与最新正式发布相同时，流程在 `plan` 结束。需要构建时，`source` 先运行测试，再下载内核源码。

调度可能延迟或被跳过。公开仓库连续 60 天无活动时，GitHub 会[停用定时工作流](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows)。检查最近一次 `schedule` 运行中 `plan` 的实际执行状态。将仓库变量 `ENABLE_RELEASES` 改为 `false` 可暂停自动发布，不影响手动发布。

## Release 正文与软件源

[Release 模板](../ci/publish/templates/release.md)按格式和架构列出离线包直链。每个架构提供 7 个 DEB、7 个 RPM 和 1 个 APK。两个架构共 30 个包，另附 3 个文件。启动日志仅保存在 Actions。

| 文件 | 用途 |
| --- | --- |
| `install.sh` | 注册软件源并在线安装 |
| `verification.tar` | 校验清单及其两份签名、三把公钥、构建清单 `manifest.json` 及其签名 |
| `source.tar` | [对应源码](licensing.md#取得对应源码)、补丁、构建脚本、许可证、最终配置和模块清单 |

[GitHub 自动生成的两份源码快照](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases#about-releases)只包含项目仓库。内核与驱动的对应源码见 `source.tar`。

[渲染程序](../ci/publish/downloads.py)将文档链接固定到本次构建的提交，通过 [`gh release create --notes-file -`](https://cli.github.com/manual/gh_release_create#options) 发布。试跑和正式发布使用同一模板。保留正文末尾的两条 HTML 注释，供到期提醒和构建去重使用。

部署前检查当前分支的最新提交是否仍与构建计划一致。部署和创建 Release 前分别读取最新正式版，拒绝较旧的 Linux 版本或未递增的修订号。`force=true` 也遵守这两条规则。若同名标签已存在，GitHub [会忽略指定的目标提交](https://docs.github.com/en/rest/releases/releases#create-a-release)。两个阶段都会核对该标签指向的提交，发现冲突即停止，保留原标签。

[部署后检查](../ci/jobs/pages.py)通过 Pages 返回的 HTTPS 地址下载首页、对应源码及目录页、安装脚本、许可证、公钥、清单和签名、包管理索引及全部软件包。最多并发下载 4 个文件，总下载预算为 10 分钟。每个地址须直接返回 HTTP 200，文件摘要须与本轮发布一致。仅重试未通过的文件。全部通过后创建 Release。

Pages 部署成功后，站点已对外可见。若归档失败，先核查站点、草稿和标签。尚无更新版本时可[重跑失败的任务](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs#re-running-failed-jobs-in-a-workflow)。若部署前分支已更新，或运行提示计划过旧，请从最新提交新建运行。

Pages 只保留当前版本。客户端若看到旧索引中包路径返回 404，刷新索引后重试。[Pages 站点上限为 1 GB，月流量软限制为 100 GB](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits#usage-limits)。项目在 950 MB 处停止部署。大规模分发时应提前安排镜像和带宽。

## 续期与换钥

正式 OpenPGP 密钥用于 APT、RPM 和 Release，默认有效期两年。试跑密钥只用一天。APK 的 P-384 公钥和 Release 的 ML-DSA-65 公钥都是独立的裸公钥，没有证书到期日。

`plan` 检查最新 Release 的 OpenPGP 到期时间，剩余不超过 90 天时输出 Actions 警告，未触发编译时也会检查。此警告不负责发送通知。发布任务不回写 Secrets，也不自动替客户端更换信任材料。

1. 把仓库变量 `ENABLE_RELEASES` 设为 `false`，等待正在发布的任务完成。取出最近一次完整备份，在仓库外执行下列命令。目标目录必须尚不存在。

   ```sh
   KEYGEN=/path/to/linux-kernel-bbrv3-server/ci/scripts/new-keys.sh
   cd "$HOME" &&
   sh "$KEYGEN" --renew kvmnet-signing kvmnet-renewed
   ```

2. 脚本在新目录导入原密钥，使用 [`gpg --quick-set-expire`](https://www.gnupg.org/documentation/manuals/gnupg/OpenPGP-Key-Management.html#index-quick_002dset_002dexpire) 将有效期设为从操作日起两年。确认完整指纹与两份 OpenSSL 公钥摘要保持不变，OpenPGP 到期时间延后。保存新的 `archive.asc` 摘要，加密备份新目录并保留原吊销证书。
3. 保留旧公钥、摘要和客户端配置。仅更新 `signing` 环境的 `RELEASE_GPG_B64`。

   ```bash
   (
   set +x
   set -euo pipefail
   REPO=LUFTSCH1/linux-kernel-bbrv3-server
   encoded=$(base64 -w0 < "$HOME/kvmnet-renewed/archive.secret")
   test -n "$encoded"
   printf '%s' "$encoded" | gh secret set RELEASE_GPG_B64 --env signing --repo "$REPO"
   )
   ```

4. **在旧期限内先发布新索引，再更新客户端。** 手动以 `publish=true`、`force=true` 发布。密钥不参与构建去重，强制构建会生成新修订。核对 Pages 的 `keys/archive.asc` 和 Release 的 `verification.tar` 中的 `archive.asc`、指纹与新到期时间。分别用新旧公钥验证已上线的索引。
5. 核对两页自动展示的新摘要和到期时间，按[客户端续期步骤](signing.md#更新已有客户端的公钥)在旧期限前更新已有主机。确认三种客户端的升级结果，再恢复调度。下次续期使用本次新备份作为输入。

项目用 [GnuPG `export-minimal`](https://manpages.debian.org/trixie/gpg/gpg.1.en.html#export-minimal) 仅保留最新自签名。若先换公钥，旧 `InRelease` 的签署时间早于该自签名。Debian 13 和 Ubuntu 26.10 的 APT 在此情况下报 `No binding signature at time`。验证历史 Release 时使用该版的公钥和已核对的摘要。

密钥丢失、泄露或需变更签名身份时，按换钥处理。停止使用受影响的私钥，发布吊销信息，通过独立渠道分发新信任根，验证客户端后再恢复发布。续期保留私钥，无法处置泄露。

## 更新规则

- 试构建、手动发布和定时轮询[共用一个队列](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency#example-queueing-multiple-pending-runs)。一次执行一轮，最多另有 100 轮等待。新轮询不会替换排队中的手动任务。部署前仍核对默认分支头、标签与上一正式版，过期计划会停止。
- 官方 Actions 跟踪维护者的[主版本标签](https://docs.github.com/en/actions/how-tos/create-and-publish-actions/release-and-maintain-actions)。同一主版本可随标签更新。标签可移动，[安全性与固定提交不同](https://docs.github.com/en/actions/reference/security/secure-use)。依赖主版本升级由 Dependabot 提议，签名凭据只传给正式签名步骤。
- [检测程序](../ci/upstream/planning.py) 只跟踪 [kernel.org](https://www.kernel.org/releases.json) 的 `latest_stable.version`。新发布的正式版即使仍标为 `mainline` 也会入选。LTS 和 RC 的更新不会触发构建。字段缺失、版本无效、明细不符或版本回退时，停止本轮发布，等待下次轮询。源码版本 `7.4` 对应包版本 `7.4.0`。
- 跟踪 [Google 的 `v3`](https://github.com/google/bbr/blob/v3/README.md) 与最新的日期分支或标签。识别 `bbr-v3-YYYY-MM-DD-NN` 和 `bbrv3-YYYY-MM-DD` 两种命名，同日按序号排序。同名分支和标签指向不同提交时两者都参与检测。剥离附注标签后，先在已获取的历史中排除其他候选的祖先，再按提交时间选择。旧日期分支和实验分支不参与检测。
- 受监测的 Google 引用、Linux 版本或构建配方变化会触发构建。配方覆盖 `LICENSE`、`ci/`、`config/`、`packaging/`、`patches/`、`setup/` 和发布工作流。版本附加递增秒级修订号，同一个 Linux 版本换补丁也会更新 ABI。`force=true` 可重新构建相同输入。
- 试构建和正式发布仅在确定要编译内核时[解析 LLVM](../ci/upstream/llvm.py)。以 [LLVM 最新正式发布](https://github.com/llvm/llvm-project/releases/latest)为准，自动跟进新主版本，排除草稿和预发布版本。六个任务使用[同一个正式标签和工具链来源](#llvm-版本与构建中断)。LLVM 更新本身不触发构建。
- `plan` 在 `ubuntu-latest` 上记录本轮 Ubuntu 版本（`llvm.ubuntu`）。六个编译任务按同一版本使用 [GitHub 的原生镜像](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)，amd64 使用 `ubuntu-<版本>`，arm64 使用 `ubuntu-<版本>-arm`。这样即使 `latest` 正在分批切换，也能避免混用不同代的 Ubuntu 构建环境。
- [准备源码](../ci/jobs/source.py) 按 [kernel.org 签名说明](https://www.kernel.org/signature.html) 验证解压后的 tar，校验签名者完整主密钥指纹。公钥依次从 WKD、[kernel.org 开发者公钥库](https://korg.docs.kernel.org/pgpkeys.html#importing-keys) 和 Ubuntu 公钥服务器查找。通过 HTTPS 获取 Google 仓库，按完整提交 ID 固定版本，并验证[补丁基线](#补丁基线)可从目标 Linux 标签追溯。Google 提交不强制验证 GPG 签名。
- `source` 任务核对 Google 变更范围，在临时 Git 索引中统一 BBR 的注册名和构建目标，再与 Linux 稳定版做三方合并。合并结果必须改动 `tcp_bbr.c`。省略的文件必须与转换后的目标内容一致。最终差异保存在 `bbr.patch`，供全部构建任务共用。
- [编译](../ci/kernel/build.py) 和 [打包](../ci/packaging/native.py) 无发布密钥。[download-artifact v8](https://github.com/actions/download-artifact/releases/tag/v8.0.0) 在传输摘要不符时终止任务。`manifest.json` 和六份构建记录中的 `source_sha256` 列出 Linux 压缩包、分离签名和 `bbr.patch` 的摘要。解包前和签名前分别重算。签名任务核对原始计划、Google 提交、签名者、构建矩阵和签名前的包摘要，再用 `kernel.config` 与启动日志复核[构建署名](kernel.md#构建署名与二进制清理)、[工具链与内存记录](kernel.md#编译器与内存)。只有部署任务持有 Pages 写权限，只有最后归档任务持有 Release 写权限。
- Alpine 构建任务交付未签名的 APK。签名任务核对构建清单和包的 SHA-256 后，仅在 `apk adbsign` 首次签名时允许读取未签名输入。随后用仓库公钥验包，再生成签名索引。遇到 `UNTRUSTED signature` 时，按日志中的步骤区分签名、验包和索引错误。客户端必须保持验签。
- 仅将本工作流创建的正式版本标为 latest。请保留正文中的构建标记。下一次调度会重新检查未归档的更新。

## 命名与升级

DEB 和 RPM 每种架构各有七个包，分别为内核镜像、[AMD 计算模块](amdgpu.md)、[NVIDIA 计算模块](nvidia.md)、三者各自的跟踪包以及共享的 DRM 核心模块。两种架构共 28 个常规包，另有 2 个 APK。普通安装只拉取内核及其跟踪包。

[命名规则](../ci/core/naming.py)对两个架构和三种格式统一生效。以下文件名使用示例版本和摘要。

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

| 路径 | 验证方式 |
| --- | --- |
| `apt/dists/stable/` | APT 验证 InRelease 或 Release.gpg，再按索引校验两个架构的包。离线 DEB 通过双签名校验清单验证 |
| `rpm/{x86_64,aarch64}/` | rpmsign 签署每个 RPM，主索引、文件清单和变更记录用 gzip 压缩，单独签署 `repodata/repomd.xml` |
| `apk/{x86_64,aarch64}/` | apk-tools 3 对包与 Packages.adb 使用ECDSA P-384 签名 |
| `keys/` | `archive.asc` 供 APT、RPM 和发布清单使用，`kvmnet.ec.pub` 供 APK 使用，`kvmnet.mldsa.pub` 供发布清单使用 |
| `manifest.json` 与 `SHA256SUMS` | 前者有 OpenPGP 签名。后者覆盖构建清单及其签名、公钥、软件包、安装脚本、许可证、源码归档和单独提供的源码文件，须同时验证 Ed25519 和 ML-DSA-65 |

签名任务将同一个 OpenPGP 完整指纹传给 [RPM 4.20](https://rpm.org/docs/4.20.x/man/rpmsign.8.html) 的 `%_gpg_name` 和 [RPM 6](https://rpm.org/docs/6.0.x/man/rpmsign.1) 的 `%_openpgp_sign_id`。每个包都必须在只导入本次公钥的独立密钥库中通过 `rpmkeys` 校验，才能生成仓库索引。

[验签步骤与兼容范围](signing.md)包括完整发布、单个附件和试跑报告的验证方法。工作流会拒绝不匹配的算法或公钥。

## 许可证与源码归档

发布前核对[许可证与对应源码](licensing.md)。签名任务用 `git archive` 从计划指定的提交生成项目源码包。Pages 的 `source/` 与 Release 的 `source.tar` 提供相同的源码、补丁、最终配置和模块清单，均可按 `SHA256SUMS` 验证。源码占用站点空间，不随包安装。保留完整的 Release，避免旧版对应源码随 Pages 更新而失去下载入口。

升级驱动或改变模块拆分时，根据源文件头和构建清单复核 [DEB 版权文件](https://www.debian.org/doc/debian-policy/ch-docs.html#copyright-information)、[RPM 分包许可](https://docs.fedoraproject.org/en-US/legal/license-field/) 和 [APK 许可表达式](https://github.com/alpinelinux/abuild/blob/master/APKBUILD.5.scd)。[通知收集脚本](../ci/upstream/licenses.py)保留上游注释，不能替代新增依赖的许可审查。

## 补丁基线

Google 可能从 Linux 网络开发分支的普通提交开始维护补丁。准备源码时，流水线只拉取目标 Linux 标签的近期提交历史，遍历包含已合并分支的提交图，再沿 Google 分支的第一父提交链向前检查最多 128 个提交，寻找最近的共同提交。找不到基线、遇到未经确认的合并或 Google 版本已全部进入上游时，停止发布。

[2026 年 9 月的 Google 补丁](https://github.com/google/bbr/compare/c1c3d01e3a9038d3e8f497e773e1f7b5d6b8212a...674859761ded9f32690c7bdaf22ef585531452ed)单独提供 `TCP_CONG_BBR3`。[源码准备](../ci/upstream/bbr.py)使用 [Git 临时索引](https://git-scm.com/docs/git-update-index#_using_cacheinfo_or_info_only)生成两棵临时树。基线取已验签的 Linux `tcp_bbr.c`，目标取 Google 的完整 v3 实现，只改公开注册名。保留上游许可、版本和内部符号。Kconfig 沿用 `TCP_CONG_BBR`、`DEFAULT_BBR` 和 `DEFAULT_TCP_CONG="bbr"`，保留 v3 帮助文本。Kbuild 保留原生 `tcp_bbr.o` 和 Linux 的其他编译规则。原始提交与分支保持不变。

[三方合并规则](../ci/upstream/ports.py)处理以下相邻改动。

| 文件 | 保留的 Linux 改动 | 合入的 Google 改动 |
| --- | --- | --- |
| [tcp.c](https://github.com/gregkh/linux/blob/v7.3.10/net/ipv4/tcp.c) | 断开连接时清零 `rcv_collapse_credit` | 同时清零 `fast_ack_mode` |
| [tcp.h](https://github.com/torvalds/linux/blob/v7.4/include/linux/tcp.h) | `CONFIG_BPF` 条件块及其 `bpf_tcp_ops_flags` 字段 | 在条件块外增加 `fast_ack_mode` 和 `tlp_orig_data_app_limited` 位域 |

用 [`git apply --3way`](https://git-scm.com/docs/git-apply) 合入转换后的差异。只有出现冲突时，才从 [`diff3`](https://git-scm.com/docs/git-merge#_how_to_resolve_conflicts) 读取 Linux、共同基线和 Google 三方的冲突片段。匹配时忽略水平空白和单行块注释，输出保留原文。同一文件的其他干净改动由 Git 合入。遇到未知冲突或同一文件内有多处冲突时停止构建。最终差异保存在 `bbr.patch`。

## Python 检查

运行脚本使用 Python 3.11 及以上版本的标准库。[清单类型](../ci/core/models.py)描述任务间的 JSON 字段。新增字段时同步修改生成端、消费端和[测试样本](../tests/fixtures.py)。

在项目根目录运行与 [Checks](../.github/workflows/check.yml) 相同的检查。开发工具由 pipx 隔离安装。

```sh
(
set -eu
pipx run --spec 'mypy~=2.1.0' mypy
pipx run --spec 'ruff~=0.15.14' ruff check ci tests
pipx run --spec 'ruff~=0.15.14' ruff format --check ci tests
sh tests/check.sh
)
```

## 本地复现与冲突处理

在与 `ubuntu-latest` 对应的干净 Ubuntu 原生 x86_64 或 aarch64 构建机上准备 Git、curl、GnuPG、Python 3.11+、sudo 和 Docker。每次编译使用独立的干净检出目录，避免复用生成树。[构建依赖脚本](../ci/scripts/install-build-tools.sh)从 Ubuntu 安装通用依赖，再按计划安装 LLVM。

```sh
(
set -eu
python3 -m ci.jobs.plan
arch=$(uname -m)
sh ci/scripts/install-build-tools.sh "$arch" --manifest work/plan.json
sh tests/guest/boot.sh --preflight "$arch"
sh tests/check.sh
python3 -m ci.jobs.source
python3 -m ci.jobs.build deb
)
```

[测试用 initramfs](../tests/guest/initramfs.Dockerfile) 在原生架构的 Debian 13 容器内组装。BusyBox、网络工具、动态库和 TCP 测试程序都来自同一构建环境。Ubuntu 构建机可能已安装 [`amd64v3` 软件包](https://ubuntu.com/project/docs/how-ubuntu-is-made/concepts/supported-architectures/)，直接复制到来宾会让缺少 AVX 的 `qemu64` 在执行 `/init` 时触发非法指令。

编译前，amd64 预检用 `qemu-x86_64` 在备用 CPU 模型上运行 BusyBox，解析 `/init`。两种架构都在 `chroot` 中检查 `ip`、`tc`、`nft`、`runc` 和 `insmod`，再以暂停状态创建 QEMU 设备。编译后，QEMU 直接加载内核和 initramfs，VirtIO 网卡关闭 PXE ROM。

APK 的 `.ko.gz` 在打包所用的 Alpine 容器环境中用 `kmod` 生成依赖索引，并用 `modprobe --show-depends` 验证解析。构建机和测试来宾的 `kmod` 可能未启用 zlib。启动脚本按目标内核的依赖索引收集模块。来宾先在内存中解压 APK 模块，再按依赖顺序用 `insmod` 加载。

启动失败时，先查看串口日志中的首个错误和 `KVMNET-FAIL` 的阶段名。已生成的配置和串口日志会保存为 `diagnostics-<格式>-<架构>`，保留一天。

最后一个参数可选 `deb`、`rpm`、`apk`。

重放已发布版本时，跳过重新规划和生成补丁。

1. 按[验签说明](signing.md#验证下载)核对 `verification.tar` 和 `source.tar`，检出清单中的项目提交。在 `llvm.ubuntu` 对应版本的 Ubuntu 上操作。
2. 将 `verification.tar` 中的 `manifest.json` 和 `source.tar` 中的 `linux-<版本>.tar.xz`、`linux-<版本>.tar.sign`、`bbr.patch` 放在 `out/source/` 下。DEB 和 RPM 还需 `open-gpu-kernel-modules-<版本>.tar.gz`。[解包前检查](../ci/kernel/build.py)会核对 Linux 归档、分离签名和补丁的摘要。
3. 用 `sh ci/scripts/install-build-tools.sh "$(uname -m)" --manifest out/source/manifest.json` 安装原版工具链，再执行预检和 `python3 -m ci.jobs.build deb` 等构建命令。若原版使用 APT，旧修订可能已被上游移除。本地默认[构建署名](kernel.md#构建署名与二进制清理)为 `local-build`，签名密钥由本轮构建生成。

### LLVM 版本与构建中断

**Checks** 使用 [Ubuntu 发行版的默认工具链](https://ubuntu.com/developers/docs/reference/availability/llvm/)，只验证编译和链接流程。[Ubuntu 软件仓库](https://ubuntu.com/project/docs/how-ubuntu-is-made/concepts/package-archive/)按发行版维护软件包，版本可以落后于 LLVM 上游。

**Kernel release** 的试构建和正式发布都跟踪上游正式标签。`plan` 解析标签所指向的完整提交号，为六个任务选择同一个来源。`force` 只跳过去重检查。

1. 首选 [kernel.org 的 ClangBuiltLinux 工具链](https://www.kernel.org/pub/tools/llvm/)。它从正式标签构建，只打包编译 Linux 所需的工具。两个架构的归档都已列出时，计划将各自的 SHA-256 写入 `llvm.sha256`。每个任务复核归档摘要，按 [kernel.org 的方式](https://www.kernel.org/signature.html)对解压后的 tar 验签，再核对 Clang 和 LLD 报告的版本及提交号。工具链安装到工作区的 `work/` 下。
2. 若归档尚未齐备，查询 [apt.llvm.org](https://apt.llvm.org/) 中对应 Ubuntu 代号和 LLVM 主版本的仓库。两架构的 Clang、LLD 和 LLVM 必须有同一修订。解析器核对正式版本号和包版本中至少 12 位的 Git 提交前缀，将匹配的最新共同修订写入 `llvm.package`。APT 使用限定到该源的密钥验签。

按 [Kconfig](https://docs.kernel.org/kbuild/kconfig.html) 的依赖规则解析配置。编译前和签名前都要核对最终配置，包括 BBR 内建与默认选择、模块签名和压缩方式。除了 `CONFIG_CLANG_VERSION` 与 `CONFIG_LLD_VERSION`，还会检查 `CONFIG_CC_VERSION_TEXT` 中的完整提交号或 APT 构建修订，防止混用同版本的其他构建。

[apt.llvm.org 按分支更新](https://blog.llvm.org/2017/03/some-news-about-aptllvmorg.html)。例如，`llvm-toolchain-resolute-23` 跟踪 LLVM 23 稳定分支。上游[递增补丁版本号](https://github.com/llvm/llvm-project/commit/e3402e4cd501672ff251ab6f628e225720c3b893)后，软件源就可能发布下一版本的快照。即使版本号相同，分支也可能已有正式标签之后的提交。

在与计划任务相同的 Ubuntu 版本上运行 `python3 -m ci.jobs.llvm --latest`，查看本轮可能选用的版本、提交及归档摘要或 APT 修订。此命令不会安装工具。

| 现象 | 处理 |
| --- | --- |
| `No common LLVM` | 两个来源均未备齐同一正式标签的工具链。定时任务标记 `Build deferred`，下次轮询重查。手动运行会报错，待工具链可用后新建运行。 |
| 索引异常、摘要或签名不符、提交不匹配 | 终止本轮，核查对应来源和签名人。安装阶段不切换来源。读取元数据时，短暂的连接或服务故障最多重试两次。 |
| 计划中的软件包在编译前撤下 | 新建运行以重新选择整套工具链，避免混用两轮制品。 |

### AMD 驱动更新

AMDGPU 和 KFD 来自同一份 Linux 源码，随内核更新。每个常规构建先用 QEMU 强制验签并加载 AMDGPU，再[分离 DRM 模块](../ci/kernel/amdgpu.py)，保留原路径。两种 GPU 驱动都精确依赖同一修订的 `linux-drm-<ABI>` 或 `kvmnet-drm-<ABI>`，其中只有 `drm.ko` 和许可文件。签名任务复查 `boot-amdgpu.log` 中的内核版本和检查结果。

若出现跨包依赖错误，检查 `modules.dep` 和 NVIDIA 模块的 `modinfo -F depends`。普通服务器需要的依赖保留在基础包，两种 GPU 共用的依赖放入 DRM 包。改动后分别验证基础包、两种单独选装和同时选装。

### NVIDIA 驱动更新

[驱动版本](../ci/core/naming.py)、[上游提交和源包 SHA-256](../ci/upstream/archives.py)属于构建配方。更新时核对 [NVIDIA 官方发布](https://github.com/NVIDIA/open-gpu-kernel-modules/tags)、固件和用户态包的可用性，同步修改版本、提交、摘要和安装示例。源包只下载一次，编译和归档前分别核对摘要。GitHub 重新生成归档导致字节变化时，先对照固定提交的文件树再更新摘要。

[模块构建](../ci/kernel/nvidia.py)使用完整的 [Kbuild 导出符号表](https://docs.kernel.org/kbuild/modules.html)和同一套 LLVM。资源管理器单独编译，从本轮的 `sch_pie` 编译记录中提取 [x86](https://github.com/torvalds/linux/blob/v7.4/arch/x86/Makefile) 或 [arm64](https://github.com/torvalds/linux/blob/v7.4/arch/arm64/Makefile) 分支保护选项，并保留内核处理空指针检查和有符号溢出的选项。

[UVM 补丁](../patches/nvidia/uvm-620.85.02.patch)让显存块和点对点映射复用同一份页面记录。补丁随源包归档。升级驱动时检查上游是否已修复，再决定移除补丁和应用步骤，或针对新版本重新验证。不要跳过应用失败的补丁。

安装阶段核对模块集合、版本、ABI、依赖，再用本轮内核证书[验证剥离后的模块签名](../ci/scripts/verify-modules.sh)。发布签名任务不执行驱动源码。四个常规构建中任一项不兼容都会停止发布。升级驱动前须给使用旧跟踪包的节点安排维护窗口。

### BBR 移植冲突

遇到移植冲突时检查 `work/linux` 的未合并索引和实际变更。只处理相应 Linux 系列与 Google 提交的冲突，以转换后的原生 BBR 目标为准，使用目标原版源码生成完整、可干净应用的 Git 差异，放入 `patches/<主版本.次版本>/<Google完整SHA>.patch`。这个文件替换自动差异，必须覆盖整套 v3 变更。下次 Google 提交变更即失效。遇到新基线、路径、算法注册方式或 Kconfig 改名时，应先确认上游演进，更新检查和测试后重新试跑。不要忽略冲突或取消启动检查。

## 维护依据

[GitHub Pages 工作流](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages) · [调度行为](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule) · [Debian 内核钩子](https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html) · [APT 仓库签名](https://manpages.debian.org/testing/apt/apt-secure.8.en.html) · [DNF 配置](https://dnf.readthedocs.io/en/latest/conf_ref.html) · [RPM 签名](https://rpm-software-management.github.io/rpm/man/rpmsign.1) · [APK v3 仓库](https://man.archlinux.org/man/apk-repositories.5.en)
