# CPscore 色阶难度

根据题面与完整正确解法估计未见过本题的个人选手独立完成的负担。分别核对知识、发现、推导和实现，允许已验证的全分另解。Teacher 先用参考解独立预估，并可纠正 Student 的探索方向。两者根据实际探索、最简已核实路线及邻近锚题讨论整档或相邻半档，例如绿/青 4.5。仍有分歧时由 Teacher 以有依据的评级收口，每题只公布一个档位。[十色锚题与全分路线](../skills/cp-difficulty/references/difficulty-anchors.json)

```bash
python3 skills/cp-difficulty/scripts/teacher_student.py --input problem.json --out run/problem
python3 skills/cp-difficulty/scripts/benchmark.py audit --case run/problem
```

![绿/青半档示例](assets/difficulty-green-cyan.svg)

整档显示单色圆，半档显示左右各半的双色圆。评分报告附 `difficulty.svg`，JSON 指明 `cpscore-color-v1`。旧版评分保留原来的量规，历史运行用各自冻结的脚本复现。升级项目或全局安装时，将原先的 `cp-difficulty-luogu` 安装目录移出技能搜索路径，并安装 `cp-difficulty` 整个目录。

[技能入口](../skills/cp-difficulty/SKILL.md) · [评分规范](../skills/cp-difficulty/references/rubric.md) · [运行接口](../skills/cp-difficulty/references/runner.md)
