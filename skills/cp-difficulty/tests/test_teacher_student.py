"""Protocol regressions use deterministic model doubles, with no network calls."""

from copy import deepcopy
import json
import os
import shlex
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import benchmark
from model_backend import CodexBackend, Journal, read_json, save
from protocol import (
    ANSWERS,
    FINAL,
    LABELS,
    PLAN,
    PROGRESS,
    QUESTIONS,
    REFLECTION,
    REVIEW,
    digest,
    student_material,
    validate,
    validate_final,
    validate_item,
    validate_plan,
    validate_review,
)
from protocol import (
    PREPARE,
    LAZY_PROGRESS,
    LOCAL_ACTION,
    LAZY_FINAL,
    validate_prepare,
    validate_local_action,
    VERSION,
    LEGACY_VERSION,
    prompt,
)
from teacher_student import (
    audit_case,
    authorize_hint,
    default_config,
    execute_code,
    public_history,
    run_case,
    validate_config,
)


def item(item_id="toy"):
    return {
        "id": item_id,
        "statement_md": "Read n integers and output their sum. n<=1000, |a_i|<=1000.",
        "solutions": [
            {
                "method_id": "method_1",
                "editorial_md": "REFERENCE_SECRET. Accumulate in a loop.",
                "std": {
                    "language": "cpp17",
                    "interface": "stdin_stdout",
                    "code": "STD_SECRET",
                },
            }
        ],
    }


def plan():
    return {
        "task_interpretation": "Sum integers",
        "full_score_routes": ["Accumulate"],
        "material_issues": [],
        "steps": [
            {
                "id": "sum",
                "goal": "Maintain the sum",
                "prerequisites": ["Loop"],
                "key_observation": "PLAN_SECRET",
                "dependencies": [],
                "wrong_attempts": ["Overflow"],
                "verification": "Invariant and code",
                "dimensions": ["R", "C"],
                "hints": [
                    {
                        "id": "h1",
                        "level": 1,
                        "text": "RELEASED_LIGHT",
                        "discloses": "Investigate prefix sums",
                    },
                    {
                        "id": "h2",
                        "level": 3,
                        "text": "UNRELEASED_STRONG",
                        "discloses": "Full invariant",
                    },
                ],
            }
        ],
    }


def progress(round_number=1, solved=False):
    return {
        "goal": f"Student round {round_number}",
        "attempts": [{"method": "Accumulate", "result": "Useful work"}],
        "conclusions": [{"claim": "Invariant", "evidence": "Sum of processed prefix"}],
        "open_questions": [] if solved else ["Need invariant"],
        "algorithm": "Accumulate",
        "proof": "Induction over processed prefix" if solved else "",
        "complexity": "O(n) time, O(1) space",
        "code": {
            "language": "cpp17",
            "source": "int main(){}" if solved else "",
            "tests": [],
        },
        "status": "solved" if solved else "exploring",
        "needs_hint": round_number == 2,
    }


def review(round_number, solved=False, alternative=False):
    evidence = [{"round": round_number, "quote": f"Student round {round_number}"}]
    return {
        "progress": "advance" if round_number != 2 else "stalled",
        "progress_evidence": evidence,
        "substantive_errors": [],
        "route": {
            "summary": "Accumulate",
            "verdict": "valid" if solved else "incomplete",
            "correctness": "Checked",
            "complexity": "Linear",
            "relation_to_reference": "Equivalent",
        },
        "steps": [
            {
                "step_id": "sum",
                "status": (
                    "bypassed" if alternative else "complete" if solved else "working"
                ),
                "dimensions": ["R", "C"],
                "difficulty": "low",
                "evidence": evidence,
                "obstacles": [],
            }
        ],
        "complete": solved,
        "hint_request": {
            "hint_id": "" if solved else "h1",
            "reason": "Need invariant",
            "before_hint_mastery": "Understands loops",
            "remaining_obstacle": "Invariant",
        },
    }


def final(assisted=True, unfinished=False, alternative=False):
    return {
        "level": 1,
        "label": LABELS[0],
        "reason": "Observed simple loop and invariant.",
        "profile": [
            {
                "dimension": d,
                "difficulty": "low",
                "explanation": "Observed behavior",
                "evidence_rounds": [1],
            }
            for d in ("K", "T", "R", "C")
        ],
        "bottlenecks": [
            {"step_ids": ["sum"], "explanation": "Invariant", "evidence_rounds": [1]}
        ],
        "step_assessments": [
            {
                "step_id": "sum",
                "independence": (
                    "bypassed"
                    if alternative
                    else (
                        "unresolved"
                        if unfinished
                        else "assisted" if assisted else "independent"
                    )
                ),
                "explanation": "Observed",
                "evidence_rounds": [1],
            }
        ],
        "cumulative_burden": "One task",
        "hint_dependence": "Consider disclosure",
        "knowledge_vs_reasoning": "Loops known",
        "alternative_routes": "Checked",
        "unfinished_analysis": "Budget considered",
        "uncertainties": ["Simulated student"],
    }


class FakeBackend:
    """The retained transport tests need only the legacy plan contract."""

    def __init__(self):
        self.requests = []

    def generate(self, request, directory):
        self.requests.append(deepcopy(request))
        if request["schema"] != PLAN:
            raise AssertionError("Unexpected legacy test schema")
        return plan(), {
            "usage": {"input_tokens": 10, "output_tokens": 5},
            "thread_ids": [str(uuid.uuid4())],
        }


from protocol import (
    STUDENT_ATTEMPT,
    STUDENT_DISCUSSION,
    TEACHER_RESPONSE,
    LAZY_VERSION,
    validate_teacher_response,
    validate_evaluation,
)
from teacher_student import (
    coding_metrics,
    strip_cpp_comments,
    legacy_default_config,
    check_teacher_output,
    freeze_value,
)


def dialogue_evaluation(context, solved, current_obstacles, level=None):
    first = (
        context["frozen_snapshots"][0]["unresolved_obstacles"]
        if context["frozen_snapshots"]
        else current_obstacles
    )
    hints = [
        row["hint_received"]
        for row in context["frozen_snapshots"]
        if row["hint_received"]
    ]
    if context["hint_received"]:
        hints.append(context["hint_received"])
    actual = {hint["id"]: hint for hint in hints}
    level = level or (6 if first else 1)
    scores = {
        "K": 1,
        "T": 4 if first else 1,
        "R": 2 if first else 1,
        "C": 1 if context["coding_metrics"]["available"] else 0,
    }
    return {
        "level": level,
        "label": LABELS[level - 1],
        "acceptable_levels": [level],
        "reason": "Initial difficulty and assistance remain evidence after understanding the invariant.",
        "profile": [
            {
                "dimension": dimension,
                "score": scores[dimension],
                "acceptable_scores": [scores[dimension]],
                "explanation": "Frozen attempt and actual assistance considered",
                "evidence_stages": [context["stage"]],
            }
            for dimension in ("K", "T", "R", "C")
        ],
        "independent_stage_assessment": "The initial obstacle remains part of the grade.",
        "initial_obstacles": [row["description"] for row in first],
        "hint_dependence": [
            {
                "hint_id": key,
                "information_received": hint["text"],
                "impact_on_T_R": "Discovery assisted, derivation checked",
                "progress_after_hint": (
                    "Invariant derived" if solved else "Still incomplete"
                ),
            }
            for key, hint in actual.items()
        ],
        "reasoning_after_hints": "T discovery and R after the observation are distinct.",
        "cumulative_burden": "One invariant",
        "capability_limits": "A model-specific bounded attempt",
        "uncertainties": ["Finite model evidence"],
    }


class DialogueBackend:
    def __init__(
        self, solve_at=3, disagree_once=False, unresolved=False, within_consent=False
    ):
        self.solve_at, self.disagree_once = solve_at, disagree_once
        self.unresolved, self.within_consent = unresolved, within_consent
        self.requests = []

    def identity(self):
        return {"backend": "dialogue-test-double"}

    def generate(self, request, directory):
        self.requests.append(deepcopy(request))
        context = json.loads(request["prompt"].rsplit("\n\n", 1)[1])
        schema = request["schema"]
        if request["role"] == "student":
            number = "ABC".index(context["stage"]) + 1
            solved = number >= self.solve_at
            obstacles = (
                []
                if solved
                else [
                    {"dimension": "R", "description": "Need a complete invariant proof"}
                ]
            )
            evaluation = dialogue_evaluation(context, solved, obstacles)
            if self.within_consent:
                evaluation.update(level=6, label=LABELS[5], acceptable_levels=[5, 6, 7])
            if context["kind"] == "discussion":
                feedback = context["rating_feedback"][-1]
                evaluation.update(
                    level=feedback["level"],
                    label=feedback["label"],
                    acceptable_levels=[feedback["level"]],
                )
                response = {
                    "evaluation": evaluation,
                    "discussion_response": "I accept the evidence-backed rating revision.",
                }
            else:
                hint = context["hint_received"]
                response = {
                    "current_goal": "Establish the invariant",
                    "attempted_approaches": [
                        {
                            "method": "Accumulate",
                            "result": "Progress" if solved else "Proof gap",
                        }
                    ],
                    "findings": [
                        {
                            "claim": "Running accumulator",
                            "evidence": "Processed-prefix sum",
                            "source": "after_hint" if hint else "independent",
                            "hint_ids": [hint["id"]] if hint else [],
                        }
                    ],
                    "unresolved_obstacles": obstacles,
                    "progress_after_hint": (
                        "Derived the invariant" if solved else "Still missing proof"
                    ),
                    "solution_status": {
                        "state": "candidate_complete" if solved else "incomplete",
                        "algorithm": "Accumulate",
                        "proof": "Induction on processed prefix" if solved else "",
                        "complexity": "O(n) time and O(1) space",
                    },
                    "can_continue": not solved,
                    "evaluation": evaluation,
                    "discussion_response": "Earlier failure remains relevant.",
                }
        elif schema == TEACHER_RESPONSE:
            snapshot = context["frozen_snapshots"][-1]
            evaluation = context["current_student_evaluation"]
            solved = bool(snapshot["solution_status"]["proof"])
            count = len(context["actual_hints"])
            finish = solved or context["last_attempt"]
            action = (
                "finish"
                if finish
                else "hint" if count < context["hint_limit"] else "discuss"
            )
            level = evaluation["level"]
            if self.disagree_once and len(context["frozen_snapshots"]) == 1:
                action, level = "discuss", 2
            if self.within_consent:
                level = 7
            if self.unresolved and finish:
                level = 8 if level != 8 else 7
            response = {
                "action": action,
                "solution_verdict": "valid" if solved else "incomplete",
                "correctness_check": "Checked design and proof without Student code",
                "complexity_check": "Full bounds checked",
                "critical_issues": [],
                "mastery": "PRIVATE_TEACHER_SECRET",
                "hint": {
                    "message": (
                        (
                            "Consider a running accumulator"
                            if count == 0
                            else "Maintain the processed-prefix sum"
                        )
                        if action == "hint"
                        else ""
                    ),
                    "information_disclosed": (
                        "Current invariant direction" if action == "hint" else ""
                    ),
                    "strength": (1 if count == 0 else 2) if action == "hint" else 0,
                },
                "public_proposal": {
                    "level": level,
                    "label": LABELS[level - 1],
                    "reason": "Frozen obstacles and discussion support the proposal",
                    "profile": [
                        {key: row[key] for key in ("dimension", "score", "explanation")}
                        for row in evaluation["profile"]
                    ],
                },
                "record_check": {
                    "independence": "consistent",
                    "missed_obstacles": [],
                    "hint_misattributions": [],
                    "coding_metrics": "consistent",
                    "reference_implementation": "static_consistent",
                    "comments": "No omitted failures",
                    "confidence": "medium",
                },
                "agreement": (
                    "unresolved"
                    if action == "finish" and self.unresolved
                    else "agreed" if action == "finish" else "pending"
                ),
            }
        else:
            raise AssertionError("Unexpected active schema")
        return response, {
            "usage": {"input_tokens": 17, "output_tokens": 91},
            "thread_ids": [str(uuid.uuid4())],
        }


class DialogueTests(unittest.TestCase):
    def setUp(self):
        historical_policy = patch("teacher_student.DIALOGUE_POLICY_REVISION", 4)
        historical_policy.start()
        self.addCleanup(historical_policy.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = default_config()

    def run_case(self, backend=None, material=None):
        backend = backend or DialogueBackend()
        return (
            run_case(material or item(), self.root / "case", self.config, backend),
            backend,
        )

    def test_defaults_are_three_student_calls_two_hints(self):
        self.assertEqual(self.config["max_rounds"], 3)
        self.assertEqual(self.config["max_hints"], 2)
        self.assertEqual(self.config["attempts"], 1)
        for role in ("teacher", "student"):
            self.assertGreater(self.config[role]["max_output_tokens"], 0)
            self.assertLessEqual(self.config[role]["timeout_seconds"], 90)

    def test_independent_solution_needs_no_code_or_extra_reflection(self):
        result, backend = self.run_case(DialogueBackend(solve_at=1))
        self.assertEqual(result["solution_verdict"], "valid")
        self.assertEqual(result["statistics"]["student_calls"], 1)
        self.assertEqual(result["statistics"]["teacher_calls"], 1)
        self.assertEqual(result["statistics"]["hints"], 0)
        self.assertNotIn("code", result["rounds"][0]["raw_student"]["solution_status"])
        self.assertEqual(len(backend.requests), 2)
        self.assertEqual(audit_case(self.root / "case")["status"], "pass")

    def test_one_hint_and_two_hint_unfinished_paths(self):
        for solve_at, hints, verdict in [(2, 1, "valid"), (99, 2, "incomplete")]:
            with self.subTest(
                solve_at=solve_at
            ), tempfile.TemporaryDirectory() as directory:
                result = run_case(
                    item(),
                    Path(directory) / "case",
                    self.config,
                    DialogueBackend(solve_at),
                )
                self.assertEqual(result["statistics"]["hints"], hints)
                self.assertEqual(result["solution_verdict"], verdict)
                self.assertLessEqual(result["statistics"]["student_calls"], 3)
                self.assertEqual(result["assessment"]["level"], 6)
                self.assertNotEqual(result["assessment"]["level"], 8)
                audit_case(Path(directory) / "case")

    def test_hint_success_preserves_discovery_obstacle_and_high_T(self):
        result, _ = self.run_case(DialogueBackend(solve_at=3))
        first = result["stages"][0]
        self.assertEqual(first["hint_received"], {})
        self.assertEqual(first["solution_status"]["state"], "incomplete")
        self.assertEqual(
            result["stages"][-1]["independent_findings"], first["independent_findings"]
        )
        self.assertEqual(len(result["student_evaluation"]["hint_dependence"]), 2)
        scores = {
            row["dimension"]: row["score"] for row in result["assessment"]["profile"]
        }
        self.assertGreater(scores["T"], scores["R"])
        self.assertEqual(result["assessment"]["level"], 6)
        audit_case(self.root / "case")

    def test_discussion_changes_joint_grade_and_preserves_initial_proposal(self):
        result, backend = self.run_case(DialogueBackend(solve_at=1, disagree_once=True))
        self.assertEqual(result["initial_student_evaluation"]["level"], 1)
        self.assertEqual(result["student_evaluation"]["level"], 2)
        self.assertEqual(result["assessment"]["level"], 2)
        self.assertEqual(result["prediction_owner"], "teacher_student_consensus")
        self.assertEqual(result["stages"][1]["kind"], "discussion")
        self.assertEqual(backend.requests[2]["schema"]["required"], STUDENT_DISCUSSION["required"])
        self.assertEqual(result["statistics"]["hints"], 0)
        audit_case(self.root / "case")

    def test_student_schema_requires_the_cumulative_hint_history(self):
        _, backend = self.run_case(DialogueBackend(solve_at=4))
        requests = [request for request in backend.requests if request["role"] == "student"]
        for index, request in enumerate(requests):
            history = request["schema"]["properties"]["evaluation"]["properties"]["hint_dependence"]
            self.assertEqual(history["minItems"], index)
            self.assertEqual(history["maxItems"], index)
        history = requests[-1]["schema"]["properties"]["evaluation"]["properties"]["hint_dependence"]
        self.assertEqual(history["items"]["properties"]["hint_id"]["enum"], ["H1", "H2"])
        with self.assertRaises(ValueError):
            validate([], history)

    def test_teacher_selection_requires_prior_student_consent(self):
        result, _ = self.run_case(DialogueBackend(solve_at=1, within_consent=True))
        self.assertEqual(result["student_evaluation"]["level"], 6)
        self.assertEqual(result["assessment"]["level"], 7)
        self.assertIn(7, result["student_evaluation"]["acceptable_levels"])
        audit_case(self.root / "case")
        bad = deepcopy(result["teacher_verification"])
        bad["public_proposal"].update(level=8, label=LABELS[7])
        with self.assertRaisesRegex(ValueError, "consent"):
            validate_teacher_response(
                bad, result["stages"], result["student_evaluation"], False, 0, 2
            )

    def test_unresolved_discussion_never_silently_selects_a_grade(self):
        self.config["max_rounds"] = 1
        result, _ = self.run_case(DialogueBackend(solve_at=1, unresolved=True))
        self.assertEqual(result["status"], "needs_review")
        self.assertIsNone(result["assessment"])
        self.assertFalse((self.root / "case/prediction.json").exists())
        audit_case(self.root / "case")

    def test_student_context_contains_only_released_information(self):
        _, backend = self.run_case()
        requests = [
            request for request in backend.requests if request["role"] == "student"
        ]
        for request in requests:
            for secret in ("REFERENCE_SECRET", "STD_SECRET", "PRIVATE_TEACHER_SECRET"):
                self.assertNotIn(secret, request["prompt"])
        self.assertNotIn("Consider a running accumulator", requests[0]["prompt"])
        self.assertIn("Consider a running accumulator", requests[1]["prompt"])
        self.assertNotIn("Maintain the processed-prefix sum", requests[1]["prompt"])

    def test_snapshot_and_prediction_tampering_are_detected(self):
        result, backend = self.run_case()
        first = self.root / "case/snapshots/stage-A.json"
        data = read_json(first)
        data["independent_findings"] = []
        save(first, data)
        with self.assertRaisesRegex(ValueError, "snapshot"):
            audit_case(self.root / "case")
        save(first, result["stages"][0])
        prediction = read_json(self.root / "case/prediction.json")
        prediction["level"] = 1
        save(self.root / "case/prediction.json", prediction)
        with self.assertRaisesRegex(ValueError, "consensus"):
            audit_case(self.root / "case")

    def test_resume_uses_no_new_model_invocations(self):
        result, backend = self.run_case()
        count = len(backend.requests)
        again, _ = self.run_case(backend)
        self.assertEqual(result, again)
        self.assertEqual(len(backend.requests), count)

    def test_interruption_after_independent_freeze_resumes_same_evidence(self):
        backend = DialogueBackend()
        original = freeze_value
        interrupted = [False]

        def freeze_then_interrupt(path, value):
            result = original(path, value)
            if path.name == "stage-A.json" and not interrupted[0]:
                interrupted[0] = True
                raise KeyboardInterrupt()
            return result

        with patch("teacher_student.freeze_value", side_effect=freeze_then_interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_case(backend)
        first = read_json(self.root / "case/snapshots/stage-A.json")
        result, _ = self.run_case(backend)
        self.assertEqual(first, result["stages"][0])
        self.assertEqual(
            sum(request["role"] == "student" for request in backend.requests), 3
        )
        audit_case(self.root / "case")

    def test_omitted_initial_failure_and_hint_provenance_are_rejected(self):
        result, _ = self.run_case()
        value = deepcopy(result["student_evaluation"])
        value["initial_obstacles"] = []
        with self.assertRaisesRegex(ValueError, "independent-stage obstacle"):
            validate_evaluation(
                value, result["stages"], result["coding_metrics"]["public"]
            )
        value = deepcopy(result["student_evaluation"])
        value["hint_dependence"] = []
        with self.assertRaisesRegex(ValueError, "hint exactly once"):
            validate_evaluation(
                value, result["stages"], result["coding_metrics"]["public"]
            )

    def test_complete_candidate_requires_proof_but_no_code(self):
        from protocol import validate_attempt

        result, _ = self.run_case(DialogueBackend(solve_at=1))
        raw = deepcopy(result["rounds"][0]["raw_student"])
        raw["solution_status"]["proof"] = ""
        with self.assertRaisesRegex(ValueError, "proof"):
            validate_attempt(raw, [], {})

    def test_final_turn_cannot_request_more_hints(self):
        result, _ = self.run_case(DialogueBackend(solve_at=99))
        value = deepcopy(result["rounds"][0]["teacher"])
        with self.assertRaises(ValueError):
            validate_teacher_response(
                value,
                result["stages"][:1],
                result["initial_student_evaluation"],
                True,
                0,
                2,
            )

    def test_private_no_hint_note_is_allowed_without_public_assistance(self):
        backend = DialogueBackend(solve_at=1)
        generate = backend.generate

        def note_no_hint(request, directory):
            response, transport = generate(request, directory)
            if request["schema"] == TEACHER_RESPONSE:
                response["hint"]["information_disclosed"] = "No hint was released"
            return response, transport

        backend.generate = note_no_hint
        result, _ = self.run_case(backend)
        self.assertEqual(result["statistics"]["hints"], 0)
        audit_case(self.root / "case")

    def test_stage_budgets_are_frozen_in_each_request(self):
        self.config["student_stage_budgets"] = [
            {"max_output_tokens": 1000},
            {"reasoning_effort": "low"},
            {"timeout_seconds": 45},
        ]
        _, backend = self.run_case()
        requests = [
            request for request in backend.requests if request["role"] == "student"
        ]
        self.assertEqual(requests[0]["max_output_tokens"], 1000)
        self.assertEqual(requests[1]["reasoning_effort"], "low")
        self.assertEqual(requests[2]["timeout_seconds"], 45)
        audit_case(self.root / "case")

    def test_actual_roles_tokens_and_stages_match_journal(self):
        result, backend = self.run_case()
        for role in ("teacher", "student"):
            measured = result["statistics"]["performance"][role]
            self.assertEqual(
                measured["calls"],
                sum(request["role"] == role for request in backend.requests),
            )
            self.assertEqual(measured["usage"]["output_tokens"], 91 * measured["calls"])
        self.assertEqual(
            result["statistics"]["performance"]["stages"]["teacher_prepare"]["calls"], 0
        )
        self.assertEqual(
            result["statistics"]["performance"]["stages"]["teacher_final_review"][
                "calls"
            ],
            1,
        )
        self.assertIsNone(result["statistics"]["cost_usd"])

    def test_budget_retries_do_not_reset_or_exceed_role_limits(self):
        backend = DialogueBackend()

        def fail(*args):
            raise ValueError("transport failure")

        backend.generate = fail
        with self.assertRaises(ValueError):
            self.run_case(backend)
        count = len(list((self.root / "case/calls").glob("*/attempt-*/record.json")))
        with self.assertRaises(ValueError):
            self.run_case(backend)
        self.assertEqual(
            count, len(list((self.root / "case/calls").glob("*/attempt-*/record.json")))
        )
        journal = Journal(
            self.root / "budget",
            backend,
            dict(self.config, max_calls=6, max_role_calls={"student": 0}),
        )
        with self.assertRaisesRegex(ValueError, "student invocation budget"):
            journal.call("student-01", "student", "fixed", STUDENT_ATTEMPT)

    def test_output_token_overrun_is_rejected_and_recorded(self):
        backend = DialogueBackend(solve_at=1)
        generate = backend.generate

        def overrun(request, directory):
            response, transport = generate(request, directory)
            transport["usage"]["output_tokens"] = request["max_output_tokens"] + 1
            return response, transport

        backend.generate = overrun
        with self.assertRaises(ValueError):
            self.run_case(backend)
        record = read_json(self.root / "case/calls/student-01/attempt-1/record.json")
        self.assertIn("sampling-token limit", record["error"])
        self.assertFalse((self.root / "case/prediction.json").exists())

    def test_missing_standard_implementation_keeps_C_unknown(self):
        material = item()
        del material["solutions"][0]["std"]
        result, _ = self.run_case(DialogueBackend(solve_at=1), material)
        score = next(
            row["score"]
            for row in result["assessment"]["profile"]
            if row["dimension"] == "C"
        )
        self.assertEqual(score, 0)
        audit_case(self.root / "case")

    def test_major_factual_error_preserves_proposals_and_flags_prediction(self):
        self.config["max_rounds"] = 1
        backend = DialogueBackend(solve_at=1)
        generate = backend.generate

        def mark_error(request, directory):
            response, transport = generate(request, directory)
            if request["schema"] == TEACHER_RESPONSE:
                response.update(
                    solution_verdict="invalid",
                    critical_issues=["The proposed proof has a gap"],
                )
                response["record_check"]["confidence"] = "low"
            return response, transport

        backend.generate = mark_error
        result, _ = self.run_case(backend)
        self.assertEqual(
            result["student_evaluation"]["level"], result["assessment"]["level"]
        )
        self.assertTrue(
            result["assessment"]["reason"].startswith("[事实核查存在重大问题]")
        )
        self.assertNotIn("事实核查存在重大问题", result["student_evaluation"]["reason"])
        audit_case(self.root / "case")

    def test_rating_agreement_cannot_skip_an_unfinished_hint_probe(self):
        backend = DialogueBackend(solve_at=99)
        generate = backend.generate

        def finish_prematurely(request, directory):
            response, transport = generate(request, directory)
            if request["schema"] == TEACHER_RESPONSE:
                response.update(action="finish", agreement="agreed")
                response["hint"] = {"message": "", "information_disclosed": "", "strength": 0}
            return response, transport

        backend.generate = finish_prematurely
        with self.assertRaises(ValueError):
            self.run_case(backend)
        record = read_json(self.root / "case/calls/teacher-after-01/attempt-1/record.json")
        self.assertIn("next budgeted hint", record["error"])
        self.assertFalse((self.root / "case/prediction.json").exists())

    def test_repeated_hint_is_rejected_before_it_reaches_student(self):
        backend = DialogueBackend(solve_at=99)
        generate = backend.generate

        def duplicate(request, directory):
            response, transport = generate(request, directory)
            if request["schema"] == TEACHER_RESPONSE and response["action"] == "hint":
                response["hint"]["message"] = "Repeated hint"
            return response, transport

        backend.generate = duplicate
        with self.assertRaises(ValueError):
            self.run_case(backend)
        self.assertFalse((self.root / "case/calls/student-03").exists())
        self.assertEqual(
            read_json(self.root / "case/state.json")["rounds"][0]["released_hint"][
                "id"
            ],
            "H1",
        )

    def test_input_labels_and_invalid_budgets_are_rejected(self):
        for key in ("level", "label", "problem_id", "historical_prediction"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_item(dict(item(), **{key: "secret"}))
        for key, value in [("max_rounds", 0), ("max_hints", 3), ("attempts", 0)]:
            config = deepcopy(self.config)
            config[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_config(config)

    def test_benchmark_runs_independent_cases_and_reuses_predictions(self):
        backend = DialogueBackend(solve_at=1)
        out = self.root / "bench"
        result = benchmark.run_benchmark(
            [item("a"), item("b")], out, self.config, backend
        )
        self.assertEqual(result["protocol"], "bounded-dialogue-v1")
        count = len(backend.requests)
        benchmark.run_benchmark([item("a"), item("b")], out, self.config, backend)
        self.assertEqual(len(backend.requests), count)
        prediction = read_json(out / "cases/a/prediction.json")
        self.assertEqual(set(prediction), {"id", "level", "label", "reason"})

    def test_benchmark_result_before_prediction_interruption_recovers(self):
        backend = DialogueBackend(solve_at=1)
        out = self.root / "bench"
        original = freeze_value

        def interrupt(path, value):
            if path.name == "prediction.json":
                raise KeyboardInterrupt()
            return original(path, value)

        with patch("teacher_student.freeze_value", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                benchmark.run_benchmark([item()], out, self.config, backend)
        count = len(backend.requests)
        benchmark.run_benchmark([item()], out, self.config, backend)
        self.assertEqual(len(backend.requests), count)
        audit_case(out / "cases/toy")

    def test_unresolved_case_is_a_recorded_benchmark_failure(self):
        self.config["max_rounds"] = 1
        out = self.root / "bench"
        result = benchmark.run_benchmark(
            [item()], out, self.config, DialogueBackend(solve_at=1, unresolved=True)
        )
        self.assertEqual(result["status"], "incomplete")
        self.assertTrue((out / "cases/toy/result.json").exists())
        self.assertEqual((out / "predictions.jsonl").read_text(), "")

    def test_prediction_recovery_preserves_unresolved_cases(self):
        self.config["max_rounds"] = 1
        out = self.root / "bench"
        backend = DialogueBackend(solve_at=1)
        generate = backend.generate

        def disagree_on_first_case(request, directory):
            backend.unresolved = '"id": "unresolved"' in request["prompt"]
            return generate(request, directory)

        backend.generate = disagree_on_first_case
        items = [item("unresolved"), item("agreed")]
        benchmark.run_benchmark(items, out, self.config, backend)
        count = len(backend.requests)
        manifest = read_json(out / "run.json")
        manifest["predictions_sha256"] = digest(b"")
        save(out / "run.json", manifest)

        result = benchmark.run_benchmark(items, out, self.config, backend)
        self.assertEqual(len(backend.requests), count)
        self.assertEqual(result["valid_predictions"], 1)
        self.assertIn("unresolved", result["failures"])
        self.assertFalse((out / "cases/unresolved/prediction.json").exists())
        self.assertEqual(benchmark.read_rows(out / "predictions.jsonl")[0]["id"], "agreed")

    def test_scoring_is_separate_and_uses_existing_metrics(self):
        out = self.root / "benchmark"
        benchmark.run_benchmark([item()], out, self.config, DialogueBackend(solve_at=1))
        labels = self.root / "labels.jsonl"
        labels.write_text('{"id":"toy","level":2}\n')
        metrics_module = type(sys)("luogubench.metrics")
        metrics_module.summarize = lambda a, p: {
            "accuracy": float(a == p),
            "mae": 1.0,
            "within_one_level": 1.0,
            "spearman_rho": None,
            "mean_signed_error": -1.0,
        }
        with patch.dict(
            sys.modules,
            {
                "luogubench": type(sys)("luogubench"),
                "luogubench.metrics": metrics_module,
            },
        ):
            result = benchmark.score_run(out, labels, self.root)
        self.assertEqual(result["metrics"]["mean_signed_error"], -1)
        manifest = read_json(out / "run.json")
        manifest["status"] = "incomplete"
        save(out / "run.json", manifest)
        with self.assertRaises(ValueError):
            benchmark.score_run(out, labels, self.root)

    def test_partial_scores_preserve_failures_and_coverage(self):
        out = self.root / "benchmark"
        backend = DialogueBackend(solve_at=1)
        generate = backend.generate

        def fail_one(request, directory):
            if (
                request["schema"] == TEACHER_RESPONSE
                and '"id": "failed"' in request["prompt"]
            ):
                raise ValueError("Network unavailable")
            return generate(request, directory)

        backend.generate = fail_one
        benchmark.run_benchmark([item("ok"), item("failed")], out, self.config, backend)
        labels = self.root / "labels.jsonl"
        labels.write_text('{"id":"ok","level":2}\n{"id":"failed","level":8}\n')
        metrics_module = type(sys)("luogubench.metrics")
        metrics_module.summarize = lambda a, p: {
            "accuracy": 0,
            "mae": 1,
            "within_one_level": 1,
            "spearman_rho": None,
            "mean_signed_error": -1,
        }
        with self.assertRaises(ValueError):
            benchmark.score_run(out, labels, self.root)
        with patch.dict(
            sys.modules,
            {
                "luogubench": type(sys)("luogubench"),
                "luogubench.metrics": metrics_module,
            },
        ):
            result = benchmark.score_run(out, labels, self.root, allow_partial=True)
        self.assertEqual(result["coverage"], 0.5)
        self.assertEqual(result["missing_ids"], ["failed"])
        self.assertTrue(result["is_partial"])
        self.assertEqual(result["n"], 1)


class CodingMetricsTests(unittest.TestCase):
    def test_escaped_comments_prefixed_characters_and_digit_separators(self):
        source = "// continued\\\r\nnot code\r\nint n = 1'000;\r\nwchar_t c = L'a'; // tail\r\nint x;\r\n"
        clean = strip_cpp_comments(source)
        self.assertNotIn("not code", clean)
        self.assertIn("L'a'", clean)
        self.assertEqual(sum(bool(line.strip()) for line in clean.splitlines()), 3)

    def test_comments_literals_raw_strings_and_inline_code(self):
        source = '// comment\n\n/* block\n comment */\nint x = 1; // tail\nconst char* u = "https://x/*y*/";\nauto r = R"tag(// data\n/* literal */)tag";\nchar c = \'/\';\n'
        material = item()
        material["solutions"][0]["std"]["code"] = source
        metrics = coding_metrics(material)["public"]["implementations"][0]
        self.assertEqual(metrics["effective_lines"], 5)
        self.assertIn("https://x/*y*/", strip_cpp_comments(source))

    def test_explicit_template_regions_are_separate(self):
        material = item()
        standard = material["solutions"][0]["std"]
        standard["code"] = (
            "// template\ntemplate<class T>\nT add(T a,T b) { return a+b; }\n\nint main() { return 0; }\n"
        )
        standard["template_regions"] = [
            {"start_line": 1, "end_line": 3, "label": "Generic helper"}
        ]
        validate_item(material)
        metrics = coding_metrics(material)["public"]["implementations"][0]
        self.assertEqual(metrics["effective_lines"], 3)
        self.assertEqual(metrics["template_effective_lines"], 2)
        self.assertEqual(metrics["problem_effective_lines"], 1)
        self.assertNotIn(
            "Generic helper", json.dumps(coding_metrics(material)["public"])
        )

    def test_overlapping_ranges_and_missing_cpp_are_explicit(self):
        material = item()
        standard = material["solutions"][0]["std"]
        standard["code"] = "int a;\nint b;\n"
        standard["template_regions"] = [
            {"start_line": 1, "end_line": 2, "label": "a"},
            {"start_line": 2, "end_line": 2, "label": "b"},
        ]
        with self.assertRaises(ValueError):
            coding_metrics(material)
        del material["solutions"][0]["std"]
        self.assertFalse(coding_metrics(material)["public"]["available"])


class LegacyUtilitiesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = default_config()
        self.config.update(executor=[], executor_timeout_seconds=20)

    def test_unknown_cyclic_and_duplicate_plan_rejected(self):
        for alteration in ("cycle", "unknown", "duplicate"):
            p = plan()
            if alteration == "duplicate":
                p["steps"].append(deepcopy(p["steps"][0]))
            else:
                p["steps"][0]["dependencies"] = [
                    "sum" if alteration == "cycle" else "missing"
                ]
            with self.subTest(alteration=alteration), self.assertRaises(ValueError):
                validate_plan(p)

    def test_quote_must_be_from_correct_student_round(self):
        r = review(1)
        r["steps"][0]["evidence"][0]["quote"] = "REFERENCE_SECRET"
        with self.assertRaises(ValueError):
            validate_review(r, plan(), [{"student": progress()}])

    def test_invalid_schema_and_level(self):
        for bad in (
            dict(final(), level=True),
            dict(final(), label="bad"),
            dict(final(), level=9),
        ):
            with self.assertRaises(ValueError):
                validate_final(
                    bad, plan(), [{"student": progress(), "teacher": review(1)}]
                )
        with self.assertRaises(ValueError):
            validate(dict(progress(), raw_thinking="unwanted"), PROGRESS)

    def test_executor_failure_remains_unverified(self):
        config = deepcopy(self.config)
        config["executor"] = [sys.executable, "-c", "raise RuntimeError('failed')"]
        code = progress(1, True)["code"]
        actual = execute_code(self.root, 1, code, config)
        self.assertEqual(actual["status"], "unverified")
        self.assertEqual(execute_code(self.root, 1, code, config), actual)

    def test_empty_source_is_distinguished_from_missing_executor(self):
        config = deepcopy(self.config)
        config["executor"] = ["builtin-cpp17"]
        result = execute_code(self.root, 1, progress()["code"], config)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("did not provide source code", result["details"])

    def test_executor_pass_requires_test_cases(self):
        config = deepcopy(self.config)
        config["executor"] = [
            sys.executable,
            "-c",
            'print(\'{"status":"passed","details":"test double"}\')',
        ]
        code = progress(1, True)["code"]
        self.assertEqual(
            execute_code(self.root, 1, code, config)["status"], "unverified"
        )
        code["tests"] = [{"stdin": "1\n1\n", "expected_stdout": "1\n"}]
        self.assertEqual(execute_code(self.root, 2, code, config)["status"], "passed")

    def test_builtin_executor_uses_the_frozen_copy(self):
        config = deepcopy(self.config)
        config["executor"] = ["builtin-cpp17"]
        frozen = self.root / "frozen/scripts/execute_cpp.py"
        frozen.parent.mkdir(parents=True)
        frozen.write_text(
            'print(\'{"status":"unverified","details":"frozen executor"}\')'
        )
        result = execute_code(self.root, 1, progress(1, True)["code"], config)
        self.assertEqual(result["details"], "frozen executor")

    def test_recover_completed_transport_before_commit(self):
        backend = FakeBackend()
        config = dict(self.config, max_calls=1)
        journal = Journal(self.root, backend, config)
        request = {
            "role": "teacher",
            **self.config["teacher"],
            "prompt": "fixed",
            "schema": PLAN,
        }
        directory = self.root / "calls/plan/attempt-1"
        save(self.root / "calls/plan/request.json", request)
        save(
            directory / "record.json",
            {"status": "running", "request_sha256": digest(request), "attempt": 1},
        )
        save(directory / "response.json", plan())
        save(
            directory / "transport.json",
            {
                "exit_code": 0,
                "turn_completed": True,
                "tool_types": [],
                "thread_ids": ["recovered"],
                "usage": {"input_tokens": 3},
            },
        )
        self.assertEqual(
            journal.call("plan", "teacher", "fixed", PLAN, validate_plan), plan()
        )
        self.assertFalse(backend.requests)
        self.assertTrue(
            read_json(directory / "record.json")["recovered_after_interruption"]
        )

    def test_maximum_calls_cannot_be_bypassed_by_new_phase(self):
        backend = FakeBackend()
        journal = Journal(self.root, backend, dict(self.config, max_calls=0))
        with self.assertRaises(ValueError):
            journal.call("plan", "teacher", "fixed", PLAN)
        self.assertFalse(backend.requests)

    def test_cli_events_omit_private_reasoning_and_keep_reconnects(self):
        lines = [
            {"type": "thread.started", "thread_id": "one"},
            {
                "type": "item.completed",
                "item": {"type": "reasoning", "text": "PRIVATE_REASONING"},
            },
            {"type": "error", "message": "Reconnecting"},
            {"type": "turn.completed", "usage": {"input_tokens": 2}},
        ]
        transport = CodexBackend.parse_events("\n".join(json.dumps(r) for r in lines))
        self.assertNotIn("PRIVATE_REASONING", json.dumps(transport))
        self.assertTrue(transport["turn_completed"])
        self.assertFalse(transport["tool_types"])
        self.assertEqual(len(transport["errors"]), 1)

    def test_cli_timeout_kills_its_process_group(self):
        class TimedOutProcess:
            pid = 12345
            returncode = -9
            attempts = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def communicate(self, *args, **kwargs):
                self.attempts += 1
                if self.attempts == 1:
                    raise subprocess.TimeoutExpired("fake-cli", 1)
                return '{"type":"thread.started","thread_id":"one"}\n', "timeout log"

            def kill(self):
                pass

        backend = CodexBackend.__new__(CodexBackend)
        backend.cli, backend.disabled_skills = "fake-cli", []
        directory = self.root / "backend"
        directory.mkdir()
        request = {"schema": PLAN, "prompt": "test", **self.config["teacher"]}
        with patch(
            "model_backend.subprocess.Popen", return_value=TimedOutProcess()
        ), patch("model_backend.os.killpg") as kill:
            with self.assertRaisesRegex(ValueError, "fixed timeout"):
                backend.generate(request, directory)
            if os.name != "nt":
                kill.assert_called_once()
        self.assertEqual(read_json(directory / "transport.json")["thread_ids"], ["one"])
        self.assertTrue((directory / "stderr.txt").is_file())

    @unittest.skipUnless(os.name == "posix", "POSIX process-group lifecycle")
    def test_cli_timeout_stops_a_real_child_process(self):
        child_pid_file = self.root / "child.pid"
        cli = self.root / "fake-codex"
        cli.write_text(
            "#!/bin/sh\n/bin/sleep 4 &\n"
            + "printf '%s' \"$!\" > "
            + shlex.quote(str(child_pid_file))
            + "\n"
            + 'printf \'%s\\n\' \'{"type":"thread.started","thread_id":"local-test"}\'\n'
            + "wait\n"
        )
        cli.chmod(0o700)
        backend = CodexBackend.__new__(CodexBackend)
        backend.cli, backend.disabled_skills = str(cli), []
        directory = self.root / "backend"
        directory.mkdir()
        request = {
            "schema": PLAN,
            "prompt": "test",
            **self.config["teacher"],
            "timeout_seconds": 1,
        }
        real_popen = subprocess.Popen
        ready_at = []

        def start_ready_process(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            deadline = time.monotonic() + 5
            while (
                not child_pid_file.exists()
                and process.poll() is None
                and time.monotonic() < deadline
            ):
                time.sleep(0.01)
            if not child_pid_file.exists():
                process.kill()
                process.communicate()
                raise AssertionError(
                    "Timeout test stub did not reach its readiness marker"
                )
            ready_at.append(time.monotonic())
            return process

        # Start timing after the stub has spawned its child. Sandbox process
        # startup latency is independent of the timeout cleanup under test.
        with patch("model_backend.subprocess.Popen", side_effect=start_ready_process):
            with self.assertRaisesRegex(ValueError, "fixed timeout"):
                backend.generate(request, directory)
        # The child inherits stdout. A live child would hold the capture pipe
        # open for four seconds, even after the CLI parent is killed.
        self.assertTrue(child_pid_file.is_file())
        self.assertLess(time.monotonic() - ready_at[0], 3)

    def test_adapter_accepts_original_material_envelope(self):
        path = self.root / "requests.jsonl"
        row = {
            "id": "toy",
            "protocol_id": "isolated-text-v2",
            "messages": [
                {
                    "role": "user",
                    "content": "Static rubric\n\n<problem_material>\n"
                    + json.dumps(item())
                    + "\n</problem_material>\n",
                }
            ],
            "response_schema": {},
        }
        path.write_text(json.dumps(row) + "\n")
        self.assertEqual(benchmark.load_items(path), [item()])
        row["id"] = "wrong"
        path.write_text(json.dumps(row) + "\n")
        with self.assertRaises(ValueError):
            benchmark.load_items(path)

    def test_identical_code_execution_is_reused_with_provenance(self):
        config = deepcopy(self.config)
        config["executor"] = [
            sys.executable,
            "-c",
            'print(\'{"status":"passed","details":"test double"}\')',
        ]
        code = progress(1, True)["code"]
        code["tests"] = [{"stdin": "1", "expected_stdout": "1"}]
        original = execute_code(self.root, 1, code, config)
        with patch(
            "teacher_student.subprocess.Popen",
            side_effect=AssertionError("Code was executed twice"),
        ):
            self.assertEqual(execute_code(self.root, 2, code, config), original)
        self.assertEqual(
            read_json(self.root / "execution/round-2.json")["reused_from_round"], 1
        )

    def test_parallel_calls_reserve_one_shared_budget(self):
        from concurrent.futures import ThreadPoolExecutor

        backend = FakeBackend()
        journal = Journal(self.root, backend, dict(self.config, max_calls=1))
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(journal.call, name, "teacher", "Test\n\n{}", PLAN)
                for name in ("one", "two")
            ]
            outcomes = []
            for future in futures:
                try:
                    future.result()
                    outcomes.append("valid")
                except ValueError:
                    outcomes.append("budget")
        self.assertEqual(sorted(outcomes), ["budget", "valid"])
        self.assertEqual(len(backend.requests), 1)


@unittest.skipUnless(
    os.environ.get("CPSCORE_RUN_CPP_TESTS") == "1", "opt-in native macOS compiler tests"
)
class NativeExecutionTests(unittest.TestCase):
    def execute(self, source, expected="6\n"):
        from execute_cpp import execute

        return execute(
            {
                "language": "cpp17",
                "source": source,
                "tests": [{"stdin": "", "expected_stdout": expected}],
            }
        )

    def test_cpp_compiles_and_runs(self):
        self.assertEqual(
            self.execute(
                "#include <iostream>\nint main(){std::cout << 6 << std::endl;}"
            )["status"],
            "passed",
        )

    def test_wrong_output_fails(self):
        self.assertEqual(
            self.execute(
                "#include <iostream>\nint main(){std::cout << 7 << std::endl;}"
            )["status"],
            "failed",
        )

    def test_invalid_code_fails_compilation(self):
        self.assertEqual(
            self.execute("int main(){ invalid }")["status"], "compile_error"
        )

    def test_timeout_is_a_failed_test(self):
        self.assertEqual(
            self.execute('int main(){for(;;){asm volatile("");}}')["status"], "failed"
        )

    def test_user_file_and_network_are_unavailable(self):
        with tempfile.NamedTemporaryFile(prefix="cpscore-canary-") as secret:
            source = """#include <fstream>
#include <iostream>
#include <cerrno>
#include <sys/socket.h>
#include <netinet/in.h>
#include <unistd.h>
int main() {
    std::ifstream file(CANARY_PATH);
    bool blocked_file = !file.is_open();
    int descriptor = socket(AF_INET, SOCK_STREAM, 0);
    bool blocked_network = descriptor < 0 && (errno == EPERM || errno == EACCES);
    if (descriptor >= 0) {
        sockaddr_in address{};
        address.sin_family = AF_INET;
        address.sin_port = htons(9);
        address.sin_addr.s_addr = htonl(0x7f000001);
        int outcome = connect(descriptor, reinterpret_cast<sockaddr*>(&address), sizeof(address));
        blocked_network = outcome < 0 && (errno == EPERM || errno == EACCES);
        close(descriptor);
    }
    std::cout << blocked_file << " " << blocked_network << std::endl;
}
""".replace("CANARY_PATH", json.dumps(str(Path(secret.name).resolve())))
            self.assertEqual(self.execute(source, "1 1\n")["status"], "passed")


class PerformanceComparisonTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cases = [Path(self.temp.name) / name for name in ("lazy", "dialogue")]
        configs = [legacy_default_config(), default_config()]
        # Simulate a historical high-effort run independently of today’s defaults.
        for role in ("teacher", "student"):
            configs[0][role]["reasoning_effort"] = "high"
        for path, version, config, phase, duration in zip(
            self.cases,
            (LAZY_VERSION, VERSION),
            configs,
            ("teacher-prepare", "teacher-after-01"),
            (10, 2),
        ):
            save(
                path / "manifest.json",
                {
                    "version": version,
                    "item_sha256": "same-material",
                    "config": config,
                    "backend": {"backend": "fixture"},
                    "created_unix": 100,
                },
            )
            save(
                path / "result.json",
                {
                    "assessment": {"level": 1},
                    "rounds": [{}],
                    "statistics": {"wall_seconds": duration},
                },
            )
            save(path / "calls" / phase / "request.json", {"role": "teacher"})
            save(
                path / "calls" / phase / "attempt-1/record.json",
                {
                    "status": "valid",
                    "role": "teacher",
                    "started_unix": 100,
                    "finished_unix": 100 + duration,
                    "elapsed_seconds": duration,
                    "usage": {"input_tokens": 10, "output_tokens": 2},
                },
            )
        self.audit = patch(
            "benchmark.audit_case", return_value={"status": "pass"}
        ).start()
        self.addCleanup(patch.stopall)

    def test_workflow_comparison_reports_budget_differences(self):
        result = benchmark.compare_performance(*self.cases)
        self.assertEqual(self.audit.call_count, 2)
        self.assertEqual(result["measurements"]["teacher_calls"], [1, 1])
        self.assertEqual(result["observed_old_over_lazy"]["total_seconds"], 5)
        self.assertTrue(result["models_and_materials_matched"])
        self.assertFalse(result["models_and_materials_and_budgets_matched"])
        self.assertFalse(result["reasoning_efforts_matched"])

    def test_material_model_and_backend_mismatch_are_rejected(self):
        path = self.cases[1] / "manifest.json"
        original = read_json(path)
        changed_student = dict(original["config"]["student"], model="other")
        mutations = [
            {"item_sha256": "other"},
            {"backend": {"backend": "other"}},
            {"config": dict(original["config"], student=changed_student)},
        ]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                save(path, {**original, **mutation})
                with self.assertRaises(ValueError):
                    benchmark.compare_performance(*self.cases)

    def test_reconnection_and_failed_attempt_make_comparison_conditional(self):
        path = self.cases[1] / "calls/teacher-after-01/attempt-1/record.json"
        record = read_json(path)
        save(path, dict(record, status="failed"))
        self.assertFalse(
            benchmark.compare_performance(*self.cases)["uninterrupted_comparison"]
        )
        save(path, record)
        save(path.parent / "transport.json", {"errors": [{"message": "Reconnecting"}]})
        comparison = benchmark.compare_performance(*self.cases)
        self.assertFalse(comparison["uninterrupted_comparison"])
        self.assertEqual(comparison["transport_error_events"], [0, 1])

    def test_clock_divergence_is_explicit_and_conditional(self):
        path = self.cases[1] / "calls/teacher-after-01/attempt-1/record.json"
        record = read_json(path)
        record["finished_unix"] += 20
        save(path, record)
        comparison = benchmark.compare_performance(*self.cases)
        self.assertFalse(comparison["uninterrupted_comparison"])
        self.assertEqual(comparison["wall_minus_monotonic_call_seconds"], [0, 20])


if __name__ == "__main__":
    unittest.main()
