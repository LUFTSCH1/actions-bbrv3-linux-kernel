#!/bin/sh
# Invoked in a disposable checkout. Do not run any installer or boot a guest.
set -eu
cd "$(dirname "$0")/.."
[ "$(uname -s)" = Linux ] || { echo 'Linux required' >&2; exit 1; }
arch=$(uname -m)
printf 'machine=%s kernel=%s\n' "$arch" "$(uname -r)"
if [ -r /etc/os-release ]; then grep -E '^(ID|VERSION_ID)=' /etc/os-release || :; fi
awk '/^(MemTotal|MemAvailable|SwapTotal):/ {print $1, $2, $3}' /proc/meminfo
for path in / /boot /tmp; do
    if [ -d "$path" ]; then
        df -Pk "$path" | awk -v p="$path" 'END {print p, "free KiB:", $4}'
    fi
done
for feature in /dev/kvm /dev/net/tun /sys/kernel/btf/vmlinux; do
    if [ -e "$feature" ]; then echo "$feature present"; else echo "$feature absent"; fi
done
for setting in ipv4/tcp_available_congestion_control ipv4/tcp_congestion_control core/default_qdisc; do
    if [ -r "/proc/sys/net/$setting" ]; then
        printf '%s=%s\n' "$setting" "$(cat "/proc/sys/net/$setting")"
    fi
done
if command -v "qemu-system-$arch" >/dev/null; then
    "qemu-system-$arch" -accel help
else
    echo 'SKIP QEMU accelerator list (no emulator installed)'
fi

# A private empty Git index lets the file tests inspect the exported sources.
if command -v git >/dev/null && command -v python3 >/dev/null &&
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    if [ ! -e .git ] && [ "${KVMNET_TEMP_CHECKOUT:-}" = 1 ]; then git init -q; fi
    sh tests/check.sh
else
    if [ "${CI:-}" = true ]; then echo 'CI requires Git and Python 3.11+' >&2; exit 1; fi
    echo 'SKIP Python suite (requires Python 3.11+ and Git)'
    sh tests/boot-policy.sh
fi

if command -v cc >/dev/null && [ -r /proc/sys/net/ipv4/tcp_congestion_control ]; then
    out=$(mktemp -d)
    trap 'rm -rf "$out"' EXIT
    if cc -std=c11 -Os -Wall -Wextra -Werror -s -o "$out/tcp" tests/tcp.c; then
        set -- "$(cat /proc/sys/net/ipv4/tcp_congestion_control)"
        if ! grep -qs '^00000000000000000000000000000001 .* lo$' /proc/net/if_inet6; then
            echo 'SKIP IPv6 loopback (no ::1)'
            set -- "$@" --ipv4-only
        fi
        "$out/tcp" "$@"
    else
        echo 'TCP helper failed to compile' >&2
        exit 1
    fi
else
    echo 'SKIP TCP transfer (no compiler or TCP settings)'
fi
echo 'Host checks complete. Only the currently running kernel was examined.'
