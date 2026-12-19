"""Offline native backup and first import. Called as ojweb by sudo oj."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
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


def copy_checked(root, dest, names):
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
    print("Snapshot verified:", folder)


def snapshot(root):
    target = root / "backups"
    target.mkdir(exist_ok=True, mode=0o700)
    folder = Path(tempfile.mkdtemp(prefix=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-"), dir=target))
    dump = folder / "database.dump"
    with dump.open("xb") as f:
        subprocess.run(["pg_dump", "-Fc", "-d", "ojdb"], stdout=f, check=True)
    require(dump.stat().st_size, "Empty database dump")
    subprocess.run(["pg_restore", "--file=/dev/null", dump], check=True)
    files = copy_checked(root, folder, DATA)
    files.update(inventory(folder, ("database.dump",)))
    manifest = folder / "manifest.tmp"
    manifest.write_text(json.dumps(dict(version=2, files=files), sort_keys=True))
    manifest.rename(folder / "manifest.json")
    verify(folder)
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
        restore_backup_zip(db, blob)
        for (pid,) in db.query(Problem.id).filter_by(is_judge_ready=True):
            read_cases(pid)
        print("Restored problems:", db.query(Problem).count(), "users:", db.query(User).count(),
              "submissions:", db.query(Submission).count())


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["backup"]:
        snapshot(Path.cwd())
    elif sys.argv[1:] == ["import"]:
        import_zip(sys.stdin.buffer)
    elif len(sys.argv) == 3 and sys.argv[1] == "verify":
        verify(Path(sys.argv[2]))
    else:
        sys.exit("Expected: backup | import | verify DIRECTORY")
