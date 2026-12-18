"""Exercise the real stack on disposable ports, paths and an isolated PostgreSQL volume."""
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest


@pytest.mark.skipif(os.getenv("OJ_TEST_DOCKER") != "1", reason="needs Docker Compose")
def test_separate_and_restore_on_disposable_stack(tmp_path):
    project = "ojtest" + uuid.uuid4().hex[:12]
    repo = tmp_path / project
    repo.mkdir()
    source = Path(__file__).resolve().parents[1]
    for name in ("app", "tools"):
        shutil.copytree(source / name, repo / name)
    for name in ("Dockerfile", ".dockerignore", "init_db.py", "requirements.txt", "worker.py"):
        shutil.copyfile(source / name, repo / name)
    # Never reuse production names, host ports, project settings or worker sockets.
    config = (source / "docker-compose.yml").read_text()
    config = "\n".join(line for line in config.splitlines() if not line.strip().startswith(
        ("container_name:", "ports:", '- "127.0.0.1:', '- "80:', "- /var/run/docker.sock:")))
    (repo / "docker-compose.yml").write_text(config + "\n")
    (repo / ".env").write_text("POSTGRES_PASSWORD=test-only\nSESSION_SECRET_KEY=integration-test-only\n")
    for name in ("uploads", "problems", "backups", "judge_work"):
        (repo / name).mkdir()
    tests = repo / "problems/1110/tests"
    tests.mkdir(parents=True)
    (tests / "a.in").write_text("1")
    (tests / "a.out").write_text("2")
    (tests.parent / "meta.json").write_text(json.dumps(dict(
        id=1110, title="test", description="test", input_description="in",
        output_description="out", time_limit=2, memory_limit=256)))
    (repo / "uploads/editorial.txt").write_text("preserve")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "OJ_"))}
    env["COMPOSE_PROJECT_NAME"] = project

    def run(*args, **kwargs):
        return subprocess.run(args, cwd=repo, env=env, check=True, **kwargs)

    def compose(*args, **kwargs):
        return run("docker", "compose", *args, **kwargs)

    def ops(*args):
        run(sys.executable, "tools/oj_ops.py", *args)

    services = ("web", "worker", "worker-2", "worker-3", "rejudge-worker")
    try:
        compose("up", "-d", "--wait", "db")
        compose("build", "init", *services)
        compose("run", "--rm", "--no-deps", "init")
        compose("up", "-d", "--no-deps", *services)
        ops("check")
        ops("separate")
        store = tmp_path / (project + "-ops")
        assert (store / "live/uploads/editorial.txt").read_text() == "preserve"
        assert (tests / "a.out").read_text() == "2"
        (tests / "a.out").write_text("different seed")
        ops("backup")
        ops("deploy")
        assert (store / "live/problems/1110/tests/a.out").read_text() == "2"
        dumps = list(store.glob("*/database.dump"))
        assert len(dumps) == 3
        for dump in dumps:
            ops("verify", dump.parent)
        db = ("exec", "-T", "db")
        compose(*db, "createdb", "-U", "oj", "restore_test")
        with dumps[0].open("rb") as f:
            compose(*db, "pg_restore", "-U", "oj", "-d", "restore_test", "--exit-on-error", stdin=f)
        result = compose(*db, "psql", "-U", "oj", "-d", "restore_test", "-Atc",
                         "SELECT id FROM problems", stdout=subprocess.PIPE)
        assert result.stdout.strip() == b"1110"
    finally:
        compose("down", "--volumes", "--rmi", "local")
