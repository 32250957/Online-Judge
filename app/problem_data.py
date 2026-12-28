"""Problem statements, testcase files and language limits."""
import json
import re
from fastapi import HTTPException
from pathlib import Path
from sqlalchemy.orm import Session
from app.cases import case_lock
from app.languages import (
    SUPPORTED_LANGUAGES, effective_time_limit_for_language, language_label,
    normalize_language,
)
from app.models import AlgorithmTag, Problem, ProblemExample, ProblemHint, ProblemNote


def active_algorithm_tags(db: Session):
    return db.query(AlgorithmTag).filter(AlgorithmTag.is_active == True).order_by(AlgorithmTag.order_index.asc(), AlgorithmTag.name.asc(), AlgorithmTag.id.asc()).all()  # noqa: E712


def normalize_algorithm_tag_key(value: str) -> str:
    key = re.sub(r"[^a-z0-9_]+", "_", value.strip().lower())
    key = re.sub(r"_+", "_", key).strip("_")
    return key[:80]


def selected_algorithm_tags(db: Session, keys: list[str] | None) -> str:
    if not keys:
        return ""
    requested = []
    seen = set()
    for key in keys:
        normalized = normalize_algorithm_tag_key(str(key))
        if normalized and normalized not in seen:
            requested.append(normalized)
            seen.add(normalized)
    if not requested:
        return ""
    valid = {tag.key for tag in active_algorithm_tags(db)}
    return ",".join([key for key in requested if key in valid])


def problem_tag_keys(problem: Problem | None) -> set[str]:
    if problem is None or not getattr(problem, "tags", ""):
        return set()
    return {normalize_algorithm_tag_key(item) for item in problem.tags.split(",") if normalize_algorithm_tag_key(item)}


def problem_tag_names(db: Session, problem: Problem | None) -> list[str]:
    keys = problem_tag_keys(problem)
    if not keys:
        return []
    rows = db.query(AlgorithmTag).filter(AlgorithmTag.key.in_(keys)).order_by(AlgorithmTag.order_index.asc(), AlgorithmTag.name.asc()).all()
    name_by_key = {tag.key: tag.name for tag in rows}
    return [name_by_key.get(key, key) for key in (problem.tags or "").split(",") if normalize_algorithm_tag_key(key) in keys]


def problem_tag_display_map(db: Session, problems: list[Problem]) -> dict[int, str]:
    all_keys: set[str] = set()
    for problem in problems:
        all_keys.update(problem_tag_keys(problem))
    if not all_keys:
        return {problem.id: "-" for problem in problems}
    rows = db.query(AlgorithmTag).filter(AlgorithmTag.key.in_(all_keys)).order_by(AlgorithmTag.order_index.asc(), AlgorithmTag.name.asc()).all()
    name_by_key = {tag.key: tag.name for tag in rows}
    result: dict[int, str] = {}
    for problem in problems:
        names = []
        for raw_key in (problem.tags or "").split(","):
            key = normalize_algorithm_tag_key(raw_key)
            if key:
                names.append(name_by_key.get(key, raw_key.strip()))
        result[problem.id] = ", ".join(names) if names else "-"
    return result


def problem_form_context(db: Session, **kwargs) -> dict:
    ctx = dict(kwargs)
    ctx.setdefault("algorithm_tags", active_algorithm_tags(db))
    ctx.setdefault("selected_tag_keys", problem_tag_keys(ctx.get("problem")))
    return ctx


def problem_dir(problem_id: int) -> Path:
    return Path("problems") / str(problem_id)


def read_problem_tests(problem_id: int) -> tuple[str, str]:
    tests_dir = problem_dir(problem_id) / "tests"
    inputs, outputs = [], []
    for input_path in sorted(tests_dir.glob("*.in"), key=lambda p: int(p.stem) if p.stem.isdigit() else p.stem):
        output_path = input_path.with_suffix(".out")
        inputs.append(input_path.read_text(encoding="utf-8").rstrip("\n"))
        outputs.append(output_path.read_text(encoding="utf-8").rstrip("\n") if output_path.exists() else "")
    return "\n---\n".join(inputs), "\n---\n".join(outputs)


def read_problem_testcases(problem_id: int) -> list[dict]:
    """Return test cases as editable rows from problems/<id>/tests/*.in/out."""
    tests_dir = problem_dir(problem_id) / "tests"
    cases = []
    for input_path in sorted(tests_dir.glob("*.in"), key=lambda p: int(p.stem) if p.stem.isdigit() else p.stem):
        output_path = input_path.with_suffix(".out")
        cases.append({
            "index": len(cases) + 1,
            "stem": input_path.stem,
            "input": input_path.read_text(encoding="utf-8").rstrip("\n"),
            "output": output_path.read_text(encoding="utf-8").rstrip("\n") if output_path.exists() else "",
        })
    return cases


def write_problem_testcases(problem_id: int, cases: list[tuple[str, str]]) -> None:
    tests_dir = problem_dir(problem_id) / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    if not cases:
        raise ValueError("테스트 케이스는 1개 이상 필요합니다.")
    with case_lock(tests_dir, write=True):
        for old_file in tests_dir.glob("*"):
            old_file.unlink()
        for index, (input_data, output_data) in enumerate(cases, start=1):
            (tests_dir / f"{index}.in").write_text(input_data + "\n" if input_data else "", encoding="utf-8")
            (tests_dir / f"{index}.out").write_text((output_data or "") + "\n", encoding="utf-8")


def append_problem_testcase(problem_id: int, input_data: str, output_data: str) -> None:
    cases = [(case["input"], case["output"]) for case in read_problem_testcases(problem_id)]
    cases.append((input_data, output_data))
    write_problem_testcases(problem_id, cases)


def update_problem_testcase(problem_id: int, case_index: int, input_data: str, output_data: str) -> None:
    cases = [(case["input"], case["output"]) for case in read_problem_testcases(problem_id)]
    if case_index < 1 or case_index > len(cases):
        raise ValueError("존재하지 않는 테스트케이스입니다.")
    cases[case_index - 1] = (input_data, output_data)
    write_problem_testcases(problem_id, cases)


def delete_problem_testcase(problem_id: int, case_index: int) -> None:
    cases = [(case["input"], case["output"]) for case in read_problem_testcases(problem_id)]
    if case_index < 1 or case_index > len(cases):
        raise ValueError("존재하지 않는 테스트케이스입니다.")
    del cases[case_index - 1]
    write_problem_testcases(problem_id, cases)


def split_blocks(text: str) -> list[str]:
    """--- 줄을 기준으로 입력 블록을 나눈다.
    Windows CRLF, 앞뒤 공백이 있는 구분선도 처리한다.
    예: "1 2\r\n---\r\n10 20" -> ["1 2", "10 20"]
    """
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"(?m)^\s*---\s*$", normalized)
    return [block.strip("\n") for block in blocks if block.strip("\n") != ""]


def parse_io_pairs(inputs: str, outputs: str, *, examples: bool = False) -> list[tuple[str, str]]:
    """Keep the position of every input, including EOF-only cases."""
    def blocks(text: str) -> list[str]:
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        # Only horizontal whitespace may surround the separator. Never consume another line.
        return [part.strip("\n") for part in re.split(r"(?m)^[ \t]*---[ \t]*$", normalized)]

    if not inputs.strip("\r\n") and not outputs.strip("\r\n"):
        if examples:
            return []
        raise ValueError("테스트 케이스는 1개 이상 필요합니다.")
    left, right = blocks(inputs), blocks(outputs)
    label = "예제" if examples else "테스트 케이스"
    if len(left) != len(right):
        raise ValueError(f"{label} 입력 수와 출력 수가 다릅니다. (입력 {len(left)}개, 출력 {len(right)}개)")
    for index, output in enumerate(right, 1):
        if not output:
            raise ValueError(f"{index}번째 {label} 출력이 비어 있습니다.")
    return list(zip(left, right))


def read_problem_examples(problem: Problem) -> tuple[str, str]:
    if not problem or not getattr(problem, "examples", None):
        return "", ""
    return "\n---\n".join(example.input_text for example in problem.examples), "\n---\n".join(example.output_text for example in problem.examples)


def save_problem_examples(db: Session, problem: Problem, pairs: list[tuple[str, str]]) -> None:
    for example in list(problem.examples):
        db.delete(example)
    for index, (input_text, output_text) in enumerate(pairs):
        db.add(ProblemExample(problem_id=problem.id, input_text=input_text, output_text=output_text, order_index=index))


def read_problem_notes(problem: Problem) -> str:
    if not problem or not getattr(problem, "notes", None):
        return ""
    return "\n---\n".join(note.content for note in problem.notes)


def read_problem_hints(problem: Problem) -> str:
    if not problem or not getattr(problem, "hints", None):
        return ""
    return "\n---\n".join(hint.content for hint in problem.hints)


def save_problem_notes_and_hints(db: Session, problem: Problem, notes_text: str, hints_text: str) -> None:
    for note in list(problem.notes):
        db.delete(note)
    for hint in list(problem.hints):
        db.delete(hint)

    for index, content in enumerate(split_blocks(notes_text)):
        if content.strip():
            db.add(ProblemNote(problem_id=problem.id, content=content.strip(), order_index=index))
    for index, content in enumerate(split_blocks(hints_text)):
        if content.strip():
            db.add(ProblemHint(problem_id=problem.id, content=content.strip(), order_index=index))


def clean_problem_title(value: str | None) -> str:
    return re.sub(r"^[\s\u200b\ufeff]+|[\s\u200b\ufeff]+$", "", value or "")


def problem_title(problem: Problem) -> str:
    return clean_problem_title(problem.title) or f"{problem.id}번 문제"


def save_problem_files(problem_id, title, description, input_description, output_description, time_limit, memory_limit, test_inputs, test_outputs, allowed_languages: str = "python,c,cpp,java"):
    p_dir = problem_dir(problem_id)
    # A settings-only edit must leave the original filenames, line endings and empty files intact.
    submitted = tuple(text.replace("\r\n", "\n").replace("\r", "\n") for text in (test_inputs, test_outputs))
    if not submitted[1] or submitted != read_problem_tests(problem_id):
        write_problem_testcases(problem_id, parse_io_pairs(*submitted))
    else:
        status = testcase_status_for_problem(problem_id)
        if not status["ok"]:
            raise ValueError(" / ".join(status["issues"]))

    meta = {
        "id": problem_id,
        "title": title,
        "description": description,
        "input_description": input_description,
        "output_description": output_description,
        "time_limit": time_limit,
        "memory_limit": memory_limit,
        "allowed_languages": allowed_languages,
    }
    (p_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def validate_submission_payload(language: str, code: str) -> None:
    language = normalize_language(language)
    if language not in SUPPORTED_LANGUAGES:
        raise HTTPException(status_code=400, detail="지원하지 않는 언어입니다.")
    if len(code.encode("utf-8")) > 65536:
        raise HTTPException(status_code=400, detail="제출 코드가 너무 큽니다. 현재 제한은 64KB입니다.")


def parse_allowed_languages(raw: str | None) -> list[str]:
    values: list[str] = []
    for token in re.split(r"[\s,]+", raw or ""):
        lang = normalize_language(token)
        if lang in SUPPORTED_LANGUAGES and lang not in values:
            values.append(lang)
    return values or ["python"]


def language_options_for_problem(problem: Problem) -> list[dict]:
    allowed = set(parse_allowed_languages(getattr(problem, "allowed_languages", "python")))
    return [{"value": key, "label": language_label(key)} for key in SUPPORTED_LANGUAGES if key in allowed]


def problem_effective_time_limit(problem: Problem, language: str) -> int:
    return effective_time_limit_for_language(
        getattr(problem, "time_limit", 2),
        language,
        getattr(problem, "python_time_limit", None),
        getattr(problem, "c_time_limit", None),
        getattr(problem, "cpp_time_limit", None),
        getattr(problem, "java_time_limit", None),
    )


def language_time_limit_summary(problem: Problem) -> str:
    parts = []
    for lang in ["python", "c", "cpp", "java"]:
        if lang in set(parse_allowed_languages(getattr(problem, "allowed_languages", "python"))):
            parts.append(f"{language_label(lang)} {problem_effective_time_limit(problem, lang)}초")
    return ", ".join(parts) if parts else "-"


def optional_time_limit(value) -> int | None:
    try:
        if value is None or str(value).strip() == "":
            return None
        v = int(value)
    except (TypeError, ValueError):
        return None
    return max(1, min(60, v))


def allowed_language_labels(problem: Problem) -> str:
    return ", ".join(language_label(lang) for lang in parse_allowed_languages(getattr(problem, "allowed_languages", "python")))


def testcase_status_for_problem(problem_id: int) -> dict:
    tests_dir = problem_dir(problem_id) / "tests"
    input_files = sorted(tests_dir.glob("*.in")) if tests_dir.exists() else []
    output_files = sorted(tests_dir.glob("*.out")) if tests_dir.exists() else []
    missing_outputs = [path.name for path in input_files if not path.with_suffix(".out").exists()]
    missing_inputs = [path.name for path in output_files if not path.with_suffix(".in").exists()]
    empty_outputs = [path.name for path in output_files if path.exists() and path.stat().st_size == 0]
    issues = []
    if not tests_dir.exists():
        issues.append("tests 폴더 없음")
    if tests_dir.exists() and not input_files:
        issues.append("입력 테스트케이스 없음")
    if missing_outputs:
        issues.append("출력 파일 누락: " + ", ".join(missing_outputs[:5]))
    if missing_inputs:
        issues.append("입력 파일 누락: " + ", ".join(missing_inputs[:5]))
    if empty_outputs:
        issues.append("빈 출력 파일: " + ", ".join(empty_outputs[:5]))
    return {
        "input_count": len(input_files),
        "output_count": len(output_files),
        "pair_count": len([path for path in input_files if path.with_suffix(".out").exists()]),
        "missing_inputs": missing_inputs,
        "missing_outputs": missing_outputs,
        "empty_outputs": empty_outputs,
        "issues": issues,
        "ok": not issues,
    }


def problem_status_badges(problem: Problem) -> list[dict]:
    badges = []
    badges.append({"label": "공개" if problem.is_public else "비공개", "kind": "ok" if problem.is_public else "danger"})
    badges.append({"label": "제출 가능" if problem.is_judge_ready else "채점 준비 중", "kind": "ok" if problem.is_judge_ready else "danger"})
    if problem.is_contest_only:
        badges.append({"label": "대회 전용", "kind": "danger"})
    if getattr(problem, "origin_type", "regular") == "group_contest":
        badges.append({"label": "그룹 대회 문제", "kind": "info"})
    if getattr(problem, "force_private_submission", False):
        badges.append({"label": "코드 비공개", "kind": "info"})
    if getattr(problem, "review_status", "none") == "review_pending":
        badges.append({"label": "공개 검토 요청", "kind": "danger"})
    tc = testcase_status_for_problem(problem.id)
    badges.append({"label": f"테케 {tc['pair_count']}개" if tc["ok"] else "테케 점검 필요", "kind": "ok" if tc["ok"] else "danger"})
    return badges


def language_allowed_for_problem(problem: Problem, language: str) -> bool:
    return normalize_language(language) in set(parse_allowed_languages(getattr(problem, "allowed_languages", "python")))
