#!/bin/sh
# The signing job needs OpenSSL 3.5+ and rpmsign with GnuPG support.
set -eu
# Require fresh indexes even on partial mirror failures. Retry transient downloads without
# installing unrelated recommended packages.
# https://manpages.debian.org/trixie/apt/apt-get.8.en.html#OPTIONS
# https://manpages.debian.org/trixie/apt/apt.conf.5.en.html#THE_ACQUIRE_GROUP
sudo apt-get -o Acquire::Retries=3 update --error-on=any
sudo apt-get -o Acquire::Retries=3 install -y --no-install-recommends apt-utils rpm createrepo-c gnupg gpgv openssl "$@"
# Probe the actual signature provider, then record the RPM version. Pull the native APK tool image
# before handling any release secrets.
# https://docs.openssl.org/3.5/man7/EVP_PKEY-ML-DSA/#description
# https://rpm.org/docs/6.1.x/man/rpmsign.1#DESCRIPTION
openssl list -signature-algorithms | grep -w ML-DSA-65
rpm --version
docker pull alpine:3.23
