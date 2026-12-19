"""Prepare a private HTTPS endpoint and a minimal worker enrollment file."""
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys

ROOT = Path("/etc/oj")


def address(raw):
    ip = ipaddress.IPv4Address(raw)
    if not ip.is_private or ip.is_unspecified or ip.is_link_local:
        raise ValueError("Use the web VM's private IPv4 address")
    return str(ip)


def web(raw):
    host = address(raw)
    api = ROOT / "api.env"
    if api.exists():
        if f"OJ_API_HOST={host}" not in api.read_text().splitlines():
            raise ValueError("Private address changed. Reissue the certificate and enrollment file.")
        return
    key, cert = ROOT / "api.key", ROOT / "api.crt"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:3072", "-nodes",
                    "-keyout", key, "-out", cert, "-days", "365",
                    "-subj", "/CN=oj-api", "-addext", f"subjectAltName=IP:{host}"], check=True)
    subprocess.run(["chgrp", "ojweb", key, cert], check=True)
    for path in (key, cert):
        path.chmod(0o640)
    token = secrets.token_hex(32)
    (ROOT / "worker-join.json").write_text(json.dumps(dict(host=host, token=token, ca=cert.read_text())))
    api.write_text(f"DATABASE_URL=postgresql+psycopg2:///ojdb\nOJ_API_HOST={host}\nOJ_WORKER_TOKEN={token}\n")


def judge(file):
    join = json.loads(Path(file).read_text())
    host = address(join["host"])
    if not re.fullmatch("[a-f0-9]{64}", join["token"]):
        raise ValueError("Invalid token")
    ssl.create_default_context(cadata=join["ca"])
    cert = ROOT / "worker-ca.crt"
    cert.write_text(join["ca"])
    cert.chmod(0o644)
    (ROOT / "judge.env").write_text(
        f"OJ_JUDGE_API_URL=https://{host}:9443\nOJ_JUDGE_CA={cert}\n"
        f"OJ_WORKER_TOKEN={join['token']}\nOJ_WORKER_NAME=judge-1\n"
        "OJ_WORKER_JOB_TYPES=judge,rejudge\nOJ_ISOLATE_BOX_ID=0\n"
    )


if __name__ == "__main__":
    os.umask(0o077)
    {"web": web, "judge": judge}[sys.argv[1]](sys.argv[2])
