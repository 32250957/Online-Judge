"""Assignment-only teaching views. Never infer assignment membership from dates."""
from sqlalchemy import and_, case, func
from sqlalchemy.orm import joinedload, defer, aliased

from app.models import GroupMember, GroupPractice, GroupPracticeProblem, Message, Problem, Submission, User


def attempts(db, group_id):
    return (db.query(Submission)
            .join(GroupPractice, GroupPractice.id == Submission.practice_id)
            .join(GroupMember, and_(GroupMember.group_id == group_id, GroupMember.user_id == Submission.user_id))
            .join(User, User.id == Submission.user_id)
            .filter(GroupPractice.group_id == group_id, Submission.contest_id.is_(None),
                    User.is_deleted.is_(False),
                    db.query(GroupPracticeProblem).filter(
                        GroupPracticeProblem.practice_id == Submission.practice_id,
                        GroupPracticeProblem.problem_id == Submission.problem_id).exists()))


def dashboard(db, group_id, practice, student, problem, verdict, page):
    members = (db.query(User).join(GroupMember, GroupMember.user_id == User.id)
               .filter(GroupMember.group_id == group_id, User.is_deleted.is_(False))
               .order_by(User.username).all())
    practices = db.query(GroupPractice).filter_by(group_id=group_id).order_by(GroupPractice.id.desc()).all()
    tasks = (db.query(GroupPracticeProblem.practice_id, Problem.id, Problem.title)
             .join(Problem, Problem.id == GroupPracticeProblem.problem_id)
             .join(GroupPractice, GroupPractice.id == GroupPracticeProblem.practice_id)
             .filter(GroupPractice.group_id == group_id).distinct().order_by(Problem.id).all())
    problems = {pid: title for _, pid, title in tasks}
    total = sum(1 for aid, pid, _ in tasks if (not practice or aid == practice) and (not problem or pid == problem))
    scope = attempts(db, group_id)
    if practice:
        scope = scope.filter(Submission.practice_id == practice)
    if problem:
        scope = scope.filter(Submission.problem_id == problem)

    # Solve counts and repeat attempts stay independent of the result filter.
    stats = {u.id: dict(count=0, solved=0, stuck=0, last=None) for u in members}
    grouped = scope.with_entities(
        Submission.user_id, func.count(Submission.id), func.max(Submission.created_at),
        func.max(case((Submission.result == 'AC', 1), else_=0)),
        func.sum(case((Submission.result.in_(['WA', 'CE', 'TLE', 'MLE', 'RE']), 1), else_=0))
    ).group_by(Submission.user_id, Submission.practice_id, Submission.problem_id)
    for uid, count, last, solved, errors in grouped:
        if uid not in stats:
            continue
        item = stats[uid]
        item['count'] += count
        item['solved'] += solved
        item['stuck'] += int(not solved and errors >= 2)
        item['last'] = max(last, item['last'] or last)
    if student:
        scope = scope.filter(Submission.user_id == student)
    reviewed = db.query(Message).filter(
        Message.related_group_id == group_id, Message.related_submission_id == Submission.id,
        Message.user_id == Submission.user_id, Message.message_type == 'feedback').exists()
    if verdict == 'unreviewed':
        scope = scope.filter(~reviewed)
    elif verdict:
        scope = scope.filter(Submission.result == verdict)
    rows = (scope.add_columns(reviewed.label("reviewed"))
            .options(defer(Submission.code), defer(Submission.detail), joinedload(Submission.user),
                     joinedload(Submission.practice), joinedload(Submission.problem))
            .order_by(Submission.id.desc()).offset(25 * (page - 1)).limit(26).all())
    # Match the most recent message to a later attempt on the same assignment and task.
    later = aliased(Submission)
    retry = db.query(later.id).filter(
        later.user_id == Submission.user_id, later.problem_id == Submission.problem_id,
        later.practice_id == Submission.practice_id, later.contest_id.is_(None),
        later.id > Submission.id, later.created_at >= Message.created_at
    ).correlate(Submission, Message).exists()
    feedback = {}
    submitted = [s.id for s, reviewed in rows[:25] if reviewed]
    if submitted:
        history = (db.query(Submission.id, Message.is_read, retry)
                   .join(Message, Message.related_submission_id == Submission.id)
                   .filter(Submission.id.in_(submitted), Message.user_id == Submission.user_id,
                           Message.related_group_id == group_id, Message.message_type == "feedback")
                   .order_by(Message.id))
        feedback = {sid: (seen, resubmitted) for sid, seen, resubmitted in history}
    requests = db.query(GroupMember.user_id, GroupPractice).join(
        GroupPractice, GroupPractice.id == GroupMember.help_practice_id
    ).filter(GroupMember.group_id == group_id, GroupPractice.group_id == group_id)
    help_needed = {uid: task for uid, task in requests if not practice or task.id == practice}
    return dict(members=members, practices=practices, problems=problems, total=total, stats=stats,
                feedback=feedback, help_needed=help_needed,
                rows=rows[:25], has_next=len(rows) > 25)
