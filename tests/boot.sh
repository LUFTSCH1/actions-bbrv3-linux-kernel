#!/bin/sh
# Exercise the exact image in software emulation, even on runners without KVM.
set -eu
arch=$2
fallback=qemu64,aes=off,avx=off,avx2=off
case "$arch" in
    x86_64) machine=q35 console=ttyS0 models='max qemu64' ;;
    aarch64) machine=virt console=ttyAMA0 models=max ;;
    *) exit 2 ;;
esac

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
root=$tmp/initramfs
docker build -f tests/initramfs.Dockerfile --output "$root" tests
truncate -s 16M "$tmp/disk"

# Direct kernel boot needs a PCI NIC but no PXE option ROM. Keep the same
# machine and devices for the quick host check and the real boot.
qemu() {
    cores=2 cpu=$model
    if [ "$model" = qemu64 ]; then
        cores=1
        cpu=$fallback
    fi
    timeout 240 "qemu-system-$arch" -machine "$machine" -accel tcg -cpu "$cpu" \
        -smp "$cores" -no-reboot -drive "file=$tmp/disk,if=virtio,format=raw" \
        -netdev user,id=net0,restrict=on -device virtio-net-pci,netdev=net0,romfile= \
        "$@"
}

if [ "$1" = --preflight ]; then
    if [ "$arch" = x86_64 ]; then
        # chroot alone inherits the runner's CPU. Exercise the guest's PID 1
        # on the fallback model before spending time on a kernel build.
        echo "Checking guest BusyBox with -cpu $fallback"
        qemu-x86_64 -cpu "$fallback" "$root/bin/busybox" sh -n "$root/init"
    fi
    # QEMU user mode cannot open NETLINK_NETFILTER sockets for nft.
    sudo chroot "$root" /init --check-tools
    for model in $models; do
        printf 'quit\n' | qemu -S -display none -serial none -monitor stdio
    done
    exit 0
fi

image=$1 ram=$3 abi=$4 cc=$5 payload=$7 format=$8
# Resolve the installed kernel's dependencies. Ignore the runner's modprobe rules.
mkdir "$tmp/kmod.d"
stage_modules() {
    group=$1
    shift
    for module do
        modprobe -C "$tmp/kmod.d" -d "$payload" -S "$abi" --show-depends "$module"
    done > "$tmp/dependencies"
    awk '$1 == "insmod" { print $2 }' "$tmp/dependencies" > "$tmp/paths"
    while read -r path; do
        file=${path##*/}
        # The compute boot starts fresh and must load its own dependency list.
        if [ -f "$root/$file" ] && [ "$group" != amdgpu ]; then continue; fi
        cp "$path" "$root/"
        printf '%s\n' "${file%%.ko*}"
    done < "$tmp/paths" > "$root/$group.modules"
}
stage_modules tls tls
stage_modules qdisc sch_pie sch_fq_pie
stage_modules container overlay veth bridge br_netfilter
printf '%s\n' "$abi" > "$root/abi"
printf '%s\n' "$cc" > "$root/cc"
# BuildKit can export a runner-owned 0700 directory. In the guest this
# becomes /, which must remain traversable after unshare(CLONE_NEWUSER).
pack_initrd() (
    cd "$root"
    chmod 0755 .
    find . -print0 | cpio --null -o -H newc --owner=0:0 --quiet
) > "$tmp/initrd"
boot_guest() {
    log=$1 expected=$2 args=$3
    echo "Booting $arch with -cpu $model for $expected"
    rc=0
    qemu -m "$ram" -nographic -monitor none -kernel "$image" -initrd "$tmp/initrd" \
        -append "console=$console panic=1 oops=panic quiet $args" > "$log" 2>&1 || rc=$?
    cat "$log"
    test "$rc" -eq 0
    grep -Fq "$expected" "$log"
    if grep -Eq 'KVMNET-FAIL|Kernel panic|BUG:|Out of memory:|Oops:' "$log"; then exit 1; fi
}
pack_initrd
for model in $models; do
    log=$6
    if [ "$model" = qemu64 ]; then log=${6%.log}-qemu64.log; fi
    boot_guest "$log" "KVMNET-OK $abi $cc" ""
done
if [ "$format" != apk ]; then
    stage_modules amdgpu amdgpu
    pack_initrd
    model=max
    boot_guest "${6%.log}-amdgpu.log" "KVMNET-KFD $abi" "module.sig_enforce=1"
fi
