# 题目质量评分

先记录题面初读感受并短试做，再核对题解、替代解法和先例。提供完整题面、约束、人类题解及已知相关来源。缺少足以支持评价的完整路线时留空分数。

```text
$cp-quality-review 依据 statement.md 和人类题解 editorial.md，评估题目质量并核对原创采用资格。
```

[评分协议](../skills/cp-quality-review/references/rubric.md)将四项等权合成百分制总分，各项取 0–5 分，步长 0.1。

| 分项 | 评价重点 |
| --- | --- |
| N 自然性与趣味性 | 初读时，问题为何值得问，条件与目标是否自然 |
| S 竞赛思维价值 | 已知通用知识与工具后，选手还需独立完成哪些有价值的思考 |
| C 核心构思新颖程度 | 按[新颖程度分档](../skills/cp-quality-review/references/rubric.md#c-核心构思新颖程度)比较先例覆盖的障碍与余下的独立发现 |
| V 命题价值 | 真实需求如何转化为竞赛问题，必需知识与工程负担是否适合目标赛事 |

N、S 的 4.0 为合格，4.5 起须有突出证据。V 在负担合理且无额外应用价值时取 4.0。四项共用高分曲线和短板限制，4.8 获得单项从 4 到 5 的变换增量的一半。总分 75 分起合格，90 分起优秀。

报告先给出[推荐版本](../skills/cp-quality-review/references/rubric.md#推荐版本)的满分范围、解法、时空开销和取舍，再给该版评分。初稿可提供多档方案，已定稿题按原范围评价。

[核心思维链](../skills/cp-quality-review/references/rubric.md#核心思维链)按固定路线列出发现与依赖，程序计算最长链。链长本身不扣分。结合[思维节奏](../skills/cp-quality-review/references/rubric.md#思维节奏)说明探索线索、关键发现之间的联系和普通推导的作用，逐项列出实际扣分的额外步骤。思维节奏本身不加分。高分须按[分档](../skills/cp-quality-review/references/rubric.md#n-与-s-的分档)说明具体发现和实际收益。

[内部真题对照](../skills/cp-quality-review/references/calibration.md)用于复核分档，独立判断后再读。自然合理支持 N 为 4.0，更高分须有题面自身的探索动机与具体对照。

新评审按[计算说明](../skills/cp-quality-review/references/rubric.md#综合分)提交初评、发现表及逐步扣分证据，程序核定链长、S 和 Q。复算已有最终 S 时，在技能目录运行 `python3 scripts/score.py 4.5 4.5 4.5 4.8` 得 92 分。参数依次为 N、调整后的 S、C、V。旧记录缺 V 时须补评。

核对给定解法时，主动检查可能改变结论的朴素方法、步骤简化及其他路线。候选须核实完整算法、正确性、全范围复杂度和实现条件，才能纳入评价。若核实的另解绕过预期考点，按整题仍需的观察重新评价。

另解可能改变评分或原创采用结论时，在综合分之前说明路线、核实状态及影响。尚待核实的候选给出缺口和条件性结论。

检索覆盖 CPRet、arXiv 和普通网页，阅读接近原文的材料核对条件。论文重合须同时满足重要性和赛时难以独立推导的门槛。来源不可访问时说明实际范围。

可选[检索脚本](../skills/cp-quality-review/scripts/retrieve.py)负责候选索引、原文缓存和分段读取。[检索说明](../skills/cp-quality-review/references/retrieval.md)提供调用与回退方式。没有 Python 时直接使用宿主工具。

[技能入口](../skills/cp-quality-review/SKILL.md) · [报告协议](../skills/cp-quality-review/references/report.md) · [返回目录](README.md)
