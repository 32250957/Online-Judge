"""Email ownership and guardian reply checks for new public accounts."""
import hashlib
import hmac
import os
import re
import secrets
import smtplib
import ssl
from datetime import date, timedelta
from email.message import EmailMessage

from sqlalchemy import text

from app.models import SignupChallenge as Challenge

CONTACT = os.getenv("OJ_SUPPORT_EMAIL", "noreplygoj@gmail.com")
VERSION = "2026-12-21.2"
POLICIES = {"/terms": "이용약관", "/privacy": "개인정보 처리방침", "/rules": "이용 규칙"}
KEY = (os.getenv("SESSION_SECRET_KEY") or secrets.token_hex(32)).encode()
LIMIT = 5


class DeliveryError(Exception):
    pass


def age_cutoff(today):
    """Last eligible date of birth, using the Korean calendar day."""
    try:
        return today.replace(year=today.year - 14)
    except ValueError:  # A leap day in the current year.
        return date(today.year - 14, 2, 28)


def check_birth_date(value, today):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return "invalid"
    try:
        birth = date.fromisoformat(value)
    except ValueError:
        return "invalid"
    if birth < date(1900, 1, 1) or birth > today:
        return "invalid"
    return "guardian" if birth > age_cutoff(today) else "eligible"


def address(value):
    value = value.strip().lower()
    local, _, domain = value.partition("@")
    if (len(value) > 254 or len(local) > 64 or not re.fullmatch(r"[a-z0-9_+.'%-]+", local)
            or local.startswith(".") or local.endswith(".") or ".." in local
            or "." not in domain or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                        for label in domain.split("."))):
        return ""
    return value


def deliver(to, subject, body):
    user = os.getenv("OJ_SMTP_USER", "")
    password = os.getenv("OJ_SMTP_PASSWORD")
    sender = address(os.getenv("OJ_SMTP_FROM", user))
    if not sender or not user or not password:
        raise DeliveryError
    mail = EmailMessage()
    mail["Subject"] = "[GOJ] " + subject
    mail["From"], mail["To"], mail["Reply-To"] = sender, to, CONTACT
    mail.set_content(body + "\n\n신청한 적이 없다면 이 메일을 무시해 주세요.\nGOJ 운영팀 · " + CONTACT)
    try:
        with smtplib.SMTP_SSL(os.getenv("OJ_SMTP_HOST", "smtp.gmail.com"),
                              int(os.getenv("OJ_SMTP_PORT", "465")), timeout=12,
                              context=ssl.create_default_context()) as smtp:
            smtp.login(user, password)
            smtp.send_message(mail)
    except (OSError, ValueError, smtplib.SMTPException) as exc:
        raise DeliveryError from exc


def tag(*parts):
    return hmac.new(KEY, "\0".join(parts).encode(), hashlib.sha256).hexdigest()


def lock_delivery(db):
    # Take the same lock before consuming the parent's reference and before
    # replacing pending requests. The transaction always ends before SMTP.
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(70655142)"))


def credential(user):
    return tag("credential", str(user.id), user.password_hash, user.email or "")


def verified_account(user):
    return bool(user and user.email and user.email_verified_at and not (
        user.is_deleted or user.is_admin or user.must_change_password or user.guardian_email
        or user.student_id or user.policy_version == "school-pending"))


def issue(db, email, source, purpose, now, reviewer=None, *, binding=""):
    recipient = tag("mail", email)
    origin = tag("source", source)
    lock_delivery(db)
    db.query(Challenge).filter(Challenge.created_at < now - timedelta(days=7)).delete(synchronize_session=False)
    db.query(Challenge).filter(Challenge.expires_at <= now, Challenge.digest.isnot(None)).update(
        {Challenge.digest: None}, synchronize_session=False)
    recent = db.query(Challenge).filter(Challenge.created_at > now - timedelta(hours=1))
    if not reviewer:
        target = recent.filter_by(recipient=recipient)
        if (target.filter(Challenge.created_at > now - timedelta(seconds=60)).first()
                or target.count() >= 5 or recent.filter_by(source=origin).count() >= 60
                or recent.count() >= 200):
            db.rollback()
            return False

    site = os.getenv("OJ_SITE_URL", "").rstrip("/")
    if purpose in {"consent", "guardian"} and not site.startswith("https://"):
        db.rollback()
        raise DeliveryError
    if purpose == "consent":
        code = secrets.token_hex(12)
        expiry = timedelta(days=7)
        subject = "만 14세 미만 회원 가입을 위한 법정대리인 동의 요청"
        body = f"""GOJ는 프로그래밍 문제를 풀고 코드를 채점하는 교육 서비스입니다.
법정대리인이 직접 아래 내용과 문서({VERSION})를 읽어 주세요.
{site}/terms
{site}/privacy
{site}/rules

필수 처리 목적 · 계정 확인, 채점, 학습 기록, 공정한 대회 운영 및 부정 이용 방지
항목 · 아이디, 비밀번호 해시, 법정대리인 이메일과 확인 기록, 접속 및 제출 기록(코드, 결과, 시각), 활동 내역
공개 범위 · 아이디, 공개 풀이 통계와 순위가 표시됩니다. 공개로 설정한 코드나 글은 다른 사람이 볼 수 있습니다.
보유 기간 · 계정 정보는 탈퇴 시까지, 동의 요청은 7일간 유효합니다. 탈퇴 후에도 작성자 표시를 바꾼 제출과 게시물은 남을 수 있습니다.
거부할 수 있으며, 동의하지 않으면 가입이 진행되지 않습니다. 선택 정보는 가입에 필요하지 않습니다.

동의하시면 7일 이내에 이 주소에서 {CONTACT}로 아래 내용을 회신해 주세요.
‘본인은 해당 아동의 법정대리인으로서 GOJ 가입 및 위 개인정보 수집·이용에 동의합니다.’
요청 번호 {code}

신분증, 주민등록번호, 비밀번호나 아동의 실명은 보내지 마세요. 운영팀 확인 후 이 주소로 가입 코드를 보냅니다."""
    elif purpose == "guardian" and reviewer:
        code = secrets.token_hex(12)
        expiry = timedelta(hours=24)
        subject = "법정대리인 동의 확인 및 가입 코드"
        body = f"운영팀이 회신을 확인했습니다. 아동과 함께 {site}/register?kind=guardian 에서 가입을 완료해 주세요.\n가입 코드 {code}\n24시간 동안 한 번만 사용할 수 있습니다."
    elif purpose in {"reset", "change_email"} and binding:
        code = f"{secrets.randbelow(100000000):08d}"
        expiry = timedelta(minutes=10)
        subject = "비밀번호 재설정" if purpose == "reset" else "이메일 변경"
        body = f"{subject} 인증번호 {code}\n10분 동안 한 번만 사용할 수 있습니다. 누구에게도 번호를 알려 주지 마세요."
    elif purpose == "normal":
        code = f"{secrets.randbelow(100000000):08d}"
        expiry = timedelta(minutes=10)
        subject = "회원가입 인증번호"
        body = f"인증번호 {code}\n10분 동안 한 번만 사용할 수 있습니다. 누구에게도 번호를 알려 주지 마세요."

    else:
        raise ValueError("Unexpected signup purpose")

    db.query(Challenge).filter_by(recipient=recipient, purpose=purpose).update(
        {Challenge.digest: None}, synchronize_session=False)
    row = Challenge(recipient=recipient, source=origin, purpose=purpose, created_at=now,
                    expires_at=now + expiry, checked_by=reviewer, policy_version=VERSION)
    db.add(row)
    db.flush()
    key = row.id
    row.digest = tag(purpose, recipient, str(key), binding + code)
    db.commit()
    try:
        deliver(email, subject, body)
    except DeliveryError:
        db.query(Challenge).filter_by(id=key).update({Challenge.digest: None}, synchronize_session=False)
        db.commit()
        raise
    return True


def consume(db, email, purpose, code, now, *, binding=""):
    """Caller commits successful consumption together with the protected action."""
    if purpose == "consent":
        lock_delivery(db)
    recipient = tag("mail", email)
    row = db.query(Challenge).filter_by(recipient=recipient, purpose=purpose, policy_version=VERSION).filter(
        Challenge.digest.isnot(None), Challenge.expires_at > now
    ).order_by(Challenge.id.desc()).with_for_update().first()
    if not row or (purpose == "guardian" and not row.checked_by):
        return None
    if not hmac.compare_digest(row.digest, tag(purpose, recipient, str(row.id), binding + code.strip())):
        row.attempts += 1
        if row.attempts >= LIMIT:
            row.digest = None
        db.commit()
        return None
    row.digest = None
    db.flush()
    return row
