#!/bin/sh
set -eu
# Discover test modules by their full names under tests. A single root keeps local directories
# such as tests/packaging from taking precedence over installed Python packages.
# https://docs.python.org/3.11/library/unittest.html#test-discovery
if command -v python3 >/dev/null; then python=python3; else python=python; fi
"$python" -m tests.project
"$python" -m unittest discover -s tests -t . -v
sh tests/packaging/boot-policy.sh
