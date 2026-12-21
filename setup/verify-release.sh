#!/bin/sh
# Run from the download directory, using a trusted copy of this script.
set -eu
export LC_ALL=C
die() { echo "kvmnet: $*" >&2; exit 1; }
[ "$#" -ge 2 ] || die 'Expected archive.asc SHA-256, kvmnet.mldsa.pub SHA-256 and optional filenames'
check_pin() {
    [ "${#1}" -eq 64 ] || die 'Expected a 64-digit SHA-256'
    case "$1" in *[!a-fA-F0-9]*) die 'Invalid SHA-256' ;; esac
    printf '%s  %s\n' "$1" "$2" | sha256sum -c -
}
check_pin "$1" archive.asc
check_pin "$2" kvmnet.mldsa.pub
shift 2

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export GNUPGHOME="$tmp"
gpg --batch --dearmor --output "$tmp/archive.gpg" archive.asc
gpgv --keyring "$tmp/archive.gpg" SHA256SUMS.asc SHA256SUMS
openssl pkeyutl -verify -rawin -pubin -inkey kvmnet.mldsa.pub \
    -in SHA256SUMS -sigfile SHA256SUMS.mldsa

# A small VPS may only download the packages for one architecture. Never skip
# a requested file that is absent from the authenticated list.
if [ "$#" -eq 0 ]; then
    sha256sum -c SHA256SUMS
else
    for file do
        case "$file" in ''|.*|-*|*[!a-zA-Z0-9_.+-]*) die "Invalid filename $file" ;; esac
        awk -v name="$file" '$2 == name {print; n++} END {exit n != 1}' SHA256SUMS \
            > "$tmp/check" || die "Expected one checksum for $file"
        sha256sum -c "$tmp/check"
    done
fi
