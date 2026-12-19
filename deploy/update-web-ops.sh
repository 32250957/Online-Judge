#!/bin/bash
# Upgrade only the web files changed by this operations patch on a native VM.
set -Eeuo pipefail
[[ $EUID == 0 && -f /etc/oj/web.env && -f /etc/oj/api.env &&
    ! -e /etc/oj/judge.env && $(hostname -s) != oj-judge ]] ||
    { echo "Use sudo on a web-only VM" >&2; exit 1; }
[[ $# == 0 || ( $# == 1 && $1 == --enable-daily ) ]] || exit 2
cd "$(dirname "$0")/.."
systemctl is-active --quiet oj-web
systemctl is-active --quiet oj-api
/usr/local/sbin/oj check
exec 9>/run/oj-maintenance.lock
flock -n 9 || { echo 'Another maintenance operation is active' >&2; exit 1; }
if [[ $(runuser -u postgres -- psql -XAt -v ON_ERROR_STOP=1 -d ojdb \
    -c "SELECT count(*) FROM judge_jobs WHERE status IN ('QUEUED','RUNNING')") != 0 ]]; then
    echo 'Retry when the queue is empty.' >&2
    exit 1
fi

# Keep the previous executables, templates and units in a private rollback tree.
saved=$(mktemp -d /root/oj-ops-rollback-XXXXXXXX)
echo "Previous files: $saved"
paths=()
replace() {
    local source=$1 dest=$2 mode=$3
    [[ -f $source && ! -L $dest ]] || return 1
    if [[ -e $dest ]]; then
        mkdir -p "$saved$(dirname "$dest")"
        cp -p "$dest" "$saved$dest"
    fi
    paths+=("$dest")
    install -m "$mode" "$source" "$dest.ops-new"
    mv -T "$dest.ops-new" "$dest"
}
rollback() {
    trap - ERR
    echo 'Update failed. Restoring previous files.' >&2
    for dest in "${paths[@]}"; do
        if [[ -f $saved$dest ]]; then
            cp -p "$saved$dest" "$dest"
        else
            rm -f -- "$dest"
        fi
    done
    systemctl daemon-reload
    systemctl restart oj-web
    exit 1
}
trap rollback ERR
for f in app/main.py app/templates/{base,home}.html app/static/{style.css,interactive-theme.js} tools/oj_ops.py; do
    replace "$f" "/opt/oj/web/$f" 644
done
replace deploy/oj /usr/local/sbin/oj 755
for f in oj-auto-backup.service oj-auto-backup.timer; do
    replace "deploy/$f" "/etc/systemd/system/$f" 644
done
systemctl daemon-reload
systemctl restart oj-web
curl -fsS --max-time 10 --retry 10 --retry-connrefused --retry-delay 2 http://127.0.0.1:8000/login >/dev/null
systemctl is-active --quiet oj-api
trap - ERR
exec 9>&-
if [[ ${1:-} == --enable-daily ]]; then
    systemctl start oj-auto-backup.service
    systemctl enable --now oj-auto-backup.timer
    systemctl list-timers --no-pager oj-auto-backup.timer
fi
echo 'Web operations patch installed.'
