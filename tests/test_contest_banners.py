import base64
import re
from datetime import timedelta

from fastapi.testclient import TestClient

from app.models import Contest, Group, GroupContest, User
from app.security import hash_password

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/aR8AAAAASUVORK5CYII=")
UPLOAD = {"banner_image": ("cover.png", PNG, "image/png")}


def token(client, path):
    page = client.get(path)
    assert page.status_code == 200
    return re.search(r'name="csrf-token" content="([^"]+)"', page.text)[1]


def login(db, client, name="teacher", admin=True):
    user = User(username=name, password_hash=hash_password("test-password"), is_admin=admin)
    db.add(user)
    db.commit()
    form = dict(username=name, password="test-password", csrf_token=token(client, "/login"))
    assert client.post("/login", data=form, follow_redirects=False).status_code == 303
    return user.id


def test_contest_banner_validation_and_reset(db, app_main, monkeypatch):
    start = app_main.now() + timedelta(days=1)
    db.add(Contest(id=1, title="Merry Christmas, BOJ 2026!", description="test",
                   start_time=start, end_time=start + timedelta(hours=2)))
    db.commit()
    path = "/admin/contests/1/banner"
    with TestClient(app_main.app) as client:
        visitor = client.get("/contests/1").text
        assert 'class="winter"' in visitor and "대회 배너 설정" not in visitor
        login(db, client)
        form = dict(csrf_token=token(client, "/contests/1"), banner_mode="custom")
        assert client.post(path, files=UPLOAD).status_code == 403
        assert client.post(path, data=form, files=UPLOAD, follow_redirects=False).status_code == 303
        db.expire_all()
        saved = app_main.banner_path(1, db.get(Contest, 1).banner_key)
        assert saved.read_bytes() == PNG
        invalid = {"banner_image": ("fake.png", b"<svg/>", "image/png")}
        assert client.post(path, data=form, files=invalid).status_code == 400
        monkeypatch.setattr(app_main, "MAX_IMAGE_UPLOAD_BYTES", 32)
        assert client.post(path, data=form, files=UPLOAD).status_code == 413
        with TestClient(app_main.app) as guest:
            image = guest.get("/contests/1/banner")
            assert image.content == PNG and image.headers["content-type"] == "image/png"
            login(db, guest, "student", False)
            denied = dict(csrf_token=token(guest, "/contests/1"), banner_mode="auto")
            assert guest.post(path, data=denied).status_code == 403
        assert saved.exists()
        reset = client.post(path, data={**form, "banner_mode": "auto"})
        assert 'class="winter"' in reset.text and not saved.exists()
        assert client.get("/contests/1/banner").status_code == 404


def test_create_with_banner_and_group_access(db, app_main):
    with TestClient(app_main.app) as client:
        owner = login(db, client)
        start = app_main.now() + timedelta(days=1)
        form = dict(csrf_token=token(client, "/admin/contests/new"), title="Contest", description="Test",
                    start_time=start.strftime("%Y-%m-%dT%H:%M"),
                    end_time=(start + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
                    banner_mode="custom")
        path = "/admin/contests/new"
        assert client.post(path, data=form).status_code == 400
        assert db.query(Contest).count() == 0
        assert client.post(path, data=form, files=UPLOAD, follow_redirects=False).status_code == 303
        contest = db.query(Contest).one()
        url = f"/contests/{contest.id}/banner"
        group = Group(name="Class", owner_id=owner, description="")
        db.add(group)
        db.flush()
        db.add(GroupContest(group_id=group.id, contest_id=contest.id, title="Class contest", description=""))
        db.commit()
        assert client.get(url).content == PNG
        with TestClient(app_main.app) as guest:
            assert guest.get(url).status_code == 403
