#!/bin/sh
# Exercise the exact image in software emulation, even on runners without KVM.
set -eu
arch=$2
# Choose the machine and console for each architecture. Test x86 twice so a broad CPU model cannot
# hide a dependency on AES or AVX.
# https://www.qemu.org/docs/master/system/invocation.html#hxtool-0
# https://www.qemu.org/docs/master/system/arm/virt.html#supported-devices
fallback=qemu64,aes=off,avx=off,avx2=off
case "$arch" in
    x86_64) machine=q35 console=ttyS0 models='max qemu64' ;;
    aarch64) machine=virt console=ttyAMA0 models=max ;;
    *) exit 2 ;;
esac

# Export the small build stage to a disposable directory and give virtio a scratch disk. No guest
# write reaches a host block device.
# https://docs.docker.com/build/exporters/local-tar/#description
# https://man7.org/linux/man-pages/man1/mktemp.1.html#DESCRIPTION
# Keep relative TMPDIR paths local when entering the exported tree.
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Builtins
unset CDPATH
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
root=$tmp/initramfs
# Keep the Docker context limited to guest sources. COPY resolves paths from this directory.
# https://docs.docker.com/build/concepts/context/#local-context
# The caller may have a separate staging directory. Derive the context from this
# script without changing the location of the image, initramfs or output logs.
# https://manpages.debian.org/trixie/coreutils/dirname.1.en.html#DESCRIPTION
guest=$(dirname -- "$0")
docker build -f "$guest/initramfs.Dockerfile" --output "$root" "$guest"
truncate -s 16M "$tmp/disk"

# Use TCG and a synthetic network device. Direct kernel boot needs neither a host accelerator nor
# a network boot ROM.
# https://www.qemu.org/docs/master/system/invocation.html#hxtool-0
# https://www.qemu.org/docs/master/system/invocation.html#hxtool-5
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

# Probe the same machine and guest utilities before an expensive build. Stop on an unsupported
# model or missing executable.
# https://www.qemu.org/docs/master/system/invocation.html#hxtool-9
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
# Resolve insmod paths in dependency order from the staged tree using its ABI and empty
# configuration. Keep guest module lists separate for each boot check.
# https://manpages.debian.org/trixie/kmod/modprobe.8.en.html#OPTIONS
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
# Build a root-owned newc archive. Make the top-level directory searchable even when the
# exporter's permissions were private.
# https://docs.kernel.org/driver-api/early-userspace/buffer-format.html#initramfs-buffer-format
# https://docs.kernel.org/filesystems/ramfs-rootfs-initramfs.html#what-is-initramfs
# BuildKit can export a runner-owned 0700 directory. In the guest this
# becomes /, which must remain traversable after unshare(CLONE_NEWUSER).
pack_initrd() (
    cd "$root"
    chmod 0755 .
    # Finish the listing outside the archive tree first. cpio may successfully
    # consume a truncated stream after find fails, even with set -e.
    # https://manpages.debian.org/bookworm/dash/dash.1.en.html#Pipelines
    # https://man7.org/linux/man-pages/man1/find.1.html#EXIT_STATUS
    find . -print0 > ../entries
    cpio --null -o -H newc --owner=0:0 --quiet < ../entries
) > "$tmp/initrd"
# Require both successful QEMU termination and a positive marker from the serial console. A guest
# fault invalidates a partial log.
# https://www.qemu.org/docs/master/system/linuxboot.html#direct-linux-boot
# https://docs.kernel.org/admin-guide/serial-console.html#linux-serial-console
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
# Keep independent logs for both CPU models. The signer checks their CPU flags and memory evidence
# separately.
# https://www.qemu.org/docs/master/system/invocation.html#hxtool-0
pack_initrd
for model in $models; do
    log=$6
    if [ "$model" = qemu64 ]; then log=${6%.log}-qemu64.log; fi
    boot_guest "$log" "KVMNET-OK $abi $cc" ""
done
# Only the regular profiles ship AMD compute modules. Load them under signature enforcement on a
# fresh boot to isolate their memory cost.
# https://docs.kernel.org/admin-guide/module-signing.html#non-valid-signatures-and-unsigned-modules
# https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdkfd/Kconfig#L6-L13
if [ "$format" != apk ]; then
    stage_modules amdgpu amdgpu
    pack_initrd
    model=max
    boot_guest "${6%.log}-amdgpu.log" "KVMNET-KFD $abi" "module.sig_enforce=1"
fi
