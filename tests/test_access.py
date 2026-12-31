"""Local, isolated auth lifecycle tests using the standard GOJ fixtures."""
from datetime import timedelta
import io
from pathlib import Path
import re
import runpy
import zipfile

from fastapi.testclient import TestClient
import pyotp
import pytest

from app import access, signup
from app.models import User, WebSession, AuthBucket, AuditLog
from app.security import hash_password


def client(main):
    c = TestClient(main.app, follow_redirects=False)
    c.headers["X-CSRF-Token"] = re.search('name="csrf-token" content="([^"]+)"', c.get("/login").text)[1]
    return c


@pytest.fixture
def browser(app_main, db):
    encoded = hash_password("example-password")
    db.add_all([User(username="operator", is_admin=True, password_hash=encoded),
                User(username="member", password_hash=encoded)])
    db.commit()
    with client(app_main) as c:
        yield c


def signin(c, name="member", **extra):
    return c.post("/login", data={"username": name, "password": "example-password", **extra})


def test_shared_network_backoff(browser, db, app_main, monkeypatch):
    stamp = app_main.utc_now()
    monkeypatch.setattr(app_main, "utc_now", lambda: stamp)
    for _ in range(5):
        assert signin(browser, password="incorrect").status_code == 200
    response = signin(browser)
    assert response.status_code == 429 and response.headers["retry-after"] == "5"
    assert db.query(AuditLog).filter_by(action="login_failed").count() == 5
    assert signin(browser, "operator").status_code == 303
    stamp += timedelta(seconds=6)
    assert signin(browser, password="incorrect").status_code == 200
    assert signin(browser).headers["retry-after"] == "10"
    stamp += timedelta(seconds=11)
    assert signin(browser).status_code == 303
    assert not db.get(AuthBucket, signup.tag("signin-account", "member"))


def test_source_cap(browser, monkeypatch):
    monkeypatch.setattr(access, "SOURCE_LIMIT", 2)
    assert signin(browser).status_code == 303
    assert signin(browser, "operator").status_code == 303
    assert signin(browser).status_code == 429


def test_logout_and_all_devices(browser, app_main, db):
    assert signin(browser).status_code == 303
    with client(app_main) as second:
        assert signin(second).status_code == 303
        assert db.query(WebSession).count() == 2
        assert browser.get("/logout").status_code == 405
        assert browser.post("/logout", headers={"X-CSRF-Token": ""}).status_code == 403
        assert browser.get("/account/email").status_code == 200
        assert browser.post("/logout").status_code == 303
        assert db.query(WebSession).count() == 1
        assert second.get("/account/email").status_code == 200
        assert second.post("/account/logout-all").status_code == 303
        assert db.query(WebSession).count() == 0
        assert second.get("/account/email").status_code == 401


def test_admin_totp_and_rotation(browser, db, app_main, monkeypatch):
    key = pyotp.random_base32()
    monkeypatch.setenv("OJ_ADMIN_TOTP_1", key)
    assert 'name="otp"' not in browser.get("/login").text
    assert 'name="otp"' not in signin(browser, "operator", password="wrong").text
    step = signin(browser, "operator")
    assert 'name="otp"' in step.text and 'name="password"' not in step.text
    assert browser.get("/admin").status_code == 401
    assert db.query(WebSession).count() == 0
    code = pyotp.TOTP(key).now()
    assert browser.post("/login/otp", data={"otp": code}).status_code == 303
    assert browser.get("/admin").status_code == 200
    with client(app_main) as second:
        assert 'name="otp"' in signin(second, "operator").text
        assert second.post("/login/otp", data={"otp": code}).status_code == 401
        assert second.get("/admin").status_code == 401
        assert signin(second).status_code == 303
    monkeypatch.setenv("OJ_ADMIN_TOTP_1", pyotp.random_base32())
    assert browser.get("/admin").status_code == 401


def test_reauth_and_admin_expiration(browser, app_main, db):
    assert signin(browser, "operator", remember_me="1").status_code == 303
    session = db.query(WebSession).one()
    old_digest = session.digest
    assert session.expires_at - session.confirmed_at == timedelta(hours=12)
    session.confirmed_at -= timedelta(minutes=11)
    db.commit()
    url = "/admin/security/users/2/admin-role"
    response = browser.post(url, data={"is_admin": "on"})
    assert response.status_code == 303 and response.headers["location"] == "/account/confirm"
    assert browser.get("/account/confirm").status_code == 200
    assert browser.post("/account/confirm", data={"password":"incorrect"}).status_code == 200
    assert not db.get(User, 2).is_admin
    assert browser.post("/account/confirm", data={"password":"example-password"}).status_code == 303
    db.expire_all()
    assert db.query(WebSession).one().digest != old_digest
    assert not db.get(User, 2).is_admin
    assert browser.post(url, data={"is_admin": "on"}).status_code == 303
    db.expire_all()
    assert db.get(User, 2).is_admin
    db.query(WebSession).one().last_seen -= timedelta(minutes=31)
    db.commit()
    assert browser.get("/admin").status_code == 401


def test_revoke_student_after_promotion_and_zip(browser, app_main, db):
    assert signin(browser).status_code == 303
    with client(app_main) as other:
        assert signin(other, "operator").status_code == 303
        assert other.post("/admin/users/2/toggle-admin").status_code == 303
        assert browser.get("/account/email").status_code == 401
        assert other.get("/admin/backups/download").status_code == 405
        r = other.post("/admin/backups/download")
        assert r.status_code == 200 and "no-store" in r.headers["cache-control"]
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            assert all(f"db/{n}.json" not in z.namelist() for n in access.TRANSIENT)


def test_cli_verified_replace_only(tmp_path):
    save = runpy.run_path(str(Path(__file__).resolve().parents[1]/"deploy/configure-admin-otp.py"))["save"]
    path = tmp_path/"web.env"
    path.write_text("UNRELATED=value\n")
    key = pyotp.random_base32()
    with pytest.raises(SystemExit):
        save(path, 1, key, "invalid")
    assert path.read_text() == "UNRELATED=value\n"
    for _ in range(2):
        key = pyotp.random_base32()
        save(path, 1, key, pyotp.TOTP(key).now())
        assert path.read_text() == f"UNRELATED=value\nOJ_ADMIN_TOTP_1={key}\n"
        assert path.stat().st_mode & 0o777 == 0o600


def test_import_requires_password_for_new_accounts(browser, db):
    assert signin(browser, "operator").status_code == 303
    r = browser.post("/admin/users/bulk-create", data={
        "confirm_text": "일괄 생성하겠습니다", "school_consent": signup.VERSION,
        "csv_text": "username,password\nomitted,\nstudent01,temporary-pw\nstudent01,another-pw",
    })
    assert r.status_code == 200
    assert not db.query(User).filter_by(username="omitted").first()
    assert db.query(User).filter_by(username="student01").one().must_change_password


def test_admin_ttl_and_activity(browser, db, app_main, monkeypatch):
    stamp = app_main.utc_now()
    monkeypatch.setattr(app_main, "utc_now", lambda: stamp)
    assert signin(browser, "operator").status_code == 303
    stamp += timedelta(minutes=20)
    assert browser.get("/admin", headers={"sec-fetch-dest": "document"}).status_code == 200
    stamp += timedelta(minutes=20)
    assert browser.get("/api/messages/unread").status_code == 200
    stamp += timedelta(minutes=11)
    assert browser.get("/admin").status_code == 401


def test_login_challenge_expiry_and_limits(browser, app_main, monkeypatch, db):
    from app.models import LoginChallenge
    stamp = app_main.utc_now()
    monkeypatch.setattr(app_main, "utc_now", lambda: stamp)
    key = pyotp.random_base32()
    monkeypatch.setenv("OJ_ADMIN_TOTP_1", key)
    assert browser.post("/login/otp", data={"otp": "123456"}).status_code == 401
    assert 'name="otp"' in signin(browser, "operator").text
    with client(app_main) as other:
        assert other.post("/login/otp", data={"otp": pyotp.TOTP(key).now()}).status_code == 401
    stamp += timedelta(minutes=3)
    assert browser.post("/login/otp", data={"otp": pyotp.TOTP(key).at(stamp)}).status_code == 401
    assert db.query(LoginChallenge).count() == 0
    assert 'name="otp"' in signin(browser, "operator").text
    for attempt in range(5):
        r = browser.post("/login/otp", data={"otp": "wrong"})
        assert r.status_code == 401
        assert ('name="otp"' in r.text) == (attempt < 4)
    assert db.query(LoginChallenge).count() == 0
    assert signin(browser, "operator").status_code == 200
    monkeypatch.delenv("OJ_ADMIN_TOTP_1")
    assert browser.post("/login/otp", data={"otp": "123456"}).status_code == 401
    assert db.query(WebSession).count() == 0


def test_ordinary_login_and_nonce(browser, monkeypatch):
    monkeypatch.setenv("OJ_ADMIN_TOTP_99", pyotp.random_base32())
    first = browser.get("/login")
    policy = first.headers["content-security-policy"]
    nonce = re.search(r"script-src 'nonce-([^']+)'", policy)[1]
    assert f'nonce="{nonce}"' in first.text and "cdn.jsdelivr.net" not in first.text
    assert nonce not in browser.get("/login").text
    assert signin(browser, "member").status_code == 303
    assert 'name="otp"' not in browser.get("/account/email").text
    assert signin(browser, "operator").status_code == 303
    assert 'name="otp"' not in browser.get("/account/confirm").text


def test_calendar_months():
    from datetime import datetime
    from app.accounts import next_username_change
    for a, b in [("2027-08-31", "2028-02-29"), ("2028-08-30", "2029-02-28"),
                 ("2027-01-01", "2027-07-01"), ("2027-12-31", "2028-06-30")]:
        assert next_username_change(datetime.fromisoformat(a+"T15:20:59")) == datetime.fromisoformat(b+"T15:20:59")


def test_self_rename_and_admin_correction(browser, app_main, db, monkeypatch):
    from datetime import datetime
    from app.models import Message
    stamp = datetime(2027, 8, 31, 12, 34, 56)
    monkeypatch.setattr(app_main, "now", lambda: stamp)
    assert signin(browser).status_code == 303
    assert '/account/username' in browser.get('/users/member').text
    assert '/account/username' not in browser.get('/users/operator').text
    assert browser.post("/admin/users/2/username", data={"username":"abcd"}).status_code == 403
    change = {"username": "new_user", "password": "example-password"}
    with client(app_main) as second:
        assert signin(second).status_code == 303
        assert browser.post("/account/username", data=change).status_code == 303
        assert second.get('/account/email').status_code == 401
    assert browser.get('/account/email').status_code == 401
    assert db.get(User, 2).username == "new_user"
    due = datetime(2028, 2, 29, 12, 34, 56)
    assert db.get(User, 2).username_change_after == due
    with client(app_main) as member, client(app_main) as operator:
        assert signin(member, "new_user").status_code == 303
        page = member.get('/users/new_user').text
        assert "2028.02.29 12:34:56" in page and "/account/username" not in page
        assert member.post("/account/username", data={**change, "username": "again"}).status_code == 409
        assert signin(operator, "operator").status_code == 303
        assert operator.post("/admin/users/2/username", data={"username":"corrected"}).status_code == 303
        db.expire_all()
        assert db.get(User, 2).username_change_after == due
        assert member.get("/account/email").status_code == 401
        assert db.query(Message).filter_by(user_id=2, message_type="username_change").count() == 2
    stamp = due
    with client(app_main) as fresh:
        assert signin(fresh, "corrected").status_code == 303
        assert fresh.post("/account/username", data=change).status_code == 303


def test_rename_requires_password_and_valid_unique_name(browser, db):
    signin(browser)
    url = "/account/username"
    for name, password, status in [("valid", "wrong", 403), ("operator", "example-password", 409),
                                   ("member", "example-password", 400), ("x/y", "example-password", 400)]:
        assert browser.post(url, data={"username": name, "password": password}).status_code == status
    assert not db.get(User, 2).username_change_after
    response = browser.post(url, data={"username":"nobody","password":"wrong"}, headers={"Accept":"text/html"})
    assert response.headers["location"] == "/users/member#profile-settings"
    assert "현재 비밀번호를 확인" in browser.get(response.headers["location"]).text


def test_admin_change_requires_recent_verification(browser, db):
    signin(browser, "operator")
    assert '/admin/users/2/username' in browser.get('/admin/users?member=2').text
    session = db.query(WebSession).one()
    session.confirmed_at -= timedelta(minutes=11)
    db.commit()
    response = browser.post("/admin/users/2/username", data={"username":"teacher"})
    assert response.headers["location"] == "/account/confirm"
    assert db.get(User, 2).username == "member"


def test_limit_management(browser, app_main, db):
    from app.models import Message
    signin(browser, "operator")
    assert '?member=2#limits' in browser.get('/admin/users').text
    assert '/admin/users/2/ban-submit' in browser.get('/admin/users?member=2').text
    assert browser.post("/admin/users/1/ban-submit", data={"seconds":10}).status_code == 403
    assert browser.post("/admin/users/2/ban-submit", data={"seconds":0}).status_code == 422
    with client(app_main) as member:
        signin(member)
        assert member.post("/admin/users/2/ban-submit", data={"seconds":60}).status_code == 403
        r = browser.post("/admin/users/2/ban-submit", data={"seconds":600, "reason":"점검"})
        assert r.headers["location"] == "/admin/users?member=2#limits"
        assert '제한 해제' in browser.get(r.headers["location"]).text
        payload = dict(problem_id=1000, language="python", code="print(1)")
        for url in ("/submit", "/api/code-runs"):
            assert member.post(url, data=payload).status_code == 403
        assert browser.post("/admin/users/2/unban-submit").status_code == 303
        assert db.get(User, 2).submit_banned_until is None
        assert db.query(AuditLog).filter(AuditLog.action.in_(("submit_ban","submit_unban"))).count() == 2
        assert db.query(Message).filter_by(user_id=2, message_type="submit_ban").count() == 2
