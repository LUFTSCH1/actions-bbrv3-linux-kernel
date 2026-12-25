#!/bin/sh
# All package manager and boot writes are stubbed.
# Use disposable paths and stand-ins for every package and boot write. A failed assertion must
# leave the host untouched.
# https://man7.org/linux/man-pages/man1/mktemp.1.html#DESCRIPTION
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#trap
set -eu
lib=packaging/common/lib
. ./packaging/common/lib/boot.sh
. ./packaging/common/lib/fallback.sh
die() { echo "$*" >&2; exit 1; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# Exercise both generated entry forms. Require matching boot files even when an identical kernel
# appears at two menu levels.
# https://github.com/rhboot/grub2/blob/grub-2.12/util/grub.d/10_linux.in#L103-L111
# https://github.com/rhboot/grub2/blob/grub-2.12/util/grub.d/10_linux.in#L290-L310
# https://www.gnu.org/software/grub/manual/grub/grub.html#default
cat > "$tmp/grub" <<'EOF'
menuentry 'Debian' $menuentry_id_option 'gnulinux-simple-disk' {
    linux /boot/vmlinuz-7.3.10-190-luft-linux-bbrv3-server-0123456789ab root=/dev/vda1
    initrd /boot/initrd.img-7.3.10-190-luft-linux-bbrv3-server-0123456789ab
}
submenu 'Advanced options' $menuentry_id_option 'gnulinux-advanced-disk' {
    menuentry 'Linux 7.3.10' $menuentry_id_option 'new-id' {
        linux /boot/vmlinuz-7.3.10-190-luft-linux-bbrv3-server-0123456789ab root=/dev/vda1
        initrd /boot/intel-ucode.img /boot/initrd.img-7.3.10-190-luft-linux-bbrv3-server-0123456789ab
    }
    menuentry 'Old' $menuentry_id_option 'stock-id' {
        linuxefi /vmlinuz-6.12.10-cloud-amd64
        initrdefi /initrd.img-6.12.10-cloud-amd64
    }
    menuentry 'Incomplete' $menuentry_id_option 'bad' {
        linux /vmlinuz-test
        initrd /initrd.img-other
    }
}
menuentry 'Alpine Linux kvmnet' {
    linux /vmlinuz-kvmnet
    initrd /initramfs-kvmnet
}
EOF
abi=7.3.10-190-luft-linux-bbrv3-server-0123456789ab
[ "$(grub_entry "$abi" "$tmp/grub")" = 'gnulinux-advanced-disk>new-id' ]
[ "$(grub_entry 6.12.10-cloud-amd64 "$tmp/grub")" = 'gnulinux-advanced-disk>stock-id' ]
[ "$(grub_entry kvmnet "$tmp/grub")" = 'Alpine Linux kvmnet' ]
if grub_entry test "$tmp/grub"; then die 'Matched an invalid initrd'; fi
if grub_entry 7.3.1 "$tmp/grub"; then die 'Matched a kernel prefix'; fi

# A recovery stanza has the same boot files as a normal entry. Match its generated
# type even when the administrator overrides GRUB_CMDLINE_LINUX_RECOVERY.
# https://github.com/rhboot/grub2/blob/grub-2.12/util/grub.d/10_linux.in#L44-L46
# https://github.com/rhboot/grub2/blob/grub-2.12/util/grub.d/10_linux.in#L101-L109
# https://github.com/rhboot/grub2/blob/grub-2.12/util/grub.d/10_linux.in#L300-L305
for change in 's/stock-id/gnulinux-6.12.10-cloud-amd64-recovery-disk/' \
    '/linuxefi/s/$/ single/' '/linuxefi/s/$/ recovery/' \
    's/gnulinux-advanced-disk/invalid>parent/'; do
    sed "$change" "$tmp/grub" > "$tmp/bad-grub"
    if grub_entry 6.12.10-cloud-amd64 "$tmp/bad-grub"; then die "Unsafe default: $change"; fi
done
# Commands after a closing brace cannot supply a missing initramfs.
# https://github.com/rhboot/grub2/blob/grub-2.12/util/grub.d/10_linux.in#L144-L162
printf '%s\n' "menuentry 'Incomplete' {" ' linux /vmlinuz-test' '}' 'initrd /initrd.img-test' > "$tmp/bad-grub"
if grub_entry test "$tmp/bad-grub"; then die 'Used an initrd outside the menu entry'; fi

# Distinguish graphical MENU DEFAULT from a direct default label and check the kernel and
# initramfs together.
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L103-L119
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L186-L214
cat > "$tmp/extlinux" <<'EOF'
DEFAULT menu.c32
LABEL virt
  LINUX vmlinuz-virt
  INITRD initramfs-virt
LABEL kvmnet
  MENU DEFAULT
  LINUX vmlinuz-kvmnet
  INITRD intel-ucode.img,initramfs-kvmnet
EOF
extlinux_entries kvmnet virt "$tmp/extlinux"
sed 's/menu.c32/vesamenu.c32/' "$tmp/extlinux" > "$tmp/vesa"
extlinux_entries kvmnet virt "$tmp/vesa"
sed 's/DEFAULT menu.c32/default virt/; /MENU DEFAULT/d' "$tmp/extlinux" > "$tmp/direct"
extlinux_entries virt virt "$tmp/direct"
for change in 's/LABEL kvmnet/LABEL 0/' '/MENU DEFAULT/d' '/INITRD initramfs-virt/d' \
    's/vmlinuz-virt/vmlinuz-lts/' 's/initramfs-kvmnet/initramfs-virt/' \
    's/DEFAULT menu.c32/DEFAULT other.c32/' 's/LINUX vmlinuz-virt/MENU DEFAULT/'; do
    sed "$change" "$tmp/extlinux" > "$tmp/bad"
    if extlinux_entries kvmnet virt "$tmp/bad"; then die "Accepted bad menu: $change"; fi
done
if extlinux_entries virt virt "$tmp/extlinux"; then die 'Accepted wrong default'; fi

# Regenerate and read back the selection twice. Simulate bad output to exercise recovery of the
# generator input.
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L190-L214
# https://man7.org/linux/man-pages/man2/rename.2.html#DESCRIPTION
(
    export PATH="$tmp:$PATH"
    cd "$tmp"
    cat > update-extlinux <<'EOF'
#!/bin/sh
set -eu
echo generated >> extlinux-runs
if grep -qx default=kvmnet config; then
    cp extlinux menu
else
    cp direct menu
fi
EOF
    chmod +x update-extlinux
    printf 'default=virt\n# retained\n  default=lts\noverwrite=1' > config
    printf '# retained\noverwrite=1\ndefault=kvmnet\n' > expected
    extlinux_select kvmnet virt "$tmp/config" "$tmp/menu"
    cmp expected config
    extlinux_select kvmnet virt "$tmp/config" "$tmp/menu"
    cmp expected config
    # A successful trigger already installed the requested menu. A missing fallback
    # still needs regeneration even when the configuration file has not changed.
    # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/syslinux.trigger#L1-L7
    [ "$(cat extlinux-runs)" = generated ] || die 'Repeated a valid Extlinux update'
    cp direct menu
    extlinux_select kvmnet virt "$tmp/config" "$tmp/menu"
    extlinux_entries kvmnet virt menu
    if extlinux_select lts virt "$tmp/config" "$tmp/menu" 2>/dev/null; then
        die 'Accepted a missing Extlinux target'
    fi
    cmp expected config
    extlinux_entries kvmnet virt menu
)

# Vary the generated IDs between upgrades. Verify persistence, preservation of one-shot boots and
# recovery on failed regeneration.
# https://github.com/rhboot/grub2/blob/grub-2.12/util/grub.d/00_header.in#L54-L72
# https://github.com/rhboot/grub2/blob/grub-2.12/util/grub-mkconfig.in#L274-L300
(
    export PATH="$tmp:$PATH"
    lib=$PWD/packaging/common/lib
    sed 's|dir=/boot/grub$|dir=grubdir|; s|hook=/etc/grub.d/|hook=hooks/|
        s|/usr/sbin/kvmnet|./selector|g' \
        packaging/common/lib/boot.sh > "$tmp/boot-test"
    cd "$tmp"
    grep -qx '    dir=grubdir' boot-test
    grep -qx '    hook=hooks/09_kvmnet' boot-test
    . ./boot-test
    mkdir grubdir hooks
    cat > grub-mkconfig <<'EOF'
#!/bin/sh
set -eu
[ "$1" = -o ]
echo "$2" >> grub-runs
{
    if [ -x hooks/09_kvmnet ]; then sh hooks/09_kvmnet; fi
    case "$2" in
        */final) if [ -f fail ]; then exit 1; fi ;;
    esac
    cat grub
} > "$2"
EOF
    chmod +x grub-mkconfig
    cp grub-mkconfig selector
    backup=6.12.10-cloud-amd64
    grub_select "$abi" "$backup"
    grep -Fq "set default='gnulinux-advanced-disk>new-id'" grubdir/grub.cfg
    grep -Fq '${boot_once}' grubdir/grub.cfg
    # An existing live menu can supply the IDs. Repeated selection should leave a
    # complete result alone, but refresh a missing override or a stale stock entry.
    # https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks-loader
    [ "$(wc -l < grub-runs)" -eq 2 ]
    grub_select "$abi" "$backup"
    [ "$(wc -l < grub-runs)" -eq 2 ]
    cp grub grubdir/grub.cfg
    grub_select "$abi" "$backup"
    [ "$(wc -l < grub-runs)" -eq 3 ]
    grep -Fq "set default='gnulinux-advanced-disk>new-id'" grubdir/grub.cfg
    sed 's/new-id/next-id/g; s/6.12.10-/6.12.11-/g' grub > updated
    mv updated grub
    backup=6.12.11-cloud-amd64
    grub_select "$abi" "$backup"
    [ "$(wc -l < grub-runs)" -eq 5 ]
    grep -Fq "set default='gnulinux-advanced-disk>next-id'" grubdir/grub.cfg
    # The override must stay inside the one-shot guard. Seeing both lines in
    # unrelated blocks is insufficient to preserve a grub-reboot request.
    # https://github.com/rhboot/grub2/blob/grub-2.12/util/grub.d/00_header.in#L54-L72
    sed '/boot_once/a\
fi
' grubdir/grub.cfg > split-guard
    if grub_default 'gnulinux-advanced-disk>next-id' split-guard; then die 'Accepted split guard'; fi
    cp hooks/09_kvmnet saved-hook
    cp grubdir/grub.cfg saved-menu
    touch fail
    if grub_select "$backup" "$backup" 2>/dev/null; then die 'Ignored GRUB failure'; fi
    cmp saved-hook hooks/09_kvmnet
    cmp saved-menu grubdir/grub.cfg
    rm fail
    grub_select "$backup" "$backup"
    grep -Fq "set default='gnulinux-advanced-disk>stock-id'" grubdir/grub.cfg
    # A remaining generated hook must not select an entry after dpkg removes the command.
    # https://www.debian.org/doc/debian-policy/ch-files.html#behavior
    rm selector
    [ -z "$(sh hooks/09_kvmnet)" ] || die 'Active override after removal'
    echo unmanaged > hooks/09_kvmnet
    if grub_select "$abi" "$backup" 2>/dev/null; then die 'Overwrote an unmanaged hook'; fi
    grep -qx unmanaged hooks/09_kvmnet
    rm hooks/09_kvmnet
    ln -s ../saved-hook hooks/09_kvmnet
    if grub_select "$abi" "$backup" 2>/dev/null; then die 'Replaced a GRUB symlink'; fi
    [ -L hooks/09_kvmnet ]
)

# Model a changing distribution default. Require explicit read-back and a usable initramfs even
# when early microcode appears first.
# https://github.com/rhboot/grubby/blob/c01b0d5bb182bde35b464d14996acf354a3ada2e/grubby.8#L141-L148
# https://github.com/rhboot/grubby/blob/c01b0d5bb182bde35b464d14996acf354a3ada2e/grubby.8#L175-L199
(
    family=rpm
    check_pair() { :; }
    grubby() {
        case "$1" in
            --info=*)
                version=${1#--info=/boot/vmlinuz-}
                printf 'kernel="/boot/vmlinuz-%s"\n' "$version"
                if [ "$version" = "$bad" ]; then version=wrong; fi
                printf 'initrd="/boot/ucode.img /boot/initramfs-%s.img $tuned_initrd"\n' "$version" ;;
            --set-default=*) echo "${1#--set-default=}" > "$tmp/default" ;;
            --default-kernel)
                if [ "$bad" = readback ]; then echo wrong; else cat "$tmp/default"; fi
                [ "$bad" != partial ] ;;
            *) exit 1 ;;
        esac
    }
    backup=6.12.0-2.el10.x86_64
    echo "/boot/vmlinuz-$backup" > "$tmp/default"
    for bad in "$abi" "$backup"; do
        if (select_kernel "$abi" "$backup") 2>/dev/null; then die 'Accepted wrong BLS initrd'; fi
        [ "$(cat "$tmp/default")" = "/boot/vmlinuz-$backup" ]
    done
    # A failed readback can return the expected path on stdout before failing.
    # https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_09_01_03
    for bad in readback partial; do
        if (select_kernel "$abi" "$backup") 2>/dev/null; then die 'Ignored invalid BLS default'; fi
    done
    bad=
    select_kernel "$abi" "$backup"
    [ "$(cat "$tmp/default")" = "/boot/vmlinuz-$abi" ]
    select_kernel "$backup" "$backup"
    [ "$(cat "$tmp/default")" = "/boot/vmlinuz-$backup" ]
)

# Exercise the image scriptlets with private paths. RPM continues after a failed posttrans,
# even if the native plugin already created a BLS entry. Never call a host boot tool here.
# https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#EXIT_STATUS
# https://man7.org/linux/man-pages/man8/kernel-install.8.html#DESCRIPTION
(
    dir="$tmp/registration"
    mkdir -p "$dir/boot" "$dir/modules/$abi" "$dir/pending"
    # Undo RPM's percent quoting and redirect every live boot or policy lookup.
    # https://rpm.org/docs/6.1.x/man/rpm-macros.7#EXPANSION
    for stage in post posttrans preun; do
        sed -n "/^%$stage -n kvmnet-image-/,/^%/{
            /^%/d
            /^#/d
            s|%{abi}|$abi|g
            s|%%|%|g
            s|uname -r|cat running|g
            s|/etc/machine-id|machine-id|g
            s|/etc/kvmnet/selected|selected|g
            s|/boot/|boot/|g
            s|/var/lib/rpm-state|pending|g
            s|/usr/lib/modules/|modules/|g
            p
        }" packaging/rpm/kvmnet.spec.in > "$dir/$stage"
    done
    cd "$dir"
    export PATH="$PWD:$PATH"
    echo machine > machine-id
    echo image > boot/stock
    echo boot/stock > default
    echo image > "boot/vmlinuz-$abi"
    cat > grubby <<'EOF'
#!/bin/sh
case "$1" in
    --default-kernel)
        cat default && [ ! -e bad-default ] || exit 1
        [ ! -e bad-promotion ] || grep -qx boot/stock default ;;
    --set-default=*) echo "${1#*=}" > default ;;
    --info=*)
        if [ -e wrong-image ]; then echo 'kernel=boot/wrong'; else echo "kernel=${1#*=}"; fi
        [ ! -e bad-info ] ;;
    *) exit 1 ;;
esac
EOF
    cat > grub2-editenv <<'EOF'
#!/bin/sh
case "$2" in
    list) cat environment && [ ! -e bad-env ] ;;
    unset) [ "$3" = tmp_saved_entry ] && echo cleared > environment ;;
    *) exit 1 ;;
esac
EOF
    # Model 20-grub's pending promotion and a late failure after 95-set-boot-entry.
    # Reject a source next to an unrelated initrd just as our dracut guard requires.
    # https://mirrors.kernel.org/fedora/releases/44/Everything/x86_64/os/Packages/g/grub2-common-2.12-56.fc44.noarch.rpm
    # https://mirrors.kernel.org/fedora/releases/44/Everything/x86_64/os/Packages/d/dracut-108-6.fc44.x86_64.rpm
    cat > kernel-install <<'EOF'
#!/bin/sh
set -eu
case "$1" in
    --help) cat help ;;
    remove) echo "$*" > removal ;;
    add)
        [ -s "$3" ] && [ ! -f "${3%/*}/initrd" ] || exit 2
        echo index > "modules/$2/modules.dep"
        echo ramdisk > "boot/initramfs-$2.img"
        echo "boot/vmlinuz-$2" > default
        [ ! -e fail ] || exit 19 ;;
    *) exit 1 ;;
esac
EOF
    chmod +x grubby grub2-editenv kernel-install
    sh post
    echo "tmp_saved_entry=machine-$abi" > environment
    touch fail
    status=0
    sh posttrans || status=$?
    [ "$status" -eq 19 ] || die 'Lost the kernel-install failure'
    [ -e "pending/kvmnet-$abi" ] && grep -qx cleared environment && grep -qx boot/stock default ||
        die 'Failed registration left the image selectable'
    rm fail
    echo unrelated > boot/initrd
    echo tmp_saved_entry=other > environment
    # A failed reader can emit a plausible record. Neither a failed query nor a
    # different image may release the pending marker before a successful retry.
    # https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#EXIT_STATUS
    # https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_09_02_01
    for fault in bad-promotion bad-env bad-info wrong-image; do
        touch "$fault"
        if sh posttrans; then die "Accepted $fault during registration"; fi
        [ -e "pending/kvmnet-$abi" ] && grep -qx boot/stock default || die "Released $fault"
        rm "$fault"
    done
    sh posttrans
    [ ! -e "pending/kvmnet-$abi" ] && grep -qx tmp_saved_entry=other environment &&
        grep -qx unrelated boot/initrd && grep -qx boot/stock default ||
        die 'Registration changed an unrelated boot setting'

    # The two option spellings are from the Rocky 9 and Fedora 44 preun scripts.
    # https://dl.rockylinux.org/pub/rocky/9/BaseOS/x86_64/os/Packages/k/kernel-core-5.14.0-741.38.1.el9_9.x86_64.rpm
    # https://mirrors.kernel.org/fedora/releases/44/Everything/x86_64/os/Packages/k/kernel-core-6.19.10-300.fc44.x86_64.rpm
    echo "$abi" > running
    sh preun 1
    if sh preun 0 2>/dev/null; then die 'Removed the running kernel'; fi
    [ ! -e removal ]
    # A failed tracker erase does not stop the image erase in the same transaction.
    # Simulate a running vendor kernel with our image still selected for next boot.
    # https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#EXIT_STATUS
    rm running
    if sh preun 0 2>/dev/null; then die 'Removed an unknown running kernel'; fi
    echo "$abi" > selected
    echo stock > running
    echo old > help
    echo "boot/vmlinuz-$abi" > default
    if sh preun 0 2>/dev/null; then die 'Removed the default after failed restore'; fi
    echo boot/stock > default
    touch bad-default
    if sh preun 0; then die 'Ignored a failed default query'; fi
    rm bad-default help selected
    if sh preun 0 2>/dev/null; then die 'Ignored a failed kernel-install query'; fi
    [ ! -e removal ] || die 'Called kernel-install remove before checking the default'
    for help in '--entry-type type1' '--entry-type=type1' old; do
        echo "$help" > help
        sh preun 0
        expected="remove $abi"
        if [ "$help" != old ]; then expected="$expected --entry-type type1"; fi
        grep -Fxq "$expected" removal
    done
)

# Record the invocation sequence at each native hook boundary. An inactive policy and unrelated
# package events must not select an image.
# https://manpages.debian.org/trixie/dpkg/dpkg-trigger.1.en.html#OPTIONS
# https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#Transaction_scripts
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk.8.scd#L452-L461
(
    mkdir "$tmp/events"
    for script in deb/refresh deb/select rpm/refresh apk/refresh; do
        sed 's|/etc/kvmnet/|./|g; s|/usr/sbin/kvmnet|./kvmnet|g
            s|/etc/kernel/postinst.d/|./|g
            s|/usr/share/kernel/kvmnet/kernel.release|./abi|g
            s|/usr/lib/kvmnet/abi|./abi|g; s|/var/lib/rpm-state/|./|g' \
            "packaging/$script" > "$tmp/events/${script%/*}-${script#*/}"
    done
    cd "$tmp/events"
    printf '%s\n' '#!/bin/sh' 'echo "trigger $*" >> trace' > dpkg-trigger
    printf '%s\n' '#!/bin/sh' 'echo "run $*" >> trace' > kvmnet
    chmod +x dpkg-trigger kvmnet
    export PATH="$PWD:$PATH" DPKG_MAINTSCRIPT_PACKAGE=linux-image-test
    sh deb-refresh vendor
    sh rpm-refresh add vendor
    sh apk-refresh pre-commit
    sh apk-refresh post-commit
    [ "$(cat trace)" = 'run configure apk' ] || die 'Missed first apk install'
    rm trace
    echo "$abi" > abi
    echo apk > family
    sh apk-refresh post-commit
    [ ! -e trace ] || die 'Reactivated Alpine after restore'
    # The same ABI can have a failed initramfs rebuild. The selector, which can
    # check package status, decides whether any boot changes are necessary.
    # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L39-L46
    cp abi selected
    sh apk-refresh post-commit
    [ "$(cat trace)" = 'run configure apk' ] || die 'Skipped Alpine trigger checks'
    rm trace
    echo deb > family
    sh deb-refresh "$abi"
    # No selection while the image is registering, including a vendor add in that
    # transaction. Only the completed project tracker can start selection then.
    # https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#Transaction_scripts
    sh rpm-refresh remove vendor
    sh rpm-refresh add "$abi"
    touch "kvmnet-$abi"
    sh rpm-refresh add vendor
    rm "kvmnet-$abi"
    [ ! -e trace ] || die 'Unexpected boot selection'
    echo changed > abi
    sh apk-refresh post-commit
    sh deb-refresh vendor
    sh deb-select configure
    sh deb-select triggered kvmnet-select
    sh rpm-refresh add vendor
    # After restore only the recorded distribution remains. Neither invocation may force
    # the project selection. The trigger must still run after zz-update-grub.
    # https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks-loader
    rm selected
    sh deb-refresh vendor
    unset DPKG_MAINTSCRIPT_PACKAGE
    sh deb-refresh vendor
    [ "$(cat trace)" = 'run configure apk
trigger --no-await kvmnet-select
trigger --no-await kvmnet-select
run configure deb
run select
trigger --no-await kvmnet-select
run configure deb' ] || die 'Unexpected trigger sequence'
)

# Model the old package index before unpack. Only an unchanged ordinary hook
# may move. After an abort the same input must be safe to upgrade again.
# https://github.com/guillemj/dpkg/blob/1.22.22/src/main/configure.c#L426-L460
# https://manpages.debian.org/trixie/dpkg/dpkg-maintscript-helper.1.en.html#Removing_a_conffile
(
    dir="$tmp/transition"
    mkdir -p "$dir/etc/kernel/postinst.d"
    for script in preinst postrm select; do
        sed 's|/etc/|etc/|g; s|/boot/|boot/|g; s|^cd /$|cd .|' \
            "packaging/deb/$script" > "$dir/$script"
    done
    cd "$dir"
    export PATH="$PWD:$PATH" DPKG_MAINTSCRIPT_PACKAGE=luft-linux-bbrv3-server
    printf '%s\n' '#!/bin/sh' 'echo 0:0:755:1' > stat
    printf '%s\n' '#!/bin/sh' 'echo "${diversion:-}"' > dpkg-divert
    printf '%s\n' '#!/bin/sh' 'exit 0' > dpkg-trigger
    cat > dpkg-query <<'EOF'
#!/bin/sh
case "$1" in
    -W) cat conffiles ;;
    --control-show) cat md5sums && [ ! -e bad-index ] ;;
    *) exit 1 ;;
esac
EOF
    chmod +x stat dpkg-query dpkg-divert dpkg-trigger
    hook=etc/kernel/postinst.d/kvmnet
    echo original > "$hook"
    md5sum "$hook" > md5sums
    touch conffiles
    sh preinst install
    [ -e "$hook" ] || die 'Moved hook on fresh install'
    diversion=LOCAL sh preinst upgrade
    [ -e "$hook" ] || die 'Moved diverted hook'
    echo "$hook" > conffiles
    sh preinst upgrade
    [ -e "$hook" ] || die 'Moved dpkg conffile'
    echo edited > "$hook"
    : > conffiles
    sh preinst upgrade
    [ "$(cat "$hook")" = edited ] && [ ! -e "$hook.dpkg-remove" ] || die 'Moved local hook'
    echo original > "$hook"
    # A matching partial read cannot authorize moving an administrator's hook.
    # https://manpages.debian.org/trixie/dpkg/dpkg-query.1.en.html#EXIT_STATUS
    touch bad-index
    sh preinst upgrade
    [ -e "$hook" ] && [ ! -e "$hook.dpkg-remove" ] || die 'Used an incomplete dpkg file index'
    rm bad-index
    sh preinst upgrade
    [ ! -e "$hook" ] && [ -s "$hook.dpkg-remove" ] || die 'Missed ordinary hook'
    sh postrm abort-upgrade
    [ "$(cat "$hook")" = original ] || die 'Lost the previous hook on abort'
    sh preinst upgrade
    # A purge directly after unpack bypasses configure, including its cleanup.
    # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-removedetails
    sh postrm purge
    [ ! -e "$hook.dpkg-remove" ] || die 'Stale hook after interrupted upgrade'
    echo original > "$hook"
    sh preinst upgrade
    echo current > "$hook"
    sh select configure
    [ "$(cat "$hook")" = current ] && [ ! -e "$hook.dpkg-remove" ] || die 'Stale hook'
)

# Exercise final removal on disposable paths. All helpers have already disappeared when
# dpkg or apk runs the corresponding post-removal script. RPM preun still has its selector.
# https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-removedetails
# https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#Package_scripts
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/database.c#L3224-L3236
(
    dir="$tmp/removal"
    mkdir -p "$dir/etc/grub.d" "$dir/etc/kvmnet" "$dir/boot/grub"
    sed 's|/etc/|./etc/|g; s|/boot/|./boot/|g' packaging/deb/postrm > "$dir/deb"
    sed 's|/etc/|./etc/|g; s|/boot/|./boot/|g' packaging/apk/post-deinstall > "$dir/apk"
    sed -n '/^%preun$/,/^%preun -n /{
        /^%/d
        s|/etc/|./etc/|g; s|/usr/sbin/kvmnet|./selector|g
        p
    }' packaging/rpm/kvmnet.spec.in > "$dir/rpm"
    cd "$dir"
    export PATH="$PWD:$PATH"
    printf '%s\n' '#!/bin/sh' 'echo refreshed > trace' > update-grub
    printf '%s\n' '#!/bin/sh' 'echo direct > trace' > grub-mkconfig
    printf '%s\n' '#!/bin/sh' 'cat default' > grubby
    printf '%s\n' '#!/bin/sh' 'echo "$1" > trace' > selector
    chmod +x update-grub grub-mkconfig grubby selector
    hook=etc/grub.d/09_kvmnet
    touch etc/kvmnet/local
    record() {
        echo "$1" > etc/kvmnet/family
        echo "$2" > etc/kvmnet/original
        echo "$abi" > etc/kvmnet/selected
    }

    # Keep configuration on remove, refresh the menu once and purge only known files.
    # https://www.debian.org/doc/debian-policy/ch-files.html#behavior
    record deb 6.12.9-cloud-amd64
    echo '# Managed by kvmnet' > "$hook"
    echo previous > boot/grub/grub.cfg
    sh deb upgrade
    [ ! -e trace ]
    sh deb remove
    [ "$(cat trace)" = refreshed ] && [ -e "$hook" ] && [ -s etc/kvmnet/original ] ||
        die 'Lost Debian configuration before purge'
    rm trace
    sh deb purge
    sh deb purge
    [ ! -e trace ] && [ ! -e "$hook" ] && [ ! -e etc/kvmnet/family ] || die 'Failed Debian purge'
    # Limit PATH to the fixture when emulating grub-common without grub2-common.
    # https://manpages.debian.org/trixie/grub2-common/update-grub.8.en.html#DESCRIPTION
    rm update-grub
    ln -s /bin/grep grep
    echo '# Managed by kvmnet' > "$hook"
    PATH="$PWD" /bin/sh deb remove
    [ "$(cat trace)" = direct ]
    rm trace grep
    echo local > "$hook"
    sh deb purge
    grep -qx local "$hook"

    # The last RPM instance releases only the default it actually selected.
    # https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#Package_scripts
    record rpm 6.12.0-1.el10.x86_64
    echo "/boot/vmlinuz-$abi" > default
    sh rpm 1
    [ -s etc/kvmnet/selected ] && [ ! -e trace ] || die 'Released the default on upgrade'
    # An empty response does not establish a local override.
    # https://github.com/rhboot/grubby/blob/c01b0d5bb182bde35b464d14996acf354a3ada2e/grubby.8#L175-L176
    : > default
    if sh rpm 0; then die 'Erased the tracker with no readable default'; fi
    [ -s etc/kvmnet/selected ] && [ ! -e trace ] || die 'Dropped an unresolved default'
    echo "/boot/vmlinuz-$abi" > default
    sh rpm 0
    [ "$(cat trace)" = restore ] && [ ! -e etc/kvmnet/selected ] || die 'Lost RPM fallback'
    rm trace
    record rpm 6.12.0-1.el10.x86_64
    echo /boot/local > default
    sh rpm 0
    [ ! -e trace ] && [ ! -e etc/kvmnet/original ] || die 'Changed a local BLS default'

    # The /boot trigger reads the corrected Extlinux input. Preserve a local override and
    # never follow a link in place of the managed GRUB hook.
    # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/syslinux.trigger#L1-L7
    # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/grub/grub.trigger#L1-L7
    record apk 6.18.2-0-virt
    echo image > boot/vmlinuz-virt
    echo initramfs > boot/initramfs-virt
    printf '%s\n' 'default=kvmnet' 'timeout=7' > etc/update-extlinux.conf
    sh apk 1-r0
    grep -qx default=virt etc/update-extlinux.conf
    grep -qx timeout=7 etc/update-extlinux.conf
    grep -qx local "$hook"
    record apk 6.18.2-0-lts
    rm "$hook"
    echo '# Managed by kvmnet' > etc/local-hook
    ln -s ../local-hook "$hook"
    sh apk 2-r0
    grep -qx default=virt etc/update-extlinux.conf
    [ -L "$hook" ] && [ -f etc/kvmnet/local ] && [ ! -e etc/kvmnet/family ] ||
        die 'Incorrect cleanup of administrator files'
)

# Exclude unrelated flavours and prereleases even when they have a higher version.
# https://kernel-team.pages.debian.net/kernel-handbook/ch-packaging.html#s-arch-dep
# https://manpages.debian.org/trixie/dpkg-dev/deb-version.7.en.html#DESCRIPTION
# BusyBox may resolve its own dpkg applet. Simulate just the single comparison used for
# these numeric fixtures, and reject any request to modify packages.
# https://github.com/mirror/busybox/blob/371fe9f71d445d18be28c82a2a6d82115c8af19d/shell/Config.src#L118-L132
# https://manpages.debian.org/trixie/dpkg/dpkg.1.en.html#compare
dpkg() {
    [ "$1" = --compare-versions ] && [ "$3" = gt ] || die 'Unexpected dpkg invocation'
    [ "$2" = 6.12.10-cloud-amd64 ] && [ "$4" = 6.12.9-cloud-amd64 ]
}
family=deb
original=6.12.9-cloud-amd64
installed="7.3.9-123-luft-linux-bbrv3-server-9876543210ab
$abi
7.3.10-189-luft-linux-bbrv3-server-ffffffffffff
7.3.10-188-luft-linux-bbrv3-server-invalid
6.12.9-cloud-amd64
6.12.10-cloud-amd64
6.12.19-amd64
7.2.3-rt-cloud-amd64
6.13.0-rc3-cloud-amd64"
fallback=$(printf '%s\n' "$installed" | vendor_versions | newest)
[ "$fallback" = 6.12.10-cloud-amd64 ]
if (original=custom; printf '%s\n' "$installed" | vendor_versions | newest); then die 'Guessed flavour'; fi

[ "$(deb_flavour 6.12.57+deb13-cloud-amd64)" = cloud-amd64 ]
[ "$(deb_flavour 6.8.0-55-generic)" = generic ]
[ "$(deb_flavour 6.1.0-31-rt-amd64)" = unknown ]
# The unsigned marker is part of the package name only. Keep the ABI used by uname and
# vmlinuz, ignoring residual configuration, unconfigured images and other flavours.
# https://salsa.debian.org/kernel-team/linux/-/blob/debian/6.12.118-1/debian/templates/image-unsigned.control.in#L1
# https://documentation.ubuntu.com/kernel/how-to/develop-customise/build-kernel/#build-the-kernel
# https://manpages.debian.org/trixie/dpkg/dpkg-query.1.en.html#OPTIONS
(
    mkdir "$tmp/deb"
    cd "$tmp/deb"
    export PATH="$PWD:$PATH"
    cat > dpkg-query <<'EOF'
#!/bin/sh
echo 'installed linux-image-6.12.118+deb13-cloud-amd64-unsigned'
echo 'installed linux-image-unsigned-6.8.0-55-generic'
echo 'installed linux-image-6.12.119+deb13-arm64'
echo 'config-files linux-image-6.12.119+deb13-cloud-amd64-unsigned'
echo 'unpacked linux-image-unsigned-6.8.0-56-generic'
echo 'installed linux-image-unsigned-6.8.0-56-generic-dbgsym'
test ! -e failed
EOF
    chmod +x dpkg-query
    images=$(kernels)
    for original in 6.12.118+deb13-cloud-amd64 6.8.0-55-generic 6.12.119+deb13-arm64; do
        [ "$(printf '%s\n' "$images" | vendor_versions)" = "$original" ] ||
            die "Incorrect vendor ABI for $original"
    done
    # A failed query can still write records. Never select from a partial inventory.
    # https://manpages.debian.org/trixie/dpkg/dpkg-query.1.en.html#EXIT_STATUS
    touch failed
    if kernels >/dev/null; then die 'Ignored dpkg-query failure'; fi
)
# The newest kernel-core candidate must match the local architecture.
# https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
family=rpm
original=6.12.0-1.el10.x86_64
uname() { echo x86_64; }
vendor=$(printf '%s\n' 6.12.0-12.el10.x86_64 6.12.0-9.el10.x86_64 6.13.0-1.el10.aarch64 |
    vendor_versions | newest)
[ "$vendor" = 6.12.0-12.el10.x86_64 ]
# A partial sort, a failed architecture query or a fatal dpkg comparison must
# not promote whichever release happened to be seen first.
# https://manpages.debian.org/trixie/dpkg/dpkg.1.en.html#EXIT_STATUS
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Pipelines
(
    uname() { echo x86_64; return 1; }
    if echo "$vendor" | vendor_versions; then die 'Ignored failed uname'; fi
    sort() { cat; return 2; }
    if printf '%s\n' "$vendor" "$original" | newest; then die 'Ignored failed sort'; fi
    family=deb
    dpkg() { return 2; }
    if printf '%s\n' 6.12.1-amd64 6.12.2-amd64 | newest; then die 'Ignored failed dpkg'; fi
)
# Keep Alpine on the recorded flavour when more than one distribution kernel is installed.
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-info.8.scd#L42-L46
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/linux-lts/APKBUILD#L1-L20
family=apk
original=6.18.2-0-virt
[ "$(printf '%s\n' lts virt | vendor_versions | newest)" = virt ]

# Use shell functions for commands that BusyBox may resolve internally. Redirect package state and
# boot paths to fixture files before running the command.
# https://github.com/mirror/busybox/blob/371fe9f71d445d18be28c82a2a6d82115c8af19d/shell/Config.src#L118-L132
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#dot
cat > "$tmp/kvmnet" <<'EOF'
id() { echo 0; }
uname() {
    if [ "$1" != -r ]; then echo x86_64
    elif [ -f running ]; then cat running
    else cat abi
    fi
}
df() { echo header; echo "disk 1 1 999999"; }
rpm() { ./rpm "$@"; }
modprobe() { ./modprobe "$@"; }
modinfo() { ./modinfo "$@"; }
EOF
cp "$tmp/kvmnet" "$tmp/preflight"
# Run both first-install entry points against the same private boot and DKMS state.
# dpkg uses install/upgrade. RPM passes the instance count after installation.
# https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-unpackphase
# https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#SCRIPTS
cp "$tmp/kvmnet" "$tmp/package-preflight"
sed 's|/etc/kvmnet/|./|g; s|/boot/vmlinuz-|./boot/vmlinuz-|g; s|/proc/vz|./vz|g
    s|/etc/fstab|./fstab|g; s|/sys/firmware/|./firmware/|g; s|/proc/mounts|./mounts|g
    s|/var/lib/dkms|./dkms-db|g; s|/\.dockerenv|./.dockerenv|g' \
    packaging/common/preflight >> "$tmp/package-preflight"
sed 's|^lib=/usr/lib/kvmnet$|lib=.|; s|^state=/etc/kvmnet$|state=.|; s|/etc/grub.d/|./|g
    s|/usr/share/kvmnet/|./|g; s|/boot/vmlinuz-|./boot/vmlinuz-|g
    s|/etc/fstab|./fstab|g; s|/sys/firmware/|./firmware/|g; s|/proc/mounts|./mounts|g; s|/proc/vz|./vz|g
    s|/var/lib/dkms|./dkms-db|g; s|/\.dockerenv|./.dockerenv|g
    s|/usr/share/kernel/kvmnet/kernel.release|./abi|g' packaging/common/kvmnet >> "$tmp/kvmnet"
grep -qxF 'lib=.' "$tmp/kvmnet"
grep -qxF 'state=.' "$tmp/kvmnet"
cp packaging/common/lib/fallback.sh "$tmp"
# Stop preflight before networking. Check the fallback and native trigger before any install.
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L1-L10
sed 's|^state=/etc/kvmnet$|state=.|; s|/usr/share/kvmnet/|./|g
    s|/boot/[^*]|.&|g; s| /boot ]| ./boot ]|g; s|/etc/|./|g; s|/proc/|./|g; s|/sys/|./|g
    s|/var/lib/dkms|./dkms-db|g; s|/\.dockerenv|./.dockerenv|g' setup/install.sh >> "$tmp/preflight"
sed 's|/boot/|./boot/|g; s|/lib/modules/|./modules/|g' packaging/common/lib/boot.sh > "$tmp/apk-boot.sh"
(
    cd "$tmp"
    export PATH="$tmp:$PATH"
    echo apk > family
    echo "$abi-kvmnet" > abi

    printf '%s\n' '#!/bin/sh' 'exit 0' > dkms
    printf '%s\n' '#!/bin/sh' 'exit 75' > curl
    chmod +x dkms curl
    cp apk-boot.sh boot.sh
    mkdir boot
    echo ID=alpine > os-release
    echo 'disk / ext4 rw 0 0' > mounts
    echo default=virt > update-extlinux.conf
    touch fstab
    cat > apk <<'EOF'
#!/bin/sh
case "$*" in
    --version) echo 'apk-tools 3.0' ;;
    'info -e linux-virt'|'info -e linux-lts') test -f "$3" ;;
    'query --installed --fields status '*)
        if [ -e "broken-$5" ]; then echo 'Status: installed broken-script'; else echo 'Status: installed'; fi
        [ ! -e "failed-$5" ] ;;
    *)
        echo "$*" >> calls
        exit 1 ;;
esac
EOF
    chmod +x apk
    preflight() {
        status=0
        sh preflight https://repo.invalid "$(printf '%064d' 0)" || status=$?
        [ "$status" = 75 ]
    }
    touch linux-lts
    echo image > boot/vmlinuz-lts
    echo initrd > boot/initramfs-lts
    mv family saved-family
    echo 6.18.2-0-lts > abi
    # An empty successful DKMS status is normal. Empty output from a failed probe must
    # stop the standalone installer before curl and native first setup before menu changes.
    # https://manpages.debian.org/trixie/dkms/dkms.8.en.html#ACTIONS
    # https://man7.org/linux/man-pages/man1/find.1p.html#EXIT_STATUS
    mkdir dkms-db
    echo image > boot/vmlinuz-6.18.2-0-lts
    mv dkms dkms-ok
    # Check a separate /boot before using a missing image to skip preflight.
    # Repeat with an existing policy to cover new ABI installs during upgrades.
    # https://man7.org/linux/man-pages/man5/fstab.5.html#DESCRIPTION
    echo 'disk /boot/ ext4 defaults 0 2' > fstab
    mv boot/vmlinuz-6.18.2-0-lts saved-image
    for arg in install 1 upgrade 2; do
        if sh package-preflight "$arg" 2>/dev/null; then die "Ignored missing boot mount on $arg"; fi
    done
    sh package-preflight abort-upgrade
    if preflight 2>/dev/null; then die 'Installer ignored missing boot mount'; fi
    mv saved-image boot/vmlinuz-6.18.2-0-lts
    echo 'disk /boot ext4 rw 0 0' >> mounts
    sh package-preflight install
    echo '# /boot ext4 defaults 0 2' > fstab
    echo 'disk / ext4 rw 0 0' > mounts
    # Match the real efivarfs layout including truncated variables.
    # https://docs.kernel.org/filesystems/efivarfs.html#efivarfs-a-u-efi-variable-filesystem
    mkdir -p firmware/efi/efivars
    variable=firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c
    for value in '' '\001' '\002'; do
        printf 'attr%b' "$value" > "$variable"
        if sh package-preflight 1 2>/dev/null; then die 'Accepted unsigned image on EFI'; fi
        if preflight 2>/dev/null; then die 'Installer ignored EFI state'; fi
    done
    printf 'attr\000' > "$variable"
    sh package-preflight 1
    preflight
    rm "$variable"
    rmdir firmware/efi/efivars firmware/efi
    for probe in dkms find; do
        printf '%s\n' '#!/bin/sh' 'exit 2' > "$probe"
        chmod +x "$probe"
        if sh preflight https://repo.invalid "$(printf '%064d' 0)" 2>error; then
            die "Installer ignored failed $probe"
        fi
        grep -Fq 'Cannot inspect DKMS' error || die "Installer continued after failed $probe"
        for arg in install 1; do
            if sh package-preflight "$arg" 2>error; then die "First install ignored failed $probe"; fi
            grep -Fq 'Cannot inspect DKMS' error || die "First install continued after failed $probe"
        done
        if sh kvmnet configure apk 2>error; then die "Boot policy ignored failed $probe"; fi
        grep -Fq 'Cannot inspect DKMS' error || die "Boot policy continued after failed $probe"
        [ ! -e family ] && [ ! -e selected ] || die 'Recorded policy after failed DKMS probe'
        rm "$probe"
        if [ "$probe" = dkms ]; then mv dkms-ok dkms; fi
    done
    # A source can be registered without a built module or a regular dkms.conf in
    # the registry. The presence of the DKMS executable alone must not block install.
    # https://manpages.debian.org/trixie/dkms/dkms.8.en.html#ACTIONS
    for arg in install 1; do
        sh package-preflight "$arg"
        touch dkms-db/dkms.conf
        if sh package-preflight "$arg" 2>error; then die 'Missed a DKMS config'; fi
        grep -Fq dkms-db/dkms.conf error || die 'Missing DKMS configuration path'
        rm dkms-db/dkms.conf
    done
    printf '%s\n' '#!/bin/sh' 'echo "example/1: added"' > dkms
    for arg in install 1; do
        if sh package-preflight "$arg" 2>error; then die 'Missed a registered source'; fi
        grep -Fq 'example/1: added' error || die 'Missing DKMS module status'
    done
    # A new image package can be an install on a host with a recorded selection or
    # an intentional restore. Both must retain the existing upgrade behaviour.
    # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#summary-of-ways-maintainer-scripts-are-called
    # https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#SCRIPTS
    sh package-preflight upgrade 1 2
    sh package-preflight 2
    for arg in install 1; do
        echo policy > family
        sh package-preflight "$arg"
        rm family
        touch .dockerenv
        sh package-preflight "$arg"
        rm .dockerenv
    done
    rm boot/vmlinuz-6.18.2-0-lts
    sh package-preflight install
    sh package-preflight 1
    printf '%s\n' '#!/bin/sh' 'exit 0' > dkms
    rmdir dkms-db
    preflight
    echo "$original" > abi
    if preflight 2>/dev/null; then die 'Accepted the wrong Alpine flavour'; fi
    touch linux-virt
    echo image > boot/vmlinuz-virt
    if preflight 2>/dev/null; then die 'Accepted a missing initramfs'; fi
    echo initrd > boot/initramfs-virt
    preflight
    mv saved-family family
    echo "$original" > original
    echo 6.18.2-0-lts > abi
    : > boot/initramfs-virt
    if preflight 2>/dev/null; then die 'Switched the recorded fallback to lts'; fi
    echo initrd > boot/initramfs-virt
    echo "$abi-kvmnet" > abi
    : > calls
    for file in linux-virt boot/vmlinuz-virt boot/initramfs-virt; do
        mv "$file" saved
        if preflight 2>/dev/null; then die "Reinstalled without $file"; fi
        mv saved "$file"
    done
    mkdir mkinitfs
    echo 'disable_trigger=YES' > mkinitfs/mkinitfs.conf
    if preflight 2>/dev/null; then die 'Installed with mkinitfs disabled'; fi
    echo 'features="base virtio"' > mkinitfs/mkinitfs.conf
    [ ! -s calls ] || die 'Updated before checking the Alpine fallback'
    preflight
    echo image > boot/vmlinuz-kvmnet
    echo previous > boot/initramfs-kvmnet
    cp abi selected
    echo new-kvmnet > abi
    # The stable filename can survive a failed upgrade. Test both a missing suffix and
    # a broken package before allowing the new image to replace the fallback.
    # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L39-L46
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-query.8.scd#L114-L123
    echo 'select_kernel() { check_pair "$1"; check_pair "$2"; echo "$*" > menu-target; }' >> boot.sh
    if sh kvmnet configure apk 2>/dev/null; then die 'Accepted the old initramfs'; fi
    [ "$(cat menu-target)" = 'virt virt' ] && [ "$(cat selected)" = virt ] || die 'Lost fallback'
    mkdir -p modules/new-kvmnet
    echo '-kvmnet' > modules/new-kvmnet/initramfs-suffix
    cp abi selected
    # Rebuild the same ABI. A healthy post-commit leaves a local menu alone.
    # A failed trigger or query must switch to the intact vendor pair until repair.
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/commit.c#L500-L511
    # https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_09_01_03
    for fault in broken-mkinitfs broken-luft-linux-bbrv3-server failed-mkinitfs; do
        echo local > menu-target
        sh kvmnet configure apk
        grep -qx local menu-target || die 'Rewrote a healthy same-ABI menu'
        touch "$fault"
        if sh kvmnet configure apk 2>/dev/null; then die "Ignored $fault"; fi
        [ "$(cat menu-target)" = 'virt virt' ] && [ "$(cat selected)" = virt ] || die 'Lost fallback'
        rm "$fault"
        # A disabled trigger can clear the error without touching the old suffix
        # or archive. Fix the times explicitly so the test needs no timer sleeps.
        # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L3-L9
        # https://man7.org/linux/man-pages/man1/touch.1p.html#OPTIONS
        suffix=modules/new-kvmnet/initramfs-suffix
        touch -t 202501010000 "$suffix" selected
        if sh kvmnet configure apk 2>/dev/null; then die 'Accepted an ambiguous repair'; fi
        touch -t 202501010001 selected
        if sh kvmnet select 2>/dev/null; then die 'Selected a stale initramfs'; fi
        grep -qx virt selected && grep -qx 'virt virt' menu-target || die 'Lost the recovery target'
        # A second failed rebuild writes another suffix. Its timestamp cannot
        # authorize a later skipped repair, even after the error flag disappears.
        # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L39-L46
        touch -t 202501010002 "$suffix"
        touch broken-mkinitfs
        if sh kvmnet configure apk 2>/dev/null; then die 'Accepted a second failed rebuild'; fi
        rm broken-mkinitfs
        if sh kvmnet configure apk 2>/dev/null; then die 'Reused a failed trigger timestamp'; fi
        touch -t 202501010001 selected
        sh kvmnet configure apk
        [ "$(cat menu-target)" = 'kvmnet virt' ] && cmp abi selected || die 'Failed to reselect'
    done
    # Never advertise a broken vendor package as the recovery target. A manual
    # restore, once successful, stays in effect even after the project recovers.
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-query.8.scd#L114-L123
    touch broken-mkinitfs broken-linux-virt
    if sh kvmnet configure apk 2>/dev/null; then die 'Accepted a broken backup'; fi
    [ "$(cat menu-target)" = 'kvmnet virt' ] && cmp abi selected || die 'Lost the previous choice'
    rm broken-linux-virt
    sh kvmnet restore >/dev/null
    rm broken-mkinitfs
    sh kvmnet configure apk
    [ ! -e selected ] && grep -qx 'virt virt' menu-target || die 'Undid an explicit restore'
    sh kvmnet select
    cmp abi selected || die 'Ignored an explicit Alpine selection'

    # A package hook may query the installed system. Trap attempts to start another update.
    # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-mscriptsinstact
    # https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#Transaction_scripts
    echo "$abi" > abi
    echo 'select_kernel() { test "$1" = "$(cat abi)"; }' > boot.sh
    printf '%s\n' '#!/bin/sh' 'echo "installed linux-image-$(cat abi)"' \
        'echo "installed linux-image-6.12.9-cloud-amd64"' > dpkg-query
    printf '%s\n' '#!/bin/sh' 'case "$1" in' \
        '-q) echo 6.12.0-1.el10.x86_64 ;; *) exit 1 ;; esac' > rpm
    printf '%s\n' '#!/bin/sh' 'echo "$*" >> calls' > apt-get
    cp apt-get dnf
    # Model dependency resolution against a specific installed release. Reject a missing module,
    # wrong version or mismatched tracker before boot selection.
    # https://manpages.debian.org/trixie/kmod/modprobe.8.en.html#OPTIONS
    # https://manpages.debian.org/trixie/kmod/modinfo.8.en.html#OPTIONS
    cat > modprobe <<'EOF'
#!/bin/sh
test "$1 $2 $3" = "-S $(cat abi) --show-depends" || exit 1
case "$4" in
    nvidia_uvm) test -f nvidia-version ;;
    amdgpu) test -f amdgpu-abi && test ! -e missing-dep ;;
    *) exit 1 ;;
esac
EOF
    cat > modinfo <<'EOF'
#!/bin/sh
test "$1 $2 $3" = "-k $(cat abi) -F" || exit 1
case "$4:$5" in
    version:nvidia|version:nvidia_uvm) cat module-version ;;
    intree:amdgpu) cat intree ;;
    *) exit 1 ;;
esac
test ! -e "failed-$5"
EOF
    chmod +x dpkg-query rpm apt-get dnf modprobe modinfo
    # A failing loader must keep the old recorded selection. Subsequent transactions must
    # respect a successful restore and permit an explicit selection again.
    # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-idempotency
    # https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#Transaction_scripts
    for format in deb rpm; do
        if [ "$format" = deb ]; then stock=6.12.9-cloud-amd64; else stock=6.12.0-1.el10.x86_64; fi
        rm -f family original selected menu-target
        echo "$stock" > running
        echo image > "boot/vmlinuz-$stock"
        echo 'select_kernel() { echo "$*" > menu-target; }' > boot.sh
        touch .dockerenv
        sh kvmnet configure "$format" 2>/dev/null
        [ ! -e family ] && [ ! -e menu-target ] || die 'Selected in a container'
        rm .dockerenv
        echo 'disk2 /boot ext4 defaults 0 2' > fstab
        rm "boot/vmlinuz-$stock"
        if sh kvmnet configure "$format" 2>/dev/null; then die 'Ignored missing boot mount'; fi
        echo image > "boot/vmlinuz-$stock"
        : > fstab
        mkdir -p firmware/efi
        if sh kvmnet configure "$format" 2>/dev/null; then die 'Ignored unknown Secure Boot state'; fi
        rmdir firmware/efi
        mkdir -p dkms-db
        touch dkms-db/dkms.conf
        if sh kvmnet configure "$format" 2>/dev/null; then die 'Bypassed DKMS check'; fi
        rm dkms-db/dkms.conf
        [ ! -e family ] && [ ! -e menu-target ] || die 'Selected before preflight'
        sh kvmnet configure "$format"
        [ "$(cat family)" = "$format" ] && cmp running original || die 'Missing distribution state'
        [ "$(cat menu-target)" = "$abi $stock" ] && cmp abi selected || die 'Missing boot selection'
        # Reject malformed targets and a failed state allocation before the
        # loader changes. Preserve the previous record across a failed refresh.
        # https://man7.org/linux/man-pages/man2/rename.2.html#DESCRIPTION
        echo local > menu-target
        mv selected previous-selection
        mkdir selected
        if sh kvmnet select 2>/dev/null; then die 'Accepted a directory as the selection'; fi
        rmdir selected
        ln -s previous-selection selected
        if sh kvmnet select 2>/dev/null; then die 'Followed a redirected selection'; fi
        rm selected
        mv previous-selection selected
        echo 'mktemp() { return 1; }' >> boot.sh
        if sh kvmnet select 2>/dev/null; then die 'Selected before staging the record'; fi
        grep -qx local menu-target && cmp abi selected || die 'Changed loader on failed staging'
        echo 'select_kernel() { return 1; }' > boot.sh
        if sh kvmnet select 2>/dev/null; then die 'Ignored loader failure'; fi
        cmp abi selected
        for path in .select.*; do [ ! -e "$path" ] || die 'Leaked a staged selection'; done
        if sh kvmnet restore 2>/dev/null; then die 'Ignored restore failure'; fi
        cmp abi selected
        echo 'select_kernel() { echo "$*" > menu-target; }' > boot.sh
        sh kvmnet restore
        sh kvmnet configure "$format"
        [ "$(cat menu-target)" = "$stock $stock" ] && [ ! -e selected ] || die 'Lost restore'
        # Simulate replacing the restored image. A dangling GRUB default boots entry zero.
        # Follow the new vendor ABI only while our generated override is still enabled.
        # https://github.com/rhboot/grub2/blob/grub-2.12/grub-core/normal/menu.c#L585-L590
        # https://www.debian.org/doc/debian-policy/ch-files.html#behavior
        if [ "$format" = deb ]; then
            updated=6.12.10-cloud-amd64
            sed -i "s/$stock/$updated/" dpkg-query
            echo '# Managed by kvmnet' > 09_kvmnet
            sh kvmnet configure deb
            [ "$(cat menu-target)" = "$stock $stock" ] || die 'Enabled a disabled GRUB hook'
            chmod +x 09_kvmnet
            sh kvmnet configure deb
            [ "$(cat menu-target)" = "$updated $updated" ] && [ ! -e selected ] ||
                die 'Left a stale GRUB default after restore'
            sed -i "s/$updated/$stock/" dpkg-query
            echo unmanaged > 09_kvmnet
            sh kvmnet configure deb
            [ "$(cat menu-target)" = "$updated $updated" ] || die 'Replaced a local GRUB hook'
            rm 09_kvmnet
        fi
        rm running
        sh kvmnet select
        cmp abi selected
        echo 'select_kernel() { test "$1" = "$(cat abi)"; }' > boot.sh
        echo 620.85.02 > nvidia-version
        echo 620.00.01 > module-version
        if sh kvmnet select 2>/dev/null; then die 'Selected a mismatched NVIDIA driver'; fi
        cp nvidia-version module-version
        sh kvmnet configure "$format"
        echo old-abi > amdgpu-abi
        echo Y > intree
        if sh kvmnet select 2>/dev/null; then die 'Accepted mismatched AMDGPU ABI'; fi
        cp abi amdgpu-abi
        echo N > intree
        if sh kvmnet select 2>/dev/null; then die 'Accepted external AMDGPU'; fi
        echo Y > intree
        touch missing-dep
        if sh kvmnet select 2>/dev/null; then die 'Selected an incomplete AMDGPU stack'; fi
        rm missing-dep
        # modinfo may write a usable field and still fail. Test each query
        # independently while keeping the previously selected ABI on disk.
        # https://manpages.debian.org/trixie/kmod/modinfo.8.en.html#OPTIONS
        echo previous > selected
        for module in amdgpu nvidia nvidia_uvm; do
            touch "failed-$module"
            if sh kvmnet select 2>/dev/null; then die "Missed failed modinfo for $module"; fi
            grep -qx previous selected || die 'Advanced despite a failed driver query'
            rm "failed-$module"
        done
        sh kvmnet configure "$format"
        rm nvidia-version
        sh kvmnet configure "$format"
        # Require the whole status command to succeed before matching its driver line.
        # https://manpages.debian.org/bookworm/dash/dash.1.en.html#Pipelines
        status=$(sh kvmnet status)
        printf '%s\n' "$status" | grep -Fxq "amdgpu=$abi"
        rm amdgpu-abi
    done
    [ ! -s calls ] || die 'Boot selection attempted a package transaction'
)
echo 'Boot menu and fallback tests passed'
