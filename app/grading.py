"""Queue operations for submissions and rejudging."""
from sqlalchemy.orm import Session
from app.calendar_kst import utc_now
from app.languages import SUPPORTED_LANGUAGES, normalize_language
from app.models import JudgeJob, Problem, Submission


def judge_priority_for_submission(db: Session | None, submission: Submission) -> int:
    if db is None:
        problem = getattr(submission, "problem", None)
    else:
        problem = getattr(submission, "problem", None) or db.query(Problem).filter(Problem.id == submission.problem_id).first()
    return max(-100, min(100, int(getattr(problem, "judge_priority", 0) or 0)))


def enqueue_submission(submission: Submission, reason: str = "채점 대기 중입니다.", db: Session | None = None, job_type: str = "judge") -> JudgeJob | None:
    if db is not None:
        db.query(Submission).filter(Submission.id == submission.id).with_for_update().one()
    submission.result = "WAITING"
    submission.judge_status = "PENDING"
    submission.detail = reason
    submission.runtime_ms = 0
    submission.cpu_peak_ms = None
    submission.memory_kb = 0
    if db is None:
        return None
    # 같은 제출에 대해 남아 있는 진행/실패 job은 새 채점 요청으로 정리한다.
    # FAILED job도 함께 정리해야 재채점 성공 후 과거 실패가 큐 실패 목록에 계속 남지 않는다.
    db.query(JudgeJob).filter(
        JudgeJob.submission_id == submission.id,
        JudgeJob.status.in_(["QUEUED", "RUNNING", "FAILED"]),
    ).update({
        JudgeJob.status: "CANCELED",
        JudgeJob.finished_at: utc_now(),
        JudgeJob.error_message: "새 채점 요청으로 취소됨",
    }, synchronize_session=False)
    job = JudgeJob(submission_id=submission.id, job_type=job_type, status="QUEUED", priority=judge_priority_for_submission(db, submission), created_at=utc_now())
    db.add(job)
    return job


def rejudge_submission(submission: Submission, db: Session | None = None) -> None:
    # 원격 워커가 비동기 judge_jobs 큐에서 다시 채점하도록 대기열에 넣는다.
    enqueue_submission(submission, "재채점 대기 중입니다.", db=db, job_type="rejudge")


def normalize_rejudge_language_filters(raw_languages: list[str] | None) -> list[str]:
    """관리자 재채점 필터에서 넘어온 언어 값을 내부 표준 언어 코드로 정리한다."""
    languages: list[str] = []
    for raw in raw_languages or []:
        lang = normalize_language(raw)
        if lang in SUPPORTED_LANGUAGES and lang not in languages:
            languages.append(lang)
    return languages


def submission_matches_languages(submission: Submission, languages: list[str]) -> bool:
    if not languages:
        return True
    return normalize_language(submission.language) in set(languages)


def rejudge_submissions_in_batches(db: Session, submissions: list[Submission], languages: list[str] | None = None, commit_every: int = 100) -> int:
    selected_languages = languages or []
    count = 0
    for submission in submissions:
        if not submission_matches_languages(submission, selected_languages):
            continue
        rejudge_submission(submission, db=db)
        count += 1
        if count % commit_every == 0:
            db.commit()
    return count
