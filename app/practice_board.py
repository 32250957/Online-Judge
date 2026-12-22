"""Practice results, per-problem progress and ordering."""
import re
from sqlalchemy.orm import Session
from app.models import (
    GroupMember, GroupPractice, GroupPracticeProblem, GroupProblemSetProblem, Submission,
)
from app.time_utils import local_to_utc


def parse_id_list(raw: str) -> list[int]:
    values: list[int] = []
    for token in re.split(r"[\s,]+", raw or ""):
        token = token.strip()
        if not token:
            continue
        if not token.isdigit():
            raise ValueError("문제 번호는 숫자만 입력할 수 있습니다.")
        pid = int(token)
        if pid not in values:
            values.append(pid)
    return values


def relabel_group_problemset_items(db: Session, problem_set_id: int) -> None:
    items = db.query(GroupProblemSetProblem).filter(GroupProblemSetProblem.problem_set_id == problem_set_id).order_by(GroupProblemSetProblem.order_index.asc(), GroupProblemSetProblem.id.asc()).all()
    for index, item in enumerate(items):
        item.order_index = index


def relabel_group_practice_items(db: Session, practice_id: int) -> None:
    items = db.query(GroupPracticeProblem).filter(GroupPracticeProblem.practice_id == practice_id).order_by(GroupPracticeProblem.order_index.asc(), GroupPracticeProblem.id.asc()).all()
    for index, item in enumerate(items):
        item.order_index = index


def practice_results(db, practice, users, items):
    """Use practice submissions first, then legacy regular submissions within the window."""
    results = {}
    if users and items:
        base = db.query(Submission.user_id, Submission.problem_id, Submission.result).filter(
            Submission.user_id.in_([u.id for u in users]),
            Submission.problem_id.in_([item.problem_id for item in items])
        ).order_by(Submission.id)
        exact = base.filter(Submission.practice_id == practice.id)
        for uid, pid, result in exact:
            results.setdefault((uid, pid), []).append(result)
        if practice.start_time or practice.end_time:
            legacy = base.filter(Submission.practice_id.is_(None), Submission.contest_id.is_(None))
            if practice.start_time:
                legacy = legacy.filter(Submission.created_at >= local_to_utc(practice.start_time))
            if practice.end_time:
                legacy = legacy.filter(Submission.created_at <= local_to_utc(practice.end_time))
            exact_keys = set(results)
            for uid, pid, result in legacy:
                if (uid, pid) not in exact_keys:
                    results.setdefault((uid, pid), []).append(result)

    board = []
    for user in users:
        cells = []
        for item in items:
            outcomes = results.get((user.id, item.problem_id), [])
            solved = "AC" in outcomes
            attempts = outcomes.index("AC") + 1 if solved else len(outcomes)
            cells.append(dict(problem=item.problem, attempts=attempts, solved=solved))
        board.append(dict(user=user, cells=cells, solved_count=sum(c["solved"] for c in cells)))
    return board


def build_practice_board(db: Session, practice: GroupPractice, members: list[GroupMember], items: list[GroupPracticeProblem]) -> list[dict]:
    board = practice_results(db, practice, [member.user for member in members if member.user], items)
    return sorted(board, key=lambda row: (-row["solved_count"], row["user"].username))
