#!/bin/sh
# Resolve real signed metadata and verify binaries without touching host /boot.
set -eu
# Read release identities from the signed output. Give each client a read-only local repository
# with external networking disabled.
# https://docs.docker.com/reference/cli/docker/container/run/#network
# https://docs.python.org/3.11/library/json.html#json.load
site=$(cd site && pwd)
abi=$(python3 -c 'import json; print(json.load(open("site/manifest.json"))["abi"])')
driver=$(python3 -c 'import json; print(next(b["nvidia"]["version"] for b in json.load(open("site/manifest.json"))["builds"] if b["format"] == "deb"))')
# Keep lookup separate from the loop. An assignment propagates the selector exit status to
# set -e. Each loop splits only the fixed names and numeric branches emitted by clients.py.
# Refresh the tags even on a warm daemon and log the installed clients for reproducibility.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_09_01_03
# https://docs.docker.com/reference/cli/docker/container/run/#pull
# https://man7.org/linux/man-pages/man5/os-release.5.html#NOTES
deb_images=$(python3 tests/clients.py deb)
rpm_images=$(python3 tests/clients.py rpm)
# Use the shipped key as the sole trust anchor for this source on both Debian suites and Ubuntu.
# https://manpages.debian.org/trixie/apt/sources.list.5.en.html#THE_DEB_AND_DEB-SRC_TYPES:_OPTIONS
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
for image in $deb_images; do
    docker run --rm --pull=always --network=none -v "$site:/srv:ro" \
        -e ABI="$abi" -e DRIVER="$driver" "$image" sh -ec '
        # APT reads both the main file and .list/.sources snippets. Drop all three forms only
        # in this disposable client so an older image cannot try its distribution mirrors.
        # https://manpages.debian.org/bookworm/apt/sources.list.5.en.html#SOURCES.LIST.D
        # https://manpages.debian.org/bookworm/dpkg/dpkg-query.1.en.html#COMMANDS
        grep -E "^(ID|VERSION_ID)=" /etc/os-release
        dpkg-query -W apt dpkg
        rm -f /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources
        # Exercise the deb822 source used by the installer. Enable both architectures in this
        # isolated multiarch client so a missing secondary index cannot pass unnoticed.
        # https://manpages.debian.org/trixie/apt/sources.list.5.en.html#DEB822-STYLE_FORMAT
        cat > /etc/apt/sources.list.d/kvmnet.sources <<EOF
Types: deb
URIs: file:/srv/apt
Suites: stable
Components: main
Architectures: amd64 arm64
Signed-By: /srv/keys/archive.asc
EOF
        dpkg --add-architecture arm64
        apt-get -o APT::Update::Error-Mode=any update
        cd /tmp
        # Download each architecture explicitly and inspect the exact ABI dependencies without
        # installing foreign packages.
        # https://manpages.debian.org/trixie/apt/apt-get.8.en.html#DESCRIPTION
        # https://www.debian.org/doc/debian-policy/ch-relationships.html#binary-dependencies-depends-recommends-suggests-enhances-pre-depends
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
# Require independent RPM and repository verification on Fedora and both Rocky generations.
# https://dnf.readthedocs.io/en/latest/conf_ref.html#gpgcheck-label
# https://dnf.readthedocs.io/en/latest/conf_ref.html#repo-gpgcheck-label
# Apply the actual installer allowlist. A signed RPM hidden by includepkgs is unavailable
# to the dependency solver. Pass the literal value as data, never execute the installer here.
# https://dnf.readthedocs.io/en/latest/conf_ref.html#include-label
filter=$(sed -n 's/^includepkgs=//p' "$site/install.sh")
test -n "$filter"
for image in $rpm_images; do
    docker run --rm --pull=always --network=none -v "$site:/srv:ro" \
        -e ABI="$abi" -e DRIVER="$driver" -e FILTER="$filter" "$image" sh -ec '
        # Exercise the same dnf command as install.sh. Fedora supplies it via DNF5 while Rocky
        # may ship an older implementation, so record the actual provider and RPM version.
        # https://fedoraproject.org/wiki/Changes/SwitchToDnf5#Detailed_Description
        # https://dnf5.readthedocs.io/en/latest/dnf5.8.html#version-option-ref-label
        # https://dnf.readthedocs.io/en/latest/command_ref.html#options
        grep -E "^(ID|VERSION_ID)=" /etc/os-release
        dnf --version
        rpm --version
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
includepkgs=$FILTER
enabled=1
EOF
            # Force the client architecture for metadata resolution. Verify dependency headers and
            # signatures of every archive in that architecture.
            # https://dnf.readthedocs.io/en/latest/command_ref.html#options
            # https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
            # https://rpm.org/docs/6.1.x/man/rpmkeys.8#OPTIONS
            # Query names without table truncation. Surround names with delimiters so a driver
            # tracker cannot be mistaken for the kernel tracker on either DNF generation.
            # https://dnf.readthedocs.io/en/latest/command_ref.html#repoquery-command
            # https://dnf5.readthedocs.io/en/latest/commands/repoquery.8.html#formatting-options
            dnf --setopt=reposdir=/tmp/repos --forcearch="$arch" -y --refresh \
                repoquery --available --queryformat="=%{name}=" > /tmp/available
            for name in linux-luft-cloud-bbrv3 "linux-luft-cloud-bbrv3-nvidia-$DRIVER" \
                linux-luft-cloud-bbrv3-amdgpu "kvmnet-image-$ABI" "kvmnet-nvidia-$ABI" \
                "kvmnet-amdgpu-$ABI" "kvmnet-drm-$ABI"; do
                grep -F "=$name=" /tmp/available
            done
            rpm -qpR /srv/rpm/"$arch"/linux-luft-cloud-bbrv3-amdgpu-*.rpm | grep -F "kvmnet-amdgpu-$ABI ="
            for gpu in amdgpu nvidia; do
                rpm -qpR /srv/rpm/"$arch"/kvmnet-"$gpu"-*.rpm | grep -F "kvmnet-drm-$ABI ="
            done
            rpm -qpR /srv/rpm/"$arch"/linux-luft-cloud-bbrv3-nvidia-*.rpm | grep -F "kvmnet-nvidia-$ABI ="
            rpmkeys --define "_pkgverify_level all" --checksig /srv/rpm/"$arch"/*.rpm
        done
    '
done
# The Alpine kernel release has an extra flavour suffix. Pass the complete release to the
# native-client checks.
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-repositories.5.scd#L82-L89
sh tests/apk-repository.sh "$abi-kvmnet"
