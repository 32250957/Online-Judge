import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app import judge_api, queue
from app.models import JudgeJob, Submission, Problem, User
from app.database import SessionLocal
import worker


@pytest.fixture
def api(db, app_main, monkeypatch):
    token = secrets.token_hex(32)
    monkeypatch.setenv("OJ_WORKER_TOKEN", token)
    user = User(username="student", password_hash="unused")
    problem = Problem(title="p", description="text", input_description="", output_description="",
                      is_judge_ready=True, allowed_languages="c,python", python_time_limit=5)
    db.add_all([user, problem])
    db.flush()
    sub = Submission(user_id=user.id, problem_id=problem.id, code="print(input())", language="python")
    db.add(sub)
    db.flush()
    app_main.enqueue_submission(sub, db=db)
    app_main.write_problem_testcases(problem.id, [("abc", "abc"), ("def", "def")])
    db.commit()
    with TestClient(judge_api.app, headers={"Authorization": "Bearer " + token}) as client:
        yield client


def claim(api, name="w"):
    response = api.post("/v1/claim", json=dict(worker=name, kinds=["judge", "rejudge"]))
    assert response.status_code == 200
    return response.json()


def result(job):
    return dict(worker="w", job_id=job["job_id"], lease=job["lease"],
                result="AC", detail="passed", runtime_ms=12, memory_kb=13)


def test_api_boundaries(api, app_main, monkeypatch):
    assert not any(r.path.startswith("/v1/") for r in app_main.app.routes)
    assert api.post("/v1/claim", json={}, headers={"Authorization": "wrong"}).status_code == 401
    assert api.post("/v1/claim", json={"worker": "../", "kinds": ["judge"]}).status_code == 422
    assert api.post("/v1/heartbeat", json={"worker": "w", "lease": "bad"}).status_code == 422
    assert api.post("/v1/claim", content=b"x" * 131073).status_code == 413
    monkeypatch.delenv("OJ_WORKER_TOKEN")
    assert api.post("/v1/claim", json={}).status_code == 503


def test_lease_owner_and_snapshot(api, app_main, db):
    job = claim(api)
    assert job["time_limit"] == 5
    assert job["cases"] == [["abc\n", "abc\n"], ["def\n", "def\n"]]
    assert claim(api, "another") is None
    sub = db.query(Submission).one()
    app_main.write_problem_testcases(sub.problem_id, [("1", "2")])
    data = result(job)
    for edit, status in [({"result": "WAITING"}, 422), ({"memory_kb": -1}, 422),
                         ({"worker": "wrong"}, 409), ({"lease": "0"*64}, 409)]:
        assert api.post("/v1/result", json={**data, **edit}).status_code == status
    assert api.post("/v1/heartbeat", json={k: data[k] for k in ("worker", "job_id", "lease")}).is_success
    assert api.post("/v1/result", json=data).is_success
    assert api.post("/v1/result", json=data).status_code == 409
    db.refresh(sub)
    assert (sub.result, sub.runtime_ms, sub.memory_kb) == ("AC", 12, 13)
    app_main.rejudge_submission(sub, db)
    db.commit()
    assert claim(api)["cases"] == [["1\n", "2\n"]]


def test_expiry_retry_limit_and_late_result(api, db):
    for i in range(queue.MAX_ATTEMPTS):
        job = claim(api)
        db.query(JudgeJob).update({"lease_until": queue.now() - timedelta(seconds=1)})
        db.commit()
        assert api.post("/v1/result", json=result(job)).status_code == 409
    assert claim(api) is None
    assert db.query(Submission).one().result == "SE"


def test_missing_outputs_never_judged(api, db):
    next(Path("problems").glob("*/tests/*.out")).unlink()
    assert claim(api) is None
    assert db.query(Submission).one().judge_status == "FAILED"


def test_one_concurrent_claim(api, db):
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("row locks require PostgreSQL")

    def request(i):
        with SessionLocal.begin() as tx:
            return queue.claim(tx, str(i), ["judge"])

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(bool(r) for r in pool.map(request, range(4))) == 1


def test_remote_worker(api, db, monkeypatch):
    class TestTransport:
        def post(self, endpoint, **body):
            r = api.post("/v1/" + endpoint, json=dict(worker="w", **body))
            assert r.is_success
            return r.json()

    if os.getenv("OJ_TEST_ISOLATE") != "1":
        monkeypatch.setattr(worker, "judge_cases", lambda **kw: ("AC", "ok", 5, 6))
    assert worker.judge_one(TestTransport(), ["judge"])
    assert db.query(Submission).one().result == "AC"


def test_heartbeat_renews_only_the_current_attempt(api, db):
    job = claim(api)
    db.query(JudgeJob).update({"lease_until": queue.now() + timedelta(seconds=15)})
    db.commit()
    identity = dict(worker="w", job_id=job["job_id"], lease=job["lease"])
    assert api.post("/v1/heartbeat", json={**identity, "worker": "other"}).status_code == 409
    assert api.post("/v1/heartbeat", json=identity).is_success
    assert db.query(JudgeJob).one().lease_until > queue.now() + timedelta(seconds=90)
    db.query(JudgeJob).update({"lease_until": queue.now() - timedelta(seconds=1)})
    db.commit()
    new = claim(api)
    assert new["job_id"] == job["job_id"]
    assert new["lease"] != job["lease"]
    assert api.post("/v1/heartbeat", json=identity).status_code == 409
    assert api.post("/v1/result", json=result(job)).status_code == 409
    assert api.post("/v1/result", json=result(new)).is_success


def test_worker_requires_https(monkeypatch):
    monkeypatch.setenv("OJ_JUDGE_API_URL", "http://localhost:9443")
    with pytest.raises(ValueError, match="HTTPS"):
        worker.Client()


def test_dispatch_rejects_oversize_or_linked_tests(api, db, monkeypatch):
    from app import cases
    monkeypatch.setattr(cases, "MAX_TEST_BYTES", 4)
    with pytest.raises(ValueError, match="32 MiB"):
        cases.read_cases(db.query(Problem).one().id)
    path = next(Path("problems").glob("*/tests/1.in"))
    path.unlink()
    path.symlink_to("1.out")
    assert claim(api) is None
    assert db.query(Submission).one().result == "SE"


def test_custom_run_worker_and_priority(api, db, monkeypatch):
    from app import trials
    from app.models import CodeRun
    user = db.query(User).one()
    rid = trials.enqueue(db, user.id, "python", "print(input())", "sample", 10, 1024)
    db.commit()
    api.headers['X-OJ-Code-Run'] = '1'
    official = claim(api)
    assert 'cases' in official and 'run_id' not in official
    del api.headers['X-OJ-Code-Run']
    assert claim(api) is None  # Old workers must never receive a scratch job.
    api.headers['X-OJ-Code-Run'] = '1'

    class Transport:
        def post(self, endpoint, **data):
            response = api.post('/v1/' + endpoint, json=dict(worker='w', **data))
            assert response.is_success
            if endpoint == 'claim':
                job = response.json()
                assert 'cases' not in job and job['run_id'] == rid
                assert job['time_limit'] == 5 and job['memory_limit'] == 512
                db.expire_all()
                row = db.query(CodeRun).one()
                assert row.code == row.stdin == ""
            return response.json()

    if os.getenv("OJ_TEST_ISOLATE") != "1":
        monkeypatch.setattr(worker, "run_custom", lambda **args: ("OK", args["stdin"] + "\n", "", 5, 6))
    assert worker.judge_one(Transport(), ['judge'])
    db.expire_all()
    row = db.query(CodeRun).one()
    assert row.status == 'OK' and row.stdout == 'sample\n'
    assert db.query(Submission).one().judge_status == 'JUDGING'
    assert db.query(JudgeJob).count() == 1


def test_custom_result_requires_fresh_lease(api, db):
    from app import trials
    from app.models import CodeRun
    assert claim(api)
    trials.enqueue(db, db.query(User).one().id, "python", "pass", "", 2, 128)
    db.commit()
    api.headers['X-OJ-Code-Run'] = '1'
    job = claim(api)
    assert claim(api) is None
    body = dict(worker='w', run_id=job['run_id'], lease=job['lease'], result='OK',
                stdout='result', stderr='', runtime_ms=5, memory_kb=6, truncated=False)
    for changes, status in [({'lease': '0'*64}, 409), ({'worker':'other'}, 409),
                            ({'stdout': 'x'*12001}, 422), ({'result':'AC'}, 422)]:
        assert api.post('/v1/run-result', json={**body, **changes}).status_code == status
    db.query(CodeRun).update({'expires': queue.now() - timedelta(seconds=1)})
    db.commit()
    assert api.post('/v1/run-result', json=body).status_code == 409
    assert api.post('/v1/heartbeat', json={'worker':'w'}).is_success
    assert not db.query(CodeRun).count()


def test_reference_uses_real_cases_and_is_not_a_submission(api, db):
    from app import trials
    from app.models import CodeRun
    task = claim(api)
    assert api.post('/v1/result', json=result(task)).is_success
    admin = User(username='tester', password_hash='unused', is_admin=True)
    db.add(admin)
    db.flush()
    problem = db.query(Problem).one()
    run_id = trials.enqueue(db, admin.id, 'python', 'print(input())', '', 7, 512, reference=problem)
    db.commit()
    task = api.post('/v1/claim', json={'worker':'w','kinds':['judge']}, headers={'X-OJ-Code-Run':'1'}).json()
    assert task['job_id'] < 0 and task['cases'] == [['abc\n', 'abc\n'], ['def\n', 'def\n']]
    identity = dict(worker='w', job_id=task['job_id'], lease=task['lease'])
    assert api.post('/v1/heartbeat', json=identity).is_success
    data = dict(result(task), result='WA', detail='2번 테스트에서 오답입니다. hidden expected')
    assert api.post('/v1/result', json=dict(data, worker='other')).status_code == 409
    assert api.post('/v1/result', json=data).is_success
    assert api.post('/v1/result', json=data).status_code == 409
    db.expire_all()
    check = db.query(CodeRun).filter_by(run_id=run_id).one()
    assert check.status == 'WA' and check.stderr == '2번 테스트' and check.code == ''
    assert db.query(Submission).count() == db.query(JudgeJob).count() == 1
