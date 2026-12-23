#!/bin/sh
# The signing job needs OpenSSL 3.5+ and rpmsign with GnuPG support.
set -eu
sudo apt-get update
sudo apt-get install -y --no-install-recommends apt-utils rpm createrepo-c gnupg gpgv openssl "$@"
openssl list -signature-algorithms | grep -w ML-DSA-65
rpm --version
docker pull alpine:3.23
