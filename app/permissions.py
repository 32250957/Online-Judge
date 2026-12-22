"""Visibility and access checks for groups, exams, contests and submissions."""
from datetime import datetime
from fastapi import HTTPException
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session
from typing import Optional
from app import calendar_kst
from app.contest_scores import scoreboard_freeze_cutoff_for_user
from app.contests import contest_has_started, contest_is_closed
from app.models import (
    Contest, Group, GroupContest, GroupMember, GroupPractice, Problem, Submission, User,
)
from app.time_utils import local_to_utc


def require_exam_problem_configuration_editable(user: Optional[User], contest: Contest, db: Optional[Session] = None) -> None:
    if not (getattr(contest, "is_exam_mode", False) and contest_has_started(contest)):
        return
    if user and user.is_admin:
        return
    if db is not None and can_manage_contest(user, contest, db):
        return
    raise HTTPException(status_code=403, detail="시험/평가 모드가 시작된 뒤에는 OJ 관리자 또는 해당 그룹 관리자만 문제 추가/삭제/순서 변경을 할 수 있습니다.")


def ensure_exam_mode_allowed_for_group(group: Optional[Group], enabled: bool) -> None:
    if enabled and not (group and group.is_school_group and group.school_group_request_status == "approved"):
        raise HTTPException(status_code=403, detail="시험/평가 모드는 학교 분반 그룹 승인 완료 후 사용할 수 있습니다.")


def ensure_site_contest_exam_mode_disabled(enabled: bool) -> None:
    if enabled:
        raise HTTPException(status_code=403, detail="시험/평가 모드는 학교 분반 그룹 대회에서만 사용할 수 있습니다.")


def get_group_membership(db: Session, user: Optional[User], group: Optional[Group]) -> Optional[GroupMember]:
    if user is None or group is None:
        return None
    return db.query(GroupMember).filter(GroupMember.group_id == group.id, GroupMember.user_id == user.id).first()


def is_group_member(user: Optional[User], group: Group) -> bool:
    if user is None:
        return False
    if user.is_admin or group.owner_id == user.id:
        return True
    return any(member.user_id == user.id for member in group.members)


def is_group_manager(user: Optional[User], group: Group, db: Optional[Session] = None) -> bool:
    if user is None:
        return False
    if user.is_admin or group.owner_id == user.id:
        return True
    membership = None
    if db is not None:
        membership = get_group_membership(db, user, group)
    else:
        membership = next((member for member in group.members if member.user_id == user.id), None)
    return bool(membership and membership.role in {"owner", "admin"})


def is_group_owner_or_site_admin(user: Optional[User], group: Group) -> bool:
    return bool(user and (user.is_admin or group.owner_id == user.id))


def require_group_owner_or_site_admin(user: User, group: Group) -> None:
    if not is_group_owner_or_site_admin(user, group):
        raise HTTPException(status_code=403, detail="그룹 소유자 또는 OJ 관리자만 사용할 수 있습니다.")


def require_group_owner_or_admin(user: User, group: Group) -> None:
    # 기존 라우트 호환용 이름. 실제 의미는 그룹 관리자 이상이다.
    if not is_group_manager(user, group):
        raise HTTPException(status_code=403, detail="그룹 관리자 이상만 사용할 수 있습니다.")


def can_view_group(user: Optional[User], group: Group) -> bool:
    return group.is_public or is_group_member(user, group)


def user_can_manage_group(user: Optional[User], group: Group) -> bool:
    return is_group_manager(user, group)


def is_approved_school_group(group: Optional[Group]) -> bool:
    return bool(group and group.is_school_group and group.school_group_request_status == "approved")


def can_manage_school_group_members(user: Optional[User], group: Optional[Group], db: Optional[Session] = None) -> bool:
    if user is None or group is None:
        return False
    return bool(is_approved_school_group(group) and is_group_manager(user, group, db))


def require_school_group_member_admin(user: User, group: Group, db: Optional[Session] = None) -> None:
    if not can_manage_school_group_members(user, group, db):
        raise HTTPException(status_code=403, detail="회원 비밀번호 초기화와 CSV 일괄 추가는 승인된 학교 분반 그룹에서만 사용할 수 있습니다.")


def can_create_group_contest_problem(user: Optional[User], group: Optional[Group], db: Optional[Session] = None) -> bool:
    if user is None or group is None:
        return False
    if user.is_admin:
        return True
    return bool(group.is_school_group and is_group_manager(user, group, db))


def can_edit_problem(user: Optional[User], problem: Optional[Problem], db: Session) -> bool:
    if user is None or problem is None:
        return False
    if user.is_admin:
        return True
    if problem.origin_type != "group_contest" or problem.origin_group_id is None:
        return False
    group = db.query(Group).filter(Group.id == problem.origin_group_id).first()
    # 그룹 대회에서 생성된 문제는 생성 권한 단계에서 이미 학교 분반 그룹으로 제한한다.
    # 이후 수정은 해당 출처 그룹의 관리자/소유자에게 허용해야 한다.
    return bool(group and is_group_manager(user, group, db))


def can_manage_problem_public_settings(user: Optional[User], problem: Optional[Problem]) -> bool:
    return bool(user and user.is_admin)


def permission_role_label(user: Optional[User], group: Optional[Group] = None) -> str:
    if user is None:
        return "비로그인"
    if user.is_admin:
        return "OJ 관리자"
    if group is not None and is_group_manager(user, group):
        return "학교 분반 그룹 관리자" if group.is_school_group else "일반 그룹 관리자"
    return "일반 사용자"


def can_manage_contest(user: Optional[User], contest: Optional[Contest], db: Session) -> bool:
    if user is None or contest is None:
        return False
    if user.is_admin:
        return True
    group_contest = db.query(GroupContest).filter(GroupContest.contest_id == contest.id).first()
    if group_contest is None:
        return False
    group = db.query(Group).filter(Group.id == group_contest.group_id).first()
    return bool(group and is_group_manager(user, group, db))


def can_view_submission(user: Optional[User], submission: Optional[Submission]) -> bool:
    if submission is None:
        return False
    if user and user.is_admin:
        return True
    return bool(user and submission.user_id == user.id)


def visible_submissions_query(db: Session, user: Optional[User]):
    """Apply the same result visibility to lists, home, detail and status APIs."""
    query = db.query(Submission)
    if user and user.is_admin:
        return query
    lock = get_active_school_exam_lock(db, user)
    if lock:
        return query.filter(Submission.contest_id == lock["contest"].id, Submission.user_id == user.id)
    group_ids = set()
    if user:
        group_ids.update(row[0] for row in db.query(GroupMember.group_id).filter(GroupMember.user_id == user.id))
        group_ids.update(row[0] for row in db.query(Group.id).filter(Group.owner_id == user.id))
    visible_ids = []
    freeze_conditions = []
    grouped = {}
    for link in db.query(GroupContest).all():
        grouped.setdefault(link.contest_id, []).append(link.group_id)
    for contest in db.query(Contest).all():
        if ((contest.is_exam_mode and not contest_is_closed(contest)) or not contest.is_public or contest.hide_ranking or not contest_has_started(contest)
                or any(gid not in group_ids for gid in grouped.get(contest.id, []))):
            continue
        visible_ids.append(contest.id)
        cutoff = scoreboard_freeze_cutoff_for_user(user, contest)
        if cutoff is not None:
            freeze_conditions.append(or_(Submission.contest_id != contest.id,
                                         Submission.created_at < local_to_utc(cutoff)))
    normal = and_(
        Submission.contest_id.is_(None),
        Submission.problem.has(and_(Problem.is_public == True, Problem.is_contest_only == False)),
        or_(Submission.practice_id.is_(None),
            Submission.practice.has(GroupPractice.group_id.in_(group_ids))),
    )
    contest_result = and_(Submission.contest_id.in_(visible_ids), *freeze_conditions)
    own = Submission.user_id == user.id if user else False
    return query.filter(or_(own, normal, contest_result))


def require_visible_submission(db: Session, user: Optional[User], submission_id: int):
    submission = visible_submissions_query(db, user).filter(Submission.id == submission_id).first()
    if submission is None:
        raise HTTPException(status_code=404, detail="Submission not found")
    return submission


def collect_permission_summary(db: Session) -> list[dict]:
    return [
        {"role": "OJ 관리자", "group_manage": "전체 가능", "contest_manage": "전체 가능", "problem_edit": "전체 가능", "submission_view": "전체 가능", "publish": "가능"},
        {"role": "학교 분반 그룹 관리자", "group_manage": "소속 그룹 가능", "contest_manage": "소속 그룹 대회 가능", "problem_edit": "그룹 대회 생성 문제 가능", "submission_view": "소속 대회 중심", "publish": "검토 요청 가능"},
        {"role": "일반 그룹 관리자", "group_manage": "소속 그룹 가능", "contest_manage": "소속 그룹 대회 가능", "problem_edit": "기존 공개 문제 직접 수정 불가", "submission_view": "소속 대회 중심", "publish": "불가"},
        {"role": "일반 사용자", "group_manage": "불가", "contest_manage": "불가", "problem_edit": "불가", "submission_view": "본인 제출 중심", "publish": "불가"},
    ]


def active_group_contest_ids(db: Session) -> set[int]:
    current = calendar_kst.now()
    rows = (
        db.query(GroupContest.group_id)
        .join(Contest, GroupContest.contest_id == Contest.id)
        .filter(GroupContest.group_id.isnot(None), Contest.start_time <= current, Contest.end_time >= current, Contest.is_ended == False)  # noqa: E712
        .distinct()
        .all()
    )
    return {row[0] for row in rows}


def require_group_contest_problem_create_allowed(user: User, contest: Contest, db: Session) -> Optional[GroupContest]:
    group_contest = db.query(GroupContest).filter(GroupContest.contest_id == contest.id).first()
    if group_contest is None:
        if not user.is_admin:
            raise HTTPException(status_code=403, detail="OJ 관리자만 일반 대회용 새 문제를 등록할 수 있습니다.")
        return None
    group = group_contest.group
    if not can_create_group_contest_problem(user, group, db):
        raise HTTPException(status_code=403, detail="학교 분반 그룹의 관리자만 그룹 대회용 새 문제를 등록할 수 있습니다.")
    return group_contest


def require_group_contest_access(user: Optional[User], contest: Contest, db: Session) -> None:
    group_contest = db.query(GroupContest).filter(GroupContest.contest_id == contest.id).first()
    if group_contest is None:
        if not contest.is_public and not (user and user.is_admin):
            raise HTTPException(status_code=404, detail="Contest not found")
        return
    if user is None:
        raise HTTPException(status_code=403, detail="그룹 회원만 접근할 수 있는 대회입니다.")
    if user.is_admin:
        return
    group = group_contest.group
    if group is None:
        raise HTTPException(status_code=404, detail="삭제된 그룹의 대회는 OJ 관리자만 확인할 수 있습니다.")
    if not is_group_member(user, group):
        raise HTTPException(status_code=403, detail="해당 그룹 회원만 접근할 수 있는 대회입니다.")
    if not contest.is_public and not is_group_manager(user, group, db):
        raise HTTPException(status_code=404, detail="비공개 그룹 대회입니다.")


def require_contest_manager(user: User, contest: Contest, db: Session) -> None:
    if user.is_admin:
        return
    group_contest = db.query(GroupContest).filter(GroupContest.contest_id == contest.id).first()
    if group_contest is not None and group_contest.group is not None and is_group_manager(user, group_contest.group, db):
        return
    raise HTTPException(status_code=403, detail="대회 관리자 권한이 필요합니다.")


def group_practice_is_closed(practice: GroupPractice) -> bool:
    return bool(practice.end_time is not None and calendar_kst.now() >= practice.end_time)


def group_practice_is_open(practice: GroupPractice) -> bool:
    current = calendar_kst.now()
    if practice.start_time and current < practice.start_time:
        return False
    if practice.end_time and current > practice.end_time:
        return False
    return True


def times_overlap(start_a: datetime, end_a: datetime, start_b: datetime, end_b: datetime) -> bool:
    return start_a < end_b and end_a > start_b


def get_active_school_exam_lock(db: Session, user: Optional[User]) -> Optional[dict]:
    if user is None or user.is_admin:
        return None
    current = calendar_kst.now()
    rows = (
        db.query(GroupContest)
        .join(Group, GroupContest.group_id == Group.id)
        .join(Contest, GroupContest.contest_id == Contest.id)
        .filter(
            Group.is_school_group == True,  # noqa: E712
            Contest.is_exam_mode == True,  # noqa: E712
            Contest.is_ended == False,  # noqa: E712
            Contest.start_time <= current,
            Contest.end_time > current,
        )
        .order_by(Contest.end_time.asc(), GroupContest.id.asc())
        .all()
    )
    for group_contest in rows:
        group = group_contest.group
        contest = group_contest.contest
        if group is None or contest is None:
            continue
        membership = get_group_membership(db, user, group)
        if membership is None and group.owner_id != user.id:
            continue
        if is_group_manager(user, group, db):
            continue
        return {"group": group, "group_contest": group_contest, "contest": contest}
    return None


def validate_school_exam_contest_overlap(db: Session, group: Group, start_time: datetime, end_time: datetime, *, exclude_contest_id: int | None = None) -> None:
    if not group.is_school_group:
        return
    member_ids = {member.user_id for member in group.members}
    member_ids.add(group.owner_id)
    if not member_ids:
        return
    existing = (
        db.query(GroupContest)
        .join(Group, GroupContest.group_id == Group.id)
        .join(Contest, GroupContest.contest_id == Contest.id)
        .filter(
            Group.is_school_group == True,  # noqa: E712
            Contest.is_exam_mode == True,  # noqa: E712
            Contest.start_time < end_time,
            Contest.end_time > start_time,
        )
        .all()
    )
    for other in existing:
        if other.contest_id is None or other.group is None or other.contest is None:
            continue
        if exclude_contest_id is not None and other.contest_id == exclude_contest_id:
            continue
        other_member_ids = {member.user_id for member in other.group.members}
        other_member_ids.add(other.group.owner_id)
        overlap_ids = sorted(member_ids & other_member_ids)
        if overlap_ids:
            users = db.query(User).filter(User.id.in_(overlap_ids)).order_by(User.username.asc()).limit(10).all()
            names = ", ".join(user.username for user in users)
            more = " 등" if len(overlap_ids) > 10 else ""
            raise ValueError(
                f"학교 분반 그룹 시험 시간이 겹칩니다. 겹치는 그룹: {other.group.name}, 겹치는 사용자: {names}{more}"
            )


def contest_editorial_visible_to(user: Optional[User], contest: Contest, editorial_count: int) -> bool:
    if user and user.is_admin:
        return True
    return contest_is_closed(contest) and editorial_count > 0
