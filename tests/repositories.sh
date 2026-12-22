#!/bin/sh
# Resolve real signed metadata and verify binaries without touching host /boot.
set -eu
site=$(cd site && pwd)
abi=$(python3 -c 'import json; print(json.load(open("site/manifest.json"))["abi"])')
driver=$(python3 -c 'import json; print(next(b["nvidia"]["version"] for b in json.load(open("site/manifest.json"))["builds"] if b["format"] == "deb"))')
for image in debian:13 ubuntu:24.04; do
    docker run --rm --network=none -v "$site:/srv:ro" -e ABI="$abi" -e DRIVER="$driver" "$image" sh -ec '
        rm -f /etc/apt/sources.list.d/*.sources
        echo "deb [signed-by=/srv/keys/archive.asc] file:/srv/apt stable main" > /etc/apt/sources.list
        dpkg --add-architecture arm64
        apt-get -o APT::Update::Error-Mode=any update
        cd /tmp
        for arch in amd64 arm64; do
            apt-get download "linux-luft-cloud-bbrv3:$arch" "linux-image-$ABI:$arch"
            apt-get download "linux-luft-cloud-bbrv3-nvidia-$DRIVER:$arch" "linux-nvidia-$ABI:$arch"
            apt-get download "linux-luft-cloud-bbrv3-amdgpu:$arch" "linux-amdgpu-$ABI:$arch" "linux-drm-$ABI:$arch"
            for gpu in amdgpu nvidia; do
                dpkg-deb -f linux-"$gpu"-"$ABI"_*_"$arch".deb Depends | grep -F "linux-drm-$ABI"
            done
            dpkg-deb -f linux-luft-cloud-bbrv3_*_"$arch".deb Depends | grep -F "linux-image-$ABI"
            dpkg-deb -f linux-luft-cloud-bbrv3-nvidia-*_"$arch".deb Depends | grep -F "linux-nvidia-$ABI"
            dpkg-deb -f linux-luft-cloud-bbrv3-amdgpu_*_"$arch".deb Depends | grep -F "linux-amdgpu-$ABI"
        done
    '
done
for image in fedora:44 rockylinux/rockylinux:9 rockylinux/rockylinux:10; do
    docker run --rm --network=none -v "$site:/srv:ro" -e ABI="$abi" -e DRIVER="$driver" "$image" sh -ec '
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
                list --available linux-luft-cloud-bbrv3 "linux-luft-cloud-bbrv3-nvidia-$DRIVER" linux-luft-cloud-bbrv3-amdgpu
            rpm -qpR /srv/rpm/"$arch"/linux-luft-cloud-bbrv3-amdgpu-*.rpm | grep -F "kvmnet-amdgpu-$ABI ="
            for gpu in amdgpu nvidia; do
                rpm -qpR /srv/rpm/"$arch"/kvmnet-"$gpu"-*.rpm | grep -F "kvmnet-drm-$ABI ="
            done
            rpm -qpR /srv/rpm/"$arch"/linux-luft-cloud-bbrv3-nvidia-*.rpm | grep -F "kvmnet-nvidia-$ABI ="
            rpmkeys --define "_pkgverify_level all" --checksig /srv/rpm/"$arch"/*.rpm
        done
    '
done
sh tests/apk-repository.sh "$abi-kvmnet"
