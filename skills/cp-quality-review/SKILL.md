---
name: cp-quality-review
description: 先按题面短试做，再核对解法和先例，按自然性与趣味性、竞赛思维价值、新颖程度和命题价值给算法竞赛题打百分制质量分，另判原创采用资格。
---

# 题目质量评分

依据首轮试做、已核实的解法和先例，按本技能的评分协议评价题目质量。使用宿主工具，可独立安装。

算法知识、洛谷标签和知识门槛统一查询 `CPSCORE_CATALOG`（仓库默认 `resources/algorithm-catalog/`）中的 `catalog.json`；可用 `catalog.py search/get/tag/levels`，无 Python 时读同一 JSON。按 `luogu_tags.relation` 区分同义、较宽与上下文。`knowledge_level` 是知识参考，`problem_difficulty` 是非代表性标签样本，均不直接决定整题难度或选手掌握度。目录缺失时保留文字名、报告依赖缺失，不编造 ID／难度，不复制目录数据。

## 流程

1. **先短试做。** 只用题面、样例、约束和子任务，先记下[初读题面的判断](references/rubric.md#n-自然性与趣味性)，再假定背景知识齐备。沿一个有题面线索的方向试一轮，必要时手推小例。能勾勒解法或遇到需要深入推导的卡点，就简记初始尝试、得到的观察或猜想、实际停点，再打开题解、旧评审、量规案例和先例。如果已接触本题解法，注明已见材料，按题面推演并标为回推。
2. 阅读给定解法，整理关键观察、推导和复杂度。按[替代解法检查](references/rubric.md#替代解法检查)检查有具体动机的朴素方法、步骤简化、常见转化或绕过核心考点的候选，核实所评路线的正确性、全范围复杂度和实现条件。
3. 按[检索协议](references/retrieval.md)覆盖 CPRet、arXiv 和普通网页，阅读接近原文，按[原创性判断](references/rubric.md#原创性判断)核对整题与核心观察是否等价。论文重合按[论文门槛](references/rubric.md#论文先例门槛)判断重要性和赛时可推导性。核实检索发现的新路线。需要缓存时用随包 `scripts/retrieve.py`。
4. 按[推荐版本](references/rubric.md#推荐版本)确定满分数据范围与推荐解法，说明范围和路线取舍。以下评审与结论均绑定该版本。
5. 按[评分协议](references/rubric.md)判断解法有效性，核对[解法的发现过程](references/rubric.md#解法的发现过程)与[思维节奏](references/rubric.md#思维节奏)，按[分档](references/rubric.md#n-与-s-的分档)评价题目本身和[竞赛思维价值](references/rubric.md#s-竞赛思维价值)。有多个主要考点时做[考点组合检查](references/rubric.md#考点组合检查)。按[核心思维链](references/rubric.md#核心思维链)列出发现及依赖，计算最长链并核查额外步骤的收益，核定最终 S。对照先例覆盖范围与剩余独立发现，按[新颖程度分档](references/rubric.md#c-核心构思新颖程度)评 C。结合目标赛事、必需知识、工程负担和真实需求评估[命题价值](references/rubric.md#v-命题价值)。先独立判断，再用[真题对照](references/calibration.md)核查高分或相邻档争议。给出 N、S、C、V、[综合分 Q](references/rubric.md#综合分) 和质量结论，另判先例与原创采用资格。未解、存在实质错误或证据不足时留空分数。
6. 按[报告协议](references/report.md)交付推荐版本与对应评分，前置说明可能改变评分或原创采用结论的另解及其核实状态。
