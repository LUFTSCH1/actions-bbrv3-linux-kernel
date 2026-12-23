#!/bin/sh
# Check signed v3 indexes and boot files without installing the kernel.
set -eu
abi=${1:?expected Alpine kernel release}
site=$(cd site && pwd)
for image in alpine:3.23 alpine:3.24; do
    docker run --rm --network=none -e ABI="$abi" \
        -v "$site/LICENSE:/project-license:ro" \
        -v "$site/apk:/repo:ro" -v "$site/keys/kvmnet.ec.pub:/public/kvmnet.ec.pub:ro" \
        "$image" sh -ec '
        echo "v3 /repo" > /tmp/repositories
        mkdir /empty
        for arch in x86_64 aarch64; do
            mkdir "/tmp/$arch"
            cd "/tmp/$arch"
            apk --arch "$arch" --keys-dir /public --repositories-file /tmp/repositories \
                --force-refresh update
            apk --arch "$arch" --keys-dir /public --repositories-file /tmp/repositories \
                --no-cache-packages fetch linux-luft-cloud-bbrv3
            cmp ./*.apk /repo/"$arch"/*.apk
            apk verify --keys-dir /public ./*.apk
            apk adbdump --keys-dir /public ./*.apk > manifest
            grep -Eq "^[[:space:]]+origin: linux-luft-cloud-bbrv3$" manifest
            grep -Eq "^[[:space:]]+license: GPL-2[.]0-only AND MIT$" manifest
            grep -Eq "^[[:space:]]+- mkinitfs$" manifest
            if grep -q "^scripts:" manifest; then
                echo "Expected the native mkinitfs trigger to own initramfs" >&2
                exit 1
            fi
            if apk verify --keys-dir /empty ./*.apk >/dev/null 2>&1; then
                echo "APK verified without the repository key for $arch" >&2
                exit 1
            fi

            # update-extlinux reads the flavour from the kernel.release directory.
            mkdir root
            apk extract --keys-dir /public --destination root ./*.apk
            test -s root/boot/vmlinuz-kvmnet
            test -x root/lib/apk/commit_hooks.d/kvmnet
            notices=root/usr/share/licenses/linux-luft-cloud-bbrv3
            cmp /project-license "$notices/MIT"
            for file in copyright GPL-2.0 Linux-syscall-note; do test -s "$notices/$file"; done
            printf "%s\n" "$ABI" > expected
            cmp expected root/usr/lib/kvmnet/abi
            cmp expected root/usr/share/kernel/kvmnet/kernel.release
            printf "%s\n" "-kvmnet" > suffix
            cmp suffix "root/lib/modules/$ABI/kernel-suffix"
        done
    '
done
