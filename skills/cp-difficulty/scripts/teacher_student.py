"""Run a two-stage Teacher evaluation or a deep Teacher–Student review."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from copy import deepcopy
import json
import os
import re
from pathlib import Path
import signal
import subprocess
import sys
import time
import unicodedata

from model_backend import cli_backend, ExhaustedAttempts, Journal, read_json, run_lock, save, usage_summary, performance_summary
from protocol import (ANSWERS, FINAL, PLAN, PROGRESS, QUESTIONS, REFLECTION, REVIEW,
                      VERSION, digest, prompt, student_material, validate, validate_final,
                      validate_item, validate_plan, validate_review)
from difficulty_scale import SCALE_ID, level_svg
from protocol import (COLOR_VERSION, LEGACY_VERSION, LAZY_VERSION, PREPARE, LAZY_PROGRESS, LOCAL_ACTION, LAZY_FINAL,
                      lazy_prompt, normalize_progress, validate_prepare, validate_local_action, validate_lazy_final)

from protocol import (STAGES, STUDENT_ATTEMPT, STUDENT_DISCUSSION, TEACHER_RESPONSE,
    dialogue_prompt, validate_attempt, validate_evaluation, validate_teacher_response)
import supervision
import adaptive
import knowledge

SKILL = Path(__file__).resolve().parents[1]
DIALOGUE_POLICY_REVISION = adaptive.REVISION
DEFAULT_MODEL = "gpt-6.3-astra"
DEFAULT_EFFORT = "medium"


def legacy_default_config():
    role = {"model": DEFAULT_MODEL, "reasoning_effort": DEFAULT_EFFORT, "timeout_seconds": 600}
    return {"teacher": dict(role), "student": dict(role), "max_rounds": 20,
            "stall_rounds": 2, "attempts": 2, "executor": ["builtin-cpp17"], "executor_timeout_seconds": 40,
            "teacher_prepare_mode": "parallel"}


def validate_legacy_config(config):
    defaults = legacy_default_config()
    if set(config) - set(defaults) or not set(defaults) - {"teacher_prepare_mode"} <= set(config):
        raise ValueError("Configuration fields must match the documented configuration")
    config.setdefault("teacher_prepare_mode", "parallel")
    if config["teacher_prepare_mode"] not in ("parallel", "deferred"):
        raise ValueError("teacher_prepare_mode must be parallel or deferred")
    for role in ("teacher", "student"):
        settings = config[role]
        if not isinstance(settings, dict) or set(settings) != set(defaults[role]):
            raise ValueError("Invalid role configuration")
        if not isinstance(settings["model"], str) or not settings["model"].strip():
            raise ValueError("A model ID is required for each role")
        if settings["reasoning_effort"] not in ("minimal", "low", "medium", "high", "xhigh", "max", "ultra"):
            raise ValueError("Invalid reasoning effort")
        if type(settings["timeout_seconds"]) is not int or settings["timeout_seconds"] <= 0:
            raise ValueError("Role timeout must be a positive integer")
    for key in ("max_rounds", "attempts", "executor_timeout_seconds"):
        if type(config[key]) is not int or config[key] <= 0:
            raise ValueError(key + " must be a positive integer")
    if type(config["stall_rounds"]) is not int or config["stall_rounds"] < 2:
        raise ValueError("Consecutive-stall threshold must be at least two")
    if (not isinstance(config["executor"], list)
            or any(not isinstance(arg, str) or not arg for arg in config["executor"])):
        raise ValueError("executor must be an argv array")
    return config


MODES = ("standard", "deep")


def default_config(mode="standard"):
    timeout = 180 if DIALOGUE_POLICY_REVISION >= 16 else 90
    return {"mode": mode, "teacher": {"model": DEFAULT_MODEL, "reasoning_effort": DEFAULT_EFFORT, "timeout_seconds": timeout, "max_output_tokens": 2500},
            "student": {"model": DEFAULT_MODEL, "reasoning_effort": DEFAULT_EFFORT, "timeout_seconds": timeout, "max_output_tokens": 3500},
            "max_rounds": 3, "max_hints": 2, "attempts": 1, "student_stage_budgets": [], "max_total_calls": 0}


def validate_role(settings):
    if not isinstance(settings, dict) or set(settings) != {"model", "reasoning_effort", "timeout_seconds", "max_output_tokens"}:
        raise ValueError("Each role needs model, reasoning_effort, timeout_seconds and max_output_tokens")
    if not isinstance(settings["model"], str) or not settings["model"].strip():
        raise ValueError("A model ID is required")
    if settings["reasoning_effort"] not in ("minimal", "low", "medium", "high", "xhigh", "max", "ultra"):
        raise ValueError("Invalid reasoning effort")
    for key in ("timeout_seconds", "max_output_tokens"):
        if type(settings[key]) is not int or settings[key] <= 0:
            raise ValueError(key + " must be a positive integer")


def validate_config(config):
    defaults = default_config()
    if not isinstance(config, dict) or set(config) - set(defaults):
        raise ValueError("Invalid configuration. Historical configurations use their frozen runner")
    for key, value in defaults.items():
        config.setdefault(key, value)
    if config["mode"] not in MODES:
        raise ValueError("mode must be standard or deep")
    for role in ("teacher", "student"):
        validate_role(config[role])
    if type(config["max_rounds"]) is not int or config["max_rounds"] < 1:
        raise ValueError("Student exploration budget max_rounds must be positive")
    if type(config["max_hints"]) is not int or not 0 <= config["max_hints"] <= 2:
        raise ValueError("Hint budget must be between 0 and 2")
    if type(config["attempts"]) is not int or config["attempts"] <= 0:
        raise ValueError("attempts must be positive; all retries consume role call budgets")
    limit = config.get("max_total_calls", 0)
    if type(limit) is not int or limit < 0 or limit == 1:
        raise ValueError("max_total_calls must be 0 for automatic, or at least 2")
    if config["mode"] == "deep" and 0 < limit < 5:
        raise ValueError("Deep review needs at least five calls")
    stages = config["student_stage_budgets"]
    if not isinstance(stages, list) or stages and len(stages) != config["max_rounds"]:
        raise ValueError("Provide no stage overrides, or one override per configured Student stage")
    for overrides in stages:
        if not isinstance(overrides, dict) or set(overrides) - {"reasoning_effort", "timeout_seconds", "max_output_tokens"}:
            raise ValueError("Stage overrides can only change effort, token limit and timeout")
        validate_role({**config["student"], **overrides})
    return config


def cli_config(args):
    config = read_json(args.config) if args.config else {}
    if args.mode and isinstance(config, dict):
        config["mode"] = args.mode
    return validate_config(config)


def student_settings(config, index):
    overrides = config["student_stage_budgets"][index] if config["student_stage_budgets"] else {}
    return {**config["student"], **overrides}


def source_files():
    return sorted((SKILL / "scripts").glob("*.py")) + [
        SKILL / "SKILL.md", SKILL / "references/rubric.md", SKILL / "references/expert-rules.json",
        SKILL / "references/difficulty-scale.json"]


def source_hashes():
    return {str(p.relative_to(SKILL)): digest(p.read_bytes()) for p in source_files()}


def public_history(rounds):
    """The sole solving/reflection context builder for Student."""
    return [{"round": r["number"], "student": r["student"], "execution": r["execution"],
             "hint_after_round": r.get("released_hint", {}).get("text", "")} for r in rounds]


def authorize_hint(plan, rounds, review, stall_count, threshold):
    """Read-only v3.0 replay rule used by the legacy auditor."""
    request = review["hint_request"]
    decision = {"requested_id": request["hint_id"], "released": False, "reason": "No hint requested"}
    if not request["hint_id"]:
        return {}, decision
    candidates = {h["id"]: (s, h) for s in plan["steps"] for h in s["hints"]}
    if request["hint_id"] not in candidates:
        decision["reason"] = "Unknown hint ID"
        return {}, decision
    student = rounds[-1]["student"]
    eligible = student["needs_hint"] or review["progress"] == "error" or stall_count >= threshold
    step, hint = candidates[request["hint_id"]]
    statuses = {s["step_id"]: s["status"] for s in review["steps"]}
    used = {r.get("released_hint", {}).get("id") for r in rounds}
    if not eligible:
        decision["reason"] = "Student is advancing without requesting help"
    elif review["complete"] or student["status"] == "give_up":
        decision["reason"] = "Solving has ended"
    elif statuses[step["id"]] in ("complete", "bypassed"):
        decision["reason"] = "Step is already complete or bypassed"
    elif hint["id"] in used:
        decision["reason"] = "Hint was already released"
    elif not all(request[k].strip() for k in ("reason", "before_hint_mastery", "remaining_obstacle")):
        decision["reason"] = "Hint lacks a need/mastery explanation"
    else:
        decision.update(released=True, reason=request["reason"])
        return dict(hint, step_id=step["id"], after_round=len(rounds),
                    before_hint_mastery=request["before_hint_mastery"],
                    remaining_obstacle=request["remaining_obstacle"]), decision
    return {}, decision


def execute_code(run, number, code, config):
    path = run / "execution" / f"round-{number}.json"
    request = {"code": code, "command": config["executor"],
               "timeout_seconds": config["executor_timeout_seconds"]}
    if path.exists():
        record = read_json(path)
        if record["request_sha256"] != digest(request):
            raise ValueError("Frozen execution request changed")
        if digest(record["result"]) != record["result_sha256"]:
            raise ValueError("Execution result was modified")
        return record["result"]
    if code["source"].strip():
        for previous in range(number - 1, 0, -1):
            old_path = run / "execution" / f"round-{previous}.json"
            if old_path.exists():
                old = read_json(old_path)
                if old["request_sha256"] == digest(request):
                    if digest(old["result"]) != old["result_sha256"]:
                        raise ValueError("Cached execution result was modified")
                    save(path, dict(old, reused_from_round=previous))
                    return old["result"]
    result = {"status": "unverified", "details": "No execution adapter configured"}
    if not code["source"].strip():
        result["details"] = "Student did not provide source code in this round"
    if config["executor"] and code["source"].strip():
        frozen_executor = run / "frozen/scripts/execute_cpp.py"
        executor = frozen_executor if frozen_executor.is_file() else SKILL / "scripts/execute_cpp.py"
        command = ([sys.executable, str(executor)]
                   if config["executor"] == ["builtin-cpp17"] else config["executor"])
        try:
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                  start_new_session=os.name != "nt") as process:
                try:
                    stdout, _ = process.communicate(json.dumps(code, ensure_ascii=False),
                                                    timeout=config["executor_timeout_seconds"])
                except subprocess.TimeoutExpired:
                    if os.name != "nt":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                    process.communicate()
                    raise
                if process.returncode:
                    raise ValueError("Executor failed with exit " + str(process.returncode))
            result = json.loads(stdout)
            if (not isinstance(result, dict) or set(result) != {"status", "details"}
                    or result["status"] not in ("passed", "failed", "compile_error", "unverified")
                    or not isinstance(result["details"], str) or not result["details"].strip()):
                raise ValueError("Invalid executor output")
            if result["status"] == "passed" and not code["tests"]:
                raise ValueError("Cannot report passed tests without test cases")
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            result = {"status": "unverified", "details": f"Executor error: {type(error).__name__}: {error}"}
    save(path, {"request_sha256": digest(request), "result": result, "result_sha256": digest(result)})
    return result


def freeze_run(run, item, config, backend, catalog):
    version = COLOR_VERSION if DIALOGUE_POLICY_REVISION >= adaptive.REVISION else VERSION
    manifest = {"version": version, "item_sha256": digest(item), "config": config,
                "source_sha256": source_hashes(), "backend": backend.identity(), "dialogue_policy_revision": DIALOGUE_POLICY_REVISION}
    if version == COLOR_VERSION:
        manifest["knowledge_sha256"] = digest(catalog)
    path = run / "manifest.json"
    if path.exists():
        old = read_json(path)
        if any(old.get(k) != v for k, v in manifest.items()):
            raise ValueError("Resume refused: material, knowledge catalog, model, budget, backend or protocol changed")
        if version == COLOR_VERSION and read_json(run / "frozen/knowledge.json") != catalog:
            raise ValueError("Frozen knowledge catalog was modified")
        if read_json(run / "item.json") != item:
            raise ValueError("Frozen item was modified")
        for name, expected in manifest["source_sha256"].items():
            if digest((run / "frozen" / name).read_bytes()) != expected:
                raise ValueError("Frozen protocol file was modified: " + name)
        return old
    if any(p.name != ".lock" for p in run.iterdir()):
        raise ValueError("New run directory must be empty")
    save(run / "item.json", item)
    for source in source_files():
        destination = run / "frozen" / source.relative_to(SKILL)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(source.read_bytes())
    if version == COLOR_VERSION:
        save(run / "frozen/knowledge.json", catalog)
    manifest["created_unix"] = time.time()
    save(path, manifest)
    return manifest


def step_records(plan, rounds, final):
    assessments = {s["step_id"]: s for s in final["step_assessments"]}
    records = []
    for step in plan["steps"]:
        history = []
        for r in rounds:
            state = next(s for s in r["teacher"]["steps"] if s["step_id"] == step["id"])
            previous = rounds[r["number"] - 2].get("released_hint", {}) if r["number"] > 1 else {}
            history.append({"round": r["number"], "state": state,
                            "preceding_hint_id": previous.get("id", ""),
                            "new_progress_after_hint": r["teacher"]["progress_evidence"] if previous else []})
        records.append({"step": step, "history": history,
                        "direct_hints": [r["released_hint"] for r in rounds
                                         if r.get("released_hint", {}).get("step_id") == step["id"]],
                        "final": assessments[step["id"]]})
    return records


def render_legacy_report(result):
    final, config, statistics = result["assessment"], result["config"], result["statistics"]
    title = "# Lazy Teacher 洛谷难度报告" if result["version"] == LAZY_VERSION else "# Teacher–Student 洛谷难度报告"
    lines = [title, "", f"{result['id']} · {final['level']} · {final['label']}",
             "", final["reason"], "", "## 模拟条件", "",
             f"Student 使用 {config['student']['model']}，推理预算 {config['student']['reasoning_effort']}。",
             f"Teacher 使用 {config['teacher']['model']}，推理预算 {config['teacher']['reasoning_effort']}。",
             f"最多 {config['max_rounds']} 轮，实际 {len(result['rounds'])} 轮，释放 {statistics['hints']} 条提示。",
             f"停止原因为 {result['stop_reason']}。实现验证状态为 {result['implementation']['status']}。",
             result["implementation"]["details"],
             "模拟模型表现不能直接解释为真实人类通过率。代码样例测试通过也只覆盖已执行测试。", "",
             "公开题可能被模型记忆。模型名称来自 CLI 请求配置，服务端实际版本缺少独立证明。", "",
             "## K/T/R/C 画像", "", "| 维度 | 定性难度 | 依据 |", "| --- | --- | --- |"]
    for p in final["profile"]:
        explanation = p["explanation"].replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {p['dimension']} | {p['difficulty']} | {explanation} |")
    lines.extend(["", "## 关键障碍", ""])
    for obstacle in final["bottlenecks"]:
        lines.append(f"- {'、'.join(obstacle['step_ids'])}，证据轮次 {obstacle['evidence_rounds']}。{obstacle['explanation']}")
    lines.extend(["", "## 最终复盘阶段" if result["version"] == LAZY_VERSION else "## 步骤与提示", ""])
    for step in result["step_records"]:
        lines.extend([f"### {step['step']['id']} {step['step']['goal']}", "",
                      f"完成判断为 {step['final']['independence']}。{step['final']['explanation']}", "",
                      "证据轮次为 " + str(step["final"]["evidence_rounds"]) + "。", ""])
        latest = step["history"][-1]["state"]
        lines.extend(["最后状态为 " + latest["status"] + "，涉及维度 " + ", ".join(latest["dimensions"]) + "。", ""])
        lines.extend(["- " + obstacle for obstacle in latest["obstacles"]])
        if latest["obstacles"]:
            lines.append("")
        if result["version"] == LAZY_VERSION:
            identifiers = [h["id"] for h in step["direct_hints"]]
            if identifiers:
                lines.extend(["关联的实际援助为 " + ", ".join(identifiers) + "。", ""])
            continue
        for hint in step["direct_hints"]:
            lines.extend([f"第 {hint['after_round']} 轮后释放 {hint['level']} 级提示。", "",
                          hint["text"], "", "提示前掌握情况。" + hint["before_hint_mastery"], "",
                          "实际透露内容。" + hint["discloses"], ""])
            after = next((r for r in result["rounds"] if r["number"] == hint["after_round"] + 1), None)
            if after:
                lines.extend(["提示后观察到的进展。", ""])
                if result["version"] == LEGACY_VERSION:
                    lines.extend(["- " + e["quote"] for e in after["teacher"]["progress_evidence"]])
                else:
                    lines.extend(["- " + e["claim"] + "。" + e["evidence"] for e in after["student"]["conclusions"]])
                lines.append("")
    if result["version"] == LAZY_VERSION and assistance_history(result["rounds"]):
        lines.extend(["## 实际援助", ""])
        for hint in assistance_history(result["rounds"]):
            lines.extend([f"### {hint['id']} · {hint['kind']} · 第 {hint['after_round']} 轮后", "",
                          hint["text"], "", "援助前掌握情况。" + hint["before_hint_mastery"], "",
                          "实际透露内容。" + hint["discloses"], ""])
    for heading, field in [("累积负担", "cumulative_burden"), ("提示依赖", "hint_dependence"),
                           ("知识与推理", "knowledge_vs_reasoning"), ("替代路线", "alternative_routes"),
                           ("未完成部分", "unfinished_analysis")]:
        lines.extend(["## " + heading, "", final[field], ""])
    lines.extend(["## 主要不确定性", ""] + ["- " + s for s in final["uncertainties"]])
    lines.extend(["", "Teacher 复盘中的用量观测截止于最终评价调用之前，以下统计包含最终评价调用。", "",
                  f"记录模型调用 {statistics['model_calls']} 次。CLI token 用量 {statistics['usage']}。",
                  f"模型调用累计耗时 {statistics['model_elapsed_seconds']:.2f} 秒。实际账单费用未知。", ""])
    if "performance" in statistics:
        performance = statistics["performance"]
        lines.extend(["## 阶段性能", "", "| 阶段 | 调用次数 | 实际耗时（秒） |", "| --- | ---: | ---: |"])
        for name, measured in performance["stages"].items():
            lines.append(f"| {name} | {measured['calls']} | {measured['elapsed_seconds']:.3f} |")
        lines.extend(["", f"Teacher 调用 {performance['teacher']['calls']} 次，Student 调用 {performance['student']['calls']} 次。",
                      f"Student 首次调用距初始化 {performance['student_start_offset_seconds']:.3f} 秒。",
                      "阶段耗时按调用累计，total 使用端到端墙钟时间，包含并行重叠与可能的恢复等待。", ""])
        if performance["calls_without_duration"]:
            lines.extend([f"有 {performance['calls_without_duration']} 次调用缺少耗时，阶段合计仅包含已知耗时。", ""])
    return "\n".join(lines)


def audit_v3_case(run):
    """Read-only consistency and Student input-boundary checks before scoring."""
    run = Path(run)
    result, manifest = read_json(run / "result.json"), read_json(run / "manifest.json")
    item = validate_item(read_json(run / "item.json"))
    validate_legacy_config(deepcopy(manifest["config"]))
    config = manifest["config"]
    if digest(item) != manifest["item_sha256"] or result["config"] != config or result["id"] != item["id"]:
        raise ValueError("Result/material/config identity mismatch")
    for name, expected in manifest["source_sha256"].items():
        if digest((run / "frozen" / name).read_bytes()) != expected:
            raise ValueError("Frozen source hash mismatch")
    plan = validate_plan(result["plan"])
    rounds = result["rounds"]
    if not 1 <= len(rounds) <= config["max_rounds"]:
        raise ValueError("Round budget exceeded")
    checkpoint = read_json(run / "state.json")
    if checkpoint["rounds"] != rounds or checkpoint["plan"] != plan:
        raise ValueError("Final result and progress checkpoint differ")
    if result["implementation"] != rounds[-1]["execution"]:
        raise ValueError("Implementation summary differs from the last execution record")
    accepted = {}
    call_count = 0
    threads = []
    for directory in (run / "calls").iterdir():
        request = read_json(directory / "request.json")
        settings = config[request["role"]]
        if any(request[k] != settings[k] for k in ("model", "reasoning_effort", "timeout_seconds")):
            raise ValueError("Call model/budget differs from frozen configuration")
        attempts = sorted(directory.glob("attempt-*/record.json"), key=lambda p: int(p.parent.name.split("-")[1]))
        if len(attempts) > config["attempts"]:
            raise ValueError("Call retry budget exceeded")
        call_count += len(attempts)
        for path in attempts:
            record = read_json(path)
            if record["request_sha256"] != digest(request):
                raise ValueError("Request journal hash mismatch")
            if record["status"] != "valid":
                continue
            response = read_json(path.parent / "accepted.json")
            if record["response_sha256"] != digest(response):
                raise ValueError("Response journal hash mismatch")
            validate(response, request["schema"])
            if directory.name in accepted:
                raise ValueError("More than one valid response for a phase")
            accepted[directory.name] = response
            threads.extend(record.get("thread_ids", []))
    if call_count > (2 * config["max_rounds"] + 5) * config["attempts"]:
        raise ValueError("Total call budget exceeded")
    if len(threads) != len(set(threads)):
        raise ValueError("A model session was reused across phases")

    def expect(name, response, expected_prompt=None, role=None):
        if accepted.get(name) != response:
            raise ValueError("Result differs from first valid response: " + name)
        request = read_json(run / "calls" / name / "request.json")
        if expected_prompt is not None and request["prompt"] != expected_prompt:
            raise ValueError("Student material isolation violated: " + name)
        if role and request["role"] != role:
            raise ValueError("Phase used the wrong model role")

    expect("plan", plan, role="teacher")
    stalled = 0
    for index, r in enumerate(rounds):
        if r["number"] != index + 1:
            raise ValueError("Nonconsecutive round numbers")
        validate(r["student"], PROGRESS)
        expected = prompt("student", "solve", {"problem": student_material(item), "round": index + 1,
            "round_budget": config["max_rounds"], "execution_available": bool(config["executor"]),
            "history": public_history(rounds[:index])})
        expect(f"student-{index + 1:02d}", r["student"], expected, "student")
        validate_review(r["teacher"], plan, rounds[:index + 1])
        expect(f"review-{index + 1:02d}", r["teacher"], role="teacher")
        stalled = stalled + 1 if r["teacher"]["progress"] == "stalled" else 0
        prefix = deepcopy(rounds[:index + 1])
        prefix[-1].pop("released_hint", None)
        hint, decision = authorize_hint(plan, prefix, r["teacher"], stalled, config["stall_rounds"])
        if index + 1 == config["max_rounds"] and hint:
            hint, decision = {}, dict(decision, released=False, reason="No solving round remains")
        if hint != r.get("released_hint", {}) or decision != r["hint_decision"]:
            raise ValueError("Hint release record violates the authorization policy")
        execution = read_json(run / "execution" / f"round-{index + 1}.json")
        execution_request = {"code": r["student"]["code"], "command": config["executor"],
                             "timeout_seconds": config["executor_timeout_seconds"]}
        if (digest(execution_request) != execution["request_sha256"]
                or digest(r["execution"]) != execution["result_sha256"]
                or r["execution"] != execution["result"]):
            raise ValueError("Execution journal mismatch")
    context = {"problem": student_material(item), "history": public_history(rounds),
               "stop_reason": result["stop_reason"]}
    expect("reflection", result["independent_reflection"], prompt("student", "reflect", context), "student")
    frozen = {"student_record": public_history(rounds), "independent_reflection": result["independent_reflection"]}
    if (digest(frozen) != result["student_frozen_sha256"]
            or read_json(run / "student-frozen.json") != dict(frozen, sha256=digest(frozen))):
        raise ValueError("Frozen Student record mismatch")
    expect("questions", result["questions"], role="teacher")
    if result["questions"]["questions"]:
        expect("answers", result["retrospective_answers"], prompt("student", "answers", dict(
            context, independent_reflection=result["independent_reflection"],
            questions=result["questions"]["questions"])), "student")
    validate_final(result["assessment"], plan, rounds)
    expect("final", result["assessment"], role="teacher")
    expected_phases = {"plan", "reflection", "questions", "final"}
    expected_phases.update(f"{role}-{n:02d}" for role in ("student", "review") for n in range(1, len(rounds) + 1))
    if result["questions"]["questions"]:
        expected_phases.add("answers")
    if set(accepted) != expected_phases:
        raise ValueError("Unexpected model phases")
    prediction = {"id": item["id"], **{k: result["assessment"][k] for k in ("level", "label", "reason")}}
    if read_json(run / "prediction.json") != prediction:
        raise ValueError("Prediction differs from frozen first-valid assessment")
    return {"id": item["id"], "status": "pass", "rounds": len(rounds), "session_ids": threads,
            "hints": sum("released_hint" in r for r in rounds), "model_calls": call_count}


def audit_case(run):
    run = Path(run)
    result = read_json(run / "result.json")
    version = result.get("version")
    revision = result.get("dialogue_policy_revision", 1)
    if version == LEGACY_VERSION:
        return audit_v3_case(run)
    if version == LAZY_VERSION:
        return audit_lazy_case(run)
    different_color_protocol = (
        version == COLOR_VERSION and
        (revision != adaptive.REVISION
         or read_json(run / "manifest.json")["source_sha256"] != source_hashes())
    )
    if version == VERSION and revision in (6, 7) or different_color_protocol:
        reader = run / "frozen/scripts/benchmark.py"
        if reader.resolve() == Path(__file__).with_name("benchmark.py").resolve():
            raise ValueError("Frozen reader does not support the recorded revision")
        completed = subprocess.run([sys.executable, str(reader), "audit", "--case", str(run)],
                                   capture_output=True, text=True, check=True)
        return json.loads(completed.stdout)
    if version == COLOR_VERSION:
        return audit_adaptive_case(run)
    if version == VERSION:
        if revision >= supervision.REVISION:
            return audit_supervised_case(run)
        return audit_dialogue_case(run)
    raise ValueError("Unsupported run version; use its frozen reader")


def audit_lazy_case(run):
    result, manifest = read_json(run / "result.json"), read_json(run / "manifest.json")
    item = validate_item(read_json(run / "item.json"))
    config = validate_legacy_config(deepcopy(manifest["config"]))
    if (manifest["version"] != LAZY_VERSION or result["version"] != LAZY_VERSION or result["id"] != item["id"]
            or digest(item) != manifest["item_sha256"] or result["config"] != config):
        raise ValueError("Result/material/config identity mismatch")
    for name, expected in manifest["source_sha256"].items():
        if digest((run / "frozen" / name).read_bytes()) != expected:
            raise ValueError("Frozen source hash mismatch")
    accepted, requests, sessions = {}, {}, []
    call_count = 0
    for directory in (run / "calls").iterdir():
        request = read_json(directory / "request.json")
        requests[directory.name] = request
        # A request is immutable even if all of its attempts failed.
        settings = config[request["role"]]
        if any(request[k] != settings[k] for k in ("model", "reasoning_effort", "timeout_seconds")):
            raise ValueError("Frozen model/budget mismatch")
        attempts = sorted(directory.glob("attempt-*/record.json"), key=lambda p: int(p.parent.name.split("-")[1]))
        if len(attempts) > config["attempts"]:
            raise ValueError("Retry budget exceeded")
        call_count += len(attempts)
        for path in attempts:
            record = read_json(path)
            if record["request_sha256"] != digest(request) or record.get("role", request["role"]) != request["role"]:
                raise ValueError("Request journal mismatch")
            if record["status"] != "valid":
                continue
            response = read_json(path.parent / "accepted.json")
            validate(response, request["schema"])
            if digest(response) != record["response_sha256"] or directory.name in accepted:
                raise ValueError("First-valid response journal mismatch")
            accepted[directory.name] = response
            sessions.extend(record.get("thread_ids", []))
    maximum = (2 * config["max_rounds"] + 2 + (config["teacher_prepare_mode"] == "parallel")) * config["attempts"]
    if call_count > maximum or len(sessions) != len(set(sessions)):
        raise ValueError("Call budget exceeded or model sessions reused")

    def expect(name, response, role, expected_prompt=None, schema=None):
        request = requests.get(name, {})
        if accepted.get(name) != response or request.get("role") != role:
            raise ValueError("Result differs from first-valid response: " + name)
        if expected_prompt is not None and request["prompt"] != expected_prompt:
            raise ValueError("Role information isolation violated: " + name)
        if schema is not None and request["schema"] != schema:
            raise ValueError("Unexpected response contract: " + name)

    preparation = result["preparation"]
    expected_phases = {"reflection", "teacher-final-review"}
    if config["teacher_prepare_mode"] == "parallel":
        expected_request = lazy_prompt("teacher", "prepare", {"problem": item})
        if preparation["status"] == "complete":
            value = {"key_points": preparation["key_points"]}
            validate_prepare(value)
            expect("teacher-prepare", value, "teacher", expected_request, PREPARE)
            expected_phases.add("teacher-prepare")
        elif preparation["status"] != "failed" or "teacher-prepare" not in requests:
            raise ValueError("Missing parallel preparation outcome")
        if requests["teacher-prepare"]["prompt"] != expected_request:
            raise ValueError("Frozen preparation material changed")
    elif preparation != {"mode": "deferred", "status": "deferred", "key_points": []}:
        raise ValueError("Deferred preparation cannot contain hidden planned content")
    if read_json(run / "teacher-prepare.json") != preparation:
        raise ValueError("Preparation checkpoint mismatch")
    rounds = result["rounds"]
    if not 1 <= len(rounds) <= config["max_rounds"]:
        raise ValueError("Round budget exceeded")
    stalled, unchecked, inferred_stop = 0, 0, "budget_exhausted"
    for index, r in enumerate(rounds):
        number = index + 1
        prefix = rounds[:number]
        if r["number"] != number or normalize_progress(r["raw_student"]) != r["student"]:
            raise ValueError("Student wire record mismatch")
        expect(f"student-{number:02d}", r["raw_student"], "student", lazy_prompt("student", "solve",
            student_context(item, rounds[:index], number, config)), LAZY_PROGRESS)
        expected_solution = accumulate_solution(rounds[index - 1]["solution"] if index else {}, r["student"], number)
        if expected_solution != r["solution"]:
            raise ValueError("Accumulated artifacts or origin rounds were modified")
        execution = read_json(run / "execution" / f"round-{number}.json")
        execution_request = {"code": r["solution"]["code"], "command": config["executor"],
                             "timeout_seconds": config["executor_timeout_seconds"]}
        if (digest(execution_request) != execution["request_sha256"]
                or execution["result"] != r["execution"] or digest(r["execution"]) != execution["result_sha256"]):
            raise ValueError("Execution ledger mismatch")
        advancement, repeat = progress_signal(prefix)
        stalled = 0 if advancement else stalled + 1
        unchecked += 1
        trigger = teacher_trigger(prefix, config, stalled, unchecked)
        if stalled >= 2 * config["stall_rounds"]:
            trigger = "no_progress_limit"
        if r["controller"] != {"trigger": trigger, "stalled_rounds": stalled, "unchecked_rounds": unchecked,
                               "apparent_progress": advancement, "repeated_attempt": repeat}:
            raise ValueError("Scheduler checkpoint mismatch")
        must_review = trigger not in ("independent_progress", "final_review_due", "no_progress_limit")
        if must_review:
            validate_local_action(r["teacher"], prefix)
            expect(f"teacher-local-{number:02d}", r["teacher"], "teacher", lazy_prompt("teacher", "local",
                local_context(item, preparation, prefix, trigger, stalled)), LOCAL_ACTION)
            expected_phases.add(f"teacher-local-{number:02d}")
            fresh = deepcopy(prefix)
            fresh[-1].pop("released_hint", None)
            hint, decision = authorize_action(fresh, r["teacher"])
            if hint != r.get("released_hint", {}) or decision != r["hint_decision"]:
                raise ValueError("Dynamic assistance authorization mismatch")
            unchecked = 0
        elif r.get("teacher") or r.get("released_hint"):
            raise ValueError("Unnecessary local judgment or unauthorized assistance")
        elif r["hint_decision"] != {"requested_id": "", "released": False,
                "reason": "Final review follows" if trigger in ("final_review_due", "no_progress_limit") else "Independent work continues"}:
            raise ValueError("Controller assistance decision mismatch")
        expected_phases.add(f"student-{number:02d}")
        if r.get("teacher") and r["teacher"]["action"] == "complete":
            inferred_stop = "teacher_verified_full_route"
        elif trigger == "no_progress_limit":
            inferred_stop = "no_progress_limit"
        elif r["student"]["status"] == "give_up":
            inferred_stop = "student_stopped"
        if inferred_stop != "budget_exhausted" and number != len(rounds):
            raise ValueError("Student continued after a terminal decision")
    if result["stop_reason"] != inferred_stop:
        raise ValueError("Stop reason mismatch")
    state = read_json(run / "state.json")
    if state != {"rounds": rounds, "preparation": preparation, "consecutive_stalls": stalled, "unchecked_rounds": unchecked}:
        raise ValueError("Progress checkpoint mismatch")
    reflection_context = {"problem": student_material(item), "progress": progress_outline(rounds),
                          "current_solution": rounds[-1]["solution"],
                          "received_assistance": student_context(item, rounds, len(rounds), config)["received_assistance"],
                          "stop_reason": result["stop_reason"]}
    expect("reflection", result["independent_reflection"], "student",
           lazy_prompt("student", "reflect", reflection_context), REFLECTION)
    frozen = {"student_record": public_history(rounds), "independent_reflection": result["independent_reflection"]}
    if (digest(frozen) != result["student_frozen_sha256"]
            or read_json(run / "student-frozen.json") != dict(frozen, sha256=digest(frozen))):
        raise ValueError("Frozen independent reflection mismatch")
    validate_lazy_final(result["assessment"], rounds)
    expect("teacher-final-review", result["assessment"], "teacher", lazy_prompt("teacher", "final",
        final_review_context(item, preparation, rounds, result["independent_reflection"],
                             digest(frozen), result["stop_reason"], config, run),
        (run / "frozen/references/rubric.md").read_text(encoding="utf-8")), LAZY_FINAL)
    if set(accepted) != expected_phases or (set(requests) - expected_phases) - {"teacher-prepare"}:
        raise ValueError("Unexpected model phase")
    if result["step_records"] != final_step_records(result["assessment"], rounds):
        raise ValueError("Post-hoc stage ledger mismatch")
    if (result["stages"] != result["assessment"]["stages"]
            or result["plan"] != {"source": "teacher_final_review", "steps": result["stages"]}):
        raise ValueError("Final stage compatibility fields differ")
    prediction = {"id": item["id"], **{k: result["assessment"][k] for k in ("level", "label", "reason")}}
    if read_json(run / "prediction.json") != prediction or result["implementation"] != rounds[-1]["execution"]:
        raise ValueError("Published assessment or implementation status mismatch")
    statistics = result["statistics"]
    if any(statistics.get(key) != value for key, value in usage_summary(run).items()):
        raise ValueError("Usage totals differ from the actual call records")
    if (statistics["rounds"] != len(rounds)
            or statistics["hints"] != sum(h["kind"] == "hint" for h in assistance_history(rounds))
            or statistics["challenges"] != sum(h["kind"] == "challenge" for h in assistance_history(rounds))):
        raise ValueError("Round or assistance totals differ")
    measured = performance_summary(run, manifest["created_unix"], manifest["created_unix"] + statistics["wall_seconds"])
    measured["dynamic_hints"] = sum(h["kind"] == "hint" for h in assistance_history(rounds))
    if statistics["performance"] != measured or statistics["model_calls"] != call_count:
        raise ValueError("Performance totals differ from the actual call records")
    return {"id": item["id"], "version": LAZY_VERSION, "status": "pass", "rounds": len(rounds),
            "session_ids": sessions, "hints": measured["dynamic_hints"], "model_calls": call_count}


def run_case(item, run, config=None, backend=None, *, catalog=None):
    item, config = deepcopy(item), deepcopy(config or default_config())
    validate_item(item)
    validate_config(config)
    run = Path(run).resolve()
    provider = cli_backend() if backend is None else nullcontext(backend)
    with run_lock(run), provider as backend:
        if catalog is None and DIALOGUE_POLICY_REVISION >= adaptive.REVISION:
            catalog = knowledge.load_catalog()
        manifest = freeze_run(run, item, config, backend, catalog)
        supervised = manifest["dialogue_policy_revision"] >= supervision.REVISION
        adaptive_flow = manifest["dialogue_policy_revision"] >= adaptive.REVISION
        role_budget = config["max_rounds"] + int(supervised)
        journal_config = dict(config, max_calls=2 * role_budget,
                              max_role_calls={"student": role_budget, "teacher": role_budget})
        if adaptive_flow:
            journal_config.update(max_calls=adaptive.total_call_limit(config), max_role_calls={})
        elif supervised:
            journal_config["final_phases"] = ["student-rating", "teacher-rating-check"]
        journal = Journal(run, backend, journal_config)
        try:
            if adaptive_flow:
                if config["mode"] == "standard":
                    return solve_standard(item, run, config, journal, manifest, catalog)
                return solve_adaptive(item, run, config, journal, manifest, catalog)
            return solve_supervised(item, run, config, journal, manifest) if supervised else solve(item, run, config, journal, manifest)
        except Exception as error:
            save(run / "status.json", {"status": "failed", "error": f"{type(error).__name__}: {error}",
                "statistics": usage_summary(run), "resume_requires_same_config": True})
            raise


def normalized_text(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split()).rstrip(".!?,;:。！？；：")


def accumulate_solution(previous, student, number):
    solution = deepcopy(previous) if previous else {
        "algorithm": "", "proof": "", "complexity": "", "code": {"language": "", "source": "", "tests": []},
        "origins": {}, "state": "exploring"}
    for field in ("algorithm", "proof", "complexity"):
        if student[field].strip() and student[field] != solution[field]:
            solution[field] = student[field]
            solution["origins"][field] = number
    if student["code"]["source"].strip():
        if student["code"] != solution["code"]:
            solution["code"] = deepcopy(student["code"])
            solution["origins"]["code"] = number
    elif student["code"]["tests"] and solution["code"]["source"]:
        solution["code"]["tests"] = deepcopy(student["code"]["tests"])
        solution["origins"]["tests"] = number
    solution["state"] = student["status"]
    return solution


def progress_memory(rounds):
    findings, seen = [], set()
    for r in rounds:
        for finding in r["student"]["conclusions"]:
            key = (normalized_text(finding["claim"]), normalized_text(finding["evidence"]))
            if key not in seen:
                findings.append({"round": r["number"], **finding})
                seen.add(key)
    return findings


def progress_outline(rounds):
    return [{"round": r["number"], "current_goal": r["student"]["goal"],
             "attempt": r["raw_student"]["attempt"], "new_findings": r["student"]["conclusions"],
             "unresolved_issue": r["raw_student"]["unresolved_issue"],
             "solution_state": r["student"]["status"], "needs_hint": r["student"]["needs_hint"],
             "execution": r["execution"], "artifact_origins": r["solution"]["origins"]} for r in rounds]


def assistance_history(rounds):
    return [r["released_hint"] for r in rounds if "released_hint" in r]


def student_context(item, rounds, number, config):
    return {"problem": student_material(item), "round": number, "round_budget": config["max_rounds"],
            "execution_available": bool(config["executor"]),
            "current_solution": rounds[-1]["solution"] if rounds else {},
            "established_by_student": progress_memory(rounds),
            "recent_progress": progress_outline(rounds[-2:]),
            "received_assistance": [{"id": h["id"], "after_round": h["after_round"],
                                     "kind": h["kind"], "text": h["text"]} for h in assistance_history(rounds)]}


def local_context(item, preparation, rounds, trigger, stalled):
    previous = [r["teacher"] for r in rounds[:-1] if r.get("teacher")]
    verified, seen = [], set()
    for response in previous:
        for evidence in response["verified_conclusions"]:
            key = (evidence["round"], evidence["quote"])
            if key not in seen:
                verified.append(evidence)
                seen.add(key)
    return {"problem": item, "preparation": preparation,
            "current_solution": rounds[-1]["solution"],
            "recent_progress": progress_outline(rounds[-2:]),
            "student_claims": progress_memory(rounds), "teacher_verified_conclusions": verified,
            "previous_teacher_mastery": previous[-1]["mastery"] if previous else "",
            "actual_assistance": assistance_history(rounds[:-1]),
            "trigger": trigger, "consecutive_stalls": stalled}


def progress_signal(rounds):
    current = rounds[-1]
    previous = rounds[-2]["solution"] if len(rounds) > 1 else {}
    artifacts_changed = any(current["solution"][key] != previous.get(key, "" if key != "code" else {"language": "", "source": "", "tests": []})
                            for key in ("algorithm", "proof", "complexity", "code"))
    prior = {(normalized_text(f["claim"]), normalized_text(f["evidence"])) for f in progress_memory(rounds[:-1])}
    new_findings = any((normalized_text(f["claim"]), normalized_text(f["evidence"])) not in prior
                       for f in current["student"]["conclusions"])
    repeat = len(rounds) > 1 and bool(current["raw_student"]["attempt"].strip()) and (
        normalized_text(current["raw_student"]["attempt"]) == normalized_text(rounds[-2]["raw_student"]["attempt"]))
    return artifacts_changed or new_findings, repeat


def teacher_trigger(rounds, config, stalled, unchecked):
    current = rounds[-1]
    if current["number"] == config["max_rounds"] or current["student"]["status"] == "give_up":
        return "final_review_due"
    if current["student"]["needs_hint"]:
        return "student_requested_help"
    if current["execution"]["status"] in ("failed", "compile_error"):
        return "execution_failed"
    if current["student"]["status"] == "solved":
        return "candidate_completion"
    prior = [r["teacher"] for r in rounds[:-1] if r.get("teacher")]
    if prior and prior[-1]["route"]["verdict"] == "invalid":
        return "critical_issue_unresolved"
    if stalled >= config["stall_rounds"]:
        return "consecutive_stalls"
    if len(rounds) > 1 and progress_signal(rounds)[1] and not progress_signal(rounds)[0]:
        return "repeated_attempt"
    if unchecked >= config["stall_rounds"]:
        return "bounded_correctness_checkpoint"
    return "independent_progress"


def authorize_action(rounds, action):
    decision = {"requested_id": "", "released": False, "reason": "No public assistance requested"}
    if action["action"] not in ("hint", "challenge"):
        return {}, decision
    message = normalized_text(action["message"])
    if message in {normalized_text(h["text"]) for h in assistance_history(rounds)}:
        decision["reason"] = "Duplicate assistance suppressed"
        return {}, decision
    number = rounds[-1]["number"]
    identifier = f"H{number}" if action["action"] == "hint" else f"C{number}"
    decision.update(requested_id=identifier, released=True, reason=action["reason"])
    return {"id": identifier, "kind": action["action"], "level": action["hint_level"],
            "text": action["message"], "discloses": action["disclosure"], "after_round": number,
            "before_hint_mastery": action["mastery"], "remaining_obstacle": action["obstacle"]}, decision


def final_step_records(final, rounds):
    assessments = {row["step_id"]: row for row in final["step_assessments"]}
    actual = {h["id"]: h for h in assistance_history(rounds)}
    return [{"step": stage, "final": assessments[stage["id"]],
             "history": [{"round": len(rounds), "source": "teacher_final_review", "state": stage}],
             "direct_hints": [actual[key] for key in stage["assistance_ids"]]}
            for stage in final["stages"]]


def final_review_context(item, preparation, rounds, reflection, frozen_hash, stop, config, run):
    trajectory = [{"number": r["number"], "student": r["student"], "raw_student": r["raw_student"],
                   "execution": r["execution"], "artifact_origins": r["solution"]["origins"],
                   "teacher_action": r["teacher"], "released_assistance": r.get("released_hint"),
                   "controller": r["controller"], "assistance_decision": r["hint_decision"]} for r in rounds]
    return {"problem": item, "preparation": preparation, "trajectory": trajectory,
        "current_solution": rounds[-1]["solution"], "actual_assistance": assistance_history(rounds),
        "independent_reflection": reflection, "student_frozen_sha256": frozen_hash,
        "stop_reason": stop, "configuration": config,
        "observed_statistics_before_final_call": usage_summary(run, exclude_phase="teacher-final-review"),
        "confirmed_experience": [{k: rule[k] for k in ("experience", "applies_when", "limitations", "counterexamples")}
            for rule in read_json(run / "frozen/references/expert-rules.json")["rules"]
            if rule["confirmation"]["status"] == "confirmed"]}


def strip_cpp_comments(source):
    """Preserve physical lines and literals while removing C++ comments."""
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    result = list(source)
    state, raw_end, index = "code", "", 0
    while index < len(source):
        char = source[index]
        pair = source[index:index + 2]
        if state == "block":
            if pair == "*/":
                result[index:index + 2] = "  "
                index += 2
                state = "code"
                continue
            if char != "\n":
                result[index] = " "
        elif state == "line":
            if char == "\n":
                if index == 0 or source[index - 1] != "\\":
                    state = "code"
            else:
                result[index] = " "
        elif state in ("string", "char"):
            if char == "\\":
                index += 2
                continue
            if char == ('"' if state == "string" else "'"):
                state = "code"
        elif state == "raw":
            if source.startswith(raw_end, index):
                index += len(raw_end)
                state = "code"
                continue
        elif pair in ("//", "/*"):
            state = "line" if pair == "//" else "block"
            result[index:index + 2] = "  "
            index += 2
            continue
        else:
            raw = re.match(r'R"([^ ()\\\t\r\n]{0,16})\(', source[index:]) if char == "R" else None
            if raw:
                raw_end = ")" + raw.group(1) + '"'
                state = "raw"
                index += len(raw.group())
                continue
            if char == '"':
                state = "string"
            elif char == "'":
                # Apostrophes between digits are C++ numeric separators.
                numeric_prefix = re.search(r"\b[0-9][0-9a-fA-FxXbB]*$", source[:index])
                if not (numeric_prefix and index + 1 < len(source) and source[index + 1].isalnum()):
                    state = "char"
        index += 1
    return "".join(result)


def coding_metrics(item):
    private, public = [], []
    for index, method in enumerate(item["solutions"], 1):
        standard = method.get("std", {})
        language = standard.get("language", "").casefold().replace(" ", "")
        if not (language.startswith(("cpp", "c++", "gnu++"))) or not standard.get("code", "").strip():
            continue
        source = standard["code"]
        lines = strip_cpp_comments(source).splitlines()
        effective = {number for number, line in enumerate(lines, 1) if line.strip()}
        template = set()
        regions = sorted(standard.get("template_regions", []), key=lambda region: region["start_line"])
        previous_end = 0
        for region in regions:
            if not previous_end < region["start_line"] <= region["end_line"] <= len(lines):
                raise ValueError("Template regions must be non-overlapping physical source-line ranges")
            template.update(range(region["start_line"], region["end_line"] + 1))
            previous_end = region["end_line"]
        metrics = {"reference_index": index, "effective_lines": len(effective),
            "template_effective_lines": len(effective & template),
            "problem_effective_lines": len(effective - template),
            "template_annotation_status": "provided" if regions else "unannotated",
            "template_declaration_lines": [number for number, line in enumerate(lines, 1)
                                           if re.search(r"\btemplate\s*<", line)],
            "boilerplate_lines": sum(bool(re.match(r"\s*(#\s*include\b|using\s+namespace\b)", line)) for line in lines)}
        public.append(metrics)
        private.append({**metrics, "method_id": method["method_id"], "source_sha256": digest(source.encode()),
                        "physical_lines": len(lines), "template_regions": regions})
    return {"public": {"available": bool(public), "implementations": public}, "private": private,
            "definition": "Physical nonblank lines after lexical comment removal. Only explicitly annotated template regions are excluded from problem_effective_lines. Unannotated template declarations are candidates, not verified generic templates."}


def freeze_value(path, value):
    if path.exists():
        if read_json(path) != value:
            raise ValueError("Immutable snapshot changed: " + str(path.name))
    else:
        save(path, value)
    return value


def stage_snapshot(raw, index, kind, snapshots, hint):
    if kind == "solve":
        progress = {key: deepcopy(raw[key]) for key in ("current_goal", "attempted_approaches", "findings",
                    "unresolved_obstacles", "progress_after_hint", "solution_status", "can_continue")}
    else:
        progress = {key: deepcopy(snapshots[-1][key]) for key in ("current_goal", "findings", "unresolved_obstacles",
                    "solution_status", "can_continue")}
        progress.update(attempted_approaches=[], progress_after_hint="")
    independent = snapshots[0]["independent_findings"] if snapshots else [
        finding for finding in progress["findings"] if finding["source"] == "independent"]
    snapshot = {"stage": STAGES[index], "kind": kind, **progress,
        "independent_findings": deepcopy(independent), "hint_received": deepcopy(hint),
        "student_evaluation": raw["evaluation"], "discussion_response": raw["discussion_response"],
        "raw_student_sha256": digest(raw), "previous_sha256": snapshots[-1]["sha256"] if snapshots else ""}
    return dict(snapshot, sha256=digest(snapshot))


def confirmed_experience(run):
    return [{key: rule[key] for key in ("experience", "applies_when", "limitations", "counterexamples")}
        for rule in read_json(run / "frozen/references/expert-rules.json")["rules"]
        if rule["confirmation"]["status"] == "confirmed"]


def dialogue_student_context(item, rounds, coding, config, index, kind, run):
    hint = rounds[-1].get("released_hint", {}) if rounds else {}
    received = {"id": hint["id"], "text": hint["text"]} if hint else {}
    return {"problem": student_material(item), "stage": STAGES[index], "kind": kind,
        "budget": student_settings(config, index), "student_call_limit": config["max_rounds"],
        "frozen_snapshots": [row["snapshot"] for row in rounds], "hint_received": received,
        "rating_feedback": [row["teacher"]["public_proposal"] for row in rounds],
        "coding_metrics": coding["public"], "confirmed_experience": confirmed_experience(run)}


def dialogue_teacher_context(item, rounds, coding, config, last_attempt, policy_revision=1):
    context = {"problem": item, "frozen_snapshots": [row["snapshot"] for row in rounds],
        "frozen_snapshots_sha256": digest([row["snapshot"] for row in rounds]),
        "current_student_evaluation": rounds[-1]["raw_student"]["evaluation"],
        "previous_checks": [row["teacher"] for row in rounds[:-1]],
        "actual_hints": [row["released_hint"] for row in rounds[:-1] if "released_hint" in row],
        "coding_metrics": coding, "last_attempt": last_attempt, "hint_limit": config["max_hints"],
        "current_kind": rounds[-1]["snapshot"]["kind"]}
    if policy_revision >= 2:
        hint_available = len(context["actual_hints"]) < config["max_hints"]
        context["controller"] = {"last_turn_action": "finish",
            "unfinished_solve_action": "hint" if not last_attempt and hint_available and context["current_kind"] == "solve" else "finish_or_discuss",
            "verified_solution_action": "finish_or_discuss"}
    return context


def dialogue_student_schema(kind, context, policy_revision):
    schema = deepcopy(STUDENT_DISCUSSION if kind == "discussion" else STUDENT_ATTEMPT)
    if policy_revision >= 4:
        hints = {snapshot["hint_received"]["id"] for snapshot in context["frozen_snapshots"]
                 if snapshot["hint_received"]}
        if context["hint_received"]:
            hints.add(context["hint_received"]["id"])
        history = schema["properties"]["evaluation"]["properties"]["hint_dependence"]
        history.update(minItems=len(hints), maxItems=len(hints))
        if hints:
            fields = history["items"]["properties"]
            fields["hint_id"] = {**fields["hint_id"], "enum": sorted(hints)}
    return schema


def check_student_output(raw, rounds, coding, index, kind, hint):
    snapshots = [row["snapshot"] for row in rounds]
    if kind == "solve":
        validate_attempt(raw, snapshots, hint)
        if raw["solution_status"]["state"] != "candidate_complete" and not raw["unresolved_obstacles"]:
            raise ValueError("An unfinished attempt must identify its actual obstacle")
        if hint and not raw["progress_after_hint"].strip():
            raise ValueError("A hinted attempt must record progress or failure after the hint")
    else:
        validate(raw, STUDENT_DISCUSSION)
    current = stage_snapshot(raw, index, kind, snapshots, hint)
    validate_evaluation(raw["evaluation"], snapshots + [current], coding["public"])
    return raw


def check_teacher_output(raw, rounds, config, last_attempt, policy_revision=1):
    hints = [row["released_hint"] for row in rounds[:-1] if "released_hint" in row]
    validate_teacher_response(raw, [row["snapshot"] for row in rounds], rounds[-1]["raw_student"]["evaluation"],
                              last_attempt, len(hints), config["max_hints"])
    must_probe = (policy_revision >= 2 and not last_attempt and len(hints) < config["max_hints"]
                  and rounds[-1]["snapshot"]["kind"] == "solve" and raw["solution_verdict"] != "valid")
    if must_probe and raw["action"] != "hint":
        raise ValueError("An unfinished algorithm must receive the next budgeted hint before final rating agreement")
    if policy_revision >= 2 and not last_attempt and raw["action"] == "finish" and raw["agreement"] == "unresolved":
        raise ValueError("Unresolved ratings require discussion while a Student turn remains")
    if raw["action"] == "hint":
        if rounds[-1]["snapshot"]["kind"] == "discussion":
            raise ValueError("Algorithm exploration has already ended")
        if normalized_text(raw["hint"]["message"]) in {normalized_text(hint["text"]) for hint in hints}:
            raise ValueError("A repeated hint cannot be released")
    return raw


def actual_role_calls(run, role):
    return sum(read_json(path).get("role") == role for path in run.glob("calls/*/attempt-*/record.json"))


def next_turn_is_final(run, config, index):
    records = [read_json(path) for path in run.glob("calls/*/attempt-*/record.json")]
    student_phase, teacher_phase = f"student-{index + 1:02d}", f"teacher-after-{index + 1:02d}"
    student_calls = sum(record["role"] == "student" and record["phase"] <= student_phase for record in records)
    teacher_calls = sum(record["role"] == "teacher" and record["phase"] < teacher_phase for record in records)
    return (index + 1 == config["max_rounds"] or student_calls >= config["max_rounds"]
            or teacher_calls >= config["max_rounds"] - 1)


def released_dialogue_hint(response, rounds):
    if response["action"] != "hint":
        return {}
    count = sum("released_hint" in row for row in rounds[:-1])
    return {"id": f"H{count + 1}", "kind": "hint", "after_round": len(rounds),
        "text": response["hint"]["message"], "level": response["hint"]["strength"],
        "discloses": response["hint"]["information_disclosed"]}


def joint_assessment(response):
    if response["agreement"] != "agreed":
        return None
    assessment = dict(response["public_proposal"], source="teacher_student_consensus")
    if response["critical_issues"]:
        assessment["reason"] = "[事实核查存在重大问题] " + "。".join(response["critical_issues"][:2]) + "。" + assessment["reason"]
    return assessment


def solve(item, run, config, journal, manifest):
    coding = freeze_value(run / "coding-metrics.json", coding_metrics(item))
    rubric = (run / "frozen/references/rubric.md").read_text(encoding="utf-8")
    rounds = []
    policy_revision = manifest.get("dialogue_policy_revision", 1)
    for index in range(config["max_rounds"]):
        kind = "discussion" if rounds and rounds[-1]["teacher"]["action"] == "discuss" else "solve"
        context = dialogue_student_context(item, rounds, coding, config, index, kind, run)
        hint = context["hint_received"]
        raw = journal.call(f"student-{index + 1:02d}", "student", dialogue_prompt("student", kind, context, rubric, policy_revision),
            dialogue_student_schema(kind, context, policy_revision),
            lambda value: check_student_output(value, rounds, coding, index, kind, hint),
            settings_override=student_settings(config, index))
        snapshot = stage_snapshot(raw, index, kind, [row["snapshot"] for row in rounds], hint)
        freeze_value(run / "snapshots" / f"stage-{STAGES[index]}.json", snapshot)
        if index == 0:
            freeze_value(run / "independent-stage.json", snapshot)
        current = {"number": index + 1, "raw_student": raw, "snapshot": snapshot}
        rounds.append(current)
        last = next_turn_is_final(run, config, index)
        current["last_attempt"] = last
        teacher = journal.call(f"teacher-after-{index + 1:02d}", "teacher", dialogue_prompt("teacher", "check",
            dialogue_teacher_context(item, rounds, coding, config, last, policy_revision), rubric, policy_revision), TEACHER_RESPONSE,
            lambda value: check_teacher_output(value, rounds, config, last, policy_revision))
        current["teacher"] = teacher
        hint = released_dialogue_hint(teacher, rounds)
        if hint:
            current["released_hint"] = hint
        save(run / "state.json", {"rounds": rounds, "coding_metrics_sha256": digest(coding)})
        if teacher["action"] == "finish":
            break
    final = rounds[-1]["teacher"]
    if final["action"] != "finish":
        raise ValueError("Dialogue ended without the required final fact check")
    snapshots = [row["snapshot"] for row in rounds]
    frozen = {"snapshots": snapshots, "sha256": digest(snapshots)}
    freeze_value(run / "student-frozen.json", frozen)
    agreed = final["agreement"] == "agreed"
    assessment = joint_assessment(final)
    statistics = usage_summary(run)
    finished = time.time()
    statistics.update(rounds=len(rounds), hints=sum("released_hint" in row for row in rounds), challenges=0,
        student_calls=actual_role_calls(run, "student"), teacher_calls=actual_role_calls(run, "teacher"),
        wall_seconds=finished - manifest["created_unix"], performance=performance_summary(run, manifest["created_unix"], finished))
    result = {"version": VERSION, "status": "complete" if agreed else "needs_review", "id": item["id"],
        "dialogue_policy_revision": policy_revision,
        "prediction_owner": "teacher_student_consensus", "config": config, "rounds": rounds, "stages": snapshots,
        "coding_metrics": coding, "student_evaluation": rounds[-1]["raw_student"]["evaluation"],
        "initial_student_evaluation": rounds[0]["raw_student"]["evaluation"], "teacher_verification": final,
        "assessment": assessment, "consensus": {"status": final["agreement"], "student_frozen_sha256": frozen["sha256"]},
        "solution_verdict": final["solution_verdict"],
        "stop_reason": "algorithm_verified" if final["solution_verdict"] == "valid" else "bounded_attempts_ended",
        "statistics": statistics}
    path = run / "result.json"
    if path.exists():
        previous = read_json(path)
        if any(previous[key] != result[key] for key in result if key != "statistics"):
            raise ValueError("Completed dialogue result was modified")
        result = previous
    else:
        save(path, result)
    if agreed:
        prediction = {"id": item["id"], **{key: assessment[key] for key in ("level", "label", "reason")}}
        freeze_value(run / "prediction.json", prediction)
    elif (run / "prediction.json").exists():
        raise ValueError("A disagreement cannot have a silently selected prediction")
    (run / "report.md").write_text(render_report(result), encoding="utf-8")
    save(run / "status.json", {"status": result["status"], "statistics": result["statistics"]})
    return result


def render_report(result):
    if result.get("dialogue_policy_revision", 1) >= adaptive.REVISION:
        return render_adaptive_report(result)
    if result.get("dialogue_policy_revision", 1) >= supervision.REVISION:
        return render_supervised_report(result)
    if result["version"] != VERSION:
        return render_legacy_report(result)
    config, statistics = result["config"], result["statistics"]
    lines = ["# 师生讨论难度报告", "", result["id"], "", "## 讨论结论", ""]
    lines += [f"策略修订为 {result.get('dialogue_policy_revision', 1)}。", ""]
    if result["assessment"]:
        conclusion = result["assessment"]
        lines += [f"{conclusion['level']} · {conclusion['label']}", "", conclusion["reason"], "",
                  "| 维度 | 六档判断 | 依据 |", "| --- | ---: | --- |"]
        for row in conclusion["profile"]:
            explanation = row["explanation"].replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {row['dimension']} | {row['score']} | {explanation} |")
    else:
        lines += ["预算内尚未形成共识，双方提议保存在记录中。", ""]
    lines += ["", "0 表示该维度未知，1～6 为当前模拟条件下的定性判断。", "",
        f"Student 使用 {config['student']['model']}，默认推理强度 {config['student']['reasoning_effort']}。",
        f"Teacher 使用 {config['teacher']['model']}，推理强度 {config['teacher']['reasoning_effort']}。",
        f"实际 Student 调用 {statistics['student_calls']} 次，Teacher 调用 {statistics['teacher_calls']} 次，Hint {statistics['hints']} 条。",
        f"算法核查为 {result['solution_verdict']}，评分记录可信度为 {result['teacher_verification']['record_check']['confidence']}。", "",
        "## 冻结轨迹与讨论", ""]
    for row in result["rounds"]:
        snapshot, student, teacher = row["snapshot"], row["raw_student"]["evaluation"], row["teacher"]
        lines += [f"### 阶段 {snapshot['stage']} · {snapshot['kind']}", "",
            f"Student 提议 {student['level']} 档，可接受档位 {student['acceptable_levels']}。", "", student["reason"], ""]
        lines += ["- 已发现的性质。" + finding["claim"] + " 依据为 " + finding["evidence"] for finding in snapshot["findings"]]
        lines += ["- 尚未解决。" + obstacle["description"] for obstacle in snapshot["unresolved_obstacles"]]
        if snapshot["hint_received"]:
            lines += ["", "本阶段接收的提示为 " + snapshot["hint_received"]["text"], "",
                      "提示后进展为 " + snapshot["progress_after_hint"]]
        if row["raw_student"]["discussion_response"]:
            lines += ["", row["raw_student"]["discussion_response"]]
        lines += ["", f"Teacher 提议 {teacher['public_proposal']['level']} 档，行动为 {teacher['action']}。", "",
                  teacher["public_proposal"]["reason"], ""]
        if "released_hint" in row:
            hint = row["released_hint"]
            lines += [f"本阶段后释放 {hint['id']}，标注强度为 {hint['level']}。", "", hint["text"], "",
                      "实际透露的信息为 " + hint["discloses"], ""]
    evaluation = result["student_evaluation"]
    for heading, field in [("独立阶段", "independent_stage_assessment"), ("提示后的推理", "reasoning_after_hints"),
                           ("累积困难", "cumulative_burden"), ("能力限制", "capability_limits")]:
        lines += ["## " + heading, "", evaluation[field], ""]
    lines += ["## 标准实现统计", "", "| 实现序号 | 有效行 | 已标注模板行 | 题目部分有效行 | 模板标注 |",
              "| --- | ---: | ---: | ---: | --- |"]
    for row in result["coding_metrics"]["public"]["implementations"]:
        lines.append(f"| {row['reference_index']} | {row['effective_lines']} | {row['template_effective_lines']} | {row['problem_effective_lines']} | {row['template_annotation_status']} |")
    lines += ["", "计数忽略空行与纯注释行。模板仅按显式范围扣除，候选声明保存在 JSON 中。代码长度是粗略代理，C 依据标准实现，算法完成判断要求设计、证明和复杂度。", "",
              "## 事实核查", "", result["teacher_verification"]["correctness_check"], "",
              result["teacher_verification"]["complexity_check"], ""]
    record = result["teacher_verification"]["record_check"]
    lines += ["- " + issue for issue in result["teacher_verification"]["critical_issues"]]
    for key in ("missed_obstacles", "hint_misattributions"):
        lines += ["- " + issue for issue in record[key]]
    lines += ["", record["comments"], "", "## 性能与不确定性", "",
        f"实际墙钟耗时 {statistics['wall_seconds']:.3f} 秒，调用累计耗时 {statistics['model_elapsed_seconds']:.3f} 秒。",
        "CLI 用量为 " + json.dumps(statistics["usage"], ensure_ascii=False) + "。实际账单费用未知。", ""]
    lines += ["- " + uncertainty for uncertainty in evaluation["uncertainties"]]
    lines += ["", "模型模拟结果属于当前模型和预算下的过程证据。公开题可能被模型记忆，代码长度与模型表现均不能直接换算人类编程难度或通过率。", ""]
    return "\n".join(lines)


def audit_dialogue_case(run):
    result, manifest = read_json(run / "result.json"), read_json(run / "manifest.json")
    item = validate_item(read_json(run / "item.json"))
    config = validate_config(deepcopy(manifest["config"]))
    if result.get("dialogue_policy_revision", 1) != manifest.get("dialogue_policy_revision", 1):
        raise ValueError("Dialogue policy revision mismatch")
    if (manifest["version"] != VERSION or result["version"] != VERSION or result["id"] != item["id"]
            or result["config"] != config or digest(item) != manifest["item_sha256"]):
        raise ValueError("Dialogue identity mismatch")
    for name, expected in manifest["source_sha256"].items():
        if digest((run / "frozen" / name).read_bytes()) != expected:
            raise ValueError("Frozen dialogue source was modified")
    coding = coding_metrics(item)
    if read_json(run / "coding-metrics.json") != coding or result["coding_metrics"] != coding:
        raise ValueError("Standard code metrics were modified")
    requests, accepted, records, sessions = {}, {}, [], []
    for directory in (run / "calls").iterdir():
        request = read_json(directory / "request.json")
        requests[directory.name] = request
        attempts = sorted(directory.glob("attempt-*/record.json"))
        if len(attempts) > config["attempts"]:
            raise ValueError("Retry budget exceeded")
        for path in attempts:
            record = read_json(path)
            records.append(record)
            if record["request_sha256"] != digest(request) or record["role"] != request["role"]:
                raise ValueError("Call journal mismatch")
            if record.get("usage", {}).get("output_tokens", 0) > request["max_output_tokens"] and record["status"] == "valid":
                raise ValueError("Accepted call exceeded its sampling-token limit")
            if record["status"] != "valid":
                continue
            response = validate(read_json(path.parent / "accepted.json"), request["schema"])
            if digest(response) != record["response_sha256"] or directory.name in accepted:
                raise ValueError("First valid response was modified")
            accepted[directory.name] = response
            sessions += record.get("thread_ids", [])
            if (path.parent / "transport.json").exists():
                transport = read_json(path.parent / "transport.json")
                if transport.get("tool_types") or len(transport.get("thread_ids", [])) != 1 or not transport.get("turn_completed"):
                    raise ValueError("Isolated model transport was violated")
    for role in ("student", "teacher"):
        if sum(record["role"] == role for record in records) > config["max_rounds"]:
            raise ValueError("Actual role invocation budget exceeded")
    if len(sessions) != len(set(sessions)):
        raise ValueError("Model sessions were reused")
    rounds = result["rounds"]
    if not 1 <= len(rounds) <= config["max_rounds"]:
        raise ValueError("Stage budget exceeded")
    rubric = (run / "frozen/references/rubric.md").read_text(encoding="utf-8")
    policy_revision = manifest.get("dialogue_policy_revision", 1)
    expected_phases = set()
    previous = []
    for index, row in enumerate(rounds):
        if row["number"] != index + 1:
            raise ValueError("Stage numbering was modified")
        kind = "discussion" if previous and previous[-1]["teacher"]["action"] == "discuss" else "solve"
        context = dialogue_student_context(item, previous, coding, config, index, kind, run)
        raw = row["raw_student"]
        check_student_output(raw, previous, coding, index, kind, context["hint_received"])
        snapshot = stage_snapshot(raw, index, kind, [old["snapshot"] for old in previous], context["hint_received"])
        if row["snapshot"] != snapshot or read_json(run / "snapshots" / f"stage-{STAGES[index]}.json") != snapshot:
            raise ValueError("Frozen stage snapshot or provenance was modified")
        student_phase, teacher_phase = f"student-{index + 1:02d}", f"teacher-after-{index + 1:02d}"
        expected_phases.update((student_phase, teacher_phase))
        expected_student = {"role": "student", **student_settings(config, index),
            "prompt": dialogue_prompt("student", kind, context, rubric, policy_revision),
            "schema": dialogue_student_schema(kind, context, policy_revision)}
        if requests.get(student_phase) != expected_student or accepted.get(student_phase) != raw:
            raise ValueError("Student context isolation or first-valid output mismatch")
        student_count = sum(record["role"] == "student" and record["phase"] <= student_phase for record in records)
        teacher_count = sum(record["role"] == "teacher" and record["phase"] < teacher_phase for record in records)
        last = index + 1 == config["max_rounds"] or student_count >= config["max_rounds"] or teacher_count >= config["max_rounds"] - 1
        if row["last_attempt"] != last:
            raise ValueError("Bounded-turn checkpoint mismatch")
        prefix = previous + [row]
        check_teacher_output(row["teacher"], prefix, config, last, policy_revision)
        expected_teacher = {"role": "teacher", **config["teacher"], "prompt": dialogue_prompt("teacher", "check",
            dialogue_teacher_context(item, prefix, coding, config, last, policy_revision), rubric, policy_revision), "schema": TEACHER_RESPONSE}
        if requests.get(teacher_phase) != expected_teacher or accepted.get(teacher_phase) != row["teacher"]:
            raise ValueError("Teacher check differs from frozen input or response")
        if released_dialogue_hint(row["teacher"], prefix) != row.get("released_hint", {}):
            raise ValueError("Hint authorization changed")
        if row["teacher"]["action"] == "finish" and index + 1 != len(rounds):
            raise ValueError("Dialogue continued after a final check")
        previous.append(row)
    if set(requests) != expected_phases or set(accepted) != expected_phases:
        raise ValueError("Unexpected model calls or missing evaluation")
    snapshots = [row["snapshot"] for row in rounds]
    if (read_json(run / "independent-stage.json") != snapshots[0] or result["stages"] != snapshots
            or read_json(run / "student-frozen.json") != {"snapshots": snapshots, "sha256": digest(snapshots)}
            or read_json(run / "state.json") != {"rounds": rounds, "coding_metrics_sha256": digest(coding)}):
        raise ValueError("Frozen independent evidence or state mismatch")
    final = rounds[-1]["teacher"]
    agreed = final["agreement"] == "agreed"
    assessment = joint_assessment(final)
    if (final["action"] != "finish" or result["teacher_verification"] != final
            or result["student_evaluation"] != rounds[-1]["raw_student"]["evaluation"]
            or result["initial_student_evaluation"] != rounds[0]["raw_student"]["evaluation"]
            or result["assessment"] != assessment or result["prediction_owner"] != "teacher_student_consensus"
            or result["consensus"] != {"status": final["agreement"], "student_frozen_sha256": digest(snapshots)}
            or result["status"] != ("complete" if agreed else "needs_review")
            or result["solution_verdict"] != final["solution_verdict"]
            or result["stop_reason"] != ("algorithm_verified" if final["solution_verdict"] == "valid" else "bounded_attempts_ended")):
        raise ValueError("Joint rating or original proposals were modified")
    if agreed:
        prediction = {"id": item["id"], **{key: assessment[key] for key in ("level", "label", "reason")}}
        if read_json(run / "prediction.json") != prediction:
            raise ValueError("Published grade differs from the explicit consensus")
    elif (run / "prediction.json").exists():
        raise ValueError("Unresolved proposals were silently converted to a prediction")
    statistics = result["statistics"]
    if any(statistics.get(key) != value for key, value in usage_summary(run).items()):
        raise ValueError("Usage totals differ from actual invocations")
    if (statistics["student_calls"] != sum(record["role"] == "student" for record in records)
            or statistics["teacher_calls"] != sum(record["role"] == "teacher" for record in records)
            or statistics["rounds"] != len(rounds)
            or statistics["challenges"] != 0
            or statistics["hints"] != sum("released_hint" in row for row in rounds)
            or statistics["performance"] != performance_summary(run, manifest["created_unix"], manifest["created_unix"] + statistics["wall_seconds"])):
        raise ValueError("Performance or hint totals were modified")
    return {"id": item["id"], "version": VERSION, "status": "pass", "rounds": len(rounds),
            "session_ids": sessions, "hints": statistics["hints"], "model_calls": len(records),
            "consensus": final["agreement"], "dialogue_policy_revision": policy_revision}


def supervised_student_context(item, rounds, ledger, assistance, coding, config, number, run):
    return {"problem": student_material(item), "round": number,
        "exploration_limit": config["max_rounds"], "budget": student_settings(config, number - 1),
        "ledger": ledger, "assistance": assistance,
        "previous_steps": rounds, "coding_metrics": coding["public"],
        "confirmed_experience": confirmed_experience(run)}


def supervised_role_calls(run, role, through):
    prefix = "student-" if role == "student" else "teacher-step-"
    return sum(read_json(path).get("role") == role for path in run.glob("calls/*/attempt-*/record.json")
        if path.parents[1].name.startswith(prefix) and path.parents[1].name[len(prefix):].isdigit()
        and int(path.parents[1].name[len(prefix):]) <= through)


def supervised_teacher_context(item, rounds, ledger, assistance, student, config, number):
    hint_count = sum(row["kind"] == "hint" for row in assistance)
    return {"problem": item, "round": number, "previous_steps": rounds,
        "pending_ledger": supervision.pending_ledger(ledger, student, number), "student": student,
        "assistance": assistance,
        "hint_allowed": number < config["max_rounds"] and hint_count < config["max_hints"],
        "required_claim_ids": [row["id"] for row in student["claims"]] + [
            row["claim_id"] for row in student["review_responses"] if row["position"] == "dispute"]}


def supervised_snapshot(number, student, teacher, ledger, assistance, verification, previous):
    snapshot = {"number": number, "student": student, "teacher": teacher,
        "ledger": ledger, "released_assistance": assistance, "verification": verification,
        "previous_sha256": previous[-1]["sha256"] if previous else ""}
    return dict(snapshot, sha256=digest(snapshot))


def supervised_rating_context(item, rounds, ledger, assistance, coding, frozen_hash):
    return {"problem": student_material(item), "frozen_steps": rounds, "ledger": ledger,
        "assistance": assistance, "coding_metrics": coding["public"],
        "frozen_sha256": frozen_hash, "solving_ended": True}


def validate_rating_check(value):
    validate(value, supervision.RATING_CHECK)
    if value["consistent"] == bool(value["issues"]):
        raise ValueError("Rating consistency must agree with its factual issue list")
    return value


def solve_supervised(item, run, config, journal, manifest):
    coding = freeze_value(run / "coding-metrics.json", coding_metrics(item))
    rubric = (run / "frozen/references/rubric.md").read_text(encoding="utf-8")
    rounds, ledger, assistance = [], {}, []
    # Reserve the final Student rating and Teacher evidence check even after retries.
    for index in range(config["max_rounds"]):
        if (supervised_role_calls(run, "student", index) >= config["max_rounds"]
                or supervised_role_calls(run, "teacher", index) >= config["max_rounds"]):
            break
        number = index + 1
        context = supervised_student_context(item, rounds, ledger, assistance, coding, config, number, run)
        student = journal.call(f"student-{number:02d}", "student", supervision.prompt("student", context, rubric),
            supervision.ATTEMPT, lambda value: supervision.validate_attempt(value, ledger, assistance, number),
            settings_override=student_settings(config, index))
        # Freeze before Teacher reads the step. Recovery must use this same first-valid response.
        freeze_value(run / "snapshots" / f"student-{number:02d}.json", student)
        teacher_context = supervised_teacher_context(item, rounds, ledger, assistance, student, config, number)
        remaining_student = config["max_rounds"] - supervised_role_calls(run, "student", number)
        remaining_teacher = config["max_rounds"] - supervised_role_calls(run, "teacher", index)
        teacher_context["hint_allowed"] &= remaining_student > 0 and remaining_teacher > 1
        teacher = journal.call(f"teacher-step-{number:02d}", "teacher",
            supervision.prompt("teacher", teacher_context, rubric), supervision.REVIEW,
            lambda value: supervision.apply_review(value, student, ledger, number, teacher_context["hint_allowed"]))
        ledger, released, verification = supervision.apply_review(
            teacher, student, ledger, number, teacher_context["hint_allowed"])
        snapshot = supervised_snapshot(number, student, teacher, ledger, released, verification, rounds)
        freeze_value(run / "snapshots" / f"checked-{number:02d}.json", snapshot)
        rounds.append(snapshot)
        assistance += released
        save(run / "state.json", {"rounds": rounds, "ledger": ledger, "assistance": assistance})
        if verification["status"] == "verified":
            break
    if not rounds:
        raise ValueError("No checked exploration step is available")
    frozen = {"steps": rounds, "sha256": digest(rounds)}
    freeze_value(run / "student-frozen.json", frozen)
    initial = [row["description"] for row in rounds[0]["student"]["unresolved_obstacles"]]
    rating_context = supervised_rating_context(item, rounds, ledger, assistance, coding, frozen["sha256"])
    grade = journal.call("student-rating", "student", supervision.prompt("rate", rating_context, rubric),
        supervision.grade_schema(ledger, assistance), lambda value: supervision.validate_grade(value, ledger, assistance, initial, coding["public"]))
    check_context = {**rating_context, "trusted_reference_for_teacher_only": item, "student_rating": grade}
    rating_check = journal.call("teacher-rating-check", "teacher",
        supervision.prompt("rating_check", check_context, rubric), supervision.RATING_CHECK, validate_rating_check)
    statistics = usage_summary(run)
    finished = time.time()
    statistics.update(rounds=len(rounds), hints=sum(row["kind"] == "hint" for row in assistance),
        corrections=sum(row["kind"] in ("correction", "candidate_check") for row in assistance),
        student_calls=actual_role_calls(run, "student"), teacher_calls=actual_role_calls(run, "teacher"),
        wall_seconds=finished - manifest["created_unix"],
        performance=performance_summary(run, manifest["created_unix"], finished))
    result = {"version": VERSION, "dialogue_policy_revision": supervision.REVISION, "id": item["id"],
        "status": "complete" if rating_check["consistent"] else "needs_review", "config": config,
        "prediction_owner": "student", "rounds": rounds, "ledger": ledger, "assistance": assistance,
        "student_evaluation": grade, "assessment": {**grade, "source": "student_frozen_trajectory"},
        "rating_check": rating_check, "coding_metrics": coding, "student_frozen_sha256": frozen["sha256"],
        "rating_confidence": rating_check["confidence"] if rating_check["consistent"] else "low",
        "solution_verdict": rounds[-1]["verification"]["status"],
        "stop_reason": "verified" if rounds[-1]["verification"]["status"] == "verified" else "exploration_budget_exhausted",
        "statistics": statistics}
    if (run / "result.json").exists():
        previous = read_json(run / "result.json")
        if any(previous[key] != result[key] for key in result if key != "statistics"):
            raise ValueError("Completed supervised result was modified")
        result = previous
    else:
        save(run / "result.json", result)
    if result["status"] == "complete":
        freeze_value(run / "prediction.json", {"id": item["id"], **{key: grade[key] for key in ("level", "label", "reason")}})
    elif (run / "prediction.json").exists():
        raise ValueError("A disputed rating cannot silently export a prediction")
    (run / "report.md").write_text(render_supervised_report(result), encoding="utf-8")
    save(run / "status.json", {"status": result["status"], "statistics": result["statistics"]})
    return result


def render_supervised_report(result):
    grade, stats = result["student_evaluation"], result["statistics"]
    lines = ["# 逐步监督难度报告", "", result["id"], "",
        f"Student 评级为 {grade['level']} · {grade['label']}。", "", grade["reason"], "",
        f"候选验证为 {result['solution_verdict']}，评分依据可信度为 {result['rating_confidence']}。", "",
        "| 维度 | 六档判断 | 依据 |", "| --- | ---: | --- |"]
    for row in grade["profile"]:
        lines.append(f"| {row['dimension']} | {row['score']} | " + row["explanation"].replace("|", "\\|") + " |")
    lines += ["", "维度0表示未知，1～6为当前模拟条件下的定性判断。", "", "## 逐轮核查", ""]
    for step in result["rounds"]:
        lines += [f"### 第 {step['number']} 轮", "", "Teacher 判定为 " + step["teacher"]["step_status"] + "。", ""]
        for check in step["teacher"]["claim_checks"]:
            lines += [f"- {check['claim_id']}，{check['verdict']}。{check['reason']}"]
            example = check["counterexample"]
            if example["method"] != "none":
                lines += ["  反例输入为 " + example["input"] + "。Student 预期为 " + example["student_outcome"]
                    + "，核查结果为 " + example["actual_outcome"] + "。" + example["justification"]]
        lines += ["", "完成核查为 " + step["verification"]["status"] + "。" + "。".join(step["verification"]["reasons"]), ""]
        for row in step["released_assistance"]:
            lines += [f"- {row['id']}，{row['kind']}。{row['text']} 实际透露的信息为 {row['information_disclosed']}"]
    lines += ["", "## 冻结断言", "", "| 断言 | 内容 | 最终状态 | 信息来源 |", "| --- | --- | --- | --- |"]
    for key, row in result["ledger"].items():
        origin = ", ".join(row["effective_assistance_ids"]) or "独立提出"
        lines.append(f"| {key} | " + row["claim"]["text"].replace("|", "\\|") + f" | {row['status']} | {origin} |")
    lines += ["", "## 最终评分依据核查", "", result["rating_check"]["comments"], ""]
    lines += ["- " + issue for issue in result["rating_check"]["issues"]]
    lines += ["", "## 运行条件与限制", "",
        f"探索 {stats['rounds']} 轮，Student 调用 {stats['student_calls']} 次，Teacher 调用 {stats['teacher_calls']} 次，Hint {stats['hints']} 条，纠错及候选反馈 {stats['corrections']} 条。",
        f"墙钟 {stats['wall_seconds']:.3f} 秒，模型调用累计 {stats['model_elapsed_seconds']:.3f} 秒。",
        "模型配置为 " + json.dumps(result["config"], ensure_ascii=False) + "。",
        "CLI 用量为 " + json.dumps(stats["usage"], ensure_ascii=False) + "。账单费用未知。", "",
        "verified 表示通过本系统的逐项证据与反例挑战门槛。模型核查仍可能出错，形式化证明和真实 OJ 验收需要另行完成。",
        "C 使用标准程序有效行数与模板标注的近似统计。模型表现不能直接换算人类通过率。", ""]
    lines += ["- " + uncertainty for uncertainty in grade["uncertainties"]]
    return "\n".join(lines) + "\n"


def audit_supervised_case(run):
    result, manifest = read_json(run / "result.json"), read_json(run / "manifest.json")
    item = validate_item(read_json(run / "item.json"))
    config = validate_config(deepcopy(manifest["config"]))
    if (result["version"] != VERSION or manifest["version"] != VERSION
            or result["dialogue_policy_revision"] != supervision.REVISION
            or manifest["dialogue_policy_revision"] != supervision.REVISION
            or result["config"] != config or digest(item) != manifest["item_sha256"] or result["id"] != item["id"]):
        raise ValueError("Supervised identity or configuration mismatch")
    for name, expected in manifest["source_sha256"].items():
        if digest((run / "frozen" / name).read_bytes()) != expected:
            raise ValueError("Frozen supervised source was modified")
    coding = coding_metrics(item)
    if result["coding_metrics"] != coding or read_json(run / "coding-metrics.json") != coding:
        raise ValueError("Reference code statistics were modified")
    records, sessions, phases = [], [], set()
    rubric = (run / "frozen/references/rubric.md").read_text(encoding="utf-8")

    def expect(phase, role, response, task, context, schema, settings):
        directory = run / "calls" / phase
        phases.add(phase)
        request = {"role": role, **settings, "prompt": supervision.prompt(task, context, rubric), "schema": schema}
        if read_json(directory / "request.json") != request:
            raise ValueError("Supervised prompt, role, budget or isolation mismatch")
        attempts = sorted(directory.glob("attempt-*/record.json"))
        if not attempts or len(attempts) > config["attempts"]:
            raise ValueError("Fixed attempt budget mismatch")
        accepted = []
        for path in attempts:
            record = read_json(path)
            records.append(record)
            if record["request_sha256"] != digest(request) or record["role"] != role:
                raise ValueError("Supervised journal identity mismatch")
            if record["status"] == "valid":
                raw = validate(read_json(path.parent / "accepted.json"), schema)
                if digest(raw) != record["response_sha256"] or raw != response:
                    raise ValueError("First valid supervised response changed")
                if record.get("usage", {}).get("output_tokens", 0) > request["max_output_tokens"]:
                    raise ValueError("Accepted response exceeded token budget")
                if (path.parent / "transport.json").exists():
                    transport = read_json(path.parent / "transport.json")
                    if transport.get("tool_types") or not transport.get("turn_completed"):
                        raise ValueError("Tool-free isolated transport violated")
                if len(record.get("thread_ids", [])) != 1:
                    raise ValueError("Expected one fresh isolated context")
                sessions.extend(record["thread_ids"])
                accepted.append(record)
        if len(accepted) != 1:
            raise ValueError("A checked phase needs exactly one accepted response")

    rounds, ledger, assistance = [], {}, []
    for index, step in enumerate(result["rounds"]):
        number = index + 1
        if number > config["max_rounds"] or step["number"] != number:
            raise ValueError("Exploration round budget or numbering mismatch")
        student = supervision.validate_attempt(step["student"], ledger, assistance, number)
        context = supervised_student_context(item, rounds, ledger, assistance, coding, config, number, run)
        expect(f"student-{number:02d}", "student", student, "student", context, supervision.ATTEMPT, student_settings(config, index))
        if read_json(run / "snapshots" / f"student-{number:02d}.json") != student:
            raise ValueError("Independent Student step changed")
        teacher_context = supervised_teacher_context(item, rounds, ledger, assistance, student, config, number)
        student_used = sum(record["role"] == "student" for record in records)
        teacher_used = sum(record["role"] == "teacher" for record in records)
        teacher_context["hint_allowed"] &= student_used < config["max_rounds"] and teacher_used < config["max_rounds"] - 1
        expect(f"teacher-step-{number:02d}", "teacher", step["teacher"], "teacher", teacher_context, supervision.REVIEW, config["teacher"])
        ledger, released, verification = supervision.apply_review(step["teacher"], student, ledger, number, teacher_context["hint_allowed"])
        expected = supervised_snapshot(number, student, step["teacher"], ledger, released, verification, rounds)
        if step != expected or read_json(run / "snapshots" / f"checked-{number:02d}.json") != expected:
            raise ValueError("Claim ledger, review, dependency invalidation or snapshot chain changed")
        rounds.append(expected)
        assistance += released
        if verification["status"] == "verified" and number != len(result["rounds"]):
            raise ValueError("Exploration continued after verification")
    frozen = {"steps": rounds, "sha256": digest(rounds)}
    if read_json(run / "student-frozen.json") != frozen or result["student_frozen_sha256"] != frozen["sha256"]:
        raise ValueError("Complete supervised trajectory changed")
    if result["ledger"] != ledger or result["assistance"] != assistance:
        raise ValueError("Final claim or assistance record mismatch")
    if read_json(run / "state.json") != {"rounds": rounds, "ledger": ledger, "assistance": assistance}:
        raise ValueError("Checked state was modified")
    grade = result["student_evaluation"]
    initial = [row["description"] for row in rounds[0]["student"]["unresolved_obstacles"]]
    supervision.validate_grade(grade, ledger, assistance, initial, coding["public"])
    context = supervised_rating_context(item, rounds, ledger, assistance, coding, frozen["sha256"])
    expect("student-rating", "student", grade, "rate", context, supervision.grade_schema(ledger, assistance), config["student"])
    check_context = {**context, "trusted_reference_for_teacher_only": item, "student_rating": grade}
    check = validate_rating_check(result["rating_check"])
    expect("teacher-rating-check", "teacher", check, "rating_check", check_context, supervision.RATING_CHECK, config["teacher"])
    if set(path.name for path in (run / "calls").iterdir()) != phases:
        raise ValueError("Unchecked or unexpected phase exists")
    if len(set(sessions)) != len(sessions) or len(records) > 2 * (config["max_rounds"] + 1):
        raise ValueError("Contexts reused or total call budget exceeded")
    if any(sum(row["role"] == role for row in records) > config["max_rounds"] + 1 for role in ("student", "teacher")):
        raise ValueError("Role invocation budget exceeded")
    statistics = result["statistics"]
    if (any(statistics[key] != value for key, value in usage_summary(run).items())
            or statistics["rounds"] != len(rounds)
            or statistics["student_calls"] != sum(row["role"] == "student" for row in records)
            or statistics["teacher_calls"] != sum(row["role"] == "teacher" for row in records)
            or statistics["hints"] != sum(row["kind"] == "hint" for row in assistance)
            or statistics["corrections"] != sum(row["kind"] in ("correction", "candidate_check") for row in assistance)
            or statistics["performance"] != performance_summary(run, manifest["created_unix"], manifest["created_unix"] + statistics["wall_seconds"])):
        raise ValueError("Actual supervised call statistics mismatch")
    if (result["assessment"] != {**grade, "source": "student_frozen_trajectory"}
            or result["prediction_owner"] != "student"
            or result["status"] != ("complete" if check["consistent"] else "needs_review")
            or result["rating_confidence"] != (check["confidence"] if check["consistent"] else "low")
            or result["solution_verdict"] != rounds[-1]["verification"]["status"]
            or result["stop_reason"] != ("verified" if result["solution_verdict"] == "verified" else "exploration_budget_exhausted")):
        raise ValueError("Student rating or completion state was replaced")
    if result["status"] == "complete":
        if read_json(run / "prediction.json") != {"id": item["id"], **{key: grade[key] for key in ("level", "label", "reason")}}:
            raise ValueError("Exported score differs from Student rating")
    elif (run / "prediction.json").exists():
        raise ValueError("Factually disputed rating exported as final")
    return {"id": item["id"], "version": VERSION, "dialogue_policy_revision": supervision.REVISION,
        "status": "pass", "rounds": len(rounds), "model_calls": len(records), "session_ids": sessions,
        "hints": statistics["hints"], "solution_verdict": result["solution_verdict"]}


def adaptive_student_context(item, rounds, ledger, assistance, coding, config, number, run):
    first = rounds[0]["student"] if rounds else None
    return {"problem": student_material(item), "round": number, "exploration_limit": config["max_rounds"],
        "budget": student_settings(config, number - 1), "ledger": adaptive.compact_ledger(ledger),
        "initial_obstacles": first["unresolved_obstacles"] if first else [],
        "independent_attempts": first["attempted_approaches"] if first else [],
        "assistance": assistance, "latest_feedback": rounds[-1]["public_feedback"] if rounds else {},
        "coding_metrics": coding["public"], "confirmed_experience": confirmed_experience(run)}


def adaptive_teacher_context(item, student_view, student, ledger, rounds, can_continue, config, assistance):
    return {"problem": item, "student_view": student_view, "student": adaptive.progress_only(student),
        "pending_ledger": supervision.pending_ledger(ledger, student, student_view["round"]),
        "required_claim_ids": [row["id"] for row in student["claims"]] + [row["claim_id"]
            for row in student["review_responses"] if row["position"] == "dispute"],
        "controller": {"can_continue": can_continue, "hint_allowed": can_continue and sum(
            row["kind"] == "hint" for row in assistance) < config["max_hints"],
            "candidate_key": adaptive.candidate_key(student, ledger),
            "previous_candidate_key": rounds[-1]["progress"]["candidate_key"] if rounds else "",
            "previous_candidate_check": rounds[-1]["effective_teacher"]["candidate_check"] if rounds else {}},
        "prior_hints": [row for row in assistance if row["kind"] == "hint"]}


def adaptive_snapshot(number, student, teacher, effective, ledger, released, verification, progress, rounds):
    public = {**effective, "action": progress["action"], "feedback": teacher["feedback"]}
    result = {"number": number, "student": student, "teacher": teacher, "effective_teacher": effective,
        "public_feedback": public, "ledger": ledger, "released_assistance": released,
        "verification": verification, "progress": progress,
        "previous_sha256": rounds[-1]["sha256"] if rounds else ""}
    return dict(result, sha256=digest(result))


def adaptive_attempt_limit(config, used, reserved, role_used=None):
    limits = [config["attempts"], adaptive.total_call_limit(config) - used - reserved]
    if role_used is not None:
        limits.append(config["max_rounds"] - role_used)
    return min(limits)


def adaptive_can_start(config, preparation_calls, student_used, teacher_used):
    used = preparation_calls + student_used + teacher_used
    return (adaptive_attempt_limit(config, used, 3, student_used) > 0
            and teacher_used < config["max_rounds"])


def adaptive_interruption(number, phase):
    return {"round": number, "phase": phase,
            "role": "teacher" if phase.startswith("teacher-") else "student"}


def adaptive_phase_calls(run, phase):
    return len(list((run / "calls" / phase).glob("attempt-*/record.json")))


def adaptive_prepare_context(item, coding, run):
    return {"problem": item, "coding_metrics": coding["public"], "confirmed_experience": confirmed_experience(run)}


def adaptive_discussion_context(item, preliminary, rounds, ledger, assistance, coding, catalog, interruption=None):
    initial, _, _ = adaptive.normalize_teacher_rating(preliminary["rating"], {}, coding["public"], catalog)
    student = adaptive.student_rating(rounds[-1]["student"], rounds[:-1], ledger, coding["public"], catalog)
    initial_scores = {"level": initial["level"], "profile": [
        {"dimension": row["dimension"], "score": row["score"]} for row in initial["profile"]]} if initial else None
    return {"problem": student_material(item), "teacher_preliminary_scores": initial_scores,
        "student_blind_rating": student, "ledger": adaptive.compact_ledger(ledger), "assistance": assistance,
        "student_rounds": [{"attempts": step["student"]["attempted_approaches"],
                            "obstacles": step["student"]["unresolved_obstacles"]} for step in rounds],
        "latest_feedback": rounds[-1]["public_feedback"], "coding_metrics": coding["public"],
        "exploration_interruption": interruption}


def adaptive_final_context(item, preliminary, rounds, ledger, assistance, coding, catalog, discussion, run, interruption=None):
    context = adaptive_discussion_context(item, preliminary, rounds, ledger, assistance, coding, catalog, interruption)
    context["problem"] = item
    initial, reference, _ = adaptive.normalize_teacher_rating(preliminary["rating"], {}, coding["public"], catalog)
    preliminary_view = deepcopy(preliminary)
    if initial:
        preliminary_view["rating"].update(initial, reference_range=reference["reference_range"])
        if "level" in reference["corrections"] or "K" in reference["corrections"]:
            preliminary_view["rating"]["reference_override_reason"] = ""
    elif reference.get("knowledge", {}).get("unmapped"):
        preliminary_view["rating"] = {"ready": False, "unmapped": reference["knowledge"]["unmapped"]}
    context["teacher_preliminary"] = preliminary_view
    context["discussion"] = discussion
    context["student_candidate_verification"] = rounds[-1]["verification"]
    context["confirmed_experience"] = confirmed_experience(run)
    return context


def adaptive_case_result(item, config, rounds, ledger, assistance, coding, catalog, preliminary, discussion, final, statistics, interruption=None):
    check = deepcopy(final["rating_check"])
    grade, reference, issues = adaptive.normalize_teacher_rating(final["rating"], ledger, coding["public"], catalog)
    initial, initial_reference, _ = adaptive.normalize_teacher_rating(preliminary["rating"], {}, coding["public"], catalog)
    check.update(reference)
    check["preliminary_knowledge"] = initial_reference.get("knowledge")
    check["preliminary_corrections"] = initial_reference.get("corrections", {})
    check["adjustment"] = adaptive.rating_adjustment(initial, grade)
    if final["route_status"] == "insufficient":
        issues.append("满分路线证据不足。")
    if issues:
        check.update(consistent=False, confidence="low", issues=list(dict.fromkeys(check["issues"] + issues)))
    assessment = dict(grade, source="teacher_final_rating") if grade and check["consistent"] else None
    verified = rounds[-1]["verification"]["status"] == "verified"
    verdict = "verified" if verified else "unverified" if rounds[-1]["student"]["solution"]["state"] == "candidate" else "incomplete"
    return {"version": COLOR_VERSION, "scale": SCALE_ID, "dialogue_policy_revision": adaptive.REVISION, "id": item["id"],
        "status": "complete" if assessment else "needs_review", "config": config,
        "prediction_owner": "teacher", "rounds": rounds, "ledger": ledger, "assistance": assistance,
        "teacher_preliminary": preliminary, "rating_discussion": discussion, "teacher_final": final,
        "assessment": assessment, "rating_check": check, "coding_metrics": coding,
        "rating_confidence": check["confidence"] if assessment else "low",
        "student_frozen_sha256": digest(rounds), "solution_verdict": verdict,
        "stop_reason": "verified" if verified else "exploration_call_failed" if interruption else "adaptive_stop_or_budget",
        "exploration_interruption": interruption,
        "process_evidence": [{"claim_id": key, "status": row["status"],
            "origin": "assisted" if row["effective_assistance_ids"] else "independent",
            "assistance_ids": row["effective_assistance_ids"]} for key, row in ledger.items()],
        "statistics": statistics}


def adaptive_statistics(run, manifest, rounds):
    statistics = usage_summary(run)
    finished = time.time()
    per_round = []
    for step in rounds:
        number = step["number"]
        row = {"round": number, "action": step["progress"]["action"]}
        for role, phase in (("student", f"student-{number:02d}"), ("teacher", f"teacher-step-{number:02d}")):
            records = [read_json(path) for path in (run / "calls" / phase).glob("attempt-*/record.json")]
            usage = {}
            for record in records:
                for key, value in record.get("usage", {}).items():
                    usage[key] = usage.get(key, 0) + value
            row[role] = {"calls": len(records), "elapsed_seconds": sum(record.get("elapsed_seconds", 0) for record in records),
                         "usage": usage, "calls_without_usage": sum(not record.get("usage") for record in records)}
        per_round.append(row)
    verified = bool(rounds) and rounds[-1]["verification"]["status"] == "verified"
    statistics.update(rounds=len(rounds), hints=sum(row["kind"] == "hint" for step in rounds for row in step["released_assistance"]),
        corrections=sum(row["kind"] in ("correction", "candidate_check") for step in rounds for row in step["released_assistance"]),
        student_calls=actual_role_calls(run, "student"), teacher_calls=actual_role_calls(run, "teacher"),
        wall_seconds=finished - manifest["created_unix"],
        performance=performance_summary(run, manifest["created_unix"], finished), per_round=per_round,
        first_round_verified=bool(rounds) and rounds[0]["verification"]["status"] == "verified",
        early_exit=verified and len(rounds) < manifest["config"]["max_rounds"],
        rating_discussion_rounds=int(bool(rounds)), extra_reflection_calls=0, supplementary_rating_calls=0,
        denied_verified_requests=sum(step["teacher"]["action"] == "verified" and step["verification"]["status"] != "verified" for step in rounds))
    return statistics


def standard_context(item, coding, run, blind):
    return {**adaptive_prepare_context(item, coding, run), "blind_reading": blind}


def standard_case_result(item, config, coding, catalog, blind, final, statistics):
    grade, reference, issues = adaptive.normalize_teacher_rating(final["rating"], {}, coding["public"], catalog)
    if final["route_status"] != "sufficient" or not final["route_steps"]:
        issues.append("满分路线证据不足。")
    if grade and not grade["reason"].strip():
        issues.append("缺少定档理由。")
    assessment = dict(grade, source="teacher_final_rating") if grade and not issues else None
    confidence = final["confidence"] if assessment else "low"
    return {"version": COLOR_VERSION, "scale": SCALE_ID, "dialogue_policy_revision": adaptive.REVISION,
        "id": item["id"], "config": config, "status": "complete" if assessment else "needs_review",
        "prediction_owner": "teacher", "teacher_blind": blind, "teacher_final": final,
        "rating_check": dict(reference, consistent=not issues, issues=issues, confidence=confidence),
        "assessment": assessment, "coding_metrics": coding, "rating_confidence": confidence,
        "rounds": [], "solution_verdict": "not_attempted", "statistics": statistics}


def solve_standard(item, run, config, journal, manifest, catalog):
    blind = journal.call("teacher-blind", "teacher", adaptive.prompt("blind", student_material(item), ""),
        adaptive.BLIND, attempts_override=adaptive_attempt_limit(config, 0, 1), reserve_calls=1)
    freeze_value(run / "teacher-blind.json", blind)
    coding = freeze_value(run / "coding-metrics.json", coding_metrics(item))
    rubric = (run / "frozen/references/rubric.md").read_text(encoding="utf-8")
    used = adaptive_phase_calls(run, "teacher-blind")
    final = journal.call("teacher-final-rating", "teacher",
        adaptive.prompt("standard", standard_context(item, coding, run, blind), rubric, catalog),
        adaptive.STANDARD_FINAL, attempts_override=adaptive_attempt_limit(config, used, 0))
    result = standard_case_result(item, config, coding, catalog, blind, final, adaptive_statistics(run, manifest, []))
    return publish_rating(run, result)


def solve_adaptive(item, run, config, journal, manifest, catalog):
    coding = freeze_value(run / "coding-metrics.json", coding_metrics(item))
    rubric = (run / "frozen/references/rubric.md").read_text(encoding="utf-8")
    preliminary = journal.call("teacher-prepare", "teacher",
        adaptive.prompt("prepare", adaptive_prepare_context(item, coding, run), rubric, catalog),
        adaptive.PRELIMINARY, lambda value: adaptive.validate_preliminary(value, coding["public"], catalog),
        attempts_override=adaptive_attempt_limit(config, 0, 4), reserve_calls=4)
    preparation_calls = adaptive_phase_calls(run, "teacher-prepare")
    rounds, ledger, assistance = [], {}, []
    interruption = None
    for index in range(config["max_rounds"]):
        used_s = supervised_role_calls(run, "student", index)
        used_t = supervised_role_calls(run, "teacher", index)
        if not adaptive_can_start(config, preparation_calls, used_s, used_t):
            break
        number = index + 1
        view = adaptive_student_context(item, rounds, ledger, assistance, coding, config, number, run)
        phase = f"student-{number:02d}"
        try:
            student = journal.call(phase, "student", adaptive.prompt("student", view, rubric, catalog),
                adaptive.ATTEMPT, lambda value: adaptive.validate_attempt(value, ledger, assistance, number),
                settings_override=student_settings(config, index), reserve_calls=3,
                attempts_override=adaptive_attempt_limit(config, preparation_calls + used_s + used_t, 3, used_s))
            freeze_value(run / "snapshots" / f"student-{number:02d}.json", student)
            used_s = supervised_role_calls(run, "student", number)
            can_continue = adaptive_can_start(config, preparation_calls, used_s, used_t + 1)
            context = adaptive_teacher_context(item, view, student, ledger, rounds, can_continue, config, assistance)
            phase = f"teacher-step-{number:02d}"
            teacher = journal.call(phase, "teacher", adaptive.prompt("teacher", context, rubric, catalog),
                adaptive.REVIEW, lambda value: adaptive.transition(student, value, ledger, assistance, rounds,
                    number, can_continue, config["max_hints"]), reserve_calls=2,
                attempts_override=adaptive_attempt_limit(config, preparation_calls + used_s + used_t, 2, used_t))
        except ExhaustedAttempts:
            if not rounds:
                raise
            interruption = adaptive_interruption(number, phase)
            break
        can_continue = adaptive_can_start(config, preparation_calls, used_s, supervised_role_calls(run, "teacher", number))
        ledger, released, verification, effective, progress = adaptive.transition(
            student, teacher, ledger, assistance, rounds, number, can_continue, config["max_hints"])
        step = adaptive_snapshot(number, student, teacher, effective, ledger, released, verification, progress, rounds)
        freeze_value(run / "snapshots" / f"checked-{number:02d}.json", step)
        rounds.append(step)
        assistance += released
        save(run / "state.json", {"rounds": rounds, "ledger": ledger, "assistance": assistance})
        if progress["action"] in ("stop", "verified") or not can_continue:
            break
    if not rounds:
        raise ValueError("No Student step received its mandatory Teacher check")
    freeze_value(run / "student-frozen.json", {"steps": rounds, "sha256": digest(rounds)})
    used = preparation_calls + sum(supervised_role_calls(run, role, config["max_rounds"]) for role in ("student", "teacher"))
    discussion_context = adaptive_discussion_context(item, preliminary, rounds, ledger, assistance, coding, catalog, interruption)
    discussion = journal.call("student-rating-discussion", "student",
        adaptive.prompt("discussion", discussion_context, rubric, catalog), adaptive.DISCUSSION,
        attempts_override=adaptive_attempt_limit(config, used, 1), reserve_calls=1)
    used += adaptive_phase_calls(run, "student-rating-discussion")
    final_context = adaptive_final_context(item, preliminary, rounds, ledger, assistance, coding, catalog, discussion, run, interruption)
    final = journal.call("teacher-final-rating", "teacher",
        adaptive.prompt("final", final_context, rubric, catalog), adaptive.FINAL_RATING,
        lambda value: adaptive.validate_final_rating(value, preliminary, ledger, coding["public"], catalog),
        attempts_override=adaptive_attempt_limit(config, used, 0))
    result = adaptive_case_result(item, config, rounds, ledger, assistance, coding, catalog, preliminary, discussion, final,
                                  adaptive_statistics(run, manifest, rounds), interruption)
    return publish_rating(run, result)


def publish_rating(run, result):
    sessions = set()
    for path in run.glob("calls/*/attempt-*/record.json"):
        record = read_json(path)
        if record["status"] == "valid":
            ids = record.get("thread_ids", [])
            if len(ids) != 1 or not ids[0] or ids[0] in sessions:
                raise ValueError("Missing or reused model context")
            sessions.add(ids[0])
    if (run / "result.json").exists():
        old = read_json(run / "result.json")
        if any(old[key] != result[key] for key in result if key != "statistics"):
            raise ValueError("Completed adaptive result was modified")
        result = old
    else:
        save(run / "result.json", result)
    if result["status"] == "complete":
        freeze_value(run / "prediction.json", {"id": result["id"], "scale": SCALE_ID,
            **{key: result["assessment"][key] for key in ("level", "label", "reason")}})
    elif (run / "prediction.json").exists():
        raise ValueError("Unreviewed rating exported as a final prediction")
    display = result["assessment"]
    if display:
        (run / "difficulty.svg").write_text(level_svg(display["level"]), encoding="utf-8")
    (run / "report.md").write_text(render_adaptive_report(result), encoding="utf-8")
    save(run / "status.json", {"status": result["status"], "statistics": result["statistics"]})
    return result


def render_adaptive_report(result):
    grade, final, stats = result["assessment"], result["teacher_final"], result["statistics"]
    lines = ["# CPscore 难度报告", "", result["id"], ""]
    check = result["rating_check"]
    final_corrections = check.get("corrections", {})
    preliminary_corrections = check.get("preliminary_corrections", {})
    if grade:
        subject = "自动校正后的最终评级" if "level" in final_corrections else "Teacher 最终评级"
        lines += [f"![{grade['label']}](difficulty.svg)", "",
                  f"{subject}为 {grade['level']} · {grade['label']}。", "", grade["reason"], "",
                  "| 维度 | 七级判断 | 依据 |", "| --- | ---: | --- |"]
        for row in grade["profile"]:
            explanation = row["explanation"].replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {row['dimension']} | {row['score']} | {explanation} |")
        lines += ["", "分项采用 1～7 级，0 表示证据不足。"]
    else:
        lines += ["待复核。" + " ".join(result["rating_check"]["issues"])]
    resolved = check.get("knowledge")
    if resolved:
        lines += ["", "### 必要知识", ""]
        for entry in resolved["entries"]:
            lines.append(f"- {entry['name']}（K{entry['cp_k']}，`{entry['id']}`）。{entry['reason']}")
        if not resolved["entries"] and not resolved["unmapped"]:
            lines.append("仅需基本操作，K 取 1。")
    reference = check.get("reference_range")
    if reference:
        low, high = reference
        display = f"{low:g}" if low == high else f"{low:g}–{high:g}"
        lines += ["", f"组合表参考档为 {display}。"]
        if grade and not low <= grade["level"] <= high:
            lines += ["", final["rating"]["reference_override_reason"]]
    for stage, corrections in (("初评", preliminary_corrections), ("终评", final_corrections)):
        if "K" in corrections:
            change = corrections["K"]
            lines += ["", f"{stage} K 已从 {change['original']} 校正为 {change['corrected']}。"]
        if "reference_range" in corrections:
            lines += ["", f"{stage}填写的组合参考档已按评分表校正。"]
        if "level" in corrections:
            correction = corrections["level"]
            lines += ["", f"{stage}综合评级已从 {correction['original']:g} 校正为 {correction['corrected']:g}。"]
    standard = result["config"]["mode"] == "standard"
    if standard:
        lines += ["", "## Teacher 盲读与题解对照", "", final["blind_comparison"], ""]
    else:
        lines += ["", "## Teacher 最终评议", "", final["student_summary"], "", final["detour_assessment"], "",
                  final["discussion_summary"], ""]
        if not preliminary_corrections and not final_corrections:
            lines += [final["adjustment_reason"], ""]
    lines += ["### 满分路线", ""]
    for row in final["route_steps"]:
        step = row["step"].rstrip("。.")
        lines.append(f"- **{step}**。{row['difficulty']} {row.get('student_evidence', '')}".rstrip())
    lines += ["", "## 运行条件与限制", ""]
    if standard:
        lines += [f"Teacher 两阶段独评，调用 {stats['teacher_calls']} 次，未运行 Student。"
                  f"评分依据可信度为 {result['rating_confidence']}。"]
        settings = result["config"]["teacher"]
    else:
        lines += [f"候选验证为 {result['solution_verdict']}，评分依据可信度为 {result['rating_confidence']}。",
                  f"探索 {stats['rounds']} 轮，Student 调用 {stats['student_calls']} 次，Teacher 调用 {stats['teacher_calls']} 次，"
                  f"Hint {stats['hints']} 条，纠错及候选反馈 {stats['corrections']} 条。"]
        settings = result["config"]
    lines += ["模型配置为 " + json.dumps(settings, ensure_ascii=False) + "。",
              "CLI 用量为 " + json.dumps(stats["usage"], ensure_ascii=False) + "。", ""]
    if result.get("exploration_interruption"):
        interruption = result["exploration_interruption"]
        phase = "Student 作答" if interruption["role"] == "student" else "Teacher 核查"
        lines += [f"第 {interruption['round']} 轮{phase}未得到有效响应，终评使用此前已核查的作答。", ""]
    if grade:
        lines.extend("- " + uncertainty for uncertainty in grade["uncertainties"])
    return "\n".join(lines) + "\n"


def audit_adaptive_case(run):
    result, manifest = read_json(run / "result.json"), read_json(run / "manifest.json")
    item = validate_item(read_json(run / "item.json"))
    config = validate_config(deepcopy(manifest["config"]))
    if (result["version"] != COLOR_VERSION or manifest["version"] != COLOR_VERSION
            or result["scale"] != SCALE_ID or result["dialogue_policy_revision"] != adaptive.REVISION
            or manifest["dialogue_policy_revision"] != adaptive.REVISION
            or result["config"] != config or digest(item) != manifest["item_sha256"]):
        raise ValueError("Adaptive identity or frozen configuration mismatch")
    for name, expected in manifest["source_sha256"].items():
        if digest((run / "frozen" / name).read_bytes()) != expected:
            raise ValueError("Frozen adaptive source changed")
    catalog = read_json(run / "frozen/knowledge.json")
    if digest(catalog) != manifest.get("knowledge_sha256"):
        raise ValueError("Frozen knowledge catalog was modified")
    coding = coding_metrics(item)
    if read_json(run / "coding-metrics.json") != coding or result["coding_metrics"] != coding:
        raise ValueError("Standard implementation metrics changed")
    rubric = (run / "frozen/references/rubric.md").read_text(encoding="utf-8")
    records, sessions, phases = [], [], set()

    def expect(phase, role, value, task, context, schema, settings, max_attempts):
        phases.add(phase)
        directory = run / "calls" / phase
        request = {"role": role, **settings, "prompt": adaptive.prompt(task, context, rubric, catalog), "schema": schema}
        if read_json(directory / "request.json") != request:
            raise ValueError("Adaptive role, context or budget changed")
        accepted = 0
        attempts = sorted(directory.glob("attempt-*/record.json"),
                          key=lambda path: int(path.parent.name[len("attempt-"):]))
        if not attempts or len(attempts) > max_attempts:
            raise ValueError("Attempt budget changed")
        for number, path in enumerate(attempts, 1):
            record = read_json(path)
            records.append(record)
            if (record["request_sha256"] != digest(request) or record["role"] != role
                    or record["phase"] != phase or record["attempt"] != number
                    or record["status"] not in ("valid", "failed") or accepted):
                raise ValueError("Adaptive journal changed")
            if record["status"] == "valid":
                raw = validate(read_json(path.parent / "accepted.json"), schema)
                if raw != value or digest(raw) != record["response_sha256"]:
                    raise ValueError("First valid model output changed")
                if record.get("usage", {}).get("output_tokens", 0) > request["max_output_tokens"]:
                    raise ValueError("Accepted response exceeded token budget")
                if len(record.get("thread_ids", [])) != 1:
                    raise ValueError("Fresh context identity missing")
                if (path.parent / "transport.json").exists():
                    transport = read_json(path.parent / "transport.json")
                    if (transport.get("tool_types") or not transport.get("turn_completed")
                            or transport.get("thread_ids") != record["thread_ids"]):
                        raise ValueError("Isolated transport violated")
                sessions.extend(record["thread_ids"])
                accepted += 1
        if value is None:
            if accepted or len(attempts) != max_attempts or any(
                    read_json(path)["status"] != "failed" for path in attempts):
                raise ValueError("Interrupted phase must contain exhausted failed attempts")
        elif accepted != 1:
            raise ValueError("Expected one accepted response per phase")

    stats = result["statistics"]
    if config["mode"] == "standard":
        blind = read_json(run / "teacher-blind.json")
        expect("teacher-blind", "teacher", blind, "blind", student_material(item), adaptive.BLIND,
               config["teacher"], adaptive_attempt_limit(config, 0, 1))
        final = result["teacher_final"]
        expect("teacher-final-rating", "teacher", final, "standard", standard_context(item, coding, run, blind),
               adaptive.STANDARD_FINAL, config["teacher"], adaptive_attempt_limit(config, len(records), 0))
        expected = standard_case_result(item, config, coding, catalog, blind, final, stats)
    else:
        expected = replay_deep(run, item, config, coding, catalog, result, expect, records)
    rounds = expected["rounds"]
    for previous, current in zip(records, records[1:]):
        if previous.get("finished_unix", previous["started_unix"]) > current["started_unix"]:
            raise ValueError("Review phases must be sequential")
    if set(path.name for path in (run / "calls").iterdir()) != phases or len(set(sessions)) != len(sessions):
        raise ValueError("Unexpected calls or reused model contexts")
    if len(records) > adaptive.total_call_limit(config):
        raise ValueError("Total call budget exceeded")
    if result != expected:
        raise ValueError("Final provisional score or state changed")
    if any(stats[key] != value for key, value in usage_summary(run).items()):
        raise ValueError("Actual usage changed")
    measured = adaptive_statistics(run, manifest, rounds)
    # Wall time is frozen at completion, so rebuild its deterministic performance view.
    measured["wall_seconds"] = stats["wall_seconds"]
    measured["performance"] = performance_summary(run, manifest["created_unix"], manifest["created_unix"] + stats["wall_seconds"])
    if measured != stats:
        raise ValueError("Adaptive timing or counters changed")
    if result["status"] == "complete":
        if read_json(run / "prediction.json") != {"id": item["id"], "scale": SCALE_ID,
                **{key: result["assessment"][key] for key in ("level", "label", "reason")}}:
            raise ValueError("Prediction changed")
    elif (run / "prediction.json").exists():
        raise ValueError("Invalid rating exported")
    if (run / "report.md").read_text(encoding="utf-8") != render_adaptive_report(result):
        raise ValueError("User report differs from the frozen rating")
    if read_json(run / "status.json") != {"status": result["status"], "statistics": stats}:
        raise ValueError("Reported status differs from the frozen rating")
    grade = result["assessment"]
    svg = run / "difficulty.svg"
    expected_svg = level_svg(grade["level"]) if grade else None
    actual_svg = svg.read_text(encoding="utf-8") if svg.exists() else None
    if actual_svg != expected_svg:
        raise ValueError("Difficulty graphic differs from the frozen rating")
    return {"id": item["id"], "version": COLOR_VERSION, "dialogue_policy_revision": adaptive.REVISION,
        "mode": config["mode"], "status": "pass", "rounds": len(rounds), "model_calls": len(records), "session_ids": sessions,
        "early_exit": stats["early_exit"], "solution_verdict": result["solution_verdict"]}


def replay_deep(run, item, config, coding, catalog, result, expect, records):
    preliminary = adaptive.validate_preliminary(result["teacher_preliminary"], coding["public"], catalog)
    expect("teacher-prepare", "teacher", preliminary, "prepare", adaptive_prepare_context(item, coding, run),
           adaptive.PRELIMINARY, config["teacher"], adaptive_attempt_limit(config, 0, 4))
    preparation_calls = len(records)
    rounds, ledger, assistance = [], {}, []

    def exploration_counts():
        student_calls = sum(record["role"] == "student" for record in records)
        return student_calls, len(records) - preparation_calls - student_calls

    def replay_student(number, student):
        used_s, used_t = exploration_counts()
        if not adaptive_can_start(config, preparation_calls, used_s, used_t):
            raise ValueError("Exploration exceeded its budget")
        view = adaptive_student_context(item, rounds, ledger, assistance, coding, config, number, run)
        expect(f"student-{number:02d}", "student", student, "student", view, adaptive.ATTEMPT,
               student_settings(config, number - 1), adaptive_attempt_limit(config, len(records), 3, used_s))
        if student is not None and read_json(run / "snapshots" / f"student-{number:02d}.json") != student:
            raise ValueError("Pre-review Student snapshot changed")
        return view

    def replay_teacher(number, student, teacher, view):
        used_s, used_t = exploration_counts()
        can_continue = adaptive_can_start(config, preparation_calls, used_s, used_t + 1)
        context = adaptive_teacher_context(item, view, student, ledger, rounds, can_continue, config, assistance)
        expect(f"teacher-step-{number:02d}", "teacher", teacher, "teacher", context, adaptive.REVIEW, config["teacher"],
               adaptive_attempt_limit(config, len(records), 2, used_t))

    if not result["rounds"]:
        raise ValueError("Missing checked exploration")
    for number, step in enumerate(result["rounds"], 1):
        if step["number"] != number:
            raise ValueError("Exploration round numbering changed")
        student = adaptive.validate_attempt(step["student"], ledger, assistance, number)
        view = replay_student(number, student)
        replay_teacher(number, student, step["teacher"], view)
        can_continue = adaptive_can_start(config, preparation_calls, *exploration_counts())
        ledger, released, verification, effective, progress = adaptive.transition(
            student, step["teacher"], ledger, assistance, rounds, number, can_continue, config["max_hints"])
        expected = adaptive_snapshot(number, student, step["teacher"], effective, ledger, released, verification, progress, rounds)
        if step != expected or read_json(run / "snapshots" / f"checked-{number:02d}.json") != step:
            raise ValueError("Progress, verification, feedback or snapshot chain changed")
        rounds.append(step)
        assistance += released
        terminal = progress["action"] in ("stop", "verified") or not can_continue
        if terminal and number != len(result["rounds"]):
            raise ValueError("Calls continued after terminal action")
    if (read_json(run / "state.json") != {"rounds": rounds, "ledger": ledger, "assistance": assistance}
            or read_json(run / "student-frozen.json") != {"steps": rounds, "sha256": digest(rounds)}):
        raise ValueError("Frozen adaptive trajectory changed")
    interruption = result["exploration_interruption"]
    if interruption:
        number = len(rounds) + 1
        phase = interruption["phase"]
        if (terminal or phase not in (f"student-{number:02d}", f"teacher-step-{number:02d}")
                or interruption != adaptive_interruption(number, phase)):
            raise ValueError("Unexpected exploration interruption")
        if interruption["role"] == "student":
            replay_student(number, None)
        else:
            student = adaptive.validate_attempt(read_json(run / "snapshots" / f"student-{number:02d}.json"),
                                                ledger, assistance, number)
            view = replay_student(number, student)
            replay_teacher(number, student, None, view)
    elif not terminal:
        raise ValueError("Exploration stopped without a terminal action or logged interruption")
    discussion = result["rating_discussion"]
    expect("student-rating-discussion", "student", discussion, "discussion",
           adaptive_discussion_context(item, preliminary, rounds, ledger, assistance, coding, catalog, interruption),
           adaptive.DISCUSSION, config["student"], adaptive_attempt_limit(config, len(records), 1))
    final = adaptive.validate_final_rating(result["teacher_final"], preliminary, ledger, coding["public"], catalog)
    expect("teacher-final-rating", "teacher", final, "final",
           adaptive_final_context(item, preliminary, rounds, ledger, assistance, coding, catalog, discussion, run, interruption),
           adaptive.FINAL_RATING, config["teacher"], adaptive_attempt_limit(config, len(records), 0))
    return adaptive_case_result(item, config, rounds, ledger, assistance, coding, catalog, preliminary, discussion, final,
                                result["statistics"], interruption)


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument("--input", type=Path, required=True, help="One label-free problem JSON")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--mode", choices=MODES, help="Override config mode (default: standard)")
    parser.add_argument("--cli", default="codex")
    args = parser.parse_args()
    try:
        with cli_backend(args.cli) as backend:
            result = run_case(read_json(args.input), args.out, cli_config(args), backend)
        print(json.dumps({"id": result["id"], "mode": result["config"]["mode"], "level": result["assessment"]["level"] if result["assessment"] else None,
                          "statistics": result["statistics"], "report": str(args.out.resolve() / "report.md")},
                         ensure_ascii=False))
        return int(result["status"] != "complete")
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
