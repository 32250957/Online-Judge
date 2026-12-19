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
