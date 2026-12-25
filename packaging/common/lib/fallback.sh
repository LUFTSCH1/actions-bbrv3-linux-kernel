# shellcheck shell=sh
# Debian encodes ABI and flavour in the kernel image name. This allowlist covers tested releases
# and their Ubuntu counterparts. Unknown flavours are ineligible.
# https://kernel-team.pages.debian.net/kernel-handbook/ch-packaging.html#s-arch-dep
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

# Read installed fallback candidates. Exclude residual Debian configuration and use fixed
# Alpine flavour names in place of versioned image names.
# https://manpages.debian.org/trixie/dpkg/dpkg-query.1.en.html#OPTIONS
# https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-info.8.scd#L42-L46
kernels() {
    case "$family" in
        deb)
            # Debian puts -unsigned after the ABI, Ubuntu puts unsigned- before it.
            # Remove only the packaging marker. deb_flavour still validates the complete ABI.
            # https://salsa.debian.org/kernel-team/linux/-/blob/debian/6.12.118-1/debian/templates/image-unsigned.control.in#L1
            # https://documentation.ubuntu.com/kernel/how-to/develop-customise/build-kernel/#build-the-kernel
            # Check the query itself before filtering. A pipeline would report awk's exit status.
            # https://manpages.debian.org/trixie/dpkg/dpkg-query.1.en.html#EXIT_STATUS
            # https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#tag_19_09_02
            packages=$(dpkg-query -W -f='${db:Status-Status} ${Package}\n' 'linux-image-*') || return 1
            printf '%s\n' "$packages" | awk '$1=="installed" && sub(/^linux-image-/, "", $2) {
                if (!sub(/^unsigned-/, "", $2)) sub(/-unsigned$/, "", $2)
                if ($2 ~ /^[0-9]+\.[0-9]/) print $2
            }' ;;
        rpm)
            rpm -q kernel-core --qf '%{VERSION}-%{RELEASE}.%{ARCH}\n' ;;
        apk)
            for kernel in virt lts; do
                if apk info -e "linux-$kernel" >/dev/null; then echo "$kernel"; fi
            done ;;
    esac
}

# Keep the distribution flavour recorded on first install. An alternate flavour or release
# candidate must not displace the verified fallback.
# https://kernel-team.pages.debian.net/kernel-handbook/ch-packaging.html#s-arch-dep
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/linux-lts/APKBUILD#L1-L20
vendor_versions() {
    # Read the architecture once. A failing uname can still print an architecture.
    # https://man7.org/linux/man-pages/man1/uname.1.html#EXIT_STATUS
    case "$family" in
        deb) key=$(deb_flavour "$original") || return 1 ;;
        rpm) machine=$(uname -m) && [ -n "$machine" ] || return 1 ;;
    esac
    while read -r rel; do
        case "$rel" in *-luft-linux-bbrv3-server-*|*rc[0-9]*|*[!a-zA-Z0-9.+_-]*|'') continue ;; esac
        case "$family" in
            deb)
                [ "$key" != unknown ] && [ "$(deb_flavour "$rel")" = "$key" ] || continue ;;
            rpm)
                case "$rel" in [0-9]*."$machine") ;; *) continue ;; esac ;;
            apk)
                case "$rel:$original" in
                    virt:*-virt|lts:*-lts) ;;
                    *) continue ;;
                esac ;;
        esac
        printf '%s\n' "$rel"
    done
}

# Use dpkg ordering for Debian releases. Version sort is a local heuristic for the other supported
# numeric kernel labels, which are not complete RPM or APK package versions.
# https://manpages.debian.org/trixie/dpkg-dev/deb-version.7.en.html#DESCRIPTION
# https://manpages.debian.org/trixie/coreutils/sort.1.en.html#DESCRIPTION
newest() {
    best=''
    while read -r rel; do
        [ -n "$rel" ] || continue
        if [ -z "$best" ]; then
            best=$rel
        elif [ "$family" = deb ]; then
            # Only status 1 means the comparison was false. Never pick a
            # fallback after a failed comparison or a partial version sort.
            # https://manpages.debian.org/trixie/dpkg/dpkg.1.en.html#EXIT_STATUS
            # https://manpages.debian.org/trixie/dash/dash.1.en.html#Pipelines
            if dpkg --compare-versions "$rel" gt "$best"; then
                best=$rel
            else
                [ "$?" -eq 1 ] || return 1
            fi
        else
            ordered=$(printf '%s\n%s\n' "$rel" "$best" | sort -V) || return 1
            best=$(printf '%s\n' "$ordered" | tail -n 1) || return 1
        fi
    done
    [ -n "$best" ] || return 1
    printf '%s\n' "$best"
}
