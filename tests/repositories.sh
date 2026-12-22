#!/bin/sh
# Resolve real signed metadata and verify binaries without touching host /boot.
set -eu
site=$(cd site && pwd)
abi=$(python3 -c 'import json; print(json.load(open("site/manifest.json"))["abi"])')
for image in debian:13 ubuntu:24.04; do
    docker run --rm --network=none -v "$site:/srv:ro" -e ABI="$abi" "$image" sh -ec '
        rm -f /etc/apt/sources.list.d/*.sources
        echo "deb [signed-by=/srv/keys/archive.asc] file:/srv/apt stable main" > /etc/apt/sources.list
        dpkg --add-architecture arm64
        apt-get -o APT::Update::Error-Mode=any update
        cd /tmp
        for arch in amd64 arm64; do
            apt-get download "linux-luft-cloud-bbrv3:$arch" "linux-image-$ABI:$arch"
            dpkg-deb -f linux-luft-cloud-bbrv3_*_"$arch".deb Depends | grep -F "linux-image-$ABI"
        done
    '
done
for image in fedora:44 rockylinux/rockylinux:9 rockylinux/rockylinux:10; do
    docker run --rm --network=none -v "$site:/srv:ro" "$image" sh -ec '
        rpmkeys --import /srv/keys/archive.asc
        mkdir -p /tmp/repos
        for arch in x86_64 aarch64; do
            cat > /tmp/repos/kvmnet.repo <<EOF
[kvmnet-$arch]
name=actions-bbrv3-linux-kernel
baseurl=file:///srv/rpm/$arch
gpgkey=file:///srv/keys/archive.asc
gpgcheck=1
repo_gpgcheck=1
enabled=1
EOF
            dnf --setopt=reposdir=/tmp/repos --forcearch="$arch" -y --refresh \
                list --available linux-luft-cloud-bbrv3
            rpmkeys --define "_pkgverify_level all" --checksig /srv/rpm/"$arch"/*.rpm
        done
    '
done
sh tests/apk-repository.sh "$abi-kvmnet"
