#!/bin/sh
# Packages and probes run on the target machine. Reject incorrect runner placement before
# installing anything.
# https://docs.kernel.org/kbuild/llvm.html#cross-compiling
# https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idruns-on
set -eu
arch=$1
# Validate the exit status before using stdout as the runner identity.
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Simple_Commands
machine=$(uname -m)
test "$machine" = "$arch"
shift

# Install the Linux build prerequisites plus native packaging and test tools. Bound acquire
# retries and reject incomplete refreshes even if APT has old lists.
# https://docs.kernel.org/process/changes.html#current-minimal-requirements
# https://manpages.debian.org/trixie/apt/apt-get.8.en.html#OPTIONS
# https://manpages.debian.org/trixie/apt/apt.conf.5.en.html#THE_ACQUIRE_GROUP
install_dependencies() {
    sudo apt-get -o Acquire::Retries=3 update --error-on=any
    sudo apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
        build-essential flex bison bc libelf-dev libssl-dev pkg-config pahole libdw-dev \
        cpio rsync zstd xz-utils python3 kmod rpm dpkg-dev curl gnupg "$@"
}

# Select the system emulator for the guest. The x86 Checks runner also needs user emulation for
# the foreign initramfs probe.
# https://www.qemu.org/docs/master/system/arm/virt.html#supported-devices
# https://www.qemu.org/docs/master/system/invocation.html#hxtool-0
case "$arch" in
    x86_64) install_dependencies qemu-system-x86 qemu-user ;;
    aarch64) install_dependencies qemu-system-arm ;;
    *) exit 2 ;;
esac

# Hand off to the same version resolver used by the planner. The workflow passes its frozen
# manifest.
# https://docs.kernel.org/kbuild/llvm.html#the-llvm-argument
exec python3 -m ci.jobs.llvm --install "$@"
