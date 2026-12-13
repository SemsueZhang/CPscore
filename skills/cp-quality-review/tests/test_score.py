"""Regression checks for the standalone four-factor quality scorer."""

import runpy
import subprocess
import sys
import unittest
from fractions import Fraction
from itertools import permutations
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "score.py"
scorer = runpy.run_path(str(SCRIPT))
quality_score = scorer["quality_score"]


class QualityScoreTests(unittest.TestCase):
    def test_equal_factors(self):
        for i in range(51):
            self.assertEqual(quality_score(*([i / 10] * 4)), 2 * i)

    def test_curve(self):
        for name in ("transform", "stronger_transform"):
            h = scorer[name]
            self.assertEqual(h(Fraction("4.8")), (h(Fraction(4)) + h(Fraction(5))) / 2)
        for v, expected in [(3, 60), (4, 88), (4.5, 90), (4.8, 92), (5, 95)]:
            self.assertEqual(quality_score(4.5, 4.5, 4.5, v), expected)

    def test_equal_weights_and_shortfall_cap(self):
        for factors, expected in [
            ((4.2, 4.3, 4.4, 4.9), 91),
            ((5, 5, 5, 4), 99),
            ((5, 5, 5, 3.9), 85),
            ((5, 5, 5, 3), 60),
            ((5, 5, 5, 0), 25),
        ]:
            for order in set(permutations(factors)):
                self.assertEqual(quality_score(*order), expected, order)

    def test_invalid_values(self):
        for v in (True, -0.1, 5.1, "4.01", "NaN", "Infinity", ""):
            with self.assertRaises(ValueError):
                quality_score(4, 4, 4, v)

    def test_cli_requires_v(self):
        command = [sys.executable, str(SCRIPT), "4.5", "4.5", "4.5"]
        self.assertEqual(subprocess.run(command, capture_output=True).returncode, 2)
        self.assertEqual(subprocess.check_output(command + ["4.8"]).strip(), b"92")


if __name__ == "__main__":
    unittest.main()
