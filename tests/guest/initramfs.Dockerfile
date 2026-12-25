# Use a fixed Debian release for native tools and export only the assembled guest filesystem from
# the scratch stage.
# https://docs.docker.com/build/building/multi-stage/#use-multi-stage-builds
# Keep the guest CPU baseline independent of Ubuntu runner package variants.
FROM debian:13-slim AS build
# Refresh indexes in the install layer so a cached package list cannot outlive its sources. Abort
# if any index failed.
# https://docs.docker.com/build/building/best-practices/#apt-get
# https://manpages.debian.org/trixie/apt/apt-get.8.en.html#OPTIONS
RUN apt-get -o Acquire::Retries=3 update --error-on=any && apt-get install -y --no-install-recommends \
    busybox-static gcc iproute2 kmod libc6-dev netbase nftables runc

# Copy just the inputs consumed by the guest builder. Keep the package layer reusable when only a
# probe changes.
# https://docs.docker.com/reference/dockerfile/#copy
# https://docs.docker.com/reference/dockerfile/#run
WORKDIR /src
COPY initramfs.sh init.sh oci.json tcp.c ./
RUN sh initramfs.sh /guest

# Start from an empty root so the exported tree excludes compilers and build-time package indexes.
# https://docs.docker.com/reference/dockerfile/#from
# https://docs.docker.com/reference/dockerfile/#copy
FROM scratch
COPY --from=build /guest/ /
