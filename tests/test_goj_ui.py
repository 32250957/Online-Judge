import re
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from app.models import BoardPost, Contest, Group, GroupContest, GroupPractice, Problem, Submission, User


def test_register_confirmation_and_long_password(db, app_main, monkeypatch):
    from app import signup
    mails = []
    monkeypatch.setattr(signup, "deliver", lambda addr, subject, body: mails.append(body))
    with TestClient(app_main.app) as client:
        page = client.get("/register").text
        token = re.search(r'name="csrf-token" content="([^"]+)"', page)[1]
        email = "student@example.org"
        page = client.post("/register/send", data=dict(email=email, csrf_token=token, birth_date="2000-01-01",
                                                       mail_consent=signup.VERSION)).text
        assert 'name="password_confirm"' in page and 'maxlength="128"' in page
        form = dict(username="student", password="long-password-" * 3, csrf_token=token)
        for confirmation in ("", "different"):
            response = client.post("/register", data={**form, "password_confirm": confirmation})
            assert "비밀번호가 일치하지 않습니다" in response.text
            assert db.query(User).count() == 0
        form.update(email=email, age="14", code=re.search(r"인증번호 (\d{8})", mails[-1])[1],
                    terms=signup.VERSION, rules=signup.VERSION, privacy=signup.VERSION)
        response = client.post("/register", data={**form, "password_confirm": form["password"]},
                               follow_redirects=False)
        assert response.status_code == 303
        assert db.query(User).one().username == "student"


def test_catalog_statistics_and_guest_controls(db, app_main):
    start = datetime(2026, 12, 25, 10)
    db.add_all([
        User(id=1, username="tester", password_hash="unused"),
        Problem(id=1004, title=" \u200b ", description="", input_description="", output_description=""),
        Problem(id=1005, title="hidden", description="", input_description="", output_description="", is_public=False),
        Contest(id=1, title="exam", description="", start_time=start, end_time=start + timedelta(hours=1),
                is_exam_mode=True),
    ])
    db.flush()
    db.add(Group(id=1, owner_id=1, name="class", description=""))
    db.flush()
    db.add(GroupPractice(id=1, group_id=1, title="practice"))
    db.flush()
    for extra in ({}, {}, {"result": "WA"}, {"contest_id": 1}, {"practice_id": 1},
                  {"problem_id": 1005}, {"judge_status": "PENDING"}, {"result": "SE"}):
        values = dict(user_id=1, problem_id=1004, result="AC", judge_status="DONE",
                      code="pass", language="python")
        db.add(Submission(**{**values, **extra}))
    db.commit()
    assert app_main.catalog_stats(db) == {1004: {"solvers": 1, "total": 3, "rate": "66.7%"}}
    with TestClient(app_main.app) as client:
        page = client.get("/problems").text
        assert "1004번 문제" in page and "66.7%" in page
        assert "data-bookmark" not in page and "view=saved" not in page
        assert page.count('name="q"') == 1
        assert "data-bookmark" not in client.get("/problems/1004").text


def test_home_and_status_use_same_verdict(db, app_main):
    db.add_all([
        User(id=1, username="tester", password_hash="unused"),
        Problem(id=1, title="sum", description="", input_description="", output_description=""),
    ])
    db.flush()
    db.add(BoardPost(author_id=1, board_type="notice", title="Unique notice"))
    job = Submission(user_id=1, problem_id=1, code="pass", language="python", result="AC",
                     judge_status="JUDGING", memory_kb=16588, created_at=datetime(2026, 12, 24, 20))
    db.add(job)
    db.commit()
    assert app_main.home_recent_submission_logs(db)[0]["time"] == "12.25 05:00:00"
    assert app_main.submission_status_payload(job)["verdict_label"] == "채점 중"
    with TestClient(app_main.app) as client:
        home = client.get("/").text
        assert home.count("Unique notice") == 1 and 'href="/static/goj.svg?v=3"' in home
        assert "tex-svg.js" in home
        page = client.get("/submissions").text
        assert "16,588" in page and "채점 중" in page and "전체 제출" not in page
    job.judge_status = "FAILED"
    assert app_main.submission_status_payload(job)["verdict_label"] == "시스템 에러"
    job.judge_status = "DONE"
    assert app_main.submission_status_payload(job)["verdict"] == "AC"


def test_contest_duration_and_local_dates(app_main):
    assert app_main.format_seconds_korean(86400) == "1일 0시간 0분"
    assert app_main.format_seconds_korean(86399) == "23시간 59분 59초"
    contest = Contest(start_time=datetime(2026, 12, 25, 10), end_time=datetime(2026, 12, 25, 22))
    assert app_main.contest_period(contest) == "2026.12.25 10:00 – 22:00 KST"
    contest.end_time += timedelta(days=1)
    assert app_main.contest_period(contest) == "2026.12.25 10:00 – 2026.12.26 22:00 KST"


def test_worker_and_standalone_math(db, app_main):
    db.add(Problem(id=1101, title="수열", description=r"\(N+1\)", input_description=(
        "정수 $N$을 입력한다.\n$0 < N < 10$\n<script>alert()</script>"), output_description=""))
    db.commit()
    with TestClient(app_main.app) as client:
        for path in ("/", "/login", "/register", "/problems", "/problems/1101", "/submissions",
                     "/contests", "/groups", "/boards/all"):
            page = client.get(path)
            assert page.status_code == 200 and page.text.count("data-worker-label") == 1, path
        assert client.get("/api/worker-count").json()["queue"]["active_workers"] == 0
        detail = client.get("/problems/1101").text
        assert detail.count('class="formula-line"') == 2
        assert "정수 $N$을" in detail and "$0 &lt; N &lt; 10$" in detail
        assert "&lt;script&gt;" in detail


def test_public_contest_identifiers_and_standings(db, app_main):
    start = app_main.now() - timedelta(hours=1)
    end = start + timedelta(hours=2)
    db.add(User(id=1, username="teacher", password_hash="unused"))
    db.flush()
    db.add(Group(id=1, owner_id=1, name="class"))
    db.flush()
    fixtures = [
        (7, "Public live", {}),
        (8, "Public finished", {"end_time": start + timedelta(minutes=20)}),
        (9, "Public upcoming", {"start_time": end, "end_time": end + timedelta(hours=1)}),
        (10, "Hidden results", {"hide_ranking": True}),
        (11, "Private contest", {"is_public": False}),
        (12, "Class exam", {"is_exam_mode": True}),
        (13, "Group contest", {}),
    ]
    for number, title, overrides in fixtures:
        times = {"start_time": start, "end_time": end}
        db.add(Contest(id=number, display_number=number + 40, title=title, description="",
                       **{**times, **overrides}))
    db.flush()
    db.add(GroupContest(group_id=1, contest_id=13, title="Group contest"))
    db.commit()
    with TestClient(app_main.app) as client:
        cards = client.get("/contests").text
        assert 'href="/contests/7"' in cards and '#7 ·' in cards and '#47 ·' not in cards
        assert 'GOJ 대회 #7' in client.get('/contests/7').text
        assert 'href="/ranking"' in cards
        board = client.get('/ranking').text
        assert set(re.findall(r'href="/contests/(\d+)\?tab=ranking"', board)) == {"7", "8"}
        assert all(title not in board for _, title, _ in fixtures[2:])
        assert '현재 순위' in client.get('/contests/7?tab=ranking').text
        past = client.get('/ranking', params={'phase': '종료'}).text
        assert 'Public finished' in past and 'Public live' not in past


def test_signup_date_fallback_guardian_consent_and_policy_navigation(db, app_main):
    from app import signup

    with TestClient(app_main.app) as client:
        page = client.get('/register').text
        assert 'type="date" name="birth_date"' in page and 'hidden disabled' in page
        assert re.findall(r'autocomplete="bday-(\w+)"', page) == ['year', 'month', 'day']
        child = client.get('/register?kind=consent').text
        assert 'name="birth_date"' not in child and 'id="birth-year"' not in child
        assert 'name="mail_consent" required' in child
        assert '법정대리인 이메일 수집 및 이용에 동의합니다.' in child
        for path, name in signup.POLICIES.items():
            policy = client.get(path).text
            assert f'<div class="crumb">{name}</div>' in policy
            assert f'<title>{name} · GOJ</title>' in policy
            assert f'mailto:{signup.CONTACT}' in policy
            if path == '/privacy':
                assert 'href="https://www.privacy.go.kr/"' in policy


def test_sparse_home_feed_keeps_status_and_posts_together(db, app_main):
    db.add(User(id=1, username="student", password_hash="unused"))
    db.flush()
    db.add(BoardPost(author_id=1, board_type="free", title="New post"))
    db.commit()
    with TestClient(app_main.app) as client:
        home = client.get('/').text
        assert 'compact-today' in home and 'compact-feed' in home and 'New post' in home
        db.add_all([BoardPost(author_id=1, board_type="free", title=f"More {i}") for i in range(2)])
        db.commit()
        full = client.get('/').text
        assert 'compact-today' not in full and 'compact-feed' not in full and 'More 1' in full
