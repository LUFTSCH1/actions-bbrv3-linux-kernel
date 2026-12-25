#!/bin/sh
# Invoked in a disposable checkout. Do not run any installer or boot a guest.
set -eu
# Run from this archive even if the caller exports a CDPATH.
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Builtins
unset CDPATH
cd "$(dirname "$0")/.."
# Collect comparable identity, memory and free-space data from the running host without installing
# or loading a kernel.
# https://man7.org/linux/man-pages/man5/os-release.5.html#DESCRIPTION
# https://man7.org/linux/man-pages/man5/proc_meminfo.5.html#DESCRIPTION
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/df.html#tag_20_33_10
[ "$(uname -s)" = Linux ] || { echo 'Linux required' >&2; exit 1; }
arch=$(uname -m)
kernel=$(uname -r)
printf 'machine=%s kernel=%s\n' "$arch" "$kernel"
if [ -r /etc/os-release ]; then grep -E '^(ID|VERSION_ID)=' /etc/os-release || :; fi
awk '/^(MemTotal|MemAvailable|SwapTotal):/ {print $1, $2, $3}' /proc/meminfo
for path in / /boot /tmp; do
    if [ -d "$path" ]; then
        # A failed df must not look like a successful sample with an empty value.
        # https://manpages.debian.org/bookworm/dash/dash.1.en.html#Pipelines
        report=$(df -Pk "$path")
        printf '%s\n' "$report" | awk -v p="$path" 'END {print p, "free KiB:", $4}'
    fi
done
# Treat device paths and live defaults as observations. A host can lack KVM acceleration or have
# an administrator-selected queue.
# https://github.com/torvalds/linux/blob/v7.4/drivers/net/Kconfig#L391-L413
# https://github.com/torvalds/linux/blob/v7.4/lib/Kconfig.debug#L398-L409
# https://docs.kernel.org/admin-guide/sysctl/net.html#default-qdisc
# https://docs.kernel.org/networking/ip-sysctl.html#tcp-variables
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

# A Git archive has no index. Initialize one only in the exported temporary directory so the
# repository checks can enumerate its files.
# https://git-scm.com/docs/git-init.html#_description
# https://git-scm.com/docs/git-ls-files.html#_options
# https://docs.python.org/3.11/library/unittest.html#test-discovery
if command -v git >/dev/null && command -v python3 >/dev/null &&
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    if [ ! -e .git ] && [ "${KVMNET_TEMP_CHECKOUT:-}" = 1 ]; then git init -q; fi
    sh tests/check.sh
else
    if [ "${CI:-}" = true ]; then echo 'CI requires Git and Python 3.11+' >&2; exit 1; fi
    echo 'SKIP Python suite (requires Python 3.11+ and Git)'
    sh tests/packaging/boot-policy.sh
fi

# Compile the probe locally if possible and check the current algorithm over loopback. Allow an
# IPv4-only host without weakening guest requirements.
# https://man7.org/linux/man-pages/man7/tcp.7.html#DESCRIPTION
# https://docs.kernel.org/networking/ip-sysctl.html#tcp-variables
if command -v cc >/dev/null && [ -r /proc/sys/net/ipv4/tcp_congestion_control ]; then
    out=$(mktemp -d)
    trap 'rm -rf "$out"' EXIT
    if cc -std=c11 -Os -Wall -Wextra -Werror -s -o "$out/tcp" tests/guest/tcp.c; then
        # Check the read before set can replace its exit status.
        # https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_09_01_03
        current=$(cat /proc/sys/net/ipv4/tcp_congestion_control)
        set -- "$current"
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
