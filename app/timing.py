"""Timing reports. Only aggregates belong in the public submission API."""
import json
from statistics import median

from fastapi import HTTPException
from sqlalchemy.orm import load_only

from app.languages import SUPPORTED_LANGUAGES
from app.models import JudgeJob, Submission
from app.permissions import visible_submissions_query


def previous_accepted(db, user, sub):
    if (not user or user.id != sub.user_id or sub.result != "AC"
            or sub.cpu_peak_ms is None or sub.judge_status != "DONE"):
        return None
    return (visible_submissions_query(db, user)
            .options(load_only(Submission.id, Submission.runtime_ms, Submission.cpu_peak_ms, Submission.memory_kb))
            .filter(Submission.user_id == user.id, Submission.id < sub.id,
                    Submission.problem_id == sub.problem_id, Submission.language == sub.language,
                    Submission.contest_id == sub.contest_id, Submission.practice_id == sub.practice_id,
                    Submission.judge_status == "DONE", Submission.result == "AC",
                    Submission.cpu_peak_ms.isnot(None))
            .order_by(Submission.id.desc()).first())


def _number(args, name, default=None):
    raw = args.get(name, "").strip()
    if not raw:
        return default
    if not (raw.isascii() and raw.isdecimal() and len(raw) <= 10 and 0 < int(raw) <= 2147483647):
        raise HTTPException(400, "번호를 확인해 주세요.")
    return int(raw)


def _summary(row, data):
    measured = [case for case in data["cases"] if case is not None]
    return dict(job=row.id, sid=row.submission_id, language=row.language, pid=row.problem_id,
                worker=row.worker_name, finished=row.finished_at, kind=row.job_type,
                result=data["verdict"], executed=len(data["cases"]), count=data["count"],
                peak=max((case[0] for case in measured), default=None),
                cpu=sum(case[0] for case in measured), wall=sum(case[1] for case in measured),
                memory=max((case[2] for case in measured), default=None))


def report(db, args):
    pid = _number(args, "problem")
    sid = _number(args, "submission")
    job = _number(args, "job")
    lang = args.get("lang", "")
    if lang and lang not in SUPPORTED_LANGUAGES:
        raise HTTPException(400, "언어를 확인해 주세요.")
    query = (db.query(JudgeJob.id, JudgeJob.submission_id, JudgeJob.worker_name,
                      JudgeJob.finished_at, JudgeJob.job_type, JudgeJob.timing_json,
                      Submission.language, Submission.problem_id)
             .join(Submission, Submission.id == JudgeJob.submission_id)
             .filter(JudgeJob.timing_json.isnot(None)))
    if job:
        row = query.filter(JudgeJob.id == job).first()
        if not row:
            raise HTTPException(404, "측정 기록이 없습니다.")
        data = json.loads(row.timing_json)
        cases = data["cases"]
        pages = (len(cases) + 99) // 100
        page = min(pages, _number(args, "page", 1))
        start = (page - 1) * 100
        return dict(item=_summary(row, data), cpu_limit=data["cpu_limit"], wall_limit=data["wall_limit"],
                    samples=list(enumerate(cases[start:start+100], start+1)), page=page, case_pages=pages)
    if pid:
        query = query.filter(Submission.problem_id == pid)
    if sid:
        query = query.filter(Submission.id == sid)
    if lang:
        query = query.filter(Submission.language == lang)
    rows = [_summary(row, json.loads(row.timing_json))
            for row in query.order_by(JudgeJob.id.desc()).limit(100).yield_per(10)]
    peaks = [r["peak"] for r in rows if r["result"] == "AC" and r["peak"] is not None]
    return dict(rows=rows, pid=pid, sid=sid, lang=lang, languages=SUPPORTED_LANGUAGES,
                median_peak=median(peaks) if peaks else None, accepted=len(peaks),
                timeouts=sum(r["result"] == "TLE" for r in rows))
