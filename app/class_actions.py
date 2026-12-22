"""Teacher operations use only explicit submissions in the selected school section."""
from datetime import timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.calendar_kst import utc_now
from app.classroom import attempts
from app.models import Group, GroupMember, GroupPractice, GroupPracticeProblem, Message, Submission, User
from app.notifications import audit_log, create_message
from app.permissions import can_manage_school_group_members, group_practice_is_open, is_approved_school_group


def students(db, group):
    return (db.query(User).join(GroupMember, GroupMember.user_id == User.id)
            .filter(GroupMember.group_id == group.id, GroupMember.role == "member",
                    User.is_deleted.is_(False), User.is_admin.is_(False), User.id != group.owner_id))


def gradebook(db, group):
    def spreadsheet(value):
        value = value or ""
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value

    work = (db.query(GroupPractice.id, GroupPractice.title, func.count(GroupPracticeProblem.id))
            .outerjoin(GroupPracticeProblem, GroupPractice.id == GroupPracticeProblem.practice_id)
            .filter(GroupPractice.group_id == group.id).group_by(GroupPractice.id, GroupPractice.title)
            .order_by(GroupPractice.id).all())
    results = (attempts(db, group.id).filter(Submission.result == "AC")
               .with_entities(Submission.user_id, Submission.practice_id, func.count(func.distinct(Submission.problem_id)))
               .group_by(Submission.user_id, Submission.practice_id))
    solved = {(uid, pid): count for uid, pid, count in results}
    rows = [["학번", "이름", "아이디", "총 해결", "전체 문항"] +
            [spreadsheet(f"{title} (총 {total}문제)") for _, title, total in work]]
    for student in students(db, group).order_by(User.student_id, User.username):
        counts = [solved.get((student.id, pid), 0) for pid, _, _ in work]
        rows.append([spreadsheet(student.student_id), spreadsheet(student.full_name), spreadsheet(student.username),
                     sum(counts), sum(total for _, _, total in work), *counts])
    return rows


def router(get_db, require_login, csv_response):
    routes = APIRouter(prefix="/groups/{group_id}")

    @routes.get("/classroom/grades.csv")
    def export(group_id: int, request: Request, db: Session = Depends(get_db)):
        user = require_login(request, db)
        group = db.get(Group, group_id)
        if not can_manage_school_group_members(user, group, db):
            raise HTTPException(403)
        response = csv_response(f"class_{group.id}_grades.csv", gradebook(db, group))
        response.headers["Cache-Control"] = "private, no-store"
        audit_log(db, request, user, "class_gradebook", "group", group.id)
        db.commit()
        return response

    @routes.post("/practices/{practice_id}/class-action")
    def action(group_id: int, practice_id: int, request: Request, act: str = Form(...),
               student: int = Form(0), db: Session = Depends(get_db)):
        user = require_login(request, db)
        group = db.get(Group, group_id)
        if not is_approved_school_group(group):
            raise HTTPException(403)
        practice = db.query(GroupPractice).filter_by(group_id=group_id, id=practice_id).with_for_update().first()
        if not practice:
            raise HTTPException(404)
        manager = can_manage_school_group_members(user, group, db)
        back = f"/groups/{group_id}/practices/{practice_id}"
        if act in ("help", "cancel", "resolve"):
            if act == "resolve" and not manager:
                raise HTTPException(403)
            uid = student if act == "resolve" else user.id
            member = db.get(GroupMember, (group.id, uid), with_for_update=True)
            if not member or member.role != "member":
                raise HTTPException(403)
            if act == "help":
                if not group_practice_is_open(practice):
                    raise HTTPException(409)
                member.help_practice_id = practice.id
            elif member.help_practice_id == practice.id:
                member.help_practice_id = None
            if act == "resolve":
                back = f"/groups/{group_id}/classroom?practice={practice_id}"
        elif act == "remind" and manager:
            if not group_practice_is_open(practice):
                raise HTTPException(409, "진행 중인 과제에서만 알림을 보낼 수 있습니다.")
            tag = f"practice:{practice.id}"
            attempted = (attempts(db, group.id).filter(Submission.practice_id == practice.id)
                         .with_entities(Submission.user_id))
            recent = db.query(Message.user_id).filter(
                Message.related_group_id == group.id, Message.message_type == "reminder",
                Message.action_status == tag, Message.created_at > utc_now()-timedelta(hours=24))
            recipients = (students(db, group).filter(~User.id.in_(attempted), ~User.id.in_(recent)).all()
                          if db.query(GroupPracticeProblem.id).filter_by(practice_id=practice.id).first() else [])
            for recipient in recipients:
                create_message(db, recipient.id, f"[과제 알림] {group.name}"[:200],
                               f"아직 ‘{practice.title}’ 과제에서 제출한 기록이 없어요. 과제 화면에서 제출해 주세요.",
                               "reminder", related_group_id=group.id, action_status=tag)
            audit_log(db, request, user, "practice_reminder", "practice", practice.id, f"{len(recipients)}명")
            back += f"?reminded={len(recipients)}"
        else:
            raise HTTPException(403)
        db.commit()
        return RedirectResponse(back,303)
    return routes
