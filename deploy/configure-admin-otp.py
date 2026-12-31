"""Enroll or replace one admin's TOTP on a trusted web VM console."""
from getpass import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import pyotp

ENV = Path("/etc/oj/web.env")


def save(path, uid, secret, code):
    if not re.fullmatch("[0-9]{6}", code) or not pyotp.TOTP(secret).verify(code):
        raise SystemExit("코드가 일치하지 않습니다. 기존 설정을 유지합니다.")
    key = f"OJ_ADMIN_TOTP_{int(uid)}"
    old = path.read_text().splitlines()
    lines = [line for line in old if line.partition("=")[0].strip() != key]
    lines.append(f"{key}={secret}")
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write("\n".join(lines) + "\n")
            out.flush()
            os.fsync(out.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def main():
    if (os.geteuid() or not sys.stdin.isatty() or not sys.stdout.isatty()
            or ENV.is_symlink() or not ENV.is_file() or ENV.with_name('judge.env').exists()):
        raise SystemExit("웹 전용 VM의 비공개 터미널에서 sudo로 실행하세요.")
    admins = json.loads(subprocess.check_output([
        "/usr/sbin/runuser", "-u", "ojweb", "--", "/usr/bin/psql", "-XAt", "-d", "ojdb",
        "-v", "ON_ERROR_STOP=1", "-c",
        "SELECT coalesce(json_object_agg(username,id),'{}') FROM users WHERE is_admin AND NOT is_deleted"
    ], cwd="/tmp"))
    name = input("등록할 관리자 아이디 > ").strip()
    if name not in admins:
        raise SystemExit("활성 관리자 아이디를 확인하세요.")
    uid = admins[name]
    if f"OJ_ADMIN_TOTP_{uid}=" in ENV.read_text():
        if input("기존 기기를 교체하려면 관리자 아이디를 다시 입력하세요 > ") != name:
            raise SystemExit("변경을 취소했습니다.")
    secret = pyotp.random_base32()
    print("인증 앱에서 키 직접 입력을 선택하세요. 시간 기반, 6자리, 30초입니다.")
    print("아래 키는 캡처하거나 공유하지 마세요.")
    print(secret)
    save(ENV, uid, secret, getpass("인증 앱에 표시된 코드 6자리 > ").strip())
    print("저장 완료. sudo systemctl restart oj-web 실행 후 다음 코드로 로그인하세요.")


if __name__ == "__main__":
    main()
