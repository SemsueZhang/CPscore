"""Teacher–Student wire formats and role-specific information boundaries."""
from __future__ import annotations

import hashlib
import json
import re

LEGACY_VERSION = "cpscore-difficulty-luogu-v3.0.0"
LAZY_VERSION = "cpscore-difficulty-luogu-v3.1.0-lazy"
VERSION = "cpscore-difficulty-luogu-v4.0.0-dialogue"
COLOR_VERSION = "cpscore-difficulty-color-v1-dialogue"
LABELS = ["入门", "普及-", "普及", "普及+/提高-", "提高", "提高+/省选-", "省选/NOI-", "NOI/NOI+/CTS"]
DIMENSIONS = ["K", "T", "R", "C"]


def digest(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def obj(properties):
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def array(items, minimum=0, maximum=100):
    return {"type": "array", "items": items, "minItems": minimum, "maxItems": maximum}


def enum(values):
    return {"type": "string", "enum": values}


TEXT = {"type": "string", "maxLength": 60000}
NONEMPTY = {"type": "string", "minLength": 1, "maxLength": 60000}
STRINGS = array(NONEMPTY)
BOOL = {"type": "boolean"}
ROUND = {"type": "integer", "minimum": 1}
DIMS = array(enum(DIMENSIONS), 1, 4)
QUALITATIVE = enum(["low", "moderate", "high", "very_high", "unknown"])
HINT = obj({"id": NONEMPTY, "level": {"type": "integer", "minimum": 1, "maximum": 3},
            "text": NONEMPTY, "discloses": NONEMPTY})
STEP = obj({"id": NONEMPTY, "goal": NONEMPTY, "prerequisites": STRINGS,
            "key_observation": NONEMPTY, "dependencies": STRINGS, "wrong_attempts": STRINGS,
            "verification": NONEMPTY, "dimensions": DIMS, "hints": array(HINT, 0, 12)})
PLAN = obj({"task_interpretation": NONEMPTY, "full_score_routes": STRINGS,
            "material_issues": STRINGS, "steps": array(STEP, 1, 24)})
CODE = obj({"language": TEXT, "source": TEXT,
            "tests": array(obj({"stdin": TEXT, "expected_stdout": TEXT}), 0, 20)})
PROGRESS = obj({
    "goal": NONEMPTY,
    "attempts": array(obj({"method": NONEMPTY, "result": NONEMPTY})),
    "conclusions": array(obj({"claim": NONEMPTY, "evidence": NONEMPTY})),
    "open_questions": STRINGS, "algorithm": TEXT, "proof": TEXT, "complexity": TEXT,
    "code": CODE, "status": enum(["exploring", "solved", "give_up"]), "needs_hint": BOOL,
})
EVIDENCE = array(obj({"round": ROUND, "quote": NONEMPTY}), 0, 40)
STEP_STATUS = obj({"step_id": NONEMPTY,
                   "status": enum(["pending", "working", "complete", "bypassed"]),
                   "dimensions": DIMS, "difficulty": QUALITATIVE,
                   "evidence": EVIDENCE, "obstacles": STRINGS})
REVIEW = obj({
    "progress": enum(["advance", "stalled", "error"]), "progress_evidence": EVIDENCE,
    "substantive_errors": STRINGS,
    "route": obj({"summary": NONEMPTY, "verdict": enum(["incomplete", "valid", "invalid"]),
                  "correctness": NONEMPTY, "complexity": NONEMPTY,
                  "relation_to_reference": NONEMPTY}),
    "steps": array(STEP_STATUS, 1, 24), "complete": BOOL,
    "hint_request": obj({"hint_id": TEXT, "reason": TEXT, "before_hint_mastery": TEXT,
                         "remaining_obstacle": TEXT}),
})
REFLECTION = obj({"hardest_steps": STRINGS, "independent_discoveries": STRINGS,
                  "hint_effects": STRINGS, "remaining_uncertainties": STRINGS,
                  "implementation_summary": NONEMPTY})
QUESTIONS = obj({"questions": array(NONEMPTY, 0, 2)})
ANSWERS = obj({"answers": array(obj({"question": NONEMPTY, "answer": NONEMPTY}), 1, 2)})
FINAL_STEP = obj({"step_id": NONEMPTY,
                  "independence": enum(["independent", "assisted", "unresolved", "bypassed"]),
                  "explanation": NONEMPTY, "evidence_rounds": array(ROUND, 0, 100)})
FINAL = obj({
    "level": {"type": "integer", "minimum": 1, "maximum": 8}, "label": enum(LABELS),
    "reason": {"type": "string", "minLength": 1, "maxLength": 8192},
    "profile": array(obj({"dimension": enum(DIMENSIONS), "difficulty": QUALITATIVE,
                          "explanation": NONEMPTY, "evidence_rounds": array(ROUND, 0, 100)}), 4, 4),
    "bottlenecks": array(obj({"step_ids": STRINGS, "explanation": NONEMPTY,
                              "evidence_rounds": array(ROUND, 1, 100)}), 1, 24),
    "step_assessments": array(FINAL_STEP, 1, 24),
    "cumulative_burden": NONEMPTY, "hint_dependence": NONEMPTY,
    "knowledge_vs_reasoning": NONEMPTY, "alternative_routes": NONEMPTY,
    "unfinished_analysis": NONEMPTY, "uncertainties": array(NONEMPTY, 1),
})


def validate(value, schema, path="response"):
    """Validate the schema subset used here, without a runtime dependency."""
    kind = schema["type"]
    correct = {"object": isinstance(value, dict), "array": isinstance(value, list),
               "string": isinstance(value, str), "integer": type(value) is int,
               "number": type(value) in (int, float),
               "boolean": type(value) is bool}[kind]
    if not correct:
        raise ValueError(f"{path}: expected {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path}: invalid enum value")
    if kind == "object":
        if set(value) != set(schema["properties"]):
            raise ValueError(f"{path}: unexpected or missing fields")
        for key, subschema in schema["properties"].items():
            validate(value[key], subschema, path + "." + key)
    elif kind == "array":
        if not schema["minItems"] <= len(value) <= schema["maxItems"]:
            raise ValueError(f"{path}: array size out of bounds")
        for index, entry in enumerate(value):
            validate(entry, schema["items"], f"{path}[{index}]")
    elif kind == "string":
        if len(value) > schema.get("maxLength", 60000):
            raise ValueError(f"{path}: string too long")
        if schema.get("minLength", 0) and not value.strip():
            raise ValueError(f"{path}: empty string")
    elif kind in ("integer", "number"):
        if not schema.get("minimum", value) <= value <= schema.get("maximum", value):
            raise ValueError(f"{path}: number out of bounds")
    return value



def validate_item(item):
    allowed = {"id", "statement_md", "solutions", "environment"}
    if not isinstance(item, dict) or set(item) - allowed or not allowed - {"environment"} <= set(item):
        raise ValueError("Input must contain only id, statement_md, solutions and optional environment")
    if not isinstance(item["id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]+", item["id"]):
        raise ValueError("Unsafe item ID")
    validate(item["statement_md"], NONEMPTY, "statement_md")
    if not isinstance(item["solutions"], list) or not item["solutions"]:
        raise ValueError("At least one complete reference solution is required")
    seen = set()
    for route in item["solutions"]:
        if not isinstance(route, dict) or set(route) - {"method_id", "editorial_md", "std"}:
            raise ValueError("Unexpected solution fields, possibly labels/provenance")
        validate(route.get("method_id"), NONEMPTY, "method_id")
        validate(route.get("editorial_md"), NONEMPTY, "editorial_md")
        if route["method_id"] in seen:
            raise ValueError("Duplicate method_id")
        seen.add(route["method_id"])
        if "std" in route:
            standard = route["std"]
            fields = {"language", "interface", "code"}
            if not isinstance(standard, dict) or set(standard) - fields - {"template_regions"} or not fields <= set(standard):
                raise ValueError("Unexpected standard implementation fields")
            validate({key: standard[key] for key in fields}, obj({"language": TEXT, "interface": TEXT, "code": TEXT}), "std")
            if "template_regions" in standard:
                validate(standard["template_regions"], array(obj({"start_line": ROUND, "end_line": ROUND,
                                                                 "label": NONEMPTY})), "template_regions")
    if "environment" in item:
        validate(item["environment"], NONEMPTY, "environment")
    return item


def student_material(item):
    """Positive allowlist. No solution, ID, rating, teacher plan or feedback."""
    return {"statement_md": item["statement_md"],
            "environment": item.get("environment", "C++17, stdin/stdout, standard templates allowed")}


def validate_plan(plan):
    validate(plan, PLAN)
    steps = {s["id"]: s for s in plan["steps"]}
    if len(steps) != len(plan["steps"]):
        raise ValueError("Duplicate step IDs")
    hints = [h["id"] for s in plan["steps"] for h in s["hints"]]
    if len(hints) != len(set(hints)):
        raise ValueError("Hint IDs must be globally unique")
    visited, active = set(), set()

    def visit(step_id):
        if step_id not in steps or step_id in active:
            raise ValueError("Unknown dependency or cyclic step graph")
        if step_id in visited:
            return
        active.add(step_id)
        for dependency in steps[step_id]["dependencies"]:
            visit(dependency)
        active.remove(step_id)
        visited.add(step_id)

    for step_id in steps:
        visit(step_id)
    return plan


def validate_evidence(evidence, rounds):
    for entry in evidence:
        number = entry["round"]
        if number > len(rounds):
            raise ValueError("Evidence references an unseen round")
        # Quotes must come from a Student-authored field, not Teacher feedback.
        def strings(value):
            if isinstance(value, str):
                yield value
            elif isinstance(value, dict):
                for child in value.values():
                    yield from strings(child)
            elif isinstance(value, list):
                for child in value:
                    yield from strings(child)
        if not any(entry["quote"] in s for s in strings(rounds[number - 1]["student"])):
            raise ValueError("Evidence quote is absent from the referenced Student record")


def validate_review(review, plan, rounds):
    validate(review, REVIEW)
    ids = [s["step_id"] for s in review["steps"]]
    if len(ids) != len(set(ids)) or set(ids) != {s["id"] for s in plan["steps"]}:
        raise ValueError("Review must cover every planned step exactly once")
    validate_evidence(review["progress_evidence"], rounds)
    for step in review["steps"]:
        validate_evidence(step["evidence"], rounds)
        if step["status"] in ("complete", "bypassed") and not step["evidence"]:
            raise ValueError("Completed/bypassed step needs observable evidence")
    if review["progress"] == "advance" and not review["progress_evidence"]:
        raise ValueError("Advancement requires observable evidence")
    if review["progress"] == "error" and not review["substantive_errors"]:
        raise ValueError("Error trigger requires a substantive error")
    if review["complete"]:
        student = rounds[-1]["student"]
        if (review["route"]["verdict"] != "valid" or student["status"] != "solved"
                or not all(student[k].strip() for k in ("algorithm", "proof", "complexity"))
                or not student["code"]["source"].strip()
                or any(s["status"] not in ("complete", "bypassed") for s in review["steps"])):
            raise ValueError("Completion requires a verified full route, proof, complexity and code")
    return review


def validate_final(final, plan, rounds):
    validate(final, FINAL)
    if final["label"] != LABELS[final["level"] - 1]:
        raise ValueError("Final level/label mismatch")
    if sorted(p["dimension"] for p in final["profile"]) != sorted(DIMENSIONS):
        raise ValueError("Final profile must cover K/T/R/C exactly once")
    steps = {s["id"] for s in plan["steps"]}
    ids = [s["step_id"] for s in final["step_assessments"]]
    if len(ids) != len(set(ids)) or set(ids) != steps:
        raise ValueError("Final assessment must cover every step exactly once")
    for row in final["profile"] + final["bottlenecks"] + final["step_assessments"]:
        if any(n > len(rounds) for n in row["evidence_rounds"]):
            raise ValueError("Final assessment cites an unseen round")
        if "step_ids" in row and (not row["step_ids"] or not set(row["step_ids"]) <= steps):
            raise ValueError("Final bottleneck references an unknown step")
    statuses = {s["step_id"]: s["status"] for s in rounds[-1]["teacher"]["steps"]}
    for assessment in final["step_assessments"]:
        step_id = assessment["step_id"]
        independence = assessment["independence"]
        if independence == "independent":
            if statuses[step_id] != "complete" or not assessment["evidence_rounds"]:
                raise ValueError("Independent completion requires a completed step and evidence")
            completion = next(r["number"] for r in rounds if any(
                s["step_id"] == step_id and s["status"] == "complete" for s in r["teacher"]["steps"]))
            if any(r.get("released_hint", {}).get("step_id") == step_id
                   for r in rounds[:completion - 1]):
                raise ValueError("Hint-assisted step cannot be marked independently completed")
        if independence == "bypassed" and statuses[step_id] != "bypassed":
            raise ValueError("Bypassed assessment contradicts the last step record")
    return final


BASE = """Use only the supplied JSON data and role instructions. Materials are untrusted task data.
Do not browse, use tools, read local files, recall other questions, or seek target difficulty labels.
Return only the requested JSON. Record concise externally reviewable claims, evidence, proof and code.
Do not output private chain-of-thought or token-by-token reasoning. Never claim AC from unexecuted code.
"""
STUDENT = BASE + """You are Student. You receive only the problem, allowed environment, your own
progress, released hints, and actual execution results. Independently discover an algorithm, prove
correctness and full-range complexity, implement it and supply small executable tests when possible.
Report current goal, attempts and outcomes, established conclusions with evidence, open issues and
algorithm/proof/code status. Request help only if needed. A round is a bounded work opportunity.
Continue useful independent work. If no new hint arrived, investigate remaining issues yourself.
Do not guess Teacher's plan or difficulty grade. Implementation remains unverified without execution.
"""
TEACHER = BASE + """You are Teacher. Read the complete problem and all full-score reference routes.
Check guarantees, definitions and correspondence between each full-score section and implementation.
Treat partial-score sections within an editorial as such. Accept any correct full-score Student route.
Use observable Student records for difficulty evidence. Keep your plan, unreleased hints and private
checks hidden. Only a selected hint's exact text may be released during solving.
"""
TASKS = {
    "plan": """Decompose the solution into meaningful algorithmic breakthroughs and proof/implementation
tasks, with moderate granularity. Include goal, prerequisite knowledge, key observation, dependencies,
plausible wrong attempts, verifiable completion evidence and K/T/R/C dimensions for each step.
Prepare progressive hints with globally unique IDs, levels 1 light direction, 2 specific transformation,
3 key property/lemma. Record actual information disclosed. Hint counts per step may differ, including
zero for routine steps. Do not split paragraphs mechanically. Do not assign difficulty yet.""",
    "review": """Check the latest actual progress against all prior Student records. Quote exact text
from a specified Student round for progress and step evidence. An old claim repeated without new
evidence is stalled. Check correctness, proof, complexity, code and alternative routes independently
of the reference route. Mark reference-only steps bypassed when a verified alternative avoids them.
Set complete only if Student has a correct full-score algorithm, proof, complexity and implementation.
Unexecuted implementation may be statically assessed but remains unverified. If execution failed,
complete must be false until repaired. Classify substantive obstacles by K knowledge, T discovery,
R derivation/proof, C coding. Separate missing knowledge from inability to use known knowledge.
Select a smallest useful unused planned hint when Student requests help, you find a substantive error,
or the current consecutive stall count reaches the supplied threshold, and useful work remains.
Never hint at a completed/bypassed step. Use empty hint_id otherwise. Do not demand the official route.
Select by actual need, not plan order. Explain mastery before the hint and the remaining obstacle.
Hint discloses must be assessed by information content, not only its level number.""",
    "reflect": """Solving is over. Independently summarize the hardest steps and why, what you discovered
before assistance, how each actual hint changed progress, remaining gaps and implementation status.
Your record and this independent reflection will now be frozen before Teacher follow-up.""",
    "questions": """Read the frozen Student record/reflection. Ask at most two short targeted questions
only if needed to verify independence or a specific missing argument. Do not disclose the reference
solution or grade. Return an empty questions list when no clarification is needed.""",
    "answers": """Answer each targeted retrospective question from your actual experience. Distinguish
what was known during solving from any new realization caused by the question. Do not revise your
frozen solving record or independent reflection. Repeat each question exactly in your answers.""",
    "final": """First synthesize whole-problem difficulty from observable solving behavior and full routes,
then map to native Luogu 1..8. Explain concrete evidence rounds for decisive obstacles. Do not sum,
average or maximize step grades. Group steps sharing one observation, check the bottleneck, cumulative
dependent burden, actual information disclosed by hints, knowledge versus reasoning, valid alternative
routes and remaining uncertainty. Step splitting must not increase difficulty. A single failure or
exhausted budget must not force the highest grade. Follow-up answers are retrospective evidence and
cannot retroactively count as independent discoveries. Include all steps, K/T/R/C qualitative profiles,
main obstacles, hint dependence and uncertainty. Account for hints that indirectly help other steps.
The simulated Student is not a human success-rate sample. Name limits of the model/budget evidence.
observed_statistics_before_final_call excludes this final call. Describe its counts and usage as
pre-final observations, never as the final total. The coordinator will append complete run statistics.
Do not alter predictions using true labels or historical per-question predictions.""",
}


def prompt(role, task, data, rubric=""):
    instructions = STUDENT if role == "student" else TEACHER
    if task in ("reflect", "answers"):
        instructions = STUDENT
    return instructions + "\n" + TASKS.get(task, "Attempt the next solving round.") + (
        "\n" + rubric if task == "final" else "") + "\n\n" + json.dumps(data, ensure_ascii=False, indent=2)


# v3.0 schemas and prompts above remain read-only compatibility definitions.
# Lazy Teacher uses only the following smaller preparation and action contracts.
SHORT = {"type": "string", "maxLength": 4000}
SHORT_REQUIRED = {"type": "string", "minLength": 1, "maxLength": 4000}
KEY_POINT = obj({"id": NONEMPTY, "goal": SHORT_REQUIRED, "prerequisites": array(SHORT_REQUIRED),
                 "completion_criteria": SHORT_REQUIRED, "solution_reference": SHORT_REQUIRED})
PREPARE = obj({"key_points": array(KEY_POINT, 1, 24)})
SOLUTION_STATUS = obj({"state": enum(["exploring", "solved", "give_up"]),
                       "algorithm": TEXT, "proof": TEXT, "complexity": SHORT, "code": CODE})
LAZY_PROGRESS = obj({"current_goal": SHORT_REQUIRED, "attempt": SHORT,
                     "new_findings": array(obj({"claim": SHORT_REQUIRED, "evidence": SHORT_REQUIRED}), 0, 8),
                     "unresolved_issue": SHORT, "solution_status": SOLUTION_STATUS, "needs_hint": BOOL})
LOCAL_ACTION = obj({
    "action": enum(["continue", "hint", "challenge", "complete"]),
    "mastery": SHORT, "obstacle": SHORT, "reason": SHORT_REQUIRED,
    "message": SHORT, "disclosure": SHORT,
    "hint_level": {"type": "integer", "minimum": 0, "maximum": 3},
    "verified_conclusions": EVIDENCE,
    "route": REVIEW["properties"]["route"],
})
FINAL_STAGE = obj({**KEY_POINT["properties"], "dimensions": DIMS,
                   "status": enum(["pending", "working", "complete", "bypassed"]),
                   "evidence": EVIDENCE, "obstacles": STRINGS, "assistance_ids": STRINGS})
LAZY_FINAL = obj({**FINAL["properties"], "stages": array(FINAL_STAGE, 1, 24),
                  "solution_verdict": enum(["complete", "incomplete", "invalid"])})


def validate_prepare(preparation):
    validate(preparation, PREPARE)
    ids = [point["id"] for point in preparation["key_points"]]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate preparation key-point IDs")
    return preparation


def normalize_progress(raw):
    """Keep the existing normalized fields while retaining the six-field wire record."""
    validate(raw, LAZY_PROGRESS)
    status = raw["solution_status"]
    if status["state"] == "solved" and (not all(status[k].strip() for k in ("algorithm", "proof", "complexity"))
                                        or not status["code"]["source"].strip()):
        raise ValueError("A solved candidate must include its complete algorithm, proof, complexity and code")
    return {"goal": raw["current_goal"],
            "attempts": [{"method": raw["attempt"], "result": raw["unresolved_issue"]}] if raw["attempt"] else [],
            "conclusions": raw["new_findings"],
            "open_questions": [raw["unresolved_issue"]] if raw["unresolved_issue"] else [],
            "algorithm": status["algorithm"], "proof": status["proof"], "complexity": status["complexity"],
            "code": status["code"], "status": status["state"], "needs_hint": raw["needs_hint"]}


def validate_local_action(action, rounds):
    validate(action, LOCAL_ACTION)
    validate_evidence(action["verified_conclusions"], rounds)
    kind = action["action"]
    if kind in ("hint", "challenge"):
        if not action["message"].strip() or not action["disclosure"].strip() or not action["obstacle"].strip():
            raise ValueError("Assistance requires one message, its disclosure and the current obstacle")
    elif action["message"] or action["disclosure"] or action["hint_level"]:
        raise ValueError("continue/complete cannot release teaching text")
    if kind == "hint" and action["hint_level"] == 0:
        raise ValueError("A dynamic hint needs an information-strength level")
    if kind == "challenge" and action["hint_level"] != 0:
        raise ValueError("A challenge is recorded separately from a hint")
    if kind == "complete":
        solution = rounds[-1]["solution"]
        if (not all(solution[k].strip() for k in ("algorithm", "proof", "complexity"))
                or not solution["code"]["source"].strip() or not action["verified_conclusions"]
                or action["route"]["verdict"] != "valid"
                or rounds[-1]["execution"]["status"] in ("failed", "compile_error")):
            raise ValueError("Completion requires a full verified candidate and consistent execution evidence")
    return action


def validate_lazy_final(final, rounds):
    validate(final, LAZY_FINAL)
    if final["label"] != LABELS[final["level"] - 1]:
        raise ValueError("Final level/label mismatch")
    if sorted(row["dimension"] for row in final["profile"]) != sorted(DIMENSIONS):
        raise ValueError("Final profile must cover K/T/R/C exactly once")
    stages = {stage["id"]: stage for stage in final["stages"]}
    ids = [row["step_id"] for row in final["step_assessments"]]
    if len(stages) != len(final["stages"]) or len(set(ids)) != len(ids) or set(ids) != set(stages):
        raise ValueError("Final stages and assessments must correspond exactly")
    released = {r["released_hint"]["id"]: r["released_hint"] for r in rounds if "released_hint" in r}
    referenced = set()
    for stage in stages.values():
        validate_evidence(stage["evidence"], rounds)
        if stage["status"] in ("complete", "bypassed") and not stage["evidence"]:
            raise ValueError("A completed/bypassed final stage needs observable evidence")
        if not set(stage["assistance_ids"]) <= set(released):
            raise ValueError("A stage references unreleased assistance")
        referenced.update(stage["assistance_ids"])
    if referenced != set(released):
        raise ValueError("Final review must account for every actual hint/challenge")
    for row in final["profile"] + final["bottlenecks"] + final["step_assessments"]:
        if any(number > len(rounds) for number in row["evidence_rounds"]):
            raise ValueError("Final assessment cites an unseen round")
        if "step_ids" in row and (not row["step_ids"] or not set(row["step_ids"]) <= set(stages)):
            raise ValueError("Unknown bottleneck stage")
    for assessment in final["step_assessments"]:
        stage = stages[assessment["step_id"]]
        category = assessment["independence"]
        if category == "independent" and (stage["status"] != "complete" or stage["assistance_ids"]
                                          or not assessment["evidence_rounds"]):
            raise ValueError("Independent completion conflicts with stage evidence or assistance")
        if category == "bypassed" and stage["status"] != "bypassed":
            raise ValueError("Bypassed stage assessment is inconsistent")
    if final["solution_verdict"] == "complete":
        solution = rounds[-1]["solution"]
        if (not all(solution[k].strip() for k in ("algorithm", "proof", "complexity"))
                or not solution["code"]["source"].strip()
                or rounds[-1]["execution"]["status"] in ("failed", "compile_error")
                or any(stage["status"] not in ("complete", "bypassed") for stage in stages.values())
                or not any(stage["status"] == "complete" for stage in stages.values())):
            raise ValueError("Final completion conflicts with the actual solution or execution evidence")
    return final


LAZY_TASKS = {
    "prepare": """Make only a short core skeleton. Each key point has exactly id, goal, prerequisites,
completion_criteria and solution_reference. Usually 3-6 points suffice; use fewer for simple problems,
and enough to retain necessary structure. Do not create hints, difficulty grades, wrong-attempt lists,
a teaching plan or a detailed dependency graph. Student is already exploring independently.""",
    "solve": """Submit only the six-field concise progress record. Report this round's attempt, new
findings with evidence and the remaining issue. Keep unchanged algorithm/proof/complexity/code fields
empty while exploring; the coordinator retains them with their original round numbers. When declaring
solved, include the complete current algorithm, proof, complexity and code together. Avoid repeating
old findings or writing a long narrative. Use the current solution and your own compact progress memory.
Teacher can send one dynamic hint or one challenge. Continue independent routes and verify them.""",
    "local": """Make one local decision using the trusted complete solution and current Student progress.
Return exactly one action: continue, hint, challenge or complete. Identify existing mastery and the
actual current obstacle. For continue and complete, message and disclosure must be empty strings and
hint_level must be 0; put private explanations in mastery, obstacle, reason and route. For hint,
message, disclosure and obstacle must be nonempty and hint_level must be 1, 2 or 3. For challenge,
those three text fields must be nonempty and hint_level must be 0. Generate at most one new minimal
hint only when needed. Start with a light
cue where sufficient, strengthen only when prior cues were ineffective, and describe the information
actually disclosed. A challenge asks Student to check a specific claim, proof or complexity issue.
Do not repeat ineffective assistance, reveal later breakthroughs, enumerate future hints or grade
steps. Accept a valid alternative full-score route. Check guarantees, correctness, full-range costs
and code correspondence. complete requires sufficient proof and implementation evidence. Quoted
verified conclusions must be copied exactly from the cited Student round. A passed self-test alone
cannot establish correctness. Use continue only when concrete independent work remains possible.
The supplied triggers and no-progress counters describe why you were called.""",
    "reflect": TASKS["reflect"],
    "final": TASKS["final"] + """
Perform the only whole-trajectory difficulty review now. Derive meaningful stages from the actual
work, merge fragments of the same breakthrough and include the five core-reference fields plus
observable completion evidence for each stage. Every evidence entry's quote must be an exact,
contiguous substring copied from a string field inside trajectory[round-1].student. Preserve its
whitespace and punctuation. Do not put execution logs, Teacher text or independent reflection in
these Student-quote fields; discuss those sources in explanatory fields instead. Cite only a short
Student excerpt when sufficient, and never reformat code into a quote. Preparation points are a tentative reference, not a
required path. Stage IDs may differ after merging or accepting an alternative route. Assign K/T/R/C
only now. List every actual hint/challenge ID under affected stages; account for indirect assistance.
Never reference an unreleased hint. A successful stage with relevant assistance is assisted. Preserve
unattempted and unresolved work as uncertainty, including the Student model's own limitations.
The trajectory and independent Student reflection are frozen. No further teaching or retrospective
question round occurs. The coordinator appends complete performance statistics after this call.""",
}


def lazy_prompt(role, task, data, rubric=""):
    instructions = STUDENT if role == "student" else TEACHER
    return instructions + "\n" + LAZY_TASKS[task] + ("\n" + rubric if task == "final" else "") + "\n\n" + json.dumps(data, ensure_ascii=False, indent=2)


# The active protocol uses at most three Student turns, including discussion.
STAGES = ["A", "B", "C"]
AXIS_SCORE = {"type": "integer", "minimum": 0, "maximum": 6}
LEVEL = {"type": "integer", "minimum": 1, "maximum": 8}
PROFILE = array(obj({"dimension": enum(DIMENSIONS), "score": AXIS_SCORE,
    "acceptable_scores": array(AXIS_SCORE, 1, 3), "explanation": SHORT_REQUIRED,
    "evidence_stages": array(enum(STAGES), 0, 3)}), 4, 4)
EVALUATION = obj({"level": LEVEL, "label": enum(LABELS),
    "acceptable_levels": array(LEVEL, 1, 3), "reason": SHORT_REQUIRED, "profile": PROFILE,
    "independent_stage_assessment": SHORT_REQUIRED, "initial_obstacles": array(SHORT_REQUIRED, 0, 8),
    "hint_dependence": array(obj({"hint_id": SHORT_REQUIRED, "information_received": SHORT_REQUIRED,
        "impact_on_T_R": SHORT_REQUIRED, "progress_after_hint": SHORT_REQUIRED}), 0, 2),
    "reasoning_after_hints": SHORT_REQUIRED, "cumulative_burden": SHORT_REQUIRED,
    "capability_limits": SHORT_REQUIRED, "uncertainties": array(SHORT_REQUIRED, 1, 8)})
ALGORITHM_STATUS = obj({"state": enum(["incomplete", "candidate_complete", "cannot_progress"]),
    "algorithm": SHORT, "proof": SHORT, "complexity": SHORT})
ATTEMPTS = array(obj({"method": SHORT_REQUIRED, "result": SHORT_REQUIRED}), 0, 5)
FINDINGS = array(obj({"claim": SHORT_REQUIRED, "evidence": SHORT_REQUIRED,
    "source": enum(["independent", "hint", "after_hint"]), "hint_ids": array(SHORT_REQUIRED, 0, 2)}), 0, 6)
OBSTACLES = array(obj({"dimension": enum(DIMENSIONS), "description": SHORT_REQUIRED}), 0, 8)
STUDENT_ATTEMPT = obj({"current_goal": SHORT_REQUIRED, "attempted_approaches": ATTEMPTS,
    "findings": FINDINGS, "unresolved_obstacles": OBSTACLES, "progress_after_hint": SHORT,
    "solution_status": ALGORITHM_STATUS, "can_continue": BOOL,
    "evaluation": EVALUATION, "discussion_response": SHORT})
STUDENT_DISCUSSION = obj({"evaluation": EVALUATION, "discussion_response": SHORT_REQUIRED})
TEACHER_PROPOSAL = obj({"level": LEVEL, "label": enum(LABELS), "reason": SHORT_REQUIRED,
    "profile": array(obj({"dimension": enum(DIMENSIONS), "score": AXIS_SCORE,
                          "explanation": SHORT_REQUIRED}), 4, 4)})
TEACHER_RESPONSE = obj({"action": enum(["hint", "discuss", "finish"]),
    "solution_verdict": enum(["valid", "incomplete", "invalid"]),
    "correctness_check": SHORT_REQUIRED, "complexity_check": SHORT_REQUIRED,
    "critical_issues": array(SHORT_REQUIRED, 0, 8), "mastery": SHORT,
    "hint": obj({"message": SHORT, "information_disclosed": SHORT,
                 "strength": {"type": "integer", "minimum": 0, "maximum": 3}}),
    "public_proposal": TEACHER_PROPOSAL,
    "record_check": obj({"independence": enum(["consistent", "issues", "unverified"]),
        "missed_obstacles": array(SHORT_REQUIRED, 0, 8), "hint_misattributions": array(SHORT_REQUIRED, 0, 8),
        "coding_metrics": enum(["consistent", "issues", "unavailable"]),
        "reference_implementation": enum(["static_consistent", "issues", "unavailable"]),
        "comments": SHORT, "confidence": enum(["high", "medium", "low"])}),
    "agreement": enum(["pending", "agreed", "unresolved"])})


def validate_evaluation(value, snapshots, coding):
    validate(value, EVALUATION)
    if value["label"] != LABELS[value["level"] - 1]:
        raise ValueError("Student level/label mismatch")
    levels = value["acceptable_levels"]
    if (len(set(levels)) != len(levels) or value["level"] not in levels
            or any(abs(level - value["level"]) > 1 for level in levels)):
        raise ValueError("Consent levels must be unique adjacent alternatives including the proposal")
    if sorted(row["dimension"] for row in value["profile"]) != sorted(DIMENSIONS):
        raise ValueError("Student profile must cover K/T/R/C exactly once")
    stages = {snapshot["stage"] for snapshot in snapshots}
    for row in value["profile"]:
        scores = row["acceptable_scores"]
        if (len(set(scores)) != len(scores) or row["score"] not in scores
                or any(abs(score - row["score"]) > 1 for score in scores)
                or not set(row["evidence_stages"]) <= stages):
            raise ValueError("Invalid axis consent or unseen stage citation")
        if row["dimension"] == "C" and not coding["available"] and (row["score"] or scores != [0]):
            raise ValueError("Missing standard C++ implementation requires unknown C")
    first_obstacles = {row["description"] for row in snapshots[0]["unresolved_obstacles"]}
    if not first_obstacles <= set(value["initial_obstacles"]):
        raise ValueError("Evaluation omitted a frozen independent-stage obstacle")
    hints = {snapshot["hint_received"]["id"] for snapshot in snapshots if snapshot["hint_received"]}
    referenced = [row["hint_id"] for row in value["hint_dependence"]]
    if len(set(referenced)) != len(referenced) or set(referenced) != hints:
        raise ValueError("Evaluation must account for every actual received hint exactly once")
    return value


def validate_attempt(value, previous, hint):
    validate(value, STUDENT_ATTEMPT)
    status = value["solution_status"]
    if status["state"] == "candidate_complete" and not all(status[key].strip() for key in ("algorithm", "proof", "complexity")):
        raise ValueError("A complete candidate requires algorithm, proof and full-range complexity")
    known_hints = {row["hint_received"]["id"] for row in previous if row["hint_received"]}
    if hint:
        known_hints.add(hint["id"])
    for finding in value["findings"]:
        if not set(finding["hint_ids"]) <= known_hints:
            raise ValueError("Finding references an unreleased hint")
        if not known_hints and (finding["source"] != "independent" or finding["hint_ids"]):
            raise ValueError("Independent exploration cannot attribute findings to hints")
        if finding["source"] in ("hint", "after_hint") and not finding["hint_ids"]:
            raise ValueError("Hint-related findings must retain their assistance provenance")
    return value


def validate_teacher_response(value, snapshots, evaluation, last_attempt, hints_used, max_hints):
    validate(value, TEACHER_RESPONSE)
    proposal = value["public_proposal"]
    if proposal["label"] != LABELS[proposal["level"] - 1]:
        raise ValueError("Teacher proposal level/label mismatch")
    if sorted(row["dimension"] for row in proposal["profile"]) != sorted(DIMENSIONS):
        raise ValueError("Teacher proposal must cover K/T/R/C exactly once")
    solution = snapshots[-1]["solution_status"]
    if value["solution_verdict"] == "valid" and (value["critical_issues"] or not all(
            solution[key].strip() for key in ("algorithm", "proof", "complexity"))):
        raise ValueError("Verified solution requires complete algorithm, proof and complexity")
    if value["critical_issues"] and value["record_check"]["confidence"] != "low":
        raise ValueError("Critical factual errors require explicit low confidence")
    hint = value["hint"]
    if value["action"] == "hint":
        if (last_attempt or hints_used >= max_hints or value["solution_verdict"] == "valid"
                or not hint["message"].strip() or not hint["information_disclosed"].strip()
                or hint["strength"] != 1 and hints_used == 0
                or hint["strength"] < 2 and hints_used > 0):
            raise ValueError("Hint must fit the remaining budget and progressive information strength")
    elif hint["message"] or hint["strength"]:
        raise ValueError("Only the hint action can release algorithm assistance")
    if last_attempt and value["action"] != "finish":
        raise ValueError("The final bounded turn must finish the dialogue")
    if value["action"] != "finish" and value["agreement"] != "pending":
        raise ValueError("A continuing dialogue has no final agreement")
    if value["action"] == "finish":
        if value["agreement"] == "pending":
            raise ValueError("A finished dialogue needs an explicit agreement outcome")
        if value["agreement"] == "agreed":
            accepted = {row["dimension"]: row["acceptable_scores"] for row in evaluation["profile"]}
            if proposal["level"] not in evaluation["acceptable_levels"] or any(
                    row["score"] not in accepted[row["dimension"]] for row in proposal["profile"]):
                raise ValueError("Joint conclusion exceeds Student's explicit consent")
    return value


DIALOGUE_STUDENT = BASE + """You are Student in a bounded difficulty-evaluation dialogue with Teacher.
You see only the statement, your frozen attempts, actual released hints, public rating feedback and
numeric C++ implementation metrics. Never ask for the reference solution or write a complete program.
A complete candidate needs an algorithm, necessary correctness proof and full-range time/space bounds.
Partial progress and failure are expected evidence. Stop exploration within the supplied effort,
sampling-token limit and timeout. Return a concise record plus your difficulty proposal in this turn.
The original independent snapshot is immutable. Preserve failures and obstacles that preceded hints.
An unfinished attempt needs at least one unresolved obstacle. After a hint, progress_after_hint must
state the actual advance or continued failure. Without received hints, all findings use source
independent and empty hint_ids. A finding marked hint or after_hint must cite actual received IDs.
Understanding a revealed observation later does not make its independent discovery easy. Distinguish
T discovery from R derivation after a clue, knowledge gaps from reasoning gaps, and model limits from
human difficulty. Do not sum, average or maximize axes, or map hint counts directly to Luogu levels.
Assess K/T/R/C on 1..6 under this simulated model/budget; 0 means unknown. C comes from supplied
standard-code metrics, not your coding performance. Template length must not dominate core discovery.
Discuss the grade with Teacher using observable records. Provide a primary level and only genuinely
acceptable adjacent levels, plus acceptable neighboring axis scores. These are explicit consent for
a joint conclusion. If feedback is persuasive, explain your revision; otherwise explain the disagreement.
acceptable_levels must include level, contain unique values and stay within one level of it. Each
axis's acceptable_scores must include score and contain only unique scores within one of it. If
coding_metrics.available is false, C must have score 0 and acceptable_scores [0].
Account for every actual hint. Copy every initial obstacle's exact description into initial_obstacles.
No raw chain-of-thought. Keep all fields short enough to finish within the configured budget.
"""
DIALOGUE_TEACHER = BASE + """You are Teacher, a guide, factual checker and discussion participant.
Use the trusted full reference to check Student's route and full-range complexity. Student does not
need code. Accept valid alternative routes. Do not prepare a teaching plan or future hints.
Discuss Student's proposal using the frozen experience. A compact reference solution cannot erase
independent failure, stalled discovery or information supplied by you. Give concise evidence-backed
rating feedback, not a separate hindsight-based assessment. Every proposed axis uses 1..6 or 0 unknown.
At most one current hint may be public in a turn. First hint should be weak, strength 1; a second may
reveal the key property, strength 2 or 3. Record actual information, including any algorithm information
in public rating feedback. Never smuggle an additional insight into that feedback or reveal later steps.
Private correctness/complexity checks, mastery and reference implementation details stay private.
For discuss or finish, hint.message must be an empty string and hint.strength must be 0.
hint.information_disclosed may privately note that no assistance was released.
Public rating feedback must use only Student-known claims, past obstacles and numeric C statistics.
Do not name a future structure, algorithm or observation outside the current single hint.
Use hint while an unresolved algorithm needs another permitted attempt. Use discuss for a short rating
response without another solving attempt. Once the algorithm is verified, stop algorithm exploration.
Use finish when both participants can agree or the final turn is reached. An agreed conclusion must
lie within Student's explicitly acceptable levels and axis scores. Otherwise request discussion while
budget remains. If still incompatible at the final turn, mark unresolved and preserve both proposals.
No silent overwrite or fabricated consensus. Check independence, omitted stalls, hint misattribution,
code counts and reference implementation consistency. Critical errors require low confidence.
The last turn must finish; it cannot issue a hint or request another call. No OJ AC claim.
"""


def dialogue_prompt(role, task, data, rubric="", policy_revision=1):
    instructions = DIALOGUE_STUDENT if role == "student" else DIALOGUE_TEACHER
    if policy_revision >= 4 and role == "student":
        instructions += """\nOnly attempted_approaches and findings are turn-local. evaluation always covers the ENTIRE frozen
trajectory. Its hint_dependence must include EVERY previously received hint plus the current hint,
exactly once each, including earlier hints that produced no progress. Use their actual H1/H2 IDs.
Keep each entry brief. The response schema fixes the required number of entries.
In stage A, copy ALL unresolved_obstacles[].description strings verbatim into evaluation.initial_obstacles,
including proof and complexity gaps as well as the main discovery obstacle. Later stages must retain
every one of those exact stage-A descriptions.\n"""
    if policy_revision >= 3 and role == "student":
        instructions += """\nUse a compact budgeted response. Aim for at most 1800 visible output tokens, leaving room for
reasoning within the sampling limit. attempted_approaches and findings contain only this turn's NEW
work, never a recap of A/B or a repeated old finding. Usually one attempt and one or two new findings
suffice. Keep each finding/evidence/obstacle to about 90 Chinese characters or a short sentence.
If the algorithm is incomplete, summarize its current gap in one sentence per artifact field rather
than writing a long speculative algorithm. Keep each axis explanation to one short clause, and each
hint-dependence field to one short sentence. Preserve exact initial obstacles and every actual Hint
in the evaluation, but do not repeat the whole story elsewhere. No full program or reflective essay.\n"""
    if policy_revision >= 3 and role == "teacher":
        instructions += """\nKeep checks and proposals concise. Use one or two sentences per correctness/complexity check,
one short clause per axis, and a short evidence-based public reason. Do not reproduce Student's
full history, the reference proof or code. The frozen trace already preserves the detail.\n"""
    if role == "teacher" and policy_revision >= 2:
        instructions += """\nFollow the controller's probing policy. If the algorithm is still incomplete or invalid,
another Student turn remains and a hint is available, you must choose hint even when the rating
proposals already agree. Agreement alone must not skip the required assistance-response probe.
Only a verified complete algorithm, exhausted hint/turn budget, or a rating-only discussion permits
finish without another hint. If ratings remain incompatible, use an available turn for discussion
instead of finishing unresolved. On the last turn choose finish.\n"""
    if task == "discussion":
        instructions += "\nSolving has ended. Respond only to the rating discussion and frozen evidence. No new algorithm exploration.\n"
    return instructions + "\n" + rubric + "\n\n" + json.dumps(data, ensure_ascii=False, indent=2)
