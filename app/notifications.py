"""Audit trail and inbox delivery."""
from fastapi import Request
from sqlalchemy.orm import Session
from typing import Optional
from app.models import AuditLog, Group, GroupMember, Message, Submission, User


def audit_log(db: Session, request: Request | None, actor: Optional[User], action: str, target_type: str = "", target_id: int | None = None, summary: str = "") -> AuditLog:
    ip_address = ""
    if request is not None and request.client is not None:
        ip_address = request.client.host or ""
    row = AuditLog(
        actor_id=actor.id if actor else None,
        actor_username=actor.username if actor else "",
        action=action,
        target_type=target_type,
        target_id=target_id,
        summary=summary[:4000],
        ip_address=ip_address,
    )
    db.add(row)
    return row


def create_message(db: Session, user_id: int, title: str, content: str = "", message_type: str = "notice", related_group_id: int | None = None, related_submission_id: int | None = None, action_status: str = "none") -> Message:
    message = Message(user_id=user_id, title=title, content=content, message_type=message_type, related_group_id=related_group_id, related_submission_id=related_submission_id, action_status=action_status)
    db.add(message)
    return message


def create_messages_for_users(db: Session, users: list[User], title: str, content: str = "", message_type: str = "notice", related_group_id: int | None = None, related_submission_id: int | None = None) -> int:
    """Create the same message for a de-duplicated user list."""
    seen: set[int] = set()
    count = 0
    for target in users:
        if target is None or target.id in seen:
            continue
        seen.add(target.id)
        create_message(db, target.id, title, content, message_type, related_group_id=related_group_id, related_submission_id=related_submission_id)
        count += 1
    return count


def notify_admins(db: Session, title: str, content: str = "", message_type: str = "admin_notice", related_group_id: int | None = None, related_submission_id: int | None = None) -> int:
    admins = db.query(User).filter(User.is_admin == True, User.is_deleted == False).order_by(User.id.asc()).all()  # noqa: E712
    return create_messages_for_users(db, admins, title, content, message_type, related_group_id=related_group_id, related_submission_id=related_submission_id)


def notify_group_members(db: Session, group: Group, title: str, content: str = "", message_type: str = "group_notice") -> int:
    members = db.query(User).join(GroupMember, GroupMember.user_id == User.id).filter(GroupMember.group_id == group.id).order_by(User.id.asc()).all()
    if group.owner and group.owner not in members:
        members.append(group.owner)
    return create_messages_for_users(db, members, title, content, message_type, related_group_id=group.id)


def contest_participant_users(db: Session, contest_id: int) -> list[User]:
    rows = db.query(User).join(Submission, Submission.user_id == User.id).filter(Submission.contest_id == contest_id).order_by(User.id.asc()).distinct().all()
    return rows
