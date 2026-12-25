#!/bin/sh
# Generate production keys offline. Trial runs only use disposable directories.
set -eu
# Use a private key home and distinct, short-lived trial identities. The one-day and two-year
# lifetimes are local operational choices.
# https://manpages.debian.org/trixie/gpg/gpg.1.en.html#GNUPGHOME
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idenvironment
umask 077
# Resolve relative paths beside the caller. CDPATH can redirect cd to
# another key directory and add an extra line to the captured path.
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Builtins
unset CDPATH
# Renewal checks this exact production UID. Bind it to the package name so a repository move
# cannot change the expected signer name.
# https://www.gnupg.org/documentation/manuals/gnupg/OpenPGP-Key-Management.html#index-quick_002dgenerate_002dkey
identity='luft-linux-bbrv3-server archive'
expiry=2y
previous=
# Renew into a fresh directory. Keeping the previous export intact makes the new public
# certificate and its expiration independently comparable before changing the CI secret.
# https://www.gnupg.org/documentation/manuals/gnupg/OpenPGP-Key-Management.html#index-quick_002dset_002dexpire
if [ "${1-}" = --renew ]; then
    [ "$#" = 3 ] || { echo 'Usage: new-keys.sh --renew OLD NEW' >&2; exit 2; }
    previous=$(cd -P -- "$2" && pwd -P)
    shift 2
elif [ "${1-}" = --trial ]; then
    identity='CI trial only <test@example.invalid>'
    expiry=1d
    shift
fi
[ "$#" = 1 ] || { echo 'Expected a new directory for the signing keys' >&2; exit 2; }
command -v git >/dev/null
# Check that the active OpenSSL provider can generate the requested key before creating any
# private state.
# https://docs.openssl.org/3.5/man7/EVP_PKEY-ML-DSA/#description
# Check the provider query before filtering a possibly partial listing.
# https://docs.openssl.org/3.5/man1/openssl-list/#options
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Pipelines
algorithms=$(openssl list -signature-algorithms)
printf '%s\n' "$algorithms" | grep -qw ML-DSA-65 || {
    echo 'OpenSSL 3.5+ with ML-DSA-65 is required' >&2
    exit 1
}
# Require a new private directory outside a checkout, including nested repository paths. Never
# reuse the operator's GnuPG home.
# https://git-scm.com/docs/git-rev-parse#Documentation/git-rev-parse.txt---git-dir
# https://manpages.debian.org/trixie/gpg/gpg.1.en.html#GNUPGHOME
mkdir -m 700 -- "$1"
cd -P -- "$1"
# Git can stop discovery at a mount or GIT_CEILING_DIRECTORIES. Check physical parents
# as well, including gitfiles in linked worktrees and submodules. Keep rev-parse for
# bare repositories and explicitly configured Git directories.
# https://git-scm.com/docs/git#Documentation/git.txt-GITCEILINGDIRECTORIES
# https://git-scm.com/docs/gitrepository-layout#_description
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Builtins
inside_repository() {
    git rev-parse --git-dir >/dev/null 2>&1 && return 0
    parent=$PWD
    while :; do
        if [ -e "$parent/.git" ] || [ -L "$parent/.git" ]; then return 0; fi
        [ "$parent" != / ] || return 1
        parent=${parent%/*}
        parent=${parent:-/}
    done
}
if inside_repository; then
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
if [ -z "$previous" ]; then
    gpg --batch --pinentry-mode loopback --passphrase '' \
        --quick-generate-key "$identity" ed25519 sign "$expiry"
else
    # This project has one primary Ed25519 signer, no subkeys and one production UID.
    # Reject trial keys, revoked keys and mismatched public backups before extending the primary.
    # https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L64-L85
    # https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L149-L184
    # https://www.gnupg.org/documentation/manuals/gnupg/OpenPGP-Key-Management.html#index-quick_002dset_002dexpire
    gpg --batch --import "$previous/archive.secret"
    gpg --batch --with-colons --list-secret-keys > "$GNUPGHOME/listing"
    before=$(awk -F: '$1=="sec" { print $7; exit }' "$GNUPGHOME/listing")
    fpr=$(awk -F: -v uid="$identity" '
        $1=="sec" { keys++; valid=($2!="r" && $4=="22" && $17=="ed25519") }
        $1=="ssb" { keys++ }
        $1=="uid" { users++; match_uid=($10==uid) }
        $1=="fpr" { fingerprint=$10 }
        END {
            if (keys!=1 || users!=1 || !valid || !match_uid || !fingerprint) exit 1
            print fingerprint
        }' "$GNUPGHOME/listing") || { echo 'Expected a production signing key' >&2; exit 1; }
    # Compare the completed export, never the output of a failed gpg.
    # https://manpages.debian.org/trixie/gpg/gpg.1.en.html#export-minimal
    # https://manpages.debian.org/trixie/dash/dash.1.en.html#Pipelines
    gpg --batch --no-emit-version --armor --export-options export-minimal --export "$fpr" > archive.asc
    cmp archive.asc "$previous/archive.asc"
    gpg --batch --pinentry-mode loopback --passphrase '' --quick-set-expire "$fpr" "$expiry"
fi
# Export the current self-signature in the same form as the signing job. Preserve the private
# backup separately from the .asc file used by APT and DNF.
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#USER_CONFIGURATION
gpg --batch --export-secret-keys > archive.secret
gpg --batch --no-emit-version --armor --export-options export-minimal --export > archive.asc
test -s archive.secret && test -s archive.asc || exit 1
# Use independent key pairs for APK signing and the second detached release signature. The project
# selects P-384 and ML-DSA-65.
# https://docs.openssl.org/3.5/man1/openssl-genpkey/#ec-key-generation-options
# https://docs.openssl.org/3.5/man1/openssl-genpkey/#ml-dsa-key-generation-options
if [ -z "$previous" ]; then
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-384 -out kvmnet.ec
    openssl genpkey -algorithm ML-DSA-65 -out kvmnet.mldsa
else
    # An OpenPGP extension must leave both independent signing identities unchanged.
    # https://docs.openssl.org/3.5/man1/openssl-pkey/#output-options
    cp "$previous/kvmnet.ec" "$previous/kvmnet.mldsa" .
fi
# Export only public keys for verification and pin their exact encodings separately from
# private-key backups.
# https://docs.openssl.org/3.5/man1/openssl-pkey/#output-options
for key in kvmnet.ec kvmnet.mldsa; do
    openssl pkey -in "$key" -passin pass: -pubout -out "$key.pub"
    if [ -n "$previous" ]; then cmp "$previous/$key.pub" "$key.pub"; fi
done
# In GnuPG's machine-readable key listing the first fpr record identifies the primary key in field
# ten. Record independent file digests for consumers.
# https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L64-L65
# https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
# Field seven is the expiration timestamp. Display it in UTC for the maintenance calendar.
# https://github.com/gpg/gnupg/blob/a17cd7e9089bb4b89cb0edc5731778c4d1906a0f/doc/DETAILS#L149-L153
# https://www.gnu.org/software/coreutils/manual/html_node/Seconds-since-the-Epoch.html
gpg --batch --with-colons --list-keys > "$GNUPGHOME/listing"
awk -F: '$1=="fpr" { print "GPG_FINGERPRINT=" $10; exit }' "$GNUPGHOME/listing"
expires=$(awk -F: '$1=="pub" { print $7; exit }' "$GNUPGHOME/listing")
if [ -n "$previous" ] && ! [ "$expires" -gt "$before" ]; then
    echo 'OpenPGP expiration did not advance' >&2
    exit 1
fi
date -u -d "@$expires" '+OpenPGP expiry: %F %T UTC'
sha256sum archive.asc kvmnet.ec.pub kvmnet.mldsa.pub
