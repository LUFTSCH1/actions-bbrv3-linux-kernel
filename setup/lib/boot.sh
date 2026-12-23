# shellcheck shell=sh
grub_entry() { awk -v want="$1" -f "$lib/menu.awk" "$2"; }

check_pair() {
    [ -s "/boot/vmlinuz-$1" ] || die "Missing image $1"
    case "$family" in
        deb) initrd=/boot/initrd.img-$1 ;;
        rpm) initrd=/boot/initramfs-$1.img ;;
        apk)
            initrd=/boot/initramfs-$1
            if [ "$1" = kvmnet ]; then
                # apk writes its database even when a trigger fails.
                for package in mkinitfs linux-luft-cloud-bbrv3; do
                    [ "$(apk query --installed --fields status "$package")" = 'Status: installed' ] ||
                        die "Check $package before selecting $abi"
                done
                # An old initramfs can still exist under this stable filename.
                grep -qxF -- '-kvmnet' "/lib/modules/$abi/initramfs-suffix" ||
                    die "No mkinitfs trigger for $abi"
            fi ;;
    esac
    [ -s "$initrd" ] || die "Missing $initrd"
}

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
    grub-mkconfig -o "$scratch/grub.cfg"
    choice=$(grub_entry "$1" "$scratch/grub.cfg") || die "GRUB has no entry for $1"
    grub_entry "$2" "$scratch/grub.cfg" >/dev/null || die "No GRUB fallback for $2"
    # Stage the hook on its own filesystem. /boot can be a separate mount.
    stage=$(mktemp -d "${hook%/*}/.kvmnet.XXXXXX")
    trap 'rm -rf "$scratch" "$stage"' EXIT
    if [ -e "$hook" ]; then cp -p "$hook" "$stage/old"; fi
    # A late default in 09_* keeps grub-reboot and all distro menu generators intact.
    cat > "$stage/new" <<EOF
#!/bin/sh
# Managed by kvmnet
cat <<'GRUB'
if [ -z "\${boot_once}" ]; then
    set default='$choice'
fi
GRUB
EOF
    chmod 755 "$stage/new"
    mv -f "$stage/new" "$hook"
    if grub-mkconfig -o "$scratch/final" &&
        grep -Fq "set default='$choice'" "$scratch/final" &&
        [ "$(grub_entry "$1" "$scratch/final")" = "$choice" ] &&
        grub_entry "$2" "$scratch/final" >/dev/null &&
        mv -f "$scratch/final" "$dir/grub.cfg"; then
        exit 0
    fi
    if [ -e "$stage/old" ]; then mv -f "$stage/old" "$hook"; else rm -f "$hook"; fi
    die 'GRUB regeneration failed'
)

extlinux_entries() {
    # Alpine starts menu.c32 and selects a LABEL with MENU DEFAULT.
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

extlinux_select() (
    set -eu
    file=$3
    scratch=$(mktemp -d "${file%/*}/.kvmnet.XXXXXX")
    trap 'rm -rf "$scratch"' EXIT
    cp -p "$file" "$scratch/new"
    # Keep a single assignment even when the last line has no newline.
    awk -v want="$1" '!/^[[:space:]]*default=/; END { print "default=" want }' \
        "$file" > "$scratch/new"
    if ! cmp -s "$file" "$scratch/new"; then
        cp -p "$file" "$scratch/old"
        mv -f "$scratch/new" "$file"
    fi
    if update-extlinux && extlinux_entries "$1" "$2" "$4"; then
        exit 0
    fi
    if [ -f "$scratch/old" ]; then mv -f "$scratch/old" "$file"; fi
    update-extlinux || :
    die 'Extlinux did not produce both entries'
)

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

select_kernel() {
    check_pair "$1"
    check_pair "$2"
    case "$family" in
        rpm)
            bls_entry "$2" || die "Invalid BLS fallback for $2"
            bls_entry "$1" || die "Invalid BLS entry for $1"
            grubby --set-default="/boot/vmlinuz-$1"
            [ "$(grubby --default-kernel)" = "/boot/vmlinuz-$1" ] || die 'BLS default mismatch' ;;
        apk)
            if [ -s /etc/update-extlinux.conf ] && command -v update-extlinux >/dev/null; then
                extlinux_select "$1" "$2" /etc/update-extlinux.conf /boot/extlinux.conf
            else
                grub_select "$1" "$2"
            fi ;;
        deb) grub_select "$1" "$2" ;;
    esac
}
