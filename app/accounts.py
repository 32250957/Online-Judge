"""Account validation and public identifiers."""
import re
from calendar import monthrange
from sqlalchemy.orm import Session
from typing import Optional
from app.models import Group, User


ACCOUNT_SYMBOLS = "`~!@#$%^&*|'\";:₩\\?"


ACCOUNT_CHARACTERS = "[A-Za-z0-9" + "".join(f"\\u{ord(c):04x}" for c in ACCOUNT_SYMBOLS) + "]"


ACCOUNT_ALLOWED_PATTERN = re.compile(ACCOUNT_CHARACTERS + "+")


ACCOUNT_ALLOWED_HINT = f"영어 대소문자, 숫자, 특수문자 {' '.join(ACCOUNT_SYMBOLS)} 만 사용할 수 있습니다."


DELETED_USERNAME_PREFIX = "Deleted_User_"


def validate_username_value(username: str) -> str | None:
    if not (4 <= len(username) <= 20):
        return "아이디는 4자 이상 20자 이하로 입력해야 합니다."
    if ACCOUNT_ALLOWED_PATTERN.fullmatch(username) is None:
        return "아이디에는 " + ACCOUNT_ALLOWED_HINT
    if username.startswith(DELETED_USERNAME_PREFIX):
        return f"{DELETED_USERNAME_PREFIX}로 시작하는 아이디는 사용할 수 없습니다."
    return None


def next_username_change(stamp):
    """Six calendar months in Korean local time, clamped to the last day."""
    year, month0 = divmod(stamp.year * 12 + stamp.month - 1 + 6, 12)
    month = month0 + 1
    return stamp.replace(year=year, month=month, day=min(stamp.day, monthrange(year, month)[1]))


def validate_new_handle(value):
    # Handles are also public profile URL segments and message recipients.
    if value.startswith(DELETED_USERNAME_PREFIX) or not re.fullmatch(r"[A-Za-z0-9_]{4,20}", value):
        return "새 아이디는 영문, 숫자, 밑줄(_)로 4~20자까지 입력해 주세요. 탈퇴 계정용 접두사는 사용할 수 없습니다."
    return None


def validate_password_value(password: str) -> str | None:
    if not (8 <= len(password) <= 128):
        return "비밀번호는 8자 이상 128자 이하로 입력해야 합니다."
    if "\x00" in password:
        return "비밀번호에는 널 문자를 사용할 수 없습니다."
    return None


def deleted_username_for(user_id: int) -> str:
    return f"{DELETED_USERNAME_PREFIX}{user_id}"


def display_username(user: Optional[User]) -> str:
    if user is None:
        return "-"
    if getattr(user, "is_deleted", False):
        return "탈퇴한 사용자"
    return user.username


def csv_display_username(user: Optional[User], admin_detail: bool = True) -> str:
    if user is None:
        return ""
    if getattr(user, "is_deleted", False):
        return f"탈퇴한 사용자 ({user.username})" if admin_detail else "탈퇴한 사용자"
    return user.username


def active_user_query(db: Session):
    return db.query(User).filter(User.is_deleted == False)  # noqa: E712


def count_active_group_members(group: Group) -> int:
    return sum(1 for member in (group.members or []) if member.user and not member.user.is_deleted and not member.user.is_admin)
