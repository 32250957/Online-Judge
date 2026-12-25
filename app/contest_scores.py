"""Contest rankings, freeze rules and exports."""
import io
import re
import time
import zipfile
from datetime import datetime, timedelta
from fastapi.responses import StreamingResponse
from sqlalchemy import case, func
from sqlalchemy.orm import Session, joinedload
from typing import Optional
from app import calendar_kst
from app.accounts import csv_display_username
from app.languages import normalize_language
from app.models import Contest, ContestProblem, Submission, User
from app.time_utils import local_to_utc, utc_naive


RANKING_CACHE_TTL_SECONDS = 5


RANKING_CACHE: dict[tuple[int, str], dict] = {}


def get_attempt_count_until_ac(db: Session, user_id: int, problem_id: int, contest_id: int | None):
    query = db.query(Submission).filter(Submission.user_id == user_id, Submission.problem_id == problem_id)
    query = query.filter(Submission.contest_id.is_(None) if contest_id is None else Submission.contest_id == contest_id)
    count = 0
    for submission in query.order_by(Submission.id.asc()).all():
        count += 1
        if submission.result == "AC":
            return count
    return count


def _contest_ranking_signature(db: Session, contest_id: int) -> tuple:
    count_value, max_id_value, done_count_value = db.query(
        func.count(Submission.id),
        func.coalesce(func.max(Submission.id), 0),
        func.sum(case((Submission.judge_status.in_(["DONE", "FAILED"]), 1), else_=0)),
    ).filter(Submission.contest_id == contest_id).one()
    problem_signature = tuple(
        (link.problem_id, link.order_index, link.label, bool(link.exclude_from_ranking), int(link.score or 0))
        for link in db.query(ContestProblem)
        .filter(ContestProblem.contest_id == contest_id)
        .order_by(ContestProblem.order_index.asc(), ContestProblem.problem_id.asc())
        .all()
    )
    contest = db.query(Contest).filter(Contest.id == contest_id).first()
    return (
        int(count_value or 0),
        int(max_id_value or 0),
        int(done_count_value or 0),
        contest.start_time,
        bool(getattr(contest, "score_enabled", False)),
        bool(getattr(contest, "scoreboard_freeze_enabled", False)),
        int(getattr(contest, "scoreboard_freeze_minutes", 0) or 0),
        problem_signature,
    )


def _hydrate_cached_rankings(db: Session, cached_rows: list[dict]) -> list[dict]:
    user_ids = [row.get("user_id") for row in cached_rows if row.get("user_id") is not None]
    users = {user.id: user for user in db.query(User).filter(User.id.in_(user_ids)).all()} if user_ids else {}
    hydrated = []
    for row in cached_rows:
        copied = dict(row)
        copied["user"] = users.get(row.get("user_id"))
        copied["solved_problems"] = set(row.get("solved_problem_ids", []))
        copied["best_ac"] = row.get("best_ac", {})
        copied["cells"] = row.get("cells", {})
        hydrated.append(copied)
    return hydrated


def contest_elapsed_minutes(contest: Contest, submitted_at: datetime | None) -> int:
    if submitted_at is None:
        return 0
    seconds = (utc_naive(submitted_at) - local_to_utc(contest.start_time)).total_seconds()
    return max(0, int(seconds // 60))


def contest_freeze_start_time(contest: Contest) -> datetime | None:
    if not getattr(contest, "scoreboard_freeze_enabled", False):
        return None
    minutes = int(getattr(contest, "scoreboard_freeze_minutes", 0) or 0)
    if minutes <= 0:
        return None
    return contest.end_time - timedelta(minutes=minutes)


def contest_scoreboard_frozen_now(contest: Contest) -> bool:
    freeze_start = contest_freeze_start_time(contest)
    current = calendar_kst.now()
    return bool(freeze_start is not None and contest.start_time <= current < contest.end_time and current >= freeze_start)


def scoreboard_freeze_cutoff_for_user(user: Optional[User], contest: Contest) -> datetime | None:
    if user and user.is_admin:
        return None
    if not contest_scoreboard_frozen_now(contest):
        return None
    return contest_freeze_start_time(contest)


def build_contest_rankings(db: Session, contest: Contest, freeze_cutoff: datetime | None = None) -> list[dict]:
    links = [link for link in contest.problem_links if not link.exclude_from_ranking]
    links.sort(key=lambda link: (link.order_index, link.problem_id))
    if not links:
        return []

    signature = _contest_ranking_signature(db, contest.id)
    cache_key = (contest.id, freeze_cutoff.isoformat() if freeze_cutoff else "live")
    cached = RANKING_CACHE.get(cache_key)
    current_ts = time.time()
    if cached and cached.get("signature") == signature and current_ts - cached.get("created_ts", 0) <= RANKING_CACHE_TTL_SECONDS:
        return _hydrate_cached_rankings(db, cached.get("rows", []))

    link_by_problem_id = {link.problem_id: link for link in links}
    score_mode = bool(getattr(contest, "score_enabled", False))
    final_pending_results = {"WAITING", "PENDING", "JUDGING"}
    submissions_query = (
        db.query(Submission)
        .options(joinedload(Submission.user))
        .filter(Submission.contest_id == contest.id)
    )
    if freeze_cutoff is not None:
        submissions_query = submissions_query.filter(Submission.created_at < local_to_utc(freeze_cutoff))
    submissions = submissions_query.order_by(Submission.created_at.asc(), Submission.id.asc()).all()
    by_user: dict[int, dict] = {}
    first_solved = set()
    for submission in submissions:
        if submission.user_id is None or submission.problem_id not in link_by_problem_id:
            continue
        row = by_user.setdefault(submission.user_id, {
            "user": submission.user,
            "user_id": submission.user_id,
            "solved_problems": set(),
            "wrong_before_ac": {link.problem_id: 0 for link in links},
            "cells": {link.problem_id: "" for link in links},
            "penalty": 0,
            "last_ac_time": 0,
            "total_score": 0,
            "best_ac": {},
            "first": [],
        })
        if submission.problem_id in row["solved_problems"]:
            continue
        if submission.result == "AC":
            ac_time = contest_elapsed_minutes(contest, submission.created_at)
            wrong = row["wrong_before_ac"].get(submission.problem_id, 0)
            link = link_by_problem_id[submission.problem_id]
            if submission.problem_id not in first_solved:
                row["first"].append(submission.problem_id)
                first_solved.add(submission.problem_id)
            row["solved_problems"].add(submission.problem_id)
            row["penalty"] += ac_time + wrong * 20
            row["last_ac_time"] = max(row["last_ac_time"], ac_time)
            row["total_score"] += int(link.score or 0)
            row["cells"][submission.problem_id] = "+" if wrong == 0 else f"+{wrong}"
            row["best_ac"][submission.problem_id] = (ac_time, wrong, submission.id)
        elif submission.result not in final_pending_results | {"SE", "CE"}:
            row["wrong_before_ac"][submission.problem_id] = row["wrong_before_ac"].get(submission.problem_id, 0) + 1
            row["cells"][submission.problem_id] = f"-{row['wrong_before_ac'][submission.problem_id]}"

    rankings = []
    for row in by_user.values():
        row["solved_count"] = len(row["solved_problems"])
        row["wrong_count"] = sum(row["wrong_before_ac"].values())
        # 기존 템플릿/CSV 호환을 위해 필드는 남기되, ICPC식 순위에는 사용하지 않는다.
        row["runtime_ms"] = 0
        row["memory_kb"] = 0
        rankings.append(row)

    if score_mode:
        rankings.sort(key=lambda item: (
            -item["total_score"],
            item["penalty"],
            -item["solved_count"],
            item["last_ac_time"],
            item["user"].username if item["user"] else "",
        ))
    else:
        rankings.sort(key=lambda item: (
            -item["solved_count"],
            item["penalty"],
            item["last_ac_time"],
            item["user"].username if item["user"] else "",
        ))
    for rank, row in enumerate(rankings, start=1):
        row["rank"] = rank

    cache_rows = []
    for row in rankings:
        cache_rows.append({
            "rank": row["rank"],
            "first": row["first"],
            "user_id": row["user_id"],
            "solved_problem_ids": sorted(row["solved_problems"]),
            "wrong_count": row["wrong_count"],
            "runtime_ms": row["runtime_ms"],
            "memory_kb": row["memory_kb"],
            "solved_count": row["solved_count"],
            "total_score": row["total_score"],
            "penalty": row["penalty"],
            "last_ac_time": row["last_ac_time"],
            "cells": {str(k): v for k, v in row["cells"].items()},
            "best_ac": {str(k): list(v) for k, v in row["best_ac"].items()},
        })
    RANKING_CACHE[cache_key] = {"signature": signature, "created_ts": current_ts, "rows": cache_rows}
    return rankings


def build_contest_score_rows(db: Session, contest: Contest) -> list[list]:
    links = [link for link in contest.problem_links if not link.exclude_from_ranking]
    links.sort(key=lambda link: (link.order_index, link.problem_id))
    if not links:
        return [["message"], ["순위에 반영되는 문제가 없습니다."]]

    header = ["rank", "username", "full_name", "student_id"]
    if getattr(contest, "score_enabled", False):
        header.append("total_score")
    header += ["solved_count", "penalty"] + [f"{link.label}({int(link.score or 0)}점)" for link in links]

    rows = [header]
    for row in build_contest_rankings(db, contest):
        submitter = row.get("user")
        body = [
            row["rank"],
            csv_display_username(submitter),
            "" if getattr(submitter, "is_deleted", False) else getattr(submitter, "full_name", ""),
            "" if getattr(submitter, "is_deleted", False) else getattr(submitter, "student_id", ""),
        ]
        if getattr(contest, "score_enabled", False):
            body.append(row.get("total_score", 0))
        body += [row.get("solved_count", 0), row.get("penalty", 0)]
        body += [row.get("cells", {}).get(link.problem_id, row.get("cells", {}).get(str(link.problem_id), "")) for link in links]
        rows.append(body)
    return rows


def safe_filename(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value or "unknown").strip("_") or "unknown"


def extension_for_language(language: str) -> str:
    return {
        "python": "py",
        "c": "c",
        "cpp": "cpp",
        "java": "java",
    }.get(normalize_language(language), "txt")


def build_final_code_zip(contest: Contest, db: Session) -> io.BytesIO:
    links = sorted(contest.problem_links, key=lambda link: (link.order_index, link.problem_id))
    link_by_problem_id = {link.problem_id: link for link in links}
    latest: dict[tuple[int, int], Submission] = {}
    submissions = db.query(Submission).filter(Submission.contest_id == contest.id).order_by(Submission.id.asc()).all()
    for submission in submissions:
        if submission.user_id is None or submission.problem_id not in link_by_problem_id:
            continue
        latest[(submission.user_id, submission.problem_id)] = submission
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        if not latest:
            zf.writestr("README.txt", "제출 코드가 없습니다.\n")
        for (user_id, problem_id), submission in sorted(latest.items(), key=lambda item: (csv_display_username(item[1].user) if item[1].user else "", link_by_problem_id[item[0][1]].order_index)):
            username = safe_filename(csv_display_username(submission.user) if submission.user else f"user_{user_id}")
            link = link_by_problem_id[problem_id]
            ext = extension_for_language(submission.language)
            filename = f"{username}/{link.label}_{problem_id}_submission_{submission.id}_{submission.result}.{ext}"
            zf.writestr(filename, submission.code or "")
    buffer.seek(0)
    return buffer


def zip_response(filename: str, buffer: io.BytesIO) -> StreamingResponse:
    return StreamingResponse(buffer, media_type="application/zip", headers={"Content-Disposition": f"attachment; filename={filename}"})
