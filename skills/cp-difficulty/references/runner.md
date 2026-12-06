# 运行接口

需要Python 3.8+标准库和已登录的Codex CLI。单题使用 teacher_student.py，批量评审与审计使用 benchmark.py。协议版本为 `cpscore-difficulty-color-v1-dialogue`，策略修订 11。清单冻结色阶、公开锚题与脚本，旧版运行使用各自的冻结脚本。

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

先进行一次独立的 Teacher 难度预估，冻结参考路线、主档和四维。在此之后每次 Student 输出都由一次 Teacher 合并检查跟进。Teacher 核查断言、候选与题目定档，并比较候选与最简已核实参考解。动作是 verified、continue、challenge、hint、redirect 或 stop。普通 verified 后进入评分讨论。有效 redirect 可让 Student 在下一轮换方向，保留已有候选的核查状态。

max_total_calls 是每题总调用上限，至少为 3，0 按 `2*max_rounds+2` 自动计算，默认 8。Teacher 独立预估只调用一次并计入上限，简单题首次通过且同意评分共三次调用。Student 必需评级字段缺失且无可恢复暂定评级时，至多调用一次补评。每次探索预留本轮 Teacher 调用，重试也消耗角色及总预算。

调度器保留首次障碍、断言与来源、援助历史，Student只接收精简账本和最新公开反馈。相同方案换ID不算新进展，未修复候选复用未通过的核查。新的证明、重要修正、新争议或Teacher撤回误判允许重新验证。重复Hint被阻止，弱Hint无效时可在预算内升级。

始终保留未被后续证据推翻的已验证候选。若无此类候选，有候选时解法状态为 unverified，无候选时为 incomplete。解法状态独立于最终评级。Teacher 的独立预估必须包含有效主档、四维和有依据的参考路线，作为后续无法形成有效评分时的依据。

max_output_tokens通过CLI rollout budget配置，采样权重1、输入权重0、enforce_limit开启。接口报告超限用量时拒收响应。精确中途截断粒度尚未验证，超时或预算耗尽可能缺少最终用量。CLI功能及字段需由所用版本支持。[配置说明](https://learn.chatgpt.com/docs/config-file/config-sample) · [配置schema](https://learn.chatgpt.com/docs/config-schema.json)

## 断言与每轮监督

Student的claims包含唯一且不可复用的ID，推荐用当前轮 `rN_` 前缀、kind、text、evidence、depends_on和assistance_ids。kind覆盖observation、algorithm、proof、time_complexity、space_complexity。新断言可引用本轮或先前断言，依赖必须已知且无环。旧断言不可覆盖。

Teacher在同一次调用中输出逐项claim_checks、依赖影响、候选检查和最多一条Hint。全部新断言以及Student质疑的旧核查都必须覆盖。各项判断为correct、incorrect、incomplete，整轮另标stalled或candidate_complete。错误反馈需说明具体问题，反例记录输入、Student预期、实际结果及分析依据。尚未核实的反例保留不确定性。

一个Student断言包含多个实质性主张时，Teacher可用原ID加`.subpart`逐项核查。子检查归属原断言，综合保留错误或缺口，不能生成Student未提交的完成证据。披露元数据为空时，记录实际纠错理由或Hint原文。

Teacher 的纠错和获准的方向提示公开给下一轮 Student。redirect 将具体方向写入 hint，按提示预算和新颖性规则释放。私下路线比较留在 Teacher 记录中。每条纠错或候选缺口具有C开头的援助ID，Hint具有H开头的ID，记录实际披露。错误或未确认前提导致后续结论blocked，已经blocked的结论须再次核查才能确认。依赖援助前提时来源继承到后续结论。

Student可通过review_responses接受核查，或给理由质疑Teacher的结论、证明要求和反例。未解决争议保留disputed。Teacher撤回错误检查且确认原断言时恢复正确状态，原始误判和争议记录继续保存。

## 候选完成门槛

Student用solution中的algorithm_id、proof_ids、time_id及space_id指定自己的候选路线。非空引用必须指向Student已有断言。verified需要类型对应的完整算法、证明、最坏时间和空间，proof_ids至少包含一条proof断言，也可包含已论证的支持性质，例如数值安全界。候选缺少构件时仍交给Teacher核查，程序保持unverified并记录缺口。

Teacher候选检查包含完整性、正确性、时间、空间四项及针对实际方案的counterexample_search。verified须满足四项passed、明确尝试反例且未发现、全部候选引用已确认、Student自身材料完整。证明缺口、依赖失效、争议或未核实搜索结果均保留unverified，发现错误可记rejected并在剩余预算内返回Student修正。

核查中未发现反例仅记录搜索结果。Teacher补写的参考证明不能成为Student完成证据。verified表示通过本系统的检查门槛，模型判错、形式化证明及真实OJ AC分别说明。

## 最终评分与文件

Student每轮给出精简的provisional_rating，包含 CPscore 整档或半档、K/T/R/C 及已有经历依据。Teacher 在合并检查中核查事实，通过 route_review 记录采用的标准路线或 Student 候选及比较理由，评分提议保存在 rating_response。立场为 accept、propose 或 unavailable。accept须与Student主档和全部四维相同，程序逐项核验。独立失败、首轮障碍、纠错和提示来源由调度器保存，后续理解不能覆盖早先记录。

route_review.basis 为 reference 时须填写所采用的参考解 method_id。为 student 时允许填写用于比较的已提供参考解 ID，评级仍依据 Student 候选核查。为 insufficient 时 reference_id 留空。

程序优先用双方明确确认的提议作为最终评级。Student 可恢复更早的完整暂定评级。除有效 redirect 外，解法验证后进入 rating_only，保留原候选及其核查。讨论占用当前预算，讨论结束仍有分歧时，以最近一份有依据的 Teacher 评分作最终裁定，无有效后续评分时沿用冻结预估。

Student 必需评分字段缺失且无法恢复时，预算允许则补评一次。补评与 Teacher 提议的主档及全部四维相同才构成接受。不同则按 Teacher 裁定处理，保留双方原评分。

result 保留双方评级、采用路线、rating_source_round、process_evidence 与置信度。评级来源轮次为 0 表示采用独立预估。评级完成后输出恰好一个带 `scale` 的 prediction.json。result 的 consensus 为 agreed 时表示双方明确接受，为 adjudicated 时表示 Teacher 裁定。

| 文件 | 内容 |
| --- | --- |
| manifest.json、item.json、frozen/ | 材料、版本、配置、CLI及源码冻结 |
| coding-metrics.json | 标准程序统计与公开数值子集 |
| teacher-initial-rating.json | Teacher 尚未读取 Student 输出时冻结的参考路线与预估 |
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
