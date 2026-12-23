#!/bin/sh
# All package manager and boot writes are stubbed.
set -eu
lib=setup/lib
. ./setup/lib/boot.sh
. ./setup/lib/retain.sh
die() { echo "$*" >&2; exit 1; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cat > "$tmp/grub" <<'EOF'
menuentry 'Debian' $menuentry_id_option 'gnulinux-simple-disk' {
    linux /boot/vmlinuz-7.3.10-190-luft-cloud-bbrv3-0123456789ab root=/dev/vda1
    initrd /boot/initrd.img-7.3.10-190-luft-cloud-bbrv3-0123456789ab
}
submenu 'Advanced options' $menuentry_id_option 'gnulinux-advanced-disk' {
    menuentry 'Linux 7.3.10' $menuentry_id_option 'new-id' {
        linux /boot/vmlinuz-7.3.10-190-luft-cloud-bbrv3-0123456789ab root=/dev/vda1
        initrd /boot/intel-ucode.img /boot/initrd.img-7.3.10-190-luft-cloud-bbrv3-0123456789ab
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
abi=7.3.10-190-luft-cloud-bbrv3-0123456789ab
running=$abi
active=$abi
[ "$(grub_entry "$abi" "$tmp/grub")" = 'gnulinux-advanced-disk>new-id' ]
[ "$(grub_entry 6.12.10-cloud-amd64 "$tmp/grub")" = 'gnulinux-advanced-disk>stock-id' ]
[ "$(grub_entry kvmnet "$tmp/grub")" = 'Alpine Linux kvmnet' ]
if grub_entry test "$tmp/grub"; then die 'Matched an invalid initrd'; fi
if grub_entry 7.3.1 "$tmp/grub"; then die 'Matched a kernel prefix'; fi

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

# Exercise repeated selection and recovery without writing to /etc or /boot.
(
    export PATH="$tmp:$PATH"
    cd "$tmp"
    cat > update-extlinux <<'EOF'
#!/bin/sh
set -eu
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
    if extlinux_select lts virt "$tmp/config" "$tmp/menu" 2>/dev/null; then
        die 'Accepted a missing Extlinux target'
    fi
    cmp expected config
    extlinux_entries kvmnet virt menu
)

# Simulate menu regeneration after an update, including a changed submenu ID.
(
    export PATH="$tmp:$PATH"
    lib=$PWD/setup/lib
    sed 's|dir=/boot/grub$|dir=grubdir|; s|hook=/etc/grub.d/|hook=hooks/|' \
        setup/lib/boot.sh > "$tmp/boot-test"
    cd "$tmp"
    grep -qx '    dir=grubdir' boot-test
    grep -qx '    hook=hooks/09_kvmnet' boot-test
    . ./boot-test
    mkdir grubdir hooks
    cat > grub-mkconfig <<'EOF'
#!/bin/sh
set -eu
[ "$1" = -o ]
{
    if [ -x hooks/09_kvmnet ]; then sh hooks/09_kvmnet; fi
    case "$2" in
        */final) if [ -f fail ]; then exit 1; fi ;;
    esac
    cat grub
} > "$2"
EOF
    chmod +x grub-mkconfig
    backup=6.12.10-cloud-amd64
    grub_select "$abi" "$backup"
    grep -Fq "set default='gnulinux-advanced-disk>new-id'" grubdir/grub.cfg
    grep -Fq '${boot_once}' grubdir/grub.cfg
    sed 's/new-id/next-id/g; s/6.12.10-/6.12.11-/g' grub > updated
    mv updated grub
    backup=6.12.11-cloud-amd64
    grub_select "$abi" "$backup"
    grep -Fq "set default='gnulinux-advanced-disk>next-id'" grubdir/grub.cfg
    cp hooks/09_kvmnet saved-hook
    cp grubdir/grub.cfg saved-menu
    touch fail
    if grub_select "$backup" "$backup" 2>/dev/null; then die 'Ignored GRUB failure'; fi
    cmp saved-hook hooks/09_kvmnet
    cmp saved-menu grubdir/grub.cfg
    rm fail
    grub_select "$backup" "$backup"
    grep -Fq "set default='gnulinux-advanced-disk>stock-id'" grubdir/grub.cfg
    echo unmanaged > hooks/09_kvmnet
    if grub_select "$abi" "$backup" 2>/dev/null; then die 'Overwrote an unmanaged hook'; fi
    grep -qx unmanaged hooks/09_kvmnet
    rm hooks/09_kvmnet
    ln -s ../saved-hook hooks/09_kvmnet
    if grub_select "$abi" "$backup" 2>/dev/null; then die 'Replaced a GRUB symlink'; fi
    [ -L hooks/09_kvmnet ]
)

# Simulate the distribution changing the BLS default after a kernel upgrade.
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
                if [ "$bad" = readback ]; then echo wrong; else cat "$tmp/default"; fi ;;
            *) exit 1 ;;
        esac
    }
    backup=6.12.0-2.el10.x86_64
    echo "/boot/vmlinuz-$backup" > "$tmp/default"
    for bad in "$abi" "$backup"; do
        if (select_kernel "$abi" "$backup") 2>/dev/null; then die 'Accepted wrong BLS initrd'; fi
        [ "$(cat "$tmp/default")" = "/boot/vmlinuz-$backup" ]
    done
    bad=readback
    if (select_kernel "$abi" "$backup") 2>/dev/null; then die 'Ignored wrong BLS default'; fi
    bad=
    select_kernel "$abi" "$backup"
    [ "$(cat "$tmp/default")" = "/boot/vmlinuz-$abi" ]
    select_kernel "$backup" "$backup"
    [ "$(cat "$tmp/default")" = "/boot/vmlinuz-$backup" ]
)

# Exercise the packaged hooks with a private state directory and command stubs.
(
    mkdir "$tmp/events"
    for script in deb/refresh deb/select rpm/refresh apk/refresh; do
        sed 's|/etc/kvmnet/|./|g; s|/usr/sbin/kvmnet|./kvmnet|g; s|/usr/lib/kvmnet/|./|g' \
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
    touch family
    sh apk-refresh post-commit
    cp abi selected
    sh apk-refresh post-commit
    sh deb-refresh "$abi"
    sh rpm-refresh remove vendor
    [ ! -e trace ] || die 'Unexpected boot selection'
    echo changed > abi
    sh apk-refresh post-commit
    sh deb-refresh vendor
    sh deb-select configure
    sh deb-select triggered kvmnet-select
    sh rpm-refresh add vendor
    unset DPKG_MAINTSCRIPT_PACKAGE
    sh deb-refresh vendor
    [ "$(cat trace)" = 'run configure apk
trigger --no-await kvmnet-select
trigger --no-await kvmnet-select
run configure deb
run select
run select' ] || die 'Unexpected trigger sequence'
)

# Reject replacing a newer pending ABI, mixing vendor flavours, or deleting
# a running kernel. Do not use a real package manager, even as non-root.
select_kernel() { [ "$1" = "$abi" ] && [ "$2" = "$fallback" ]; }
installed_deb() {
    [ "$1" = linux-nvidia-7.3.10-189-luft-cloud-bbrv3-ffffffffffff ] ||
        [ "$1" = linux-amdgpu-7.3.9-123-luft-cloud-bbrv3-9876543210ab ] ||
        [ "$1" = linux-drm-7.3.9-123-luft-cloud-bbrv3-9876543210ab ]
}
dpkg() {
    case "$1" in
        --compare-versions) [ "$2" != "$4" ] && [ "$(printf '%s\n%s\n' "$2" "$4" | sort -V | tail -1)" = "$2" ] ;;
        --no-act) return 0 ;;
        --purge) shift; printf '%s\n' "$@" >> "$tmp/removed" ;;
        *) die 'Unexpected invocation' ;;
    esac
}
family=deb
original=6.12.9-cloud-amd64
installed="7.3.9-123-luft-cloud-bbrv3-9876543210ab
$abi
7.3.10-189-luft-cloud-bbrv3-ffffffffffff
7.3.10-188-luft-cloud-bbrv3-invalid
6.12.9-cloud-amd64
6.12.10-cloud-amd64
6.12.19-amd64
7.2.3-rt-cloud-amd64
6.13.0-rc3-cloud-amd64"
fallback=$(printf '%s\n' "$installed" | vendor_versions | newest)
[ "$fallback" = 6.12.10-cloud-amd64 ]
prune > "$tmp/mock-actions.log"
[ "$(cat "$tmp/removed")" = 'linux-image-7.3.9-123-luft-cloud-bbrv3-9876543210ab
linux-amdgpu-7.3.9-123-luft-cloud-bbrv3-9876543210ab
linux-drm-7.3.9-123-luft-cloud-bbrv3-9876543210ab
linux-image-7.3.10-189-luft-cloud-bbrv3-ffffffffffff
linux-nvidia-7.3.10-189-luft-cloud-bbrv3-ffffffffffff
linux-image-6.12.9-cloud-amd64' ]
if (remove_version "$fallback") 2>/dev/null; then die 'Erased fallback'; fi
if (remove_version "$running") 2>/dev/null; then die 'Erased active ABI'; fi
if (running=$original; prune) 2>/dev/null; then die 'Pruned before boot'; fi
if (installed="$installed
7.4.0-222-luft-cloud-bbrv3-123456789abc"; prune) 2>/dev/null; then die 'Pruned with a newer ABI'; fi
if (installed="$installed
7.3.10-191-luft-cloud-bbrv3-000000000000"; prune) 2>/dev/null; then die 'Ignored new BBR build'; fi
if (installed="$installed
7.3.10-190-luft-cloud-bbrv3-000000000000"; prune) 2>/dev/null; then die 'Ordered by hash'; fi
if (original=custom; printf '%s\n' "$installed" | vendor_versions | newest); then die 'Guessed flavour'; fi

[ "$(deb_flavour 6.12.57+deb13-cloud-amd64)" = cloud-amd64 ]
[ "$(deb_flavour 6.8.0-55-generic)" = generic ]
[ "$(deb_flavour 6.1.0-31-rt-amd64)" = unknown ]
family=rpm
original=6.12.0-1.el10.x86_64
uname() { echo x86_64; }
vendor=$(printf '%s\n' 6.12.0-12.el10.x86_64 6.12.0-9.el10.x86_64 6.13.0-1.el10.aarch64 |
    vendor_versions | newest)
[ "$vendor" = 6.12.0-12.el10.x86_64 ]
rpm() {
    case "$1" in
        -q) [ "$2" = kvmnet-nvidia-7.3.10-189-luft-cloud-bbrv3-ffffffffffff ] ||
                [ "$2" = kvmnet-amdgpu-7.3.10-189-luft-cloud-bbrv3-ffffffffffff ] ||
                [ "$2" = kvmnet-drm-7.3.10-189-luft-cloud-bbrv3-ffffffffffff ] ;;
        -e) shift; [ "$1" = --test ] || printf '%s\n' "$@" >> "$tmp/rpm-removed" ;;
        *) die 'Unexpected rpm command' ;;
    esac
}
fallback=$vendor
installed="$abi
7.3.10-189-luft-cloud-bbrv3-ffffffffffff
6.12.0-9.el10.x86_64
$fallback"
prune > "$tmp/mock-actions.log"
[ "$(cat "$tmp/rpm-removed")" = 'kvmnet-image-7.3.10-189-luft-cloud-bbrv3-ffffffffffff
kvmnet-nvidia-7.3.10-189-luft-cloud-bbrv3-ffffffffffff
kvmnet-amdgpu-7.3.10-189-luft-cloud-bbrv3-ffffffffffff
kvmnet-drm-7.3.10-189-luft-cloud-bbrv3-ffffffffffff
kernel-core-6.12.0-9.el10.x86_64' ]
family=apk
original=6.18.2-0-virt
[ "$(printf '%s\n' lts virt | vendor_versions | newest)" = virt ]

# Standalone BusyBox ash may prefer applets to PATH. Keep these commands
# local even when the test runs as root.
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
sed 's|^lib=/usr/lib/kvmnet$|lib=.|; s|^state=/etc/kvmnet$|state=.|
    s|/usr/share/kvmnet/|./|g; s|/boot/|./boot/|g
    s|/etc/fstab|./fstab|g; s|/sys/firmware/|./firmware/|g; s|/proc/mounts|./mounts|g; s|/proc/vz|./vz|g
    s|/var/lib/dkms|./dkms-db|g; s|/\.dockerenv|./.dockerenv|g
    s|/etc/mkinitfs/|./mkinitfs/|g; s|/usr/sbin/kvmnet|./new-kvmnet|g
    s|/run/kvmnet.lock|./kvmnet.lock|g' setup/kvmnet >> "$tmp/kvmnet"
grep -qxF 'lib=.' "$tmp/kvmnet"
grep -qxF 'state=.' "$tmp/kvmnet"
cp setup/lib/retain.sh "$tmp"
# Simulate an Alpine sys installation. Stop at the first download.
sed 's|/etc/kvmnet/|./|g; s|/usr/share/kvmnet/|./|g
    s|/boot|./boot|g; s|/etc/|./|g; s|/proc/|./|g; s|/sys/|./|g
    s|/var/lib/dkms|./dkms-db|g; s|/\.dockerenv|./.dockerenv|g' setup/install.sh >> "$tmp/preflight"
sed 's|/boot/|./boot/|g; s|/lib/modules/|./modules/|g' setup/lib/boot.sh > "$tmp/apk-boot.sh"
(
    cd "$tmp"
    export PATH="$tmp:$PATH"
    echo apk > family
    echo "$original" > original
    echo "$abi-kvmnet" > abi
    echo 'select_kernel() { [ "$*" = "kvmnet virt" ]; }' > boot.sh
    printf '%s\n' '#!/bin/sh' '[ "$*" = "info -e linux-virt" ]' > apk
    printf '%s\n' '#!/bin/sh' '[ "$*" = "add crond default" ]' > rc-update
    cat > rc-service <<'EOF'
#!/bin/sh
[ "$*" = "--ifnotstarted crond start" ] || exit 1
[ -f started ] || { [ -f ready ] && echo start >> started; }
EOF
    chmod +x apk rc-update rc-service
    if sh kvmnet enable; then die 'Ignored crond failure'; fi
    [ ! -e enabled ] || die 'Enabled maintenance without crond'
    touch ready
    sh kvmnet enable
    sh kvmnet enable
    [ -f enabled ] && [ "$(cat started)" = start ] || die 'Unexpected crond startup'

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
        if [ -e broken ]; then echo 'Status: installed broken-script'; else echo 'Status: installed'; fi ;;
    *)
        echo "$*" >> calls
        if [ -s upgrade ]; then cp upgrade abi; fi
        [ ! -e trigger-failed ] ;;
esac
EOF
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
    preflight
    echo "$original" > abi
    if preflight 2>/dev/null; then die 'Accepted the wrong Alpine flavour'; fi
    touch linux-virt
    echo image > boot/vmlinuz-virt
    if preflight 2>/dev/null; then die 'Accepted a missing initramfs'; fi
    echo initrd > boot/initramfs-virt
    preflight
    mv saved-family family
    echo 6.18.2-0-lts > abi
    : > boot/initramfs-virt
    if preflight 2>/dev/null; then die 'Switched the recorded fallback to lts'; fi
    echo initrd > boot/initramfs-virt
    echo "$abi-kvmnet" > abi
    : > calls
    for file in linux-virt boot/vmlinuz-virt boot/initramfs-virt; do
        mv "$file" saved
        if preflight 2>/dev/null; then die "Reinstalled without $file"; fi
        if sh kvmnet maintain 2>/dev/null; then die "Upgraded without $file"; fi
        mv saved "$file"
    done
    mkdir mkinitfs
    echo 'disable_trigger=YES' > mkinitfs/mkinitfs.conf
    if preflight 2>/dev/null; then die 'Installed with mkinitfs disabled'; fi
    if sh kvmnet maintain 2>/dev/null; then die 'Upgraded with mkinitfs disabled'; fi
    echo 'features="base virtio"' > mkinitfs/mkinitfs.conf
    [ ! -s calls ] || die 'Updated before checking the Alpine fallback'
    preflight
    sh kvmnet maintain
    [ "$(cat calls)" = '--no-cache add --upgrade linux-luft-cloud-bbrv3@kvmnet' ]

    # The old stable filename alone cannot prove mkinitfs ran for a new ABI.
    echo image > boot/vmlinuz-kvmnet
    echo previous > boot/initramfs-kvmnet
    echo new-kvmnet > upgrade
    cat > new-kvmnet <<'EOF'
#!/bin/sh
set -eu
die() { exit 1; }
family=apk
abi=$(cat abi)
. ./boot.sh
[ "$1" = select ]
check_pair kvmnet
echo "$abi" > test-selection
EOF
    chmod +x new-kvmnet
    if sh kvmnet maintain 2>/dev/null; then die 'Accepted the old initramfs'; fi
    mkdir -p modules/new-kvmnet
    echo '-kvmnet' > modules/new-kvmnet/initramfs-suffix
    echo "$abi-kvmnet" > abi
    touch trigger-failed
    if sh kvmnet maintain; then die 'Ignored failed apk transaction'; fi
    [ ! -e test-selection ] || die 'Selected after failed apk transaction'
    rm trigger-failed
    echo "$abi-kvmnet" > abi
    sh kvmnet maintain
    [ "$(cat test-selection)" = new-kvmnet ] || die 'Missed the new kernel'

    # The mkinitfs marker can precede an unsuccessful trigger. A fixed
    # Alpine filename must not boot the new kernel with an old initramfs.
    echo 'select_kernel() { echo "$*" > menu-target; }' >> boot.sh
    touch broken
    if sh kvmnet configure apk 2>/dev/null; then die 'Ignored broken mkinitfs'; fi
    [ "$(cat menu-target)" = 'virt virt' ] && [ "$(cat selected)" = virt ] || die 'Lost fallback'
    rm broken
    sh kvmnet configure apk
    [ "$(cat menu-target)" = 'kvmnet virt' ] && cmp abi selected || die 'Failed to reselect'

    # Simulate maintenance with and without a compute subscription. Both
    # package managers must retain the selected driver across kernel upgrades.
    echo "$abi" > abi
    echo 'select_kernel() { test "$1" = "$(cat abi)"; }' > boot.sh
    printf '%s\n' '#!/bin/sh' 'echo "installed linux-image-$(cat abi)"' \
        'echo "installed linux-image-6.12.9-cloud-amd64"' > dpkg-query
    printf '%s\n' '#!/bin/sh' 'case "$1" in' \
        '-q) echo 6.12.0-1.el10.x86_64 ;; -qa) echo "kvmnet-image-$(cat abi)" ;; *) exit 1 ;; esac' > rpm
    printf '%s\n' '#!/bin/sh' 'echo "$*" >> calls' > apt-get
    cp apt-get dnf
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
EOF
    chmod +x dpkg-query rpm apt-get dnf modprobe modinfo
    for format in deb rpm; do
        if [ "$format" = deb ]; then stock=6.12.9-cloud-amd64; else stock=6.12.0-1.el10.x86_64; fi
        # First native install selects the project without arming a timer.
        # A restore remains in force on the next package transaction.
        rm -f family original selected enabled menu-target
        echo "$stock" > running
        echo image > "boot/vmlinuz-$stock"
        echo 'select_kernel() { echo "$*" > menu-target; }' > boot.sh
        touch .dockerenv
        sh kvmnet configure "$format" 2>/dev/null
        [ ! -e family ] && [ ! -e menu-target ] || die 'Selected in a container'
        rm .dockerenv
        echo 'disk2 /boot ext4 defaults 0 2' > fstab
        if sh kvmnet configure "$format" 2>/dev/null; then die 'Ignored missing boot mount'; fi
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
        [ ! -e enabled ] || die 'Unexpected scheduled maintenance'
        if sh kvmnet prune 2>/dev/null; then die 'Allowed unrequested removal'; fi
        sh kvmnet restore
        sh kvmnet configure "$format"
        [ "$(cat menu-target)" = "$stock $stock" ] && [ ! -e selected ] || die 'Lost restore'
        rm running
        sh kvmnet select
        cmp abi selected
        touch enabled
        echo 'select_kernel() { test "$1" = "$(cat abi)"; }' > boot.sh
        : > calls
        sh kvmnet maintain
        grep -q ' linux-luft-cloud-bbrv3$' calls
        echo 620.85.02 > nvidia-version
        echo 620.00.01 > module-version
        : > calls
        if sh kvmnet select 2>/dev/null; then die 'Selected a mismatched NVIDIA driver'; fi
        if sh kvmnet maintain 2>/dev/null; then die 'Accepted a mismatched compute driver'; fi
        [ ! -s calls ] || die 'Updated before checking the installed driver'
        cp nvidia-version module-version
        sh kvmnet maintain
        grep -q ' linux-luft-cloud-bbrv3 linux-luft-cloud-bbrv3-nvidia-620.85.02$' calls
        : > calls
        echo old-abi > amdgpu-abi
        echo Y > intree
        if sh kvmnet maintain 2>/dev/null; then die 'Accepted mismatched AMDGPU ABI'; fi
        cp abi amdgpu-abi
        echo N > intree
        if sh kvmnet maintain 2>/dev/null; then die 'Accepted external AMDGPU'; fi
        echo Y > intree
        touch missing-dep
        if sh kvmnet select 2>/dev/null; then die 'Selected an incomplete AMDGPU stack'; fi
        if sh kvmnet maintain 2>/dev/null; then die 'Accepted missing AMDGPU dependency'; fi
        [ ! -s calls ] || die 'Updated before checking AMDGPU dependencies'
        rm missing-dep
        sh kvmnet maintain
        grep -q ' linux-luft-cloud-bbrv3 linux-luft-cloud-bbrv3-nvidia-620.85.02 linux-luft-cloud-bbrv3-amdgpu$' calls
        rm nvidia-version
        : > calls
        sh kvmnet maintain
        grep -q ' linux-luft-cloud-bbrv3 linux-luft-cloud-bbrv3-amdgpu$' calls
        sh kvmnet status | grep -Fxq "amdgpu=$abi"
        rm amdgpu-abi
    done
)
echo 'Boot menu and retention tests passed'
