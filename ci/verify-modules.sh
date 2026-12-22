#!/bin/sh
# External modules can pass modules_install even if sign-file failed.
set -eu
src=$1
out=$2
shift 2
test "$#" -gt 0
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
openssl x509 -inform DER -in "$out/certs/signing_key.x509" -out "$tmp/kernel.pem"
for module do
    perl "$src/scripts/extract-module-sig.pl" -0 "$module" > "$tmp/content"
    perl "$src/scripts/extract-module-sig.pl" -s "$module" > "$tmp/signature"
    # Only look up signers in the build's certificate, never in the message.
    openssl cms -verify -binary -nointern -purpose any -inform DER \
        -CAfile "$tmp/kernel.pem" -certfile "$tmp/kernel.pem" \
        -in "$tmp/signature" -content "$tmp/content" -out /dev/null
done
