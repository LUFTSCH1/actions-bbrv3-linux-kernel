# 试构建与正式发布

[发布工作流](../../.github/workflows/release.yml) 使用一个 GitHub 仓库、一个 Pages 站点和每版一份 GitHub Release。Pages 提供最新软件源，Release 保存二进制包、对应源码和验证记录。仓库不包含生产密钥。

[本地构建与故障排查](build.md) · [更新判定与软件源布局](../reference/pipeline.md) · [实机性能对照](benchmark.md)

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

**Checks** 和 **Kernel release** 共用[选版规则](../../tests/publish/clients.py)和[仓库测试](../../tests/publish/repositories.sh)。每个客户端都在断网容器中检查 x86_64 和 aarch64 两套索引、签名、软件包和依赖。APT 和 DNF 还检查每个包的版本与架构，并逐项核对跟踪包、内核、DRM 和两种显卡驱动之间的精确版本依赖。日志记录镜像摘要、系统版本和包管理器版本。

| 发行版 | 测试版本 |
| --- | --- |
| [Fedora](https://hub.docker.com/_/fedora#user-content-fedora) | 最新稳定版，使用发行版默认的 `dnf` |
| [Rocky Linux](https://docs.rockylinux.org/releases/#current-supported-releases) | 最近两个主版本，各取该主版本的滚动镜像 |
| [Debian](https://www.debian.org/releases/) | `stable` 和 `oldstable` |
| [Alpine](https://alpinelinux.org/releases/) | 最近两个稳定分支，按 `主版本.次版本` 选取 |
| [Ubuntu](https://hub.docker.com/_/ubuntu#user-content-whats-in-this-image) | 最新 LTS（`ubuntu:latest`）和最新正式版（`ubuntu:rolling`） |

测试版本随官方镜像更新。APK 继续用 [Alpine 3.23](https://alpinelinux.org/posts/alpine-3.23.0-released/#apk-tools-v3) 打包和签名。

## 首发前的安装验证

QEMU 直接加载内核和测试用 initramfs，在来宾里运行最小 OCI 容器。实际引导菜单、安装钩子和[容器引擎](../reference/kernel.md#docker-与-podman)仍需在目标系统上验证。

1. 在 `main` 上手动试跑，关闭 `publish`，开启 `trial_repository`。下载同一次运行的 `trial-repository` 和 `trial-report`。完整测试源只保留一天，默认不上传。
2. 按[试跑验签说明](../install/verify.md#验证试跑报告)核对报告。将 `trial-repository` 解压到隔离的 HTTPS 站点，根目录应直接包含 `apt/`、`rpm/`、`apk/`、`keys/` 和 `source/`。测试机使用该站点作为 `BASE`，从已核对的报告取得 `archive.asc` 或 `kvmnet.ec.pub` 的 SHA-256 作为 `PIN`。每次试跑都会生成新密钥，禁止将测试公钥用作生产信任根。
3. 在有快照和控制台的 KVM 客户机上，按 [APT](../install/apt.md)、[DNF](../install/dnf.md)、[APK](../install/apk.md) 的说明安装。覆盖两种架构及实际使用的引导器。按目标内存测试，Alpine 为 192 MiB，其余为 512 MiB。记录安装和生成 initramfs 时的可用空间及内存，检查有无 OOM。
4. 首次重启后核对 `uname -r`、`kvmnet status`、[网络设置](../reference/kernel.md)和远程连通性。再通过控制台实际启动发行版备用内核，确认[恢复步骤](../install/recovery.md)可用。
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

在配有 Git、GnuPG 2.4、OpenSSL 3.5 或更高版本的可信 Linux 主机上，从项目目录外调用 [密钥生成脚本](../../ci/scripts/new-keys.sh)。使用一个全新的目录。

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

每次正式发布时，[签名任务](../../.github/workflows/release.yml)读取 `signing` 环境的三个变量，与实际签名密钥逐一核对。任一不符即停止。工作流从本次导出的 `archive.asc` 计算 SHA-256，从 OpenPGP 主密钥读取到期时间，无需另设变量。

[软件源首页](https://luftsch1.github.io/linux-kernel-bbrv3-server/#signing-keys)列出当前公钥下载链接、文件摘要、完整指纹和到期时间。每版 [Release 正文](../../ci/publish/templates/release.md)从该版签名清单读取相同字段，三份公钥随 `verification.tar` 一同发布。无需手工发布公钥或编辑页面。

### 首次发布与自动构建

首次发布前确认默认分支的 Checks 和完整试跑均已通过，并完成安装和回退验证。先不设置 `ENABLE_RELEASES`。

1. 在 `main` 上手动运行 **Kernel release**，设置 `publish=true`、`force=false`、`trial_repository=false`。这一步会公开软件源和 Release。检查 `pages` 和 `release` 均成功。使用离线保存的公钥摘要[验证发布清单](../install/verify.md#验证下载)，再核对 `manifest.json` 的 `keys` 和 `fingerprint`。按 [APT](../install/apt.md)、[DNF](../install/dnf.md)、[APK](../install/apk.md) 指南从正式地址安装，核对候选版本与来源。
2. 上游和构建配方未变时，以相同参数新建一次运行。应只有 `plan` 执行，输出 `Already published`。`publish=false` 的试跑始终构建，不能验证去重。
3. 验证同一签名身份下的升级后，开启自动发布。若使用 `force=true` 验证升级，它会实际发布新修订版。

```sh
REPO=LUFTSCH1/linux-kernel-bbrv3-server
gh variable set ENABLE_RELEASES --repo "$REPO" --body true
```

启用后，默认分支每小时第 23 和第 53 分钟检查 Linux 与 Google BBR v3，每天计划检查 48 次。构建输入与最新正式发布相同时，流程在 `plan` 结束。需要构建时，`source` 先运行测试，再下载内核源码。

调度可能延迟或被跳过。公开仓库连续 60 天无活动时，GitHub 会[停用定时工作流](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows)。检查最近一次 `schedule` 运行中 `plan` 的实际执行状态。将仓库变量 `ENABLE_RELEASES` 改为 `false` 可暂停自动发布，不影响手动发布。

## Release 正文与软件源

[Release 模板](../../ci/publish/templates/release.md)按格式和架构列出离线包直链。每个架构提供 7 个 DEB、7 个 RPM 和 1 个 APK。两个架构共 30 个包，另附 3 个文件。启动日志仅保存在 Actions。

| 文件 | 用途 |
| --- | --- |
| `install.sh` | 注册软件源并在线安装 |
| `verification.tar` | 校验清单及其两份签名、三把公钥、构建清单 `manifest.json` 及其签名 |
| `source.tar` | [对应源码](../reference/licensing.md#取得对应源码)、补丁、构建脚本、许可证、最终配置和模块清单 |

[GitHub 自动生成的两份源码快照](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases#about-releases)只包含项目仓库。内核与驱动的对应源码见 `source.tar`。

[渲染程序](../../ci/publish/downloads.py)将文档链接固定到本次构建的提交，通过 [`gh release create --notes-file -`](https://cli.github.com/manual/gh_release_create#options) 发布。试跑和正式发布使用同一模板。保留正文末尾的两条 HTML 注释，供到期提醒和构建去重使用。

部署前检查当前分支的最新提交是否仍与构建计划一致。部署和创建 Release 前分别读取最新正式版，拒绝较旧的 Linux 版本或未递增的修订号。`force=true` 也遵守这两条规则。若同名标签已存在，GitHub [会忽略指定的目标提交](https://docs.github.com/en/rest/releases/releases#create-a-release)。两个阶段都会核对该标签指向的提交，发现冲突即停止，保留原标签。

[部署后检查](../../ci/jobs/pages.py)通过 Pages 返回的 HTTPS 地址下载首页、对应源码及目录页、安装脚本、许可证、公钥、清单和签名、包管理索引及全部软件包。最多并发下载 4 个文件，总下载预算为 10 分钟。每个地址须直接返回 HTTP 200，文件摘要须与本轮发布一致。仅重试未通过的文件。全部通过后创建 Release。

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
5. 核对两页自动展示的新摘要和到期时间，按[客户端续期步骤](../install/verify.md#更新已有客户端的公钥)在旧期限前更新已有主机。确认三种客户端的升级结果，再恢复调度。下次续期使用本次新备份作为输入。

项目用 [GnuPG `export-minimal`](https://manpages.debian.org/trixie/gpg/gpg.1.en.html#export-minimal) 仅保留最新自签名。若先换公钥，旧 `InRelease` 的签署时间早于该自签名。Debian 13 和 Ubuntu 26.10 的 APT 在此情况下报 `No binding signature at time`。验证历史 Release 时使用该版的公钥和已核对的摘要。

密钥丢失、泄露或需变更签名身份时，按换钥处理。停止使用受影响的私钥，发布吊销信息，通过独立渠道分发新信任根，验证客户端后再恢复发布。续期保留私钥，无法处置泄露。

## 维护依据

[GitHub Pages 工作流](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages) · [调度行为](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule) · [Debian 内核钩子](https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html) · [APT 仓库签名](https://manpages.debian.org/testing/apt/apt-secure.8.en.html) · [DNF 配置](https://dnf.readthedocs.io/en/latest/conf_ref.html) · [RPM 签名](https://rpm-software-management.github.io/rpm/man/rpmsign.1) · [APK v3 仓库](https://man.archlinux.org/man/apk-repositories.5.en)
