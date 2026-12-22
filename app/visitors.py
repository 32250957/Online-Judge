"""In-process active visitor accounting."""
import os
import secrets
import time
from fastapi import Request


ACTIVE_VISITORS: dict[str, float] = {}


ACTIVE_VISITOR_TTL_SECONDS = int(os.getenv("ACTIVE_VISITOR_TTL_SECONDS", "60"))


ACTIVE_VISITOR_SESSION_KEY = "active_visitor_id"


def ensure_active_visitor_id(request: Request) -> str:
    """동일 브라우저/세션의 비로그인 방문자를 하나로 묶기 위한 키를 보장한다."""
    visitor_id = request.session.get(ACTIVE_VISITOR_SESSION_KEY)
    if not visitor_id:
        visitor_id = secrets.token_urlsafe(16)
        request.session[ACTIVE_VISITOR_SESSION_KEY] = visitor_id
    return str(visitor_id)


def active_guest_key(visitor_id: str) -> str:
    return f"guest:{visitor_id}"


def active_user_key(user_id: int | str) -> str:
    return f"user:{user_id}"


def active_visitor_key(request: Request) -> str:
    session_user_id = request.session.get("user_id")
    visitor_id = ensure_active_visitor_id(request)
    if session_user_id is not None:
        # 로그인으로 전환된 같은 세션의 비로그인 기록은 즉시 제거한다.
        ACTIVE_VISITORS.pop(active_guest_key(visitor_id), None)
        return active_user_key(session_user_id)
    return active_guest_key(visitor_id)


def register_active_visitor(request: Request) -> int:
    ACTIVE_VISITORS[active_visitor_key(request)] = time.time()
    return count_active_visitors()


def unregister_active_visitor(request: Request) -> None:
    visitor_id = request.session.get(ACTIVE_VISITOR_SESSION_KEY)
    if visitor_id:
        ACTIVE_VISITORS.pop(active_guest_key(str(visitor_id)), None)
    user_id = request.session.get("user_id")
    if user_id is not None:
        ACTIVE_VISITORS.pop(active_user_key(user_id), None)


def count_active_visitors() -> int:
    cutoff = time.time() - ACTIVE_VISITOR_TTL_SECONDS
    stale_keys = [key for key, seen_at in ACTIVE_VISITORS.items() if seen_at < cutoff]
    for key in stale_keys:
        ACTIVE_VISITORS.pop(key, None)
    return len(ACTIVE_VISITORS)
