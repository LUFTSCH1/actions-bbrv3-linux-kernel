#!/bin/sh
# Kbuild tolerates sign-file failures for external modules. Verify final stripped objects and fail
# on an empty module set.
# https://github.com/torvalds/linux/blob/v7.4/scripts/Makefile.modinst#L99-L110
# https://docs.kernel.org/admin-guide/module-signing.html#signed-modules-and-stripping
set -eu
src=$1
out=$2
shift 2
test "$#" -gt 0
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# Convert the build certificate from DER. Linux's extractor separates the unsigned bytes (-0) from
# the detached signature (-s).
# https://docs.openssl.org/3.5/man1/openssl-x509/#input-output-and-general-purpose-options
# https://github.com/torvalds/linux/blob/v7.4/scripts/extract-module-sig.pl#L8-L17
openssl x509 -inform DER -in "$out/certs/signing_key.x509" -out "$tmp/kernel.pem"
# The extractor reports sizes for every file. Keep one diagnostic on failure, naming the
# object. A function under ! cannot rely on errexit, so chain all three commands explicitly.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#set
verify_module() {
    perl "$src/scripts/extract-module-sig.pl" -0 "$1" > "$tmp/content" &&
    perl "$src/scripts/extract-module-sig.pl" -s "$1" > "$tmp/signature" &&
    # Verify the exact binary content using only the build's signer. Module signing does not use
    # the default S/MIME certificate purpose.
    # https://docs.openssl.org/3.5/man1/openssl-cms/#verification-options
    # https://docs.openssl.org/3.5/man1/openssl-cms/#validation-options
    # Only look up signers in the build's certificate, never in the message.
    openssl cms -verify -binary -nointern -purpose any -inform DER \
        -CAfile "$tmp/kernel.pem" -certfile "$tmp/kernel.pem" \
        -in "$tmp/signature" -content "$tmp/content" -out /dev/null
}
for module do
    if ! verify_module "$module" 2>"$tmp/report"; then
        printf 'Module signature verification failed: %s\n' "$module" >&2
        cat "$tmp/report" >&2
        exit 1
    fi
done
printf 'Verified %s module signatures\n' "$#"
