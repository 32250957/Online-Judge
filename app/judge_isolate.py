"""Run submissions with the host's IOI Isolate sandbox and cgroup v2."""

from __future__ import annotations

import fcntl
import os
import shutil
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from app.judge_process import JudgePreparationError, OutputLimitExceeded, TestRun, bounded_run, decode_output


BOX_FILE_LIMIT_KB = 128 * 1024


@contextmanager
def _reserve_box():
    raw_id = os.environ.get("OJ_ISOLATE_BOX_ID", "0")
    if not raw_id.isascii() or not raw_id.isdecimal() or len(raw_id) > 9:
        raise JudgePreparationError("SE", "OJ_ISOLATE_BOX_ID에 유효한 번호를 지정해 주세요.")

    lock_root = Path(os.environ.get("OJ_ISOLATE_LOCK_DIR", "/var/lib/online-judge/isolate-locks"))
    lock_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    permissions = lock_root.lstat()
    if (not stat.S_ISDIR(permissions.st_mode) or permissions.st_uid != os.getuid()
            or permissions.st_mode & 0o077):
        raise JudgePreparationError("SE", "Isolate 잠금 디렉터리는 워커 소유의 비공개 디렉터리여야 합니다.")
    with (lock_root / f"{int(raw_id)}.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise JudgePreparationError("SE", "다른 워커가 이 Isolate 박스 번호를 사용하고 있습니다.") from exc
        yield ["isolate", "--cg", f"--box-id={int(raw_id)}"]


@contextmanager
def _initialized_box(options: list[str]):
    try:
        initialized = bounded_run([*options, "--init"], b"", 10)
        if initialized.returncode:
            raise JudgePreparationError("SE", decode_output(initialized.stderr).strip() or "Isolate 초기화에 실패했습니다.")
        directory = Path(decode_output(initialized.stdout).strip()) / "box"
        if not directory.is_absolute() or not directory.is_dir():
            raise JudgePreparationError("SE", "Isolate 작업 디렉터리를 확인할 수 없습니다.")
        yield directory
    finally:
        cleaned = bounded_run([*options, "--cleanup"], b"", 15)
        if cleaned.returncode:
            raise JudgePreparationError("SE", decode_output(cleaned.stderr).strip() or "Isolate 정리에 실패했습니다.")


def wall_limit_seconds(cpu_seconds: int) -> int:
    # Allow for scheduling on shared cores, while bounding sleep and blocked I/O.
    return 3 * cpu_seconds + 2


def _run(options: list[str], metadata_path: Path, command: list[str], input_data: bytes,
         time_limit: int, memory_limit: int, dirs: list[str], *, compiling=False) -> TestRun:
    wall_limit = time_limit if compiling else wall_limit_seconds(time_limit)
    limits = [] if compiling else [f"--time={time_limit}"]
    args = [
        *options, f"--meta={metadata_path}", *limits, f"--wall-time={wall_limit}", f"--cg-mem={memory_limit * 1024}",
        "--processes=64", f"--fsize={BOX_FILE_LIMIT_KB}", "--env=PATH=/usr/local/bin:/usr/bin:/bin",
        "--dir=/usr:norec", *dirs, "--run", "--", *command,
    ]
    metadata_path.unlink(missing_ok=True)
    try:
        completed = bounded_run(args, input_data, wall_limit + 15, termination_grace=3)
    except OutputLimitExceeded:
        return TestRun(1, stderr="출력 제한을 초과했습니다.", phase="output")
    except subprocess.TimeoutExpired:
        return TestRun(1, stderr="Isolate 실행 감독 프로세스가 응답하지 않았습니다.", phase="system")

    stderr = decode_output(completed.stderr).strip()
    if completed.returncode not in (0, 1):
        return TestRun(completed.returncode, stderr=stderr or "Isolate 실행 오류입니다.", phase="system")
    try:
        fields = dict(line.split(":", 1) for line in metadata_path.read_text().splitlines())
        if fields.get("status") == "XX":
            return TestRun(2, stderr=fields.get("message", stderr), phase="system")
        runtime_ms = round(float(fields["time"]) * 1000)
        wall_ms = round(float(fields["time-wall"]) * 1000)
        memory_kb = int(fields.get("cg-mem") or fields["max-rss"])
        if min(runtime_ms, wall_ms, memory_kb) < 0:
            raise ValueError("Negative Isolate measurement")
    except (OSError, KeyError, ValueError, OverflowError):
        return TestRun(2, stderr="Isolate 실행 통계를 확인할 수 없습니다.", phase="system")
    return TestRun(
        completed.returncode, decode_output(completed.stdout), stderr, runtime_ms, memory_kb,
        wall_ms=wall_ms,
        timed_out=fields.get("status") == "TO" or wall_ms > wall_limit * 1000,
        oom_killed=fields.get("cg-oom-killed") == "1",
    )


def _copy_artifacts(box: Path, artifacts: Path, language: str) -> None:
    outputs = list(box.glob("*.class")) if language == "java" else [box / "main"]
    if not outputs:
        raise JudgePreparationError("CE", "실행 가능한 컴파일 결과가 생성되지 않았습니다.")

    remaining = BOX_FILE_LIMIT_KB * 1024
    for output in outputs:
        # Only copy ordinary compiler outputs. Artifact paths in the next box
        # must never resolve to files chosen by the submitted program.
        fd = os.open(output, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            size = os.fstat(source.fileno())
            if not stat.S_ISREG(size.st_mode) or size.st_size > remaining:
                raise JudgePreparationError("CE", "지원하지 않는 컴파일 결과입니다.")
            remaining -= size.st_size
            destination = artifacts / output.name
            with destination.open("xb") as target:
                shutil.copyfileobj(source, target)
            destination.chmod(0o644 if language == "java" else 0o755)


def _java_home() -> Path:
    home = os.environ.get("OJ_ISOLATE_JAVA_HOME")
    if home:
        return Path(home)
    return next(iter(sorted(Path("/usr/lib/jvm").glob("java-17-openjdk-*"))),
                Path("/usr/lib/jvm/java-17-openjdk"))


def _run_case(options: list[str], metadata_path: Path, entrypoint: list[str],
              time_limit: int, memory_limit: int, dirs: list[str], input_data: str) -> TestRun:
    with _initialized_box(options):
        return _run(options, metadata_path, entrypoint, input_data.encode("utf-8"),
                    time_limit, memory_limit, dirs)


@contextmanager
def isolate_submission(language: str, code: str, time_limit: int, memory_limit: int,
                       compiler_spec, compile_timeout: int, artifact_dir: str):
    if not Path("/sys/fs/cgroup/cgroup.controllers").is_file() or shutil.which("isolate") is None:
        raise JudgePreparationError("SE", "Isolate와 cgroup v2가 설치된 Linux 채점 워커가 필요합니다.")

    try:
        with _reserve_box() as options, tempfile.TemporaryDirectory(prefix="oj-isolate-") as temp:
            workspace = Path(temp)
            artifacts = workspace / "artifacts"
            artifacts.mkdir()
            artifacts.chmod(0o755)
            metadata_path = workspace / "run.meta"
            dirs = [f"--dir={artifact_dir}={artifacts}:norec"]
            if language == "python":
                source_path = artifacts / "main.py"
                source_path.write_text(code, encoding="utf-8")
                source_path.chmod(0o644)
                entrypoint = [os.getenv("OJ_ISOLATE_PYTHON", "/usr/bin/python3"), f"{artifact_dir}/main.py"]
            else:
                source, compiler = compiler_spec
                compiler = list(compiler)
                entrypoint = [f"{artifact_dir}/main"]
                compile_dirs = []
                if language == "java":
                    java_bin = _java_home() / "bin"
                    compiler[0] = str(java_bin / "javac")
                    entrypoint = [str(java_bin / "java"), "-cp", artifact_dir, "Main"]
                    compile_dirs = ["--dir=/etc/java-17-openjdk:maybe:norec"]
                    dirs.extend(compile_dirs)
                else:
                    compiler[0] = {"c": "/usr/bin/gcc-13", "cpp": "/usr/bin/g++-13"}[language]
                if not os.access(compiler[0], os.X_OK):
                    raise JudgePreparationError("SE", f"Isolate 컴파일러를 찾을 수 없습니다: {compiler[0]}")
                with _initialized_box(options) as box:
                    (box / source).write_text(code, encoding="utf-8")
                    result = _run(options, metadata_path, compiler, b"", compile_timeout, memory_limit, compile_dirs, compiling=True)
                    if result.phase == "system":
                        raise JudgePreparationError("SE", result.stderr)
                    if result.return_code or result.phase == "output" or result.oom_killed:
                        raise JudgePreparationError("CE", result.stderr or "컴파일 제한을 초과했거나 오류가 발생했습니다.")
                    _copy_artifacts(box, artifacts, language)
            if not os.access(entrypoint[0], os.X_OK) and not entrypoint[0].startswith(f"{artifact_dir}/"):
                raise JudgePreparationError("SE", f"Isolate 실행기를 찾을 수 없습니다: {entrypoint[0]}")
            yield partial(_run_case, options, metadata_path, entrypoint, time_limit, memory_limit, dirs)
    except (OSError, subprocess.TimeoutExpired, OutputLimitExceeded) as exc:
        raise JudgePreparationError("SE", f"Isolate 준비 또는 정리에 실패했습니다: {exc}") from exc
