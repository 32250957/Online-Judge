"""Native backup and first import. Called as ojweb by sudo oj."""
import hashlib
import json
import os
import re
import shutil
import tarfile
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA = ("problems", "uploads")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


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


def copy_checked(root, dest, names, expected=None):
    if expected is None:
        expected = inventory(root, names)
    for name in names:
        shutil.copytree(root / name, dest / name, symlinks=True)
    require(inventory(dest, names) == expected, "File copy verification failed")
    return expected


def verify(folder):
    record = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    require(record["version"] in (1, 2), "Unknown snapshot format")
    names = (*DATA, "database.dump", ".env") if record["version"] == 1 else (*DATA, "database.dump")
    require(inventory(folder, names) == record["files"], "Snapshot checksum mismatch")
    return record


def snapshot(root, *, automatic=False):
    target = root / "backups"
    require(not target.is_symlink(), "Invalid backup directory")
    if automatic:
        target = target / "automatic"
        require(not target.is_symlink(), "Invalid automatic backup directory")
    target.mkdir(exist_ok=True, parents=True, mode=0o700)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-")
    with tempfile.TemporaryDirectory(prefix=".partial-", dir=target) as tmp:
        stage = Path(tmp) / "data"
        stage.mkdir(mode=0o700)
        _write_snapshot(root, stage, automatic)
        folder = target / (stamp + os.urandom(8).hex())
        stage.rename(folder)
    print("Snapshot verified:", folder)
    return folder


def _write_snapshot(root, folder, automatic):
    # Bracket the consistent database snapshot with file inventories.
    before = inventory(root, DATA)

    dump = folder / "database.dump"
    with dump.open("xb") as f:
        subprocess.run(["pg_dump", "--exclude-table-data=public.code_runs",
                        "--exclude-table-data=public.web_sessions", "--exclude-table-data=public.auth_buckets",
                        "--exclude-table-data=public.login_challenges",
                        "--exclude-table-data=public.used_factors", "--exclude-table-data=public.signup_challenges", "-Fc", "-d", "ojdb"], stdout=f, check=True)
    require(dump.stat().st_size, "Empty database dump")
    subprocess.run(["pg_restore", "--file=/dev/null", dump], check=True)
    files = copy_checked(root, folder, DATA, before)
    require(inventory(root, DATA) == before, "Files changed during backup. Retry required.")
    files.update(inventory(folder, ("database.dump",)))
    manifest = folder / "manifest.tmp"
    manifest.write_text(json.dumps(dict(version=2, automatic=automatic, files=files), sort_keys=True))
    manifest.rename(folder / "manifest.json")
    verify(folder)


def upload_gcs(folder, bucket, client=None):
    """Use the web VM identity. Never transfer configuration or credentials."""
    require(re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]", bucket), "Invalid GCS bucket name")
    if client is None:
        from google.cloud import storage
        client = storage.Client()
    record = verify(folder)
    require(record.get("automatic") is True and record["version"] == 2, "Expected automatic snapshot")
    name = f"oj/{folder.name}.tar"
    with tempfile.TemporaryFile(dir=folder.parent) as stream:
        with tarfile.open(fileobj=stream, mode="w") as archive:
            for path in ("manifest.json", *record["files"]):
                archive.add(folder / path, arcname=path, recursive=False)
        size = stream.tell()
        stream.seek(0)
        blob = client.bucket(bucket).blob(name)
        blob.upload_from_file(stream, size=size, content_type="application/x-tar",
                              if_generation_match=0, checksum="crc32c", timeout=120)
        require(blob.size == size and blob.generation, "GCS did not confirm upload")
    print(f"Uploaded gs://{bucket}/{name} generation {blob.generation}")


SNAPSHOT_NAME = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{16}")


def latest_automatic(backup_dir, *, verify_files=False, now=None):
    """Cheap local freshness for the dashboard. CLI also rechecks every checksum."""
    root = backup_dir / "automatic"
    result = {"state": "missing", "hours": None}
    if backup_dir.is_symlink() or root.is_symlink():
        return dict(result, state="invalid")
    try:
        if not root.exists():
            return result
        newest = max((p for p in root.iterdir() if SNAPSHOT_NAME.fullmatch(p.name)), default=None)
        if not newest:
            return result
        stamp = datetime.strptime(newest.name[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        elapsed = (now or datetime.now(timezone.utc)) - stamp
        require(elapsed.total_seconds() >= 0 and not newest.is_symlink(), "Invalid backup")
        for path in (newest / "manifest.json", newest / "database.dump"):
            require(not path.is_symlink() and path.is_file() and path.stat().st_size, "Incomplete backup")
        if verify_files:
            record = verify(newest)
            require(record["version"] == 2 and record.get("automatic") is True, "Not automatic")
        return {"state": "stale" if elapsed > timedelta(hours=36) else "recent",
                "hours": int(elapsed.total_seconds() // 3600)}
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return dict(result, state="invalid")


def prune_automatic(latest, keep=7):
    # Only our own completed directories in the dedicated automatic subtree.
    require(keep >= 1 and latest.parent.name == "automatic", "Invalid retention target")
    candidates = []
    for path in sorted(latest.parent.iterdir(), reverse=True):
        if (path.name >= latest.name or not SNAPSHOT_NAME.fullmatch(path.name)
                or path.is_symlink() or not path.is_dir()):
            continue
        if {p.name for p in path.iterdir()} != {*DATA, "database.dump", "manifest.json"}:
            continue
        try:
            record = verify(path)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            print("Preserved invalid snapshot:", path, file=sys.stderr)
            continue
        if record.get("automatic") is True and record["version"] == 2:
            candidates.append(path)
    for old in candidates[keep - 1:]:
        shutil.rmtree(old)


def prune_heartbeats(days=7):
    from app.database import SessionLocal
    from app.models import JudgeLog
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    total = 0
    # Bound each transaction and leave submission and audit records alone.
    with SessionLocal() as db:
        while True:
            expired = db.query(JudgeLog.id).filter(
                JudgeLog.event == "heartbeat", JudgeLog.submission_id.is_(None),
                JudgeLog.created_at < cutoff).order_by(JudgeLog.created_at).limit(5000)
            count = db.query(JudgeLog).filter(JudgeLog.id.in_(expired)).delete(synchronize_session=False)
            db.commit()
            total += count
            if count < 5000:
                return total


def automatic_backup(root):
    bucket = os.getenv("OJ_BACKUP_BUCKET", "").strip()
    keep = int(os.getenv("OJ_BACKUP_KEEP", "7"))
    days = int(os.getenv("OJ_HEARTBEAT_DAYS", "7"))
    require(keep >= 1 and days >= 0, "Invalid retention settings")
    # Leave space for PostgreSQL even if remote storage is unavailable.
    from app.database import SessionLocal
    from sqlalchemy import text
    with SessionLocal() as db:
        db_size = db.scalar(text("SELECT pg_database_size(current_database())"))
    files_size = sum(p.stat().st_size for name in DATA for p in (root / name).rglob("*") if p.is_file())
    need = (db_size + files_size) * (2 if bucket else 1) + 512 * 1024**2
    require(shutil.disk_usage(root).free > need, "Insufficient disk space for safe backup")
    folder = snapshot(root, automatic=True)
    if bucket:
        upload_gcs(folder, bucket)
    prune_automatic(folder, keep)
    if days:
        print("Expired heartbeat rows:", prune_heartbeats(days))
    return folder


def import_zip(stream):
    from app.database import SessionLocal
    from app.main import restore_backup_zip
    from app.models import User, Problem, Submission
    from app.cases import read_cases

    with SessionLocal() as db:
        require(not any(db.query(m.id).first() for m in (User, Problem, Submission)),
                "Import requires a new database")
        for name in DATA:
            require(not any(p.is_file() for p in Path(name).rglob("*")), "Operational files already exist")
        blob = stream.read(1024 * 1024 * 1024 + 1)
        require(len(blob) <= 1024 * 1024 * 1024, "ZIP exceeds import limit")
        restore_backup_zip(db, blob, progress=lambda message: print(message, flush=True))
        for (pid,) in db.query(Problem.id).filter_by(is_judge_ready=True):
            read_cases(pid)
        print("Restored problems:", db.query(Problem).count(), "users:", db.query(User).count(),
              "submissions:", db.query(Submission).count())


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["backup"]:
        snapshot(Path.cwd())
    elif sys.argv[1:] == ["backup-status"]:
        result = latest_automatic(Path("backups"), verify_files=True)
        print(json.dumps(result))
        if result["state"] != "recent":
            sys.exit(1)
    elif sys.argv[1:] == ["auto-backup"]:
        automatic_backup(Path.cwd())
    elif sys.argv[1:] == ["import"]:
        import_zip(sys.stdin.buffer)
    elif len(sys.argv) == 3 and sys.argv[1] == "verify":
        verify(Path(sys.argv[2]))
        print("Snapshot verified:", sys.argv[2])
    else:
        sys.exit("Expected: backup | auto-backup | import | verify DIRECTORY")
