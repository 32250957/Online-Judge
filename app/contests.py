"""Contest lifecycle, labels and problem ordering."""
from fastapi import HTTPException
from sqlalchemy.orm import Session
from typing import Optional
from app import calendar_kst
from app.models import Contest, ContestEditorial, ContestProblem, ContestQuestion, GroupContest, Problem, Submission, User


def contest_status(contest: Contest) -> str:
    current = calendar_kst.now()
    if contest.is_ended or current > contest.end_time:
        return "종료"
    if current < contest.start_time:
        return "시작 전"
    return "진행 중"


def contest_phase_info(contest: Contest) -> dict:
    current = calendar_kst.now()
    status = contest_status(contest)
    if status == "시작 전":
        remaining = max(int((contest.start_time - current).total_seconds()), 0)
        return {
            "status": status,
            "class": "warn",
            "time_label": "시작까지",
            "remaining_seconds": remaining,
            "message": "아직 대회가 시작되지 않았습니다. 일반 참가자는 문제 목록과 제출을 사용할 수 없습니다.",
        }
    if status == "진행 중":
        remaining = max(int((contest.end_time - current).total_seconds()), 0)
        return {
            "status": status,
            "class": "ok",
            "time_label": "종료까지",
            "remaining_seconds": remaining,
            "message": "대회가 진행 중입니다. 종료 시각 이후에는 제출이 차단됩니다.",
        }
    return {
        "status": status,
        "class": "danger",
        "time_label": "종료됨",
        "remaining_seconds": 0,
        "message": "대회가 종료되었습니다. 대회 전용 문제는 일반 문제로 전환되기 전까지 대회 밖에서 접근할 수 없습니다.",
    }


def format_seconds_korean(seconds: int) -> str:
    seconds = max(int(seconds or 0), 0)
    days, seconds = divmod(seconds, 86400)
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if days:
        return f"{days}일 {h}시간 {m}분"
    return f"{h}시간 {m}분 {s}초"


def contest_period(contest: Contest) -> str:
    # Contest dates are stored as local wall times, not UTC submission times.
    start, end = contest.start_time, contest.end_time
    end_format = "%H:%M" if start.date() == end.date() else "%Y.%m.%d %H:%M"
    return f"{start:%Y.%m.%d %H:%M} – {end.strftime(end_format)} KST"


def can_submit_in_contest(contest: Contest):
    current = calendar_kst.now()
    return (not contest.is_ended) and contest.start_time <= current <= contest.end_time


def contest_has_started(contest: Contest) -> bool:
    return calendar_kst.now() >= contest.start_time


def can_view_contest_problem_list(user: Optional[User], contest: Contest) -> bool:
    # 관리자는 출제/검수 목적상 시작 전에도 볼 수 있고, 일반 사용자는 시작 전에는 목록 자체를 볼 수 없다.
    return bool(user and user.is_admin) or contest_has_started(contest)


def get_contest_link_for_submission(db: Session, submission: Submission) -> Optional[ContestProblem]:
    if submission.contest_id is None:
        return None
    return db.query(ContestProblem).filter(
        ContestProblem.contest_id == submission.contest_id,
        ContestProblem.problem_id == submission.problem_id,
    ).first()


def index_to_label(index: int) -> str:
    label = ""
    n = index
    while True:
        label = chr(ord("A") + (n % 26)) + label
        n = n // 26 - 1
        if n < 0:
            return label


def relabel_contest_problems(db: Session, contest_id: int) -> None:
    links = db.query(ContestProblem).filter(ContestProblem.contest_id == contest_id).order_by(ContestProblem.order_index.asc(), ContestProblem.problem_id.asc()).all()
    group_contest = db.query(GroupContest).filter(GroupContest.contest_id == contest_id).first()
    for index, link in enumerate(links):
        link.order_index = index
        link.label = index_to_label(index)
        if (group_contest is not None and link.problem is not None and link.problem.origin_type == "group_contest"
                and link.problem.origin_contest_id == contest_id):
            link.problem.display_code = build_group_contest_problem_code(group_contest.group_id, contest_id, link.label)


def contest_is_closed(contest: Contest) -> bool:
    return contest.is_ended or calendar_kst.now() > contest.end_time


def require_contest_editable(contest: Contest) -> None:
    if contest_is_closed(contest):
        raise HTTPException(status_code=403, detail="종료된 대회에서는 질문 등록 또는 문제 구성 변경을 할 수 없습니다.")


def removal_blocks(db: Session, contest_id: int) -> dict[int, str]:
    """One set of dependency queries for the entire management page, also checked under lock on POST."""
    reasons = {}
    for model, reason in ((Submission, "제출 기록"), (ContestQuestion, "질문"), (ContestEditorial, "해설")):
        query = db.query(model.problem_id).filter(model.contest_id == contest_id, model.problem_id.isnot(None))
        if model is ContestEditorial:
            query = query.filter((model.content != "") | (model.image_path != ""))
        for (pid,) in query.distinct():
            reasons.setdefault(pid, []).append(reason)
    return {pid: " · ".join(labels) for pid, labels in reasons.items()}


def detach_problem(db: Session, contest: Contest, problem_id: int) -> str:
    """Caller holds the contest write lock. Keep the source problem and its other uses intact."""
    link = db.get(ContestProblem, (contest.id, problem_id), with_for_update=True)
    if link is None:
        raise HTTPException(404, "이 대회에 등록된 문제가 없습니다.")
    reason = removal_blocks(db, contest.id).get(problem_id)
    if reason:
        raise HTTPException(409, f"연결된 기록이 있어 삭제할 수 없습니다. 기록 종류는 {reason}입니다.")
    # A cleared editorial can leave an empty row behind.
    db.query(ContestEditorial).filter_by(contest_id=contest.id, problem_id=problem_id).delete()
    label = link.label
    if link.problem.origin_contest_id == contest.id and link.problem.origin_type == "group_contest":
        link.problem.display_code = None
    db.delete(link)
    db.flush()
    relabel_contest_problems(db, contest.id)
    return label


def add_problem_to_contest(db: Session, contest: Contest, problem: Problem) -> None:
    exists = db.query(ContestProblem).filter(
        ContestProblem.contest_id == contest.id,
        ContestProblem.problem_id == problem.id,
    ).first()
    if exists:
        return
    order_index = db.query(ContestProblem).filter(ContestProblem.contest_id == contest.id).count()
    db.add(ContestProblem(contest_id=contest.id, problem_id=problem.id, label=index_to_label(order_index), order_index=order_index))
    db.flush()
    relabel_contest_problems(db, contest.id)


def resolve_contest_problem(db: Session, contest_id: int, label_or_id: str) -> Optional[ContestProblem]:
    link = db.query(ContestProblem).filter(
        ContestProblem.contest_id == contest_id,
        ContestProblem.label == label_or_id.upper(),
    ).first()
    if link:
        return link
    if label_or_id.isdigit():
        return db.query(ContestProblem).filter(
            ContestProblem.contest_id == contest_id,
            ContestProblem.problem_id == int(label_or_id),
        ).first()
    return None


def build_group_contest_problem_code(group_id: int, contest_id: int, label: str) -> str:
    return f"G{group_id}-C{contest_id}-{label}"
