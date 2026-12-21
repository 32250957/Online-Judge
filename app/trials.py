"""Short-lived scratch runs. No submission, grading cases or gradebook writes."""
from datetime import timedelta
import secrets

from fastapi import HTTPException
from sqlalchemy import text

from app.models import CodeRun
from app.queue import now


def enqueue(db, user_id, language, code, stdin, seconds, memory):
    if len(stdin.encode()) > 16384 or "\x00" in stdin:
        raise HTTPException(400, "입력은 16 KiB 이내의 텍스트만 가능합니다.")
    # The user's row is locked by the caller. Serialize the global capacity check.
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(71422391)"))
    at = now()
    purge(db, at)
    previous = db.get(CodeRun, user_id, with_for_update=True)
    if previous:
        if previous.status in ("QUEUED", "RUNNING") or previous.created_at > at - timedelta(seconds=5):
            raise HTTPException(429, "한 번에 하나씩, 최소 5초 간격으로 실행할 수 있어요.")
        db.delete(previous)
        db.flush()
    if db.query(CodeRun).filter(CodeRun.status.in_(["QUEUED", "RUNNING"])).count() >= 32:
        raise HTTPException(429, "실행 대기가 많아요. 잠시 후 다시 시도해 주세요.")
    row = CodeRun(user_id=user_id, run_id=secrets.token_hex(16), created_at=at,
                  expires=at + timedelta(seconds=90), status="QUEUED", language=language,
                  code=code, stdin=stdin, time_limit=max(1, min(seconds, 5)),
                  memory_limit=max(1, min(memory, 512)))
    db.add(row)
    return row.run_id


def purge(db, at):
    db.query(CodeRun).filter(CodeRun.expires <= at).delete(synchronize_session=False)


def claim(db, worker):
    at = now()
    row = (db.query(CodeRun).filter(CodeRun.status == "QUEUED", CodeRun.expires > at)
           .order_by(CodeRun.created_at).with_for_update(skip_locked=True).first())
    if not row:
        return None
    row.status, row.worker, row.lease = "RUNNING", worker, secrets.token_hex(32)
    row.expires = at + timedelta(seconds=120)
    job = dict(run_id=row.run_id, lease=row.lease, code=row.code, language=row.language,
               stdin=row.stdin, time_limit=row.time_limit, memory_limit=row.memory_limit)
    row.code = row.stdin = ""
    return job


def complete(db, result):
    row = (db.query(CodeRun).filter_by(run_id=result.run_id, worker=result.worker,
                                       status="RUNNING", lease=result.lease)
           .with_for_update().first())
    if not row or row.expires <= now():
        raise HTTPException(409)
    row.lease = None
    row.status = result.result
    row.runtime_ms, row.memory_kb = result.runtime_ms, result.memory_kb
    row.stdout, row.stderr = result.stdout.replace("\x00", "�"), result.stderr.replace("\x00", "�")
    row.truncated = result.truncated
    row.expires = now() + timedelta(minutes=3)
