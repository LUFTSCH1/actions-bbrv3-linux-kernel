#!/bin/sh
# Generate production keys offline. Trial runs only use disposable directories.
set -eu
umask 077
identity='actions-bbrv3-linux-kernel archive'
expiry=2y
if [ "${1-}" = --trial ]; then
    identity='CI trial only <test@example.invalid>'
    expiry=1d
    shift
fi
[ "$#" = 1 ] || { echo 'Expected a new directory for the signing keys' >&2; exit 2; }
command -v git >/dev/null
openssl list -signature-algorithms | grep -qw ML-DSA-65 || {
    echo 'OpenSSL 3.5+ with ML-DSA-65 is required' >&2
    exit 1
}
mkdir -m 700 "$1"
cd "$1"
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo 'Refusing to store private keys inside a checkout' >&2
    exit 1
fi
export GNUPGHOME="$PWD/gnupg"
mkdir -m 700 "$GNUPGHOME"
trap 'gpgconf --kill gpg-agent' EXIT
gpg --batch --pinentry-mode loopback --passphrase '' \
    --quick-generate-key "$identity" ed25519 sign "$expiry"
gpg --batch --export-secret-keys > archive.secret
gpg --no-emit-version --armor --export > archive.asc
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-384 -out kvmnet.ec
openssl genpkey -algorithm ML-DSA-65 -out kvmnet.mldsa
for key in kvmnet.ec kvmnet.mldsa; do
    openssl pkey -in "$key" -pubout -out "$key.pub"
done
gpg --with-colons --fingerprint | awk -F: '$1=="fpr" { print "GPG_FINGERPRINT=" $10; exit }'
sha256sum archive.asc kvmnet.ec.pub kvmnet.mldsa.pub
