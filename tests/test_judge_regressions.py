import base64
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from app import judge, judge_process


@pytest.mark.parametrize("rc,expected", [(101, "CE"), (125, "SE")])
def test_compile_failure_stops_before_running_cases(tmp_path, monkeypatch, rc, expected):
    monkeypatch.chdir(tmp_path)
    tests = Path("problems/1/tests")
    tests.mkdir(parents=True)
    (tests / "1.in").write_text("")
    (tests / "1.out").write_text("1")
    with patch.object(judge, "_docker_available", return_value=(True, "")), patch.object(
        judge, "_run_docker", return_value=subprocess.CompletedProcess([], rc, b"", b"compiler error")
    ) as docker, patch.object(judge.subprocess, "run") as cleanup:
        assert judge.judge_code(1, "code", "cpp", 1, 256)[0] == expected
    docker.assert_called_once()
    assert cleanup.call_args.args[0][:3] == ["docker", "volume", "rm"]


def test_docker_reuses_read_only_artifacts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tests = Path("problems/1/tests")
    tests.mkdir(parents=True)
    for i in range(1, 4):
        (tests / f"{i}.in").write_text(str(i))
        (tests / f"{i}.out").write_text(str(i))
    completed = [subprocess.CompletedProcess([], 0, b"", b"")]
    completed += [
        subprocess.CompletedProcess([], 0, str(i).encode(), b'__OJ_METRICS__{"runtime_ms":1}')
        for i in range(1, 4)
    ]
    with patch.object(judge, "_docker_available", return_value=(True, "")), patch.object(
        judge, "_run_docker", side_effect=completed
    ) as docker, patch.object(judge.subprocess, "run") as cleanup:
        assert judge.judge_code(1, "code", "cpp", 1, 256)[0] == "AC"
    volume = cleanup.call_args.args[0][-1]
    assert len(docker.call_args_list) == 4
    assert volume in docker.call_args_list[0].args[2][1]
    assert all(f"src={volume},dst=/judge-artifacts,readonly" in call.args[2][3]
               for call in docker.call_args_list[1:])


def test_bounded_runner_drains_both_streams_and_stdin():
    data = b"test" * 50000
    result = judge._bounded_run([sys.executable, "-c",
        "import sys; data=sys.stdin.buffer.read(); sys.stdout.buffer.write(data); sys.stderr.write('err')"], data, 5)
    assert result.stdout == data
    assert result.stderr == b"err"


def test_unbounded_output_is_terminated(monkeypatch):
    monkeypatch.setattr(judge_process, "MAX_OUTPUT_BYTES", 4096)
    with pytest.raises(judge.OutputLimitExceeded):
        judge._bounded_run([sys.executable, "-c", "while True: print('x'*1000, flush=True)"], b"", 5)


def test_silent_process_is_timed_out():
    with pytest.raises(subprocess.TimeoutExpired):
        judge._bounded_run([sys.executable, "-c", "import time; time.sleep(30)"], b"", 0.1)


@pytest.mark.parametrize("failure", [subprocess.TimeoutExpired("docker", 90), judge.OutputLimitExceeded(), FileNotFoundError()])
def test_docker_cleanup_on_all_failures(failure):
    with patch.object(judge, "_bounded_run", side_effect=failure), patch.object(judge, "_remove_container") as remove:
        outcome = judge._run_test("python", "print(1)", "", 1, 256)
    remove.assert_called_once()
    assert remove.call_args.args[0].startswith("oj-run-")
    assert outcome[-1] in {"system", "output"}


def test_docker_error_is_system_error():
    with patch.object(judge, "_bounded_run", return_value=subprocess.CompletedProcess([], 125, b"", b"daemon error")), patch.object(judge, "_remove_container"):
        assert judge._run_test("cpp", "code", "", 1, 256)[-1] == "system"


def test_python_runner_streams_output_and_emits_metrics():
    environment = dict(os.environ, OJ_CODE_B64=base64.b64encode(b"print(input())").decode(), OJ_TIME_LIMIT="2")
    result = subprocess.run([sys.executable, "-c", judge.PYTHON_RUNNER_CODE], input=b"hello\n", capture_output=True, env=environment, timeout=5)
    assert result.returncode == 0
    assert result.stdout == b"hello\n"
    assert b"__OJ_METRICS__" in result.stderr


@pytest.mark.parametrize("backend", [
    pytest.param("docker", marks=pytest.mark.skipif(
        os.environ.get("OJ_TEST_DOCKER") != "1", reason="Requires Docker and the judge images")),
    pytest.param("isolate", marks=pytest.mark.skipif(
        os.environ.get("OJ_TEST_ISOLATE") != "1", reason="Requires host Isolate and cgroup v2")),
])
@pytest.mark.parametrize("language,code,expected", [
    ("python", "print(int(input()) + 1)", "AC"),
    ("c", '#include <stdio.h>\nint main(){int n; if(scanf("%d",&n)!=1)return 1; printf("%d\\n",n+1);}', "AC"),
    ("cpp", '#include <iostream>\nint main(){int n; std::cin>>n; std::cout<<n+1;}', "AC"),
    ("java", 'public class Main {public static void main(String[] a){System.out.println(new java.util.Scanner(System.in).nextInt()+1);}}', "AC"),
    ("cpp", "invalid c++ code", "CE"),
    ("python", "raise ValueError('test')", "RE"),
    ("python", "while True: pass", "TLE"),
    ("python", "while True: print('x'*1000, flush=True)", "RE"),
])
def test_real_judge_backends(tmp_path, monkeypatch, language, code, expected, backend):
    monkeypatch.chdir(tmp_path)
    tests = Path("problems/1/tests")
    tests.mkdir(parents=True)
    monkeypatch.setenv("OJ_JUDGE_BACKEND", backend)
    for i in range(1, 3):
        (tests / f"{i}.in").write_text(f"{i}\n")
        (tests / f"{i}.out").write_text(f"{i+1}\n")
    result, detail, _, _ = judge.judge_code(1, code, language, 2, 512)
    assert result == expected, detail


def test_isolate_uses_trusted_metadata_and_distinguishes_oom(tmp_path, monkeypatch):
    from app import judge_isolate

    metadata = tmp_path / "run.meta"

    def sandbox(args, data, timeout, **kwargs):
        assert "--cg" in args
        assert data == b"4"
        metadata.write_text("status:SG\ncg-oom-killed:1\ntime-wall:0.017\ncg-mem:8192\n")
        return subprocess.CompletedProcess(args, 1, b"", b"sandbox diagnostic")

    monkeypatch.setattr(judge_isolate, "bounded_run", sandbox)
    result = judge_isolate._run(["isolate", "--cg"], metadata, ["/box/main"], b"4", 1, 8, [])
    assert result.oom_killed
    assert not result.timed_out
    assert result.memory_kb == 8192
    assert result.runtime_ms == 17
