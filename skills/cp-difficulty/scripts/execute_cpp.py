"""Optional local C++17 executor using macOS sandbox-exec.

Only Student code and Student-supplied tests enter this process. No reference
program, editorial or hidden answer is available to generated executables.
Other platforms can use the documented external executor interface.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def compiler_path():
    for name in ("g++-16", "g++-15", "g++-14", "g++", "clang++"):
        compiler = shutil.which(name)
        if compiler:
            return str(Path(compiler).resolve())
    return None


def execute(code):
    if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        return {"status": "unverified", "details": "Built-in isolated execution requires macOS sandbox-exec"}
    compiler = compiler_path()
    if not compiler:
        return {"status": "unverified", "details": "No C++17 compiler found"}
    if code["language"].lower() not in ("cpp17", "c++17", "cpp", "c++"):
        return {"status": "unverified", "details": "Built-in executor supports C++17 stdin/stdout programs"}
    if not code["source"].strip() or not code["tests"]:
        return {"status": "unverified", "details": "Source code and test cases are required"}
    with tempfile.TemporaryDirectory(prefix="cpscore-cpp-") as temporary:
        work = Path(temporary).resolve()
        (work / "main.cpp").write_text(code["source"], encoding="utf-8")
        # The compiler and executable can read system software and their own
        # temporary directory. Network access and access to user files are denied.
        readable = ["/usr", "/bin", "/System", "/Library/Developer", "/opt/homebrew",
                    "/Applications/Xcode.app", "/private/var/db/dyld", "/private/var/select", "/var/select", str(work)]
        profile = ("(version 1)\n(deny default)\n"
                   "(allow process-exec process-fork process-info* sysctl-read mach-lookup)\n"
                   "(allow signal (target self))\n"
                   "(allow file-read-metadata)\n"
                   '(deny sysctl-read (sysctl-name-prefix "kern.proc"))\n'
                   "(allow file-read* " + " ".join("(subpath " + json.dumps(p) + ")" for p in readable)
                   + ' (literal "/") (literal "/var") (literal "/dev/null") (literal "/dev/urandom"))\n'
                   + "(allow file-write* (subpath " + json.dumps(str(work)) + ') (literal "/dev/null"))\n')
        profile_path = work / "profile.sb"
        profile_path.write_text(profile, encoding="utf-8")
        environment = {"PATH": "/opt/homebrew/bin:/usr/bin:/bin", "TMPDIR": str(work),
                       "LC_ALL": "C", "xcrun_nocache": "1"}

        def limits():
            import resource
            resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
            resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))
            resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))

        def call(arguments, stdin, timeout):
            with (work / "stdout.txt").open("w+b") as stdout, (work / "stderr.txt").open("w+b") as stderr:
                result = subprocess.run(["/usr/bin/sandbox-exec", "-f", str(profile_path)] + arguments,
                    input=stdin.encode("utf-8"), stdout=stdout, stderr=stderr, cwd=work, env=environment,
                    timeout=timeout, preexec_fn=limits)
                stdout.seek(0)
                stderr.seek(0)
                if os.fstat(stdout.fileno()).st_size > 1024 * 1024:
                    return -1, "Output exceeded 1 MiB", ""
                return result.returncode, stdout.read(1024 * 1024).decode("utf-8", errors="replace"), stderr.read(16000).decode("utf-8", errors="replace")

        try:
            exit_code, _, error = call([compiler, "-std=c++17", "-O2", "main.cpp", "-o", "solution"], "", 25)
            if exit_code:
                status = "unverified" if "sandbox" in error.lower() and "permitted" in error.lower() else "compile_error"
                return {"status": status, "details": f"Compiler exit {exit_code}\n" + error}
            for number, test in enumerate(code["tests"], 1):
                try:
                    exit_code, actual, error = call([str(work / "solution")], test["stdin"], 2)
                except subprocess.TimeoutExpired:
                    return {"status": "failed", "details": f"Test {number} exceeded the 2-second execution limit"}
                if exit_code or actual.split() != test["expected_stdout"].split():
                    return {"status": "failed", "details": json.dumps({"test": number, "exit_code": exit_code,
                        "expected": test["expected_stdout"], "actual": actual[:16000], "stderr": error}, ensure_ascii=False)}
        except (OSError, subprocess.SubprocessError) as error:
            return {"status": "unverified", "details": f"Execution unavailable or timed out: {error}"}
    return {"status": "passed", "details": f"Compiled C++17 with {compiler} and passed {len(code['tests'])} Student-supplied tests. This covers only these tests."}


def main():
    try:
        code = json.load(sys.stdin)
        from protocol import CODE, validate
        validate(code, CODE, "executor_input")
        result = execute(code)
    except (ValueError, OSError) as error:
        result = {"status": "unverified", "details": str(error)}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
