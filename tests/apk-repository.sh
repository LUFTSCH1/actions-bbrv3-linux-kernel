#!/bin/sh
# Read the signed v3 indexes from a fresh client with no signing key or network.
set -eu
site=$(cd site && pwd)
for image in alpine:3.23 alpine:3.24; do
    docker run --rm --network=none \
        -v "$site/apk:/repo:ro" -v "$site/keys/kvmnet.ec.pub:/public/kvmnet.ec.pub:ro" \
        "$image" sh -ec '
        echo "v3 /repo" > /tmp/repositories
        mkdir /empty
        for arch in x86_64 aarch64; do
            mkdir "/tmp/$arch"
            cd "/tmp/$arch"
            apk --arch "$arch" --keys-dir /public --repositories-file /tmp/repositories \
                --no-cache fetch linux-luft-cloud-bbrv3
            cmp ./*.apk /repo/"$arch"/*.apk
            apk verify --keys-dir /public ./*.apk
            if apk verify --keys-dir /empty ./*.apk >/dev/null 2>&1; then
                echo "APK verified without the repository key for $arch" >&2
                exit 1
            fi
        done
    '
done
