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
from ci.naming import NVIDIA_VERSION
from ci.plan import GOOGLE, version_key
from ci.ports import resolve_overlap

SIGNERS: Final[dict[str, str]] = {
    "ABAF11C65A2970B130ABE3C479BE3E4300411886": "torvalds",
    "647F28654894E3BD457199BE38DBBDC86092693E": "gregkh",
    "E27E5D8A3403A2EF66873BBCDEA66FF797772CDC": "sashal",
}
HISTORY_DEPTH: Final[int] = 128
# Keep the compute driver in the reviewed recipe. Its firmware and user space
# must match the complete driver version, including the patch component.
NVIDIA_COMMIT: Final[str] = "f6913565e860631c94879f463d0f3e0a7e7da9e2"
NVIDIA_SHA256: Final[str] = "9080b037628855914531017babc5e66d04ce77cf32383fd11ce20de7c53daecb"
NVIDIA_SOURCE: Final[str] = f"open-gpu-kernel-modules-{NVIDIA_VERSION}.tar.gz"
NVIDIA_PATCH: Final[Path] = (
    Path(__file__).resolve().parents[1] / "patches/nvidia" / f"uvm-{NVIDIA_VERSION}.patch"
)
# Exclude upstream documentation, experiments and deployment scripts.
SOURCE_PATHS: Final[tuple[str, ...]] = ("net/", "include/", "kernel/bpf/", "tools/include/")
ALLOWED: Final[re.Pattern[str]] = re.compile(
    r"(?:net/(?:ipv4|ipv6|core|mptcp)/|include/(?:linux|net|uapi/linux|trace/events)/"
    r"|kernel/bpf/|tools/include/(?:linux|uapi/linux)/)[a-zA-Z0-9_./-]+"
)


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def nvidia_archive(directory: Path) -> Path:
    archive: Path = directory / NVIDIA_SOURCE
    if digest(archive) != NVIDIA_SHA256:
        raise ValueError("NVIDIA source differs from the pinned archive")
    return archive


def linux_archive(directory: Path, manifest: SourceManifest) -> Path:
    version_key(manifest["linux"])
    return directory / f"linux-{manifest['linux']}.tar.xz"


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
    # google_refs parsed the object IDs. The Google object database is
    # independent of the outer checkout, but all its refs must share a format.
    if len({len(oid) for oid in ids}) != 1:
        raise ValueError("Invalid or mixed Google commit IDs")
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
    if any(not ALLOWED.fullmatch(p) or ".." in p for p in paths):
        raise ValueError(f"Review the scope of Google's changes: {paths}")
    return paths


def wire_default(root: Path, bbr: BBR) -> None:
    """Check the bbr3 Kconfig choice and its runtime name independently."""
    path: Path = root / "net/ipv4/Kconfig"
    if not path.exists():
        return
    data: str = path.read_text()
    if not re.search(r"^[ \t]*config[ \t]+TCP_CONG_BBR3\b", data, re.M):
        return
    if bbr["name"] != "bbr3":
        raise ValueError("Unrecognized split BBR registration")
    original: str = data
    # The September 2026 series adds the choice but omits the string mapping.
    if not re.search(r"^[ \t]*config[ \t]+DEFAULT_BBR3\b", data, re.M):
        data, choices = re.subn(
            r"^([ \t]*)config[ \t]+DEFAULT_BBR\b",
            r'\1config DEFAULT_BBR3\n\1\tbool "BBR v3" if TCP_CONG_BBR3=y\n\n\g<0>',
            data,
            flags=re.M,
        )
        if choices != 1:
            raise ValueError("TCP default choice has changed")
    mappings: list[str] = re.findall(
        r"^[ \t]*default[ \t]+(\S+)[ \t]+if[ \t]+DEFAULT_BBR3\b", data, re.M
    )
    if not mappings:
        data, anchors = re.subn(
            r'^([ \t]*)default[ \t]+"bbr"[ \t]+if[ \t]+DEFAULT_BBR[ \t]*$',
            r'\1default "bbr3" if DEFAULT_BBR3\n\g<0>',
            data,
            flags=re.M,
        )
        if anchors != 1:
            raise ValueError("TCP default mapping has changed")
    elif mappings != ['"bbr3"']:
        raise ValueError("Unexpected TCP default mapping for BBR3")
    if data != original:
        path.write_text(data, encoding="utf-8", newline="\n")
        git(root, "add", "--", "net/ipv4/Kconfig")


def apply_google(root: Path, patch: bytes) -> None:
    """Use Git for all hunks, including clean edits in a conflicted file."""
    result: subprocess.CompletedProcess[bytes] = subprocess.run(
        ["git", "-C", root, "-c", "merge.conflictStyle=diff3", "apply", "--3way", "--index", "-"],
        input=patch,
    )
    if result.returncode == 0:
        return
    conflicts: list[str] = git(root, "diff", "--name-only", "--diff-filter=U").splitlines()
    if result.returncode != 1 or not conflicts:
        result.check_returncode()
    for name in conflicts:
        path: Path = root / name
        resolved: bytes | None = resolve_overlap(name, path.read_bytes())
        if resolved is None:
            raise ValueError(f"Unresolved Google BBR conflict in {name}")
        path.write_bytes(resolved)
        print(f"Resolved TCP overlap in {name}", flush=True)
    git(root, "add", "--", *conflicts)


def transplant(root: Path, base: str, tip: str, output: Path, port: Path | None = None) -> BBR:
    paths: list[str] = changed_paths(root, base, tip)
    git(root, "add", "-f", "--", *[p for p in paths if (root / p).is_file()])
    original: str = git(root, "write-tree").strip()
    if port and port.is_file():
        # Reviewed replacement diff, scoped to one series AND Google SHA.
        git(root, "apply", "--index", str(port.resolve()))
    else:
        patch: bytes = git_bytes(
            root, "diff", "--no-renames", "--full-index", base, tip, "--", *paths
        )
        apply_google(root, patch)
    bbr: BBR = algorithm(root)
    wire_default(root, bbr)
    actual: list[str] = git(root, "diff", "--cached", "--name-only", original).splitlines()
    if not set(actual).issubset(paths):
        raise ValueError("Port touches files outside Google's change set")
    output.write_bytes(git_bytes(root, "diff", "--cached", "--full-index", original))
    return bbr


def algorithm(root: Path) -> BBR:
    for suffix in ("3", ""):
        source: Path = root / f"net/ipv4/tcp_bbr{suffix}.c"
        if not source.is_file():
            continue
        code: str = source.read_text(encoding="utf8")
        name: re.Match[str] | None = re.search(r'\.name\s*=\s*"(bbr3?)"', code)
        if name and re.search(r"#define\s+BBR_VERSION\s+3\b", code):
            return {"file": source.name, "name": name[1]}
    raise ValueError("Expected Google's BBR v3 version and registered TCP name")


def main() -> None:
    plan: BuildPlan = json.loads(Path("work/plan.json").read_text())
    target: Path = Path("out/source")
    target.mkdir(parents=True, exist_ok=True)
    archive, signer = download(plan, target)
    subprocess.run(
        [
            "curl",
            "-fsSL",
            "--proto",
            "=https",
            "--retry",
            "4",
            "-o",
            target / NVIDIA_SOURCE,
            f"https://codeload.github.com/NVIDIA/open-gpu-kernel-modules/tar.gz/{NVIDIA_COMMIT}",
        ],
        check=True,
    )
    nvidia_archive(target)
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
        "google_base": base,
        "google_tip": tip,
        "bbr": transplant(tree, base, tip, diff, port),
        "port": str(port) if port.is_file() else None,
    }
    data: str = json.dumps(manifest, indent=2)
    (target / "manifest.json").write_text(data + "\n", encoding="utf-8")
    print(data)


if __name__ == "__main__":
    main()
