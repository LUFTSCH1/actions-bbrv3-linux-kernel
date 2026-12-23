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

from ci.kernel_org import signed_tar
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


def source_hashes(archive: Path) -> dict[str, str]:
    """Bind the verified tarball and effective port to the full build matrix."""
    return {
        path.name: digest(path)
        for path in (archive, archive.with_suffix(".sign"), archive.with_name("bbr.patch"))
    }


def git_bytes(root: Path | str, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(root), *args])


def git(root: Path | str, *args: str) -> str:
    return git_bytes(root, *args).decode("utf-8")


def download(plan: BuildPlan, dest: Path) -> tuple[Path, str]:
    major, _, _ = version_key(plan["linux"])
    name: str = f"linux-{plan['linux']}.tar"
    base: str = f"https://cdn.kernel.org/pub/linux/kernel/v{major}.x"
    signer: str = signed_tar(base, name, dest, SIGNERS)
    return dest / (name + ".xz"), signer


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


def use_native_bbr(root: Path, bbr: BBR) -> BBR:
    """Expose v3 under Linux's existing TCP name and Kbuild target."""
    ipv4: Path = root / "net/ipv4"
    source: Path = ipv4 / bbr["file"]
    native: Path = ipv4 / "tcp_bbr.c"
    if source == native and bbr["name"] == "bbr":
        return bbr
    data: str = source.read_text(encoding="utf8")
    if bbr["name"] == "bbr3":
        data, count = re.subn(r'^([ \t]*\.name[ \t]*=[ \t]*)"bbr3"', r'\1"bbr"', data, flags=re.M)
        if count != 1:
            raise ValueError("Ambiguous BBR registration")
    if source != native:
        # Drop only the reviewed v1 help and the extra v3 choice. Keep the
        # v3 help, native default mapping and unrelated stable-tree changes.
        config: Path = ipv4 / "Kconfig"
        kconfig, blocks = re.subn(
            r'^config TCP_CONG_BBR\n\ttristate "BBR TCP"\n\tdefault n\n\thelp\n'
            r"(?:(?:\t |  )[^\n]*\n|\n)+config TCP_CONG_BBR3$",
            "config TCP_CONG_BBR",
            config.read_text(encoding="utf8"),
            flags=re.M,
        )
        kconfig, choices = re.subn(
            r'^\tconfig DEFAULT_BBR3\n\t\tbool "BBR3" if TCP_CONG_BBR3=y\n\n',
            "",
            kconfig,
            flags=re.M,
        )
        kconfig = re.sub(r'^\tdefault "bbr3" if DEFAULT_BBR3\n', "", kconfig, flags=re.M)
        if blocks != 1 or choices != 1 or re.search(r"\b(?:TCP_CONG|DEFAULT)_BBR3\b", kconfig):
            raise ValueError("Review split BBR Kconfig changes")
        makefile: Path = ipv4 / "Makefile"
        rules, removed = re.subn(
            r"^obj-\$\(CONFIG_TCP_CONG_BBR3\)[ \t]*\+=[ \t]*tcp_bbr3\.o\n",
            "",
            makefile.read_text(encoding="utf8"),
            flags=re.M,
        )
        if removed != 1 or "tcp_bbr3" in rules or "CONFIG_TCP_CONG_BBR3" in rules:
            raise ValueError("Review split BBR Kbuild changes")
        config.write_text(kconfig, encoding="utf8", newline="\n")
        makefile.write_text(rules, encoding="utf8", newline="\n")
        source.unlink()
        git(root, "add", "--", "net/ipv4/Kconfig", "net/ipv4/Makefile", "net/ipv4/tcp_bbr3.c")
    native.write_text(data, encoding="utf8", newline="\n")
    git(root, "add", "--", "net/ipv4/tcp_bbr.c")
    return algorithm(root)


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
    tracked: set[str] = set(paths)
    native: str = "net/ipv4/tcp_bbr.c"
    split: str = "net/ipv4/tcp_bbr3.c"
    if split in paths:
        if native in paths or not (root / native).is_file() or (root / split).exists():
            raise ValueError("Review overlapping BBR implementations")
        tracked.add(native)
    git(root, "add", "-f", "--", *sorted(p for p in tracked if (root / p).is_file()))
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
    staged: tuple[str, ...] = ("diff", "--cached", "--no-renames", "--no-ext-diff", "--no-textconv")
    actual: set[str] = set(git(root, *staged, "--name-only", original).splitlines())
    if not actual.issubset(paths):
        raise ValueError("Port touches files outside Google's change set")
    if f"net/ipv4/{bbr['file']}" not in actual:
        raise ValueError("The port did not change the selected BBR implementation")
    # A stable kernel may already contain a Google change. A reviewed
    # replacement may omit that file only if it already matches the tip.
    missing: list[str] = sorted(set(paths) - actual)
    if missing:
        omitted: str = git(root, *staged, "--name-only", tip, "--", *missing).strip()
        if omitted:
            raise ValueError(f"Port omitted Google changes: {omitted}")
    # Validate the raw port before moving v3 into the native Linux target.
    if bbr["file"] == "tcp_bbr3.c" and not {"net/ipv4/Kconfig", "net/ipv4/Makefile"} <= actual:
        raise ValueError("Missing split BBR build rules")
    bbr = use_native_bbr(root, bbr)
    output.write_bytes(git_bytes(root, *staged, "--full-index", "--binary", original))
    return bbr


def algorithm(root: Path) -> BBR:
    for suffix in ("3", ""):
        source: Path = root / f"net/ipv4/tcp_bbr{suffix}.c"
        if not source.is_file():
            continue
        code: str = source.read_text(encoding="utf8")
        names: list[str] = re.findall(r'^[ \t]*\.name\s*=\s*"(bbr3?)"', code, re.M)
        if len(names) > 1:
            raise ValueError("Ambiguous BBR registration")
        if names and re.search(r"^[ \t]*#\s*define\s+BBR_VERSION\s+3\b", code, re.M):
            return {"file": source.name, "name": names[0]}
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
    bbr: BBR = transplant(tree, base, tip, diff, port)
    manifest: SourceManifest = {
        **plan,
        "linux_signer": signer,
        "google_base": base,
        "google_tip": tip,
        "bbr": bbr,
        "source_sha256": source_hashes(archive),
        "port": str(port) if port.is_file() else None,
    }
    data: str = json.dumps(manifest, indent=2)
    (target / "manifest.json").write_text(data + "\n", encoding="utf-8")
    print(data)


if __name__ == "__main__":
    main()
