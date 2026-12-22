#!/bin/sh
# Use the native Ubuntu suite and keep the LLVM key out of global trust.
set -eu
arch=$1
test "$(uname -m)" = "$arch"
shift
package=$(python3 -m ci.llvm "$@")
case "$arch" in
    x86_64) set -- qemu-system-x86 qemu-user ;;
    aarch64) set -- qemu-system-arm ;;
    *) exit 2 ;;
esac

. /etc/os-release
upstream=${package#*:}
major=${upstream%%.*}
printf 'Installing LLVM packages %s\n' "$package"
fingerprint=6084F3CF814B57C1CF12EFD515CF4D18AF4F7421
tmp=$(mktemp -d /tmp/kvmnet-apt.XXXXXXXX)
trap 'rm -rf "$tmp"' EXIT
chmod 755 "$tmp"
curl -fsSL --proto '=https' --retry 4 https://apt.llvm.org/llvm-snapshot.gpg.key \
    -o "$tmp/llvm.asc"
# APT checks the full signer fingerprint as well as the repository signature.
# Keep Ubuntu's main list and the default sources.list.d entries for dependencies.
if [ -f /etc/apt/sources.list ]; then
    cp /etc/apt/sources.list "$tmp/sources.list"
fi
printf '\ndeb [signed-by=%s/llvm.asc,%s] https://apt.llvm.org/%s/ llvm-toolchain-%s-%s main\n' \
    "$tmp" "$fingerprint" "$VERSION_CODENAME" "$VERSION_CODENAME" "$major" >> "$tmp/sources.list"
chmod 644 "$tmp/llvm.asc" "$tmp/sources.list"

llvm_apt() {
    sudo apt-get -o "Dir::Etc::sourcelist=$tmp/sources.list" -o Acquire::Retries=3 "$@"
}
llvm_apt update --error-on=any
sudo apt-get -o Acquire::Retries=3 install -y --no-install-recommends build-essential flex bison bc \
    libelf-dev libssl-dev pkg-config pahole libdw-dev cpio rsync zstd xz-utils \
    python3 kmod rpm dpkg-dev "$@"
llvm_apt install -y --no-install-recommends \
    "clang-$major=$package" "lld-$major=$package" "llvm-$major=$package"
for tool in clang lld llvm; do
    test "$(dpkg-query -W -f='${Version}' "$tool-$major")" = "$package"
done
if [ -n "${GITHUB_ENV:-}" ]; then
    printf 'KVMNET_LLVM_VERSION=%s\n' "${upstream%%[~-]*}" >> "$GITHUB_ENV"
fi
