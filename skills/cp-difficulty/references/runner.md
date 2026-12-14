# 运行接口

需要Python 3.8+标准库和已登录的Codex CLI。单题使用 teacher_student.py，批量评审与审计使用 benchmark.py。协议版本为 `cpscore-difficulty-color-v1-dialogue`，策略修订 17。各阶段评分的分项均使用整数 1～7，未知填 0。清单冻结色阶与脚本，旧版运行使用各自的冻结脚本，历史分项不自动换算。

```sh
python3 scripts/teacher_student.py --input problem.json --out run/problem
python3 scripts/teacher_student.py --input problem.json --mode deep --out run/deep
python3 scripts/benchmark.py audit --case run/problem
python3 -m unittest discover -s tests -v
```

## 固定 K 与运行快照

从仓库运行时自动查找 `resources/algorithm-catalog/catalog.json`。独立安装可从 CPscore 根目录调用，或将 `CPSCORE_CATALOG` 指向共享目录或 JSON 文件。显式路径优先，文件错误直接报告。未找到默认目录时仍可记录评审，涉及目录知识的终评待复核。独立运行测试请提供共享目录。

评分回复在 `required_knowledge` 逐项给出规范名 `name` 和必要性 `reason`，见[评分规范](rubric.md#四维)。程序按精确名称核对，先校正 K，再查组合表。K 变化时原有偏离理由失效，无法唯一校正的越界评分待复核。报告列出依据，`rating_check.knowledge` 保存稳定 ID、K、未匹配项，`corrections` 保存改动。未经复核的缺项不导出预测。

单题将名称、ID、K 冻结到 `frozen/knowledge.json`，批次与单题清单均记录 `knowledge_sha256`。恢复须匹配原表，历史审计只读冻结快照。洛谷注释更新不影响 K 快照。第一阶段盲读不提供知识表。

## 输入与C统计

```json
{
  "id": "demo",
  "statement_md": "题面、范围、输入输出及样例",
  "environment": "C++17, stdin/stdout, standard templates allowed",
  "solutions": [{
    "method_id": "method_1",
    "editorial_md": "完整正确题解",
    "std": {
      "language": "cpp17",
      "interface": "stdin_stdout",
      "code": "完整源码",
      "template_regions": [{"start_line": 1, "end_line": 20, "label": "通用工具"}]
    }
  }]
}
```

environment、std和template_regions可省略。结构化标签、来源题号及历史预测字段会被拒绝，自由文本中的线索需在准备材料时移除。

模板范围按原始源码1起始物理行标注，须按顺序、不重叠且处于源码内。词法计数忽略空行与纯注释行，保留字符串、字符和raw string内的注释符号。只扣除明确标注的模板范围，普通template声明列为未确认候选。Student只收到数值统计，源码、模板标签与完整题解由Teacher读取。

## 模式与预算

单题与批量均支持 `--mode standard|deep`，命令行优先于配置。新运行省略模式时默认 `standard`，包括沿用未写 mode 的旧配置时。配置可省略，或仅写需要覆盖的顶层字段。指定角色时提供该角色的完整设置。两种模式分别使用独立输出目录。

```json
{
  "mode": "standard",
  "teacher": {"model": "gpt-6.3-astra", "reasoning_effort": "medium", "timeout_seconds": 180, "max_output_tokens": 2500},
  "student": {"model": "gpt-6.3-astra", "reasoning_effort": "medium", "timeout_seconds": 180, "max_output_tokens": 3500},
  "max_rounds": 3,
  "max_hints": 2,
  "attempts": 1,
  "student_stage_budgets": [],
  "max_total_calls": 0
}
```

普通模式默认两次 Teacher 调用。`teacher-blind` 仅传题面和环境，不传题号、实现统计、经验、量规或参考解。`teacher-final-rating` 在新会话读取冻结盲读、完整材料、统计和评分依据，核实路线后定档。无学生作答，`solution_verdict=not_attempted`。每阶段最多尝试 `attempts` 次，总上限默认 `2*attempts`，可用 `max_total_calls` 进一步限制，至少两次，盲读为终评预留一次。

max_output_tokens通过CLI rollout budget配置，采样权重1、输入权重0、enforce_limit开启。接口报告超限用量时拒收响应。精确中途截断粒度尚未验证，超时或预算耗尽可能缺少最终用量。CLI功能及字段需由所用版本支持。[配置说明](https://learn.chatgpt.com/docs/config-file/config-sample) · [配置schema](https://learn.chatgpt.com/docs/config-schema.json)

## 深度评审

运行顺序为 Teacher 独立初评、Student 盲解与逐轮核查、Student 评分回应、Teacher 最终定档。Teacher 初评阶段没有 Student 输入。Student 的每轮探索在核查前冻结，候选通过即停止探索。评分回应只收到两份数值评分中的 Teacher 初评分数及 Student 自己的评估和公开轨迹。

`max_rounds` 默认 3，每轮各一次 Student 探索和 Teacher 核查。`max_hints` 为 0～2。Teacher 核查动作是 verified、continue、challenge、hint 或 stop。`student_stage_budgets` 可逐轮覆盖推理强度、超时和输出预算，讨论沿用 Student 基础预算。

`max_total_calls=0` 使用 `2*max_rounds+3`，默认最多 9 次，至少需要 5 次。各阶段可以在 `attempts` 与剩余总预算内重试。解题和核查的重试还消耗各自的探索预算，并为必须完成的后续阶段预留调用。已有核查记录时，后续作答或核查耗尽尝试只结束探索，终评使用此前已核查的作答。中断和未经核查的当轮响应留档。讨论或终评耗尽有效尝试时保留记录和失败状态。Teacher 最终判分与候选验证分别记录。

### 断言与每轮监督

Student的claims包含唯一且不可复用的ID，推荐用当前轮 `rN_` 前缀、kind、text、evidence、depends_on和assistance_ids。kind覆盖observation、algorithm、proof、time_complexity、space_complexity。新断言可引用本轮或先前断言，依赖必须已知且无环。旧断言不可覆盖。

Teacher在同一次调用中输出逐项claim_checks、依赖影响、候选检查和最多一条Hint。全部新断言以及Student质疑的旧核查都必须覆盖。各项判断为correct、incorrect、incomplete，整轮另标stalled或candidate_complete。错误反馈需说明具体问题，反例记录输入、Student预期、实际结果及分析依据。尚未核实的反例保留不确定性。

一个Student断言包含多个实质性主张时，Teacher可用原ID加`.subpart`逐项核查。子检查归属原断言，综合保留错误或缺口，不能生成Student未提交的完成证据。披露元数据为空时，记录实际纠错理由或Hint原文。

Teacher的纠错及必要Hint全部公开给下一轮Student。每条纠错或候选缺口具有C开头的援助ID，Hint具有H开头的ID，记录实际披露。错误或未确认前提导致后续结论blocked，已经blocked的结论须再次核查才能确认。依赖援助前提时来源继承到后续结论。

Student可通过review_responses接受核查，或给理由质疑Teacher的结论、证明要求和反例。未解决争议保留disputed。Teacher撤回错误检查且确认原断言时恢复正确状态，原始误判和争议记录继续保存。

### 候选完成门槛

Student用solution中的algorithm_id、proof_ids、time_id及space_id指定自己的候选路线。非空引用必须指向Student已有断言。verified需要类型对应的完整算法、证明、最坏时间和空间，proof_ids至少包含一条proof断言，也可包含已论证的支持性质，例如数值安全界。候选缺少构件时仍交给Teacher核查，程序保持unverified并记录缺口。

Teacher候选检查包含完整性、正确性、时间、空间四项及针对实际方案的counterexample_search。verified须满足四项passed、明确尝试反例且未发现、全部候选引用已确认、Student自身材料完整。证明缺口、依赖失效、争议或未核实搜索结果均保留unverified，发现错误可记rejected并在剩余预算内返回Student修正。

核查中未发现反例仅记录搜索结果。Teacher补写的参考证明不能成为Student完成证据。verified表示通过本系统的检查门槛，模型判错、形式化证明及真实OJ AC分别说明。

## 最终评分与文件

深度模式下，Teacher 对照自己的初评、Student 盲评和评分回应，结合参考解与作答轨迹评估必要步骤、未覆盖瓶颈、可避免的绕路和更简另解。最终评级和理由由 Teacher 给出，结果标明评分依据可信度和候选状态。两种模式均按[组合表](rubric.md#全组合参考档)计算参考区间，并校正初评和终评中的查表错误。若教师给出的档位超出唯一参考值且无明确的偏离依据，程序按参考值校正综合档位。校正后的初评用于讨论，校正后的终评用于导出，原始回复和校正明细保留在审计记录里。偏离参考区间须有满分路线依据并满足分项下限。低于下限的初评不予接受，暂评不用于讨论，终评标为 `needs_review`。终评无依据偏离且无法唯一校正，或评分依据不足时，同样标为 `needs_review`。

| 文件 | 内容 |
| --- | --- |
| manifest.json、item.json、frozen/ | 材料、版本、配置、CLI 及源码冻结 |
| coding-metrics.json | 标准程序统计与公开数值子集 |
| teacher-blind.json | 普通模式的冻结盲读记录 |
| snapshots/、state.json、student-frozen.json | 深度模式的学生断言、核查、援助及冻结轨迹 |
| calls/阶段/ | 实际请求、预算、首个有效响应、失败和用量 |
| result.json | 模式配置、Teacher 最终评级及对应模式的证据 |
| report.md、difficulty.svg | Teacher 最终评分及综合理由 |
| prediction.json、status.json | 可导出预测与运行状态 |

恢复重放已接受的响应并核对材料、配置和快照；预算不重置。历史运行用各自的 `frozen/scripts/teacher_student.py` 恢复。audit 按模式重建每次请求和评级，检查盲读或作答轨迹、隔离、顺序、用量及用户报告。

## 启动与失败定位

每次调用启动独立临时会话，单次命令内复用临时 SQLite 目录，避免反复重建 CLI 索引。各调用另建工作目录与日志，退出时清理临时目录。默认单次超时 180 秒，包含 CLI 启动。自定义超时仍按配置执行。

先看 `status.json` 或批量 `run.json` 的失败阶段，再查对应 `calls/阶段/attempt-N/` 下的 `record.json`、`stderr.txt` 和 `transport.json`。`before thread.started` 表示尚未收到会话 ID，单凭超时不能认定原因。若同时出现 app-server 初始化权限错误，检查启动环境是否允许 Codex CLI 运行。`after thread.started` 表示已收到会话 ID，可进一步查看服务错误与用量。失败尝试计入预算，耗尽后原目录只重放失败。排除故障后重跑需新目录。

## 批量评审与性能

```sh
python3 scripts/benchmark.py run --inputs inputs.jsonl --config config.json --out run/batch
python3 scripts/benchmark.py score --run run/batch --labels reference.jsonl
python3 scripts/benchmark.py compare-performance --old-case old-case --new-case new-case --out performance.json
```

同一修订下可用 compare-performance 比较同题、同模型的两种模式，单次成本对照不能证明准确率变化。参考评级每行含 `id`、`scale`、`level`，例如 `{"id":"demo","scale":"cpscore-color-v1","level":4.5}`。批量运行冻结预测后才评分。只比较同一色阶的标签，旧题库上的历史评级用原协议和冻结脚本复现。放宽到部分结果时仍保留覆盖率和失败记录。
