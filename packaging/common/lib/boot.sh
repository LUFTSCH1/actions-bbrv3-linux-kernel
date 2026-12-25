# shellcheck shell=sh
# Pass the ABI as data to the menu parser. The returned value is a GRUB path, including its
# submenu for version-specific entries.
# https://www.gnu.org/software/grub/manual/grub/grub.html#default
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/awk.html#tag_20_06_04
grub_entry() { awk -v want="$1" -f "$lib/menu.awk" "$2"; }

# A failed trigger can leave the new version installed with broken-script status.
# Require a successful query too, since a failed reader can still produce output.
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-query.8.scd#L114-L123
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/commit.c#L500-L511
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_09_01_03
apk_installed() {
    package_status=$(apk query --installed --fields status "$1") || die "Cannot query $1"
    [ "$package_status" = 'Status: installed' ] || die "Check $1 before selecting a kernel"
}

# Reinstalling mkinitfs clears broken-script even when disable_trigger makes the
# trigger exit successfully without writing anything. After an automatic fallback,
# require a new trigger attempt for this ABI. The native suffix is written before
# generation, so check_pair must still verify both package status and the files.
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/database.c#L3236-L3241
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L3-L9
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L39-L46
apk_trigger_retried() {
    # BusyBox test -nt compares whole seconds. Compare fixed-width UTC times in
    # C collation to distinguish retries within a second. Use root filesystem
    # metadata only, as /boot may have coarser timestamps. Ties stay on fallback.
    # https://github.com/mirror/busybox/blob/371fe9f71d445d18be28c82a2a6d82115c8af19d/coreutils/test.c#L495-L511
    # https://github.com/mirror/busybox/blob/371fe9f71d445d18be28c82a2a6d82115c8af19d/coreutils/stat.c#L152-L162
    # https://github.com/mirror/busybox/blob/371fe9f71d445d18be28c82a2a6d82115c8af19d/coreutils/stat.c#L389-L394
    # https://man7.org/linux/man-pages/man1/awk.1p.html#EXTENDED_DESCRIPTION
    failed=$(TZ=UTC0 stat -c '%y' "$state/selected") || return 1
    retried=$(TZ=UTC0 stat -c '%y' "/lib/modules/$abi/initramfs-suffix") || return 1
    awk -v failed="$failed" -v retried="$retried" 'BEGIN { exit !(retried > failed) }'
}

# Check the image and matching initramfs under the distribution's actual filenames before making
# either a candidate.
# https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks-initramfs
# https://man7.org/linux/man-pages/man8/dracut.8.html#SYNOPSIS
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L25-L42
check_pair() {
    [ -s "/boot/vmlinuz-$1" ] || die "Missing image $1"
    case "$family" in
        deb) initrd=/boot/initrd.img-$1 ;;
        rpm)
            # A failed posttrans can leave apparently usable files. A successful reinstallation
            # clears the ABI-specific marker. Restoring a distribution kernel stays available.
            # https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#EXIT_STATUS
            [ ! -e "/var/lib/rpm-state/kvmnet-$1" ] || die "Reinstall kvmnet-image-$1"
            initrd=/boot/initramfs-$1.img ;;
        apk)
            initrd=/boot/initramfs-$1
            if [ "$1" = kvmnet ]; then
                apk_installed mkinitfs
                apk_installed luft-linux-bbrv3-server
                # The suffix marker ties the trigger to this ABI. It is written before mkinitfs
                # runs, which is why the package status and file checks are also needed.
                # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L39-L46
                grep -qxF -- '-kvmnet' "/lib/modules/$abi/initramfs-suffix" ||
                    die "No mkinitfs trigger for $abi"
            else
                # A failed project rebuild must leave an intact vendor pair usable.
                # Check the fallback package's own state, independent of mkinitfs.
                # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-query.8.scd#L114-L123
                apk_installed "linux-$1"
            fi ;;
    esac
    [ -s "$initrd" ] || die "Missing $initrd"
}

# Debian's zz-update-grub and Alpine's /boot trigger normally supply both entries. Read
# the menu they produced first. Derive a new path in private only for missing or stale
# entries, including an initial install with no grub.cfg.
# https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks-loader
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/grub/grub.trigger#L1-L7
# https://www.gnu.org/software/grub/manual/grub/grub.html#default
grub_choice() {
    [ -s "$3" ] && grub_entry "$2" "$3" >/dev/null && grub_entry "$1" "$3"
}

# Verify the one-shot guard as well as the menu path before reusing or publishing a menu.
# https://github.com/rhboot/grub2/blob/grub-2.12/util/grub.d/00_header.in#L54-L72
grub_default() {
    # Match the three consecutive lines emitted below. An unrelated guard
    # elsewhere in grub.cfg cannot protect an unconditional set default.
    # https://www.gnu.org/software/grub/manual/grub/grub.html#next_005fentry
    awk -v guard='if [ -z "${boot_once}" ]; then' -v target="    set default='$1'" '
        previous == guard && $0 == target { close_at=NR + 1 }
        NR == close_at && $0 == "fi" { found=1 }
        { previous=$0 }
        END { exit !found }
    ' "$2"
}

# Keep one override for both distributions. grub-set-default requires GRUB_DEFAULT=saved.
# Do not change the administrator's global policy or assume a writable environment block.
# https://www.gnu.org/software/grub/manual/grub/grub.html#Simple-configuration
# https://www.gnu.org/software/grub/manual/grub/grub.html#Environment-block
# https://man7.org/linux/man-pages/man1/mktemp.1.html#DESCRIPTION
grub_select() (
    set -eu
    dir=/boot/grub
    hook=/etc/grub.d/09_kvmnet
    [ ! -L "$hook" ] || die "Unexpected symlink at $hook"
    if [ -e "$hook" ]; then
        grep -q '^# Managed by kvmnet$' "$hook" || die "Unexpected owner of $hook"
    fi
    scratch=$(mktemp -d "$dir/kvmnet.XXXXXX")
    trap 'rm -rf "$scratch"' EXIT
    if ! choice=$(grub_choice "$1" "$2" "$dir/grub.cfg"); then
        grub-mkconfig -o "$scratch/grub.cfg" || die 'Cannot generate a GRUB menu'
        choice=$(grub_choice "$1" "$2" "$scratch/grub.cfg") || die "Missing GRUB entry for $1 or $2"
    fi
    # A rename across mount points can fail with EXDEV. Stage each replacement in its own parent
    # filesystem and retain the previous hook until validation succeeds.
    # https://man7.org/linux/man-pages/man2/rename.2.html#ERRORS
    # https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#trap
    stage=$(mktemp -d "${hook%/*}/.kvmnet.XXXXXX")
    trap 'rm -rf "$scratch" "$stage"' EXIT
    # Run between the distribution header and Linux menu. Preserve the header's boot_once choice
    # so a one-boot recovery request still wins.
    # https://github.com/rhboot/grub2/blob/grub-2.12/util/grub.d/00_header.in#L54-L72
    # https://github.com/rhboot/grub2/blob/grub-2.12/util/grub.d/10_linux.in#L103-L111
    # https://www.gnu.org/software/grub/manual/grub/grub.html#default
    # dpkg retains configuration after remove. The generated hook must then be inert, even
    # if a later kernel update regenerates the menu before the tracker is purged.
    # https://www.debian.org/doc/debian-policy/ch-files.html#behavior
    cat > "$stage/new" <<EOF
#!/bin/sh
# Managed by kvmnet
[ -x /usr/sbin/kvmnet ] || exit 0
cat <<'GRUB'
if [ -z "\${boot_once}" ]; then
    set default='$choice'
fi
GRUB
EOF
    # Reuse a native refresh only when both its selector and our executable hook agree.
    # A temporary preview cannot attest to the installed menu.
    # https://pubs.opengroup.org/onlinepubs/9799919799/utilities/cmp.html#tag_20_20_04
    # https://github.com/rhboot/grub2/blob/grub-2.12/util/grub-mkconfig.in#L274-L300
    if [ ! -e "$scratch/grub.cfg" ] && [ -x "$hook" ] && cmp -s "$stage/new" "$hook" &&
        grub_default "$choice" "$dir/grub.cfg"; then
        exit 0
    fi
    if [ -e "$hook" ]; then cp -p "$hook" "$stage/old"; fi
    chmod 755 "$stage/new"
    mv -f "$stage/new" "$hook"
    # update-grub targets the live file. Use its generator with a private output so a
    # failed check cannot publish a menu without the fallback. Restore the hook on error.
    # https://manpages.debian.org/trixie/grub2-common/update-grub.8.en.html#DESCRIPTION
    # https://github.com/rhboot/grub2/blob/grub-2.12/util/grub-mkconfig.in#L293-L307
    # https://man7.org/linux/man-pages/man2/rename.2.html#DESCRIPTION
    if grub-mkconfig -o "$scratch/final" &&
        grub_default "$choice" "$scratch/final" &&
        final_choice=$(grub_choice "$1" "$2" "$scratch/final") &&
        [ "$final_choice" = "$choice" ] &&
        mv -f "$scratch/final" "$dir/grub.cfg"; then
        exit 0
    fi
    if [ -e "$stage/old" ]; then mv -f "$stage/old" "$hook"; else rm -f "$hook"; fi
    die 'GRUB regeneration failed'
)

# Validate both the direct LABEL form and the graphical menu form. The latter needs exactly one
# MENU DEFAULT pointing to the requested label.
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L103-L119
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L186-L214
extlinux_entries() {
    awk -v want="$1" -v backup="$2" '
        toupper($1) == "DEFAULT" { loader=$2; defaults++ }
        toupper($1) == "LABEL" { label=$2; labels[label]++ }
        toupper($1) == "MENU" && toupper($2) == "DEFAULT" { chosen=label; menus++ }
        toupper($1) ~ /^(LINUX|KERNEL)$/ { n=split($2, path, "/"); image[label]=path[n] }
        toupper($1) == "INITRD" { n=split($2, path, "[,/]"); initrd[label]=path[n] }
        function pair(name) {
            return labels[name] == 1 && image[name] == "vmlinuz-" name &&
                initrd[name] == "initramfs-" name
        }
        END {
            if (loader ~ /^(vesa)?menu[.]c32$/) selected=(menus == 1 && chosen == want)
            else selected=(loader == want && !menus)
            exit !(defaults == 1 && selected && pair(want) && pair(backup))
        }
    ' "$3"
}

# Update the generator input, then verify its output. Restore that input and regenerate if the
# selected label or fallback is missing.
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L1-L24
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L190-L213
# https://man7.org/linux/man-pages/man2/rename.2.html#DESCRIPTION
extlinux_select() (
    set -eu
    file=$3
    # A rename replaces the link itself. Refuse a redirected configuration and leave it intact.
    # https://man7.org/linux/man-pages/man2/rename.2.html#DESCRIPTION
    [ ! -L "$file" ] || die "Unexpected symlink at $file"
    scratch=$(mktemp -d "${file%/*}/.kvmnet.XXXXXX")
    trap 'rm -rf "$scratch"' EXIT
    cp -p "$file" "$scratch/new"
    # Keep a single assignment even when the last line has no newline.
    awk -v want="$1" '!/^[[:space:]]*default=/; END { print "default=" want }' \
        "$file" > "$scratch/new"
    if ! cmp -s "$file" "$scratch/new"; then
        cp -p "$file" "$scratch/old"
        mv -f "$scratch/new" "$file"
    # The syslinux trigger may have already regenerated the menu and updated the boot
    # sector. Avoid repeating that work when both the input and live entries agree.
    # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/syslinux.trigger#L1-L7
    # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L182-L214
    elif [ -s "$4" ] && extlinux_entries "$1" "$2" "$4"; then
        exit 0
    fi
    if update-extlinux && extlinux_entries "$1" "$2" "$4"; then
        exit 0
    fi
    if [ -f "$scratch/old" ]; then mv -f "$scratch/old" "$file"; fi
    update-extlinux || :
    die 'Extlinux did not produce both entries'
)

# Inspect by kernel pathname. Look for the exact initramfs among all early images and boot
# arguments.
# https://github.com/rhboot/grubby/blob/c01b0d5bb182bde35b464d14996acf354a3ada2e/grubby.8#L67-L76
# https://github.com/rhboot/grubby/blob/c01b0d5bb182bde35b464d14996acf354a3ada2e/grubby.8#L187-L199
bls_entry() (
    entry=$(grubby --info="/boot/vmlinuz-$1") || exit 1
    # grubby may include early microcode and $tuned_initrd in the list.
    printf '%s\n' "$entry" | awk -v abi="$1" '
        /^kernel=/ {
            sub(/^kernel=/, ""); gsub(/"/, "")
            kernels++
            image=($0 == "/boot/vmlinuz-" abi)
        }
        /^initrd=/ {
            sub(/^initrd=/, ""); gsub(/"/, "")
            for (i=1; i<=NF; i++)
                if ($i == "/boot/initramfs-" abi ".img") initrd=1
        }
        END { exit !(kernels == 1 && image && initrd) }
    '
)

# Require two usable boot pairs before switching. Read back the selected RPM kernel because grubby
# exposes the effective default separately.
# https://github.com/rhboot/grubby/blob/c01b0d5bb182bde35b464d14996acf354a3ada2e/grubby.8#L141-L148
# https://github.com/rhboot/grubby/blob/c01b0d5bb182bde35b464d14996acf354a3ada2e/grubby.8#L175-L190
# https://www.gnu.org/software/grub/manual/grub/grub.html#default
select_kernel() {
    check_pair "$1"
    check_pair "$2"
    case "$family" in
        rpm)
            bls_entry "$2" || die "Invalid BLS fallback for $2"
            bls_entry "$1" || die "Invalid BLS entry for $1"
            grubby --set-default="/boot/vmlinuz-$1"
            # Failed readback must not commit the selection, even with expected stdout.
            # https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_09_01_03
            current=$(grubby --default-kernel) || die 'Cannot read the BLS default'
            [ "$current" = "/boot/vmlinuz-$1" ] || die 'BLS default mismatch' ;;
        apk)
            if [ -s /etc/update-extlinux.conf ] && command -v update-extlinux >/dev/null; then
                extlinux_select "$1" "$2" /etc/update-extlinux.conf /boot/extlinux.conf
            else
                grub_select "$1" "$2"
            fi ;;
        deb) grub_select "$1" "$2" ;;
    esac
}
