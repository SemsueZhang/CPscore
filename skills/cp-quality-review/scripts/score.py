#!/usr/bin/env python3
"""Compute the Auto-Insight M2-v2 quality score from N, S and C."""

import argparse
from fractions import Fraction


def quality_score(n: int, s: int, c: int) -> int:
    """Return the shifted harmonic mean on 0–100, rounding halves up."""
    factors = (n, s, c)
    if any(type(value) is not int or not 0 <= value <= 5 for value in factors):
        raise ValueError("N, S and C must be integers in 0–5")
    shift = Fraction(5, 7)
    mean = 3 / sum(1 / (value + shift) for value in factors)
    return int(20 * (mean - shift) + Fraction(1, 2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("factors", metavar="FACTOR", type=int, choices=range(6), nargs=3,
                        help="N, S and C, in that order (each 0–5)")
    args = parser.parse_args()
    print(quality_score(*args.factors))
