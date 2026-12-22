#!/bin/sh
set -eu
arch=$1
test "$(uname -m)" = "$arch"
shift

install_dependencies() {
    sudo apt-get -o Acquire::Retries=3 update --error-on=any
    sudo apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
        build-essential flex bison bc libelf-dev libssl-dev pkg-config pahole libdw-dev \
        cpio rsync zstd xz-utils python3 kmod rpm dpkg-dev curl gnupg "$@"
}

case "$arch" in
    x86_64) install_dependencies qemu-system-x86 qemu-user ;;
    aarch64) install_dependencies qemu-system-arm ;;
    *) exit 2 ;;
esac

exec python3 -m ci.llvm --install "$@"
