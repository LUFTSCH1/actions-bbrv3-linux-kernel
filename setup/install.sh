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

# sh setup/install.sh https://luftsch1.github.io/actions-bbrv3-linux-kernel PUBLIC_KEY_SHA256
set -eu
export LC_ALL=C
die() { echo "kvmnet: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die 'Run as root'
[ "$#" -ge 2 ] || die 'Expected URL and public key SHA-256'
base=${1%/}
pin=$2
shift 2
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
if [ -n "$driver" ]; then
    case "$driver" in *[!0-9.]*) die 'Invalid NVIDIA version' ;; esac
    printf '%s\n' "$driver" | grep -Eq '^[0-9]+\.[0-9]+(\.[0-9]+)?$' || die 'Invalid NVIDIA version'
fi
case "$base" in
    https://?*) ;;
    *) die 'Use an HTTPS repository' ;;
esac
case "${base#https://}" in
    *[!a-zA-Z0-9./_-]*|*..*) die 'Invalid repository URL' ;;
esac
[ "${#pin}" -eq 64 ] || die 'Expected a 64-digit SHA-256'
case "$pin" in *[!a-fA-F0-9]*) die 'Invalid SHA-256' ;; esac
case "$(uname -m)" in x86_64|aarch64) ;; *) die 'Unsupported CPU' ;; esac
if [ -d /sys/firmware/efi ]; then
    secure=/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c
    [ -r "$secure" ] || die 'Cannot establish Secure Boot state'
    [ "$(od -An -t u1 -j4 -N1 "$secure" | tr -d ' ')" = 0 ] || die 'Secure Boot is enabled'
fi
[ ! -e /.dockerenv ] && [ ! -d /proc/vz ] || die 'Guest does not own the kernel'
[ -z "$(find /var/lib/dkms -name dkms.conf -print 2>/dev/null || :)" ] || die 'DKMS detected'
if command -v dkms >/dev/null && [ -n "$(dkms status)" ]; then die 'DKMS detected'; fi
[ -d /boot ] && [ -w /boot ] || die 'Mount /boot first'
awk '$2=="/boot" && $1!~/^#/ { found=1 } END {exit !found}' /etc/fstab &&
    { grep -q ' /boot ' /proc/mounts || die 'Separate /boot is not mounted'; }
rootfs=$(awk '$2=="/" {fs=$3} END {print fs}' /proc/mounts)
running=$(uname -r)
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
            *-virt|*-lts|*-luft-cloud-bbrv3-*-kvmnet) ;;
            *) die 'Boot linux-virt or linux-lts first' ;;
        esac
        # A repeat install keeps the original flavour even if both are installed.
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
case "$rootfs:$family" in
    ext[234]:*|xfs:*|btrfs:deb|btrfs:rpm) ;;
    *) die "Unsupported root filesystem $rootfs" ;;
esac
if [ "$family" != apk ]; then
    [ -s "/boot/vmlinuz-$running" ] || die 'No matching local boot image'
    case "$running" in
        *-luft-cloud-bbrv3-*) [ -s /etc/kvmnet/family ] || die 'Unknown kernel origin' ;;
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
free_kib() { df -Pk "$1" | awk 'END {print $4}'; }
if [ "$family" = apk ]; then boot=32768; total=65536; else boot=65536; total=163840; fi
if [ -n "$driver" ]; then total=262144; fi
if [ "$amdgpu" = yes ]; then total=$((total + 98304)); fi
[ "$(free_kib /boot)" -ge "$boot" ] && [ "$(free_kib /)" -ge "$total" ] || die 'Insufficient free space'
umask 022
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
key=archive.asc
if [ "$family" = apk ]; then key=kvmnet.ec.pub; fi
curl -fsSL --proto '=https' --retry 3 "$base/keys/$key" -o "$tmp/key"
(cd "$tmp" && printf '%s  key\n' "$pin" | sha256sum -c -) || die 'Public key SHA-256 mismatch'
mkdir -p /etc/kvmnet
if [ ! -s /etc/kvmnet/family ]; then
    printf '%s\n' "$family" > /etc/kvmnet/family
    printf '%s\n' "$running" > /etc/kvmnet/original
fi
[ "$(cat /etc/kvmnet/family)" = "$family" ] || die 'Distribution mismatch'
set -- linux-luft-cloud-bbrv3
if [ -n "$driver" ]; then set -- "$@" "linux-luft-cloud-bbrv3-nvidia-$driver"; fi
if [ "$amdgpu" = yes ]; then set -- "$@" linux-luft-cloud-bbrv3-amdgpu; fi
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
        apt-get update -o APT::Update::Error-Mode=any
        DEBIAN_FRONTEND=noninteractive apt-get -y --no-remove install "$@" ;;
    rpm)
        mkdir -p /etc/pki/rpm-gpg /etc/yum.repos.d
        install -m 644 "$tmp/key" /etc/pki/rpm-gpg/KVMNET
        cat > /etc/yum.repos.d/kvmnet.repo <<EOF
[kvmnet]
name=actions-bbrv3-linux-kernel
baseurl=$base/rpm/\$basearch
enabled=1
gpgcheck=1
repo_gpgcheck=1
gpgkey=file:///etc/pki/rpm-gpg/KVMNET
includepkgs=linux-luft-cloud-bbrv3,linux-luft-cloud-bbrv3-nvidia-*,linux-luft-cloud-bbrv3-amdgpu,kvmnet-image-*,kvmnet-drm-*,kvmnet-nvidia-*,kvmnet-amdgpu-*
metadata_expire=1h
EOF
        dnf -y --refresh install "$@" ;;
    apk)
        mkdir -p /etc/apk/keys /etc/apk/repositories.d
        cp "$tmp/key" "/etc/apk/keys/$key"
        chmod 644 "/etc/apk/keys/$key"
        repo=/etc/apk/repositories.d/kvmnet.list
        printf 'v3 @kvmnet %s/apk\n' "$base" > "$repo"
        # Refresh after a key change. Unlike add, update fails on a stale index.
        apk --repositories-file "$repo" --force-refresh update
        apk --no-cache-packages add --upgrade linux-luft-cloud-bbrv3@kvmnet ;;
esac
if [ -n "$driver" ]; then
    [ "$(cat /usr/share/kvmnet/nvidia-version)" = "$driver" ] || die 'Missing NVIDIA tracking package'
fi
if [ "$amdgpu" = yes ]; then
    [ -s /usr/share/kvmnet/amdgpu-abi ] || die 'Missing AMDGPU tracking package'
    if [ ! -d /lib/firmware/amdgpu ]; then
        echo 'kvmnet: install AMD GPU firmware for this device before rebooting' >&2
    fi
fi
/usr/sbin/kvmnet enable
echo 'Default updated. Reboot from the provider console, then run kvmnet status.'
