"""Measure an Isolate batch on one host."""

from __future__ import annotations

import argparse
import concurrent.futures
import math
import os
import statistics
import tempfile
import time
from pathlib import Path

from app.judge import judge_cases, judge_code


PROGRAMS = {
    "python": "print(int(input()) + 1)",
    "c": '#include <stdio.h>\nint main(){int n; if(scanf("%d", &n)!=1)return 1; printf("%d\\n", n+1);}',
    "cpp": "#include <iostream>\nint main(){int n; std::cin>>n; std::cout<<n+1;}",
    "java": "public class Main { public static void main(String[] args) { "
            "System.out.println(new java.util.Scanner(System.in).nextInt()+1); } }",
}


def run_worker(workdir, backend, box_id, languages, queued_at):
    os.chdir(workdir)
    os.environ["OJ_ISOLATE_BOX_ID"] = str(box_id)
    timings = []
    for language in languages:
        started = time.monotonic()
        result, detail, _, _ = judge_code(1, PROGRAMS[language], language, 2, 512)
        finished = time.monotonic()
        if result != "AC":
            raise RuntimeError(f"{backend}, {language}: {result} · {detail}")
        timings.append((started - queued_at, finished - started, finished - queued_at))
    return timings


def percentile_95(values):
    ranked = sorted(values)
    return ranked[math.ceil(0.95 * len(ranked)) - 1]


def benchmark(workdir, backend, count, workers, box_id):
    languages = list(PROGRAMS)
    work = [languages[i % len(languages)] for i in range(count)]
    start = time.monotonic()
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as pool:
        jobs = [pool.submit(run_worker, workdir, backend, box_id + slot, work[slot::workers], start)
                for slot in range(workers)]
        rows = [row for job in jobs for row in job.result()]
    queue, judge, total = zip(*rows)
    return time.monotonic() - start, percentile_95(queue), percentile_95(judge), percentile_95(total)


def repeat_program(language, repeats, count, box_id):
    """Keep the workload constant and report startup-inclusive per-case CPU and wall clocks."""
    cases = [(f"{n}\n", f"{n + 1}\n") for n in range(1, count + 1)]
    series = {"peak CPU": [], "total CPU": [], "total wall": []}
    previous = os.environ.get("OJ_ISOLATE_BOX_ID")
    try:
        os.environ["OJ_ISOLATE_BOX_ID"] = str(box_id)
        for _ in range(repeats):
            samples = []
            verdict, detail, total, _ = judge_cases(cases, PROGRAMS[language], language, 2, 512,
                                                     measurements=samples)
            if verdict != "AC":
                raise RuntimeError(f"{language}: {verdict} · {detail}")
            series["peak CPU"].append(max(row[0] for row in samples))
            series["total CPU"].append(total)
            series["total wall"].append(sum(row[1] for row in samples))
    finally:
        if previous is None:
            os.environ.pop("OJ_ISOLATE_BOX_ID", None)
        else:
            os.environ["OJ_ISOLATE_BOX_ID"] = previous
    for name, values in series.items():
        print(f"{language} {name} (ms): first={values[0]} min={min(values)} "
              f"median={statistics.median(values)} p95={percentile_95(values)} max={max(values)}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sizes = parser.add_mutually_exclusive_group()
    sizes.add_argument("--submissions", type=int, default=36)
    sizes.add_argument("--classroom", action="store_true", help="Compare 10, 30 and 50 queued submissions")
    sizes.add_argument("--repeat", type=int, help="Sequential runs per language, with CPU and wall statistics")
    parser.add_argument("--language", choices=list(PROGRAMS), help="Select a language for --repeat")
    parser.add_argument("--cases", type=int, default=8)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--box-id", type=int, default=20, help="First of the reserved Isolate box IDs")
    args = parser.parse_args()
    if not 1 <= args.cases <= 10000 or args.box_id < 0:
        parser.error("Use 1 to 10,000 cases and a nonnegative box ID.")
    if args.repeat is not None:
        if args.repeat < 2:
            parser.error("Use at least two runs for --repeat.")
        for language in ([args.language] if args.language else PROGRAMS):
            repeat_program(language, args.repeat, args.cases, args.box_id)
        return
    if args.language:
        parser.error("--language requires --repeat.")
    batches = [10, 30, 50] if args.classroom else [args.submissions]
    if not 1 <= args.workers <= min(batches) or args.cases < 1 or args.box_id < 0:
        parser.error("Use positive submission and case counts, 1 to submissions workers, and a nonnegative box ID.")

    with tempfile.TemporaryDirectory(prefix="oj-benchmark-") as workdir:
        tests = Path(workdir) / "problems/1/tests"
        tests.mkdir(parents=True)
        for i in range(1, args.cases + 1):
            (tests / f"{i}.in").write_text(f"{i}\n")
            (tests / f"{i}.out").write_text(f"{i+1}\n")
        print(f"{args.cases} cases each, {args.workers} workers. Seconds.", flush=True)
        print("| Submissions | Batch | p95 queue wait | p95 judging | p95 end-to-end | Jobs/s |", flush=True)
        print("| ---: | ---: | ---: | ---: | ---: | ---: |", flush=True)
        for count in batches:
            results = benchmark(workdir, "isolate", count, args.workers, args.box_id)
            print(f"| {count} | " + " | ".join(f"{value:.3f}" for value in results) +
                  f" | {count / results[0]:.2f} |", flush=True)


if __name__ == "__main__":
    main()
