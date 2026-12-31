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
    monkeypatch.setitem(app_main.templates.env.globals, "admin_otp_enabled", True)
    assert 'name="otp"' in browser.get("/login").text
    assert signin(browser, "operator").status_code == 200
    assert db.query(WebSession).count() == 0
    code = pyotp.TOTP(key).now()
    assert signin(browser, "operator", otp=code).status_code == 303
    assert browser.get("/admin").status_code == 200
    with client(app_main) as second:
        assert signin(second, "operator", otp=code).status_code == 200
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
