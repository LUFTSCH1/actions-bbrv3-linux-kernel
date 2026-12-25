#!/bin/sh
# APT is only used when the exact release commit is still in both indexes.
set -eu
# Use the host codename and remove the optional Debian epoch only when calculating the major
# package suffix.
# https://man7.org/linux/man-pages/man5/os-release.5.html#OPTIONS
# https://manpages.debian.org/trixie/dpkg-dev/deb-version.7.en.html#DESCRIPTION
package=$1
. /etc/os-release
upstream=${package#*:}
major=${upstream%%.*}
printf 'Installing LLVM packages %s\n' "$package"
# Use the fingerprint published with the LLVM repository instructions. Signed-By restricts trust
# to the selected key and source.
# https://apt.llvm.org/
# https://manpages.debian.org/trixie/apt/sources.list.5.en.html#THE_DEB_AND_DEB-SRC_TYPES:_OPTIONS
fingerprint=6084F3CF814B57C1CF12EFD515CF4D18AF4F7421
# The sandboxed _apt user must be able to traverse the temporary directory and read this public
# key. Only its owner can write the files.
# https://manpages.debian.org/trixie/apt/sources.list.5.en.html#THE_DEB_AND_DEB-SRC_TYPES:_OPTIONS
# https://curl.se/docs/manpage.html#--proto
tmp=$(mktemp -d /tmp/kvmnet-apt.XXXXXXXX)
trap 'rm -rf "$tmp"' EXIT
chmod 755 "$tmp"
# Ignore ambient curl configuration and bound each small public-key transfer.
# https://curl.se/docs/manpage.html#--disable
# https://curl.se/docs/manpage.html#--connect-timeout
# https://curl.se/docs/manpage.html#--max-time
curl --disable -fsSL --proto '=https' --connect-timeout 15 --max-time 60 --retry 4 https://apt.llvm.org/llvm-snapshot.gpg.key \
    -o "$tmp/llvm.asc"
# Override just the main list for these commands. Keep Ubuntu's sources.list.d enabled for base
# dependencies and leave no permanent LLVM repository.
# https://manpages.debian.org/trixie/apt/apt.conf.5.en.html#DIRECTORIES
# https://manpages.debian.org/trixie/apt/apt-secure.8.en.html#SIGNED_REPOSITORIES
if [ -f /etc/apt/sources.list ]; then
    cp /etc/apt/sources.list "$tmp/sources.list"
fi
printf '\ndeb [signed-by=%s/llvm.asc,%s] https://apt.llvm.org/%s/ llvm-toolchain-%s-%s main\n' \
    "$tmp" "$fingerprint" "$VERSION_CODENAME" "$VERSION_CODENAME" "$major" >> "$tmp/sources.list"
chmod 644 "$tmp/llvm.asc" "$tmp/sources.list"

llvm_apt() {
    sudo apt-get -o "Dir::Etc::sourcelist=$tmp/sources.list" -o Acquire::Retries=3 "$@"
}
# Request exact package versions and check dpkg's installed revisions. A moving branch can advance
# between planning and installation.
# https://manpages.debian.org/trixie/apt/apt-get.8.en.html#OPTIONS
# https://manpages.debian.org/trixie/dpkg/dpkg-query.1.en.html#OPTIONS
llvm_apt update --error-on=any
llvm_apt install -y --no-install-recommends \
    "clang-$major=$package" "lld-$major=$package" "llvm-$major=$package"
for tool in clang lld llvm; do
    # A half-configured package also reports its version. Require a
    # successful database read and a fully installed package.
    # https://manpages.debian.org/trixie/dpkg/dpkg-query.1.en.html#db:Status-Status
    # https://manpages.debian.org/trixie/dpkg/dpkg.1.en.html#Package_states
    installed=$(dpkg-query -W -f='${db:Status-Status} ${Version}' "$tool-$major")
    test "$installed" = "installed $package"
done
