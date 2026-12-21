#!/bin/bash
# Update the installed worker in place, retaining its enrollment and Isolate setup.
set -Eeuo pipefail
[[ $EUID == 0 && -f /etc/oj/judge.env && ! -e /etc/oj/web.env &&
   ! -e /etc/oj/api.env && $(hostname -s) != oj-web && $# == 0 ]] ||
    { echo "Use sudo on a judge-only VM" >&2; exit 1; }
cd "$(dirname "$0")/.."
exec 9>/run/oj-maintenance.lock
flock -n 9 || { echo 'Another maintenance operation is active' >&2; exit 1; }
systemctl is-active --quiet oj-judge
dest=/opt/oj/judge
saved=$(mktemp -d /root/oj-judge-rollback-XXXXXXXX)
echo "Previous files: $saved"
files=(worker.py app/{judge,judge_isolate,judge_process,cases,languages}.py)
mkdir -p "$saved/app"
for f in "${files[@]}"; do
    [[ -f "$f" && -f "$dest/$f" && ! -L "$dest/$f" ]]
    cp -p "$dest/$f" "$saved/$f"
done
rollback() {
    trap - ERR
    echo "Worker update failed. Restoring previous files." >&2
    systemctl stop oj-judge
    for f in "${files[@]}"; do
        cp -p "$saved/$f" "$dest/$f"
    done
    systemctl start oj-judge
    exit 1
}
# SIGTERM lets the worker finish its current job before exit.
systemctl stop oj-judge
trap rollback ERR
for f in "${files[@]}"; do
    install -m644 "$f" "$dest/$f"
done
(cd "$dest" && runuser -u ojjudge -- /usr/bin/python3 -B -c 'import worker')
systemctl start oj-judge
sleep 5
systemctl is-active --quiet oj-judge
trap - ERR
echo 'Judge worker updated.'
