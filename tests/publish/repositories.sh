#!/bin/sh
# Resolve real signed metadata and verify binaries without touching host /boot.
set -eu
# Read release identities from the signed output. Give each client a read-only local repository
# with external networking disabled.
# https://docs.docker.com/reference/cli/docker/container/run/#network
# https://docs.python.org/3.11/library/json.html#json.load
# An explicit relative path keeps CDPATH from changing the read-only bind mount.
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Builtins
site=$(cd ./site && pwd)
abi=$(python3 -c 'import json; print(json.load(open("site/manifest.json"))["abi"])')
# DEB and RPM share the planned version and numeric revision. Check the whole pair on
# every edge between our packages, even for a rebuild of the same Linux version.
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#version
# https://rpm.org/docs/6.0.x/manual/dependencies.html#versioning
version=$(python3 -c 'import json; p=json.load(open("site/manifest.json")); print(p["version"], p["serial"], sep="-")')
driver=$(python3 -c 'import json; print(next(b["nvidia"]["version"] for b in json.load(open("site/manifest.json"))["builds"] if b["format"] == "deb"))')
# Keep lookup separate from the loop. An assignment propagates the selector exit status to
# set -e. Each loop splits only the fixed names and numeric branches emitted by clients.py.
# Refresh the tags even on a warm daemon and log the installed clients for reproducibility.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_09_01_03
# https://docs.docker.com/reference/cli/docker/container/run/#pull
# https://man7.org/linux/man-pages/man5/os-release.5.html#NOTES
deb_images=$(python3 tests/publish/clients.py deb)
rpm_images=$(python3 tests/publish/clients.py rpm)
# Use the shipped key as the sole trust anchor for this source on both Debian suites and Ubuntu.
# https://manpages.debian.org/trixie/apt/sources.list.5.en.html#THE_DEB_AND_DEB-SRC_TYPES:_OPTIONS
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
for image in $deb_images; do
    docker run --rm --pull=always --network=none -v "$site:/srv:ro" \
        -e ABI="$abi" -e VERSION="$version" -e DRIVER="$driver" "$image" sh -ec '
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
        # Our binary control fields use comma-separated, unconditional dependencies. Match
        # one whole relation so alternatives, wider ranges and other revisions fail.
        # https://www.debian.org/doc/debian-policy/ch-relationships.html#syntax-of-relationship-fields
        # https://manpages.debian.org/trixie/dpkg/dpkg-deb.1.en.html#COMMANDS
        # Check each producer before filtering. A query can print a matching line and
        # still fail. These clients include shells without pipefail.
        # https://manpages.debian.org/bookworm/dash/dash.1.en.html#Pipelines
        deb_requires() {
            dpkg-deb -f "${1}_${VERSION}_${arch}.deb" Depends > depends
            tr "," "\n" < depends > relations
            sed "s/^ *//" relations > requirements
            grep -Fx "$2 (= $VERSION)" requirements
        }
        # Request the planned version explicitly on both architectures. The tracker and the
        # optional modules must all resolve to one kernel, with DRM shared by both drivers.
        # https://manpages.debian.org/trixie/apt/apt-get.8.en.html#DESCRIPTION
        for arch in amd64 arm64; do
            tracker=luft-linux-bbrv3-server
            apt-get download "$tracker:$arch=$VERSION" "linux-image-$ABI:$arch=$VERSION" \
                "linux-drm-$ABI:$arch=$VERSION" "$tracker-amdgpu:$arch=$VERSION" \
                "$tracker-nvidia-$DRIVER:$arch=$VERSION" "linux-amdgpu-$ABI:$arch=$VERSION" \
                "linux-nvidia-$ABI:$arch=$VERSION"
            deb_requires "$tracker" "linux-image-$ABI"
            deb_requires "linux-drm-$ABI" "linux-image-$ABI"
            for gpu in amdgpu nvidia; do
                addon=$tracker-$gpu
                if [ "$gpu" = nvidia ]; then addon=$addon-$DRIVER; fi
                deb_requires "$addon" "$tracker"
                deb_requires "$addon" "linux-$gpu-$ABI"
                deb_requires "linux-$gpu-$ABI" "linux-image-$ABI"
                deb_requires "linux-$gpu-$ABI" "linux-drm-$ABI"
            done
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
        -e ABI="$abi" -e VERSION="$version" -e DRIVER="$driver" -e FILTER="$filter" "$image" sh -ec '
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
        # Query the actual archive header, one requirement per line. Check the exact EVR,
        # including the revision, on every internal Requires relation.
        # https://rpm.org/docs/6.0.x/manual/dependencies.html#versioning
        # https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
        # Preserve a failed header query even if its partial output matches.
        # https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_09_01_03
        rpm_requires() {
            requires=$(rpm -qpR "/srv/rpm/$arch/$1-$VERSION.$arch.rpm")
            printf "%s\n" "$requires" | grep -Fx "$2 = $VERSION"
        }
        for arch in x86_64 aarch64; do
            cat > /tmp/repos/kvmnet.repo <<EOF
[kvmnet-$arch]
name=linux-kernel-bbrv3-server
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
            # Fail this refresh on an unavailable project source, even when
            # the client distribution enables skipping in its global config.
            # https://dnf.readthedocs.io/en/latest/conf_ref.html#skip-if-unavailable-label
            # https://dnf5.readthedocs.io/en/latest/dnf5.conf.5.html#skip-if-unavailable-options-label
            dnf --setopt=reposdir=/tmp/repos --forcearch="$arch" -y --refresh \
                --setopt="kvmnet-$arch.skip_if_unavailable=false" \
                repoquery --available --queryformat="=%{name}-%{version}-%{release}.%{arch}=" > /tmp/available
            for name in luft-linux-bbrv3-server "luft-linux-bbrv3-server-nvidia-$DRIVER" \
                luft-linux-bbrv3-server-amdgpu "kvmnet-image-$ABI" "kvmnet-nvidia-$ABI" \
                "kvmnet-amdgpu-$ABI" "kvmnet-drm-$ABI"; do
                grep -F "=$name-$VERSION.$arch=" /tmp/available
            done
            tracker=luft-linux-bbrv3-server
            rpm_requires "$tracker" "kvmnet-image-$ABI"
            rpm_requires "kvmnet-drm-$ABI" "kvmnet-image-$ABI"
            for gpu in amdgpu nvidia; do
                addon=$tracker-$gpu
                if [ "$gpu" = nvidia ]; then addon=$addon-$DRIVER; fi
                rpm_requires "$addon" "$tracker"
                rpm_requires "$addon" "kvmnet-$gpu-$ABI"
                rpm_requires "kvmnet-$gpu-$ABI" "kvmnet-image-$ABI"
                rpm_requires "kvmnet-$gpu-$ABI" "kvmnet-drm-$ABI"
            done
            rpmkeys --define "_pkgverify_level all" --checksig /srv/rpm/"$arch"/*.rpm
        done
    '
done
# The Alpine kernel release has an extra flavour suffix. Pass the complete release to the
# native-client checks.
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-repositories.5.scd#L82-L89
sh tests/publish/apk-repository.sh "$abi-kvmnet"
