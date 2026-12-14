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

当前策略为修订 17。必要知识按[共享算法目录](algorithm-catalog.md)的固定 K 取最大值，非显然应用、组合和转化的发现与证明分别计入 T、R。独立安装用 `CPSCORE_CATALOG` 指定公共目录。未收录的必要知识需要复核。

旧配置未指定模式时，新运行默认使用普通模式。恢复历史运行时使用该次冻结的量规与脚本。升级项目或全局安装时，将原先的 `cp-difficulty-luogu` 安装目录移出技能搜索路径，并安装 `cp-difficulty` 整个目录。

[技能入口](../skills/cp-difficulty/SKILL.md) · [评分规范](../skills/cp-difficulty/references/rubric.md) · [运行接口](../skills/cp-difficulty/references/runner.md)
