#!/bin/sh
# Check signed v3 indexes and boot files without installing the kernel.
set -eu
abi=${1:?expected Alpine kernel release}
# An explicit relative path keeps CDPATH from changing the read-only bind mount.
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Builtins
site=$(cd ./site && pwd)
# Resolve clients next to this script, even when the native packaging test runs in a temporary
# repository. A separate assignment propagates lookup failures before entering the loop.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/dirname.html
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_09_01_03
images=$(python3 "$(dirname "$0")/clients.py" apk)
# Pull each current branch before testing against the same read-only v3 repository without
# network fallback. Mount only its APK public key and record the actual client version.
# https://docs.docker.com/reference/cli/docker/container/run/#pull
# https://man7.org/linux/man-pages/man5/os-release.5.html#NOTES
# https://docs.docker.com/reference/cli/docker/container/run/#network
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-repositories.5.scd#L82-L89
for image in $images; do
    docker run --rm --pull=always --network=none -e ABI="$abi" \
        -v "$site/LICENSE:/project-license:ro" \
        -v "$site/apk:/repo:ro" -v "$site/keys/kvmnet.ec.pub:/public/kvmnet.ec.pub:ro" \
        "$image" sh -ec '
        grep -E "^(ID|VERSION_ID)=" /etc/os-release
        apk --version
        echo "v3 /repo" > /tmp/repositories
        echo "v3 @kvmnet /repo" > /tmp/tagged
        mkdir /empty
        # Refresh each architecture explicitly and compare the downloaded bytes to the staged
        # artifact.
        # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk.8.scd#L189-L203
        # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk.8.scd#L252-L257
        for arch in x86_64 aarch64; do
            mkdir "/tmp/$arch"
            cd "/tmp/$arch"
            # The installed world dependency uses @kvmnet. Check its visible policy separately
            # from the untagged fetch used below for byte-for-byte package verification.
            # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/app_policy.c#L44-L57
            apk --arch "$arch" --keys-dir /public --repositories-file /tmp/tagged \
                policy luft-linux-bbrv3-server > policy
            grep -F "@kvmnet /repo" policy
            apk --arch "$arch" --keys-dir /public --repositories-file /tmp/repositories \
                --force-refresh update
            apk --arch "$arch" --keys-dir /public --repositories-file /tmp/repositories \
                --no-cache-packages fetch luft-linux-bbrv3-server
            cmp ./*.apk /repo/"$arch"/*.apk
            # Only final removal has a private script. Verify the exact set of script keys
            # so a second initramfs builder cannot slip into install or upgrade.
            # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkpkg.8.scd#L39-L42
            # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-verify.8.scd#L9-L21
            # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L12-L46
            apk verify --keys-dir /public ./*.apk
            apk adbdump --keys-dir /public ./*.apk > manifest
            grep -Eq "^[[:space:]]+origin: luft-linux-bbrv3-server$" manifest
            grep -Eq "^[[:space:]]+license: GPL-2[.]0-only AND MIT$" manifest
            grep -Eq "^[[:space:]]+- mkinitfs$" manifest
            scripts=$(sed -n "/^scripts:/,/^[^ ]/s/^  \\([a-z-]*\\):.*/\\1/p" manifest)
            test "$scripts" = post-deinstall
            # A second verify with an empty trust directory must fail to prove that the positive
            # test exercised authentication.
            # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk.8.scd#L200-L203
            if apk verify --keys-dir /empty ./*.apk >/dev/null 2>&1; then
                echo "APK verified without the repository key for $arch" >&2
                exit 1
            fi

            # update-extlinux reads the flavour from the kernel.release directory.
            # Inspect the extracted payload without a transaction. Check notices and the two
            # metadata paths used by mkinitfs and update-extlinux.
            # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-extract.8.scd#L8-L24
            # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L12-L42
            # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L182-L205
            mkdir root
            apk extract --keys-dir /public --destination root ./*.apk
            test -s root/boot/vmlinuz-kvmnet
            test -x root/lib/apk/commit_hooks.d/kvmnet
            notices=root/usr/share/licenses/luft-linux-bbrv3-server
            cmp /project-license "$notices/MIT"
            for file in copyright GPL-2.0 Linux-syscall-note; do test -s "$notices/$file"; done
            printf "%s\n" "$ABI" > expected
            test ! -e root/usr/lib/kvmnet/abi
            test ! -e root/etc
            cmp expected root/usr/share/kernel/kvmnet/kernel.release
            printf "%s\n" "-kvmnet" > suffix
            cmp suffix "root/lib/modules/$ABI/kernel-suffix"
        done
    '
done
