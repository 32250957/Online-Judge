"""Shared interactive authentication policy. All database timestamps are UTC."""
from datetime import timedelta, timezone
from math import ceil
import os
import re
import secrets

import pyotp
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app import signup
from app.models import AuthBucket, LoginChallenge, UsedFactor, WebSession, User
from app.notifications import audit_log
from app.security import hash_password, verify_password

DUMMY_HASH = hash_password(secrets.token_hex(32))
ADMIN_IDLE = timedelta(minutes=30)
CONFIRM_FOR = timedelta(minutes=10)
SOURCE_LIMIT = 120
TRANSIENT = {LoginChallenge.__tablename__, WebSession.__tablename__, AuthBucket.__tablename__, UsedFactor.__tablename__}


def factor_key(user):
    if user.is_admin:
        return os.environ.get(f"OJ_ADMIN_TOTP_{user.id}")
    return None


def fingerprint(user):
    key = factor_key(user)
    return "" if key is None else signup.tag("admin-factor", str(user.id), key)


def locked_row(db, model, field, value, **defaults):
    # Serialize only the same key, even on the very first request across workers.
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    db.execute(insert(model).values({field: value, **defaults}).on_conflict_do_nothing())
    return db.query(model).filter_by(**{field: value}).populate_existing().with_for_update().one()


def factor_ok(db, user, code, now):
    secret = factor_key(user)
    if secret is None:
        return True
    if not re.fullmatch("[A-Z2-7]{32}", secret) or not re.fullmatch("[0-9]{6}", code):
        return False
    totp = pyotp.TOTP(secret)
    current = now.replace(tzinfo=timezone.utc)
    step = totp.timecode(current)
    for offset in (0, -1, 1):
        if totp.verify(code, for_time=current + timedelta(seconds=30 * offset)):
            used = locked_row(db, UsedFactor, "fingerprint", fingerprint(user), last_step=-1)
            if used.last_step >= step + offset:
                return False
            used.last_step = step + offset
            return True
    return False


def reserve(db, request, name, now):
    # Reserve before the costly password check. Do not hold a shared school
    # address lock during password verification, or extend waits on rejection.
    host = request.client.host if request.client else ""
    source = signup.tag("signin-source", host)
    account = signup.tag("signin-account", name)
    for key, seconds, limit in ((source, 60, SOURCE_LIMIT), (account, 900, 5)):
        row = locked_row(db, AuthBucket, "key", key, attempts=0, retry_at=now, reset_at=now)
        if now >= row.reset_at:
            row.attempts = 0
            row.reset_at = now + timedelta(seconds=seconds)
            row.retry_at = now
        if row.retry_at > now:
            wait = ceil((row.retry_at - now).total_seconds())
            db.rollback()
            return wait
        row.attempts += 1
        if row.attempts >= limit:
            row.retry_at = (row.reset_at if key == source else
                            min(row.reset_at, now + timedelta(seconds=min(300, 5 << min(6, row.attempts - limit)))))
    if secrets.randbelow(32) == 0:
        db.query(AuthBucket).filter(AuthBucket.reset_at < now - timedelta(minutes=5)).delete(
            synchronize_session=False)
    db.commit()
    return 0


def password_check(db, request, username, password, now, *, expected_id=None):
    wait = reserve(db, request, username, now)
    if wait:
        return None, wait
    user = db.query(User).filter_by(username=username, is_deleted=False).populate_existing().first()
    valid = verify_password(password, user.password_hash if user else DUMMY_HASH)
    if not user or not valid or (expected_id is not None and user.id != expected_id):
        if user:
            audit_log(db, request, None, "login_failed", "user", user.id, "인증 실패")
        db.commit()
        return None, 0
    return user, 0


def clear_failures(db, user):
    db.query(AuthBucket).filter_by(key=signup.tag("signin-account", user.username)).delete(synchronize_session=False)


def authenticate(db, request, username, password, code, now, *, expected_id):
    user, wait = password_check(db, request, username, password, now, expected_id=expected_id)
    if not user:
        return None, wait
    if not factor_ok(db, user, code, now):
        audit_log(db, request, None, "login_failed", "user", user.id, "인증 실패")
        db.commit()
        return None, 0
    clear_failures(db, user)
    return user, 0


def challenge_binding(user):
    return signup.tag("login-binding", signup.credential(user), user.username, fingerprint(user))


def cancel_challenge(db, request):
    token = request.session.pop("pending_login", None)
    if token:
        db.query(LoginChallenge).filter_by(digest=signup.tag("pending", token)).delete(synchronize_session=False)


def begin_challenge(db, request, user, now):
    db.query(LoginChallenge).filter(LoginChallenge.expires_at <= now).delete(synchronize_session=False)
    token = secrets.token_urlsafe(32)
    request.session["pending_login"] = token
    db.add(LoginChallenge(digest=signup.tag("pending", token), user_id=user.id,
                          binding=challenge_binding(user), expires_at=now + timedelta(minutes=3)))
    db.commit()


def finish_challenge(db, request, code, now):
    """Return (verified user, may retry). The caller commits a success with session issuance."""
    token = request.session.get("pending_login")
    if not token:
        return None, False
    challenge = db.query(LoginChallenge).filter_by(
        digest=signup.tag("pending", token)).with_for_update().first()
    if not challenge:
        request.session.pop("pending_login", None)
        return None, False
    user = db.get(User, challenge.user_id)
    if (challenge.expires_at <= now or not user or user.is_deleted or not factor_key(user)
            or challenge.binding != challenge_binding(user)):
        db.delete(challenge)
        request.session.pop("pending_login", None)
        db.commit()
        return None, False
    if not factor_ok(db, user, code, now):
        challenge.attempts += 1
        retry = challenge.attempts < 5
        if not retry:
            db.delete(challenge)
            request.session.pop("pending_login", None)
        audit_log(db, request, None, "login_failed", "user", user.id, "인증 앱 확인 실패")
        db.commit()
        return None, retry
    db.delete(challenge)
    request.session.pop("pending_login", None)
    return user, False


def key_of(request):
    return signup.tag("web-session", request.session.get("sid", ""))


def revoke(db, request):
    if request.session.get("sid"):
        db.query(WebSession).filter_by(digest=key_of(request)).delete(synchronize_session=False)


def revoke_all(db, uid):
    db.query(LoginChallenge).filter_by(user_id=uid).delete(synchronize_session=False)
    db.query(WebSession).filter_by(user_id=uid).delete(synchronize_session=False)


def issue(db, request, user, now, lifetime):
    request.session["sid"] = secrets.token_urlsafe(32)
    db.query(WebSession).filter(WebSession.expires_at <= now).delete(synchronize_session=False)
    db.add(WebSession(digest=key_of(request), user_id=user.id, admin=user.is_admin,
                      factor=fingerprint(user), confirmed_at=now, last_seen=now,
                      expires_at=now + timedelta(seconds=lifetime)))


def current(db, request, user, now):
    if not request.session.get("sid"):
        return None
    row = db.get(WebSession, key_of(request))
    if (not row or row.user_id != user.id or row.admin != user.is_admin
            or row.expires_at <= now or row.factor != fingerprint(user)):
        return None
    if row.admin and now - row.last_seen >= ADMIN_IDLE:
        return None
    return row


def touch_admin(db, request, now):
    # Only navigations and explicit actions extend idle time, never background polling.
    if not request.session.get("sid") or request.url.path.startswith(("/api/", "/static/", "/uploads/")):
        return
    if request.method != "POST" and request.headers.get("sec-fetch-dest") != "document":
        return
    db.query(WebSession).filter(
        WebSession.digest == key_of(request), WebSession.admin.is_(True),
        WebSession.last_seen <= now - timedelta(minutes=1),
        WebSession.last_seen > now - ADMIN_IDLE,
    ).update({"last_seen": now}, synchronize_session=False)
    db.commit()
