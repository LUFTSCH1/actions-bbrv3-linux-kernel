#!/bin/sh
# The signing job needs OpenSSL 3.5+ and rpmsign with GnuPG support.
set -eu
# Require fresh indexes even on partial mirror failures. Retry transient downloads without
# installing unrelated recommended packages.
# https://manpages.debian.org/trixie/apt/apt-get.8.en.html#OPTIONS
# https://manpages.debian.org/trixie/apt/apt.conf.5.en.html#THE_ACQUIRE_GROUP
sudo apt-get -o Acquire::Retries=3 update --error-on=any
# Checks and Kernel release use the same Skopeo tag lookup for the post-signing client tests.
# https://manpages.ubuntu.com/manpages/resolute/man1/skopeo-list-tags.1.html#Docker_Transport
sudo apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
    apt-utils rpm createrepo-c gnupg gpgv openssl skopeo "$@"
# Probe the actual signature provider, then record the RPM version.
# https://docs.openssl.org/3.5/man7/EVP_PKEY-ML-DSA/#description
# https://rpm.org/docs/6.1.x/man/rpmsign.1#DESCRIPTION
# Check the provider query before filtering a possibly partial listing.
# https://docs.openssl.org/3.5/man1/openssl-list/#options
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Pipelines
algorithms=$(openssl list -signature-algorithms)
printf '%s\n' "$algorithms" | grep -w ML-DSA-65
rpm --version
# Preload the exact image used by ci.jobs.sign before any signing secrets are available.
# A client branch change must never select a different signer.
# https://docs.python.org/3.11/using/cmdline.html#cmdoption-c
# https://docs.docker.com/reference/cli/docker/image/pull/#pull-an-image-from-docker-hub
writer=$(python3 -c 'from ci.core.artifacts import ALPINE; print(ALPINE)')
docker pull "$writer"
