"""Single-host Docker Compose maintenance. Run from the checkout as its owner."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"
STORE = ROOT.with_name(ROOT.name + "-ops")
LIVE = STORE / "live"
WORKERS = ("worker", "worker-2", "worker-3", "rejudge-worker")
APPS = ("web", *WORKERS)
DATA = ("problems", "uploads")
DOCKER = ["docker"] if os.access("/var/run/docker.sock", os.W_OK) else ["sudo", "docker"]


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def compose(*args, **kwargs):
    return subprocess.run([*DOCKER, "compose", *args], cwd=ROOT, check=True, **kwargs)


def output(*args):
    return compose(*args, stdout=subprocess.PIPE, text=True).stdout.strip()


def sql(statement):
    return output("exec", "-T", "db", "psql", "-XAt", "-v", "ON_ERROR_STOP=1",
                  "-U", "oj", "-d", "ojdb", "-c", statement)


def bindings(root, service):
    names = (*DATA, "backups") if service == "web" else DATA
    return {"/app/" + name: str(root / name) for name in names}


def configuration():
    # Only report paths. Resolved Compose JSON also contains credentials.
    services = json.loads(output("config", "--format", "json"))["services"]
    value = services["init"]["environment"].get("OJ_DATA_ROOT")
    root = Path(value) if value else ROOT
    require(root in (ROOT, LIVE), "Unexpected OJ_DATA_ROOT. Check .env.")
    for service in APPS:
        mounts = {v["target"]: v for v in services[service]["volumes"]}
        for target, source in bindings(root, service).items():
            mount = mounts[target]
            require(mount["type"] == "bind" and mount["source"] == source,
                    f"Unexpected Compose mount: {service} {target}")
            if root == LIVE:
                require(not mount.get("bind", {}).get("create_host_path", False),
                        "External data must disable automatic directory creation.")
    return root


def inspect_running(root):
    ids = output("ps", "-q", "db", *APPS).splitlines()
    require(len(ids) == len(APPS) + 1, "Expected db, web and four running workers. Check compose ps.")
    fmt = '{{index .Config.Labels "com.docker.compose.service"}} {{.State.Status}} {{json .Mounts}}'
    lines = subprocess.check_output([*DOCKER, "inspect", "-f", fmt, *ids], text=True)
    seen = set()
    for line in lines.splitlines():
        service, status, raw = line.split(" ", 2)
        require(status == "running", f"{service} is {status}")
        seen.add(service)
        mounts = {m["Destination"]: m for m in json.loads(raw)}
        if service == "db":
            volume = mounts["/var/lib/postgresql/data"]
            require(volume["Type"] == "volume", "Unexpected DB storage")
            db_volume = volume["Name"]
        else:
            for target, source in bindings(root, service).items():
                require(mounts[target]["Source"] == source, f"Live mount mismatch: {service} {target}")
    require(seen == {"db", *APPS}, "Unexpected Compose service set")
    return db_volume


def check():
    require(ENV.is_file() and not ENV.is_symlink(), "Missing or symlinked .env")
    root = configuration()
    volume = inspect_running(root)
    for name in (*DATA, "backups"):
        path = root / name
        require(path.is_dir() and path.resolve() == path, f"Missing or linked directory: {path}")
    rows = sql("SELECT id, is_judge_ready FROM problems ORDER BY id").splitlines()
    db_ids = {row.split("|")[0] for row in rows}
    dirs = {p.name for p in (root / "problems").iterdir() if p.is_dir() and p.name.isdigit()}
    bad = []
    for row in rows:
        pid, ready = row.split("|")
        if ready == "t":
            tests = root / "problems" / pid / "tests"
            inputs = {p.stem for p in tests.glob("*.in") if p.is_file()}
            outputs = {p.stem for p in tests.glob("*.out") if p.is_file()}
            if not inputs or inputs != outputs:
                bad.append(pid)
    print(f"Data: {root}  DB volume: {volume}  DB problems: {len(db_ids)}")
    print("File-only IDs:", sorted(dirs - db_ids), "DB-only IDs:", sorted(db_ids - dirs))
    print("Missing/mismatched tests for ready problems:", bad)
    print("Active jobs:", sql("SELECT count(*) FROM judge_jobs WHERE status IN ('QUEUED','RUNNING')"))
    return root, volume, db_ids, bad


def checksum(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def inventory(root, names):
    result = {}

    def visit(path):
        require(not path.is_symlink(), f"Refusing symlink: {path}")
        key = str(path.relative_to(root))
        if path.is_dir():
            result[key] = None
            for child in path.iterdir():
                visit(child)
        else:
            require(path.is_file(), f"Missing or special file: {path}")
            result[key] = checksum(path)

    for name in names:
        visit(root / name)
    return result


def copy_checked(root, dest, names):
    expected = inventory(root, names)
    for name in names:
        shutil.copytree(root / name, dest / name, symlinks=True)
    require(inventory(dest, names) == expected, "File copy verification failed")
    return expected


def verify(folder):
    record = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    require(record["version"] == 1, "Unknown snapshot format")
    actual = inventory(folder, (*DATA, "database.dump", ".env"))
    require(actual == record["files"], "Snapshot checksum mismatch")
    print("Snapshot verified:", folder)


def snapshot(root, volume):
    folder = Path(tempfile.mkdtemp(prefix=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-"),
                                   dir=STORE))
    print("Snapshot in progress:", folder, flush=True)
    dump = folder / "database.dump"
    with dump.open("xb") as f:
        compose("exec", "-T", "db", "pg_dump", "-Fc", "-U", "oj", "-d", "ojdb", stdout=f)
    with dump.open("rb") as f:
        compose("exec", "-T", "db", "pg_restore", "--file=/dev/null", stdin=f)
    require(dump.stat().st_size > 0, "Empty database dump")
    files = copy_checked(root, folder, DATA)
    shutil.copyfile(ENV, folder / ".env")
    files.update(inventory(folder, ("database.dump", ".env")))
    record = {"version": 1, "volume": volume, "source": str(root), "files": files}
    temp = folder / "manifest.tmp"
    temp.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
    temp.rename(folder / "manifest.json")
    verify(folder)
    return folder


def updated_env(original):
    require(not re.search(rb"(?m)^\s*(?:export\s+)?OJ_(DATA_ROOT|CREATE_HOST_PATH)\s*=", original),
            "Existing data settings detected. Refusing to override.")
    require(re.fullmatch(r"/[A-Za-z0-9_./-]+", str(LIVE)), "Unsupported checkout path")
    return original + f"\nOJ_DATA_ROOT={LIVE}\nOJ_CREATE_HOST_PATH=false\n".encode()


def write_env(data):
    with tempfile.NamedTemporaryFile(dir=ROOT, prefix=".oj-env-", delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, ENV)


def separate(folder):
    original = (folder / ".env").read_bytes()
    new = updated_env(original)
    stage = Path(tempfile.mkdtemp(prefix="stage-", dir=STORE))
    copy_checked(folder, stage, DATA)
    copy_checked(ROOT, stage, ("backups",))
    require(not os.path.lexists(LIVE) and ENV.read_bytes() == original, "Destination or .env changed")
    stage.rename(LIVE)
    write_env(new)
    try:
        require(configuration() == LIVE, "Compose ignored OJ_DATA_ROOT")
    except BaseException:
        write_env(original)
        raise


def idle():
    return sql("SELECT count(*) FROM judge_jobs WHERE status IN ('QUEUED','RUNNING')") == "0"


def maintain(action):
    root, volume, ids, bad = check()
    if action == "check":
        return
    if action == "separate":
        require(root == ROOT and not os.path.lexists(LIVE), "Already separated or destination exists")
        updated_env(ENV.read_bytes())
    if action == "deploy":
        require(root == LIVE, "Separate operational data before deploying")
    if action != "backup":
        require(ids and not bad, "Check the problem database and test files first")
        compose("build", *APPS)
    require(idle(), "Wait for the judge queue to empty")
    web = output("ps", "-q", "web")
    workers = output("ps", "-q", *WORKERS).splitlines()
    require(web and len(workers) == len(WORKERS), "Service set changed before stop")
    resume = [web]
    try:
        compose("stop", "-t", "60", "web")
        require(idle(), "Submission received during maintenance. Retry later.")
        resume.extend(workers)
        compose("stop", "-t", "60", *WORKERS)
        require(not output("ps", "-q", *APPS) and idle(), "Writers still active")
        folder = snapshot(root, volume)
        if action == "backup":
            return
        if action == "separate":
            separate(folder)
            root = LIVE
        # After this point never revert paths automatically: new writes may exist.
        resume.clear()
        compose("up", "-d", "--no-deps", "--no-build", "--force-recreate", *APPS)
    finally:
        if resume:
            subprocess.run([*DOCKER, "start", *resume], check=True)
    for _ in range(30):
        result = subprocess.run([*DOCKER, "compose", "exec", "-T", "web", "python", "-c",
                                 "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/login', timeout=3)"],
                                cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode == 0:
            break
        time.sleep(2)
    else:
        raise RuntimeError("Web readiness check failed. Inspect compose ps and logs.")
    current, actual, after, errors = check()
    require(current == root and actual == volume and ids <= after and not errors,
            "Post-deploy data check failed. Keep the snapshot and inspect the deployment.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "backup", "separate", "deploy", "verify"])
    parser.add_argument("folder", nargs="?", type=Path)
    args = parser.parse_args()
    if args.action == "verify":
        if not args.folder:
            parser.error("verify requires a snapshot directory")
        verify(args.folder)
        return
    if args.folder:
        parser.error("Only verify accepts a directory")
    if args.action == "check":
        maintain("check")
        return
    os.umask(0o077)
    STORE.mkdir(mode=0o700, exist_ok=True)
    require(STORE.resolve() == STORE and STORE.owner() == ROOT.owner()
            and STORE.stat().st_mode & 0o077 == 0, f"Expected a private directory: {STORE}")
    with (STORE / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        maintain(args.action)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Stopped: {exc}")
