#!/bin/sh
# APT is only used when the exact release commit is still in both indexes.
set -eu
package=$1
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
llvm_apt install -y --no-install-recommends \
    "clang-$major=$package" "lld-$major=$package" "llvm-$major=$package"
for tool in clang lld llvm; do
    test "$(dpkg-query -W -f='${Version}' "$tool-$major")" = "$package"
done
