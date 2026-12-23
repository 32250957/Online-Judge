"""Isolate-only execution on the judge host."""
from app.judge_process import JudgePreparationError
from app.judge_isolate import isolate_submission
from app.languages import SUPPORTED_LANGUAGES, normalize_language
from app.cases import read_cases

COMPILE_TIMEOUT_SECONDS = 90
ARTIFACT_DIRECTORY = "/judge-artifacts"

def normalize_output(text: str | None) -> str:
    text = text or ""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines = [line.rstrip() for line in lines]
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


COMPILE_COMMANDS = {
    "c": ("main.c", ("gcc", "-std=c11", "-O2", "-pipe", "main.c", "-o", "main")),
    "cpp": ("main.cpp", ("g++", "-std=c++17", "-O2", "-pipe", "main.cpp", "-o", "main")),
    "java": ("Main.java", ("javac", "-d", ".", "Main.java")),
}

def judge_code(problem_id, code, language, time_limit, memory_limit):
    try:
        cases = read_cases(problem_id)
    except (ValueError, OSError):
        return "SE", "테스트 케이스를 확인해 주세요.", 0, 0
    return judge_cases(cases, code, language, time_limit, memory_limit)


def judge_cases(cases, code, language, time_limit, memory_limit, *, measurements=None):
    language = normalize_language(language)
    if not cases or language not in SUPPORTED_LANGUAGES:
        return "SE", "지원하지 않는 언어 또는 빈 테스트입니다.", 0, 0
    try:
        with isolate_submission(
            language, code, time_limit, memory_limit, COMPILE_COMMANDS.get(language),
            COMPILE_TIMEOUT_SECONDS, ARTIFACT_DIRECTORY,
        ) as run:
            return _judge_tests(cases, run, time_limit, measurements)
    except JudgePreparationError as exc:
        return exc.result, str(exc), 0, 0


def _judge_tests(cases, run, time_limit, measurements=None):
    total_runtime_ms = 0
    peak_memory_kb = 0
    for index, (input_data, expected_output) in enumerate(cases, start=1):
        sample = run(input_data)
        if measurements is not None:
            # Output cutoffs can kill the supervisor before it writes metadata.
            measurements.append(None if sample.wall_ms is None else
                                (sample.runtime_ms, sample.wall_ms, sample.memory_kb))
        total_runtime_ms += sample.runtime_ms
        peak_memory_kb = max(peak_memory_kb, sample.memory_kb)
        if sample.phase == "system":
            return "SE", sample.stderr.strip() or "채점 시스템 오류가 발생했습니다.", total_runtime_ms, peak_memory_kb
        if sample.phase == "output":
            return "RE", sample.stderr, total_runtime_ms, peak_memory_kb
        if sample.oom_killed:
            return "MLE", f"{index}번 테스트에서 메모리 초과가 발생했습니다.", total_runtime_ms, peak_memory_kb
        if sample.timed_out or sample.runtime_ms > int(float(time_limit) * 1000):
            return "TLE", f"{index}번 테스트에서 시간 초과가 발생했습니다.", total_runtime_ms, peak_memory_kb
        if sample.return_code != 0:
            error = sample.stderr.strip() or f"return code: {sample.return_code}"
            return "RE", f"{index}번 테스트에서 런타임 에러가 발생했습니다.\n{error}", total_runtime_ms, peak_memory_kb
        actual = normalize_output(sample.stdout)
        expected = normalize_output(expected_output)
        if actual != expected:
            return "WA", f"{index}번 테스트에서 오답입니다.\n\n기대 출력:\n{expected}\n\n실제 출력:\n{actual}", total_runtime_ms, peak_memory_kb
    return "AC", "모든 테스트를 통과했습니다.", total_runtime_ms, peak_memory_kb


def run_custom(language, code, stdin, time_limit, memory_limit):
    """Run one user-supplied input through the same sandbox as an official submission."""
    language = normalize_language(language)
    system_error = ("SE", "", "실행 환경을 준비하지 못했습니다.", 0, 0)
    if language not in SUPPORTED_LANGUAGES:
        return system_error
    try:
        with isolate_submission(language, code, time_limit, memory_limit,
                                COMPILE_COMMANDS.get(language), 20, ARTIFACT_DIRECTORY) as run:
            sample = run(stdin)
    except JudgePreparationError as exc:
        return ("CE", "", str(exc), 0, 0) if exc.result == "CE" else system_error
    if sample.phase == "system":
        return system_error
    if sample.oom_killed:
        result = "MLE"
    elif sample.timed_out or sample.runtime_ms > time_limit * 1000:
        result = "TLE"
    elif sample.return_code or sample.phase == "output":
        result = "RE"
    else:
        result = "OK"
    return result, sample.stdout, sample.stderr, sample.runtime_ms, sample.memory_kb
