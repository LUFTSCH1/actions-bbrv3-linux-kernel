# Keep the guest CPU baseline independent of Ubuntu runner package variants.
FROM debian:13-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
    busybox-static gcc iproute2 kmod libc6-dev netbase nftables runc

WORKDIR /src
COPY initramfs.sh init.sh oci.json tcp.c ./
RUN sh initramfs.sh /guest

FROM scratch
COPY --from=build /guest/ /
