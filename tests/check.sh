#!/bin/sh
set -eu
for file in ci/*.sh setup/kvmnet setup/*.sh setup/lib/*.sh tests/*.sh \
    packaging/deb/* packaging/apk/* packaging/rpm/refresh; do
    sh -n "$file"
done
if command -v python3 >/dev/null; then python=python3; else python=python; fi
"$python" -m unittest discover -s tests -v
sh tests/boot-policy.sh
