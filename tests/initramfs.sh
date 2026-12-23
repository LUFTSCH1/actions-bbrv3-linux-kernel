#!/bin/sh
# Assemble a minimal guest from the native Debian build stage.
set -eu
# Build the directories PID 1 needs before mounts exist and supply a small, explicit BusyBox
# applet set.
# https://docs.kernel.org/filesystems/ramfs-rootfs-initramfs.html#what-is-initramfs
# https://busybox.net/downloads/BusyBox.html#mount
root=$1
mkdir -p "$root/bin" "$root/dev" "$root/proc" "$root/sys" "$root/tmp" "$root/etc" "$root/run" "$root/var/run"
cp /etc/protocols "$root/etc/"
cp /bin/busybox "$root/bin/"
for applet in sh mount ln uname cat grep poweroff sleep; do
    ln -s busybox "$root/bin/$applet"
done
# Resolve only trusted distribution binaries from the build stage. Copy absolute loader paths as
# well as shared objects named after the arrow.
# https://man7.org/linux/man-pages/man1/ldd.1.html#DESCRIPTION
for prog in nft tc ip insmod runc; do
    path=$(command -v "$prog")
    cp -L "$path" "$root/bin/$prog"
    ldd "$path" > ldd.out
    awk '/=> \// {print $3} /^[ \t]*\// {print $1}' ldd.out > libs
    while read -r lib; do
        cp -L --parents "$lib" "$root"
    done < libs
done
# Install the strict JSON bundle configuration as data and make the init entry point executable.
# https://github.com/opencontainers/runtime-spec/blob/v1.2.1/config.md#L27-L45
# https://github.com/opencontainers/runtime-spec/blob/v1.2.1/config.md#L237-L255
# https://docs.kernel.org/filesystems/ramfs-rootfs-initramfs.html#what-is-initramfs
install -m 644 oci.json "$root/oci.json"
install -m 755 init.sh "$root/init"
# Compile the guest probe with kTLS enabled and link it statically to avoid runtime dependencies
# on the build stage.
# https://docs.kernel.org/networking/tls.html#creating-a-tls-connection
cc -std=c11 -DTEST_KTLS -Os -Wall -Wextra -Werror -static -s -o "$root/bin/test-tcp" tcp.c
