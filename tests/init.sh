#!/bin/sh
set -eu
export PATH=/bin

# ash can prefer the BusyBox tc applet over an executable found in PATH.
tc=/bin/tc
if [ "${1-}" = --check-tools ]; then
    version=$("$tc" -V 2>&1)
    echo "$version" | grep -F iproute2
    /bin/ip -V | grep -F iproute2
    /bin/runc --version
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
test "$(cat /cc)" = bbr
test "$(cat /sys/module/tcp_bbr/version)" = 3
test "$(cat /proc/sys/net/ipv4/tcp_congestion_control)" = bbr
# Exercise a distribution sysctl that switches back to BBR by its Linux name.
echo cubic > /proc/sys/net/ipv4/tcp_congestion_control
echo bbr > /proc/sys/net/ipv4/tcp_congestion_control
test "$(cat /proc/sys/net/ipv4/tcp_congestion_control)" = bbr
test "$(cat /proc/sys/net/core/default_qdisc)" = fq
test -e /sys/kernel/btf/vmlinux
if [ "$(uname -m)" = x86_64 ]; then
    # Firmware may leave the serial console mid-line.
    printf '\n'
    grep -m 1 '^flags' /proc/cpuinfo
fi
stage=kdump
# QEMU boots without a crashkernel reservation or a preloaded capture image.
case "$(cat /abi)" in
    *-kvmnet) test ! -e /sys/kernel/kexec/crash_size ;;
    *)
        test "$(cat /sys/kernel/kexec/crash_size)" = 0
        test "$(cat /sys/kernel/kexec/crash_loaded)" = 0
        ;;
esac
stage=virtio
for _ in 1 2 3 4 5; do
    if [ -b /dev/vda ] && [ -d /sys/class/net/eth0 ]; then break; fi
    sleep 1
done
test -b /dev/vda
test -d /sys/class/net/eth0
test -c /dev/net/tun
# Debian's kmod can be built without zlib. Unpack the Alpine copy in RAM.
load_modules() {
    while read -r mod; do
        if [ -f "/$mod.ko.gz" ]; then busybox gunzip "/$mod.ko.gz"; fi
        /bin/insmod "/$mod.ko"
        name=$(printf '%s' "$mod" | busybox tr - _)
        taint=$(cat "/sys/module/$name/taint")
        case "$taint" in *E*) echo "Unverified signature on $mod" >&2; exit 1 ;; esac
    done < "/$1.modules"
}

# KFD registers its character device even without an AMD PCI device.
if [ -s /amdgpu.modules ]; then
    stage=amdgpu
    test "$(cat /sys/module/module/parameters/sig_enforce)" = Y
    load_modules amdgpu
    test -d /sys/module/amdgpu
    test -c /dev/kfd
    test -d /sys/class/kfd/kfd/topology/nodes
    trap - EXIT
    echo "KVMNET-KFD $(uname -r)"
    poweroff -f
    exit 0
fi

stage=tcp
ip link set lo up
load_modules tls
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
load_modules qdisc
"$tc" qdisc replace dev eth0 root fq_pie
"$tc" qdisc show dev eth0

stage=userns
busybox unshare -Ur /bin/busybox true
stage=container-modules
load_modules container
stage=cgroup
mount -t cgroup2 none /sys/fs/cgroup
echo "+cpu +cpuset +memory +io +pids" > /sys/fs/cgroup/cgroup.subtree_control
# Some controllers expose limits only on child cgroups.
controls=/sys/fs/cgroup/controls
busybox mkdir "$controls"
test -f "$controls/memory.swap.max"
test -f "$controls/io.prio.class"
echo 200 > "$controls/io.weight"
grep -qx 'default 200' "$controls/io.weight"
busybox rmdir "$controls"

stage=overlay
# Keep the writable layer and the lower tree on the same tmpfs.
mount -t tmpfs tmpfs /tmp
cd /tmp
busybox mkdir -p lower/bin upper work rootfs
busybox cp /bin/busybox lower/bin/
echo original > lower/probe
mount -t overlay overlay -o lowerdir=lower,upperdir=upper,workdir=work rootfs
ln -s /oci.json config.json
stage=oci
/bin/runc --root /run/runc run probe
test "$(cat upper/probe)" = written
test "$(cat lower/probe)" = original

stage=bridge
/bin/ip link add br0 type bridge
/bin/ip link add parent type veth peer name peer0
/bin/ip link set parent master br0
/bin/ip link set br0 up
/bin/ip link set parent up
/bin/ip addr add 192.0.2.1/24 dev br0
/bin/ip netns add probe
/bin/ip link set peer0 netns probe
/bin/ip -n probe addr add 192.0.2.2/24 dev peer0
/bin/ip -n probe link set peer0 up
/bin/ip netns exec probe busybox ping -c 1 -W 5 192.0.2.1
echo "OCI, OverlayFS, cgroup v2 and bridge verified"

trap - EXIT
echo "KVMNET-OK $(uname -r) $(cat /cc)"
poweroff -f
