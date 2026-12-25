# 开发与审查

## 从哪里改起

从仓库根目录运行 `python3 -m ci.jobs.<任务>`。入口解析参数并组装下列模块。任务之间通过[清单](ci/core/models.py)和[产物](ci/core/artifacts.py)交接，禁止导入其他任务的入口。

| 要改的行为 | 实现目录 | 入口或检查 |
| --- | --- | --- |
| 清单、包名、架构、产物路径、传输 | `ci/core/` | [命名规则](ci/core/naming.py) |
| 上游版本、签名来源、补丁、工具链 | `ci/upstream/` | `plan`、`source`、`llvm` |
| Kconfig、Kbuild、模块和驱动 | `ci/kernel/`、`config/`、`patches/` | `build` |
| 分包和包格式 | `ci/packaging/` | `build` |
| 软件源、签名、下载和页面 | `ci/publish/` | `sign`、`pages`、`release` |
| 构建机准备和密钥工具 | `ci/scripts/` | [构建](docs/maintainers/build.md) · [发布](docs/maintainers/release.md) |
| 包内公共工具和发行版钩子 | `packaging/common/`、`packaging/{deb,rpm,apk}/` | `sh tests/packaging/boot-policy.sh` |
| 独立安装器和验签工具 | `setup/` | [下载与验签](docs/install/verify.md) |

按 [David Parnas 的模块划分准则](https://john.cs.olemiss.edu/~hcc/csci658/notes/localcopy/Parnas_Criteria_Decomposing.pdf#page=4)把会一起变动的规则放在一起。格式细节留在各打包器中。公共约定只能依赖标准库和本包，依赖方向参见 [Martin Fowler 的分层实践](https://martinfowler.com/bliki/PresentationDomainDataLayering.html)。使用 [PEP 8 推荐的绝对导入](https://peps.python.org/pep-0008/#imports)，导入模块时不启动任务。

运行 `python3 -m ci.jobs.release` 时，必须显式选择 `--preview`、`--check-deployment` 或 `--publish`。只有 `--publish` 会创建 Release。

测试放入 `tests/` 下与实现同名的包。修改内核配置后，先运行 `python3 -m unittest -v tests.kernel.test_config`。引导测试所需的文件放在 `tests/guest/`。

文档按 Daniele Procida 的[文档分类方法](https://diataxis.fr/compass/)归入 `docs/install/`、`docs/maintainers/` 或 `docs/reference/`，并更新[索引](docs/README.md)。

## 在处理逻辑旁写明依据

Shell、Python、Actions、打包模板、配置片段、补丁和测试须遵守该规则。每项处理都要在对应位置写明适用条件、为何这样做、依据中的具体要求，并附能直接定位条款或能定位到对应条款最近位置的 URL 链接。沿用所在文件的注释语言。

- **标准要求**。写出条款名、字段、选项或接口约定，区分强制要求、建议和可选行为。链接优先指向规范的章节锚点。
- **上游行为**。文档未写明的执行顺序、文件格式和兼容边界，要核对受支持版本的实现。用[固定版本的源码行链接](https://docs.github.com/en/repositories/working-with-files/using-files/getting-permanent-links-to-files#creating-a-permanent-link-to-a-code-snippet)，优先固定提交。版本变化时复核引用。
- **工程实践**。只采用可核实、由资深工程师本人发表或维护的实践，注明作者或维护者、出处、适用范围和选择理由。例如 [Marc Brooker 对重试抖动的分析](https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/)解释了分散重试的作用，具体重试次数由本项目决定。
- **项目取舍**。明确哪些阈值和例外由项目选择，说明约束、失效方式及如何验证。引用实际依赖的机制和测试依据，不得把本地策略写成上游规定。

同一条款支撑的连续步骤可共用一段注释。分支改变前提、引入回退、绕过默认行为或依赖执行顺序时，在分支旁另写原因。严格 JSON 等不允许注释的格式，在读写它的代码处说明。补丁说明放在差异正文之前，生成文件的依据放在生成器中。

注释要解释决策，保持与代码同步。参见 Guido van Rossum、Barry Warsaw 和 Alyssa Coghlan 的 [PEP 8 注释规则](https://peps.python.org/pep-0008/#comments)及 [Linux 编码规范第 8 节](https://docs.kernel.org/process/coding-style.html#commenting)。

## 提交前复查

1. 依次核对每个处理分支、引用的版本和原文。区分程序实际验证的内容与仍需实机验证的内容。
2. 在 Linux 上运行 `sh tests/check.sh`。离线检查会发现缺失的引用和部分不稳定链接。条款能否支持结论仍需逐项审阅。
3. 按改动范围复测失败路径。改动配置要比较六组最终配置，改动打包要检查实际归档、安装、升级与恢复，改动构建流程要核对[试构建与正式发布](docs/maintainers/release.md)中的验收项。
4. 修复发现的问题后，重新审查差异和引用，重复相关验证。提交说明记录动机和行为边界，交接时列出未运行的测试。
