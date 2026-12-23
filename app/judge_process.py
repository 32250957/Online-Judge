from __future__ import annotations

import os
import selectors
import subprocess
import time
from typing import NamedTuple


MAX_OUTPUT_BYTES = max(1024, int(os.getenv("OJ_MAX_OUTPUT_BYTES", str(1024 * 1024))))


class TestRun(NamedTuple):
    return_code: int
    stdout: str = ""
    stderr: str = ""
    runtime_ms: int = 0
    memory_kb: int = 0
    timed_out: bool = False
    oom_killed: bool = False
    phase: str = "run"
    wall_ms: int | None = None


class JudgePreparationError(Exception):
    def __init__(self, result: str, detail: str):
        super().__init__(detail)
        self.result = result


def decode_output(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


class OutputLimitExceeded(Exception):
    pass


def bounded_run(command: list[str], input_data: bytes, timeout: float, *, termination_grace: float = 0):
    """Stream both output pipes with a strict combined cap; never buffer unbounded output."""
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as process:
        stdout, stderr = bytearray(), bytearray()
        pending = memoryview(input_data)
        deadline = time.monotonic() + timeout
        try:
            with selectors.DefaultSelector() as selector:
                for stream in (process.stdout, process.stderr):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ)
                if pending:
                    os.set_blocking(process.stdin.fileno(), False)
                    selector.register(process.stdin, selectors.EVENT_WRITE)
                else:
                    process.stdin.close()
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    for key, _ in selector.select(min(remaining, 0.1)):
                        stream = key.fileobj
                        if stream is process.stdin:
                            try:
                                size = os.write(stream.fileno(), pending[:65536])
                                pending = pending[size:]
                            except BrokenPipeError:
                                pending = pending[len(pending):]
                            except BlockingIOError:
                                continue
                            if not pending:
                                selector.unregister(stream)
                                stream.close()
                            continue
                        try:
                            chunk = os.read(stream.fileno(), 65536)
                        except BlockingIOError:
                            continue
                        if not chunk:
                            selector.unregister(stream)
                            continue
                        if len(stdout) + len(stderr) + len(chunk) > MAX_OUTPUT_BYTES:
                            raise OutputLimitExceeded()
                        (stdout if stream is process.stdout else stderr).extend(chunk)
                process.wait(timeout=max(0.001, deadline - time.monotonic()))
        except BaseException:
            if termination_grace:
                process.terminate()
                try:
                    process.wait(timeout=termination_grace)
                except subprocess.TimeoutExpired:
                    pass
            if process.poll() is None:
                process.kill()
                process.wait()
            raise
        return subprocess.CompletedProcess(command, process.returncode, bytes(stdout), bytes(stderr))
