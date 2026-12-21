"""Interactive Gmail setup for the native GOJ web VM. Does not send mail."""
import getpass
import os
from pathlib import Path
import re
import smtplib
import ssl
import sys
import tempfile


ENV = Path("/etc/oj/web.env")


def configure(path, site, sender, password):
    site = site.lower().rstrip("/")
    if (len(site) > 260 or not re.fullmatch(
            r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", site)):
        raise SystemExit("공개 주소는 https://로 시작하는 도메인만 입력하세요.")
    if not re.fullmatch(r"[a-z0-9._+-]+@[a-z0-9.-]+\.[a-z]{2,63}", sender):
        raise SystemExit("발신 주소를 확인하세요.")
    if not re.fullmatch(r"[a-zA-Z0-9]{16}", password):
        raise SystemExit("Google 계정에서 발급한 앱 비밀번호 16자리를 입력하세요.")
    settings = dict(OJ_SITE_URL=site, OJ_SUPPORT_EMAIL="noreplygoj@gmail.com", OJ_SMTP_HOST="smtp.gmail.com", OJ_SMTP_PORT="465",
                    OJ_SMTP_FROM=sender, OJ_SMTP_USER=sender, OJ_SMTP_PASSWORD=password)
    lines = [line for line in path.read_text().splitlines()
             if line.partition("=")[0].strip() not in settings]
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=12,
                              context=ssl.create_default_context()) as smtp:
            smtp.login(sender, password)
    except (OSError, smtplib.SMTPException):
        raise SystemExit("Gmail 연결 또는 인증 실패. 기존 설정을 유지합니다.") from None
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            out.writelines(line + "\n" for line in lines)
            out.writelines(f"{key}={value}\n" for key, value in settings.items())
            out.flush()
            os.fsync(out.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    if (os.geteuid() or not sys.stdin.isatty() or not ENV.is_file() or ENV.is_symlink()
            or ENV.with_name("judge.env").exists()):
        raise SystemExit("웹 전용 VM 터미널에서 sudo로 실행하세요.")
    url = input("GOJ 공개 주소 (예: https://oj.example.org) > ").strip()
    sender = input("Gmail 발신 주소 [noreplygoj@gmail.com] > ").strip().lower() or "noreplygoj@gmail.com"
    password = getpass.getpass("Google 앱 비밀번호 (일반 로그인 암호 사용 금지) > ").replace(" ", "")
    configure(ENV, url, sender, password)
    print("Gmail 로그인 확인 및 저장 완료. 웹 패치 설치 또는 oj-web 재시작 시 반영됩니다.")
