# CPScore 1.0

CPScore 是一套供强推理 LLM 调用的算法竞赛审题 Skills，覆盖题面、题解、标程、数据、题目质量、难度及整场比赛。每个 Skill 自带执行流程和专业 Reference，可以独立安装。

欢迎大家加群529960835（qq）反馈问题。

## 八个 Skills

| Skill | 功能 |
| --- | --- |
| [cp-statement-review](docs/cp-statement-review.md) | 核验任务规格和样例，按需审核文风、格式和附件代码。 |
| [cp-editorial-review](docs/cp-editorial-review.md) | 核验声明、推导与全题覆盖，按需审核文风、格式和参考代码。 |
| [cp-solution-review](docs/cp-solution-review.md) | 对照题解审核 std 的正确性、资源开销与实现表达。 |
| [cp-data-review](docs/cp-data-review.md) | 证实错解并核实原集漏检，评价实际计分影响。 |
| [cp-quality-review](docs/cp-quality-review.md) | 依据人类题解检索先例，评价考点原创性与设计质量。 |
| [cp-difficulty](docs/cp-difficulty.md) | 默认 Teacher 两阶段独评，可选师生深度评审，支持 CPscore 整档和相邻双色半档。 |
| [cp-contest-review](docs/cp-contest-review.md) | 赛前分析整套题的区分度、做题体验与组合质量。 |
| [cp-performance-predict](docs/cp-performance-predict.md) | 通过多维画像比较完整解法路线，提炼能力瓶颈与表现差异。 |

## 安装与调用

下载仓库 ZIP，或克隆后复制所需 Skill 的整个目录。以 Codex 全局安装为例：

```sh
git clone https://github.com/SemsueZhang/CPscore.git
cd CPscore
mkdir -p "$HOME/.agents/skills"
cp -R skills/cp-editorial-review "$HOME/.agents/skills/"
```

在宿主会话中提供材料并调用：

```text
$cp-editorial-review 结合 statement.md 审核 editorial.md，给出评分、证据和修改建议。
```

审核类 Skill 默认在对话中交付 Markdown 报告，要求保存时才写文件。题目难度评审使用 Python 3.8+ 和已登录的 Codex CLI，自动保存可恢复的评审记录。单题和批量均可加 `--mode deep` 启用深度评审，详见[运行接口](skills/cp-difficulty/references/runner.md)。

[安装、更新与卸载](install.md)说明 Codex、Claude Code、OpenCode 和 DeepSeek Harness 的安装位置与调用方式。[使用文档](docs/README.md)说明各项材料、输出和边界。[标程审核示例](examples/solution-review.md)演示缺陷定位与评分。

八个 Skill 可按需使用同一份 [Algorithm Catalog](docs/algorithm-catalog.md)，以 OI Wiki 为主要来源，统一算法名称、别名、知识 ID、洛谷标签映射及知识门槛参考，独立保存有限题目标签样本。通过 `CPSCORE_CATALOG` 指向公共目录，独立安装的 Skill 也无需各自保存数据副本。

## 仓库结构

```text
CPscore/
├── README.md
├── LICENSE
├── install.md
├── skills/       # 八个独立 Skill，含 references/ 和必要的 scripts/
├── resources/    # 一份共享算法目录与可选查询工具
├── docs/         # 用户说明
└── examples/     # 少量自包含示例
```

本仓库发行正式 Skills 与少量可复现示例，不包含 Benchmark 或真实选手数据。
