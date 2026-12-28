import re
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.models import (
    AlgorithmTag, AuditLog, Contest, ContestEditorial, ContestProblem, ContestQuestion,
    Group, GroupContest, JudgeJob, JudgeLog, Message, Problem, Submission, User,
)
from app.security import hash_password


def login(client, username="student"):
    def token(path):
        return re.search(r'name="csrf-token" content="([^"]+)"', client.get(path).text)[1]
    data = dict(username=username, password="test-password", csrf_token=token("/login"))
    assert client.post("/login", data=data, follow_redirects=False).status_code == 303
    return {"X-CSRF-Token": token("/problems")}


@pytest.fixture
def account(db, app_main):
    password = hash_password("test-password")
    db.add_all([User(id=1, username="student", password_hash=password),
                User(id=2, username="operator", password_hash=password, is_admin=True)])
    db.flush()
    db.add(Group(id=1, owner_id=2, name="Class"))
    db.commit()
    with TestClient(app_main.app) as client:
        yield client


def test_inbox_owner_and_read_boundaries(db, account):
    client = account
    for i in range(1, 29):
        db.add(Message(id=i, user_id=2 if i == 1 else 1, title=f"Mail {i}"))
    db.commit()
    assert client.get("/api/messages/unread").status_code == 401
    headers = login(client)
    assert 'data-unread="27"' in client.get("/problems").text
    assert len(client.get("/messages").context["messages"]) == 25
    assert len(client.get("/messages?page=2").context["messages"]) == 2
    poll = client.get("/api/messages/unread")
    assert poll.json() == {"unread": 27} and poll.headers["cache-control"] == "no-store"
    assert client.post("/messages/2/read").status_code == 403
    assert client.post("/messages/1/read", headers=headers).status_code == 404
    for _ in range(2):
        assert client.post("/messages/2/read", headers=headers).json() == {"unread": 26}
    assert len(client.get("/messages?view=unread&page=2").context["messages"]) == 1
    db.add(Message(id=29, title="New invite", user_id=1, message_type="group_invite",
                   related_group_id=1, action_status="pending"))
    db.commit()
    client.post("/messages/read-all", data={"through": 28}, headers=headers)
    assert client.get("/api/messages/unread").json() == {"unread": 1}
    assert [x.id for x in client.get("/messages?view=pending").context["messages"]] == [29]
    assert client.post("/messages/29/group-invite/reject", headers=headers).status_code == 200
    assert client.get("/api/messages/unread").json() == {"unread": 0}
    db.expire_all()
    assert not db.get(Message, 1).is_read
    assert db.get(Message, 29).action_status == "rejected"


@pytest.fixture
def event(db, app_main, account):
    now = app_main.now()
    db.add(Contest(id=1, title="Winter challenge", description="Round",
                   start_time=now - timedelta(hours=1), end_time=now + timedelta(hours=1)))
    db.add(AlgorithmTag(key="dp", name="DP"))
    db.flush()
    for i in range(1, 4):
        db.add(Problem(id=i, title=f"Task {i}", tags="dp", tier=11, is_contest_only=i == 3,
                       description="", input_description="", output_description="", origin_contest_id=1))
        db.flush()
        db.add(ContestProblem(contest_id=1, problem_id=i, label=chr(64 + i), order_index=i))
    db.flush()
    for i, (pid, cid) in enumerate([(1, 1), (2, 1), (2, None), (3, 1)], 1):
        db.add(Submission(id=i, user_id=1, problem_id=pid, contest_id=cid, result="AC",
                          judge_status="DONE", code="pass", language="python"))
    db.commit()
    return account


def test_profile_counts_contest_solves_once_and_respects_visibility(db, event):
    profile = event.get("/users/student").context
    assert profile["solved_ids"] == [1, 2]
    assert profile["rating_summary"]["solved_count"] == profile["tag_rows"][0]["count"] == 2
    assert profile["ac_count"] == 3
    assert sum(row["count"] for row in profile["difficulty_rows"]) == 2
    db.get(Contest, 1).hide_ranking = True
    db.commit()
    assert event.get("/users/student").context["solved_ids"] == [2]
    login(event)
    assert event.get("/users/student").context["solved_ids"] == [1, 2]
    assert 'data-pid="1" data-state="solved"' in event.get("/problems").text


def test_private_contest_and_editorial_access(db, app_main, event):
    db.get(Contest, 1).is_ended = True
    path = Path("uploads/editorials/1/problem_1_abc.png")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"test image")
    image = "/" + path.as_posix()
    db.add(ContestEditorial(contest_id=1, problem_id=1, image_path=image))
    db.commit()
    assert event.get(image).status_code == 200
    route = "/admin/contests/1/visibility"
    with TestClient(app_main.app) as admin:
        headers = login(admin, "operator")
        assert admin.post(route, headers=headers, data={"visibility": "private"}).status_code == 200
        assert "비공개" in admin.get("/contests").text
        assert "공개로 전환" in admin.get("/contests/1/manage?tab=operations").text
        for username in (None, "student"):
            if username:
                h = login(event)
                assert event.post(route, headers=h, data={"visibility": "public"}).status_code == 403
                assert event.post("/admin/contests/1/delete", headers=h).status_code == 403
            assert "Winter challenge" not in event.get("/contests").text
            for url in ("/contests/1", "/contests/1/problems/A", image):
                assert event.get(url, follow_redirects=False).status_code == 404
        assert admin.post(route, headers=headers, data={"visibility": "public"}).status_code == 200
        assert "Winter challenge" in event.get("/contests").text
        db.add(GroupContest(group_id=1, contest_id=1, title="Class contest"))
        db.commit()
        assert admin.post(route, headers=headers, data={"visibility": "private"}).status_code == 404
        assert admin.post("/admin/contests/1/delete", headers=headers,
                          data={"confirm_text": "대회를 삭제하겠습니다"}).status_code == 404


def test_delete_is_confirmed_idle_scoped_and_recalculates(db, event):
    db.add_all([JudgeJob(submission_id=1), JudgeLog(submission_id=1),
                Message(user_id=1, title="Notice", related_submission_id=1),
                ContestQuestion(contest_id=1, user_id=1, content="Question"),
                ContestEditorial(contest_id=1, problem_id=1, content="Answer")])
    db.commit()
    headers = login(event, "operator")
    url = "/admin/contests/1/delete"
    data = {"confirm_text": "대회를 삭제하겠습니다"}
    assert event.post(url, headers=headers).status_code == 400
    assert event.post(url, headers=headers, data=data).status_code == 409
    db.query(JudgeJob).one().status = "DONE"
    db.commit()
    result = event.post(url, headers=headers, data=data, follow_redirects=False)
    assert result.status_code == 303 and result.headers["location"] == "/contests"
    db.expire_all()
    for model in [Contest, ContestProblem, ContestQuestion, ContestEditorial, JudgeJob, JudgeLog]:
        assert db.query(model).count() == 0
    assert db.query(Message).one().related_submission_id is None
    assert db.query(Problem).filter_by(origin_contest_id=None).count() == 3
    assert db.query(Submission).one().id == 3
    assert db.get(User, 1).solved_count == 1
    assert db.query(AuditLog).filter_by(action="delete_contest").count() == 1


def test_private_at_creation(db, account, app_main):
    headers = login(account, "operator")
    start = app_main.now() + timedelta(days=1)
    data = dict(title="Draft round", description="Draft", private="on",
                start_time=start.strftime("%Y-%m-%dT%H:%M"),
                end_time=(start + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"))
    assert account.post("/admin/contests/new", headers=headers, data=data, follow_redirects=False).status_code == 303
    contest = db.query(Contest).one()
    assert not contest.is_public
    with TestClient(app_main.app) as guest:
        assert "Draft round" not in guest.get("/").text
        assert guest.get(f"/contests/{contest.id}").status_code == 404


def test_contest_workspaces_and_rename(db, event, app_main):
    route = "/admin/contests/1/title"
    manage = "/contests/1/manage"
    headers = login(event)
    assert event.get(manage).status_code == 403
    assert event.post(route, headers=headers, data={"title": "No"}).status_code == 403
    assert route not in event.get("/contests/1?managing=true").text
    with TestClient(app_main.app) as admin:
        auth = login(admin, "operator")
        assert route in admin.get(manage).text
        assert admin.post(route, data={"title": "No"}).status_code == 403
        for title in ("   ", "x" * 201, "a\nb"):
            assert admin.post(route, headers=auth, data={"title": title}).status_code == 400
        db.add(GroupContest(group_id=1, contest_id=1, title="Winter challenge"))
        db.commit()
        assert admin.post(route, headers=auth, data={"title": "  겨울 대회  "}, follow_redirects=False).status_code == 303
    db.expire_all()
    assert db.get(Contest, 1).title == db.query(GroupContest).one().title == "겨울 대회"
    assert db.query(Submission).count() == 4


def test_contest_monitor_access_first_solve_and_control(event, app_main, db):
    admin = event
    # This fixture inserts explicit IDs. Advance the PostgreSQL sequence before the first real insert.
    if db.get_bind().dialect.name == 'postgresql':
        from sqlalchemy import text
        db.execute(text("SELECT setval(pg_get_serial_sequence('submissions','id'), max(id)) FROM submissions"))
        db.commit()
    control = '/admin/contests/1/control'
    headers = login(admin, 'operator')
    with TestClient(app_main.app) as student:
        login_headers = login(student)
        assert student.get('/contests/1/manage?tab=operations').status_code == 403
        assert student.post(control, headers=login_headers, data=dict(action='pause')).status_code == 403
        monitor = admin.get('/contests/1/manage?tab=operations')
        assert monitor.context['preflight']['flagged'] == 3
        assert monitor.context['monitor']['total'] == 3
        assert 'tests 폴더 없음' in monitor.text
        for _ in range(2):
            assert student.get('/contests/1?tab=ranking').text.count('title="최초 정답"') == 3
        def change(act, **extra):
            return admin.post(control, headers=headers, data=dict(action=act, **extra),
                              follow_redirects=False).status_code
        assert change('notice', notice='<script>hi</script>') == 303
        assert '&lt;script&gt;hi' in student.get('/contests/1').text
        assert change('pause', problem_id=2) == 303
        assert student.get('/contests/1/live').json()['problems'] == ['B']
        data = dict(contest_id=1, problem_id=2, code='pass', language='python')
        assert admin.post('/submit', headers=headers, data=data).status_code == 409
        assert change('resume', problem_id=2) == 303
        assert change('pause') == 303
        assert admin.post('/submit', headers=headers, data=data).status_code == 409
        assert change('resume') == 303
        contest = db.get(Contest, 1)
        contest.scoreboard_freeze_enabled = True
        contest.scoreboard_freeze_minutes = 70
        db.commit()
        frozen = app_main.contest_freeze_start_time(contest)
        old = contest.end_time.isoformat()
        assert change('extend', minutes=15, prior_end=old) == 303
        assert change('extend', minutes=15, prior_end=old) == 409
        db.refresh(contest)
        assert app_main.contest_freeze_start_time(contest) == frozen
        assert 'title="최초 정답"' not in admin.get('/contests/1?preview=1&tab=ranking').text
        assert 'title="최초 정답"' not in student.get('/contests/1?tab=ranking').text
        assert admin.post('/submit', headers=headers, data=data, follow_redirects=False).status_code == 303


def test_admin_reference_and_preview_access(event, app_main, db):
    from app.models import CodeRun
    endpoint = '/admin/problems/1/reference'
    with TestClient(app_main.app) as ordinary:
        headers = login(ordinary)
        payload = dict(code='print(1)', language='python')
        assert ordinary.post(endpoint, headers=headers, data=payload).status_code == 403
        admin = login(event, 'operator')
        assert 'id="reference-form"' in event.get('/admin/problems/1/edit').text
        result = event.post(endpoint, headers=admin, data=payload)
        assert result.status_code == 202
        status = '/api/code-runs/' + result.json()['run_id']
        assert ordinary.get(status).status_code == 404
        assert event.get(status).json()['status'] == 'QUEUED'
        assert db.query(CodeRun).one().reference_problem_id == 1
        assert db.query(Submission).count() == 4
        db.get(Contest, 1).hide_ranking = True
        db.commit()
        assert 'tab=ranking' not in event.get('/contests/1?preview=1').text
        assert 'tab=ranking' in event.get('/contests/1').text


REMOVE = "/admin/contests/1/problems/2/remove"
CONFIRM = {"confirm_text": "대회에서 제외하겠습니다"}


def test_contest_detach_permissions(db, event):
    assert event.post(REMOVE, data=CONFIRM, headers=login(event)).status_code == 403
    assert db.get(ContestProblem, (1, 2))


def test_contest_detach_preserves_source_and_other_submissions(db, event):
    headers = login(event, "operator")
    manage = "/contests/1/manage?tab=problems"
    assert REMOVE not in event.get(manage).text
    assert event.post(REMOVE, headers=headers, data=CONFIRM).status_code == 409
    db.query(Submission).filter_by(contest_id=1, problem_id=2).delete()
    db.add(ContestEditorial(contest_id=1, problem_id=2))
    db.commit()
    assert REMOVE in event.get(manage).text
    assert event.post(REMOVE, data=CONFIRM).status_code == 403
    assert event.post(REMOVE, headers=headers).status_code == 400
    response = event.post(REMOVE, headers=headers, data=CONFIRM, follow_redirects=False)
    assert response.status_code == 303
    db.expire_all()
    assert db.get(Problem, 2) and db.get(Submission, 3).contest_id is None
    assert db.query(ContestEditorial).count() == 0
    links = db.query(ContestProblem).order_by(ContestProblem.order_index).all()
    assert [(x.problem_id, x.label, x.order_index) for x in links] == [(1, "A", 0), (3, "B", 1)]
    assert event.post(REMOVE, headers=headers, data=CONFIRM).status_code == 404
    assert [p.id for p in event.get("/contests/1/manage?tab=add-problem").context["public_problems"]] == [2]
    assert event.post("/admin/contests/1/add-existing-problem", headers=headers,
                      data={"problem_id": 2}, follow_redirects=False).status_code == 303
    assert db.get(ContestProblem, (1, 2)).label == "C"


def test_detach_protects_questions_editorials_and_closed_contests(db, event, app_main):
    headers = login(event, "operator")
    db.query(Submission).filter_by(contest_id=1, problem_id=2).delete()
    for record in (ContestQuestion(contest_id=1, user_id=1, problem_id=2, content="Question"),
                   ContestEditorial(contest_id=1, problem_id=2, image_path="example.png"),
                   ContestEditorial(contest_id=1, problem_id=2, content="Solution")):
        db.add(record)
        db.commit()
        assert event.post(REMOVE, headers=headers, data=CONFIRM).status_code == 409
        db.delete(record)
        db.commit()
    db.get(Contest, 1).end_time = app_main.now() - timedelta(minutes=1)
    db.commit()
    assert event.post(REMOVE, headers=headers, data=CONFIRM).status_code == 403
    assert db.get(ContestProblem, (1, 2))


def test_school_manager_can_restore_only_own_private_round_problem(db, event):
    group = db.get(Group, 1)
    group.is_school_group = True
    group.owner_id = 1
    db.add(GroupContest(contest_id=1, group_id=1, title="Class round"))
    db.query(Submission).filter_by(contest_id=1, problem_id=2).delete()
    task = db.get(Problem, 2)
    task.origin_type, task.origin_group_id = "group_contest", 1
    task.is_public, task.is_contest_only = False, True
    task.display_code = "old-B"
    db.commit()
    headers = login(event)
    db.get(Contest, 1).is_exam_mode = True
    db.commit()
    assert event.post(REMOVE, headers=headers, data=CONFIRM).status_code == 403
    db.get(Contest, 1).is_exam_mode = False
    db.commit()
    assert event.post(REMOVE, headers=headers, data=CONFIRM, follow_redirects=False).status_code == 303
    db.expire_all()
    assert db.get(Problem, 2).display_code is None
    catalog = "/contests/1/manage?tab=add-problem"
    add = "/admin/contests/1/add-existing-problem"
    assert [p.id for p in event.get(catalog).context["public_problems"]] == [2]
    task.origin_contest_id = None
    db.commit()
    assert event.get(catalog).context["public_problems"] == []
    assert event.post(add, headers=headers, data={"problem_id": 2}).status_code == 403
    task.origin_contest_id = 1
    db.commit()
    assert event.post(add, headers=headers, data={"problem_id": 2}, follow_redirects=False).status_code == 303
    db.expire_all()
    assert db.get(Problem, 2).display_code.endswith("C")


def test_live_schedule_preserves_submissions_freeze_and_scoring(event, db, app_main):
    headers = login(event, "operator")
    contest = db.get(Contest, 1)
    current = app_main.now().replace(second=0, microsecond=0)
    contest.start_time = current - timedelta(hours=1)
    contest.end_time = current + timedelta(hours=1)
    contest.score_enabled = contest.hide_ranking = contest.submission_paused = True
    contest.scoreboard_freeze_enabled = True
    contest.scoreboard_freeze_minutes = 70
    db.commit()
    cutoff = app_main.contest_freeze_start_time(contest)
    before = app_main.build_contest_rankings(db, contest)[0]["penalty"]
    page = event.get("/contests/1/manage").text
    assert 'name="start_time"' in page and 'name="end_time"' in page and "일정 저장" in page
    fmt = app_main.format_datetime_local
    route = "/admin/contests/1/settings"

    def form(start, end):
        return dict(schedule_only="1", prior_start=contest.start_time.isoformat(),
                    prior_end=contest.end_time.isoformat(), start_time=fmt(start), end_time=fmt(end))

    data = form(contest.start_time - timedelta(minutes=15), current + timedelta(hours=5))
    assert event.post(route, headers=headers, data=data, follow_redirects=False).status_code == 303
    assert event.post(route, headers=headers, data=data).status_code == 409
    db.refresh(contest)
    assert contest.score_enabled and contest.hide_ranking and contest.submission_paused
    assert app_main.contest_freeze_start_time(contest) == cutoff
    assert app_main.build_contest_rankings(db, contest)[0]["penalty"] == before + 3 * 15
    shorter = current + timedelta(minutes=12)
    data = form(contest.start_time, shorter)
    assert event.post(route, headers=headers, data=data, follow_redirects=False).status_code == 303
    db.refresh(contest)
    assert contest.end_time == shorter
    assert app_main.contest_freeze_start_time(contest) == cutoff
    assert db.query(Submission).filter_by(contest_id=1, result="AC").count() == 3
    live = event.get("/contests/1/live").json()
    assert live["start"] == app_main.to_app_epoch_ms(contest.start_time)
    assert live["end"] == app_main.to_app_epoch_ms(shorter)
    assert live["period"] == app_main.contest_period(contest)
    assert db.query(AuditLog).filter_by(action="contest_schedule").count() == 2


def test_schedule_rejects_invalid_or_closed_changes(event, db, app_main):
    route = "/admin/contests/1/settings"
    current = app_main.now().replace(second=0, microsecond=0)
    fmt = app_main.format_datetime_local
    future = fmt(current + timedelta(minutes=15))
    with TestClient(app_main.app) as student:
        assert student.post(route, headers=login(student), data=dict(end_time=future)).status_code == 403
    headers = login(event, "operator")
    contest = db.get(Contest, 1)
    old = contest.start_time, contest.end_time
    db.get(Submission, 1).created_at = app_main.local_to_utc(current - timedelta(minutes=30))
    db.commit()
    for data in [dict(start_time=future), dict(end_time="invalid"),
                 dict(start_time=fmt(current - timedelta(minutes=20))),
                 dict(end_time=fmt(current - timedelta(minutes=1))),
                 dict(end_time=fmt(current - timedelta(hours=2)))]:
        assert event.post(route, headers=headers, data=data).status_code == 400
    db.refresh(contest)
    assert (contest.start_time, contest.end_time) == old
    for ended, end in [(True, old[1]), (False, current - timedelta(minutes=1))]:
        contest.is_ended, contest.end_time = ended, end
        db.commit()
        assert "일정 저장" not in event.get("/contests/1/manage").text
        assert event.post(route, headers=headers, data=dict(end_time=future)).status_code == 409


def test_school_exam_schedule_respects_overlap(event, db, app_main):
    headers = login(event, "operator")
    db.get(Group, 1).is_school_group = True
    contest = db.get(Contest, 1)
    contest.is_exam_mode = True
    other_start = contest.end_time.replace(second=0, microsecond=0) + timedelta(minutes=30)
    db.add(Contest(id=2, title="Other", description="", start_time=other_start,
                   end_time=other_start + timedelta(hours=1), is_exam_mode=True))
    db.flush()
    db.add_all([GroupContest(group_id=1, contest_id=i, title="Exam") for i in (1, 2)])
    db.commit()
    route = "/admin/contests/1/settings"
    for extra, status in [(1, 400), (0, 303)]:
        end = app_main.format_datetime_local(other_start + timedelta(minutes=extra))
        assert event.post(route, headers=headers, data=dict(end_time=end), follow_redirects=False).status_code == status
    db.refresh(contest)
    assert contest.is_exam_mode and contest.is_public and contest.end_time == other_start


def test_schedule_before_start_and_concurrent_extension(event, db, app_main):
    headers = login(event, "operator")
    route = "/admin/contests/1/settings"
    start = app_main.now().replace(second=0, microsecond=0) + timedelta(hours=2)
    contest = Contest(id=2, title="Upcoming", description="", start_time=start,
                      end_time=start + timedelta(hours=1), hide_ranking=True)
    db.add(contest)
    db.commit()
    fmt = app_main.format_datetime_local
    data = dict(schedule_only="1", prior_start=start.isoformat(), prior_end=contest.end_time.isoformat(),
                start_time=fmt(start + timedelta(minutes=10)), end_time=fmt(start + timedelta(minutes=40)))
    assert event.post("/admin/contests/2/settings", headers=headers, data=data, follow_redirects=False).status_code == 303
    db.refresh(contest)
    assert contest.hide_ranking and fmt(contest.start_time) == data["start_time"]
    live = db.get(Contest, 1)
    old_end = live.end_time
    stale = dict(prior_start=live.start_time.isoformat(), prior_end=old_end.isoformat())
    assert event.post("/admin/contests/1/control", headers=headers, follow_redirects=False,
                      data=dict(action="extend", prior_end=old_end.isoformat(), minutes=20)).status_code == 303
    assert event.post(route, headers=headers, data=dict(stale, hide_ranking="on")).status_code == 409
    assert event.post(route, headers=headers, data=dict(stale, schedule_only="1",
                      start_time=fmt(live.start_time), end_time=fmt(old_end))).status_code == 409
    db.refresh(live)
    assert live.end_time == old_end + timedelta(minutes=20) and not live.hide_ranking


@pytest.mark.parametrize("count", [1, 36])
def test_admin_edits_no_input_problem_without_rewriting_tests(account, db, app_main, count):
    from app.cases import read_cases
    from app.models import ProblemExample

    problem = Problem(id=1109, title="Output only", description="Print OK", input_description="None",
                      output_description="OK", is_contest_only=True, time_limit=1, memory_limit=128)
    problem.examples = [ProblemExample(input_text="", output_text="OK", order_index=0)]
    db.add(problem)
    db.commit()
    folder = Path("problems/1109/tests")
    folder.mkdir(parents=True)
    for n in range(1, count + 1):
        (folder / f"{n}.in").write_bytes(b"")
        (folder / f"{n}.out").write_bytes(b"OK\r\n")
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    assert app_main.testcase_status_for_problem(1109)["ok"]
    headers = login(account, "operator")
    path = "/admin/problems/1109/edit"
    page = account.get(path)
    assert '<textarea name="test_inputs" required' not in page.text
    assert f"입력이 없는 테스트가 {count}개" in page.text
    form = dict(title=problem.title, description=problem.description, input_description="None",
                output_description="OK", time_limit=3, memory_limit=128, is_judge_ready="on")
    for field in ("sample_inputs", "sample_outputs", "test_inputs", "test_outputs"):
        form[field] = page.context[field].replace("\n", "\r\n")
    assert account.post(path, data=form, headers=headers, follow_redirects=False).status_code == 303
    db.refresh(problem)
    assert problem.time_limit == 3 and problem.is_judge_ready
    assert [(e.input_text, e.output_text) for e in problem.examples] == [("", "OK")]
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
    assert read_cases(1109) == [["", "OK\n"]] * count
    meta = (folder.parent / "meta.json").read_bytes()
    for invalid in (dict(test_outputs="A\n---\nB"), dict(sample_inputs="1\n---\n2", test_outputs="changed")):
        result = account.post(path, headers=headers, data=dict(form, title="invalid", **invalid))
        assert "입력 수와 출력 수가 다릅니다" in result.text
        assert (folder.parent / "meta.json").read_bytes() == meta
        assert {p.name: p.read_bytes() for p in folder.iterdir()} == before


def test_empty_inputs_keep_positions_and_real_mismatches_fail(db, app_main):
    from app.cases import read_cases
    from app.problem_data import parse_io_pairs

    inputs = "---\r\nabc\r\n --- \r\n---\r\nx\r\n---"
    outputs = "\n---\n".join("ABCDE")
    app_main.save_problem_files(2, "test", "p", "i", "o", 1, 128, inputs, outputs)
    assert read_cases(2) == [["", "A\n"], ["abc\n", "B\n"], ["", "C\n"], ["x\n", "D\n"], ["", "E\n"]]
    assert parse_io_pairs("", "", examples=True) == []
    assert parse_io_pairs("", "ok") == [("", "ok")]
    with pytest.raises(ValueError, match="입력 1개, 출력 2개"):
        parse_io_pairs("", "a\n---\nb")
    with pytest.raises(ValueError, match="2번째"):
        parse_io_pairs("a\n---\nb\n---\nc", "A\n---\n---\nC")
    with pytest.raises(ValueError):
        parse_io_pairs("", "")
