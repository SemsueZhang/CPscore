#!/usr/bin/env python3
"""Compute the CPScore quality score from N, S, C and V."""

import argparse
import json
from bisect import bisect_right
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from fractions import Fraction
from typing import Union


ScoreInput = Union[int, float, Decimal, str]

PASS_SCORE = 75
EXCELLENT_SCORE = 90
SHORTFALL_SLOPE = Fraction(2)
LOW_SCORE_SHIFT = Fraction(5, 7)
SHORTFALL_CURVATURE = Fraction(250, 133)
MAX_BONUS = Fraction(5, 4)
# Choose the linear share so that a surplus of 0.8 earns half the maximum bonus.
HALF_BONUS_SURPLUS = Fraction(4, 5)
BONUS_POWER = 8
LINEAR_SHARE = (
    (Fraction(1, 2) - HALF_BONUS_SURPLUS**BONUS_POWER)
    / (HALF_BONUS_SURPLUS - HALF_BONUS_SURPLUS**BONUS_POWER)
)


def parse_factor(value: ScoreInput) -> Fraction:
    message = "N, S, C and V must be in 0–5, in steps of 0.1"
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


def chain_score(initial: ScoreInput, length: int, deductions: list[dict]) -> dict:
    """Validate the selected low-yield steps; never infer a penalty from length alone."""
    tenths = int(parse_factor(initial) * 10)
    if type(length) is not int or length < 0:
        raise ValueError("chain length must be a nonnegative integer")
    if not isinstance(deductions, list):
        raise ValueError("deductions must be a list")
    seen = set()
    for item in deductions:
        if not isinstance(item, dict) or set(item) != {"step", "reason"}:
            raise ValueError("each deduction requires step and reason")
        step, reason = item["step"], item["reason"]
        if type(step) is not int or not 1 <= step <= length or step in seen:
            raise ValueError("deducted steps must be distinct indices in 1..L")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("each deduction requires a specific reason")
        seen.add(step)
    if len(seen) > max(0, length - 5):
        raise ValueError("too many deductions for this chain length")
    return {"L": length, "S0": tenths / 10, "D": len(seen), "deductions": deductions,
            "S": max(0, tenths - 4 * len(seen)) / 10}


def score_discoveries(initial: ScoreInput, discoveries: list[dict], deductions: list[dict]) -> dict:
    """Score one fixed route. Node IDs are 1-based positions in topological order."""
    if not isinstance(discoveries, list):
        raise ValueError("discoveries must be a list")
    if not isinstance(deductions, list):
        raise ValueError("deductions must be a list")
    requested = set()
    for item in deductions:
        if not isinstance(item, dict) or set(item) != {"step", "reason"}:
            raise ValueError("each deduction requires step and reason")
        step = item["step"]
        if type(step) is not int or not 1 <= step <= len(discoveries) or step in requested:
            raise ValueError("deductions must identify distinct discovery IDs")
        requested.add(step)

    # Maximize depth first. Among ties prefer a path containing all cited steps,
    # then the smallest predecessor ID, independently of input edge order.
    best = [(0, 0, 0)]
    parent = [0]
    for i, node in enumerate(discoveries, 1):
        if not isinstance(node, dict) or set(node) != {"finding", "obstacle", "requires"}:
            raise ValueError("each discovery needs finding, obstacle and requires")
        if any(not isinstance(node[k], str) or not node[k].strip() for k in ("finding", "obstacle")):
            raise ValueError("finding and obstacle must be nonempty text")
        deps = node["requires"]
        if (not isinstance(deps, list) or any(type(j) is not int or not 1 <= j < i for j in deps)
                or len(set(deps)) != len(deps)):
            raise ValueError(f"discovery {i} requires distinct, earlier discovery IDs")
        depth, hits, neg_id = max((best[j] for j in deps), default=best[0])
        best.append((depth + 1, hits + int(i in requested), -i))
        parent.append(-neg_id)

    length, hits, neg_id = max(best)
    if hits != len(requested):
        raise ValueError("deductions must lie together on one longest path")
    path = []
    current = -neg_id
    while current:
        path.append(current)
        current = parent[current]
    path.reverse()
    positions = {node: index for index, node in enumerate(path, 1)}
    evidence = [dict(step=positions[d["step"]], reason=d["reason"]) for d in deductions]
    result = chain_score(initial, length, evidence)
    return {**result, "discoveries": discoveries, "path": path, "deductions": deductions}


def transform(score: Fraction) -> Fraction:
    if score < 4:
        shortfall = 4 - score
        return 4 - SHORTFALL_SLOPE * shortfall - (
            SHORTFALL_CURVATURE * shortfall**2 / (score + LOW_SCORE_SHIFT)
        )
    surplus = score - 4
    bonus = LINEAR_SHARE * surplus + (1 - LINEAR_SHARE) * surplus**BONUS_POWER
    return 4 + MAX_BONUS * bonus


def stronger_transform(score: Fraction) -> Fraction:
    shortfall = max(0, 4 - score)
    return transform(score) - shortfall**2 - Fraction(11, 13) * shortfall**4


# Comparing transformed thresholds gives the half-up result without approximating the inverse.
ROUNDING_BOUNDARIES = tuple(Fraction(2 * points - 1, 40) for points in range(1, 101))
ROUNDING_THRESHOLDS = tuple(map(transform, ROUNDING_BOUNDARIES))
STRONGER_ROUNDING_THRESHOLDS = tuple(map(stronger_transform, ROUNDING_BOUNDARIES))
# The highest transformed mean with a minimum factor of four is at (4, 5, 5, 5).
CAP_AT_FOUR = Decimal(
    bisect_right(ROUNDING_THRESHOLDS, (4 + 3 * transform(Fraction(5))) / 4)
)


def quality_score(n: ScoreInput, s: ScoreInput, c: ScoreInput, v: ScoreInput) -> int:
    """Apply the shortfall cap to the lower of the two piecewise scores."""
    factors = tuple(map(parse_factor, (n, s, c, v)))
    mean = sum(map(transform, factors)) / len(factors)
    stronger_mean = sum(map(stronger_transform, factors)) / len(factors)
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
    for name in ("N", "S", "C", "V"):
        parser.add_argument(name, help="0–5, in steps of 0.1")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--discoveries", metavar="FILE", help="JSON array of discoveries; use S0")
    mode.add_argument("--chain-length", type=int, help="L; with this flag the second argument is S0")
    parser.add_argument("--deduct", nargs=2, action="append", default=[], metavar=("STEP", "REASON"),
                        help="one deduction with its 1-based step number and justification")
    args = parser.parse_args()
    try:
        if args.chain_length is None and args.discoveries is None:
            if args.deduct:
                parser.error("--deduct requires --discoveries or --chain-length")
            print(quality_score(args.N, args.S, args.C, args.V))
        else:
            evidence = [{"step": int(step), "reason": reason} for step, reason in args.deduct]
            if args.discoveries is not None:
                with open(args.discoveries, encoding="utf-8") as source:
                    result = score_discoveries(args.S, json.load(source), evidence)
            else:
                result = chain_score(args.S, args.chain_length, evidence)
            result["Q"] = quality_score(args.N, result["S"], args.C, args.V)
            print(json.dumps(result, ensure_ascii=False))
    except (ValueError, OSError) as error:
        parser.error(str(error))
