"""Small Codex CLI adapter and immutable first-valid call journal.

Reuses LuoguBench's ephemeral, tool-free CLI transport and existing login.
No API client or credential provisioning is involved.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import threading
import time

from protocol import digest, validate


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


@contextmanager
def run_lock(directory):
    """OS lock releases on process death, including interrupted runs."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            lock.write(b"0")
            lock.flush()
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise ValueError("Run is already active") from error
        else:
            import fcntl
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise ValueError("Run is already active") from error
        try:
            yield
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


def transport_failure(transport, stderr, timeout=None):
    """Only expose known failure categories, never arbitrary CLI/model text."""
    stage = "after thread.started" if transport.get("thread_ids") else "before thread.started"
    reason = f"fixed timeout ({timeout}s)" if timeout else f"exit {transport.get('exit_code')}"
    errors = [line for line in stderr.lower().splitlines() if not line.startswith(("warning:", "warn "))]
    details = "\n".join(errors) + json.dumps(transport.get("errors", [])).lower()
    if "failed to initialize in-process app-server" in details:
        reason += ", app-server initialization failed"
    if "operation not permitted" in details or "permission denied" in details:
        reason += ", permission denied"
    elif "invalid schema" in details:
        reason += ", invalid response schema"
    elif "error loading config" in details or "unknown field" in details or "unexpected argument" in details:
        reason += ", check CLI version and configuration"
    elif "unauthorized" in details or "not logged in" in details:
        reason += ", authentication failed"
    elif "model" in details and ("not supported" in details or "model_not_found" in details):
        reason += ", requested model unavailable"
    return f"Codex transport did not complete {stage}: {reason}"


@contextmanager
def cli_backend(cli="codex"):
    # A fresh SQLite home makes the CLI rebuild its history index at every startup.
    # Reuse only the temporary backend directory, never a thread or its working tree.
    with tempfile.TemporaryDirectory(prefix="cpscore-index-") as home:
        backend = CodexBackend(cli)
        backend.sqlite_home = home
        yield backend


class CodexBackend:
    sqlite_home = None

    def __init__(self, cli="codex"):
        self.cli = shutil.which(cli)
        if not self.cli:
            raise ValueError("Codex CLI executable was not found")
        self.version = subprocess.check_output([self.cli, "--version"], text=True).strip()
        self.disabled_skills = sorted(set(str(p.resolve()) for root in
            (Path.home() / ".codex/skills", Path.home() / ".agents/skills")
            if root.exists() for p in root.rglob("SKILL.md")))

    def identity(self):
        return {"backend": "codex-cli", "executable": self.cli, "cli_version": self.version,
                "disabled_skill_paths": self.disabled_skills,
                "model_identity": "requested CLI model configuration, no independent server attestation"}

    def generate(self, request, directory):
        directory = Path(directory).resolve()
        save(directory / "schema.json", request["schema"])
        instructions = ("Use only the supplied role instructions and single-question JSON. "
                        "No tools, files, external context, other skills or questions. "
                        "Return the requested structured response. No private chain-of-thought.")
        (directory / "instructions.txt").write_text(instructions, encoding="utf-8")
        response_path = directory / "response.json"
        with tempfile.TemporaryDirectory(prefix="cpscore-isolated-") as empty:
            command = [self.cli, "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
                       "--skip-git-repo-check", "--sandbox", "read-only", "--model", request["model"],
                       "--cd", empty, "--json", "--color", "never", "--output-schema",
                       str(directory / "schema.json"), "--output-last-message", str(response_path)]
            overrides = {
                "model_reasoning_effort": request["reasoning_effort"],
                "model_instructions_file": str(directory / "instructions.txt"),
                "developer_instructions": instructions, "project_doc_max_bytes": 0,
                "web_search": "disabled", "features.shell_tool": False,
                "features.view_image": False, "features.multi_agent": False,
                "features.apps": False, "features.plugins": False, "features.memories": False,
                "features.shell_snapshot": False, "skills.bundled.enabled": False,
                "skills.include_instructions": False, "sqlite_home": self.sqlite_home or empty, "log_dir": empty,
            }
            if "max_output_tokens" in request:
                limit = request["max_output_tokens"]
                command.append("--strict-config")
                overrides.update({"features.rollout_budget.enabled": True,
                    "features.rollout_budget.enforce_limit": True,
                    "features.rollout_budget.limit_tokens": limit,
                    "features.rollout_budget.reminder_at_remaining_tokens": [max(1, limit // 4)] if limit > 1 else [],
                    "features.rollout_budget.sampling_token_weight": 1.0,
                    "features.rollout_budget.prefill_token_weight": 0.0})
            for key, value in overrides.items():
                command.extend(["-c", key + "=" + json.dumps(value)])
            skills = "[" + ",".join("{path=" + json.dumps(p) + ",enabled=false}"
                                     for p in self.disabled_skills) + "]"
            command.extend(["-c", "skills.config=" + skills, "-"])
            save(directory / "command.json", command)
            try:
                with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True, encoding="utf-8", cwd=empty,
                                      start_new_session=os.name != "nt") as process:
                    try:
                        stdout, stderr = process.communicate(request["prompt"], timeout=request["timeout_seconds"])
                    except subprocess.TimeoutExpired:
                        if os.name != "nt":
                            os.killpg(process.pid, signal.SIGKILL)
                        else:
                            process.kill()
                        stdout, stderr = process.communicate()
                        (directory / "stderr.txt").write_text(stderr, encoding="utf-8")
                        save(directory / "transport.json", self.parse_events(stdout))
                        raise
                    result = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
            except subprocess.TimeoutExpired as error:
                # Preserve usable events even when the process was killed at its deadline.
                stdout = error.stdout or b""
                if isinstance(stdout, bytes):
                    stdout = stdout.decode("utf-8", errors="replace")
                if not (directory / "transport.json").exists():
                    save(directory / "transport.json", self.parse_events(stdout))
                transport = read_json(directory / "transport.json")
                log = directory / "stderr.txt"
                message = transport_failure(transport, log.read_text(encoding="utf-8") if log.exists() else "",
                                            request["timeout_seconds"])
                raise ValueError(message) from error
        (directory / "stderr.txt").write_text(result.stderr, encoding="utf-8")
        transport = self.parse_events(result.stdout)
        transport["exit_code"] = result.returncode
        save(directory / "transport.json", transport)
        if result.returncode or not transport["turn_completed"]:
            raise ValueError(transport_failure(transport, result.stderr))
        if transport["tool_types"] or len(transport["thread_ids"]) != 1:
            raise ValueError("Isolated tool-free protocol was violated")
        validate_usage_budget(transport, request)
        return read_json(response_path), transport

    @staticmethod
    def parse_events(stdout):
        safe, tools, threads, errors = [], [], [], []
        usage, completed = {}, False
        for line in stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            item = event.get("item", {})
            if event.get("type") == "thread.started":
                threads.append(event["thread_id"])
            if event.get("type") == "turn.completed":
                completed, usage = True, event.get("usage", {})
            if event.get("type") in ("error", "turn.failed"):
                errors.append(event)
            if item.get("type") not in (None, "reasoning", "agent_message", "error"):
                tools.append(item["type"])
            if item.get("type") == "reasoning":
                event = {"type": event.get("type"), "item": {"type": "reasoning", "content_omitted": True}}
            safe.append(event)
        return {"events": safe, "tool_types": tools, "thread_ids": threads,
                "errors": errors, "usage": usage, "turn_completed": completed}


def validate_usage_budget(transport, request):
    limit = request.get("max_output_tokens")
    sampled = transport.get("usage", {}).get("output_tokens")
    if limit is not None and sampled is not None and sampled > limit:
        raise ValueError("Observed output tokens exceeded the configured sampling-token limit")


class ExhaustedAttempts(ValueError):
    pass


class Journal:
    def __init__(self, run, backend, config):
        self.run, self.backend, self.config = Path(run), backend, config
        self.budget_lock = threading.Lock()

    def call(self, name, role, prompt, schema, check=None, settings_override=None, attempts_override=None,
             reserve_calls=0):
        directory = self.run / "calls" / name
        directory.mkdir(parents=True, exist_ok=True)
        settings = settings_override or self.config[role]
        request = {"role": role, "model": settings["model"],
                   "reasoning_effort": settings["reasoning_effort"],
                   "timeout_seconds": settings["timeout_seconds"],
                   "prompt": prompt, "schema": schema}
        if "max_output_tokens" in settings:
            request["max_output_tokens"] = settings["max_output_tokens"]
        request_path = directory / "request.json"
        if request_path.exists() and read_json(request_path) != request:
            raise ValueError("Frozen call changed: " + name)
        if not request_path.exists():
            save(request_path, request)
        request_hash = digest(request)
        attempts = self.config["attempts"] if attempts_override is None else min(self.config["attempts"], attempts_override)
        for number in range(1, attempts + 1):
            attempt = directory / f"attempt-{number}"
            attempt.mkdir(exist_ok=True)
            record_path = attempt / "record.json"
            if record_path.exists():
                record = read_json(record_path)
                if record["request_sha256"] != request_hash:
                    raise ValueError("Call record is inconsistent")
                transport_path = attempt / "transport.json"
                raw_path = attempt / "response.json"
                if record["status"] == "running" and transport_path.exists() and raw_path.exists():
                    transport = read_json(transport_path)
                    if (transport.get("exit_code") == 0 and transport.get("turn_completed")
                            and not transport.get("tool_types") and len(transport.get("thread_ids", [])) == 1):
                        try:
                            validate_usage_budget(transport, request)
                            recovered = validate(read_json(raw_path), schema)
                            if check:
                                check(recovered)
                            save(attempt / "accepted.json", recovered)
                            record.update(status="valid", response_sha256=digest(recovered),
                                          usage=transport.get("usage", {}), thread_ids=transport["thread_ids"],
                                          recovered_after_interruption=True)
                            save(record_path, record)
                        except ValueError:
                            pass
                if record["status"] == "running":
                    record.update(status="failed", error="Interrupted before a valid response was committed")
                    save(record_path, record)
                if record["status"] == "valid":
                    response = read_json(attempt / "accepted.json")
                    if digest(response) != record["response_sha256"]:
                        raise ValueError("Accepted response was modified")
                    validate_usage_budget(record, request)
                    validate(response, schema)
                    if check:
                        check(response)
                    return response
                # A process death consumes that attempt. Its files remain auditable.
                continue
            record = {"status": "running", "role": role, "request_sha256": request_hash,
                      "started_unix": time.time(), "attempt": number, "phase": name,
                      "stage": performance_stage(name)}
            with self.budget_lock:
                existing = list((self.run / "calls").glob("*/attempt-*/record.json"))
                if len(existing) + reserve_calls >= self.config["max_calls"]:
                    raise ValueError("Maximum model call budget reached")
                if (self.config.get("reserve_teacher_after_student") and role == "student"
                        and name != "student-rating-supplement" and len(existing) + 1 >= self.config["max_calls"]):
                    raise ValueError("No paired Teacher call remains in the total budget")
                role_limit = self.config.get("max_role_calls", {}).get(role)
                if role_limit is not None and self.config.get("final_phases") and name not in self.config["final_phases"]:
                    role_limit -= self.config.get("reserved_role_calls", {}).get(role, 1)
                if role_limit is not None and sum(read_json(path).get("role") == role for path in existing) >= role_limit:
                    raise ValueError("Maximum " + role + " invocation budget reached")
                save(record_path, record)
            start = time.monotonic()
            try:
                response, transport = self.backend.generate(request, attempt)
                record["usage"] = transport.get("usage", {})
                record["thread_ids"] = transport.get("thread_ids", [])
                validate_usage_budget(transport, request)
                validate(response, schema)
                if check:
                    check(response)
                save(attempt / "accepted.json", response)
                record.update(status="valid", response_sha256=digest(response), stage=performance_stage(name, response))
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                record.update(status="failed", error=f"{type(error).__name__}: {error}")
            finally:
                if (attempt / "transport.json").exists():
                    transport = read_json(attempt / "transport.json")
                    record.setdefault("usage", transport.get("usage", {}))
                    record.setdefault("thread_ids", transport.get("thread_ids", []))
                record.update(elapsed_seconds=time.monotonic() - start, finished_unix=time.time())
                save(record_path, record)
            if record["status"] == "valid":
                return response
        detail = "no attempts available"
        if attempts > 0:
            failure = record.get("error", "")
            detail = failure if failure.startswith("ValueError: Codex transport") else "see record.json"
            if failure.startswith("ValueError: Observed output tokens"):
                detail = "output token budget exceeded"
        raise ExhaustedAttempts(f"{name}: exhausted fixed attempts ({detail}), inspect {directory}/attempt-{attempts}")


def usage_summary(run, exclude_phase=None):
    records = [read_json(p) for p in Path(run).glob("calls/*/attempt-*/record.json")
               if p.parents[1].name != exclude_phase]
    usage = {}
    for record in records:
        for key, count in record.get("usage", {}).items():
            if isinstance(count, (int, float)):
                usage[key] = usage.get(key, 0) + count
    return {"model_calls": len(records), "usage": usage,
            "calls_without_usage": sum(not r.get("usage") for r in records),
            "model_elapsed_seconds": sum(r.get("elapsed_seconds", 0) for r in records),
            "cost_usd": None, "cost_note": "CLI provides token usage, not actual billed cost"}


def performance_stage(name, response=None):
    if name in ("plan", "teacher-prepare", "teacher-blind"):
        return "teacher_prepare"
    if name == "student-01":
        return "student_initial"
    if name.startswith(("student-", "reflection", "answers")):
        return "student_continue"
    if name.startswith("teacher-after-"):
        return "teacher_final_review" if response and response.get("action") == "finish" else "teacher_hint"
    if name.startswith(("review-", "teacher-local-", "teacher-step-")):
        return "teacher_hint"
    return "teacher_final_review"


def performance_summary(run, created_unix=None, finished_unix=None):
    """Actual observed call costs, including failed attempts and parallel overlap."""
    run = Path(run)
    stages = {name: {"calls": 0, "elapsed_seconds": 0.0, "usage": {}, "calls_without_usage": 0}
              for name in ("student_initial", "teacher_prepare", "teacher_hint", "student_continue", "teacher_final_review")}
    roles = {role: {"calls": 0, "elapsed_seconds": 0.0, "usage": {}, "calls_without_usage": 0}
             for role in ("teacher", "student")}
    records = []
    for path in run.glob("calls/*/attempt-*/record.json"):
        record = read_json(path)
        phase = path.parents[1].name
        request = read_json(path.parents[1] / "request.json")
        role = record.get("role", request["role"])
        record["phase"] = phase
        records.append(record)
        accepted = path.parent / "accepted.json"
        response = read_json(accepted) if phase.startswith("teacher-after-") and accepted.exists() else None
        for target in (stages[performance_stage(phase, response)], roles[role]):
            target["calls"] += 1
            target["elapsed_seconds"] += record.get("elapsed_seconds", 0)
            target["calls_without_usage"] += not bool(record.get("usage"))
            for key, count in record.get("usage", {}).items():
                if type(count) in (int, float):
                    target["usage"][key] = target["usage"].get(key, 0) + count
    finished = [r["finished_unix"] for r in records if "finished_unix" in r]
    if created_unix is None:
        created_unix = read_json(run / "manifest.json").get("created_unix")
    if finished_unix is None:
        finished_unix = max(finished) if finished else created_unix
    initial = [r for r in records if r["phase"] == "student-01"]
    preparation = [r for r in records if performance_stage(r["phase"]) == "teacher_prepare"]
    first_student = min((r["started_unix"] for r in initial), default=None)
    prepare_finished = max((r.get("finished_unix", r["started_unix"]) for r in preparation), default=None)
    stages["total"] = {"elapsed_seconds": max(0, finished_unix - created_unix) if created_unix is not None else None,
                       "recorded_call_seconds": sum(r.get("elapsed_seconds", 0) for r in records),
                       "calls": len(records)}
    return {"stages": stages, "teacher": roles["teacher"], "student": roles["student"],
            "student_start_offset_seconds": first_student - created_unix if first_student is not None and created_unix is not None else None,
            "student_started_before_prepare_finished": first_student < prepare_finished
                if first_student is not None and prepare_finished is not None else None,
            "teacher_initial_prepare_seconds": stages["teacher_prepare"]["elapsed_seconds"],
            "teacher_final_review_seconds": stages["teacher_final_review"]["elapsed_seconds"],
            "calls_without_duration": sum("elapsed_seconds" not in r for r in records),
            "cost_usd": None, "cost_note": "Observed CLI tokens and elapsed time; billed cost unavailable",
            "timing_note": "Stage/role durations sum calls. Parallel calls overlap in total wall time; interrupted idle time may be included."}
