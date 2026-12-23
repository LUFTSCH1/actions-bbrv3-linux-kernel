"""Verify kernel.org's tarball, then transplant Google's TCP changes once."""

import hashlib
import json
import os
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
from ci.ports import bbr_config, bbr_makefile, bbr_source, resolve_overlap

# Pin kernel.org release principals by primary fingerprint. The mailbox selects a WKD lookup. It
# does not authorize a new signer.
# https://www.kernel.org/category/signatures.html#important-fingerprints
# https://www.kernel.org/category/signatures.html#using-the-web-key-directory
SIGNERS: Final[dict[str, str]] = {
    "ABAF11C65A2970B130ABE3C479BE3E4300411886": "torvalds",
    "647F28654894E3BD457199BE38DBBDC86092693E": "gregkh",
    "E27E5D8A3403A2EF66873BBCDEA66FF797772CDC": "sashal",
}
# Bound the Google history to 128 commits as a review budget. Exhaustion must stop the port.
# https://git-scm.com/docs/git-log.html#_commit_limiting
HISTORY_DEPTH: Final[int] = 128
# Pin the source commit and compressed archive digest. GitHub can regenerate archives, so review
# changed bytes even for the same tree.
# https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/README.md#L16-L22
# https://docs.github.com/en/repositories/working-with-files/using-files/downloading-source-code-archives#stability-of-source-code-archives
# Keep the compute driver in the reviewed recipe. Its firmware and user space
# must match the complete driver version, including the patch component.
NVIDIA_COMMIT: Final[str] = "f6913565e860631c94879f463d0f3e0a7e7da9e2"
NVIDIA_SHA256: Final[str] = "9080b037628855914531017babc5e66d04ce77cf32383fd11ce20de7c53daecb"
NVIDIA_SOURCE: Final[str] = f"open-gpu-kernel-modules-{NVIDIA_VERSION}.tar.gz"
NVIDIA_PATCH: Final[Path] = (
    Path(__file__).resolve().parents[1] / "patches/nvidia" / f"uvm-{NVIDIA_VERSION}.patch"
)
# Google adds a second implementation. Map it to the existing Linux build target before computing
# any patch.
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/Makefile#L45-L50
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L2204-L2210
NATIVE: Final[str] = "net/ipv4/tcp_bbr.c"
SPLIT: Final[str] = "net/ipv4/tcp_bbr3.c"
# Our allowlist limits the imported series to networking code and matching headers. Inspect new
# paths on upstream changes.
# https://git-scm.com/docs/git-diff.html#_options
# Exclude upstream documentation, experiments and deployment scripts.
SOURCE_PATHS: Final[tuple[str, ...]] = ("net/", "include/", "kernel/bpf/", "tools/include/")
ALLOWED: Final[re.Pattern[str]] = re.compile(
    r"(?:net/(?:ipv4|ipv6|core|mptcp)/|include/(?:linux|net|uapi/linux|trace/events)/"
    r"|kernel/bpf/|tools/include/(?:linux|uapi/linux)/)[a-zA-Z0-9_./-]+"
)


# Stream large inputs and bind the exact compressed bytes. All runners compare these digests
# before extracting files.
# https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


# Check the exact reviewed NVIDIA archive digest again at each consumption point. A filename alone
# cannot attest to its contents.
# https://docs.github.com/en/repositories/working-with-files/using-files/downloading-source-code-archives#stability-of-source-code-archives
# https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
def nvidia_archive(directory: Path) -> Path:
    archive: Path = directory / NVIDIA_SOURCE
    if digest(archive) != NVIDIA_SHA256:
        raise ValueError("NVIDIA source differs from the pinned archive")
    return archive


# Use the upstream archive spelling even for an x.y release. The normalized x.y.0 is only for
# package versions.
# https://www.kernel.org/category/releases.html#releases-faq
def linux_archive(directory: Path, manifest: SourceManifest) -> Path:
    version_key(manifest["linux"])
    return directory / f"linux-{manifest['linux']}.tar.xz"


# Keep the same tar, detached signature and effective diff together across all six artifact
# downloads.
# https://github.com/actions/upload-artifact/blob/cf430e030ddbb5b0abf93d22962f4752f3646cd9/README.md#L80-L100
# https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
def source_hashes(archive: Path) -> dict[str, str]:
    """Bind the verified tarball and effective port to the full build matrix."""
    return {
        path.name: digest(path)
        for path in (archive, archive.with_suffix(".sign"), archive.with_name("bbr.patch"))
    }


# Run Git without a shell. Decode metadata only, since a patch can carry arbitrary bytes.
# https://docs.python.org/3.11/library/subprocess.html#subprocess.check_output
def git_bytes(root: Path | str, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(root), *args])


# Decode only commands whose textual output we parse. Keep arbitrary Git object content and patch
# bytes on the binary path.
# https://docs.python.org/3.11/library/subprocess.html#subprocess.check_output
def git(root: Path | str, *args: str) -> str:
    return git_bytes(root, *args).decode("utf-8")


# Fetch from the matching kernel.org major directory and require a valid signature over the
# uncompressed tar.
# https://www.kernel.org/category/signatures.html#using-gnupg-to-verify-kernel-signatures
def download(plan: BuildPlan, dest: Path) -> tuple[Path, str]:
    major, _, _ = version_key(plan["linux"])
    name: str = f"linux-{plan['linux']}.tar"
    base: str = f"https://cdn.kernel.org/pub/linux/kernel/v{major}.x"
    signer: str = signed_tar(base, name, dest, SIGNERS)
    return dest / (name + ".xz"), signer


# Use the mainline history for a final x.y and the stable history for x.y.z tags. Only the signed
# kernel.org archive supplies build files.
# https://www.kernel.org/category/releases.html#releases-faq
def linux_remote(version: str) -> str:
    version_key(version)
    owner: str = "gregkh" if version.count(".") == 2 else "torvalds"
    return f"https://github.com/{owner}/linux.git"


def linux_history(version: str, since: int, fmt: str) -> set[str]:
    """Read only commits reachable from the official tag, including merged branches."""
    remote: str = linux_remote(version)
    tag: str = f"refs/tags/v{version}"
    cutoff: str = datetime.fromtimestamp(since, timezone.utc).isoformat()
    # Keep independent shallow boundaries. A tree-less fetch still provides commit parents,
    # including merged branches on the Linux side.
    # https://git-scm.com/docs/git-fetch.html#_options
    # https://git-scm.com/docs/git-init.html#Documentation/git-init.txt---object-formatformat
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
        # Peel annotated Linux tags to a commit and walk all reachable parents. A networking
        # change can enter Linux through a merge.
        # https://git-scm.com/docs/git-rev-parse.html#SPECIFYING_REVISIONS
        # https://git-scm.com/docs/git-rev-list.html#_description
        commit: str = git(db, "rev-parse", tag + "^{commit}").strip()
        print(f"Linux history: {remote} {tag} {commit}", flush=True)
        return set(git(db, "rev-list", commit).splitlines())


def verified_base(root: Path, tip: str, version: str) -> str:
    """Find the newest Google first-parent commit already in the target Linux tree."""
    # Restrict the Google side to its first-parent chain. Reject intervening merges so no
    # unreviewed side branch enters the port. The seven-day cushion only widens the fetch window.
    # https://git-scm.com/docs/git-log.html#_commit_limiting
    # https://git-scm.com/docs/pretty-formats.html#_pretty_formats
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
    # Google and Linux must agree on commit IDs. A nested Git database must use their object
    # format even when the workflow checkout uses a different one.
    # https://git-scm.com/docs/git-init.html#Documentation/git-init.txt---object-formatformat
    # https://git-scm.com/docs/git-fetch.html#_options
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
    # Independent tips have no reachable descendant among the candidates. Only use commit time as
    # a tie-break for unrelated candidates.
    # https://git-scm.com/docs/git-merge-base.html#Documentation/git-merge-base.txt---independent
    # Prefer a known descendant even if its committer clock went backwards.
    tips: set[str] = set(git(root, "merge-base", "--independent", *ids).splitlines())
    return max(
        (oid for oid in ids if oid in tips),
        key=lambda sha: int(git(root, "show", "-s", "--format=%ct", sha)),
    )


# Disable rename detection to check both sides against the allowlist. Reject a series that
# contains no implementation change.
# https://git-scm.com/docs/git-diff.html#_options
def changed_paths(root: Path, base: str, tip: str) -> list[str]:
    names: str = git(root, "diff", "--no-renames", "--name-only", base, tip, "--", *SOURCE_PATHS)
    paths: list[str] = names.splitlines()
    if not {NATIVE, SPLIT}.intersection(paths):
        raise ValueError("No TCP BBR changes in Google series")
    if any(not ALLOWED.fullmatch(p) or ".." in p for p in paths):
        raise ValueError(f"Review the scope of Google's changes: {paths}")
    return paths


# A separate GIT_INDEX_FILE lets read-tree seed the complete input tree. Replace only specified
# entries and write an unreferenced tree, preserving upstream refs and the real index.
# https://git-scm.com/docs/git-read-tree.html#_description
# https://git-scm.com/docs/git-update-index.html#_using_cacheinfo_or_info_only
# https://git-scm.com/docs/git-write-tree.html#_description
def overlay(root: Path, tree: str, files: Mapping[str, bytes | None]) -> str:
    """Write an unreferenced tree without changing the checkout or its index."""
    with tempfile.TemporaryDirectory() as tmp:
        env: dict[str, str] = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}

        def index(*args: str, data: bytes | None = None) -> str:
            return (
                subprocess.check_output(["git", "-C", root, *args], env=env, input=data)
                .decode()
                .strip()
            )

        index("read-tree", tree)
        # Store raw blobs without worktree conversion. The overlaid C and Kbuild files use the
        # regular non-executable Git mode.
        # https://git-scm.com/docs/git-hash-object.html#_options
        # https://git-scm.com/docs/git-update-index.html#_using_cacheinfo_or_info_only
        for name, content in files.items():
            if content is None:
                index("update-index", "--force-remove", "--", name)
            else:
                oid: str = index("hash-object", "-w", "--stdin", data=content)
                index("update-index", "--add", "--cacheinfo", f"100644,{oid},{name}")
        return index("write-tree")


# Accept a single native source or Google's complete split implementation. A mixed layout needs
# review before choosing which source would be discarded.
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/Kconfig#L666-L700
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/Makefile#L47-L48
def native_series(root: Path, base: str, tip: str) -> tuple[str, str]:
    """Translate the Google inputs before Git compares them with stable Linux."""
    paths: list[str] = changed_paths(root, base, tip)
    if (root / SPLIT).exists() or (SPLIT in paths and NATIVE in paths):
        raise ValueError("Review overlapping BBR implementations")
    if SPLIT not in paths:
        code: bytes = git_bytes(root, "show", f"{tip}:{NATIVE}")
        translated: bytes = bbr_source(code)
        return base, tip if translated == code else overlay(root, tip, {NATIVE: translated})

    config: str = "net/ipv4/Kconfig"
    makefile: str = "net/ipv4/Makefile"
    if config not in paths or makefile not in paths or git(root, "ls-tree", base, "--", SPLIT):
        raise ValueError("Review split BBR build rules")
    # Use the verified target's v1 blob as the preimage for this complete replacement. Other TCP
    # files still use the real Google base for three-way merging.
    # https://git-scm.com/docs/git-apply.html#Documentation/git-apply.txt---3way
    # https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L73-L77
    files: dict[str, bytes | None] = {
        NATIVE: bbr_source(git_bytes(root, "show", f"{tip}:{SPLIT}")),
        SPLIT: None,
        config: bbr_config(git_bytes(root, "show", f"{tip}:{config}")),
        makefile: bbr_makefile(git_bytes(root, "show", f"{tip}:{makefile}")),
    }
    return overlay(root, base, {NATIVE: (root / NATIVE).read_bytes()}), overlay(root, tip, files)


# Three-way application records unresolved index stages. diff3 preserves the base for the two
# narrowly checked TCP overlaps. Propagate non-conflict failures.
# https://git-scm.com/docs/git-apply.html#Documentation/git-apply.txt---3way
# https://git-scm.com/docs/git-config.html#Documentation/git-config.txt-mergeconflictStyle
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


# Snapshot touched stable files before applying either the automatic diff or a reviewed
# series-and-commit replacement. Both paths must pass the same scope checks.
# https://git-scm.com/docs/git-write-tree.html#_description
# https://git-scm.com/docs/git-apply.html#_options
def transplant(root: Path, base: str, tip: str, output: Path, port: Path | None = None) -> BBR:
    base, tip = native_series(root, base, tip)
    paths: list[str] = changed_paths(root, base, tip)
    git(root, "add", "-f", "--", *(p for p in paths if (root / p).is_file()))
    original: str = git(root, "write-tree").strip()
    if port and port.is_file():
        git(root, "apply", "--index", str(port.resolve()))
    else:
        patch: bytes = git_bytes(
            root, "diff", "--no-renames", "--full-index", base, tip, "--", *paths
        )
        apply_google(root, patch)
    # Compare the staged result with that snapshot. Reject extra paths, omitted changes and
    # display-only text conversions before exporting a replayable binary patch.
    # https://git-scm.com/docs/git-diff.html#_description
    # https://git-scm.com/docs/diff-options.html#Documentation/diff-options.txt---full-index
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
    output.write_bytes(git_bytes(root, *staged, "--full-index", "--binary", original))
    return bbr


# Check the effective code after conflict resolution. A second source or any remaining
# registration rewrite would make the public TCP ABI ambiguous.
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L2204-L2210
# https://github.com/google/bbr/blob/674859761ded9f32690c7bdaf22ef585531452ed/net/ipv4/tcp_bbr3.c#L2267-L2271
def algorithm(root: Path) -> BBR:
    source: Path = root / NATIVE
    if not source.is_file() or (root / SPLIT).exists():
        raise ValueError("Expected a single native BBR v3 implementation")
    code: bytes = source.read_bytes()
    if bbr_source(code) != code:
        raise ValueError("Expected the native BBR v3 registration")
    return {"file": source.name, "name": "bbr"}


# Build the common source bundle once. Reject an unexpected NVIDIA archive before touching the
# source checkout.
# https://docs.github.com/en/repositories/working-with-files/using-files/downloading-source-code-archives#stability-of-source-code-archives
# https://curl.se/docs/manpage.html#--proto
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
    # Scope manual ports by Linux series and the exact Google tip. Record original commit IDs plus
    # the digest of what the builders actually apply.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idoutputs
    # https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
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
