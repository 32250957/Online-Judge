import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.models import (
    BoardPost, Contest, Group, GroupContest, GroupMember, GroupPractice,
    GroupPracticeProblem, Problem, Submission, User,
)
from app.security import hash_password


def token(page):
    return re.search(r'name="csrf-token" content="([^"]+)"', page.text)[1]


def login(client, username):
    data = dict(username=username, password="test-password", csrf_token=token(client.get("/login")))
    assert client.post("/login", data=data, follow_redirects=False).status_code == 303
    return token(client.get("/groups"))


@pytest.fixture
def classroom(db, app_main):
    password = hash_password("test-password")
    for i, username in enumerate(("teacher", "student", "assistant", "visitor", "operator"), 1):
        db.add(User(id=i, username=username, password_hash=password, is_admin=i == 5,
                    full_name=f"realname{i}", student_id=f"private{i}"))
    for i in range(1, 4):
        db.add(Problem(id=i, title=f"Problem {i}", description="", input_description="", output_description=""))
    now = app_main.now()
    db.add(Contest(id=1, title="Unpublished", description="", is_public=False,
                   start_time=now + timedelta(days=1), end_time=now + timedelta(days=2)))
    db.flush()
    db.add_all([
        Group(id=1, name="Class", owner_id=1, is_school_group=True, school_group_request_status="approved"),
        Group(id=2, name="Study", owner_id=1, school_group_request_status="pending"),
        Group(id=3, name="Hidden group", owner_id=1, is_public=False),
    ])
    db.flush()
    for i, role in enumerate(("owner", "member", "admin"), 1):
        db.add(GroupMember(group_id=1, user_id=i, role=role))
    db.add(GroupContest(group_id=1, contest_id=1, title="Unpublished"))
    db.add(BoardPost(board_scope="group", group_id=1, board_type="notice", author_id=1,
                     title="Member notice", content="Only members"))
    for pid, gid, days in [(1, 1, 2), (2, 1, 4), (3, 2, 1), (4, 1, -1), (5, 1, 7)]:
        db.add(GroupPractice(id=pid, group_id=gid, title=f"Exercise {pid}",
                             start_time=now + timedelta(days=5) if pid == 5 else None,
                             end_time=now + timedelta(days=days)))
    db.flush()
    for pid in range(1, 6):
        for problem in range(1, 4):
            db.add(GroupPracticeProblem(practice_id=pid, problem_id=problem, order_index=problem))
    for uid, practice, problem, result in [(2, 1, 1, "AC"), (2, 1, 3, "WA"), (2, 2, 3, "AC"),
                                           (1, 1, 2, "AC"), (2, None, 3, "AC")]:
        db.add(Submission(user_id=uid, practice_id=practice, problem_id=problem,
                          language="python", code="pass", result=result, judge_status="DONE"))
    db.commit()
    with TestClient(app_main.app) as client:
        yield client


def test_guest_and_pending_request_do_not_get_member_data(classroom):
    client = classroom
    assert "Hidden group" not in client.get("/groups").text
    assert client.get("/groups/3").status_code == 404
    assert client.get("/groups/1/admin").status_code == 401
    for suffix in ("", "?tab=members", "?board_type=notice"):
        html = client.get("/groups/1" + suffix).text
        for text in ("Member notice", "private2", "realname2", "Exercise 1", "내 학습 기록"):
            assert text not in html
    csrf = login(client, "visitor")
    page = client.post("/groups/1/join", data={"csrf_token": csrf})
    assert "가입 승인 대기 중" in page.text and "Member notice" not in page.text
    assert client.get("/groups/1/admin").status_code == 403


def test_class_home_continues_current_students_attempt(classroom):
    client = classroom
    csrf = login(client, "student")
    html = client.get("/groups/1").text
    assert "내 학습 기록" in html and "1 / 3 완료" in html and "Member notice" in html
    assert 'href="/groups/1/practices/1/problems/3">과제 이어 풀기' in html
    assert "Unpublished" not in html and "그룹 관리" not in html
    assert "Unpublished" not in client.get("/groups/1?tab=contests").text
    assert "private2" not in client.get("/groups/1?tab=members").text
    assert "realname2" not in client.get("/groups/1?tab=members").text
    assert 'value="notice"' not in client.get("/groups/1?tab=board").text
    assert client.get("/groups/1/admin?tab=members").status_code == 403
    assert client.post("/groups/1/home-practice", data=dict(csrf_token=csrf, practice_id=2)).status_code == 403
    assert "Class" in client.get("/groups?scope=mine").text
    assert "Study" not in client.get("/groups?scope=mine").text
    assert "Study" not in client.get("/groups?scope=school").text
    assert "1 / 3문제" in client.get("/groups/1/practices/1").text
    problem = client.get("/groups/1/practices/1/problems/3").text
    assert 'name="practice_id" value="1"' in problem
    assert 'href="/groups/1/practices/1"' in problem


def test_home_assignment_selection_and_school_gate(classroom):
    client = classroom
    csrf = login(client, "teacher")

    def choose(group, practice):
        return client.post(f"/groups/{group}/home-practice", data=dict(csrf_token=csrf, practice_id=practice))

    assert choose(2, 3).status_code == 403
    assert choose(1, 3).status_code == 400
    assert choose(1, 4).status_code == 400
    assert choose(1, 5).status_code == 200
    assert client.get("/groups/1").context["featured"]["item"].id == 1
    assert choose(1, 2).status_code == 200
    assert client.get("/groups/1").context["featured"]["item"].id == 2
    assert choose(1, 0).status_code == 200
    assert client.get("/groups/1").context["featured"]["item"].id == 1
    assert "내 학습 기록" not in client.get("/groups/2").text
    assert "대표 과제" not in client.get("/groups/2/admin?tab=practice").text
    assert "bulk-add" not in client.get("/groups/2/admin?tab=join").text
    assert "bulk-reset-password" not in client.get("/groups/2/admin?tab=members").text
    assert "is_exam_mode" not in client.get("/groups/2/admin?tab=contests").text
    assert "그룹 삭제" in client.get("/groups/1/admin?tab=settings").text


@pytest.mark.parametrize("account", ["assistant", "operator"])
def test_group_management_by_role(classroom, account):
    client = classroom
    csrf = login(client, account)
    pages = {}
    for tab in ("overview", "members", "join", "practice", "problemsets", "contests", "notify", "settings"):
        response = client.get("/groups/1/admin?tab=" + tab)
        assert response.status_code == 200
        pages[tab] = response.text
    assert "private2" in pages["members"] and "bulk-add" in pages["join"]
    assert "Unpublished" in pages["contests"]
    assert "is_exam_mode" in pages["contests"]
    if account == "assistant":
        assert "그룹 삭제" not in pages["settings"] and "bulk-role" not in pages["members"]
        assert client.post("/groups/1/members/bulk-role", data=dict(
            csrf_token=csrf, member_ids=[2], role="admin")).status_code == 403
    else:
        assert "그룹 삭제" in pages["settings"]
        assert "Hidden group" in client.get("/groups").text
    response = client.post("/groups/1/invite", data=dict(csrf_token=csrf, username="missing-account"))
    assert response.url.path == "/groups/1/admin" and "존재하지 않는 사용자" in response.text


def test_class_csv_skips_duplicates_and_returns_to_admin(classroom):
    csrf = login(classroom, "teacher")
    form = dict(csrf_token=csrf, csv_text="username\nvisitor\nvisitor\nmissing\nstudent")
    assert classroom.post("/groups/2/members/bulk-add", data=form).status_code == 403
    added = classroom.post("/groups/1/members/bulk-add", data=form)
    assert added.url.path == "/groups/1/admin" and "회원 1명 추가 · 3건 건너뜀" in added.text
    assert "visitor" in classroom.get("/groups/1/admin?tab=members").text


def test_only_approved_class_managers_can_give_individual_feedback(classroom, db):
    from app.models import Message
    data = dict(csrf_token=login(classroom, "teacher"), student=2, content="Use two loops")
    url = "/groups/1/practices/1/feedback"
    assert classroom.post(url, data=data | dict(student=4)).status_code == 404
    assert classroom.post("/groups/1/practices/3/feedback", data=data).status_code == 404
    assert classroom.post("/groups/2/practices/3/feedback", data=data).status_code == 403
    assert classroom.post(url, data=data, follow_redirects=False).status_code == 303
    data.update(csrf_token=login(classroom, "student"))
    assert classroom.post(url, data=data).status_code == 403
    assert "Use two loops" in classroom.get("/messages").text
    assert db.query(Message).filter_by(message_type="feedback").one().user_id == 2


def test_assignment_review_and_linked_feedback(classroom, db):
    from app.models import Message
    client = classroom
    db.get(Submission, 2).code = '<script>teacher_private</script>'
    db.add(Submission(user_id=2, practice_id=1, problem_id=3, language='python',
                      result='RE', code='second', judge_status='DONE'))
    db.add(Submission(user_id=2, practice_id=3, problem_id=3, language='python', code='foreign'))
    db.add(Submission(user_id=2, practice_id=1, contest_id=1, problem_id=3, language='python', code='exam'))
    db.commit()
    path = '/groups/1/classroom'
    assert client.get(path).status_code == 401
    csrf = login(client, 'teacher')
    assert client.get('/groups/2/classroom').status_code == 403
    listing = client.get(path + '?practice=1&student=2').text
    assert '도움 필요 · 1문제' in listing and 'teacher_private' not in listing
    assert 'submission=2#review' in listing and 'submission=3#review' not in listing
    for sid in (5, 7, 8):
        assert client.get(path + f'?submission={sid}').status_code == 404
    review = client.get(path + '?submission=2')
    assert 'teacher_private' in review.text and '<script>teacher_private' not in review.text
    assert 'no-store' in review.headers['cache-control']
    data = dict(csrf_token=csrf, student=2, submission_id=2, content='Check the boundary')
    send = '/groups/1/practices/1/feedback'
    for changed in [dict(student=3), dict(submission_id=3), dict(submission_id=5), dict(submission_id=7)]:
        assert client.post(send, data={**data, **changed}).status_code == 404
    assert '피드백을 보냈어요' in client.post(send, data=data).text
    assert 'submission=2#review' not in client.get(path + '?verdict=unreviewed').text
    msg = db.query(Message).filter_by(message_type='feedback').one()
    assert (msg.user_id, msg.related_submission_id, msg.related_group_id) == (2, 2, 1)
    db.get(Problem, 3).force_private_submission = True
    db.commit()
    assert 'teacher_private' not in client.get(path + '?submission=2').text
    db.query(GroupMember).filter_by(user_id=2, group_id=1).delete()
    db.commit()
    assert client.get(path + '?submission=2').status_code == 404


def test_student_cannot_open_class_review(classroom):
    login(classroom, 'student')
    assert classroom.get('/groups/1/classroom?submission=4').status_code == 403
    assert 'classroom?' not in classroom.get('/groups/1/practices/1').text


def test_live_class_actions_gradebook_and_followup(classroom, db):
    from app.models import Message
    client = classroom
    action = '/groups/1/practices/1/class-action'
    token = login(client, 'student')
    assert client.get('/groups/1/classroom/grades.csv').status_code == 403
    assert client.post(action, data=dict(csrf_token=token, act='remind')).status_code == 403
    assert client.post(action, data=dict(csrf_token=token, act='help')).status_code == 200
    token = login(client, 'teacher')
    assert '도움 요청 · Exercise 1' in client.get('/groups/1/classroom').text
    assert client.post(action, data=dict(csrf_token=token, act='resolve', student=2)).status_code == 200
    assert '도움 요청 · Exercise 1' not in client.get('/groups/1/classroom').text
    grades = client.get('/groups/1/classroom/grades.csv')
    assert 'private2,realname2,student,2,12' in grades.text and 'visitor' not in grades.text
    for _ in range(2):
        assert client.post('/groups/1/practices/2/class-action', data=dict(csrf_token=token, act='remind')).status_code == 200
    assert db.query(Message).filter_by(message_type='reminder').count() == 0
    db.add(GroupMember(group_id=1, user_id=4, role='member'))
    db.commit()
    for _ in range(2):
        assert client.post('/groups/1/practices/2/class-action', data=dict(csrf_token=token, act='remind')).status_code == 200
    assert db.query(Message).filter_by(message_type='reminder').one().user_id == 4
    for _ in range(2):
        assert client.post('/groups/1/practices/3/class-action', data=dict(csrf_token=token, act='remind')).status_code == 404
    data = dict(csrf_token=token, student=2, submission_id=2, line=5, content='Check this')
    feedback = '/groups/1/practices/1/feedback'
    assert client.post(feedback, data=data).status_code == 400
    assert client.post(feedback, data={**data,'line':1}).status_code == 200
    msg = db.query(Message).filter_by(message_type='feedback').one()
    assert '1행' in msg.title and not msg.is_read
    msg.is_read = True
    db.add(Submission(user_id=2, practice_id=1, problem_id=3, language='python', result='AC',
                      code='pass', created_at=msg.created_at+timedelta(seconds=3)))
    db.commit()
    assert '읽음 · 재제출' in client.get('/groups/1/classroom').text


def test_assessment_roles_release_and_reset(classroom, db):
    from app.models import PracticeMark
    url = "/groups/1/practices/1/assessment"
    c = classroom
    csrf = login(c, 'student')
    assert c.get(url).status_code == 403
    assert c.get(url+'.csv').status_code == 403
    assert c.post(url, data=dict(csrf_token=csrf, action='release')).status_code == 403
    csrf = login(c, 'teacher')
    assert c.get(url).status_code == 200
    assert c.get('/groups/2/practices/3/assessment').status_code == 403
    assert c.get('/groups/1/practices/3/assessment').status_code == 404
    item = db.query(GroupPracticeProblem).filter_by(practice_id=1, problem_id=3).one()
    data = dict(student=2, item_id=item.id, csrf_token=csrf, action='mark', points=65, note='<b>good effort</b>')
    assert c.post(url,data=data|dict(student=4)).status_code == 404
    assert c.post(url,data=data|dict(item_id=4)).status_code == 404
    assert c.post(url,data=data|dict(points=105)).status_code == 422
    assert c.post(url,data=data|dict(note=' ')).status_code == 400
    assert '165 / 300점' in c.post(url,data=data).text
    assert c.post(url,data=data).status_code == 409
    mark = db.get(PracticeMark,(item.id,2))
    assert mark.points == 65
    assert '미해결,정시,0,65,수동' in c.get(url+'.csv').text
    assert c.post(url,data=dict(csrf_token=csrf,action='release')).status_code == 200
    login(c,'student')
    page = c.get(url)
    assert '165 / 300점' in page.text and '&lt;b&gt;good effort&lt;/b&gt;' in page.text
    assert 'name="points"' not in page.text and 'private1' not in page.text
    assert c.get(url+'?student=3').status_code == 403
    csrf=login(c,'teacher')
    reset = dict(data,action="reset",csrf_token=csrf,version=mark.updated_at.isoformat())
    assert '100 / 300점' in c.post(url,data=reset).text
    assert db.query(Submission).filter_by(practice_id=1,user_id=2,result='WA').count()==1


def test_late_window_and_growth_scope(classroom, db, app_main):
    from app.time_utils import local_to_utc
    c = classroom
    csrf=login(c,'teacher')
    url = '/groups/1/practices/4/assessment'
    practice = db.get(GroupPractice,4)
    old = practice.end_time
    data = dict(csrf_token=csrf,action='extend',until='2020-01-01T09:30')
    assert c.post(url,data=data).status_code==400
    new = app_main.now()+timedelta(days=2)
    for delta in [0,1]:
        data['until']=(new+timedelta(days=delta)).strftime('%Y-%m-%dT%H:%M')
        assert c.post(url,data=data).status_code==200
    db.refresh(practice)
    assert app_main.group_practice_is_open(practice) and practice.due_at == old
    db.get(Problem,1).tags='dp'
    db.get(Problem,3).tags='dp'
    for problem, seconds in [(1,0),(2,1)]:
        db.add(Submission(user_id=2,practice_id=4,problem_id=problem,language='python',code='pass',
                          result='AC',judge_status='DONE',created_at=local_to_utc(old)+timedelta(seconds=seconds)))
    db.commit()
    csv=c.get(url+'.csv').text
    assert 'student,1,해결,정시' in csv and 'student,2,해결,지각' in csv
    assert c.get('/groups/1/growth?student=4').status_code==404
    login(c,'student')
    assert c.get('/groups/1/growth?student=3').status_code==403
    assert c.get('/groups/2/growth').status_code==403
    report=c.get('/groups/1/growth').context['report']
    assert report['total']==3 and report['solved']==3
    assert report['tags'][0]['tried']==2
    assert sum(w['solved'] for w in report['weeks'])==3


def test_status_and_exam_visibility(classroom, db, app_main):
    c=classroom
    queued = db.get(Submission,1)
    queued.judge_status='JUDGING'
    db.commit()
    login(c,'student')
    board = c.get('/my-submissions?result=JUDGING&page=abc&per_page=x',headers={'X-GOJ-View':'rows'})
    assert 'data-submission-id="1"' in board.text and 'pass' not in board.text
    assert 'data-submission-id="1"' not in c.get('/my-submissions?result=AC').text
    assert 'data-submission-id=' not in c.get('/submissions?problem_id=' + '9'*150).text
    assert 'data-submission-id="1"' in c.get('/submissions?username=stu').text
    exam=db.get(Contest,1)
    exam.start_time=app_main.now()-timedelta(minutes=1)
    exam.end_time=app_main.now()+timedelta(minutes=30)
    exam.is_exam_mode=exam.is_public=True
    for uid in (2,3):
        db.add(Submission(user_id=uid,problem_id=1,contest_id=1,language='python',code='pass'))
    db.commit()
    assert c.get('/groups/1/growth',follow_redirects=False).status_code==303
    assert c.get('/submissions/7').status_code==404
    assert c.get('/submissions/6').status_code==200
    assert [s['id'] for s in c.get('/api/submissions/status-bulk?ids=1,6,7').json()['submissions']]==[6]


def test_assessment_zip_roundtrip_and_legacy_archive(classroom, db, app_main):
    import io
    import zipfile
    import json
    from pathlib import Path
    from app.models import PracticeMark

    for name in ('problems', 'uploads'):
        Path(name).mkdir(exist_ok=True)
    db.add(PracticeMark(item_id=1, student_id=2, points=85, note='한글 평가', updated_at=app_main.utc_now()))
    db.get(GroupPractice,1).grades_visible=True
    db.commit()
    data=app_main.build_backup_zip(db)
    db.query(PracticeMark).delete()
    db.commit()
    app_main.restore_backup_zip(db,data)
    assert db.get(PracticeMark,(1,2)).note=='한글 평가'
    old=io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(old,'w') as archive:
        for path in source.namelist():
            if path=='db/practice_marks.json':
                continue
            content=source.read(path)
            if path=='db/group_practices.json':
                content=json.dumps([{k:v for k,v in row.items() if k not in ('grades_visible','due_at')}
                                    for row in json.loads(content)])
            archive.writestr(path,content)
    db.rollback()
    app_main.restore_backup_zip(db,old.getvalue())
    assert db.query(PracticeMark).count()==0 and not db.get(GroupPractice,1).grades_visible


def test_create_late_window_is_school_only(classroom,db,app_main):
    c=classroom
    csrf=login(c,'teacher')
    from sqlalchemy import text
    for table in ('group_practices','group_practice_problems'):
        db.execute(text(f"SELECT setval('{table}_id_seq', (SELECT MAX(id) FROM {table}))"))
    db.commit()
    data=dict(title='late practice',csrf_token=csrf,problem_order='1',
              end_time='2030-05-02T12:00',late_until='2030-05-03T12:00')
    assert c.post('/groups/2/practices/new',data=data).status_code==400
    assert c.post('/groups/1/practices/new',data=dict(data,end_time='')).status_code==400
    assert c.post('/groups/1/practices/new',data=data,follow_redirects=False).status_code==303
    p=db.query(GroupPractice).filter_by(title='late practice').one()
    assert p.end_time-p.due_at==timedelta(days=1)
    assert '지각 제출 허용' in c.get('/groups/1/admin?tab=practice').text
