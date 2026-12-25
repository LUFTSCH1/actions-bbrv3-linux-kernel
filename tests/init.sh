#!/bin/sh
set -eu
export PATH=/bin

# Require iproute2 and check the native executables in preflight. Explicit paths bypass built-in
# applets with fewer options.
# https://github.com/mirror/busybox/blob/371fe9f71d445d18be28c82a2a6d82115c8af19d/shell/Config.src#L118-L132
# https://man7.org/linux/man-pages/man8/tc.8.html#DESCRIPTION
tc=/bin/tc
if [ "${1-}" = --check-tools ]; then
    version=$("$tc" -V 2>&1)
    echo "$version" | grep -F iproute2
    # Require a successful version probe as well as the expected implementation.
    # https://man7.org/linux/man-pages/man8/ip.8.html#EXIT_STATUS
    version=$(/bin/ip -V)
    echo "$version" | grep -F iproute2
    /bin/runc --version
    /bin/nft --version
    /bin/insmod --help >/dev/null
    exit 0
fi

# Only guest PID 1 may mount filesystems and power off. Turn a failed stage into a serial error
# marker before shutdown.
# https://docs.kernel.org/filesystems/ramfs-rootfs-initramfs.html#what-is-initramfs
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#trap
[ "$$" -eq 1 ] || { echo "Run only as the test guest's init" >&2; exit 1; }
stage=mount
trap 'echo "KVMNET-FAIL stage=$stage status=$?" >&2; poweroff -f' EXIT
# Mount devtmpfs before opening the console. Use guest procfs and sysfs for the remaining runtime
# checks.
# https://docs.kernel.org/admin-guide/serial-console.html#linux-serial-console
# https://github.com/torvalds/linux/blob/v7.4/drivers/base/Kconfig#L31-L48
busybox mount -t devtmpfs devtmpfs /dev
exec </dev/console >/dev/console 2>&1
busybox mount -t proc proc /proc
busybox mount -t sysfs sysfs /sys
ln -sf /proc/self/fd/0 /dev/stdin
# Report the running image's identity even with quiet on the command line. The build and
# signing jobs check this line against the repository owner, logical host and exact ABI.
# https://github.com/torvalds/linux/blob/v7.4/init/version.c#L36-L39
# https://man7.org/linux/man-pages/man5/proc_version.5.html#DESCRIPTION
# Firmware may leave the console mid-line. Start a new line before the serial marker.
# https://docs.kernel.org/admin-guide/serial-console.html#linux-serial-console
stage=kernel
test "$(uname -r)" = "$(cat /abi)"
version=$(cat /proc/version)
printf '\nKVMNET-VERSION %s\n' "$version"
# Distinguish the algorithm version from its registered name. Require version 3, then exercise the
# same sysctl round trip an administrator uses.
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L75
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L2207
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L2271
# https://docs.kernel.org/networking/ip-sysctl.html#tcp-variables
test "$(cat /cc)" = bbr
test "$(cat /sys/module/tcp_bbr/version)" = 3
test "$(cat /proc/sys/net/ipv4/tcp_congestion_control)" = bbr
echo cubic > /proc/sys/net/ipv4/tcp_congestion_control
echo bbr > /proc/sys/net/ipv4/tcp_congestion_control
test "$(cat /proc/sys/net/ipv4/tcp_congestion_control)" = bbr
# Check the compiled qdisc choice before replacing any queue. Capture the x86 flags from this boot
# for the fallback CPU test.
# https://docs.kernel.org/admin-guide/sysctl/net.html#default-qdisc
# https://github.com/torvalds/linux/blob/v7.4/lib/Kconfig.debug#L398-L409
test "$(cat /proc/sys/net/core/default_qdisc)" = fq
test -e /sys/kernel/btf/vmlinux
if [ "$(uname -m)" = x86_64 ]; then
    # Firmware may leave the serial console mid-line.
    printf '\n'
    grep -m 1 '^flags' /proc/cpuinfo
fi
# Probe crash interfaces without reserving memory or loading a crash kernel. Only the regular
# profiles expose them.
# https://docs.kernel.org/admin-guide/kdump/kdump.html#system-kernel-config-options
# https://docs.kernel.org/admin-guide/kdump/kdump.html#crashkernel-syntax
stage=kdump
case "$(cat /abi)" in
    *-kvmnet) test ! -e /sys/kernel/kexec/crash_size ;;
    *)
        test "$(cat /sys/kernel/kexec/crash_size)" = 0
        test "$(cat /sys/kernel/kexec/crash_loaded)" = 0
        ;;
esac
# Allow bounded device initialization time. Require the expected disk, NIC and tunnel interface in
# the guest.
# https://github.com/torvalds/linux/blob/v7.4/drivers/block/Kconfig#L307-L313
# https://github.com/torvalds/linux/blob/v7.4/drivers/net/Kconfig#L443-L451
# https://github.com/torvalds/linux/blob/v7.4/drivers/net/Kconfig#L391-L413
stage=virtio
for _ in 1 2 3 4 5; do
    if [ -b /dev/vda ] && [ -d /sys/class/net/eth0 ]; then break; fi
    sleep 1
done
test -b /dev/vda
test -d /sys/class/net/eth0
test -c /dev/net/tun
# Load dependencies in the order computed on the host. Inflate Alpine modules in guest memory when
# userspace lacks the decoder.
# https://github.com/torvalds/linux/blob/v7.4/kernel/module/Kconfig#L362-L366
# https://github.com/torvalds/linux/blob/v7.4/kernel/module/Kconfig#L368-L372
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

# Exercise KFD registration and module signature enforcement on a separate boot. This checks
# initialization without claiming GPU execution.
# https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdkfd/Kconfig#L6-L13
# https://docs.kernel.org/admin-guide/module-signing.html#non-valid-signatures-and-unsigned-modules
# https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdkfd/kfd_chardev.c#L154-L169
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

# Run the transport probe on guest loopback. Report registered GCM implementations without
# depending on architecture-specific driver names.
# https://docs.kernel.org/networking/tls.html#creating-a-tls-connection
# https://man7.org/linux/man-pages/man7/tcp.7.html#DESCRIPTION
stage=tcp
ip link set lo up
load_modules tls
test-tcp "$(cat /cc)"
# Show registered implementations without depending on driver names or priorities.
busybox awk '
    $1 == "name" { gcm = ($3 == "gcm(aes)") }
    gcm && $1 == "driver" { print "AES-GCM driver:", $3 }
' /proc/crypto
# Check the actual root scheduler after replacement separately from the namespace default.
# https://man7.org/linux/man-pages/man8/tc-fq.8.html#DESCRIPTION
# https://docs.kernel.org/admin-guide/sysctl/net.html#default-qdisc
stage=fq
ip link set eth0 up
ip -6 addr add 2001:db8::1/64 dev eth0
"$tc" qdisc replace dev eth0 root fq
queues=$("$tc" qdisc show dev eth0)
printf '%s\n' "$queues"
printf '%s\n' "$queues" | grep -Eq '^qdisc fq [^ ]+ root( |$)'
# Load an inet ruleset with a flowtable and translation hooks. Parsing alone would not exercise
# registration in the kernel.
# https://docs.kernel.org/networking/nf_flowtable.html#example-configuration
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
# Take the baseline sample before loading optional schedulers. Exercise the modular queue only
# after recording memory usage.
# https://man7.org/linux/man-pages/man5/proc_meminfo.5.html#DESCRIPTION
# https://github.com/torvalds/linux/blob/v7.4/net/sched/Kconfig#L334-L345
stage=memory
grep -E '^(MemTotal|MemAvailable|Slab|SUnreclaim|KernelStack|PageTables|Percpu):' /proc/meminfo
stage=modules
load_modules qdisc
"$tc" qdisc replace dev eth0 root fq_pie
"$tc" qdisc show dev eth0

# Exercise a user namespace with root mapping before staging the container networking stack.
# https://man7.org/linux/man-pages/man1/unshare.1.html#OPTIONS
# https://github.com/torvalds/linux/blob/v7.4/init/Kconfig#L1243-L1255
stage=userns
busybox unshare -Ur /bin/busybox true
stage=container-modules
load_modules container
# Enable controllers at the parent. Check the child interface and round-trip a writable weight to
# catch missing controller support.
# https://docs.kernel.org/admin-guide/cgroup-v2.html#controlling-controllers
# https://docs.kernel.org/admin-guide/cgroup-v2.html#io-interface-files
stage=cgroup
mount -t cgroup2 none /sys/fs/cgroup
echo "+cpu +cpuset +memory +io +pids" > /sys/fs/cgroup/cgroup.subtree_control
controls=/sys/fs/cgroup/controls
busybox mkdir "$controls"
test -f "$controls/memory.swap.max"
test -f "$controls/io.prio.class"
echo 200 > "$controls/io.weight"
grep -qx 'default 200' "$controls/io.weight"
busybox rmdir "$controls"

# Put work and upper directories on the same filesystem and keep an independent lower file for the
# copy-up check.
# https://docs.kernel.org/filesystems/overlayfs.html#upper-and-lower
stage=overlay
mount -t tmpfs tmpfs /tmp
cd /tmp
busybox mkdir -p lower/bin upper work rootfs
busybox cp /bin/busybox lower/bin/
echo original > lower/probe
mount -t overlay overlay -o lowerdir=lower,upperdir=upper,workdir=work rootfs
# Expose the supplied oci.json as the bundle config. A real runc process writes through the
# overlay, leaving the lower file unchanged.
# https://github.com/opencontainers/runtime-spec/blob/v1.2.1/config.md#L27-L45
# https://github.com/opencontainers/runtime-spec/blob/v1.2.1/config.md#L237-L255
# https://github.com/opencontainers/runtime-spec/blob/v1.2.1/config-linux.md#L20-L43
ln -s /oci.json config.json
stage=oci
/bin/runc --root /run/runc run probe
test "$(cat upper/probe)" = written
test "$(cat lower/probe)" = original

# Place one veth endpoint in a new namespace. A local ping checks forwarding through the bridge
# without external traffic.
# https://man7.org/linux/man-pages/man4/veth.4.html#DESCRIPTION
# https://man7.org/linux/man-pages/man8/ip-netns.8.html#DESCRIPTION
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

# Clear the failure trap only after all checks. Emit a marker containing both expected kernel
# properties before powering off.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#trap
trap - EXIT
echo "KVMNET-OK $(uname -r) $(cat /cc)"
poweroff -f
