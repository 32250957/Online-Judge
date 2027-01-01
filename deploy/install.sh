#!/bin/bash
# Fresh Ubuntu 24.04 VM. Run after checkout as sudo bash deploy/install.sh ...
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Run with sudo" >&2; exit 1; }
role=${1:-}
arg=${2:-}
[[ $role =~ ^(web|judge)$ && -n $arg ]] || { echo 'Usage: install.sh web PRIVATE_IPV4 [DOMAIN] | judge JOIN_FILE' >&2; exit 1; }
# Refuse a role mix-up before changing packages, users or secrets.
host=$(hostname -s)
if [[ ( $role == judge && $host == oj-web ) || ( $role == web && $host == oj-judge ) ]]; then
    echo "Wrong host: refusing to install $role on $host" >&2
    exit 1
fi
if [[ $role == judge ]]; then
    if [[ -e /etc/oj/web.env || -e /etc/oj/api.env || -d /opt/oj/web ]]; then
        # GitHub Actions runs the disposable integration pair on loopback only.
        if [[ ${OJ_CI_LOOPBACK:-} != 1 ]] || ! grep -qxF OJ_API_HOST=127.0.0.1 /etc/oj/api.env; then
            echo 'This machine already hosts the OJ web application.' >&2
            exit 1
        fi
    fi
    arg=$(realpath -e "$arg")
elif [[ -e /etc/oj/judge.env || -d /opt/oj/judge ]]; then
    echo 'This machine already hosts the OJ worker.' >&2
    exit 1
fi
cd "$(dirname "$0")/.."
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3 openssl ca-certificates
install -d -m755 /etc/oj /opt/oj /var/lib/oj
account="oj$role"
getent passwd "$account" >/dev/null || useradd --system --user-group --home-dir "/var/lib/oj/$role" --shell /usr/sbin/nologin "$account"
install -d -m700 -o "$account" -g "$account" "/var/lib/oj/$role"
install -m755 deploy/oj /usr/local/sbin/oj
if [[ $role == web ]]; then
    apt-get install -y python3-venv postgresql-16 postgresql-client-16 nginx
    systemctl enable --now postgresql
    if ! runuser -u postgres -- psql -Atc "SELECT 1 FROM pg_roles WHERE rolname='ojweb'" | grep -qx 1; then
        runuser -u postgres -- createuser --no-superuser --no-createdb --no-createrole ojweb
    fi
    if ! runuser -u postgres -- psql -Atc "SELECT 1 FROM pg_database WHERE datname='ojdb'" | grep -qx 1; then
        runuser -u postgres -- createdb -O ojweb ojdb
    fi
    python3 -m venv /opt/oj/venv
    /opt/oj/venv/bin/pip install -r requirements.txt
    install -d -m755 /opt/oj/web
    cp -R app tools init_db.py /opt/oj/web/
    python3 -I deploy/install-math.py /opt/oj/web/app/static
    for name in problems uploads backups; do
        install -d -m700 -o ojweb -g ojweb "/var/lib/oj/web/$name"
    done
    if [[ ! -e /etc/oj/web.env ]]; then
        (umask 077; printf 'DATABASE_URL=postgresql+psycopg2:///ojdb\nOJ_DATA_ROOT=/var/lib/oj/web\nSESSION_COOKIE_SECURE=1\nSESSION_SECRET_KEY=%s\n' "$(openssl rand -hex 48)" > /etc/oj/web.env)
    fi
    python3 deploy/pair.py web "$arg"
    install -m644 deploy/oj-{web,api}.service deploy/oj-auto-backup.{service,timer} /etc/systemd/system/
    systemctl daemon-reload
    oj init
    if [[ -n ${3:-} ]]; then
        [[ $3 =~ ^[a-zA-Z0-9.-]+$ ]] || exit 1
        site="/etc/nginx/sites-available/oj"
        if [[ ! -e $site ]]; then
            sed "s/OJ_DOMAIN/$3/g" deploy/nginx.conf > "$site"
            ln -s "$site" /etc/nginx/sites-enabled/oj
        fi
        nginx -t
        systemctl enable --now nginx
        systemctl reload nginx
    fi
    echo 'Web installed. Import the backup before running sudo oj start.'
else
    bash deploy/install-isolate.sh
    install -d -m755 /opt/oj/judge/app
    install -m644 worker.py /opt/oj/judge/
    install -m644 app/{judge,judge_isolate,judge_process,cases,languages}.py /opt/oj/judge/app/
    python3 deploy/pair.py judge "$arg"
    install -m644 deploy/oj-judge.service /etc/systemd/system/
    systemctl daemon-reload
    echo 'Judge installed. Start once the private endpoint is ready.'
fi
