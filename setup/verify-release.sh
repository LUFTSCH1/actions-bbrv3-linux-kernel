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
# Use ASCII matching and validate both independently supplied public key hashes before trusting
# any release metadata.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#set
# https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
set -eu
export LC_ALL=C
# A relative TMPDIR must resolve below the caller even when the login
# shell exports a directory search path. Keep cd out of that search.
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Builtins
# https://manpages.debian.org/trixie/coreutils/mktemp.1.en.html#DESCRIPTION
unset CDPATH
die() { echo "kvmnet: $*" >&2; exit 1; }
[ "$#" -ge 2 ] || die 'Expected archive.asc SHA-256, kvmnet.mldsa.pub SHA-256 and optional filenames'
check_pin() {
    [ "${#1}" -eq 64 ] || die 'Expected a 64-digit SHA-256'
    case "$1" in *[!a-fA-F0-9]*) die 'Invalid SHA-256' ;; esac
    printf '%s  %s\n' "$1" "$2" | sha256sum -c -
}
# A download uses verification.tar. CI and the trial report supply the same files directly.
# Before authentication, accept exactly our sorted list and stream each fixed name to a private
# file. Never let an archive create paths, links or permissions in the download directory.
# https://manpages.debian.org/trixie/tar/tar.1.en.html#Operation_mode
# https://manpages.debian.org/trixie/tar/tar.1.en.html#Output_stream_selection
# https://man7.org/linux/man-pages/man1/mktemp.1.html#DESCRIPTION
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
meta=.
if [ -f verification.tar ]; then
    meta=$tmp
    printf '%s\n' SHA256SUMS SHA256SUMS.asc SHA256SUMS.mldsa archive.asc \
        kvmnet.ec.pub kvmnet.mldsa.pub manifest.json manifest.json.asc > "$tmp/expected"
    tar -tf verification.tar > "$tmp/list"
    cmp "$tmp/expected" "$tmp/list" || die 'Unexpected verification archive contents'
    while IFS= read -r member; do
        tar -xOf verification.tar "$member" > "$tmp/$member"
    done < "$tmp/expected"
fi
check_pin "$1" "$meta/archive.asc"
check_pin "$2" "$meta/kvmnet.mldsa.pub"
shift 2

# Use one explicit dearmored keyring. Always pass the signed input by name so no ambient keyring
# or filename inference is involved.
# https://manpages.debian.org/trixie/gpg/gpg.1.en.html#dearmor
# https://manpages.debian.org/trixie/gpgv/gpgv.1.en.html#OPTIONS
export GNUPGHOME="$tmp"
gpg --batch --dearmor --output "$tmp/archive.gpg" "$meta/archive.asc"
gpgv --keyring "$tmp/archive.gpg" "$meta/SHA256SUMS.asc" "$meta/SHA256SUMS"
# Verify the second signature over the same unmodified bytes in raw input mode before using the
# checksum records.
# https://docs.openssl.org/3.5/man1/openssl-pkeyutl/#ml-dsa-44-ml-dsa-65-and-ml-dsa-87-algorithms
openssl pkeyutl -verify -rawin -pubin -inkey "$meta/kvmnet.mldsa.pub" \
    -in "$meta/SHA256SUMS" -sigfile "$meta/SHA256SUMS.mldsa"

# A single list also authenticates individual package and source downloads on Pages. Select
# exactly one signed record per basename and resolve it relative to the intended directory.
# https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/awk.html#tag_20_06_13
check_file() {
    case "$2" in ''|.*|-*|*[!a-zA-Z0-9_.+-]*) die "Invalid filename $2" ;; esac
    awk -v name="$2" '$2 == name {print; n++} END {exit n != 1}' "$meta/SHA256SUMS" \
        > "$tmp/check" || die "Expected one checksum for $2"
    (cd "$1" && sha256sum -c -) < "$tmp/check"
}

# Even a single download must authenticate the metadata. For a complete release take the
# native filenames from the signed list, never a local glob that would ignore missing files.
# The individual source files are served on Pages and covered here by source.tar.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/awk.html#tag_20_06_13
# https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
if [ "$meta" != . ]; then
    for file in archive.asc kvmnet.ec.pub kvmnet.mldsa.pub manifest.json manifest.json.asc; do
        check_file "$meta" "$file"
    done
    if [ "$#" -eq 0 ]; then
        awk '$2 ~ /\.(deb|rpm|apk)$/ {print $2}' "$meta/SHA256SUMS" > "$tmp/packages"
        [ -s "$tmp/packages" ] || die 'Missing package checksums'
        while IFS= read -r file; do check_file . "$file"; done < "$tmp/packages"
        set -- install.sh source.tar
    fi
fi
if [ "$#" -eq 0 ]; then
    sha256sum -c SHA256SUMS
else
    for file do check_file . "$file"; done
fi
