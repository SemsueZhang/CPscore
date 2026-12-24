# CPscore 色阶难度

根据题面与完整正确解法估计未见过本题的个人选手独立完成的负担。分别核对知识、发现、推导和实现，允许已验证的全分另解。默认由 Teacher 两阶段独评。先只看题面和环境，冻结切入点、障碍和待证问题。再看题解与可用标程，核对盲读中遗漏的关键发现和可避免的绕路，给出整档或相邻双色半档，例如绿/青 4.5。

运行需要 Python 3.8+ 和已登录的 Codex CLI。单题和批量都可用 `--mode deep` 启用深度评审。Teacher 独立初评，Student 限预算盲解并暂评，Teacher 逐轮核查，讨论后由 Teacher 最终定档。普通模式默认调用两次，深度模式默认调用五至九次。两种模式使用同一评分表，分别保存和审计。

```bash
python3 skills/cp-difficulty/scripts/teacher_student.py --input problem.json --out run/problem
python3 skills/cp-difficulty/scripts/benchmark.py audit --case run/problem
python3 skills/cp-difficulty/scripts/teacher_student.py --input problem.json --mode deep --out run/deep
```

![绿/青半档示例](assets/difficulty-green-cyan.svg)

整档显示单色圆，半档显示左右各半的双色圆。评分报告附 `difficulty.svg`，JSON 指明 `cpscore-color-v1`。四个分项各评 1～7 级，0 表示未知。发现与推导等权，部分组合中知识对整题的影响略低。实现单独查列，整题保留各分项下限。

当前策略为修订 21。必要知识按[共享算法目录](algorithm-catalog.md)的固定 K 取最大值，非显然应用、组合和转化的发现与证明分别计入 T、R。独立安装用 `CPSCORE_CATALOG` 指定公共目录。未收录的必要知识需要复核。

评审请求先列分项依据和分值，再给整题难度 `level`。修订 18 细化了 [T 的判定](../skills/cp-difficulty/references/rubric.md#t-的判定)。修订 19 调整了[组合表](../skills/cp-difficulty/references/rubric.md#全组合参考档)中 T 或 R 为 6 的部分参考档。K1、T6、C2 时，R3 为紫 7，R4、R5 为紫/黑 7.5，R6 为黑 8。T 与 R 对调时相同。

修订 21 在 [T 的判定](../skills/cp-difficulty/references/rubric.md#t-的判定) 中区分提出算法和证明算法，在 [C 的判定](../skills/cp-difficulty/references/rubric.md#c-的判定) 中核对实际限制下可省去的优化。组合表沿用修订 20。

修订 20 将 `3655`、`4655` 上调至黑/银 8.5，`3665`、`4665` 上调至银 9。T 与 R 对调时相同。`3656` 仍为黑/银 8.5。

比较同一条满分路线时，先在旧表固定 K、R、C，仅换 T，再固定四维对照新旧表，分别看分项判定和组合表的影响。分项未知时比较区间。

### 独立发现的开发对照

以下用于检查相邻等级的解释，不进入评审提示，也不预设题目分数。使用同题的不同已知条件做对照时，先扣除已经给出的发现。

| 对照 | 检查什么 |
| --- | --- |
| T3 与 T4 | 标准区间乘加直接复合已有标记，与需要从转移中提取新的充分状态分开。维护顺序复杂主要影响 C。 |
| T4 与 T5 | 若已知保留高度的缩枝方法，编码每层的信息可以逐步推出。只给链状特例时，另查为什么会想到对一般反例缩枝。 |
| T5 与 T6 | 知道要消去多余的选择，与知道用哪一组局部操作实现精确计数，能提供的引导不同。只说“利用限制”不能说明两者之间的联系。 |
| T6 与 T7 | 如果给出转化方向后，剩下的构造可以按约束逐步补全，检查方向本身的发现难度。若常规操作始终只能满足相互冲突的要求，检查统一机制有多难提出。两种情形都不能凭最后的代码长度定级。 |

旧配置未指定模式时，新运行默认使用普通模式。恢复历史运行时使用该次冻结的量规与脚本。升级项目或全局安装时，将原先的 `cp-difficulty-luogu` 安装目录移出技能搜索路径，并安装 `cp-difficulty` 整个目录。

[技能入口](../skills/cp-difficulty/SKILL.md) · [评分规范](../skills/cp-difficulty/references/rubric.md) · [运行接口](../skills/cp-difficulty/references/runner.md)
