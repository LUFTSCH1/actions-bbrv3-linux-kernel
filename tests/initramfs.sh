#!/bin/sh
# Assemble a minimal guest from the native Debian build stage.
set -eu
root=$1
mkdir -p "$root/bin" "$root/dev" "$root/proc" "$root/sys" "$root/tmp" "$root/etc" "$root/run" "$root/var/run"
cp /etc/protocols "$root/etc/"
cp /bin/busybox "$root/bin/"
for applet in sh mount ln uname cat grep poweroff sleep; do
    ln -s busybox "$root/bin/$applet"
done
for prog in nft tc ip insmod runc; do
    path=$(command -v "$prog")
    cp -L "$path" "$root/bin/$prog"
    ldd "$path" > ldd.out
    awk '/=> \// {print $3} /^[ \t]*\// {print $1}' ldd.out > libs
    while read -r lib; do
        cp -L --parents "$lib" "$root"
    done < libs
done
install -m 644 oci.json "$root/oci.json"
install -m 755 init.sh "$root/init"
cc -std=c11 -DTEST_KTLS -Os -Wall -Wextra -Werror -static -s -o "$root/bin/test-tcp" tcp.c
