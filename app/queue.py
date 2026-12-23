"""Web-host queue transactions. Always acquire submission locks before job locks."""
from datetime import datetime, timedelta, timezone
import secrets
import json
from sqlalchemy import and_, or_

from app.cases import read_cases
from app.languages import SUPPORTED_LANGUAGES, effective_time_limit_for_language, normalize_language
from app.models import JudgeJob, JudgeLog, Submission

LEASE = timedelta(seconds=120)
MAX_ATTEMPTS = 3


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def log(db, worker, event, message, sid=None):
    db.add(JudgeLog(worker_name=worker, submission_id=sid, event=event,
                    message=message[:4000], created_at=now()))


def expired_filter(at, minutes=10):
    # Pre-migration RUNNING jobs have no lease.
    return and_(JudgeJob.status == "RUNNING", or_(
        JudgeJob.lease_until <= at,
        and_(JudgeJob.lease_until.is_(None), or_(
            JudgeJob.started_at.is_(None), JudgeJob.started_at < at - timedelta(minutes=minutes)))))


def _lock_pair(db, job_id, sid, *, skip=False):
    sub = db.query(Submission).filter_by(id=sid).populate_existing().with_for_update(skip_locked=skip).first()
    if sub is None:
        return None, None
    job = db.query(JudgeJob).filter_by(id=job_id, submission_id=sid).populate_existing().with_for_update().first()
    return sub, job


def _obsolete(db, job):
    return db.query(JudgeJob.id).filter(JudgeJob.submission_id == job.submission_id,
                                        JudgeJob.id > job.id).first() is not None


def _finish(db, sub, job, result, detail, runtime_ms=0, memory_kb=0, timing=None):
    sub.result, sub.detail = result, detail.replace("\x00", "")[:16000]
    sub.runtime_ms, sub.memory_kb = runtime_ms, memory_kb
    sub.cpu_peak_ms = None
    if timing is not None:
        sub.cpu_peak_ms = max((row[0] for row in timing.cases if row), default=None)
        job.timing_json = json.dumps(dict(timing.model_dump(), verdict=result), separators=(",", ":"))
    sub.judge_status = job.status = "FAILED" if result == "SE" else "DONE"
    job.error_message = sub.detail[:4000] if result == "SE" else ""
    job.finished_at, job.lease_until, job.lease_token = now(), None, None
    log(db, job.worker_name, "finish", f"job={job.id} / {result}", sub.id)


def recover_expired(db, at, minutes=10, actor="lease"):
    rows = db.query(JudgeJob.id, JudgeJob.submission_id).filter(expired_filter(at, minutes)).limit(100).all()
    changed = 0
    for jid, sid in rows:
        sub, job = _lock_pair(db, jid, sid, skip=True)
        if job is None or not db.query(JudgeJob.id).filter(JudgeJob.id == jid, expired_filter(at, minutes)).first():
            continue
        changed += 1
        job.lease_token = job.lease_until = None
        if sub.judge_status != "JUDGING" or _obsolete(db, job):
            job.status, job.finished_at = "CANCELED", at
        elif job.attempts >= MAX_ATTEMPTS:
            _finish(db, sub, job, "SE", "채점 워커의 응답이 반복해서 중단되었습니다.")
        else:
            job.status, job.started_at, job.worker_name = "QUEUED", None, ""
            sub.judge_status, sub.result = "PENDING", "WAITING"
            sub.detail = "워커 응답이 중단되어 다시 채점합니다."
            log(db, actor, "auto_requeue", f"job={jid} lease expired", sid)
    if changed:
        db.flush()
    return changed


def _repair_pending(db):
    # Legacy submissions can predate the job table.
    active = db.query(JudgeJob.submission_id).filter(JudgeJob.status.in_(["QUEUED", "RUNNING"]))
    for sub in (db.query(Submission).filter(Submission.judge_status == "PENDING", ~Submission.id.in_(active))
                .order_by(Submission.id).limit(20).with_for_update(skip_locked=True).all()):
        if not active.filter(JudgeJob.submission_id == sub.id).first():
            db.add(JudgeJob(submission_id=sub.id, job_type="judge", status="QUEUED",
                            priority=getattr(sub.problem, "judge_priority", 0) or 0, created_at=now()))
    db.flush()


def _payload(sub):
    problem = sub.problem
    if not problem or not problem.is_judge_ready:
        raise ValueError("채점 가능한 문제를 찾을 수 없습니다.")
    lang = normalize_language(sub.language)
    allowed = {normalize_language(s) for s in (problem.allowed_languages or "python").replace(",", " ").split()}
    if lang not in SUPPORTED_LANGUAGES or lang not in allowed:
        raise ValueError("허용되지 않은 언어입니다.")
    seconds = effective_time_limit_for_language(
        problem.time_limit, lang, problem.python_time_limit, problem.c_time_limit,
        problem.cpp_time_limit, problem.java_time_limit)
    return dict(code=sub.code, language=lang, time_limit=seconds, memory_limit=problem.memory_limit,
                cases=read_cases(problem.id))


def claim(db, worker, kinds):
    recover_expired(db, now())
    _repair_pending(db)
    row = (db.query(JudgeJob.id, JudgeJob.submission_id)
           .join(Submission, Submission.id == JudgeJob.submission_id)
           .filter(JudgeJob.status == "QUEUED", JudgeJob.job_type.in_(kinds))
           .order_by(JudgeJob.priority.desc(), JudgeJob.id)
           .with_for_update(of=Submission, skip_locked=True).first())
    if not row:
        return None
    sub, job = _lock_pair(db, *row)
    if job is None or job.status != "QUEUED":
        return None
    if sub.judge_status != "PENDING" or _obsolete(db, job):
        job.status, job.finished_at = "CANCELED", now()
        return None
    job.worker_name = worker
    try:
        payload = _payload(sub)
    except (OSError, ValueError):
        _finish(db, sub, job, "SE", "채점 준비에 실패했습니다. 문제, 언어, 테스트 파일과 용량을 확인하세요.")
        return None
    job.status, job.started_at = "RUNNING", now()
    job.lease_until, job.lease_token = job.started_at + LEASE, secrets.token_hex(32)
    job.attempts += 1
    sub.judge_status = sub.result = "JUDGING"
    sub.detail = f"{worker}에서 채점 중입니다."
    log(db, worker, "start", f"job={job.id} / {len(payload['cases'])} cases", sub.id)
    return dict(job_id=job.id, lease=job.lease_token, **payload)


def owned(db, worker, jid, lease):
    sid = db.query(JudgeJob.submission_id).filter_by(id=jid).scalar()
    if sid is None:
        return None
    sub, job = _lock_pair(db, jid, sid)
    if (not job or job.status != "RUNNING" or job.worker_name != worker
            or not job.lease_token or not secrets.compare_digest(job.lease_token, lease)
            or not job.lease_until or job.lease_until <= now()
            or sub.judge_status != "JUDGING" or _obsolete(db, job)):
        return None
    return sub, job


def complete(db, worker, jid, lease, result, detail, runtime_ms, memory_kb, timing=None):
    pair = owned(db, worker, jid, lease)
    if not pair:
        return False
    _finish(db, *pair, result, detail, runtime_ms, memory_kb, timing)
    return True
