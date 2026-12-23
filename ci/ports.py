"""Map Google BBR to the Linux build targets and resolve known TCP overlaps."""

import re
from typing import Final

# Git already merged the rest of each file. Only edit a single diff3 conflict.
CONFLICT: Final[re.Pattern[bytes]] = re.compile(
    rb"^<<<<<<< ours\n(.*?)^\|\|\|\|\|\|\| base\n(.*?)^=======\n(.*?)^>>>>>>> theirs\n",
    re.M | re.S,
)


def bbr_source(source: bytes) -> bytes:
    """Keep the upstream implementation intact except for its public TCP name."""
    data, count = re.subn(rb'^([ \t]*\.name[ \t]*=[ \t]*)"bbr3?"', rb'\1"bbr"', source, flags=re.M)
    if count > 1:
        raise ValueError("Ambiguous BBR registration")
    if not count or not re.search(rb"^[ \t]*#\s*define\s+BBR_VERSION\s+3\b", data, re.M):
        raise ValueError("Expected Google's BBR v3 version and registered TCP name")
    return data


def bbr_config(data: bytes) -> bytes:
    """Keep v3 help under the original choice and preserve unrelated changes."""
    data, blocks = re.subn(
        rb'^config TCP_CONG_BBR\n\ttristate "BBR TCP"\n\tdefault n\n\thelp\n'
        rb"(?:(?:\t |  )[^\n]*\n|\n)+config TCP_CONG_BBR3$",
        b"config TCP_CONG_BBR",
        data,
        flags=re.M,
    )
    data, choices = re.subn(
        rb'^\tconfig DEFAULT_BBR3\n\t\tbool "BBR3" if TCP_CONG_BBR3=y\n\n',
        b"",
        data,
        flags=re.M,
    )
    data = re.sub(rb'^\tdefault "bbr3" if DEFAULT_BBR3\n', b"", data, flags=re.M)
    if blocks != 1 or choices != 1 or re.search(rb"\b(?:TCP_CONG|DEFAULT)_BBR3\b", data):
        raise ValueError("Review split BBR Kconfig changes")
    return data


def bbr_makefile(data: bytes) -> bytes:
    data, count = re.subn(
        rb"^obj-\$\(CONFIG_TCP_CONG_BBR3\)[ \t]*\+=[ \t]*tcp_bbr3\.o\n",
        b"",
        data,
        flags=re.M,
    )
    if count != 1 or b"tcp_bbr3" in data or b"CONFIG_TCP_CONG_BBR3" in data:
        raise ValueError("Review split BBR Kbuild changes")
    return data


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
