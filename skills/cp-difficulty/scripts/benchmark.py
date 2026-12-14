"""Batch predictions, frozen-run audits, and scoring against same-scale references."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
from statistics import mean

import teacher_student
import knowledge
from difficulty_scale import SCALE_ID, level_label

from model_backend import cli_backend, read_json, run_lock, save, performance_summary
from protocol import COLOR_VERSION, LABELS, VERSION, LEGACY_VERSION, LAZY_VERSION, digest, validate_item
from teacher_student import audit_case, cli_config, run_case, source_hashes, validate_config


def read_rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def load_items(path):
    rows = read_rows(path)
    items = []
    for row in rows:
        if isinstance(row, dict) and set(row) == {"id", "protocol_id", "messages", "response_schema"}:
            if len(row["messages"]) != 1 or row["messages"][0].get("role") != "user":
                raise ValueError("Expected one isolated benchmark message")
            content = row["messages"][0]["content"]
            start, end = "<problem_material>\n", "\n</problem_material>"
            if content.count(start) != 1 or not content.endswith(end + "\n"):
                raise ValueError("Unsupported LuoguBench material envelope")
            item = json.loads(content.split(start, 1)[1][:-len(end + "\n")])
            if item["id"] != row["id"]:
                raise ValueError("Request/material ID mismatch")
        else:
            item = row
        items.append(validate_item(item))
    ids = [i["id"] for i in items]
    if not items or len(set(ids)) != len(ids):
        raise ValueError("Empty or duplicate input IDs")
    return items


def run_benchmark(items, out, config, backend, prepare_only=False):
    """This function never receives a label path or a baseline prediction."""
    validate_config(config)
    for item in items:
        validate_item(item)
    if not items or len({i["id"] for i in items}) != len(items):
        raise ValueError("Empty or duplicate benchmark items")
    out = Path(out).resolve()
    with run_lock(out):
        color = teacher_student.DIALOGUE_POLICY_REVISION >= teacher_student.adaptive.REVISION
        frozen = {"version": COLOR_VERSION if color else VERSION, "config": config, "backend": backend.identity(),
                  "source_sha256": source_hashes(), "items_sha256": digest(items),
                  "ids": [i["id"] for i in items],
                  "protocol": "bounded-dialogue-v1", "luogubench_import_protocol": "external-agent-v1",
                  "cohort": "evaluation cohort determined by the supplied input selection"}
        catalog = knowledge.load_catalog() if color else None
        if color:
            frozen["knowledge_sha256"] = digest(catalog)
            frozen["scale"] = SCALE_ID
            frozen["dialogue_policy_revision"] = teacher_student.DIALOGUE_POLICY_REVISION
            if config["mode"] == "standard":
                frozen["protocol"] = "two-stage-teacher-v1"
        manifest_path = out / "run.json"
        if manifest_path.exists():
            manifest = read_json(manifest_path)
            if any(manifest.get(k) != v for k, v in frozen.items()):
                raise ValueError("Frozen benchmark configuration/materials changed")
            if digest((out / "predictions.jsonl").read_bytes()) != manifest["predictions_sha256"]:
                canonical = []
                for item_id in frozen["ids"]:
                    case = out / "cases" / item_id
                    if (case / "result.json").exists() and (case / "prediction.json").exists():
                        audit_case(case)
                        canonical.append(read_json(case / "prediction.json"))
                expected = "".join(json.dumps(p, ensure_ascii=False) + "\n" for p in canonical)
                if (out / "predictions.jsonl").read_text(encoding="utf-8") != expected:
                    raise ValueError("Frozen predictions were modified")
                manifest["predictions_sha256"] = digest(expected.encode("utf-8"))
                save(manifest_path, manifest)
        else:
            if any(p.name != ".lock" for p in out.iterdir()):
                raise ValueError("New benchmark directory must be empty")
            (out / "predictions.jsonl").write_text("", encoding="utf-8")
            save(out / "inputs.json", items)
            manifest = dict(frozen, status="prepared", predictions_sha256=digest(b""))
            save(manifest_path, manifest)
        if read_json(out / "inputs.json") != items:
            raise ValueError("Frozen benchmark inputs were modified")
        if prepare_only:
            return manifest
        failures, predictions, cases = {}, {}, {}
        for item in items:
            case = out / "cases" / item["id"]
            if (case / "result.json").exists() and (case / "prediction.json").exists():
                audit_case(case)
                predictions[item["id"]] = read_json(case / "prediction.json")
                cases[item["id"]] = {"id": item["id"], **read_json(case / "result.json")["statistics"]}
        for item in items:
            case = out / "cases" / item["id"]
            try:
                result = run_case(item, case, config, backend, catalog=catalog)
                audit_case(case)
                if result.get("status") != "complete":
                    raise ValueError("Rating needs review, inspect report.md and result.json")
                predictions[item["id"]] = read_json(case / "prediction.json")
                cases[item["id"]] = {"id": item["id"], **result["statistics"]}
            except (ValueError, OSError) as error:
                failures[item["id"]] = f"{type(error).__name__}: {error}"
            raw = "".join(json.dumps(predictions[i], ensure_ascii=False) + "\n"
                          for i in frozen["ids"] if i in predictions)
            # A crash between these writes is recovered from immutable per-case journals.
            temporary = out / "predictions.jsonl.tmp"
            temporary.write_text(raw, encoding="utf-8")
            temporary.replace(out / "predictions.jsonl")
            manifest.update(status="running", valid_predictions=len(predictions), failures=failures,
                            cases=[cases[i] for i in frozen["ids"] if i in cases],
                            predictions_sha256=digest(raw.encode("utf-8")))
            save(manifest_path, manifest)
            print(json.dumps({"id": item["id"], "valid": len(predictions), "failed": len(failures)}),
                  file=sys.stderr, flush=True)
        manifest["status"] = "complete" if not failures else "incomplete"
        manifest["performance_summary"] = summarize_performance(out, frozen["ids"])
        save(out / "performance.json", manifest["performance_summary"])
        save(manifest_path, manifest)
        return manifest


def summarize_performance(run, ids, adjudications=None):
    run = Path(run)
    cases = []
    for item_id in ids:
        directory = run / "cases" / item_id
        result = read_json(directory / "result.json") if (directory / "result.json").exists() else {}
        status = read_json(directory / "status.json") if (directory / "status.json").exists() else {}
        statistics = result.get("statistics", status.get("statistics", {}))
        records = [read_json(path) for path in directory.glob("calls/*/attempt-*/record.json")]
        duration = statistics.get("wall_seconds")
        if duration is None and records and all("finished_unix" in record for record in records):
            duration = max(record["finished_unix"] for record in records) - min(record["started_unix"] for record in records)
        valid = False
        if (directory / "prediction.json").exists():
            try:
                prediction = read_json(directory / "prediction.json")
                validate_predictions([prediction])
                valid = prediction["id"] == item_id
            except (ValueError, KeyError):
                pass
        cases.append({"id": item_id, "status": result.get("status", status.get("status", "pending")),
            "solution_verdict": result.get("solution_verdict"),
            "student_calls": sum(record["role"] == "student" for record in records),
            "teacher_calls": sum(record["role"] == "teacher" for record in records),
            "wall_seconds": duration, "early_exit": statistics.get("early_exit", False),
            "first_round_verified": statistics.get("first_round_verified", result.get("solution_verdict") in ("verified", "valid") and len(result.get("rounds", [])) == 1),
            "hints": statistics.get("hints", 0), "extra_reflection_calls": statistics.get("extra_reflection_calls", 0),
            "supplementary_rating_calls": statistics.get("supplementary_rating_calls", 0), "valid_prediction": valid})
    durations = sorted(row["wall_seconds"] for row in cases if row["wall_seconds"] is not None)
    def percentile(fraction):
        if not durations:
            return None
        index = (len(durations) - 1) * fraction
        lo, hi = math.floor(index), math.ceil(index)
        return durations[lo] + (durations[hi] - durations[lo]) * (index - lo)
    reviewed = [row for row in cases if row["early_exit"] and (adjudications or {}).get(row["id"], {}).get("checked")]
    n = len(cases)
    return {"n": n, "cases": cases,
        "first_round_completion_rate": sum(row["first_round_verified"] for row in cases) / n if n else None,
        "early_exit_rate": sum(row["early_exit"] for row in cases) / n if n else None,
        "mean_student_calls": sum(row["student_calls"] for row in cases) / n if n else None,
        "mean_teacher_calls": sum(row["teacher_calls"] for row in cases) / n if n else None,
        "latency_p50_seconds": percentile(.5), "latency_p90_seconds": percentile(.9),
        "latency_cases_available": len(durations),
        "prediction_validity_rate": sum(row["valid_prediction"] for row in cases) / n if n else None,
        "confirmed_false_early_exits": sum((adjudications or {})[row["id"]].get("false_early_exit", False) for row in reviewed),
        "independently_adjudicated_early_exits": len(reviewed),
        "adjudications": adjudications or {},
        "interpretation": "Empirical statistics of this run, including failures. Zero known false exits requires its independent-adjudication coverage to be read alongside it."}


def validate_predictions(rows, scale=None):
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid prediction")
        row_scale = row.get("scale")
        if (row_scale not in (None, SCALE_ID) or (scale is not None and row_scale != scale)
                or set(row) != {"id", "level", "label", "reason"} | ({"scale"} if row_scale else set())):
            raise ValueError("Predictions require id, level, label, reason and matching scale when specified")
        level = row["level"]
        if row_scale == SCALE_ID:
            expected_label = level_label(level)
        elif type(level) is int and 1 <= level <= len(LABELS):
            expected_label = LABELS[level - 1]
        else:
            raise ValueError("Invalid historical level")
        if (not isinstance(row["id"], str) or row["id"] in seen or row["label"] != expected_label
                or not isinstance(row["reason"], str) or not row["reason"].strip()):
            raise ValueError("Invalid or duplicate prediction")
        seen.add(row["id"])
    return {r["id"]: r for r in rows}


def color_metrics(actual, predicted):
    def ranks(values):
        groups = {}
        for i, v in enumerate(sorted(values), 1):
            groups.setdefault(v, []).append(i)
        return [mean(groups[v]) for v in values]

    def centered(values):
        center = mean(values)
        return [x - center for x in values]

    x, y = centered(ranks(actual)), centered(ranks(predicted))
    scale = math.sqrt(sum(i*i for i in x) * sum(i*i for i in y))
    errors = [p - a for a, p in zip(actual, predicted)]
    return {"accuracy": mean(e == 0 for e in errors), "mae": mean(abs(e) for e in errors),
            "within_one_level": mean(abs(e) <= 1 for e in errors),
            "spearman_rho": sum(i*j for i, j in zip(x, y)) / scale if scale else None,
            "mean_signed_error": mean(errors)}


def score_run(run, labels_path, luogubench_root=None, baseline_path=None, baseline_run=None, allow_partial=False):
    with run_lock(run):
        return score_frozen_run(run, labels_path, luogubench_root, baseline_path, baseline_run, allow_partial)


def score_frozen_run(run, labels_path, luogubench_root, baseline_path, baseline_run, allow_partial):
    """Labels become reachable only after every chosen prediction is frozen."""
    run = Path(run).resolve()
    manifest = read_json(run / "run.json")
    if manifest["status"] != "complete" and not (allow_partial and manifest["status"] == "incomplete"):
        raise ValueError("Scoring requires a finished run; use --allow-partial for recorded failures")
    raw = (run / "predictions.jsonl").read_bytes()
    if digest(raw) != manifest["predictions_sha256"]:
        raise ValueError("Prediction hash mismatch")
    scale = manifest.get("scale")
    if scale != (SCALE_ID if manifest["version"] == COLOR_VERSION else None):
        raise ValueError("Run scale does not match its protocol")
    predicted = validate_predictions(read_rows(run / "predictions.jsonl"), scale)
    if any(row.get("scale") != scale for row in predicted.values()):
        raise ValueError("Mixed difficulty scales")
    if not predicted or not set(predicted) <= set(manifest["ids"]):
        raise ValueError("Missing or unknown predictions")
    missing = [i for i in manifest["ids"] if i not in predicted]
    if missing and not allow_partial:
        raise ValueError("Incomplete predictions")
    if any((run / "cases" / i / "result.json").exists()
           and read_json(run / "cases" / i / "result.json").get("status", "complete") == "complete" for i in missing):
        raise ValueError("A completed question is missing from the published predictions")
    inputs = read_json(run / "inputs.json")
    if digest(inputs) != manifest["items_sha256"] or [i["id"] for i in inputs] != manifest["ids"]:
        raise ValueError("Frozen input material mismatch")
    ids = [i for i in manifest["ids"] if i in predicted]
    if manifest.get("dialogue_policy_revision", 0) >= 17:
        if any(read_json(run / "cases" / i / "manifest.json").get("knowledge_sha256") !=
               manifest["knowledge_sha256"] for i in ids):
            raise ValueError("Benchmark knowledge catalog mismatch")
    audits = [audit_case(run / "cases" / item_id) for item_id in ids]
    sessions = [s for audit in audits for s in audit["session_ids"]]
    if len(sessions) != len(set(sessions)):
        raise ValueError("Model contexts were reused across problems")
    if any(predicted[i] != read_json(run / "cases" / i / "prediction.json") for i in ids):
        raise ValueError("Published predictions differ from first-valid case results")
    if scale == SCALE_ID:
        summarize = color_metrics
    else:
        if luogubench_root is None:
            raise ValueError("Historical scoring requires its LuoguBench metrics")
        sys.path.insert(0, str(Path(luogubench_root).resolve()))
        from luogubench.metrics import summarize
    label_rows = read_rows(labels_path)
    truth = {}
    for row in label_rows:
        if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                or row["id"] in truth or row.get("scale") != scale):
            raise ValueError("Invalid or duplicate label, or reference scale differs from run")
        level = row.get("level")
        if scale == SCALE_ID:
            level_label(level)
        elif type(level) is not int or not 1 <= level <= len(LABELS):
            raise ValueError("Invalid historical label")
        truth[row["id"]] = level
    if not set(predicted) <= set(truth):
        raise ValueError("Labels do not cover every selected prediction")
    actual = [truth[i] for i in ids]
    metrics = summarize(actual, [predicted[i]["level"] for i in ids])
    report = {"version": manifest["version"], "scale": scale, "run_version": manifest["version"], "protocol": manifest["protocol"],
              "cohort": manifest["cohort"], "n": len(ids),
              "total_expected": len(manifest["ids"]), "coverage": len(ids) / len(manifest["ids"]),
              "is_partial": bool(missing), "missing_ids": missing, "run_failures": manifest.get("failures", {}),
              "metrics": metrics, "audits": audits,
              "predictions_sha256": manifest["predictions_sha256"],
              "labels_sha256": digest(Path(labels_path).read_bytes()),
              "cases": manifest["cases"], "baseline": None}
    performance = summarize_performance(run, manifest["ids"])
    entry = [row for row in performance["cases"] if truth.get(row["id"]) == 1]
    performance["entry_case_count"] = len(entry)
    performance["entry_first_round_completion_rate"] = sum(row["first_round_verified"] for row in entry) / len(entry) if entry else None
    report["performance_summary"] = performance
    if baseline_path:
        baseline = validate_predictions(read_rows(baseline_path), scale)
        if any(row.get("scale") != scale for row in baseline.values()):
            raise ValueError("Baseline uses a different difficulty scale")
        if not set(ids) <= set(baseline):
            raise ValueError("Baseline does not cover the same selected IDs")
        metadata = read_json(baseline_run) if baseline_run else {}
        base_metrics = summarize(actual, [baseline[i]["level"] for i in ids])
        base_model = metadata.get("model", metadata.get("requested_model"))
        base_effort = metadata.get("reasoning_effort", metadata.get("generation", {}).get("reasoning_effort"))
        model_match = all(c["model"] == base_model and c["reasoning_effort"] == base_effort
                          for c in (manifest["config"]["teacher"], manifest["config"]["student"]))
        # A source requests hash alone does not establish identical parsed materials.
        material_match = metadata.get("items_sha256") == manifest["items_sha256"]
        if baseline_run and (Path(baseline_run).parent / "requests.jsonl").exists():
            base_items = {i["id"]: i for i in load_items(Path(baseline_run).parent / "requests.jsonl")}
            current_items = read_json(run / "inputs.json")
            material_match = all(base_items.get(i["id"]) == i for i in current_items)
        report["baseline"] = {"metrics": base_metrics, "metadata": metadata,
            "predictions_sha256": digest(Path(baseline_path).read_bytes()),
            "same_model_configuration": model_match, "same_materials_verified": material_match,
            "comparison": "same-item descriptive comparison",
            "delta_teacher_student_minus_baseline": {k: metrics[k] - base_metrics[k]
                if metrics[k] is not None and base_metrics[k] is not None else None
                for k in ("accuracy", "mae", "within_one_level", "spearman_rho", "mean_signed_error")},
            "framework_gain_claim_supported": False,
            "limitations": "Model identity/material equality require verification. Historical87 is development. A single comparison does not establish a framework gain."}
    save(run / "metrics.json", report)
    return report


def call_budget(config, revision):
    rounds = config["max_rounds"]
    if revision >= 15:
        limit = teacher_student.adaptive.total_call_limit(config)
        if config.get("mode") == "standard":
            return dict(student_exploration=0, student_total=0, teacher_total=limit, total=limit)
        attempts = config["attempts"]
        return dict(student_exploration=min(rounds, (limit - 3) // 2),
                    student_total=min(rounds + attempts, limit - 3),
                    teacher_total=min(rounds + 2 * attempts, limit - 2), total=limit)
    return dict(student_exploration=rounds, student_total=rounds + int(revision >= 5),
                teacher_total=rounds + int(revision == 5),
                total=(config.get("max_total_calls") or 2 * rounds + 1)
                    if revision >= 6 else 2 * (rounds + int(revision == 5)))


def compare_performance(old_case, lazy_case):
    """Read-only, same-material/model/budget comparison. Never rerates a result."""
    cases = [Path(old_case), Path(lazy_case)]
    manifests = [read_json(path / "manifest.json") for path in cases]
    results = [read_json(path / "result.json") for path in cases]
    old_version, new_version = [manifest["version"] for manifest in manifests]
    revisions = [manifest.get("dialogue_policy_revision", 0) for manifest in manifests]
    newer_policy = ((old_version == new_version and old_version in (VERSION, COLOR_VERSION)
                     or old_version == VERSION and new_version == COLOR_VERSION)
                    and revisions[0] < revisions[1])
    cross_mode = (old_version == new_version == COLOR_VERSION and revisions[0] == revisions[1]
                  and {m["config"].get("mode") for m in manifests} == {"standard", "deep"})
    if (old_version not in (LEGACY_VERSION, LAZY_VERSION)
            or new_version not in (LAZY_VERSION, VERSION, COLOR_VERSION) or old_version == new_version) and not (newer_policy or cross_mode):
        raise ValueError("Compare a historical Teacher run against a newer difficulty protocol")
    for path in cases:
        audit_case(path)
    if manifests[0]["item_sha256"] != manifests[1]["item_sha256"]:
        raise ValueError("Performance comparison requires identical problem materials")
    for role in ("teacher", "student"):
        if manifests[0]["config"][role]["model"] != manifests[1]["config"][role]["model"]:
            raise ValueError("Performance comparison models differ: " + role)
    strict_legacy = new_version == LAZY_VERSION
    budget_keys = ("teacher", "student", "max_rounds", "stall_rounds", "attempts", "executor",
                   "executor_timeout_seconds", "max_total_calls")
    budgets_match = all(manifests[0]["config"].get(key) == manifests[1]["config"].get(key) for key in budget_keys)
    budgets = [call_budget(m["config"], revision) for m, revision in zip(manifests, revisions)]
    budgets_match = budgets_match and budgets[0] == budgets[1]
    if (revisions[0] >= 5) != (revisions[1] >= 5):
        budgets_match = False
    if (revisions[0] >= 6) != (revisions[1] >= 6):
        budgets_match = False
    if (revisions[0] >= 9) != (revisions[1] >= 9):
        budgets_match = False
    if (revisions[0] >= 10) != (revisions[1] >= 10):
        budgets_match = False
    if strict_legacy and not budgets_match:
        raise ValueError("Legacy performance comparison requires matching model settings and budgets")
    if manifests[0]["backend"] != manifests[1]["backend"]:
        raise ValueError("Performance comparison requires the same CLI/backend configuration")
    measured = [performance_summary(path, manifest["created_unix"],
                    manifest["created_unix"] + result["statistics"]["wall_seconds"])
                for path, manifest, result in zip(cases, manifests, results)]
    failed = [sum(read_json(record)["status"] != "valid"
                  for record in path.glob("calls/*/attempt-*/record.json")) for path in cases]
    transport_errors = [sum(len(read_json(record).get("errors", []))
                            for record in path.glob("calls/*/attempt-*/transport.json")) for path in cases]
    clock_gaps = []
    for path in cases:
        records = [read_json(record) for record in path.glob("calls/*/attempt-*/record.json")]
        clock_gaps.append(sum(record["finished_unix"] - record["started_unix"] - record["elapsed_seconds"]
            for record in records if all(key in record for key in ("finished_unix", "started_unix", "elapsed_seconds"))))
    comparable = (not any(failed) and not any(transport_errors)
                  and all(abs(gap) <= 1 for gap in clock_gaps)
                  and not any(row["calls_without_duration"] for row in measured))
    metrics = {
        "teacher_prepare_seconds": [m["teacher_initial_prepare_seconds"] for m in measured],
        "teacher_calls": [m["teacher"]["calls"] for m in measured],
        "teacher_seconds": [m["teacher"]["elapsed_seconds"] for m in measured],
        "student_start_offset_seconds": [m["student_start_offset_seconds"] for m in measured],
        "total_seconds": [m["stages"]["total"]["elapsed_seconds"] for m in measured],
    }
    return {"old_case": str(cases[0].resolve()), "lazy_case": str(cases[1].resolve()),
            "old_version": manifests[0]["version"], "lazy_version": manifests[1]["version"],
            "policy_revisions": revisions,
            "role_call_limits": [b["student_total"] for b in budgets],
            "call_budget_contracts": budgets,
            "models_and_materials_and_budgets_matched": budgets_match, "backend_matched": True,
            "models_and_materials_matched": True,
            "reasoning_efforts_matched": all(manifests[0]["config"][role]["reasoning_effort"] == manifests[1]["config"][role]["reasoning_effort"] for role in ("teacher", "student")),
            "configurations": [manifest["config"] for manifest in manifests],
            "completed_and_audited": True, "uninterrupted_comparison": comparable,
            "failed_attempts": failed, "transport_error_events": transport_errors, "measurements": metrics,
            "wall_minus_monotonic_call_seconds": clock_gaps,
            "observed_old_over_lazy": {key: values[0] / values[1] if values[0] is not None and values[1] else None
                                        for key, values in metrics.items()},
            "old_performance": measured[0], "lazy_performance": measured[1],
            "ratings": [r["assessment"]["level"] for r in results],
            "trajectory_rounds": [len(r["rounds"]) for r in results],
            "interpretation": "Observed single-run costs. Budget and reasoning-setting differences are explicit in configurations. Network variability, wall/monotonic clock divergence and different trajectories limit attribution. The one-second clock-gap flag is a diagnostic tolerance, not a latency guarantee. A bounded-vs-long comparison measures the combined workflow/budget change. Zero-cost stages have no finite ratio."}


def main():
    parser = argparse.ArgumentParser(__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run")
    p.add_argument("--inputs", type=Path, required=True, help="inputs.jsonl or exported requests.jsonl")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--config", type=Path)
    p.add_argument("--mode", choices=teacher_student.MODES, help="Override config mode (default: standard)")
    p.add_argument("--cli", default="codex")
    p.add_argument("--ids", nargs="+")
    p.add_argument("--limit", type=int)
    p.add_argument("--prepare-only", action="store_true")
    p = sub.add_parser("score")
    p.add_argument("--run", type=Path, required=True)
    p.add_argument("--labels", type=Path, required=True)
    p.add_argument("--luogubench-root", type=Path, help="Only for historical runs")
    p.add_argument("--baseline", type=Path)
    p.add_argument("--baseline-run", type=Path)
    p.add_argument("--allow-partial", action="store_true")
    p = sub.add_parser("audit")
    p.add_argument("--case", type=Path, required=True)
    p = sub.add_parser("compare-performance")
    p.add_argument("--old-case", type=Path, required=True)
    p.add_argument("--lazy-case", "--new-case", dest="lazy_case", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "run":
            items = load_items(args.inputs)
            if args.ids:
                if not set(args.ids) <= {i["id"] for i in items}:
                    raise ValueError("Unknown selected IDs")
                items = [i for i in items if i["id"] in args.ids]
            if args.limit is not None:
                if args.limit <= 0:
                    raise ValueError("limit must be positive")
                items = items[:args.limit]
            with cli_backend(args.cli) as backend:
                result = run_benchmark(items, args.out, cli_config(args), backend, args.prepare_only)
        elif args.command == "score":
            result = score_run(args.run, args.labels, args.luogubench_root, args.baseline, args.baseline_run, args.allow_partial)
        elif args.command == "audit":
            result = audit_case(args.case)
        else:
            result = compare_performance(args.old_case, args.lazy_case)
            save(args.out, result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(result.get("status") == "incomplete")
    except (ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
