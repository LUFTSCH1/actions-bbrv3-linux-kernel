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
for module do
    perl "$src/scripts/extract-module-sig.pl" -0 "$module" > "$tmp/content"
    perl "$src/scripts/extract-module-sig.pl" -s "$module" > "$tmp/signature"
    # Verify the exact binary content using only the build's signer. Module signing does not use
    # the default S/MIME certificate purpose.
    # https://docs.openssl.org/3.5/man1/openssl-cms/#verification-options
    # https://docs.openssl.org/3.5/man1/openssl-cms/#validation-options
    # Only look up signers in the build's certificate, never in the message.
    openssl cms -verify -binary -nointern -purpose any -inform DER \
        -CAfile "$tmp/kernel.pem" -certfile "$tmp/kernel.pem" \
        -in "$tmp/signature" -content "$tmp/content" -out /dev/null
done
