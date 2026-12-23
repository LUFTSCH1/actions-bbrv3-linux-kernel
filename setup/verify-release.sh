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
