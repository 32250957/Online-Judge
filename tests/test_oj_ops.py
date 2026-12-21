import io
import json
from pathlib import Path
import zipfile
import pytest

from tools import oj_ops as ops


def test_verify_aws_and_native_snapshots(tmp_path):
    for name in ops.DATA:
        (tmp_path / name).mkdir()
    (tmp_path / "uploads/해설.pdf").write_bytes(b"test")
    for version, names in [(2, ["database.dump"]), (1, ["database.dump", ".env"])]:
        for name in names:
            (tmp_path / name).write_bytes(b"private")
        record = dict(version=version, files=ops.inventory(tmp_path, (*ops.DATA, *names)))
        (tmp_path / "manifest.json").write_text(json.dumps(record))
        ops.verify(tmp_path)
        (tmp_path / "database.dump").write_bytes(b"damaged")
        with pytest.raises(RuntimeError, match="checksum"):
            ops.verify(tmp_path)


def test_backup_excludes_env_and_rejects_links(tmp_path, monkeypatch):
    for name in ops.DATA:
        (tmp_path / name).mkdir()
    (tmp_path / ".env").write_text("secret")

    def pg(cmd, **kw):
        if cmd[0] == "pg_dump":
            assert "--exclude-table-data=public.code_runs" in cmd
            kw["stdout"].write(b"test")

    monkeypatch.setattr(ops.subprocess, "run", pg)
    folder = ops.snapshot(tmp_path)
    assert not (folder / ".env").exists()
    (tmp_path / "uploads/outside").symlink_to(tmp_path / ".env")
    with pytest.raises(RuntimeError, match="symlink"):
        ops.snapshot(tmp_path)


def test_legacy_admin_zip_first_import(db, app_main):
    if db.bind.dialect.name != "postgresql":
        pytest.skip("PostgreSQL required")
    from app.models import User, Problem, JudgeJob

    Path("uploads").mkdir()
    Path("uploads/notice.txt").write_text("editorial")
    app_main.write_problem_testcases(1110, [("2", "2")])
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("manifest.json", json.dumps({"type": "online_judge_full_backup"}))
        for model in app_main.BACKUP_MODEL_LIST:
            if model is app_main.StudyEntry:
                continue  # Legacy archives predate personal study lists.
            rows = []
            if model is User:
                rows = [dict(id=1, username="owner", password_hash="unused", is_admin=True)]
            elif model is Problem:
                rows = [dict(id=1110, title="private", description="", input_description="",
                             output_description="", is_judge_ready=True, is_public=False)]
            elif model is app_main.Submission:
                rows = [dict(id=1, user_id=1, problem_id=1110, language="python", code="print(2)",
                             result="AC", judge_status="DONE")]
            elif model is app_main.JudgeLog:
                rows = [dict(id=1, event="heartbeat"), dict(id=2, event="finish")]
            elif model is JudgeJob:
                rows = [dict(id=1, submission_id=1, status="DONE")]
            z.writestr(f"db/{model.__tablename__}.json", json.dumps(rows))
        for name in ops.DATA:
            for p in Path(name).rglob("*"):
                if p.is_file():
                    z.write(p)
                    p.unlink()
    ops.import_zip(io.BytesIO(data.getvalue()))
    assert db.query(app_main.JudgeLog).one().event == "finish"
    assert db.get(Problem, 1110).is_public is False
    assert db.get(JudgeJob, 1).lease_until is None
    assert Path("uploads/notice.txt").read_text() == "editorial"
    with pytest.raises(RuntimeError, match="new database"):
        ops.import_zip(io.BytesIO(data.getvalue()))


def _fake_dump(tmp_path, monkeypatch, change=False):
    for name in ops.DATA:
        (tmp_path / name).mkdir()
    file = tmp_path / 'uploads/image.png'
    file.write_bytes(b"before")

    def pg(cmd, **kw):
        if cmd[0] == "pg_dump":
            kw["stdout"].write(b"dump")
            if change:
                file.write_bytes(b"changed")
    monkeypatch.setattr(ops.subprocess, "run", pg)


def test_online_snapshot_rejects_concurrent_change(tmp_path, monkeypatch):
    _fake_dump(tmp_path, monkeypatch, change=True)
    with pytest.raises(RuntimeError, match="verification failed"):
        ops.snapshot(tmp_path, automatic=True)
    assert not list((tmp_path / "backups/automatic").iterdir())


def test_automatic_retention_protects_other_files(tmp_path, monkeypatch):
    _fake_dump(tmp_path, monkeypatch)
    manual = ops.snapshot(tmp_path)
    folder = tmp_path / "backups/automatic"
    first, second, last = [
        ops.snapshot(tmp_path, automatic=True).rename(folder / f"2026010{i}T010101Z-1234567890abcdef")
        for i in range(1, 4)]
    unknown = folder / "20250101T010101Z-1234567890abcdef"
    unknown.mkdir()
    (unknown / "notes").touch()
    ops.prune_automatic(last, 2)
    assert not first.exists()
    assert all(p.exists() for p in (manual, unknown, second, last))
    (second / "database.dump").write_bytes(b"corrupt")
    ops.prune_automatic(last, 1)
    assert second.exists()


def test_gcs_archive_is_create_only(tmp_path, monkeypatch):
    import tarfile
    from unittest.mock import Mock
    _fake_dump(tmp_path, monkeypatch)
    (tmp_path / ".env").write_text("never upload")
    folder = ops.snapshot(tmp_path, automatic=True)
    client = Mock()
    blob = client.bucket.return_value.blob.return_value

    def send(stream, **opts):
        blob.size = len(stream.read())
        blob.generation = 123
        assert opts["if_generation_match"] == 0 and opts["checksum"] == "crc32c"
        stream.seek(0)
        with tarfile.open(fileobj=stream) as archive:
            assert set(archive.getnames()) == {
                "database.dump", "manifest.json", "problems", "uploads", "uploads/image.png"}
    blob.upload_from_file.side_effect = send
    ops.upload_gcs(folder, "example-private", client)
    client.bucket.return_value.blob.assert_called_once_with(f"oj/{folder.name}.tar")
    with pytest.raises(RuntimeError, match="automatic"):
        ops.upload_gcs(ops.snapshot(tmp_path), "example-private", client)


def test_prune_only_old_standalone_heartbeats(db, app_main):
    from datetime import timedelta
    from app.models import JudgeLog
    old = app_main.utc_now() - timedelta(days=10)
    db.add_all([JudgeLog(event="heartbeat", created_at=old) for _ in range(5001)])
    db.add_all([JudgeLog(event="heartbeat", created_at=app_main.utc_now()),
                JudgeLog(event="finish", created_at=old)])
    db.commit()
    assert ops.prune_heartbeats() == 5001
    assert sorted(r.event for r in db.query(JudgeLog)) == ["finish", "heartbeat"]
    assert [r["event"] for r in app_main.serialize_model_rows(db, JudgeLog)] == ["finish"]


def test_failed_remote_preserves_local_and_old_logs(db, app_main, tmp_path, monkeypatch):
    if db.bind.dialect.name != "postgresql":
        pytest.skip("PostgreSQL required")
    _fake_dump(tmp_path, monkeypatch)
    monkeypatch.setenv("OJ_BACKUP_BUCKET", "test-bucket")
    monkeypatch.setenv("OJ_BACKUP_KEEP", "1")
    previous = ops.snapshot(tmp_path, automatic=True)
    from unittest.mock import Mock
    monkeypatch.setattr(ops, "upload_gcs", Mock(side_effect=OSError("offline")))
    prune = Mock()
    monkeypatch.setattr(ops, "prune_heartbeats", prune)
    with pytest.raises(OSError, match="offline"):
        ops.automatic_backup(tmp_path)
    assert previous.exists() and len(list(previous.parent.iterdir())) == 2
    prune.assert_not_called()


def test_batch_insert_preserves_omitted_columns_and_nulls(db, app_main):
    from app.models import JudgeLog
    rows = [{"event": "info"} for _ in range(1001)]
    rows.extend([{"event": "finish", "message": "ok", "created_at": None}, {"event": "finish"}])
    messages = []
    app_main._insert_backup_rows(db, JudgeLog.__table__, rows, messages.append)
    assert db.query(JudgeLog).count() == len(rows)
    assert db.query(JudgeLog).filter_by(message="ok").one().created_at is None
    assert messages[-1].endswith("1003/1003")


def test_live_worker_status_and_public_home(db, app_main):
    from datetime import timedelta
    from app.models import JudgeLog
    from fastapi.testclient import TestClient
    now = app_main.utc_now()
    client = TestClient(app_main.app)
    assert '채점 워커 응답 없음' in client.get("/").text
    db.add_all([JudgeLog(worker_name="stale", event="heartbeat", created_at=now - timedelta(minutes=5)),
                JudgeLog(worker_name="worker-A", event="heartbeat", created_at=now)])
    db.add_all([JudgeLog(worker_name="worker-B", event="heartbeat", created_at=now) for _ in range(60)])
    db.commit()
    home = client.get("/").text
    assert "4/4" not in home and "채점 워커 2개 활성" in home
    for url in ("/api/front-status", "/api/home-status"):
        queue = client.get(url).json()["queue"]
        assert queue["active_workers"] == 2 and queue["healthy"]
        assert "worker-A" not in str(queue)


def test_freshness_and_latest_checksum(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    _fake_dump(tmp_path, monkeypatch)
    backups = tmp_path / "backups"
    assert ops.latest_automatic(backups)["state"] == "missing"
    folder = ops.snapshot(tmp_path, automatic=True)
    assert ops.latest_automatic(backups, verify_files=True)["state"] == "recent"
    assert ops.latest_automatic(backups, now=datetime.now(timezone.utc)+timedelta(days=2))["state"] == "stale"
    (folder / "database.dump").write_bytes(b"broken")
    assert ops.latest_automatic(backups, verify_files=True)["state"] == "invalid"
