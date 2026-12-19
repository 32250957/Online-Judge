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
            rows = []
            if model is User:
                rows = [dict(id=1, username="owner", password_hash="unused", is_admin=True)]
            elif model is Problem:
                rows = [dict(id=1110, title="private", description="", input_description="",
                             output_description="", is_judge_ready=True, is_public=False)]
            elif model is app_main.Submission:
                rows = [dict(id=1, user_id=1, problem_id=1110, language="python", code="print(2)",
                             result="AC", judge_status="DONE")]
            elif model is JudgeJob:
                rows = [dict(id=1, submission_id=1, status="DONE")]
            z.writestr(f"db/{model.__tablename__}.json", json.dumps(rows))
        for name in ops.DATA:
            for p in Path(name).rglob("*"):
                if p.is_file():
                    z.write(p)
                    p.unlink()
    ops.import_zip(io.BytesIO(data.getvalue()))
    assert db.get(Problem, 1110).is_public is False
    assert db.get(JudgeJob, 1).lease_until is None
    assert Path("uploads/notice.txt").read_text() == "editorial"
    with pytest.raises(RuntimeError, match="new database"):
        ops.import_zip(io.BytesIO(data.getvalue()))
