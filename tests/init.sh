#!/bin/sh
set -eu
export PATH=/bin

# ash can prefer the BusyBox tc applet over an executable found in PATH.
tc=/bin/tc
if [ "${1-}" = --check-tools ]; then
    version=$("$tc" -V 2>&1)
    echo "$version" | grep -F iproute2
    /bin/nft --version
    /bin/insmod --help >/dev/null
    exit 0
fi

[ "$$" -eq 1 ] || { echo "Run only as the test guest's init" >&2; exit 1; }
stage=mount
# A failed assertion must stop the test without killing PID 1.
trap 'echo "KVMNET-FAIL stage=$stage status=$?" >&2; poweroff -f' EXIT
busybox mount -t devtmpfs devtmpfs /dev
exec </dev/console >/dev/console 2>&1
busybox mount -t proc proc /proc
busybox mount -t sysfs sysfs /sys
ln -sf /proc/self/fd/0 /dev/stdin
stage=kernel
test "$(uname -r)" = "$(cat /abi)"
test "$(cat /proc/sys/net/ipv4/tcp_congestion_control)" = "$(cat /cc)"
test "$(cat /proc/sys/net/core/default_qdisc)" = fq
test -e /sys/kernel/btf/vmlinux
if [ "$(uname -m)" = x86_64 ]; then
    # Firmware may leave the serial console mid-line.
    printf '\n'
    grep -m 1 '^flags' /proc/cpuinfo
fi
stage=virtio
for _ in 1 2 3 4 5; do
    if [ -b /dev/vda ] && [ -d /sys/class/net/eth0 ]; then break; fi
    sleep 1
done
test -b /dev/vda
test -d /sys/class/net/eth0
test -c /dev/net/tun
# Debian's kmod can be built without zlib. Unpack the Alpine copy in RAM.
load_module() {
    if [ -f "/$1.ko.gz" ]; then busybox gunzip "/$1.ko.gz"; fi
    /bin/insmod "/$1.ko"
    taint=$(cat "/sys/module/$1/taint")
    case "$taint" in *E*) echo "Unverified signature on $1" >&2; exit 1 ;; esac
}

stage=tcp
ip link set lo up
load_module tls
test-tcp "$(cat /cc)"
# Show registered implementations without depending on driver names or priorities.
busybox awk '
    $1 == "name" { gcm = ($3 == "gcm(aes)") }
    gcm && $1 == "driver" { print "AES-GCM driver:", $3 }
' /proc/crypto
stage=fq
ip link set eth0 up
ip -6 addr add 2001:db8::1/64 dev eth0
"$tc" qdisc replace dev eth0 root fq
queues=$("$tc" qdisc show dev eth0)
printf '%s\n' "$queues"
printf '%s\n' "$queues" | grep -Eq '^qdisc fq [^ ]+ root( |$)'
stage=nftables
/bin/nft -f - <<'RULES'
table inet relay {
    flowtable fast { hook ingress priority 0; devices = { eth0 }; }
    chain forward {
        type filter hook forward priority 0; policy drop;
        meta l4proto { tcp, udp } flow add @fast
        ct state established,related accept
    }
    chain prerouting {
        type nat hook prerouting priority dstnat;
        tcp dport 443 dnat ip to 192.0.2.1:8443
        udp dport 443 dnat ip6 to [2001:db8::2]:8443
    }
    chain postrouting {
        type nat hook postrouting priority srcnat;
        oifname "eth0" masquerade
    }
}
RULES
/bin/nft -n list ruleset
stage=memory
grep -E '^(MemTotal|MemAvailable|Slab|SUnreclaim|KernelStack|PageTables|Percpu):' /proc/meminfo
# Keep the default fq memory sample independent of optional schedulers.
stage=modules
load_module sch_pie
load_module sch_fq_pie
"$tc" qdisc replace dev eth0 root fq_pie
"$tc" qdisc show dev eth0
trap - EXIT
echo "KVMNET-OK $(uname -r) $(cat /cc)"
poweroff -f
