"""Resolve the three independent TCP insertions that collide in stable Linux."""

import re
from typing import Final

# Git already merged the rest of each file. Only edit a single diff3 conflict.
CONFLICT: Final[re.Pattern[bytes]] = re.compile(
    rb"^<<<<<<< ours\n(.*?)^\|\|\|\|\|\|\| base\n(.*?)^=======\n(.*?)^>>>>>>> theirs\n",
    re.M | re.S,
)


def code(data: bytes) -> bytes:
    """Ignore horizontal spacing and one-line C comments only for matching."""
    return re.sub(rb"/\*.*?\*/|[ \t]+", b"", data)


def resolve_overlap(name: str, data: bytes) -> bytes | None:
    conflict: re.Match[bytes] | None = CONFLICT.search(data)
    if not conflict or data.count(b"<<<<<<< ") != 1:
        return None
    linux, base, google = conflict.groups()
    before: bytes = data[: conflict.start()]
    after: bytes = data[conflict.end() :]
    anchor: bytes = code(before.splitlines()[-1]) if before else b""
    merged: bytes
    if name == "net/ipv4/tcp.c" and not base and anchor == b"tp->rcv_ooopack=0;":
        if (
            code(linux) != b"tp->rcv_collapse_credit=0;\n"
            or code(google) != b"tp->fast_ack_mode=0;\n"
        ):
            return None
        merged = linux + google
    elif (
        name == "net/ipv4/Makefile"
        and not base
        and anchor == b"obj-$(CONFIG_TCP_CONG_BBR)+=tcp_bbr.o"
    ):
        if (
            b"CONFIG_TCP_CONG_BBR3" in before + linux + after
            or b"tcp_bbr3.o" in before + linux + after
        ):
            raise ValueError(f"Ambiguous TCP overlap in {name}")
        if (
            code(linux) != b"obj-$(CONFIG_TCP_CONG_ROCCET)+=tcp_roccet.o\n"
            or code(google) != b"obj-$(CONFIG_TCP_CONG_BBR3)+=tcp_bbr3.o\n"
        ):
            return None
        merged = google + linux
    elif name == "include/linux/tcp.h" and code(base) == b"recvmsg_inq:1;\n":
        # Extend the bitfield, preserving the complete Linux BPF block verbatim.
        field, _, bpf = linux.partition(b"\n")
        if (
            code(field) != b"recvmsg_inq:1;"
            or not code(bpf).startswith(b"#ifdefCONFIG_BPF\nu32bpf_tcp_ops_flags;\n")
            or code(google) != b"recvmsg_inq:1,\nfast_ack_mode:1,\ntlp_orig_data_app_limited:1;\n"
        ):
            return None
        merged = google + bpf
    else:
        return None
    return before + merged + after
