#!/bin/sh
# MIT License
#
# Copyright (c) 2026 LUFTSCH1
#
# Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
# associated documentation files (the "Software"), to deal in the Software without restriction, including
# without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the
# following conditions:
#
# The above copyright notice and this permission notice shall be included in all copies or substantial
# portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
# LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO
# EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER
# IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE
# USE OR OTHER DEALINGS IN THE SOFTWARE.

# sh setup/install.sh https://luftsch1.github.io/linux-kernel-bbrv3-server PUBLIC_KEY_SHA256
# Require an effective root user before changing package sources. Use C collation for the ASCII
# input checks and fail on unhandled errors.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#set
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/id.html#tag_20_59_04
set -eu
export LC_ALL=C
die() { echo "kvmnet: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die 'Run as root'
[ "$#" -ge 2 ] || die 'Expected URL and public key SHA-256'
base=${1%/}
pin=$2
shift 2
# Keep subscriptions on reinstallation. A new NVIDIA driver branch also needs matching user space,
# so require an explicit separate transition.
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L16-L21
driver=
amdgpu=no
if [ -f /usr/share/kvmnet/amdgpu-abi ]; then amdgpu=yes; fi
if [ -f /usr/share/kvmnet/nvidia-version ]; then
    driver=$(cat /usr/share/kvmnet/nvidia-version)
    [ -n "$driver" ] || die 'Empty NVIDIA version'
fi
for option do
    case "$option" in
        --amdgpu) amdgpu=yes ;;
        --nvidia=?*)
            requested=${option#--nvidia=}
            [ -z "$driver" ] || [ "$driver" = "$requested" ] ||
                die 'Remove the old NVIDIA tracking package before changing driver versions'
            driver=$requested ;;
        *) die 'Expected --amdgpu or --nvidia=VERSION' ;;
    esac
done
# Allow only numeric upstream version components because this value becomes part of an exact
# package name.
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L16-L21
if [ -n "$driver" ]; then
    case "$driver" in *[!0-9.]*) die 'Invalid NVIDIA version' ;; esac
    printf '%s\n' "$driver" | grep -Eq '^[0-9]+\.[0-9]+(\.[0-9]+)?$' || die 'Invalid NVIDIA version'
fi
# This base URL is inserted into three line-oriented repository formats. Restrict it to the
# project's HTTPS path syntax and take a separate public key digest.
# https://curl.se/docs/manpage.html#--proto
# https://manpages.debian.org/trixie/apt/sources.list.5.en.html#THE_DEB_AND_DEB-SRC_TYPES:_GENERAL_FORMAT
# https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
case "$base" in
    https://?*) ;;
    *) die 'Use an HTTPS repository' ;;
esac
case "${base#https://}" in
    *[!a-zA-Z0-9./_-]*|*..*) die 'Invalid repository URL' ;;
esac
[ "${#pin}" -eq 64 ] || die 'Expected a 64-digit SHA-256'
case "$pin" in *[!a-fA-F0-9]*) die 'Invalid SHA-256' ;; esac
# Limit the installer to the machine names used by the two tested release builds.
# https://man7.org/linux/man-pages/man1/uname.1.html#DESCRIPTION
case "$(uname -m)" in x86_64|aarch64) ;; *) die 'Unsupported CPU' ;; esac
# The SecureBoot byte follows four attribute bytes. Only a successful
# read of zero permits an unsigned image to become the default.
# https://uefi.org/specs/UEFI/2.10/03_Boot_Manager.html#globally-defined-variables
# https://docs.kernel.org/filesystems/efivarfs.html#efivarfs-a-u-efi-variable-filesystem
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Simple_Commands
if [ -d /sys/firmware/efi ]; then
    secure=/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c
    byte=$(od -An -t u1 -j4 -N1 "$secure") &&
        printf '%s\n' "$byte" | grep -Eq '^[[:blank:]]*0$' ||
        { echo 'kvmnet: Check that Secure Boot is disabled' >&2; exit 1; }
fi
# Skip shared-kernel guests and hosts requiring external module rebuilds. The project ships
# bootable images without a DKMS build tree.
# https://manpages.debian.org/trixie/dkms/dkms.8.en.html#DESCRIPTION
# https://docs.kernel.org/kbuild/modules.html#how-to-build-external-modules
[ ! -e /.dockerenv ] && [ ! -d /proc/vz ] || die 'Guest does not own the kernel'
# A failed query can produce the same empty output as an empty registry. A standalone
# assignment preserves its exit status. Machines without DKMS need neither probe.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_09_01_03
# https://man7.org/linux/man-pages/man1/find.1p.html#EXIT_STATUS
# https://manpages.debian.org/trixie/dkms/dkms.8.en.html#ACTIONS
if [ -d /var/lib/dkms ]; then
    dkms_files=$(find /var/lib/dkms -name dkms.conf -print) || die 'Cannot inspect DKMS registrations'
    [ -z "$dkms_files" ] || die 'DKMS detected'
fi
if command -v dkms >/dev/null; then
    dkms_modules=$(dkms status) || die 'Cannot inspect DKMS status'
    [ -z "$dkms_modules" ] || die 'DKMS detected'
fi
# Check the live mount table for a separate boot volume before writing boot files and use the
# mounted root type for the support check.
# https://man7.org/linux/man-pages/man5/fstab.5.html#DESCRIPTION
# https://man7.org/linux/man-pages/man5/proc_pid_mounts.5.html#DESCRIPTION
[ -d /boot ] && [ -w /boot ] || die 'Mount /boot first'
# A missing image can mean an unmounted /boot. Check the second fstab field
# before treating the host as an offline tree. Only grep status 1 means no match.
# https://man7.org/linux/man-pages/man5/fstab.5.html#DESCRIPTION
# https://man7.org/linux/man-pages/man5/proc_pid_mounts.5.html#DESCRIPTION
# https://man7.org/linux/man-pages/man1/grep.1.html#EXIT_STATUS
if [ -f /etc/fstab ] && [ -r /proc/mounts ]; then
    if grep -E '^[[:blank:]]*[^#[:space:]]+[[:blank:]]+/boot/*[[:space:]]' /etc/fstab >/dev/null; then
        grep ' /boot ' /proc/mounts >/dev/null || { echo 'kvmnet: Separate /boot is not mounted' >&2; exit 1; }
    else
        [ "$?" -eq 1 ] || exit 1
    fi
fi
rootfs=$(awk '$2=="/" {fs=$3} END {print fs}' /proc/mounts)
# The tracker name also marks our uname release. Alpine adds its mkinitfs flavour at the end.
# https://github.com/torvalds/linux/blob/v7.4/Makefile#L1450-L1457
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L15-L25
tracker=luft-linux-bbrv3-server
running=$(uname -r)
# Select tested distributions by os-release ID. The native RPM implementation also requires grubby
# to report a usable default before installation.
# https://man7.org/linux/man-pages/man5/os-release.5.html#DESCRIPTION
# https://github.com/rhboot/grubby/blob/c01b0d5bb182bde35b464d14996acf354a3ada2e/grubby.8#L175-L184
# shellcheck disable=SC1091
. /etc/os-release
case "$ID" in
    debian|ubuntu)
        family=deb
        [ -s /boot/grub/grub.cfg ] || die 'GRUB 2 required' ;;
    fedora|rocky)
        family=rpm
        command -v grubby >/dev/null || die 'Install grubby first'
        grubby --default-kernel >/dev/null || die 'Working grubby configuration required' ;;
    # Alpine's small image deliberately omits both GPU stacks. Require the v3 index reader and the
    # trigger that builds the fixed-name initramfs.
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-repositories.5.scd#L41-L50
    # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L1-L10
    alpine)
        [ -z "$driver" ] && [ "$amdgpu" = no ] || die 'GPU modules require DEB or RPM'
        family=apk
        apk --version | grep -Eq 'apk-tools 3\.|apk-tools version 3\.' || die 'apk-tools 3 required'
        [ -s /boot/grub/grub.cfg ] || [ -s /etc/update-extlinux.conf ] || die 'GRUB or Extlinux required'
        if [ -f /etc/mkinitfs/mkinitfs.conf ]; then
            disabled=$(set +u; . /etc/mkinitfs/mkinitfs.conf >/dev/null; printf %s "${disable_trigger:-}")
            case "$disabled" in
                yes|YES|true|TRUE|1) die 'Enable the mkinitfs trigger before installing' ;;
            esac
        fi
        case "$running" in
            *-virt|*-lts|*-"$tracker"-*-kvmnet) ;;
            *) die 'Boot linux-virt or linux-lts first' ;;
        esac
        # Verify the original distribution flavour in the installed database and both boot files.
        # The other flavour may coexist on disk.
        # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-info.8.scd#L42-L46
        # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L15-L29
        original=$running
        if [ -s /etc/kvmnet/family ]; then
            original=$(cat /etc/kvmnet/original) || die 'Unknown kernel origin'
        fi
        case "$original" in
            *-virt|*-lts) fallback=${original##*-} ;;
            *) die 'Unknown kernel origin' ;;
        esac
        apk info -e "linux-$fallback" >/dev/null || die "Install linux-$fallback"
        [ -s "/boot/vmlinuz-$fallback" ] || die "Missing image $fallback"
        [ -s "/boot/initramfs-$fallback" ] || die "Missing /boot/initramfs-$fallback" ;;
    *) die "Unsupported distribution $ID" ;;
esac
# Limit automated boot changes to tested root filesystems. Verify distribution ownership of the
# running kernel before treating it as a recovery path.
# https://man7.org/linux/man-pages/man5/proc_pid_mounts.5.html#DESCRIPTION
# https://manpages.debian.org/trixie/dpkg/dpkg-query.1.en.html#OPTIONS
# https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
case "$rootfs:$family" in
    ext[234]:*|xfs:*|btrfs:deb|btrfs:rpm) ;;
    *) die "Unsupported root filesystem $rootfs" ;;
esac
if [ "$family" != apk ]; then
    [ -s "/boot/vmlinuz-$running" ] || die 'No matching local boot image'
    case "$running" in
        *-"$tracker"-*) [ -s /etc/kvmnet/family ] || die 'Unknown kernel origin' ;;
        *)
            if [ "$family" = deb ]; then
                dpkg-query -S "/boot/vmlinuz-$running" | grep -q '^linux-image-' || die 'No distribution fallback'
                [ -s "/boot/initrd.img-$running" ] || die 'Missing fallback initramfs'
            else
                rpm -q "kernel-core-$running" >/dev/null || die 'Expected stock kernel-core'
                [ -s "/boot/initramfs-$running.img" ] || die 'Missing fallback initramfs'
            fi ;;
    esac
fi
# Use 1024-byte units on both mounts. These project thresholds reserve working space for
# unpacking, boot files and optional GPU payloads.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/df.html#tag_20_33_04
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/df.html#tag_20_33_10
free_kib() { df -Pk "$1" | awk 'END {print $4}'; }
if [ "$family" = apk ]; then boot=32768; total=65536; else boot=65536; total=163840; fi
if [ -n "$driver" ]; then total=262144; fi
if [ "$amdgpu" = yes ]; then total=$((total + 98304)); fi
[ "$(free_kib /boot)" -ge "$boot" ] && [ "$(free_kib /)" -ge "$total" ] || die 'Insufficient free space'
# Stage key retrieval in a private temporary directory and clean it up on failure. Package
# managers must be able to read the installed public files.
# https://man7.org/linux/man-pages/man1/mktemp.1.html#DESCRIPTION
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#trap
umask 022
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
key=archive.asc
if [ "$family" = apk ]; then key=kvmnet.ec.pub; fi
# Restrict redirects to HTTPS and retry transient transport failures. Check the downloaded key
# against the operator's pin before making it trusted.
# https://curl.se/docs/manpage.html#--proto
# https://curl.se/docs/manpage.html#--retry
# https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
curl -fsSL --proto '=https' --retry 3 "$base/keys/$key" -o "$tmp/key"
(cd "$tmp" && printf '%s  key\n' "$pin" | sha256sum -c -) || die 'Public key SHA-256 mismatch'
# Record the initial release once. The package hooks use this state to defer first selection to
# the explicit selection at the end of installation.
# https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-idempotency
mkdir -p /etc/kvmnet
if [ ! -s /etc/kvmnet/family ]; then
    printf '%s\n' "$family" > /etc/kvmnet/family
    printf '%s\n' "$running" > /etc/kvmnet/original
fi
[ "$(cat /etc/kvmnet/family)" = "$family" ] || die 'Distribution mismatch'
# Pass each tracker as a separate operand. Only DEB and RPM offer optional GPU trackers.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#set
# https://www.debian.org/doc/debian-policy/ch-controlfields.html#package
# https://rpm.org/docs/latest/manual/spec.html#name
set -- "$tracker"
if [ -n "$driver" ]; then set -- "$@" "$tracker-nvidia-$driver"; fi
if [ "$amdgpu" = yes ]; then set -- "$@" "$tracker-amdgpu"; fi
# Use a deb822 source scoped to the native architecture and to this readable ASCII key under the
# operator-managed keyrings directory.
# https://manpages.debian.org/trixie/apt/sources.list.5.en.html#THE_DEB_AND_DEB-SRC_TYPES:_OPTIONS
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
case "$family" in
    deb)
        mkdir -p /etc/apt/keyrings /etc/apt/sources.list.d
        install -m 644 "$tmp/key" /etc/apt/keyrings/kvmnet.asc
        cat > /etc/apt/sources.list.d/kvmnet.sources <<EOF
Types: deb
URIs: $base/apt
Suites: stable
Components: main
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/kvmnet.asc
EOF
        # Treat any failed refresh as fatal. Request a noninteractive install and refuse a solver
        # plan that removes other packages.
        # https://manpages.debian.org/trixie/apt/apt-get.8.en.html#OPTIONS
        # https://manpages.debian.org/trixie/debconf-doc/debconf.7.en.html#Frontends
        apt-get update -o APT::Update::Error-Mode=any
        DEBIAN_FRONTEND=noninteractive apt-get -y --no-remove install "$@" ;;
    # Verify packages and metadata independently. Limit this repository to the project's package
    # names and let DNF expand the base architecture.
    # https://dnf.readthedocs.io/en/latest/conf_ref.html#gpgcheck-label
    # https://dnf.readthedocs.io/en/latest/conf_ref.html#repo-gpgcheck-label
    # https://dnf.readthedocs.io/en/latest/conf_ref.html#repo-options
    rpm)
        mkdir -p /etc/pki/rpm-gpg /etc/yum.repos.d
        install -m 644 "$tmp/key" /etc/pki/rpm-gpg/KVMNET
        cat > /etc/yum.repos.d/kvmnet.repo <<EOF
[kvmnet]
name=linux-kernel-bbrv3-server
baseurl=$base/rpm/\$basearch
enabled=1
gpgcheck=1
repo_gpgcheck=1
gpgkey=file:///etc/pki/rpm-gpg/KVMNET
includepkgs=luft-linux-bbrv3-server,luft-linux-bbrv3-server-nvidia-*,luft-linux-bbrv3-server-amdgpu,kvmnet-image-*,kvmnet-drm-*,kvmnet-nvidia-*,kvmnet-amdgpu-*
metadata_expire=1h
EOF
        dnf -y --refresh install "$@" ;;
    # Install the named APK verification key and use a tagged v3 source so unrelated packages do
    # not select it by default.
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk.8.scd#L465-L475
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-repositories.5.scd#L41-L50
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-repositories.5.scd#L82-L89
    apk)
        mkdir -p /etc/apk/keys /etc/apk/repositories.d
        cp "$tmp/key" "/etc/apk/keys/$key"
        chmod 644 "/etc/apk/keys/$key"
        repo=/etc/apk/repositories.d/kvmnet.list
        printf 'v3 @kvmnet %s/apk\n' "$base" > "$repo"
        # Refresh the selected repository after a key change and require success before updating
        # the tagged world constraint.
        # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk.8.scd#L189-L193
        # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk.8.scd#L252-L257
        # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-add.8.scd#L45-L48
        # Refresh after a key change. Unlike add, update fails on a stale index.
        apk --repositories-file "$repo" --force-refresh update
        apk --no-cache-packages add --upgrade "$tracker@kvmnet" ;;
esac
# Verify the requested tracking packages before switching. AMD firmware is device-specific and
# must be supplied by the distribution.
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L16-L21
# https://github.com/torvalds/linux/blob/v7.4/drivers/gpu/drm/amd/amdgpu/Kconfig#L3-L37
if [ -n "$driver" ]; then
    [ "$(cat /usr/share/kvmnet/nvidia-version)" = "$driver" ] || die 'Missing NVIDIA tracking package'
fi
if [ "$amdgpu" = yes ]; then
    [ -s /usr/share/kvmnet/amdgpu-abi ] || die 'Missing AMDGPU tracking package'
    if [ ! -d /lib/firmware/amdgpu ]; then
        echo 'kvmnet: install AMD GPU firmware for this device before rebooting' >&2
    fi
fi
# Select only after all requested modules are installed. Keep reboot under operator control.
# https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks
# https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#Transaction_scripts
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/commit.c#L500-L511
/usr/sbin/kvmnet select
echo 'Default updated. Reboot from the provider console, then run kvmnet status.'
