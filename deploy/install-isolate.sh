#!/bin/bash
set -euo pipefail
test "$EUID" = 0
test -e /sys/fs/cgroup/cgroup.controllers
apt-get install -y build-essential git gcc-13 g++-13 openjdk-17-jdk-headless libcap-dev libseccomp-dev libsystemd-dev pkg-config
pin=8f185bb37f3f23e29b33b0c7727c91c13429abe3
if [[ -e /usr/local/etc/isolate && ! -f /etc/oj/isolate.version ]]; then
    echo 'Existing Isolate configuration found. Use a fresh judge VM.' >&2
    exit 1
fi
if [[ $(cat /etc/oj/isolate.version 2>/dev/null || true) != "$pin" ]]; then
    # Isolate's Makefile otherwise continues with an empty SYSTEMD_LIBS.
    pkg-config --print-errors --exists libsystemd
    for map in passwd group; do
        getent "$map" | awk -F: '$3 >= 60000 && $3 < 60100 {bad=1} END {exit bad}'
    done
    src=$(mktemp -d)
    trap 'rm -rf "$src"' EXIT
    git init -q "$src"
    git -C "$src" fetch --depth 1 https://github.com/ioi/isolate.git "$pin"
    git -C "$src" checkout --detach FETCH_HEAD
    make -C "$src" -j2 isolate isolate-cg-keeper
    make -C "$src" install
    sed -i '/^subid_user = /d' /usr/local/etc/isolate
    printf 'first_uid = 60000\nfirst_gid = 60000\nnum_boxes = 100\n' >> /usr/local/etc/isolate
    echo "$pin" > /etc/oj/isolate.version
fi
install -m644 deploy/var-local-lib-isolate.mount /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now var-local-lib-isolate.mount
systemctl start isolate.service
