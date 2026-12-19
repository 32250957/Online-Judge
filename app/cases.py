"""Read a bounded, ordered snapshot under a lock shared by both web processes."""
import fcntl
import os
from contextlib import contextmanager
from pathlib import Path

MAX_TEST_BYTES = 32 * 1024 * 1024


@contextmanager
def case_lock(directory, *, write=False):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def read_cases(problem_id: int):
    directory = Path("problems") / str(problem_id) / "tests"
    with case_lock(directory):
        inputs = {p.stem for p in directory.glob("*.in")}
        outputs = {p.stem for p in directory.glob("*.out")}
        if not inputs or inputs != outputs or len(inputs) > 10000:
            raise ValueError("테스트 입출력 쌍을 확인해 주세요.")
        remaining = MAX_TEST_BYTES
        cases = []
        for stem in sorted(inputs, key=lambda s: (0, int(s), s) if s.isdecimal() else (1, s)):
            pair = []
            for suffix in (".in", ".out"):
                path = directory / (stem + suffix)
                if path.is_symlink() or not path.is_file():
                    raise ValueError("테스트 파일을 확인해 주세요.")
                with path.open("rb") as stream:
                    data = stream.read(remaining + 1)
                remaining -= len(data)
                if remaining < 0:
                    raise ValueError("테스트 데이터가 32 MiB를 초과했습니다.")
                pair.append(data.decode().replace("\r\n", "\n").replace("\r", "\n"))
            cases.append(pair)
        return cases
