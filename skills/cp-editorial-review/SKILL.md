---
name: cp-editorial-review
description: 依据原稿审核算法竞赛题解的数学、算法、论证和样例，分任务记录、补查遗漏并评分。文风、格式与代码按需审核。
---

# 题解审核

## 审核标准与范围

按本技能给出 CPScore 结论和评分。仅应用户明确要求核验平台规范或按外部评分表评分，结果另报。

取得题面、全部约束和完整题解，确定目标读者。默认审核内容，合并询问尚未明确的文风与格式选项，可先核验内容。代码仅在用户明确要求时核验。只审核时保留原稿。

## 审核流程

1. 固定题面和原稿版本，建立对象及适用检查项。
2. 分任务核验，记录路线、执行者、范围和对象结果。同一模型可完成全流程，也可按需委派专项。
   - **内容** 按[内容核验](references/content.md)检查全部方案，逐步手算正文演示。[同题复用证据](references/content.md#同题证据复用)，[首次读到关键声明时](references/content.md#首次读到关键声明时)验证，[首次拟扣分时](references/content.md#首次拟扣分时)就地裁定。代码按启用范围静态对照。
   - **文风** 启用时按[文风](references/writing.md)逐节提取核心与新增信息，对可删并、重组处比较改前改后。
   - **格式** 启用时运行 Linter，按[格式协议](references/format.md)裁定候选并逐类补查全文。工具不可用时按同一协议人工查。
3. 检查覆盖，定向补查缺口。已有拒绝理由仍查完其他适用项。
4. 复用核验记录，按[量规](references/rubric.md)去重、评分并报告。重审列新增、撤销、改级及原文依据。

## 审核对象与记录

为章节或主要段落建立带稳定 ID 和原文位置的对象，覆盖首尾、附注、引用、图片和代码块。另列关键声明与推导、各方案、样例和必要附件。启用代码时才取专用附件，为每份实现单列 `content.code`。委派沿用同一对象和检查项。

每条结果给具体依据。通过项简记所查关系或边界，候选记录位置、核实结论和证据。

## 覆盖检查与补查

对照全文和已启用规则检查对象、适用维度、结果及候选裁定，含格式结果。有 Python 时运行 `scripts/check_coverage.py` 核对记录和来源绑定，否则人工按同一接口核对。主审判断覆盖和依据是否充分，只补查漏项、未确定或证据不足处。剩余缺口按量规报告。

## 记录接口

覆盖记录可暂存 `/tmp/review.json`，格式裁定另存。

```json
{
  "version": 2,
  "reading_requested": false,
  "format_requested": false,
  "sources": [{"id": "s1", "path": "/tmp/original.md", "sha256": "原文件字节的SHA256"}],
  "objects": [{
    "id": "p1", "source": "s1", "start": 0, "end": 23,
    "excerpt": "该对象起始处的原文短摘录",
    "checks": ["content.rules"]
  }],
  "results": [
    {"object": "p1", "check": "content.rules", "status": "issue", "basis": "原文未规定空区间是否参与计数", "findings": ["f1"]}
  ],
  "findings": [{"id": "f1", "objects": ["p1"], "status": "confirmed", "basis": "指出缺少定义的原句及其对计数的影响"}]
}
```

- `reading_requested`、`format_requested` 按已确定的任务范围显式填写布尔值。旧版记录（`version: 1`）沿用文风必查的覆盖规则。
- `sources` 登记原稿及范围内附件，题面可作外部依据。相对路径基于记录目录。保留原始换行，`start/end` 按 UTF-8 解码后的字符作零起点左闭右开区间。`excerpt` 为范围起始的非空精确摘录。图示用文字锚点记录结果及未取得范围。
- `checks` 在判断前确定，采用 `content.`、`reading.` 或 `format.` 前缀，后缀为具体维度。每个启用任务须覆盖登记来源的所有非空白内容。章节对象可与重要声明对象重叠，漏列的声明先补对象再入账。
- `results` 按对象与检查项一一对应，`status` 取 `checked/issue/uncertain/not_applicable`，`basis` 非空。不适用须给适用性理由。`issue` 关联已确认发现，`findings` 是候选问题 ID 列表。
- 顶层 `findings` 的 `status` 取 `confirmed/rejected/uncertain`。每项关联原文对象和依据，由对应结果引用。

工具输出 `records_complete/incomplete/invalid`，分别退出 0/1/2。

## 报告

默认在对话给 Markdown，用户要求保存时写成文件。以 `# CPScore · 题解审核` 开头，列合规和完成状态、10 分制评分与档次、文风／格式／代码启用情况及剩余缺口。注明材料、规则和脚本版本及可取得的模型和推理设置。

按“内容问题”“格式问题”列缺陷，文风归内容，省略空的格式清单。每项给类别、级别／扣分、位置、短摘录、依据、影响和改法。主线问题写明应保留的核心、遮蔽信息和调整顺序。样例有误给手算。覆盖记录用于内部查漏，静态核验与实际通过分别说明。

## 随包工具

在 Skill 目录运行，Python 3.8+ 标准库。覆盖工具读取上述记录，格式命令用于已启用的任务，接口见[格式审核](references/format.md#来源绑定与合并)。

```sh
python3 scripts/check_coverage.py /tmp/review.json
python3 scripts/check_coverage.py /tmp/review.json --format-scan /tmp/format-scan.json
python3 scripts/format_lint.py /path/to/editorial.md
python3 scripts/format_lint.py --decisions /tmp/format-decisions.json /path/to/editorial.md
```
