#!/usr/bin/env python3
"""Compute the CPScore quality score from N, S and C."""

import argparse
from bisect import bisect_right
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from fractions import Fraction
from typing import Union


ScoreInput = Union[int, float, Decimal, str]

PASS_SCORE = 75
EXCELLENT_SCORE = 90
SHORTFALL_SLOPE = Fraction(2)
LOW_SCORE_SHIFT = Fraction(5, 7)
# Keep the transformed average of (5, 5, 0) equal to the transform of 1.
SHORTFALL_CURVATURE = Fraction(250, 133)
MAX_BONUS = Fraction(5, 4)


def parse_factor(value: ScoreInput) -> Fraction:
    message = "N, S and C must be in 0–5, in steps of 0.1"
    try:
        score = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError(message) from error
    if not score.is_finite() or not 0 <= score <= 5:
        raise ValueError(message)
    tenths = score.quantize(Decimal("0.1"))
    if score != tenths:
        raise ValueError(message)
    return Fraction(tenths)


def transform(score: Fraction) -> Fraction:
    if score < 4:
        shortfall = 4 - score
        return 4 - SHORTFALL_SLOPE * shortfall - (
            SHORTFALL_CURVATURE * shortfall**2 / (score + LOW_SCORE_SHIFT)
        )
    surplus = score - 4
    # At 4.8 the normalized bonus is exactly 1/2. At 5 it is 1.
    return 4 + MAX_BONUS * surplus**3 * (113 + 15 * surplus) / 128


def stronger_transform(score: Fraction) -> Fraction:
    shortfall = max(0, 4 - score)
    return transform(score) - shortfall**2 - Fraction(11, 13) * shortfall**4


# Comparing transformed thresholds gives the half-up result without approximating the inverse.
ROUNDING_BOUNDARIES = tuple(Fraction(2 * points - 1, 40) for points in range(1, 101))
ROUNDING_THRESHOLDS = tuple(map(transform, ROUNDING_BOUNDARIES))
STRONGER_ROUNDING_THRESHOLDS = tuple(map(stronger_transform, ROUNDING_BOUNDARIES))
CAP_AT_FOUR = Decimal(bisect_right(ROUNDING_THRESHOLDS, (4 + 2 * transform(Fraction(5))) / 3))


def quality_score(n: ScoreInput, s: ScoreInput, c: ScoreInput) -> int:
    """Apply the shortfall cap to the lower of the two piecewise scores."""
    factors = tuple(map(parse_factor, (n, s, c)))
    mean = sum(map(transform, factors)) / 3
    stronger_mean = sum(map(stronger_transform, factors)) / 3
    score = min(
        bisect_right(ROUNDING_THRESHOLDS, mean),
        bisect_right(STRONGER_ROUNDING_THRESHOLDS, stronger_mean),
    )
    shortfall = 4 - min(factors)
    if shortfall <= 0:
        return score

    with localcontext() as context:
        context.prec = 40
        exponent = (Decimal(shortfall.numerator) / shortfall.denominator).sqrt()
        cap = CAP_AT_FOUR * (Decimal(60) / CAP_AT_FOUR) ** exponent
        rounded_cap = int(cap.to_integral_value(rounding=ROUND_HALF_UP))
    # Equal factors still score 20x, even where the calibrated cap dips below it.
    return min(score, max(rounded_cap, int(20 * min(factors))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "factors", metavar="FACTOR", nargs=3,
        help="N, S and C, in that order (each 0–5, in steps of 0.1)",
    )
    args = parser.parse_args()
    try:
        score = quality_score(*args.factors)
    except ValueError as error:
        parser.error(str(error))
    print(score)
