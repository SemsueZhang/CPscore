import json
import runpy
import subprocess
import sys
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/score.py"
score = runpy.run_path(str(SCRIPT))
chain = score["chain_score"]


class ChainTests(unittest.TestCase):
    def test_no_penalty_from_length(self):
        for length in (0, 4, 5, 6, 9, 30):
            self.assertEqual(chain(4.8, length, [])["S"], 4.8)

    def test_evidence_and_boundaries(self):
        rows = [{"step": i, "reason": f"case {i}"} for i in range(1, 14)]
        self.assertEqual(chain(4.7, 6, rows[:1])["S"], 4.3)
        self.assertEqual(chain(4.7, 7, rows[:2])["S"], 3.9)
        self.assertEqual(chain(5, 18, rows)["S"], 0)
        for length, items in [(5, rows[:1]), (6, rows[:2]), (7, [rows[0]] * 2),
                              (-1, []), (True, []), (7, [{}]), (7, None)]:
            with self.assertRaises(ValueError):
                chain(4.8, length, items)
        for step, reason in [(0,"r"), (7,"r"), (True,"r"), (1.0,"r"), (1," "), (1,None)]:
            with self.assertRaises(ValueError):
                chain(4.8, 6, [dict(step=step, reason=reason)])

    def test_cli(self):
        cmd = [sys.executable, str(SCRIPT), "4.5", "4.7", "4.5", "4"]
        evidence = ["--deduct", "3", "重复编码"]
        self.assertNotEqual(subprocess.run(cmd + evidence, capture_output=True).returncode, 0)
        result = json.loads(subprocess.check_output(cmd + ["--chain-length", "6"] + evidence))
        self.assertEqual((result["D"], result["S"], result["Q"]), (1, 4.3, 87))


class DiscoveryTests(unittest.TestCase):
    @staticmethod
    def nodes(*deps):
        return [dict(finding=f"key {i}", obstacle=f"problem {i}", requires=d)
                for i, d in enumerate(deps)]

    def test_branches_and_ties(self):
        evaluate = score["score_discoveries"]
        self.assertEqual(evaluate(4, [], [])["L"], 0)
        g = self.nodes([], [1], [1], [3, 2], [4], [5], [6], [7], [])
        self.assertEqual(evaluate(4.7, g, [])["path"], [1, 2, 4, 5, 6, 7, 8])
        tied = evaluate(4.7, g, [dict(step=3, reason="redundant")])
        self.assertEqual(tied["path"], [1, 3, 4, 5, 6, 7, 8])
        self.assertEqual((tied["L"], tied["D"], tied["S"]), (7, 1, 4.3))
        for ids in ([2, 3], [9], [1, 1], [False], [1, 2, 4]):
            with self.assertRaises(ValueError):
                evaluate(4.7, g, [dict(step=n, reason="test") for n in ids])

    def test_bad_input(self):
        evaluate = score["score_discoveries"]
        for g in [None, [{}], self.nodes([1]), self.nodes([2],[1]), self.nodes([], [1,1]),
                  self.nodes([], [True]), self.nodes([], [0]), self.nodes([], [1.0]),
                  self.nodes([], None), [dict(finding="x", obstacle=" ", requires=[])]]:
            with self.assertRaises(ValueError):
                evaluate(4, g, [])

    def test_graph_cli(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "steps.json"
            p.write_text(json.dumps(self.nodes([], [1], [1], [2,3])), encoding="utf-8")
            cmd = [sys.executable, str(SCRIPT), "4.5", "4.7", "4.5", "4", "--discoveries", str(p)]
            actual = json.loads(subprocess.check_output(cmd))
            self.assertEqual((actual["path"], actual["L"]), ([1, 2, 4], 3))
            self.assertEqual(actual["Q"], score["quality_score"](4.5, 4.7, 4.5, 4))
            self.assertNotEqual(subprocess.run(cmd+["--chain-length","4"],capture_output=True).returncode, 0)
