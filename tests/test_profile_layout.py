import re
from datetime import date, timedelta

from fastapi.testclient import TestClient

from app.models import AlgorithmTag, Contest, Group, GroupPractice, Problem, Submission, User
from app.security import hash_password


def token(client, path):
    page = client.get(path)
    assert page.status_code == 200
    return re.search(r'name="csrf-token" content="([^"]+)"', page.text)[1]


def test_group_form_preserves_private_selection_on_error(db, app_main):
    db.add(User(id=1, username="teacher", password_hash=hash_password("test-password")))
    db.flush()
    db.add(Group(name="Existing", owner_id=1))
    db.commit()
    with TestClient(app_main.app) as client:
        login = dict(username="teacher", password="test-password", csrf_token=token(client, "/login"))
        assert client.post("/login", data=login, follow_redirects=False).status_code == 303
        form = dict(description="<b>keep</b>", csrf_token=token(client, "/groups/new"))
        for name in ("", "   ", " Existing ", "x" * 101):
            page = client.post("/groups/new", data={**form, "name": name})
            assert page.status_code == 200
            assert 'class="auth group-create"' in page.text
            assert 'id="group-error"' in page.text and "&lt;b&gt;keep&lt;/b&gt;" in page.text
            assert not re.search(r'name="is_public"[^>]*checked', page.text)
        page = client.post("/groups/new", data={**form, "name": " Class "}, follow_redirects=False)
        assert page.status_code == 303
        assert not db.query(Group).filter_by(name="Class").one().is_public


def test_profile_tag_rating_and_regular_attempts(db, app_main):
    db.add_all([User(id=i, username=name, password_hash="unused")
                for i, name in enumerate(("student", "other"), 1)])
    db.add(AlgorithmTag(key="dp", name="다이나믹 프로그래밍"))
    db.add(Problem(id=1, title="Counting", description="test", input_description="", output_description="",
                   tags="dp", tier=11))
    db.add(Problem(id=2, title="Hidden", description="test", input_description="", output_description="",
                   is_public=False))
    db.add(Contest(id=1, title="Round", description="test", start_time=app_main.now(),
                   end_time=app_main.now() + timedelta(hours=2)))
    db.flush()
    db.add(Group(id=1, name="Class", owner_id=1))
    db.flush()
    db.add(GroupPractice(id=1, group_id=1, title="Practice"))
    db.flush()

    def submit(user_id, result, pid=1, status="DONE", **kwargs):
        db.add(Submission(user_id=user_id, problem_id=pid, language="python", code="pass",
                          result=result, judge_status=status, **kwargs))

    submit(1, "WA", contest_id=1)
    submit(1, "WA", practice_id=1)
    submit(1, "WA", status="PENDING")
    for result in ("WA", "AC", "WA", "AC"):
        submit(1, result)
    submit(2, "AC")
    submit(1, "AC", pid=2, contest_id=1)
    submit(2, "AC", pid=2)
    submit(None, "AC")
    db.commit()
    assert app_main.profile_solve_stats(db, [1, 2]) == {1: {"solvers": 2, "average": "1.50"}}
    with TestClient(app_main.app) as client:
        response = client.get("/users/student")
        html = response.text
        for key in ("difficulty_rows", "difficulty_detail_rows"):
            assert sum(row["count"] for row in response.context[key]) == 1
        assert 'data-solved="2" data-avg="1.50"' in html
        assert "#다이나믹 프로그래밍" in html and ">그리디</text>" in html
        assert re.search(r'class="tag-rating">\s*<span[^>]*>Unrated</span>\s*<span>12</span>', html)


def test_streak_months_align_to_calendar_without_changing_bonus(app_main):
    today = date(2027, 1, 1)
    counts = {(today - timedelta(days=i)).isoformat(): 1 for i in range(371)}
    days, months, longest = app_main.profile_calendar(counts, today)
    assert longest == 371
    assert date.fromisoformat(days[0]["date"]).weekday() == 6
    assert len(days) == 370 and days[-1]["date"] == today.isoformat()
    assert months[-1] == {"column": 53, "month": 1}
