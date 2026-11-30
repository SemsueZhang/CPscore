# 题目质量评分

以人类题解为起点，检查替代解法并检索先例。提供完整题面、约束、人类题解及已知相关来源。缺少足以支持评价的完整路线时留空分数。

```text
$cp-quality-review 依据 statement.md 和人类题解 editorial.md，评估题目质量并核对原创采用资格。
```

N 是自然性与数学趣味，S 是核心观察与解法质量，C 是核心构思新颖程度，各评 0–5 分，精确到 0.1 分。三项经分段变换合成为百分制 Q，最低分项低于 4 时另设按拉伸指数下降的总分上限。80 分起合格，90 分起优秀。另给同题先例、考点先例和原创采用结论。 [评分协议](../skills/cp-quality-review/references/rubric.md)

以给定解法为起点，主动检查可能改变结论的朴素方法、步骤简化及其他路线，不要求从零求解或穷举。候选须核实完整算法、正确性、全范围复杂度和实现条件，才能纳入评价；据此重新判断核心考点是否可被绕过，多解本身不加减分。

另解可能改变评分或原创采用结论时，在综合分之前说明路线、核实状态及影响。尚待核实的候选给出缺口和条件性结论。

检索覆盖 CPRet、arXiv 和普通网页，阅读接近原文的材料核对条件。论文重合须同时满足重要性和赛时难以独立推导的门槛。来源不可访问时说明实际范围。

可选[检索脚本](../skills/cp-quality-review/scripts/retrieve.py)负责候选索引、原文缓存和分段读取。[检索说明](../skills/cp-quality-review/references/retrieval.md)提供调用与回退方式。没有 Python 时直接使用宿主工具。

[技能入口](../skills/cp-quality-review/SKILL.md) · [报告协议](../skills/cp-quality-review/references/report.md) · [返回目录](README.md)
