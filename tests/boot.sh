#!/bin/sh
# Exercise the exact image in software emulation, even on runners without KVM.
set -eu
arch=$2
case "$arch" in
    x86_64) machine=q35 console=ttyS0 models='max qemu64' ;;
    aarch64) machine=virt console=ttyAMA0 models=max ;;
    *) exit 2 ;;
esac

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
root=$tmp/initramfs
mkdir -p "$root/bin" "$root/dev" "$root/proc" "$root/sys" "$root/tmp" "$root/etc"
cp /etc/protocols "$root/etc/"
cp /bin/busybox "$root/bin/"
for applet in sh mount ln uname ip cat grep poweroff sleep; do
    ln -s busybox "$root/bin/$applet"
done
for prog in nft tc insmod; do
    path=$(command -v "$prog")
    cp -L "$path" "$root/bin/$prog"
    ldd "$path" > "$tmp/ldd"
    awk '/=> \// {print $3} /^[ \t]*\// {print $1}' "$tmp/ldd" > "$tmp/libs"
    while read -r lib; do
        mkdir -p "$root$(dirname "$lib")"
        cp -L "$lib" "$root$lib"
    done < "$tmp/libs"
done
cp tests/init.sh "$root/init"
chmod 755 "$root/init"
truncate -s 16M "$tmp/disk"

# Direct kernel boot needs a PCI NIC but no PXE option ROM. Keep the same
# machine and devices for the quick host check and the real boot.
qemu() {
    cores=2 cpu=$model
    if [ "$model" = qemu64 ]; then
        cores=1
        cpu=qemu64,aes=off,avx=off,avx2=off
    fi
    timeout 240 "qemu-system-$arch" -machine "$machine" -accel tcg -cpu "$cpu" \
        -smp "$cores" -no-reboot -drive "file=$tmp/disk,if=virtio,format=raw" \
        -netdev user,id=net0,restrict=on -device virtio-net-pci,netdev=net0,romfile= \
        "$@"
}

if [ "$1" = --preflight ]; then
    # Check the actual loader and libraries under BusyBox ash, without booting.
    sudo chroot "$root" /init --check-tools
    for model in $models; do
        printf 'quit\n' | qemu -S -display none -serial none -monitor stdio
    done
    exit 0
fi

image=$1 ram=$3 abi=$4 cc=$5 modules=$7
# Exercise installed modules after stripping and Kbuild signing, in dependency order.
for driver in sch_pie sch_fq_pie; do
    cp "$modules/kernel/net/sched/$driver.ko" "$root/"
done
cc -std=c11 -Os -Wall -Wextra -Werror -static -s -o "$root/bin/test-tcp" tests/tcp.c
printf '%s\n' "$abi" > "$root/abi"
printf '%s\n' "$cc" > "$root/cc"
(cd "$root" && find . -print0 | cpio --null -o -H newc --quiet) > "$tmp/initrd"
for model in $models; do
    log=$6
    if [ "$model" = qemu64 ]; then log=${6%.log}-qemu64.log; fi
    echo "Booting $arch with -cpu $model"
    rc=0
    qemu -m "$ram" -nographic -monitor none -kernel "$image" -initrd "$tmp/initrd" \
        -append "console=$console panic=1 oops=panic quiet" > "$log" 2>&1 || rc=$?
    cat "$log"
    test "$rc" -eq 0
    grep -Fq "KVMNET-OK $abi $cc" "$log"
    if grep -Eq 'KVMNET-FAIL|Kernel panic|BUG:|Out of memory:|Oops:' "$log"; then exit 1; fi
done
