import os
import subprocess
import sys
from pathlib import Path

import pytest

from app import judge, judge_process


def test_bounded_runner_drains_both_streams_and_stdin():
    data = b"test" * 50000
    result = judge_process.bounded_run([sys.executable, "-c",
        "import sys; data=sys.stdin.buffer.read(); sys.stdout.buffer.write(data); sys.stderr.write('err')"], data, 5)
    assert result.stdout == data
    assert result.stderr == b"err"


def test_unbounded_output_is_terminated(monkeypatch):
    monkeypatch.setattr(judge_process, "MAX_OUTPUT_BYTES", 4096)
    with pytest.raises(judge_process.OutputLimitExceeded):
        judge_process.bounded_run([sys.executable, "-c", "while True: print('x'*1000, flush=True)"], b"", 5)


def test_silent_process_is_timed_out():
    with pytest.raises(subprocess.TimeoutExpired):
        judge_process.bounded_run([sys.executable, "-c", "import time; time.sleep(30)"], b"", 0.1)


@pytest.mark.skipif(os.getenv("OJ_TEST_ISOLATE") != "1", reason="Requires Isolate")
@pytest.mark.parametrize("language,code,expected", [
    ("python", "print(int(input()) + 1)", "AC"),
    ("c", '#include <stdio.h>\nint main(){int n; if(scanf("%d",&n)!=1)return 1; printf("%d\\n",n+1);}', "AC"),
    ("cpp", '#include <iostream>\nint main(){int n; std::cin>>n; std::cout<<n+1;}', "AC"),
    ("java", 'public class Main {public static void main(String[] a){System.out.println(new java.util.Scanner(System.in).nextInt()+1);}}', "AC"),
    ("python", "print(0)", "WA"),
    ("c", 'int main(){return 0;}', "WA"),
    ("cpp", 'int main(){return 0;}', "WA"),
    ("java", 'public class Main {public static void main(String[] a){}}', "WA"),
    ("cpp", "invalid c++ code", "CE"),
    ("python", "raise ValueError('test')", "RE"),
    ("python", "while True: pass", "TLE"),
    ("python", "while True: print('x'*1000, flush=True)", "RE"),
])
def test_real_judge_backends(tmp_path, monkeypatch, language, code, expected):
    monkeypatch.chdir(tmp_path)
    tests = Path("problems/1/tests")
    tests.mkdir(parents=True)
    for i in range(1, 3):
        (tests / f"{i}.in").write_text(f"{i}\n")
        (tests / f"{i}.out").write_text(f"{i+1}\n")
    result, detail, _, _ = judge.judge_code(1, code, language, 2, 512)
    assert result == expected, detail
    if expected == "AC":
        status, output, err, _, _ = judge.run_custom(language, code, "7\n", 5, 512)
        assert (status, output.strip()) == ("OK", "8"), err


def test_isolate_uses_trusted_metadata_and_distinguishes_oom(tmp_path, monkeypatch):
    from app import judge_isolate

    metadata = tmp_path / "run.meta"

    def sandbox(args, data, timeout, **kwargs):
        assert "--cg" in args
        assert data == b"4"
        metadata.write_text("status:SG\ncg-oom-killed:1\ntime:0.006\ntime-wall:0.017\ncg-mem:8192\n")
        return subprocess.CompletedProcess(args, 1, b"", b"sandbox diagnostic")

    monkeypatch.setattr(judge_isolate, "bounded_run", sandbox)
    result = judge_isolate._run(["isolate", "--cg"], metadata, ["/box/main"], b"4", 1, 8, [])
    assert result.oom_killed
    assert not result.timed_out
    assert result.memory_kb == 8192
    assert result.runtime_ms == 6
    assert result.wall_ms == 17


def test_classroom_batch_sizes(monkeypatch, capsys):
    from tools import benchmark_judge as tool
    calls = []

    def measure(root, backend, count, workers, box):
        assert (Path(root) / "problems/1/tests/8.out").read_text() == "9\n"
        calls.append((backend, count, workers, box))
        return 2, 1, .5, 1.5

    monkeypatch.setattr(tool, "benchmark", measure)
    monkeypatch.setattr(sys, "argv", ["benchmark_judge", "--classroom", "--workers", "1"])
    tool.main()
    assert calls == [("isolate", n, 1, 20) for n in (10, 30, 50)]
    assert "25.00" in capsys.readouterr().out


@pytest.mark.parametrize("cpu,wall,status,expected", [
    ("0.500", "1.800", "", "AC"), ("1.001", "1.100", "", "TLE"),
    ("0.010", "5.010", "", "TLE"), ("0.010", "4.999", "TO", "TLE"),
    ("1.000", "1.001", "", "AC"),
])
def test_separate_clocks(tmp_path, monkeypatch, cpu, wall, status, expected):
    from app import judge_isolate
    path = tmp_path / "meta"

    def sandbox(args, data, timeout, **kwargs):
        assert "--time=1" in args and "--wall-time=5" in args and timeout == 20
        path.write_text(f"time:{cpu}\ntime-wall:{wall}\nstatus:{status}\ncg-mem:20\n")
        return subprocess.CompletedProcess(args, 0, b"ok", b"")

    monkeypatch.setattr(judge_isolate, "bounded_run", sandbox)
    samples = []
    def run(_):
        return judge_isolate._run(["isolate"], path, ["x"], b"", 1, 512, [])
    result, _, total, kb = judge._judge_tests([("", "ok")] * 3, run, 1, samples)
    assert result == expected
    count = 3 if result == "AC" else 1
    assert samples == [(round(float(cpu)*1000), round(float(wall)*1000), 20)] * count
    assert total == samples[0][0] * count and kb == 20


def test_missing_cpu_is_system_failure_and_compile_keeps_wall_cap(tmp_path, monkeypatch):
    from app import judge_isolate
    path = tmp_path / "meta"

    def sandbox(args, data, timeout, **kwargs):
        assert not any(s.startswith("--time=") for s in args)
        assert "--wall-time=90" in args and timeout == 105
        path.write_text("time-wall:0.030\ncg-mem:1024\n")
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(judge_isolate, "bounded_run", sandbox)
    assert judge_isolate._run(["isolate"], path, ["cc"], b"", 90, 512, [], compiling=True).phase == "system"


@pytest.mark.skipif(os.getenv("OJ_TEST_ISOLATE") != "1", reason="Requires Isolate")
def test_native_waiting_and_wall_guard():
    samples = []
    result = judge.judge_cases([("", "ok")], "import time; time.sleep(1.2); print('ok')",
                               "python", 1, 512, measurements=samples)
    assert result[0] == "AC", result
    assert samples[0][0] < 1000 < samples[0][1]
    assert judge.run_custom("python", "import time; time.sleep(30)", "", 1, 512)[0] == "TLE"


def test_repeat_benchmark_keeps_workload_fixed(monkeypatch, capsys):
    from tools import benchmark_judge as tool
    runs = []
    def measured(cases, code, language, seconds, memory, *, measurements):
        runs.append((cases, code, language, os.environ["OJ_ISOLATE_BOX_ID"]))
        measurements.extend([(6, 25, 120), (2, 12, 75)])
        return "AC", "", 8, 120
    monkeypatch.setenv("OJ_ISOLATE_BOX_ID", "19")
    monkeypatch.setattr(tool, "judge_cases", measured)
    monkeypatch.setattr(sys, "argv", ["benchmark", "--repeat", "3", "--language", "java", "--cases", "2"])
    tool.main()
    assert runs == [([("1\n", "2\n"), ("2\n", "3\n")], tool.PROGRAMS["java"], "java", "20")] * 3
    assert os.environ["OJ_ISOLATE_BOX_ID"] == "19"
    output = capsys.readouterr().out
    assert "peak CPU (ms): first=6" in output and "total wall (ms): first=37" in output
