#!/bin/sh
set -eu
# Use no-exec parsing for each POSIX script, including extensionless package hooks. Do not source
# an installer during syntax checks.
# https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html#set
for file in ci/scripts/*.sh setup/kvmnet setup/*.sh setup/lib/*.sh tests/*.sh \
    packaging/preflight packaging/deb/* packaging/apk/* packaging/rpm/refresh; do
    sh -n "$file"
done
# Discover the Python tests from their actual import root, then run the independent boot policy
# fixtures under sh.
# https://docs.python.org/3.11/library/unittest.html#test-discovery
if command -v python3 >/dev/null; then python=python3; else python=python; fi
"$python" -m unittest discover -s tests -v
sh tests/boot-policy.sh
