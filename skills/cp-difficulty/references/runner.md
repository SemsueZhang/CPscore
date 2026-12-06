# 运行接口

需要Python 3.8+标准库和已登录的Codex CLI。单题使用 teacher_student.py，批量评审与审计使用 benchmark.py。协议版本为 `cpscore-difficulty-color-v1-dialogue`，策略修订 9。清单冻结色阶、公开锚题与脚本，旧版运行使用各自的冻结脚本。

```sh
python3 scripts/teacher_student.py --input problem.json --config config.json --out run/problem
python3 scripts/benchmark.py audit --case run/problem
python3 -m unittest discover -s tests -v
```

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

Student 的探索、评分讨论与补充评分均收到冻结的锚题摘要，Teacher 可从 Student 上下文核对。同名题或题号命中锚题别名时，程序省略该锚题。构造测试集时需另行排除已匿名化的同题或直接变体。

模板范围按原始源码1起始物理行标注，须按顺序、不重叠且处于源码内。词法计数忽略空行与纯注释行，保留字符串、字符和raw string内的注释符号。只扣除明确标注的模板范围，普通template声明列为未确认候选。Student只收到数值统计，源码、模板标签与完整题解由Teacher读取。

## 预算与状态流

```json
{
  "teacher": {"model": "gpt-6.1-sol", "reasoning_effort": "medium", "timeout_seconds": 90, "max_output_tokens": 2500},
  "student": {"model": "gpt-6.1-sol", "reasoning_effort": "medium", "timeout_seconds": 90, "max_output_tokens": 3500},
  "max_rounds": 3,
  "max_hints": 2,
  "attempts": 1,
  "student_stage_budgets": [],
  "max_total_calls": 0
}
```

max_rounds为Student探索实际调用上限，默认3。max_hints为0～2。student_stage_budgets为空或逐阶段覆盖reasoning_effort、timeout_seconds、max_output_tokens。模型与基础预算仍可按角色分别配置。

每次Student输出后都执行一次Teacher合并检查。Student本轮同时维护provisional_rating，Teacher将逐项核查、候选验证、反例挑战、必要纠错／Hint及评分依据核查放在同一次调用中。动作是verified、continue、challenge、hint或stop。verified后停止解题探索，评分一致时立即结束并直接生成报告。

max_total_calls是每题总调用上限，0按 `2*max_rounds+1` 自动计算，默认7。通常最多6次调用，简单题首次通过只用2次。只在必需评分字段缺失且没有可恢复的历史暂定评级时，允许一次Student补充评分，总上限仍生效。每次探索预留本轮Teacher调用，重试消耗角色及总预算，补充评分也只有一次实际尝试。

调度器保留首次障碍、断言与来源、援助历史，Student只接收精简账本和最新公开反馈。相同方案换ID不算新进展，未修复候选复用未通过的核查。新的证明、重要修正、新争议或Teacher撤回误判允许重新验证。重复Hint被阻止，弱Hint无效时可在预算内升级。

停止后有候选但未验证时记unverified，无完整候选时记incomplete。报告保存双方评分提议，达成一致后使用共同结论，并确定性附上最新核查事实。总预算不足且所有暂定评级都缺少必要字段时保留待复核及完整记录，输出有效率据实计入。

max_output_tokens通过CLI rollout budget配置，采样权重1、输入权重0、enforce_limit开启。接口报告超限用量时拒收响应。精确中途截断粒度尚未验证，超时或预算耗尽可能缺少最终用量。CLI功能及字段需由所用版本支持。[配置说明](https://learn.chatgpt.com/docs/config-file/config-sample) · [配置schema](https://learn.chatgpt.com/docs/config-schema.json)

## 断言与每轮监督

Student的claims包含唯一且不可复用的ID，推荐用当前轮 `rN_` 前缀、kind、text、evidence、depends_on和assistance_ids。kind覆盖observation、algorithm、proof、time_complexity、space_complexity。新断言可引用本轮或先前断言，依赖必须已知且无环。旧断言不可覆盖。

Teacher在同一次调用中输出逐项claim_checks、依赖影响、候选检查和最多一条Hint。全部新断言以及Student质疑的旧核查都必须覆盖。各项判断为correct、incorrect、incomplete，整轮另标stalled或candidate_complete。错误反馈需说明具体问题，反例记录输入、Student预期、实际结果及分析依据。尚未核实的反例保留不确定性。

一个Student断言包含多个实质性主张时，Teacher可用原ID加`.subpart`逐项核查。子检查归属原断言，综合保留错误或缺口，不能生成Student未提交的完成证据。披露元数据为空时，记录实际纠错理由或Hint原文。

Teacher的纠错及必要Hint全部公开给下一轮Student。每条纠错或候选缺口具有C开头的援助ID，Hint具有H开头的ID，记录实际披露。错误或未确认前提导致后续结论blocked，已经blocked的结论须再次核查才能确认。依赖援助前提时来源继承到后续结论。

Student可通过review_responses接受核查，或给理由质疑Teacher的结论、证明要求和反例。未解决争议保留disputed。Teacher撤回错误检查且确认原断言时恢复正确状态，原始误判和争议记录继续保存。

## 候选完成门槛

Student用solution中的algorithm_id、proof_ids、time_id及space_id指定自己的候选路线。非空引用必须指向Student已有断言。verified需要类型对应的完整算法、证明、最坏时间和空间，proof_ids至少包含一条proof断言，也可包含已论证的支持性质，例如数值安全界。候选缺少构件时仍交给Teacher核查，程序保持unverified并记录缺口。

Teacher候选检查包含完整性、正确性、时间、空间四项及针对实际方案的counterexample_search。verified须满足四项passed、明确尝试反例且未发现、全部候选引用已确认、Student自身材料完整。证明缺口、依赖失效、争议或未核实搜索结果均保留unverified，发现错误可记rejected并在剩余预算内返回Student修正。

核查中未发现反例仅记录搜索结果。Teacher补写的参考证明不能成为Student完成证据。verified表示通过本系统的检查门槛，模型判错、形式化证明及真实OJ AC分别说明。

## 最终评分与文件

Student每轮给出精简的provisional_rating，包含 CPscore 整档或半档、K/T/R/C 及已有经历依据。Teacher在合并检查中核查事实，通过rating_response给出评分提议、accept／propose／unavailable立场及理由。accept须与Student主档和全部四维相同，程序逐项核验。独立失败、首轮障碍、纠错和提示来源由调度器保存，后续理解不能覆盖早先记录。

程序将双方确认的提议作为最终评级。Student可恢复更早的完整暂定评级，Teacher输入明确包含该份内容。存在分歧时继续有预算的讨论，解法已verified后进入rating_only，保留原候选与核查结果，仅更新评分。讨论占用原有Student／Teacher调用预算。预算耗尽仍有分歧时标unresolved并保存双方意见。

仅当Student必需评分字段缺失且无法恢复时，允许一次补充评分，使用基础Student预算。Teacher已有完整提议及事实核查，Student补充答复与其主档和全部四维相同才构成接受。存在分歧时保留待复核。原始评级及各轮提议均保留。

result保留原始评级、rating_source_round、process_evidence与置信度。事实依据有问题或评分未达成一致时标needs_review。达成一致且依据通过时输出带 `scale` 的 prediction.json。解法状态与难度已评价分别记录。

| 文件 | 内容 |
| --- | --- |
| manifest.json、item.json、frozen/ | 材料、版本、配置、CLI及源码冻结 |
| coding-metrics.json | 标准程序统计与公开数值子集 |
| snapshots/student-NN.json | Teacher检查前已冻结的Student输出 |
| snapshots/checked-NN.json | 完整本轮核查、断言账本、援助与哈希链 |
| calls/阶段/ | 实际请求、schema、预算、首个有效响应、失败和用量 |
| state.json、student-frozen.json | 已检查进度与完整冻结轨迹 |
| result.json、report.md | 双方评分提议、共识、Teacher 核查、候选状态及统计 |
| difficulty.svg | 当前已确认或暂定主档的可访问颜色圆 |
| prediction.json、status.json | 可导出预测与运行状态 |

锁避免同目录并发写入。恢复重放有效响应并核对材料、配置、源码及快照；预算不重置。升级后使用原目录frozen/scripts/teacher_student.py恢复原协议。audit核对逐项覆盖、依赖传播、援助来源、候选门槛、评分身份、实际调用和完整记录。

## 批量评审与性能

```sh
python3 scripts/benchmark.py run --inputs inputs.jsonl --config config.json --out run/batch
python3 scripts/benchmark.py score --run run/batch --labels reference.jsonl
python3 scripts/benchmark.py compare-performance --old-case old-case --new-case new-case --out performance.json
```

参考评级每行含 `id`、`scale`、`level`，例如 `{"id":"demo","scale":"cpscore-color-v1","level":4.5}`。批量运行冻结预测后才评分。只比较同一色阶的标签，旧题库上的历史评级用原协议和冻结脚本复现。放宽到部分结果时仍保留覆盖率和失败记录。
