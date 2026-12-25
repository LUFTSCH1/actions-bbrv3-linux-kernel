# 本地构建与故障排查

[试构建与正式发布](release.md) · [版本与更新规则](../reference/pipeline.md) · [开发与审查](../../CONTRIBUTING.md)

## Python 检查

运行脚本使用 Python 3.11 及以上版本的标准库。[清单类型](../../ci/core/models.py)描述任务间的 JSON 字段。新增字段时同步修改生成端、消费端和[测试样本](../../tests/fixtures.py)。

在 Linux 上安装 Git、ShellCheck 和 pipx，在仓库根目录运行以下检查。[Checks](../../.github/workflows/check.yml) 还会在容器中验证签名和安装流程。

```sh
(
set -eu
pipx run --spec 'mypy~=2.1.0' mypy
pipx run --spec 'ruff~=0.15.14' ruff check ci tests
pipx run --spec 'ruff~=0.15.14' ruff format --check ci tests
python3 -m tests.project --shellcheck
sh tests/check.sh
)
```

## 本地复现与冲突处理

在与 `ubuntu-latest` 对应的干净 Ubuntu 原生 x86_64 或 aarch64 构建机上准备 Git、curl、GnuPG、Python 3.11+、sudo 和 Docker。每次编译使用独立的干净检出目录，避免复用生成树。[构建依赖脚本](../../ci/scripts/install-build-tools.sh)从 Ubuntu 安装通用依赖，再按计划安装 LLVM。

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

[测试用 initramfs](../../tests/guest/initramfs.Dockerfile) 在原生架构的 Debian 13 容器内组装。BusyBox、网络工具、动态库和 TCP 测试程序都来自同一构建环境。Ubuntu 构建机可能已安装 [`amd64v3` 软件包](https://ubuntu.com/project/docs/how-ubuntu-is-made/concepts/supported-architectures/)，直接复制到来宾会让缺少 AVX 的 `qemu64` 在执行 `/init` 时触发非法指令。

编译前，amd64 预检用 `qemu-x86_64` 在备用 CPU 模型上运行 BusyBox，解析 `/init`。两种架构都在 `chroot` 中检查 `ip`、`tc`、`nft`、`runc` 和 `insmod`，再以暂停状态创建 QEMU 设备。编译后，QEMU 直接加载内核和 initramfs，VirtIO 网卡关闭 PXE ROM。

APK 的 `.ko.gz` 在打包所用的 Alpine 容器环境中用 `kmod` 生成依赖索引，并用 `modprobe --show-depends` 验证解析。构建机和测试来宾的 `kmod` 可能未启用 zlib。启动脚本按目标内核的依赖索引收集模块。来宾先在内存中解压 APK 模块，再按依赖顺序用 `insmod` 加载。

启动失败时，先查看串口日志中的首个错误和 `KVMNET-FAIL` 的阶段名。已生成的配置和串口日志会保存为 `diagnostics-<格式>-<架构>`，保留一天。

最后一个参数可选 `deb`、`rpm`、`apk`。

重放已发布版本时，跳过重新规划和生成补丁。

1. 按[验签说明](../install/verify.md#验证下载)核对 `verification.tar` 和 `source.tar`，检出清单中的项目提交。在 `llvm.ubuntu` 对应版本的 Ubuntu 上操作。
2. 将 `verification.tar` 中的 `manifest.json` 和 `source.tar` 中的 `linux-<版本>.tar.xz`、`linux-<版本>.tar.sign`、`bbr.patch` 放在 `out/source/` 下。DEB 和 RPM 还需 `open-gpu-kernel-modules-<版本>.tar.gz`。[解包前检查](../../ci/kernel/build.py)会核对 Linux 归档、分离签名和补丁的摘要。
3. 用 `sh ci/scripts/install-build-tools.sh "$(uname -m)" --manifest out/source/manifest.json` 安装原版工具链，再执行预检和 `python3 -m ci.jobs.build deb` 等构建命令。若原版使用 APT，旧修订可能已被上游移除。本地默认[构建署名](../reference/kernel.md#构建署名与二进制清理)为 `local-build`，签名密钥由本轮构建生成。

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

AMDGPU 和 KFD 来自同一份 Linux 源码，随内核更新。每个常规构建先用 QEMU 强制验签并加载 AMDGPU，再[分离 DRM 模块](../../ci/kernel/amdgpu.py)，保留原路径。两种 GPU 驱动都精确依赖同一修订的 `linux-drm-<ABI>` 或 `kvmnet-drm-<ABI>`，其中只有 `drm.ko` 和许可文件。签名任务复查 `boot-amdgpu.log` 中的内核版本和检查结果。

若出现跨包依赖错误，检查 `modules.dep` 和 NVIDIA 模块的 `modinfo -F depends`。普通服务器需要的依赖保留在基础包，两种 GPU 共用的依赖放入 DRM 包。改动后分别验证基础包、两种单独选装和同时选装。

### NVIDIA 驱动更新

[驱动版本](../../ci/core/naming.py)、[上游提交和源包 SHA-256](../../ci/upstream/archives.py)属于构建配方。更新时核对 [NVIDIA 官方发布](https://github.com/NVIDIA/open-gpu-kernel-modules/tags)、固件和用户态包的可用性，同步修改版本、提交、摘要和安装示例。源包只下载一次，编译和归档前分别核对摘要。GitHub 重新生成归档导致字节变化时，先对照固定提交的文件树再更新摘要。

[模块构建](../../ci/kernel/nvidia.py)使用完整的 [Kbuild 导出符号表](https://docs.kernel.org/kbuild/modules.html)和同一套 LLVM。资源管理器单独编译，从本轮的 `sch_pie` 编译记录中提取 [x86](https://github.com/torvalds/linux/blob/v7.4/arch/x86/Makefile) 或 [arm64](https://github.com/torvalds/linux/blob/v7.4/arch/arm64/Makefile) 分支保护选项，并保留内核处理空指针检查和有符号溢出的选项。

[UVM 补丁](../../patches/nvidia/uvm-620.85.02.patch)让显存块和点对点映射复用同一份页面记录。补丁随源包归档。升级驱动时检查上游是否已修复，再决定移除补丁和应用步骤，或针对新版本重新验证。不要跳过应用失败的补丁。

安装阶段核对模块集合、版本、ABI、依赖，再用本轮内核证书[验证剥离后的模块签名](../../ci/scripts/verify-modules.sh)。发布签名任务不执行驱动源码。四个常规构建中任一项不兼容都会停止发布。升级驱动前须给使用旧跟踪包的节点安排维护窗口。

### BBR 移植冲突

遇到移植冲突时检查 `work/linux` 的未合并索引和实际变更。只处理相应 Linux 系列与 Google 提交的冲突，以转换后的原生 BBR 目标为准，使用目标原版源码生成完整、可干净应用的 Git 差异，放入 `patches/<主版本.次版本>/<Google完整SHA>.patch`。这个文件替换自动差异，必须覆盖整套 v3 变更。下次 Google 提交变更即失效。遇到新基线、路径、算法注册方式或 Kconfig 改名时，应先确认上游演进，更新检查和测试后重新试跑。不要忽略冲突或取消启动检查。

## 补丁基线

Google 可能从 Linux 网络开发分支的普通提交开始维护补丁。准备源码时，流水线只拉取目标 Linux 标签的近期提交历史，遍历包含已合并分支的提交图，再沿 Google 分支的第一父提交链向前检查最多 128 个提交，寻找最近的共同提交。找不到基线、遇到未经确认的合并或 Google 版本已全部进入上游时，停止发布。

[2026 年 9 月的 Google 补丁](https://github.com/google/bbr/compare/c1c3d01e3a9038d3e8f497e773e1f7b5d6b8212a...674859761ded9f32690c7bdaf22ef585531452ed)单独提供 `TCP_CONG_BBR3`。[源码准备](../../ci/upstream/bbr.py)使用 [Git 临时索引](https://git-scm.com/docs/git-update-index#_using_cacheinfo_or_info_only)生成两棵临时树。基线取已验签的 Linux `tcp_bbr.c`，目标取 Google 的完整 v3 实现，只改公开注册名。保留上游许可、版本和内部符号。Kconfig 沿用 `TCP_CONG_BBR`、`DEFAULT_BBR` 和 `DEFAULT_TCP_CONG="bbr"`，保留 v3 帮助文本。Kbuild 保留原生 `tcp_bbr.o` 和 Linux 的其他编译规则。原始提交与分支保持不变。

[三方合并规则](../../ci/upstream/ports.py)处理以下相邻改动。

| 文件 | 保留的 Linux 改动 | 合入的 Google 改动 |
| --- | --- | --- |
| [tcp.c](https://github.com/gregkh/linux/blob/v7.3.10/net/ipv4/tcp.c) | 断开连接时清零 `rcv_collapse_credit` | 同时清零 `fast_ack_mode` |
| [tcp.h](https://github.com/torvalds/linux/blob/v7.4/include/linux/tcp.h) | `CONFIG_BPF` 条件块及其 `bpf_tcp_ops_flags` 字段 | 在条件块外增加 `fast_ack_mode` 和 `tlp_orig_data_app_limited` 位域 |

用 [`git apply --3way`](https://git-scm.com/docs/git-apply) 合入转换后的差异。只有出现冲突时，才从 [`diff3`](https://git-scm.com/docs/git-merge#_how_to_resolve_conflicts) 读取 Linux、共同基线和 Google 三方的冲突片段。匹配时忽略水平空白和单行块注释，输出保留原文。同一文件的其他干净改动由 Git 合入。遇到未知冲突或同一文件内有多处冲突时停止构建。最终差异保存在 `bbr.patch`。
