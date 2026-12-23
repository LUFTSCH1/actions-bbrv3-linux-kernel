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
    scratch=$(mktemp -d "$dir/kvmnet.XXXXXX")
    trap 'rm -rf "$scratch"' EXIT
    grub-mkconfig -o "$scratch/grub.cfg"
    choice=$(grub_entry "$1" "$scratch/grub.cfg") || die "GRUB has no entry for $1"
    grub_entry "$2" "$scratch/grub.cfg" >/dev/null || die "No GRUB fallback for $2"
    if [ -e "$hook" ]; then
        grep -q '^# Managed by kvmnet$' "$hook" || die "Unexpected owner of $hook"
        cp -p "$hook" "$scratch/old"
    fi
    # A late default in 09_* keeps grub-reboot and all distro menu generators intact.
    cat > "$hook.new" <<EOF
#!/bin/sh
# Managed by kvmnet
cat <<'GRUB'
if [ -z "\${boot_once}" ]; then
    set default='$choice'
fi
GRUB
EOF
    chmod 755 "$hook.new"
    mv -f "$hook.new" "$hook"
    if grub-mkconfig -o "$scratch/final" &&
        grep -Fq "set default='$choice'" "$scratch/final" &&
        [ "$(grub_entry "$1" "$scratch/final")" = "$choice" ] &&
        grub_entry "$2" "$scratch/final" >/dev/null; then
        mv -f "$scratch/final" "$dir/grub.cfg"
    else
        if [ -e "$scratch/old" ]; then cp -p "$scratch/old" "$hook"; else rm -f "$hook"; fi
        die 'GRUB regeneration failed'
    fi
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

select_kernel() {
    check_pair "$1"
    check_pair "$2"
    case "$family" in
        rpm)
            grubby --info="/boot/vmlinuz-$2" | grep -q '^kernel=' || die 'Missing BLS fallback'
            grubby --info="/boot/vmlinuz-$1" | grep -q '^kernel=' || die 'Missing BLS entry'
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
