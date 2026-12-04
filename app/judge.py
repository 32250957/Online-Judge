from __future__ import annotations

import base64
import json
import os
import subprocess
import uuid
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from app.judge_process import JudgePreparationError, OutputLimitExceeded, TestRun, bounded_run as _bounded_run, decode_output

DOCKER_CPUS = os.getenv("OJ_DOCKER_CPUS", "1")
DOCKER_PIDS_LIMIT = os.getenv("OJ_DOCKER_PIDS_LIMIT", "64")
PYTHON_IMAGE = os.getenv("OJ_PYTHON_IMAGE", "python:3.11-slim")
C_IMAGE = os.getenv("OJ_C_IMAGE", "oj-gcc:13")
CPP_IMAGE = os.getenv("OJ_CPP_IMAGE", "oj-gcc:13")
JAVA_IMAGE = os.getenv("OJ_JAVA_IMAGE", "eclipse-temurin:17")
COMPILE_TIMEOUT_SECONDS = 90
ARTIFACT_DIRECTORY = "/judge-artifacts"

SUPPORTED_LANGUAGES = {
    "python": {"label": "Python 3", "image": PYTHON_IMAGE},
    "c": {"label": "C", "image": C_IMAGE},
    "cpp": {"label": "C++17", "image": CPP_IMAGE},
    "java": {"label": "Java 17", "image": JAVA_IMAGE},
}
LANGUAGE_ALIASES = {"py": "python", "python3": "python", "c++": "cpp", "cpp17": "cpp", "cxx": "cpp", "java17": "java"}


def normalize_language(language: str) -> str:
    value = (language or "").strip().lower()
    return LANGUAGE_ALIASES.get(value, value)


def language_label(language: str) -> str:
    language = normalize_language(language)
    return SUPPORTED_LANGUAGES.get(language, {}).get("label", language)


def effective_time_limit_for_language(base_time_limit, language: str, python_time_limit=None, c_time_limit=None, cpp_time_limit=None, java_time_limit=None) -> int:
    """문제 기본 시간 제한과 언어별 보정/개별 제한을 합쳐 실제 채점 제한을 계산한다."""
    base = max(1, int(base_time_limit or 1))
    lang = normalize_language(language)
    overrides = {
        "python": python_time_limit,
        "c": c_time_limit,
        "cpp": cpp_time_limit,
        "java": java_time_limit,
    }
    override = overrides.get(lang)
    try:
        if override is not None and str(override).strip() != "":
            return max(1, int(override))
    except (TypeError, ValueError):
        pass
    if lang == "java":
        return base * 2 + 1
    if lang == "python":
        return base * 3 + 2
    return base


def normalize_output(text: str | None) -> str:
    text = text or ""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines = [line.rstrip() for line in lines]
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


PYTHON_RUNNER_CODE = r'''
import base64, json, os, resource, subprocess, sys, tempfile, time
code = base64.b64decode(os.environ.get("OJ_CODE_B64", "")).decode("utf-8", errors="replace")
time_limit = float(os.environ.get("OJ_TIME_LIMIT", "2"))
input_data = sys.stdin.buffer.read()
with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
    main_path = os.path.join(tmp, "main.py")
    with open(main_path, "w", encoding="utf-8") as f:
        f.write(code)
    started_at = time.perf_counter()
    try:
        child = subprocess.Popen([sys.executable, main_path], stdin=subprocess.PIPE,
                                 stdout=sys.stdout.buffer, stderr=sys.stderr.buffer)
        child.communicate(input=input_data, timeout=time_limit)
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        memory_kb = int(getattr(usage, "ru_maxrss", 0))
        metrics = {"runtime_ms": elapsed_ms, "memory_kb": memory_kb, "timed_out": False, "oom_killed": child.returncode in (137, -9)}
        sys.stderr.write("\n__OJ_METRICS__" + json.dumps(metrics, ensure_ascii=False) + "\n")
        raise SystemExit(child.returncode)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        metrics = {"runtime_ms": elapsed_ms, "memory_kb": 0, "timed_out": True, "oom_killed": False}
        sys.stderr.write("\n__OJ_METRICS__" + json.dumps(metrics, ensure_ascii=False) + "\n")
        raise SystemExit(124)
'''

RUN_WITH_METRICS_SH = r'''
start_ns=$(date +%s%N)
run_err="/tmp/oj_run_stderr.$$"
memory_kb=0
timed_out=false

# Prefer GNU time because it reads ru_maxrss and can catch even very short C/C++ programs.
# Official compiler images do not always include GNU time, so docker-compose builds oj-gcc:13 with the time package installed.
# If GNU time is unavailable, fall back to lightweight /proc polling.
if command -v /usr/bin/time >/dev/null 2>&1; then
  set +e
  if [ -n "${OJ_INPUT_FILE:-}" ] && [ -r "$OJ_INPUT_FILE" ]; then
    timeout "${OJ_TIME_LIMIT}s" /usr/bin/time -f "\n__OJ_MEMORY_KB__%M" "$@" < "$OJ_INPUT_FILE" 2>"$run_err"
  else
    timeout "${OJ_TIME_LIMIT}s" /usr/bin/time -f "\n__OJ_MEMORY_KB__%M" "$@" 2>"$run_err"
  fi
  rc=$?
  set -e
  if grep -a "__OJ_MEMORY_KB__" "$run_err" >/dev/null 2>&1; then
    memory_kb=$(grep -a "__OJ_MEMORY_KB__" "$run_err" | tail -n 1 | sed 's/.*__OJ_MEMORY_KB__//' | tr -dc '0-9')
    if [ -z "$memory_kb" ]; then memory_kb=0; fi
  fi
  grep -a -v "__OJ_MEMORY_KB__" "$run_err" >&2 || true
else
  limit_ms=$(awk "BEGIN { printf \"%d\", ${OJ_TIME_LIMIT} * 1000 }")
  set +e
  if [ -n "${OJ_INPUT_FILE:-}" ] && [ -r "$OJ_INPUT_FILE" ]; then
    "$@" < "$OJ_INPUT_FILE" 2>"$run_err" &
  else
    "$@" 2>"$run_err" &
  fi
  child=$!
  rc=0
  while kill -0 "$child" 2>/dev/null; do
    if [ -r "/proc/$child/status" ]; then
      current_kb=$(awk '/VmHWM:/ {h=$2} /VmRSS:/ {r=$2} END {if (h>0) print h; else if (r>0) print r; else print 0}' "/proc/$child/status" 2>/dev/null)
      if [ -n "$current_kb" ] && [ "$current_kb" -gt "$memory_kb" ] 2>/dev/null; then
        memory_kb=$current_kb
      fi
    fi
    now_ns=$(date +%s%N)
    elapsed_ms=$(( (now_ns - start_ns) / 1000000 ))
    if [ "$elapsed_ms" -gt "$limit_ms" ]; then
      timed_out=true
      kill -TERM "$child" 2>/dev/null || true
      sleep 0.05
      kill -KILL "$child" 2>/dev/null || true
      wait "$child" 2>/dev/null
      rc=124
      break
    fi
    sleep 0.002
  done
  if [ "$timed_out" = false ]; then
    wait "$child"
    rc=$?
  fi
  set -e
  cat "$run_err" >&2 || true
fi

end_ns=$(date +%s%N)
elapsed_ms=$(( (end_ns - start_ns) / 1000000 ))
oom_killed=false
if [ "$rc" -eq 124 ] || [ "$rc" -eq 143 ]; then
  timed_out=true
fi
if [ "$rc" -eq 137 ]; then
  oom_killed=true
fi
rm -f "$run_err" 2>/dev/null || true
printf '
__OJ_METRICS__{"runtime_ms":%s,"memory_kb":%s,"timed_out":%s,"oom_killed":%s}
' "$elapsed_ms" "$memory_kb" "$timed_out" "$oom_killed" >&2
exit "$rc"
'''

COMPILE_COMMANDS = {
    "c": ("main.c", ("gcc", "-std=c11", "-O2", "-pipe", "main.c", "-o", "main")),
    "cpp": ("main.cpp", ("g++", "-std=c++17", "-O2", "-pipe", "main.cpp", "-o", "main")),
    "java": ("Main.java", ("javac", "-d", ".", "Main.java")),
}
DOCKER_COMPILE_COMMAND = r'''
set -eu
printf '%s' "$OJ_CODE_B64" | base64 -d > "$1"
shift
set +e
timeout --kill-after=2s 85s "$@"
result=$?
set -e
if [ "$result" -eq 124 ]; then exit 102; fi
if [ "$result" -ne 0 ]; then exit 101; fi
if [ -f main ]; then
    cp main /judge-artifacts/
else
    find . -maxdepth 1 -type f -name '*.class' -exec cp -t /judge-artifacts/ -- {} +
fi
'''
DOCKER_RUN_COMMAND = r'''
set -eu
OJ_INPUT_FILE=/tmp/oj_input
cat > "$OJ_INPUT_FILE"
''' + RUN_WITH_METRICS_SH


def _split_metrics(stderr_text: str) -> tuple[str, int, int, bool, bool]:
    marker = "__OJ_METRICS__"
    runtime_ms = 0
    memory_kb = 0
    timed_out = False
    oom_killed = False
    if marker not in stderr_text:
        return stderr_text, runtime_ms, memory_kb, timed_out, oom_killed
    before, after = stderr_text.rsplit(marker, 1)
    line = after.strip().splitlines()[0] if after.strip() else "{}"
    try:
        metrics = json.loads(line)
        runtime_ms = int(metrics.get("runtime_ms", 0) or 0)
        memory_kb = int(metrics.get("memory_kb", 0) or 0)
        timed_out = bool(metrics.get("timed_out", False))
        oom_killed = bool(metrics.get("oom_killed", False))
    except Exception:
        pass
    return before.strip(), runtime_ms, memory_kb, timed_out, oom_killed


def _looks_like_memory_limit_exceeded(return_code: int, stderr_text: str, memory_kb: int, memory_limit_mb: int, oom_killed: bool) -> bool:
    if oom_killed or return_code in {137, -9}:
        return True
    lowered = (stderr_text or "").lower()
    if "oom" in lowered or "out of memory" in lowered or "cannot allocate memory" in lowered:
        return True
    limit_kb = max(int(memory_limit_mb or 0), 0) * 1024
    return bool(limit_kb and memory_kb and memory_kb > limit_kb)


def _docker_available() -> tuple[bool, str]:
    try:
        completed = subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"], capture_output=True, timeout=5)
    except FileNotFoundError as exc:
        return False, f"Docker CLI를 찾을 수 없습니다: {exc}"
    except Exception as exc:
        return False, f"Docker 상태를 확인할 수 없습니다: {exc}"
    if completed.returncode != 0:
        msg = (completed.stderr or b"").decode("utf-8", errors="replace").strip()
        return False, msg or "Docker daemon에 연결할 수 없습니다. docker.sock 마운트와 Docker Desktop 실행 상태를 확인하세요."
    return True, ""


def _base_docker_command(memory_limit: int) -> list[str]:
    return [
        "docker", "run", "--rm", "-i",
        "--network", "none",
        "--memory", f"{int(memory_limit)}m",
        "--memory-swap", f"{int(memory_limit)}m",
        "--cpus", DOCKER_CPUS,
        "--pids-limit", DOCKER_PIDS_LIMIT,
        "--read-only",
        "--tmpfs", "/tmp:rw,exec,nosuid,size=128m",
    ]


def _remove_container(container_name: str) -> None:
    try:
        subprocess.run(["docker", "rm", "-f", container_name], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _run_docker(image: str, memory_limit: int, options: list[str], args: list[str],
                input_data: bytes, timeout: float):
    container_name = "oj-run-" + uuid.uuid4().hex
    command = _base_docker_command(memory_limit)
    command.extend(["--name", container_name, "--log-driver", "none", *options, image, *args])
    try:
        return _bounded_run(command, input_data, timeout)
    finally:
        _remove_container(container_name)


def _run_test(language: str, code: str, input_data: str, time_limit: int, memory_limit: int,
              volume: str | None = None) -> TestRun:
    options = ["-e", f"OJ_TIME_LIMIT={float(time_limit)}"]
    if language == "python":
        options.extend(["-e", f"OJ_CODE_B64={_source_argument(code)}"])
        args = ["python", "-c", PYTHON_RUNNER_CODE]
    else:
        options.extend([
            "--mount", f"type=volume,src={volume},dst={ARTIFACT_DIRECTORY},readonly,volume-nocopy",
        ])
        entrypoint = ["java", "-cp", ARTIFACT_DIRECTORY, "Main"] if language == "java" else [f"{ARTIFACT_DIRECTORY}/main"]
        args = ["sh", "-c", DOCKER_RUN_COMMAND, "judge", *entrypoint]
    try:
        completed = _run_docker(
            SUPPORTED_LANGUAGES[language]["image"], memory_limit, options, args,
            input_data.encode("utf-8"), max(float(time_limit) + 30, 90),
        )
    except OSError as exc:
        return TestRun(127, stderr=f"채점 컨테이너를 실행할 수 없습니다: {exc}", phase="system")
    except subprocess.TimeoutExpired:
        return TestRun(125, stderr="채점 컨테이너 준비 또는 실행이 비정상적으로 오래 걸렸습니다.", phase="system")
    except OutputLimitExceeded:
        return TestRun(1, stderr="출력 제한을 초과했습니다.", phase="output")

    stdout = decode_output(completed.stdout)
    stderr = decode_output(completed.stderr)
    if "__OJ_METRICS__" not in stderr:
        if completed.returncode == 137:
            return TestRun(137, oom_killed=True)
        return TestRun(completed.returncode, stderr=stderr or "채점 컨테이너 실행 오류입니다.", phase="system")
    stderr, runtime_ms, memory_kb, timed_out, oom_killed = _split_metrics(stderr)
    rc = completed.returncode
    oom_killed = _looks_like_memory_limit_exceeded(rc, stderr, memory_kb, memory_limit, oom_killed)
    return TestRun(rc, stdout, stderr, runtime_ms, memory_kb, timed_out or rc == 124, oom_killed)


def _source_argument(code: str) -> str:
    return base64.b64encode(code.encode("utf-8")).decode("ascii")


@contextmanager
def _docker_submission(language: str, code: str, time_limit: int, memory_limit: int):
    ok, detail = _docker_available()
    if not ok:
        raise JudgePreparationError("SE", detail)
    if language == "python":
        yield partial(_run_test, language, code, time_limit=time_limit, memory_limit=memory_limit)
        return

    volume = "oj-build-" + uuid.uuid4().hex
    source, compiler = COMPILE_COMMANDS[language]
    options = [
        "--mount", f"type=volume,src={volume},dst={ARTIFACT_DIRECTORY},volume-nocopy",
        "--workdir", "/tmp",
        "-e", f"OJ_CODE_B64={_source_argument(code)}",
    ]
    try:
        try:
            compiled = _run_docker(
                SUPPORTED_LANGUAGES[language]["image"], memory_limit, options,
                ["sh", "-c", DOCKER_COMPILE_COMMAND, "judge", source, *compiler],
                b"", COMPILE_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            raise JudgePreparationError("SE", "컴파일 컨테이너가 응답하지 않았습니다.") from exc
        except OutputLimitExceeded as exc:
            raise JudgePreparationError("CE", "컴파일 출력 제한을 초과했습니다.") from exc
        except OSError as exc:
            raise JudgePreparationError("SE", f"컴파일 컨테이너를 실행할 수 없습니다: {exc}") from exc
        if compiled.returncode:
            detail = decode_output(compiled.stderr).strip()
            if compiled.returncode == 102:
                raise JudgePreparationError("CE", "컴파일 시간 제한을 초과했습니다.")
            if compiled.returncode == 101:
                raise JudgePreparationError("CE", f"컴파일 에러가 발생했습니다.\n{detail}")
            raise JudgePreparationError("SE", detail or "컴파일 컨테이너 실행 오류입니다.")
        yield partial(_run_test, language, "", time_limit=time_limit, memory_limit=memory_limit, volume=volume)
    finally:
        try:
            subprocess.run(["docker", "volume", "rm", volume], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass


def judge_code(problem_id: int, code: str, language: str, time_limit: int, memory_limit: int) -> tuple[str, str, int, int]:
    language = normalize_language(language)
    if language not in SUPPORTED_LANGUAGES:
        return "SE", f"지원하지 않는 언어입니다: {language}", 0, 0
    problem_path = Path("problems") / str(problem_id) / "tests"
    if not problem_path.exists():
        return "SE", "테스트 케이스 폴더를 찾을 수 없습니다.", 0, 0
    input_files = sorted(problem_path.glob("*.in"), key=lambda p: (not p.stem.isdigit(), int(p.stem) if p.stem.isdigit() else p.stem))
    if not input_files:
        return "SE", "테스트 케이스가 없습니다.", 0, 0
    input_stems = {path.stem for path in input_files}
    output_stems = {path.stem for path in problem_path.glob("*.out")}
    orphan_outputs = sorted(output_stems - input_stems)
    if orphan_outputs:
        return "SE", "입력 파일 없이 출력 파일만 존재합니다: " + ", ".join(f"{name}.out" for name in orphan_outputs[:10]), 0, 0
    missing = [path.name for path in input_files if path.stem not in output_stems]
    if missing:
        return "SE", f"{missing[0]}에 대응하는 출력 파일이 없습니다.", 0, 0

    backend = os.getenv("OJ_JUDGE_BACKEND", "docker")
    if backend == "docker":
        prepare = _docker_submission(language, code, time_limit, memory_limit)
    elif backend == "isolate":
        from app.judge_isolate import isolate_submission

        prepare = isolate_submission(
            language, code, time_limit, memory_limit, COMPILE_COMMANDS.get(language),
            COMPILE_TIMEOUT_SECONDS, ARTIFACT_DIRECTORY,
        )
    else:
        return "SE", "지원하지 않는 채점 백엔드입니다.", 0, 0

    try:
        with prepare as run:
            return _judge_tests(input_files, run, time_limit)
    except JudgePreparationError as exc:
        return exc.result, str(exc), 0, 0


def _judge_tests(input_files, run, time_limit: int) -> tuple[str, str, int, int]:
    total_runtime_ms = 0
    peak_memory_kb = 0
    for index, input_path in enumerate(input_files, start=1):
        input_data = input_path.read_text(encoding="utf-8")
        expected_output = input_path.with_suffix(".out").read_text(encoding="utf-8")
        rc, stdout_text, stderr_text, runtime_ms, memory_kb, timed_out, oom_killed, phase = run(input_data)
        total_runtime_ms += runtime_ms
        peak_memory_kb = max(peak_memory_kb, memory_kb)
        if phase == "system":
            return "SE", stderr_text.strip() or "채점 시스템 오류가 발생했습니다.", total_runtime_ms, peak_memory_kb
        if phase == "output":
            return "RE", stderr_text, total_runtime_ms, peak_memory_kb
        if oom_killed:
            return "MLE", f"{index}번 테스트에서 메모리 초과가 발생했습니다.", total_runtime_ms, peak_memory_kb
        if timed_out or runtime_ms > int(float(time_limit) * 1000):
            return "TLE", f"{index}번 테스트에서 시간 초과가 발생했습니다.", total_runtime_ms, peak_memory_kb
        if rc != 0:
            error = stderr_text.strip() or f"return code: {rc}"
            return "RE", f"{index}번 테스트에서 런타임 에러가 발생했습니다.\n{error}", total_runtime_ms, peak_memory_kb
        actual = normalize_output(stdout_text)
        expected = normalize_output(expected_output)
        if actual != expected:
            return "WA", f"{index}번 테스트에서 오답입니다.\n\n기대 출력:\n{expected}\n\n실제 출력:\n{actual}", total_runtime_ms, peak_memory_kb
    return "AC", "모든 테스트를 통과했습니다.", total_runtime_ms, peak_memory_kb


def judge_python(problem_id: int, code: str, time_limit: int, memory_limit: int) -> tuple[str, str, int, int]:
    return judge_code(problem_id, code, "python", time_limit, memory_limit)

