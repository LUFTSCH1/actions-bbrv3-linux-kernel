"""Map Google BBR to the Linux build targets and resolve known TCP overlaps."""

import re
from typing import Final

# The diff3 ancestor distinguishes parallel additions from edits of the same field. Multiple
# conflict regions require manual review.
# https://git-scm.com/docs/git-config.html#Documentation/git-config.txt-mergeconflictStyle
# https://git-scm.com/docs/git-apply.html#Documentation/git-apply.txt---3way
CONFLICT: Final[re.Pattern[bytes]] = re.compile(
    rb"^<<<<<<< ours\n(.*?)^\|\|\|\|\|\|\| base\n(.*?)^=======\n(.*?)^>>>>>>> theirs\n",
    re.M | re.S,
)


# Only the congestion-control registration is public to TCP_CONGESTION. Require one registration
# and the upstream v3 constant, preserving internal symbols and module version.
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L73-L77
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L2204-L2211
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L2267-L2271
def bbr_source(source: bytes) -> bytes:
    """Keep the upstream implementation intact except for its public TCP name."""
    data, count = re.subn(rb'^([ \t]*\.name[ \t]*=[ \t]*)"bbr3?"', rb'\1"bbr"', source, flags=re.M)
    if count > 1:
        raise ValueError("Ambiguous BBR registration")
    if not count or not re.search(rb"^[ \t]*#\s*define\s+BBR_VERSION\s+3\b", data, re.M):
        raise ValueError("Expected Google's BBR v3 version and registered TCP name")
    return data


# Keep Google's v3 help under the original Linux symbol and remove the extra default choice.
# Refuse unfamiliar layouts or lingering split dependencies.
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/Kconfig#L666-L701
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/Kconfig#L732-L739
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


# Remove just the additional object mapping. Preserve the existing native rule and every unrelated
# object in the Makefile.
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/Makefile#L45-L50
# https://docs.kernel.org/kbuild/makefiles.html#goal-definitions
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


# Ignore only horizontal whitespace and single-line block comments for matching. Emit original
# source slices so comments and field boundaries survive.
# https://git-scm.com/docs/git-config.html#Documentation/git-config.txt-mergeconflictStyle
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
    # Both branches reset independent TCP state after rcv_ooopack. Preserve Linux's collapse
    # credit reset and Google's fast ACK reset in that order.
    # https://github.com/torvalds/linux/blob/v7.4/net/ipv4/tcp.c#L3502-L3510
    # https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp.c#L3484-L3492
    if name == "net/ipv4/tcp.c" and not base and anchor == b"tp->rcv_ooopack=0;":
        if (
            code(linux) != b"tp->rcv_collapse_credit=0;\n"
            or code(google) != b"tp->fast_ack_mode=0;\n"
        ):
            return None
        merged = linux + google
    # Google extends the recvmsg_inq bitfield while Linux follows it with BPF state. Keep the
    # upstream field terminator and the entire following Linux block.
    # https://github.com/torvalds/linux/blob/v7.4/include/linux/tcp.h#L234-L251
    # https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/include/linux/tcp.h#L232-L239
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
