#!/usr/bin/env python3
"""Compute the CPScore quality score from N, S and C."""

import argparse
from bisect import bisect_right
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from fractions import Fraction
from typing import Union


ScoreInput = Union[int, float, Decimal, str]

SHORTFALL_SLOPE = Fraction(2)
BONUS_SLOPE = Fraction(3, 2)
LOW_SCORE_SHIFT = Fraction(5, 7)
# Keep the transformed average of (5, 5, 0) equal to the transform of 1.
SHORTFALL_CURVATURE = Fraction(20, 133) * (1 + BONUS_SLOPE + 5 * SHORTFALL_SLOPE)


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
    if score > Fraction(9, 2):
        return Fraction(9, 2) + BONUS_SLOPE * (score - Fraction(9, 2))
    return score


def stronger_transform(score: Fraction) -> Fraction:
    shortfall = max(0, 4 - score)
    return transform(score) - shortfall**2 - Fraction(11, 13) * shortfall**4


# Comparing transformed thresholds gives the half-up result without approximating the inverse.
ROUNDING_BOUNDARIES = tuple(Fraction(2 * points - 1, 40) for points in range(1, 101))
ROUNDING_THRESHOLDS = tuple(map(transform, ROUNDING_BOUNDARIES))
STRONGER_ROUNDING_THRESHOLDS = tuple(map(stronger_transform, ROUNDING_BOUNDARIES))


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
        # Join the uncapped (4, 5, 5) score there and reach 70 at (3, 5, 5).
        cap_at_four = Decimal(850) / 9
        cap = cap_at_four * (Decimal(70) / cap_at_four) ** exponent
        rounded_cap = int(cap.to_integral_value(rounding=ROUND_HALF_UP))
    return min(score, rounded_cap)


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
