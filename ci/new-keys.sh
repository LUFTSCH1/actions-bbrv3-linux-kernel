#!/bin/sh
# Generate production keys offline. Trial runs only use disposable directories.
set -eu
# Use a private key home and distinct, short-lived trial identities. The one-day and two-year
# lifetimes are local operational choices.
# https://manpages.debian.org/trixie/gpg/gpg.1.en.html#GNUPGHOME
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idenvironment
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
# Check that the active OpenSSL provider can generate the requested key before creating any
# private state.
# https://docs.openssl.org/3.5/man7/EVP_PKEY-ML-DSA/#description
openssl list -signature-algorithms | grep -qw ML-DSA-65 || {
    echo 'OpenSSL 3.5+ with ML-DSA-65 is required' >&2
    exit 1
}
# Require a new private directory outside a checkout, including nested repository paths. Never
# reuse the operator's GnuPG home.
# https://git-scm.com/docs/git-rev-parse.html#_options
# https://manpages.debian.org/trixie/gpg/gpg.1.en.html#GNUPGHOME
mkdir -m 700 "$1"
cd "$1"
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo 'Refusing to store private keys inside a checkout' >&2
    exit 1
fi
export GNUPGHOME="$PWD/gnupg"
mkdir -m 700 "$GNUPGHOME"
# Generate a signing-only Ed25519 identity for unattended repository jobs. The exported key is
# unencrypted and must stay in protected secret storage.
# https://manpages.debian.org/trixie/gpg/gpg.1.en.html#The_quick_key_manipulation_interface
# https://manpages.debian.org/trixie/gpg/gpg.1.en.html#Unattended_key_generation
trap 'gpgconf --kill gpg-agent' EXIT
gpg --batch --pinentry-mode loopback --passphrase '' \
    --quick-generate-key "$identity" ed25519 sign "$expiry"
gpg --batch --export-secret-keys > archive.secret
gpg --no-emit-version --armor --export > archive.asc
# Use independent key pairs for APK signing and the second detached release signature. The project
# selects P-384 and ML-DSA-65.
# https://docs.openssl.org/3.5/man1/openssl-genpkey/#ec-key-generation-options
# https://docs.openssl.org/3.5/man1/openssl-genpkey/#ml-dsa-key-generation-options
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-384 -out kvmnet.ec
openssl genpkey -algorithm ML-DSA-65 -out kvmnet.mldsa
# Export only public keys for verification and pin their exact encodings separately from
# private-key backups.
# https://docs.openssl.org/3.5/man1/openssl-pkey/#output-options
for key in kvmnet.ec kvmnet.mldsa; do
    openssl pkey -in "$key" -pubout -out "$key.pub"
done
# In GnuPG's machine-readable key listing the first fpr record identifies the primary key in field
# ten. Record independent file digests for consumers.
# https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L64-L65
# https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
gpg --with-colons --fingerprint | awk -F: '$1=="fpr" { print "GPG_FINGERPRINT=" $10; exit }'
sha256sum archive.asc kvmnet.ec.pub kvmnet.mldsa.pub
