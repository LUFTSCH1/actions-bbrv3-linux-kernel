"""Verify kernel.org's tarball, then transplant Google's TCP changes once."""

import hashlib
import json
import re
import subprocess
import tempfile
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Final

from ci.models import BBR, BuildPlan, SourceManifest
from ci.plan import GIT_OID, GOOGLE, version_key

SIGNERS: Final[dict[str, str]] = {
    "ABAF11C65A2970B130ABE3C479BE3E4300411886": "torvalds",
    "647F28654894E3BD457199BE38DBBDC86092693E": "gregkh",
    "E27E5D8A3403A2EF66873BBCDEA66FF797772CDC": "sashal",
}
HISTORY_DEPTH: Final[int] = 128
TCP_SOURCE: Final[str] = "net/ipv4/tcp.c"
# Exclude upstream documentation, experiments and deployment scripts.
SOURCE_PATHS: Final[tuple[str, ...]] = ("net/", "include/", "kernel/bpf/", "tools/include/")
ALLOWED: Final[re.Pattern[str]] = re.compile(
    r"(?:net/(?:ipv4|ipv6|core|mptcp)/|include/(?:linux|net|uapi/linux|trace/events)/"
    r"|kernel/bpf/|tools/include/(?:linux|uapi/linux)/)[a-zA-Z0-9_./-]+"
)


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def verified_sources(directory: Path, manifest: SourceManifest) -> tuple[Path, Path, Path]:
    """Verify the same source inputs before extraction and before signing."""
    version_key(manifest["linux"])
    archive: Path = directory / f"linux-{manifest['linux']}.tar.xz"
    signature: Path = archive.with_suffix(".sign")
    patch: Path = directory / "bbr.patch"
    if manifest["google_tip"] not in manifest["google"].values():
        raise ValueError("Google tip is outside the release plan")
    if manifest["linux_signer"] not in SIGNERS:
        raise ValueError("Unrecognized kernel.org signer in manifest")
    for path, expected in (
        (archive, manifest["linux_sha256"]),
        (signature, manifest["linux_signature_sha256"]),
        (patch, manifest["patch_sha256"]),
    ):
        if path.is_symlink() or not path.is_file() or digest(path) != expected:
            raise ValueError(f"Source artifact mismatch: {path.name}")
    return archive, signature, patch


def git_bytes(root: Path | str, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(root), *args])


def git(root: Path | str, *args: str) -> str:
    return git_bytes(root, *args).decode("utf-8")


def valid_signer(status: str) -> str:
    for line in status.splitlines():
        fields: list[str] = line.split()
        if fields[:2] == ["[GNUPG:]", "VALIDSIG"] and fields[-1] in SIGNERS:
            return fields[-1]
    raise ValueError("Signature did not match a kernel.org release key")


def download(plan: BuildPlan, dest: Path) -> tuple[Path, str]:
    major, _, _ = version_key(plan["linux"])
    name: str = f"linux-{plan['linux']}.tar"
    for suffix in (".xz", ".sign"):
        url: str = f"https://cdn.kernel.org/pub/linux/kernel/v{major}.x/{name}{suffix}"
        subprocess.run(
            [
                "curl",
                "-fsSL",
                "--proto",
                "=https",
                "--retry",
                "4",
                "-o",
                dest / (name + suffix),
                url,
            ],
            check=True,
        )
    archive: Path = dest / (name + ".xz")
    signature: Path = dest / (name + ".sign")
    with tempfile.TemporaryDirectory() as home:
        gpg: list[str] = ["gpg", "--batch", "--homedir", home]
        # WKD, then a fingerprint-specific fallback. Never trust a short key ID.
        for key, owner in SIGNERS.items():
            result: subprocess.CompletedProcess[bytes] = subprocess.run(
                [*gpg, "--auto-key-locate", "clear,wkd", "--locate-keys", f"{owner}@kernel.org"]
            )
            if result.returncode or subprocess.run([*gpg, "--list-keys", key]).returncode:
                subprocess.run(
                    [*gpg, "--keyserver", "hkps://keyserver.ubuntu.com", "--recv-keys", key]
                )
        with subprocess.Popen(["xz", "-dc", archive], stdout=subprocess.PIPE) as stream:
            status: str = subprocess.check_output(
                [*gpg, "--status-fd", "1", "--verify", signature, "-"],
                stdin=stream.stdout,
                text=True,
            )
            if stream.wait() != 0:
                raise ValueError("Corrupt Linux archive")
        signer: str = valid_signer(status)
    return archive, signer


def linux_remote(version: str) -> str:
    version_key(version)
    owner: str = "gregkh" if version.count(".") == 2 else "torvalds"
    return f"https://github.com/{owner}/linux.git"


def linux_history(version: str, since: int, fmt: str) -> set[str]:
    """Read only commits reachable from the official tag, including merged branches."""
    remote: str = linux_remote(version)
    tag: str = f"refs/tags/v{version}"
    cutoff: str = datetime.fromtimestamp(since, timezone.utc).isoformat()
    # Keep this shallow boundary separate from Google's. No trees or blobs needed.
    with tempfile.TemporaryDirectory() as db:
        git(db, "init", "-q", "--bare", f"--object-format={fmt}")
        git(db, "remote", "add", "linux", remote)
        git(
            db,
            "fetch",
            "--no-tags",
            "--filter=tree:0",
            f"--shallow-since={cutoff}",
            "linux",
            f"{tag}:{tag}",
        )
        commit: str = git(db, "rev-parse", tag + "^{commit}").strip()
        print(f"Linux history: {remote} {tag} {commit}", flush=True)
        return set(git(db, "rev-list", commit).splitlines())


def verified_base(root: Path, tip: str, version: str) -> str:
    """Find the newest Google first-parent commit already in the target Linux tree."""
    log: str = git(root, "log", "--first-parent", f"-{HISTORY_DEPTH}", "--format=%H %ct %P", tip)
    chain: list[list[str]] = [line.split() for line in log.splitlines()]
    # Allow for timestamp skew at merges. Fail closed if the histories do not meet.
    since: int = min(int(row[1]) for row in chain) - 7 * 86400
    fmt: str = git(root, "rev-parse", "--show-object-format").strip()
    official: set[str] = linux_history(version, since, fmt)
    for distance, (oid, _, *parents) in enumerate(chain):
        if oid in official:
            if distance == 0:
                raise ValueError(f"Google tip {tip} is already in Linux v{version}")
            print(f"Google BBR base: {oid}, first-parent distance: {distance}", flush=True)
            return oid
        if len(parents) > 1:
            raise ValueError(f"Review merge {oid} in Google BBR history before porting")
    raise ValueError(
        f"No upstream base for {tip} in Linux v{version} within {len(chain)} first-parent commits"
    )


def resolve_google(root: Path, heads: Mapping[str, str]) -> str:
    ids: list[str] = list(dict.fromkeys(heads.values()))
    if len({len(oid) for oid in ids}) != 1 or not all(GIT_OID.fullmatch(oid) for oid in ids):
        raise ValueError("Invalid or mixed Google commit IDs")
    # The Google object database is independent of the outer checkout.
    fmt: str = {40: "sha1", 64: "sha256"}[len(ids[0])]
    git(root, "init", "-q", f"--object-format={fmt}")
    git(root, "remote", "add", "origin", GOOGLE)
    git(
        root, "fetch", "--no-tags", "--filter=blob:none", f"--depth={HISTORY_DEPTH}", "origin", *ids
    )
    # Prefer a known descendant even if its committer clock went backwards.
    tips: set[str] = set(git(root, "merge-base", "--independent", *ids).splitlines())
    return max(
        (oid for oid in ids if oid in tips),
        key=lambda sha: int(git(root, "show", "-s", "--format=%ct", sha)),
    )


def changed_paths(root: Path, base: str, tip: str) -> list[str]:
    names: str = git(root, "diff", "--no-renames", "--name-only", base, tip, "--", *SOURCE_PATHS)
    paths: list[str] = names.splitlines()
    if not {"net/ipv4/tcp_bbr.c", "net/ipv4/tcp_bbr3.c"}.intersection(paths):
        raise ValueError("No TCP BBR changes in Google series")
    if len(paths) > 80 or any(not ALLOWED.fullmatch(p) or ".." in p for p in paths):
        raise ValueError(f"Review the scope of Google's changes: {paths}")
    return paths


def wire_default(root: Path) -> None:
    """Check the bbr3 Kconfig choice and its runtime name independently."""
    path: Path = root / "net/ipv4/Kconfig"
    if not path.exists():
        return
    data: str = path.read_text()
    if "config TCP_CONG_BBR3\n" not in data:
        return
    if algorithm(root)["name"] != "bbr3":
        raise ValueError("Unrecognized split BBR registration")
    original: str = data
    # The September 2026 series adds the choice but omits the string mapping.
    if "config DEFAULT_BBR3\n" not in data:
        entry: str = "config DEFAULT_BBR\n"
        if data.count(entry) != 1:
            raise ValueError("TCP default choice has changed")
        choice: str = 'config DEFAULT_BBR3\n\tbool "BBR v3" if TCP_CONG_BBR3=y\n\n'
        data = data.replace(entry, choice + entry)
    mappings: list[str] = re.findall(
        r"^[ \t]*default[ \t]+(\S+)[ \t]+if[ \t]+DEFAULT_BBR3\b", data, re.M
    )
    if not mappings:
        anchor: str = 'default "bbr" if DEFAULT_BBR\n'
        if data.count(anchor) != 1:
            raise ValueError("TCP default mapping has changed")
        data = data.replace(anchor, 'default "bbr3" if DEFAULT_BBR3\n\t' + anchor)
    elif mappings != ['"bbr3"']:
        raise ValueError("Unexpected TCP default mapping for BBR3")
    if data != original:
        path.write_text(data)
        git(root, "add", "--", "net/ipv4/Kconfig")


def port_ack_reset(root: Path, base: str, tip: str) -> bool:
    """Keep both tcp_disconnect() resets when they occupy the same insertion point."""
    path: Path = root / TCP_SOURCE
    anchor: bytes = b"\ttp->rcv_ooopack = 0;\n"
    credit: bytes = b"\ttp->rcv_collapse_credit = 0;\n"
    reset: bytes = b"\ttp->fast_ack_mode = 0;\n"
    if not path.is_file():
        return False
    stable: bytes = path.read_bytes()
    if stable.count(anchor) != 1 or anchor + credit not in stable or reset in stable:
        return False
    before: bytes = git_bytes(root, "show", f"{base}:{TCP_SOURCE}")
    after: bytes = git_bytes(root, "show", f"{tip}:{TCP_SOURCE}")
    # Never discard additional changes if Google later edits this file again.
    if before.count(anchor) != 1 or before.replace(anchor, anchor + reset) != after:
        return False
    path.write_bytes(stable.replace(anchor + credit, anchor + credit + reset))
    git(root, "add", "--", TCP_SOURCE)
    print("Preserved both TCP disconnect resets", flush=True)
    return True


def transplant(root: Path, base: str, tip: str, output: Path, port: Path | None = None) -> BBR:
    paths: list[str] = changed_paths(root, base, tip)
    git(root, "add", "-f", "--", *[p for p in paths if (root / p).is_file()])
    original: str = git(root, "write-tree").strip()
    if port and port.is_file():
        # Reviewed replacement diff, scoped to one series AND Google SHA.
        git(root, "apply", "--index", str(port.resolve()))
    else:
        remaining: list[str] = paths
        if TCP_SOURCE in paths and port_ack_reset(root, base, tip):
            remaining = [p for p in paths if p != TCP_SOURCE]
        patch: bytes = git_bytes(
            root, "diff", "--no-renames", "--full-index", base, tip, "--", *remaining
        )
        subprocess.run(
            ["git", "-C", root, "apply", "--3way", "--index", "-"], input=patch, check=True
        )
    wire_default(root)
    actual: list[str] = git(root, "diff", "--cached", "--name-only", original).splitlines()
    if not set(actual).issubset(paths):
        raise ValueError("Port touches files outside Google's change set")
    output.write_bytes(git_bytes(root, "diff", "--cached", "--full-index", original))
    return algorithm(root)


def algorithm(root: Path) -> BBR:
    for suffix in ("3", ""):
        source: Path = root / f"net/ipv4/tcp_bbr{suffix}.c"
        if not source.is_file():
            continue
        code: str = source.read_text(encoding="utf8")
        if not all(token in code for token in ("inflight_hi", "inflight_lo", "PROBE_UP")):
            continue
        name: re.Match[str] | None = re.search(r'\.name\s*=\s*"(bbr3?)"', code)
        if name and re.search(r"#define\s+BBR_VERSION\s+3\b", code):
            return {"file": source.name, "name": name[1], "sha256": digest(source)}
    raise ValueError("Expected Google's BBR v3 state machine and registered TCP name")


def main() -> None:
    plan: BuildPlan = json.loads(Path("work/plan.json").read_text())
    target: Path = Path("out/source")
    target.mkdir(parents=True, exist_ok=True)
    archive, signer = download(plan, target)
    tree: Path = Path("work/linux")
    tree.mkdir()
    subprocess.run(["tar", "-xJf", archive, "--strip-components=1", "-C", tree], check=True)
    tip: str = resolve_google(tree, plan["google"])
    print("Selected Google BBR tip:", tip, flush=True)
    base: str = verified_base(tree, tip, plan["linux"])
    series: str = ".".join(plan["version"].split(".")[:2])
    port: Path = Path("patches") / series / f"{tip}.patch"
    diff: Path = target / "bbr.patch"
    manifest: SourceManifest = {
        **plan,
        "linux_signer": signer,
        "linux_sha256": digest(archive),
        "linux_signature_sha256": digest(archive.with_suffix(".sign")),
        "google_base": base,
        "google_tip": tip,
        "bbr": transplant(tree, base, tip, diff, port),
        "patch_sha256": digest(diff),
        "port": str(port) if port.is_file() else None,
    }
    data: str = json.dumps(manifest, indent=2)
    (target / "manifest.json").write_text(data + "\n", encoding="utf-8")
    print(data)


if __name__ == "__main__":
    main()
