import io
import re
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import authoring, signup
from app.models import BoardComment, BoardPost, Problem, StudyEntry, Submission, User, SignupChallenge
from app.security import hash_password, verify_password


def csrf(client):
    page = client.get("/login")
    client.headers.update({"X-CSRF-Token": re.search(r'name="csrf-token" content="([^"]+)"', page.text)[1]})


def login(client, name="learner"):
    csrf(client)
    data = {"username": name, "password": "account-test"}
    assert client.post("/login", data=data, follow_redirects=False).status_code == 303


@pytest.fixture
def student(db, app_main):
    password = hash_password("account-test")
    db.add_all([User(id=1, username="learner", password_hash=password,
                     email="student@example.org", email_verified_at=app_main.utc_now()),
                User(id=2, username="peer", password_hash=password),
                Problem(id=1000, title="Published", description="", input_description="", output_description=""),
                Problem(id=1001, title="Hidden", description="", input_description="", output_description="", is_public=False)])
    db.commit()
    with TestClient(app_main.app) as client:
        login(client)
        yield client


def test_markdown_and_legacy_text(student, app_main):
    text = "**test** #1000 $x<y$ <script>bad()</script>\n\n>! spoiler\n\n|a|b|\n|---|---|\n|1|2|"
    source = authoring.MARK + "\r\n" + text
    legacy = str(app_main.statement_text(text))
    assert "**test**" in legacy and "<script>" not in legacy and "<strong>" not in legacy
    preview = student.post("/writing/preview", data=dict(source=source)).text
    assert preview == str(app_main.rich_text(source))
    for string in ("<strong>test", "/problems/1000", "x&lt;y", "스포일러", "<table>"):
        assert string in preview
    assert "<script>" not in preview
    bad = "[x](javascript:alert) ![x](https://example.com) ![x](data:image/svg+xml;base64,foo)"
    assert "href=" not in authoring.render(authoring.MARK + bad)
    assert "<img" not in authoring.render(authoring.MARK + bad)
    code = chr(96)*3
    rendered = authoring.render(authoring.MARK + code + 'python\nprint("<b>")\n' + code)
    assert "snippet" in rendered and "<b>" not in rendered and "print" in rendered
    assert student.post("/writing/preview", data={"source": "a" * (authoring.LIMIT+1)}).status_code == 413


def test_public_question_links_and_answer_scope(student, app_main, db):
    row = Submission(user_id=1, problem_id=1000, code="unique_source", language="python",
                     result="WA", judge_status="DONE", visibility="private")
    db.add(row)
    db.commit()
    post = dict(title="Question", content="body", problem_number="1000", submission_number=row.id)
    path = "/boards/question/new"
    assert student.post(path, data=post).status_code == 400
    row.visibility = "public"
    row.user_id = 2
    db.commit()
    assert student.post(path, data=post).status_code == 400
    row.user_id = 1
    db.commit()
    suggestion = student.get(f"/boards/question?problem=1000&submission={row.id}")
    assert f'placeholder="제출 번호" value="{row.id}"' in suggestion.text
    page = student.post(path, data=post)
    assert "unique_source" in page.text
    url = page.url.path
    with TestClient(app_main.app) as guest:
        assert "unique_source" not in guest.get(url).text
    row.visibility = "private"
    db.commit()
    assert "unique_source" not in student.get(url).text
    question = db.query(BoardPost).one()
    other = BoardPost(author_id=1, title="Other", content="Other")
    db.add(other)
    db.flush()
    a = BoardComment(post_id=other.id, author_id=2, content="unrelated")
    b = BoardComment(post_id=question.id, author_id=2, content="answer")
    db.add_all([a,b])
    db.commit()
    assert student.post(url + "/answer", data={"comment_id": a.id}).status_code == 400
    assert "채택된 답변" in student.post(url + "/answer", data={"comment_id": b.id}).text
    assert "Question" not in student.get("/boards/question?problem=1000&unanswered=1").text
    login(student, "peer")
    assert student.post(url + "/answer", data={"comment_id": 0}).status_code == 403
    page = student.post(url + f"/comments/{b.id}/delete")
    assert "채택된 답변" not in page.text
    assert "Question" in student.get("/boards/question?unanswered=1").text


def test_study_privacy_and_progress(student, db, app_main):
    payload = dict(problem_id=1000, shelf="DP", memo="study_private")
    assert student.post("/study", data=payload | dict(problem_id=1001)).status_code == 404
    db.add(Submission(user_id=1, problem_id=1000, language="c", code="", judge_status="DONE", result="WA"))
    db.commit()
    page = student.post("/study", data=payload)
    assert "study_private" in page.text and "최근 제출" in page.text
    assert student.post("/study", data=payload).status_code == 409
    db.add(Submission(user_id=1, problem_id=1000, language="c", code="", judge_status="DONE", result="AC"))
    db.commit()
    page = student.get("/study")
    assert "1 / 1 해결" in page.text and "지금은 다시 풀 문제가 없어요." in page.text
    login(student, "peer")
    assert "study_private" not in student.get("/study").text
    student.post("/study", data=payload | dict(action="remove"))
    assert db.query(StudyEntry).count() == 1
    with zipfile.ZipFile(io.BytesIO(app_main.build_backup_zip(db))) as archive:
        assert b"study_private" in archive.read("db/study_entries.json")
    db.get(Problem, 1000).is_public = False
    db.commit()
    login(student)
    assert "study_private" not in student.get("/study").text


def test_recovery_and_invalidated_sessions(student, app_main, db, monkeypatch):
    mail = []
    monkeypatch.setattr(signup, "deliver", lambda to, subject, body: mail.append(body))
    with TestClient(app_main.app) as guest:
        csrf(guest)
        send = dict(username="learner", email="student@example.org", action="send")
        message = "입력 정보가 일치하는 일반 계정이면"
        assert message in guest.post("/account/reset", data=send | dict(username="missing")).text
        assert not mail
        assert message in guest.post("/account/reset", data=send).text
        code = re.search(r"인증번호 (\d{8})", mail[0])[1]
        form = send | dict(code=code, action="confirm", new_password="changed-test", confirm="changed-test")
        assert guest.post("/account/reset", data=form | dict(code="wrong"), follow_redirects=False).status_code == 200
        assert guest.post("/account/reset", data=form, follow_redirects=False).status_code == 303
        csrf(guest)
        assert guest.post("/account/reset", data=form, follow_redirects=False).status_code == 200
        assert verify_password("changed-test", db.get(User, 1).password_hash)
        assert student.get("/study").status_code == 401


def test_new_email_verification_and_old_reset_code(student, db, app_main, monkeypatch):
    mail = []
    monkeypatch.setattr(signup, "deliver", lambda to, subject, body: mail.append(body))
    user = db.get(User, 1)
    old = signup.credential(user)
    signup.issue(db, user.email, "test", "reset", app_main.utc_now(), binding=old)
    form = dict(email="other@example.org", password="account-test", action="send")
    student.post("/account/email", data=form | dict(password="wrong"))
    assert len(mail) == 1
    student.post("/account/email", data=form)
    form.update(action="confirm", code=re.search(r"인증번호 (\d{8})", mail[1])[1])
    assert student.post("/account/email", data=form, follow_redirects=False).status_code == 303
    db.refresh(user)
    assert user.email == form["email"] and signup.credential(user) != old
    assert student.get("/account/email").status_code == 401
    assert not db.query(SignupChallenge).filter_by(purpose="change_email").one().digest
    assert not signup.consume(db, "student@example.org", "reset", re.search(r"인증번호 (\d{8})", mail[0])[1],
                              app_main.utc_now(), binding=signup.credential(user))


@pytest.mark.parametrize("update", [dict(is_admin=True), dict(student_id="7"), dict(guardian_email="g@example.org"),
                                    dict(must_change_password=True), dict(email_verified_at=None)])
def test_managed_accounts_do_not_use_self_recovery(student, db, update):
    user = db.get(User, 1)
    for key, value in update.items():
        setattr(user, key, value)
    assert not signup.verified_account(user)


def test_run_is_private_and_ungraded(student, db, app_main):
    from app.models import CodeRun, JudgeJob
    from datetime import timedelta
    path = '/api/code-runs'
    data = dict(problem_id=1000, language='python', code='print(input())', stdin='private example')
    assert 'codemirror.js' in student.get('/problems/1000').text
    with TestClient(app_main.app) as other:
        assert other.post(path, data=data).status_code == 403
        login(other, 'peer')
        for changed, status in [({'problem_id': 1001}, 403), ({'language':'ruby'}, 400),
                                ({'stdin':'x'*16385}, 400), ({'code':' '}, 400),
                                ({'practice_id': 9, 'contest_id': 2}, 400)]:
            assert student.post(path, data={**data, **changed}).status_code == status
        resp = student.post(path, data=data)
        assert resp.status_code == 202
        url = path + '/' + resp.json()['run_id']
        assert student.post(path, data=data).status_code == 429
        assert other.get(url).status_code == 404
        result = student.get(url)
        assert result.json()['status'] == 'QUEUED' and 'private example' not in result.text
        assert result.headers['cache-control'] == 'no-store'
        assert not db.query(Submission).count() and not db.query(JudgeJob).count()
        with zipfile.ZipFile(io.BytesIO(app_main.build_backup_zip(db))) as archive:
            assert 'db/code_runs.json' not in archive.namelist()
        db.query(CodeRun).update({'expires': app_main.utc_now() - timedelta(seconds=1)})
        db.commit()
        assert student.get(url).status_code == 404
        assert student.post(path, data=data).status_code == 202


def test_scratch_run_respects_ban_and_exam(student, db, app_main):
    from app.models import Contest, ContestProblem
    from datetime import timedelta
    now = app_main.now()
    db.add(Contest(id=1, title='Exam', description='', is_exam_mode=True, start_time=now-timedelta(minutes=5),
                   end_time=now+timedelta(minutes=5)))
    db.flush()
    db.add(ContestProblem(problem_id=1000, contest_id=1, label='A', order_index=0))
    db.commit()
    data = dict(problem_id=1000, language='python', code='print(1)')
    assert student.post('/api/code-runs', data={**data, 'contest_id':1}).status_code == 403
    db.get(User, 1).submit_banned_until = now + timedelta(hours=1)
    db.commit()
    assert student.post('/api/code-runs', data=data).status_code == 403


def test_editor_history_is_scoped_to_owner_language_and_context(student, db, app_main):
    from app.models import Contest, ContestProblem
    from datetime import timedelta
    now = app_main.now()
    db.add(Contest(id=2, title="Round", description="", start_time=now-timedelta(minutes=1),
                   end_time=now+timedelta(minutes=30)))
    db.flush()
    db.add(ContestProblem(contest_id=2, problem_id=1000))
    for uid, lang, event, code in [(1, 'python', None, 'mine'), (2, 'python', None, 'peer'),
                                   (1, 'cpp', None, 'cpp'), (1, 'python', 2, 'event')]:
        db.add(Submission(user_id=uid, language=lang, problem_id=1000, visibility='private',
                          contest_id=event, code=code, result='WA'))
    db.commit()
    url = '/api/editor/history?problem_id=1000&language=python'
    response = student.get(url)
    assert [r['code'] for r in response.json()] == ['mine']
    assert 'no-store' in response.headers['cache-control']
    assert [r['code'] for r in student.get(url+'&contest_id=2').json()] == ['event']
    db.get(Contest, 2).is_exam_mode = True
    db.commit()
    assert student.get(url+'&contest_id=2').status_code == 403
    assert 'id="save-draft"' not in student.get('/contests/2/problems/A').text
