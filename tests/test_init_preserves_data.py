import json
import runpy
from pathlib import Path

from app.models import Problem


def test_init_never_reimports_operational_metadata(db, monkeypatch):
    if db.get_bind().dialect.name != "postgresql":
        return
    script = Path(__file__).resolve().parents[1] / "init_db.py"
    for name in ("OJ_BOOTSTRAP_ADMIN_USERNAME", "OJ_BOOTSTRAP_ADMIN_PASSWORD", "OJ_DATA_ROOT"):
        monkeypatch.delenv(name, raising=False)
    folder = Path("problems/1110")
    folder.mkdir(parents=True)
    data = dict(id=1110, title="seed", description="old", input_description="in",
                output_description="out", time_limit=1, memory_limit=128)
    (folder / "meta.json").write_text(json.dumps(data))
    monkeypatch.setenv("OJ_DATA_ROOT", "/external")
    runpy.run_path(str(script))
    assert db.query(Problem).count() == 0
    db.rollback()
    monkeypatch.delenv("OJ_DATA_ROOT")
    runpy.run_path(str(script))
    problem = db.get(Problem, 1110)
    problem.title = "edited"
    problem.is_public = False
    db.commit()
    (folder.parent / "1111").mkdir()
    (folder.parent / "1111/meta.json").write_text(json.dumps(dict(data, id=1111)))
    runpy.run_path(str(script))
    db.expire_all()
    assert db.get(Problem, 1110).title == "edited"
    assert not db.get(Problem, 1110).is_public
    assert db.get(Problem, 1111) is None
