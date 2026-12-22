# shellcheck shell=sh
# Only consider installed, versioned packages. No autoremove, glob erasure or
# deletion from /boot. Vendor flavours and package dependencies are boundaries.
deb_flavour() {
    if ! printf '%s\n' "$1" | grep -Eq '^[0-9]+(\.[0-9]+){1,3}(\+[a-zA-Z0-9.]+)?(-[0-9]+)?-(cloud-amd64|cloud-arm64|amd64|arm64|generic|virtual|kvm|aws|azure|oracle|gcp)$'; then
        echo unknown
        return
    fi
    case "$1" in
        *-cloud-amd64) echo cloud-amd64 ;;
        *-cloud-arm64) echo cloud-arm64 ;;
        *-amd64) echo amd64 ;;
        *-arm64) echo arm64 ;;
        *-generic) echo generic ;;
        *-virtual) echo virtual ;;
        *-kvm) echo kvm ;;
        *-aws) echo aws ;;
        *-azure) echo azure ;;
        *-oracle) echo oracle ;;
        *-gcp) echo gcp ;;
        *) echo unknown ;;
    esac
}

kernels() {
    case "$family" in
        deb)
            dpkg-query -W -f='${db:Status-Status} ${Package}\n' 'linux-image-*' |
                awk '$1=="installed" && $2 ~ /^linux-image-[0-9]+\.[0-9]/ {
                    sub(/^linux-image-/, "", $2); print $2
                }' ;;
        rpm)
            rpm -q kernel-core --qf '%{VERSION}-%{RELEASE}.%{ARCH}\n'
            rpm -qa --qf '%{NAME}\n' | sed -n 's/^kvmnet-image-//p' ;;
        apk)
            for kernel in virt lts; do
                if apk info -e "linux-$kernel" >/dev/null; then echo "$kernel"; fi
            done ;;
    esac
}

# Emit distribution candidates of the original flavour only.
vendor_versions() {
    key=$(deb_flavour "$original")
    while read -r rel; do
        case "$rel" in *-luft-cloud-bbrv3-*|*rc[0-9]*|*[!a-zA-Z0-9.+_-]*|'') continue ;; esac
        case "$family" in
            deb)
                [ "$key" != unknown ] && [ "$(deb_flavour "$rel")" = "$key" ] || continue ;;
            rpm)
                case "$rel" in [0-9]*."$(uname -m)") ;; *) continue ;; esac ;;
            apk)
                case "$rel:$original" in
                    virt:*-virt|lts:*-lts) ;;
                    *) continue ;;
                esac ;;
        esac
        printf '%s\n' "$rel"
    done
}

newest() {
    best=''
    while read -r rel; do
        [ -n "$rel" ] || continue
        if [ -z "$best" ]; then
            best=$rel
        elif [ "$family" = deb ]; then
            if dpkg --compare-versions "$rel" gt "$best"; then best=$rel; fi
        else
            best=$(printf '%s\n%s\n' "$rel" "$best" | sort -V | tail -n 1)
        fi
    done
    [ -n "$best" ] || return 1
    printf '%s\n' "$best"
}

installed_deb() {
    dpkg-query -W -f='${db:Status-Status}' "$1" 2>/dev/null | grep -qx installed
}

remove_version() {
    old=$1
    [ "$old" != "$running" ] && [ "$old" != "$fallback" ] && [ "$old" != "$abi" ] ||
        die 'Refusing to remove protected kernel'
    printf 'Removing old image %s\n' "$old"
    case "$family" in
        deb)
            set -- "linux-image-$old"
            case "$old" in
                *-luft-cloud-bbrv3-*)
                    for prefix in linux-nvidia linux-amdgpu linux-drm; do
                        if installed_deb "$prefix-$old"; then set -- "$@" "$prefix-$old"; fi
                    done ;;
            esac
            for prefix in linux-modules linux-modules-extra; do
                if installed_deb "$prefix-$old"; then
                    set -- "$@" "$prefix-$old"
                fi
            done
            dpkg --no-act --purge "$@"
            dpkg --purge "$@" ;;
        rpm)
            case "$old" in
                *-luft-cloud-bbrv3-*)
                    set -- "kvmnet-image-$old"
                    for pkg in kvmnet-nvidia kvmnet-amdgpu kvmnet-drm; do
                        if rpm -q "$pkg-$old" >/dev/null 2>&1; then set -- "$@" "$pkg-$old"; fi
                    done ;;
                *)
                    set -- "kernel-core-$old"
                    for pkg in kernel kernel-modules kernel-modules-core kernel-modules-extra; do
                        if rpm -q "$pkg-$old" >/dev/null; then set -- "$@" "$pkg-$old"; fi
                    done ;;
            esac
            rpm -e --test "$@"
            rpm -e "$@" ;;
    esac
}

prune() {
    [ "$running" = "$abi" ] || die 'Boot the selected image before cleanup'
    [ "$family" != apk ] || return 0
    candidates=$(printf '%s\n' "$installed" | vendor_versions)
    owned=$(printf '%s\n' "$installed" | grep -E '^[0-9]+\.[0-9]+\.[0-9]+-[0-9]+-luft-cloud-bbrv3-[0-9a-f]{12}$') ||
        die 'Cannot find an installed kvmnet image'
    printf '%s\n' "$owned" | grep -Fxq "$abi" || die 'Selected package is missing'
    # Compare the Linux version and numeric serial only. A hash cannot order builds.
    current=${abi%%-luft-cloud-bbrv3-*}
    for rel in $owned; do
        [ "$rel" != "$abi" ] || continue
        other=${rel%%-luft-cloud-bbrv3-*}
        [ "$current" != "$other" ] &&
            [ "$(printf '%s\n%s\n' "$current" "$other" | newest)" = "$current" ] ||
            die 'A newer or ambiguous kernel is pending'
    done
    select_kernel "$active" "$fallback"
    for rel in $owned $candidates; do
        case "$rel" in "$running"|"$fallback"|"$abi") continue ;; esac
        remove_version "$rel"
    done
}
