#!/bin/bash
# Upgrade the GOJ web UI and web operations tools on a native web VM.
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

# Install new renderer dependencies before replacing any live files.
/opt/oj/venv/bin/pip install --disable-pip-version-check --only-binary=:all: mistune==3.4.0 Pygments==2.21.0 pyotp==2.9.0

python3 -I deploy/install-math.py /opt/oj/web/app/static

# Keep the previous executables, templates and units in a private rollback tree.
saved=$(mktemp -d /root/oj-ops-rollback-XXXXXXXX)
echo "Previous files: $saved"
paths=()
nginx_changed=0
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
    if (( nginx_changed )); then
        nginx -t && systemctl reload nginx
    fi
    systemctl restart oj-web oj-api
    exit 1
}
trap rollback ERR
web_files=(
    app/static/{admin-danger-confirm.js,math-copy.js}
    app/templates/{queue_status,worker_status}.html
    app/static/{site-appearance.css,site-appearance.js,admin-appearance.js,christmas.svg}
    app/templates/admin_appearance.html
    app/site_appearance.py
    app/static/{codemirror.js,codemirror.css,completion.js,workspace.js,ide.js,ide.css}
    app/static/{learning.css,status-board.js,reference.js,classroom.js,event-live.js,authoring.js,authoring.css,style.css,community.css,groups.css,groups.js,interactive-theme.js,goj.css,goj-admin.css,admin-workspace.js,goj.js,goj.svg,winter.svg}
    app/templates/partials/{status_rows,live_notice,event_monitor,question_fields,agreements,round_hero,round_nav,round_discussion,cubes,goj,password,banner_fields,admin_nav}.html
    app/templates/{contest_detail,contest_manage,contests,score_table,group_detail,group_admin,group_content,group_practice_detail,groups,group_form,user_profile}.html
    app/templates/{base,messages,home,index,problem,submission,submissions}.html
    app/templates/{confirm_admin,login,policy,guardians,register,change_password,admin_users,board_list}.html
    app/templates/{admin_algorithm_tags,admin_backups,admin_diagnostics,admin_profile_assets,admin_ratings,admin_security,problem_form}.html
    app/templates/{admin_timing,admin,admin_problems,admin_audit_logs,contest_form}.html
    app/templates/{assessment,growth,classroom,study,account,board_post,group_board_post,admin_notifications}.html
    app/{assessment,status_board,class_actions,event_ops,visitors,accounts,profiles,calendar_kst,problem_data,contest_scores,contests,permissions,practice_board,notifications,grading}.py
    app/{access,timing,queue,authoring,classroom,judge_api,trials,main,models,schema,signup}.py tools/oj_ops.py
)
for f in "${web_files[@]}"; do
    replace "$f" "/opt/oj/web/$f" 644
done
# Preserve Certbot's TLS directives and the operator's other sites. Only
# update the dedicated GOJ vhost when it matches this installer.
site=/etc/nginx/sites-available/oj
if [[ -f "$site" && ! -L "$site" ]] && grep -Fq 'proxy_pass http://127.0.0.1:8000;' "$site"; then
    if ! grep -Eq '^[[:space:]]*server_tokens[[:space:]]' "$site"; then
        sed -E '/^[[:space:]]*server_name[[:space:]].*;/i\    server_tokens off;' "$site" > "$saved/oj.conf"
        if ! cmp -s "$site" "$saved/oj.conf"; then
            replace "$saved/oj.conf" "$site" "$(stat -c %a "$site")"
            nginx_changed=1
            nginx -t
        fi
    fi
else
    echo 'Custom proxy configuration: review server_tokens separately.'
fi
replace deploy/oj /usr/local/sbin/oj 755
for f in oj-auto-backup.service oj-auto-backup.timer; do
    replace "deploy/$f" "/etc/systemd/system/$f" 644
done
systemctl daemon-reload
systemctl restart oj-web
curl -fsS --max-time 10 --retry 10 --retry-connrefused --retry-delay 2 http://127.0.0.1:8000/login >/dev/null
curl -fsS --max-time 10 http://127.0.0.1:8000/ -o "$saved/home-check.html"
grep -q '/static/goj.css' "$saved/home-check.html"
grep -q '/static/mathjax/es5/tex-svg.js' "$saved/home-check.html"
for page in robots.txt .well-known/security.txt; do
    curl -fsS --max-time 10 "http://127.0.0.1:8000/$page" >/dev/null
done
for asset in mathjax/es5/tex-svg.js mathjax/es5/ui/safe.js admin-danger-confirm.js math-copy.js site-appearance.css site-appearance.js admin-appearance.js christmas.svg learning.css status-board.js completion.js workspace.js classroom.js event-live.js reference.js codemirror.js codemirror.css ide.js ide.css authoring.js authoring.css community.css groups.css groups.js goj.css goj-admin.css admin-workspace.js goj.js goj.svg winter.svg; do
    curl -fsS --max-time 10 "http://127.0.0.1:8000/static/$asset" >/dev/null
done
# The web process creates new tables before the private API starts using them.
systemctl restart oj-api
api_host=$(sed -n 's/^OJ_API_HOST=//p' /etc/oj/api.env)
status=$(curl --noproxy '*' --cacert /etc/oj/api.crt -sS --max-time 5 --retry 10 \
    --retry-connrefused --retry-delay 1 -o /dev/null -w '%{http_code}' "https://$api_host:9443/v1/claim")
[[ "$status" == 401 ]]
systemctl is-active --quiet oj-api
if (( nginx_changed )); then
    systemctl reload nginx
fi
trap - ERR
exec 9>&-
if [[ ${1:-} == --enable-daily ]]; then
    systemctl start oj-auto-backup.service
    systemctl enable --now oj-auto-backup.timer
    systemctl list-timers --no-pager oj-auto-backup.timer
fi
echo 'Web operations patch installed.'
