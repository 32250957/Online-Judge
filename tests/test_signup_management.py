import re
import runpy
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app import signup
from app.models import SignupChallenge, User
from app.security import hash_password


EMAIL = "sample@example.org"
AGREE = dict.fromkeys(("terms", "rules", "privacy"), signup.VERSION)
REQUEST = dict(email=EMAIL, age="14", mail_consent=signup.VERSION)
FORM = dict(username="member", password="test-password", password_confirm="test-password", email=EMAIL, **AGREE)


def csrf(client, path):
    token = re.search(r'name="csrf-token" content="([^"]+)"', client.get(path).text)[1]
    client.headers.update({"X-CSRF-Token": token})


@pytest.fixture
def flow(db, app_main, monkeypatch):
    inbox = []
    monkeypatch.setenv("OJ_SITE_URL", "https://oj.example.org")
    monkeypatch.setattr(signup, "deliver", lambda to, subject, body: inbox.append(body))
    with TestClient(app_main.app) as client:
        csrf(client, "/register")
        yield client, inbox


def test_public_policies_and_signup_validation(flow, db):
    client, inbox = flow
    for path, label in signup.POLICIES.items():
        doc = client.get(path)
        assert doc.status_code == 200 and label in doc.text
        assert signup.CONTACT in doc.text and f'href="{path}"' in client.get("/login").text
    for invalid in ({"age": ""}, {"mail_consent": "old"}, {"email": "user@localhost"}):
        client.post("/register/send", data=REQUEST | invalid)
    assert not inbox
    for _ in range(2):
        client.post("/register/send", data=REQUEST)
    assert len(inbox) == 1
    code = re.search(r"인증번호 (\d{8})", inbox[0])[1]
    for key in AGREE:
        client.post("/register", data=FORM | {"code": code, key: "old"})
    assert not db.query(User).count()
    response = client.post("/register", data=FORM | {"code": code, "email": EMAIL.upper()}, follow_redirects=False)
    assert response.status_code == 303
    user = db.query(User).one()
    assert user.email == EMAIL and user.email_verified_at and user.policy_accepted_at
    assert user.policy_version == signup.VERSION and not user.guardian_email
    assert db.query(SignupChallenge).one().digest is None


def test_spent_expired_and_invalid_codes(flow, db, app_main):
    client, inbox = flow
    client.post("/register/send", data=REQUEST)
    for _ in range(signup.LIMIT):
        client.post("/register", data=FORM | {"code": "bad"})
    code = re.search(r"인증번호 (\d{8})", inbox[0])[1]
    client.post("/register", data=FORM | {"code": code})
    assert db.query(SignupChallenge).one().digest is None
    other = "second@example.org"
    client.post("/register/send", data=REQUEST | {"email": other})
    last = db.query(SignupChallenge).order_by(SignupChallenge.id.desc()).first()
    last.expires_at = app_main.utc_now() - timedelta(seconds=1)
    db.commit()
    client.post("/register", data=FORM | {"email": other, "code": re.search(r"인증번호 (\d{8})", inbox[-1])[1]})
    assert not db.query(User).count()


def test_guardian_needs_review_and_distinct_code(flow, db, app_main):
    client, inbox = flow
    admin = User(username="operator", password_hash=hash_password("test-password"), is_admin=True)
    db.add(admin)
    db.commit()
    client.post("/register/send", data=REQUEST | {"kind": "consent"})
    ref = re.search(r"요청 번호 ([a-f0-9]{24})", inbox[0])[1]
    assert "https://oj.example.org/privacy" in inbox[0]
    child = FORM | {"kind": "guardian", "code": ref}
    client.post("/register", data=child)
    review = dict(email=EMAIL, reference=ref, confirmed="yes")
    client.post("/admin/guardians", data=review, follow_redirects=False)
    assert len(inbox) == 1 and db.query(User).count() == 1
    with TestClient(app_main.app) as operator:
        csrf(operator, "/login")
        operator.post("/login", data=dict(username="operator", password="test-password"))
        csrf(operator, "/admin/guardians")
        for wrong in ({"confirmed": ""}, {"email": "different@example.org"}):
            assert operator.post("/admin/guardians", data=review | wrong).status_code == 400
        assert operator.post("/admin/guardians", data=review).status_code == 200
        assert operator.post("/admin/guardians", data=review).status_code == 400
    assert len(inbox) == 2
    child["code"] = re.search(r"가입 코드 ([a-f0-9]{24})", inbox[-1])[1]
    client.post("/register", data=child)
    csrf(client, "/register")
    client.post("/register", data=child | {"username": "another"})
    member = db.query(User).filter(User.username != "operator").one()
    assert not member.email and member.guardian_email == EMAIL
    assert member.guardian_checked_by == admin.id and member.guardian_checked_at


def test_school_password_change_has_policy_gate(db, flow):
    client, _ = flow
    db.add(User(username="member", password_hash=hash_password("test-password"),
                must_change_password=True, policy_version="school-pending"))
    db.commit()
    client.post("/login", data=dict(username="member", password="test-password"))
    assert client.get("/terms").url.path == "/terms"
    csrf(client, "/change-password")
    data = dict(new_password="new-password", new_password_confirm="new-password")
    client.post("/change-password", data=data)
    assert db.query(User).one().must_change_password
    client.post("/change-password", data=data | AGREE)
    db.expire_all()
    user = db.query(User).one()
    assert not user.must_change_password and user.policy_accepted_at and user.policy_version == signup.VERSION


def test_failed_smtp_invalidates_code(flow, db, monkeypatch):
    client, _ = flow

    def fail(*args):
        raise signup.DeliveryError

    monkeypatch.setattr(signup, "deliver", fail)
    assert "메일을 보내지 못했어요" in client.post("/register/send", data=REQUEST).text
    assert db.query(SignupChallenge).one().digest is None


def test_mail_setup_atomic_no_delivery(tmp_path, monkeypatch):
    configure = runpy.run_path(str(Path(__file__).resolve().parents[1] / "deploy/configure-mail.py"))["configure"]
    path = tmp_path / "web.env"
    original = "DATABASE_URL=test\nOJ_SMTP_PASSWORD=old\n"
    path.write_text(original)
    smtp = MagicMock()
    monkeypatch.setattr(signup.smtplib, "SMTP_SSL", smtp)
    login = smtp.return_value.__enter__.return_value.login
    login.side_effect = OSError()
    with pytest.raises(SystemExit):
        configure(path, "https://example.org", EMAIL, "a" * 16)
    assert path.read_text() == original
    login.side_effect = None
    configure(path, "https://example.org", EMAIL, "b" * 16)
    assert path.stat().st_mode & 0o777 == 0o600
    assert "DATABASE_URL=test\n" in path.read_text() and "old" not in path.read_text()
    smtp.return_value.__enter__.return_value.send_message.assert_not_called()
