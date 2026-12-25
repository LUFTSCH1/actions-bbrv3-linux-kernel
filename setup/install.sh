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
# A relative TMPDIR must resolve below the caller even when the login
# shell exports a directory search path. Keep cd out of that search.
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Builtins
# https://manpages.debian.org/trixie/coreutils/mktemp.1.en.html#DESCRIPTION
unset CDPATH
die() { echo "kvmnet: $*" >&2; exit 1; }
uid=$(id -u)
[ "$uid" = 0 ] || die 'Run as root'
[ "$#" -ge 2 ] || die 'Expected URL and public key SHA-256'
# Match the deployment URL even if the caller includes extra trailing slashes.
# https://www.rfc-editor.org/rfc/rfc3986#section-3.3
base=$1
while [ "$base" != "${base%/}" ]; do base=${base%/}; done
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
    *[!a-zA-Z0-9./_-]*|*..*|*/./*|*/.) die 'Invalid repository URL' ;;
esac
# Mirror the Pages host and path policy. Empty authorities and dot segments
# can resolve differently when curl and the package manager parse the same URL.
# https://www.rfc-editor.org/rfc/rfc1123#section-2.1
# https://www.rfc-editor.org/rfc/rfc3986#section-5.2.4
label='[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?'
printf '%s\n' "$base" | grep -Eq "^https://$label([.]$label)*(/[a-zA-Z0-9._-]+)*$" ||
    die 'Invalid repository URL'
[ "${#pin}" -eq 64 ] || die 'Expected a 64-digit SHA-256'
case "$pin" in *[!a-fA-F0-9]*) die 'Invalid SHA-256' ;; esac
# Limit the installer to the machine names used by the two tested release builds.
# https://man7.org/linux/man-pages/man1/uname.1.html#DESCRIPTION
cpu=$(uname -m)
case "$cpu" in x86_64|aarch64) ;; *) die 'Unsupported CPU' ;; esac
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
    # Do not let the probe consume input intended for the calling script.
    # https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_07_02
    dkms_modules=$(dkms status </dev/null) || die 'Cannot inspect DKMS status'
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
[ -n "$running" ] || die 'Unknown running release'
# A recorded restore has a complete family/original pair and no selection.
# Preserve it on failure. Incomplete state is not a new install.
# https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-idempotency
state=/etc/kvmnet
# This standalone entry point runs before kvmnet is installed. Enforce the same file
# types before fetching keys or opening policy files. A FIFO could block cat indefinitely.
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Builtins
# https://man7.org/linux/man-pages/man7/fifo.7.html#DESCRIPTION
[ ! -L "$state" ] && { [ ! -e "$state" ] || [ -d "$state" ]; } || die "Unexpected path at $state"
for item in family original selected; do
    path=$state/$item
    [ ! -L "$path" ] && { [ ! -e "$path" ] || [ -f "$path" ]; } || die "Unexpected file at $path"
done
recorded=
original=$running
if [ -e "$state/family" ]; then
    recorded=$(cat "$state/family")
    original=$(cat "$state/original")
    [ -n "$recorded" ] && [ -n "$original" ] || die 'Incomplete boot policy'
elif [ -e "$state/original" ] || [ -e "$state/selected" ]; then
    die 'Incomplete boot policy'
fi
# Select tested distributions by os-release ID. The native RPM implementation also requires grubby
# to report a usable default before installation.
# https://man7.org/linux/man-pages/man5/os-release.5.html#DESCRIPTION
# https://github.com/rhboot/grubby/blob/c01b0d5bb182bde35b464d14996acf354a3ada2e/grubby.8#L175-L184
# shellcheck disable=SC1091
. /etc/os-release
case "$ID" in
    debian|ubuntu)
        family=deb
        # A native kernel needs the corresponding dpkg architecture. A substitution
        # inside the source heredoc would hide a failed dpkg invocation.
        # https://manpages.debian.org/trixie/dpkg/dpkg.1.en.html#ACTIONS
        # https://manpages.debian.org/trixie/apt/sources.list.5.en.html#THE_DEB_AND_DEB-SRC_TYPES:_OPTIONS
        arch=$(dpkg --print-architecture)
        case "$cpu:$arch" in x86_64:amd64|aarch64:arm64) ;; *) die 'Unsupported dpkg architecture' ;; esac
        [ -s /boot/grub/grub.cfg ] || die 'GRUB 2 required' ;;
    fedora|rocky)
        family=rpm
        command -v grubby >/dev/null || die 'Install grubby first'
        default=$(grubby --default-kernel)
        [ -s "$default" ] || die 'Working grubby configuration required' ;;
    # Alpine's small image deliberately omits both GPU stacks. Require the v3 index reader and the
    # trigger that builds the fixed-name initramfs.
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-repositories.5.scd#L41-L50
    # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L1-L10
    alpine)
        [ -z "$driver" ] && [ "$amdgpu" = no ] || die 'GPU modules require DEB or RPM'
        family=apk
        apk_version=$(apk --version)
        printf '%s\n' "$apk_version" | grep -Eq 'apk-tools 3\.|apk-tools version 3\.' || die 'apk-tools 3 required'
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
        case "$original" in
            *-virt|*-lts) fallback=${original##*-} ;;
            *) die 'Unknown kernel origin' ;;
        esac
        # An installed package can carry a broken trigger flag. Use the same
        # status check as the post-commit hook before replacing Alpine's image.
        # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-query.8.scd#L114-L123
        apk info -e "linux-$fallback" >/dev/null || die "Install linux-$fallback"
        status=$(apk query --installed --fields status "linux-$fallback")
        [ "$status" = 'Status: installed' ] || die "Check linux-$fallback before installing"
        [ -s "/boot/vmlinuz-$fallback" ] || die "Missing image $fallback"
        [ -s "/boot/initramfs-$fallback" ] || die "Missing /boot/initramfs-$fallback" ;;
    *) die "Unsupported distribution $ID" ;;
esac
# Limit automated boot changes to tested root filesystems. Verify distribution ownership of the
# running kernel before treating it as a recovery path.
# https://man7.org/linux/man-pages/man5/proc_pid_mounts.5.html#DESCRIPTION
# https://manpages.debian.org/trixie/dpkg/dpkg-query.1.en.html#OPTIONS
# https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
[ -z "$recorded" ] || [ "$recorded" = "$family" ] || die 'Distribution mismatch'
case "$rootfs:$family" in
    ext[234]:*|xfs:*|btrfs:deb|btrfs:rpm) ;;
    *) die "Unsupported root filesystem $rootfs" ;;
esac
if [ "$family" != apk ]; then
    [ -s "/boot/vmlinuz-$running" ] || die 'No matching local boot image'
    case "$running" in
        *-"$tracker"-*)
            # An original ABI may already have been pruned. Ask the installed
            # selector which matching distribution version replaced it.
            # https://kernel-team.pages.debian.net/kernel-handbook/ch-packaging.html#s-arch-dep
            # https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
            [ -n "$recorded" ] || die 'Unknown kernel origin'
            policy=$(/usr/sbin/kvmnet status)
            fallback=$(printf '%s\n' "$policy" | sed -n 's/^fallback=//p')
            case "$fallback" in ''|*[!a-zA-Z0-9.+_-]*) die 'No distribution fallback' ;; esac
            [ -s "/boot/vmlinuz-$fallback" ] || die 'Missing fallback image'
            if [ "$family" = deb ]; then
                initrd=/boot/initrd.img-$fallback
            else
                initrd=/boot/initramfs-$fallback.img
            fi
            [ -s "$initrd" ] || die 'Missing fallback initramfs' ;;
        *)
            if [ "$family" = deb ]; then
                owner=$(dpkg-query -S "/boot/vmlinuz-$running") || die 'No distribution fallback'
                case "$owner" in
                    linux-image-"$running":*|linux-image-"$running"-unsigned:*|linux-image-unsigned-"$running":*) ;;
                    *) die 'No distribution fallback' ;;
                esac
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
# Preserve a failed df status even on a partial report.
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Pipelines
free_kib() {
    report=$(df -Pk "$1") || return 1
    printf '%s\n' "$report" | awk 'END {print $4}'
}
if [ "$family" = apk ]; then boot=32768; total=65536; else boot=65536; total=163840; fi
if [ -n "$driver" ]; then total=262144; fi
if [ "$amdgpu" = yes ]; then total=$((total + 98304)); fi
boot_free=$(free_kib /boot)
root_free=$(free_kib /)
[ "$boot_free" -ge "$boot" ] && [ "$root_free" -ge "$total" ] || die 'Insufficient free space'
# Stage key retrieval in a private temporary directory and clean it up on failure. Package
# managers must be able to read the installed public files.
# https://man7.org/linux/man-pages/man1/mktemp.1.html#DESCRIPTION
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#trap
umask 022
tmp=$(mktemp -d)
pending=
# A failed first transaction must not look like an intentional restore to
# subsequent native hooks. Remove only our links, never a prior policy or a
# replacement installed by another process. Both links live on the same mount.
# https://manpages.debian.org/trixie/coreutils/ln.1.en.html#DESCRIPTION
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Builtins
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#trap
cleanup() {
    if [ -n "$pending" ]; then
        if [ ! -s "$state/selected" ]; then
            for entry in family original; do
                # Compare the link identities, including across a replacement
                # with identical contents. stat does not dereference a new symlink.
                # https://manpages.debian.org/trixie/coreutils/stat.1.en.html#DESCRIPTION
                [ -f "$state/$entry" ] || continue
                if ours=$(stat -c '%d:%i' "$pending/$entry") &&
                    current=$(stat -c '%d:%i' "$state/$entry") && [ "$ours" = "$current" ]; then
                    rm -f "$state/$entry"
                fi
            done
        fi
        rm -rf "$pending"
    fi
    rm -rf "$tmp"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
key=archive.asc
if [ "$family" = apk ]; then key=kvmnet.ec.pub; fi
# Restrict redirects to HTTPS and retry transient transport failures. Check the downloaded key
# against the operator's pin before making it trusted.
# https://curl.se/docs/manpage.html#--proto
# https://curl.se/docs/manpage.html#--retry
# https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
# Ignore ambient curl configuration and bound each small public-key transfer.
# https://curl.se/docs/manpage.html#--disable
# https://curl.se/docs/manpage.html#--connect-timeout
# https://curl.se/docs/manpage.html#--max-time
curl --disable -fsSL --proto '=https' --connect-timeout 15 --max-time 60 --retry 3 "$base/keys/$key" -o "$tmp/key"
(cd "$tmp" && printf '%s  key\n' "$pin" | sha256sum -c -) || die 'Public key SHA-256 mismatch'
# Defer selection until all requested driver packages have been verified.
# Publish complete files without replacing any existing state. The native
# selector commits the choice by writing selected on success.
# https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-idempotency
# https://manpages.debian.org/trixie/coreutils/ln.1.en.html#DESCRIPTION
if [ -z "$recorded" ]; then
    mkdir -p "$state"
    pending=$(mktemp -d "$state/.install.XXXXXX")
    printf '%s\n' "$running" > "$pending/original"
    printf '%s\n' "$family" > "$pending/family"
    ln "$pending/original" "$state/original"
    ln "$pending/family" "$state/family"
fi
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
Architectures: $arch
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
        # Require a fresh project index for this operation without changing
        # distribution-wide behaviour during unrelated upgrades.
        # Ask the solver for the best available version of each explicit tracker.
        # https://dnf.readthedocs.io/en/latest/command_ref.html#install-examples
        # https://dnf5.readthedocs.io/en/latest/dnf5.8.html#best-option-ref-label
        # https://dnf.readthedocs.io/en/latest/conf_ref.html#skip-if-unavailable-label
        # https://dnf5.readthedocs.io/en/latest/dnf5.conf.5.html#skip-if-unavailable-options-label
        dnf -y --refresh --setopt=kvmnet.skip_if_unavailable=false --best install "$@" ;;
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
    actual=$(cat /usr/share/kvmnet/nvidia-version) &&
        [ "$actual" = "$driver" ] || die 'Missing NVIDIA tracking package'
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
