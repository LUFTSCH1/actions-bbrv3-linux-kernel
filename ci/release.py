"""Publish only after Pages deployment. The release body is the success marker."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path
from string import Template
from urllib.error import HTTPError
from urllib.parse import quote

from ci.downloads import (
    EVIDENCE,
    PAYLOADS,
    PUBLIC_KEYS,
    PUBLISHER_FILES,
    SIGNATURES,
    VERIFICATION,
    bundle,
    key_fields,
    package_downloads,
    signed_names,
    upload_paths,
)
from ci.metadata import read_json
from ci.models import BuildPlan, Checkout, ReleaseManifest
from ci.naming import (
    ARCHES,
    FORMATS,
    download_name,
    homepage,
    package_arch,
    package_names,
)
from ci.plan import PreviousRelease, checkout, last_release, version_key
from ci.source import digest


# Derive the public package list from the plan, never from a staging directory or glob.
# Extra signing inputs (e.g. a configuration served by Pages) are not release downloads.
# https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases#about-releases
# https://cli.github.com/manual/gh_release_create#options
def release_assets(directory: Path, output: Path, plan: ReleaseManifest) -> list[Path]:
    names: set[str] = signed_names(directory)
    # A signed list alone does not guarantee that all six builds supplied their final Kconfig
    # and inventory. Require both even though they travel inside the source download.
    # https://docs.kernel.org/kbuild/kbuild.html#modules-builtin
    # https://github.com/torvalds/linux/blob/v7.4/LICENSES/preferred/GPL-2.0#L153-L189
    if missing := set(EVIDENCE) - names:
        raise ValueError(f"Missing release attachments: {sorted(missing)}")
    packages = package_downloads(plan)
    payloads = [*PAYLOADS, *packages]
    required = {*PUBLISHER_FILES, *packages}
    paths: list[Path] = list(directory.iterdir())
    complete: set[str] = names.union(SIGNATURES)
    # Full offline verification follows every signed package name. Reject even a signed
    # extra package if the plan has no matching download. The signing job has all inputs,
    # while the publisher receives only the selected subset and the Pages license.
    # https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts
    if (
        len(set(packages)) != len(packages)
        or {n for n in names if n.endswith((".deb", ".rpm", ".apk"))} != set(packages)
        or not required <= complete
        or {p.name for p in paths} not in (complete, required)
        or any(p.is_symlink() or not p.is_file() for p in paths)
    ):
        raise ValueError("Release assets differ from the signed checksum list")
    # The signed manifest supplies the displayed digests. Check them against the exact files
    # entering this tag's verification bundle, independently of the current Pages deployment.
    # https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
    if plan["keys"] != {name: digest(directory / name) for name in PUBLIC_KEYS}:
        raise ValueError("Public keys differ from the release manifest")
    verification: Path = output / "verification.tar"
    bundle(verification, {name: directory / name for name in VERIFICATION}, plan["serial"])
    return [*(directory / name for name in payloads), verification]


# Link to this tag's download URLs. A latest-release link in an older release could mix
# incompatible ABIs. Group the split packages by installation choice, keeping shared DRM
# separate so users installing both GPU stacks download it once.
# https://docs.github.com/en/rest/releases/assets#get-a-release-asset
# https://docs.github.com/en/get-started/writing-on-github/working-with-advanced-formatting/organizing-information-with-tables#creating-a-table
def package_table(plan: ReleaseManifest, base: str) -> str:
    groups: tuple[dict[str, str], ...] = (
        {"image": "镜像", "meta": "跟踪包"},
        {"drm": "DRM"},
        {"nvidia": "模块", "nvidia-meta": "跟踪包"},
        {"amdgpu": "模块", "amdgpu-meta": "跟踪包"},
    )
    rows: list[str] = []
    for fmt in FORMATS:
        names = package_names(plan["abi"], fmt)
        for arch in ARCHES:
            machine = package_arch(fmt, arch)
            cells: list[str] = [fmt.upper(), machine]
            for group in groups:
                links: list[str] = [
                    f"[{label}]({base}/{download_name(plan, fmt, arch, role)})"
                    for role, label in group.items()
                    if role in names
                ]
                cells.append(" · ".join(links) or "—")
            rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows)


# Link to the exact instructions used by this build, even in previews before the tag exists.
# Strict substitution catches unknown fields. Keep both planner markers outside the template.
# https://docs.github.com/en/repositories/working-with-files/using-files/getting-permanent-links-to-files#press-y-to-permalink-to-a-file-in-a-specific-commit
# https://docs.python.org/3.11/library/string.html#template-strings
def release_notes(plan: ReleaseManifest) -> str:
    template: Template = Template(Path(__file__).with_suffix(".md").read_text(encoding="utf-8"))
    base: str = f"{homepage()}/releases/download/{plan['tag']}"
    body: str = template.substitute(
        tag=plan["tag"],
        packages=package_table(plan, base),
        repo=homepage().removeprefix("https://github.com/"),
        commit=plan["commit"],
        **key_fields(plan),
    )
    return (
        f"{body}\n<!-- kvmnet-gpg-expires:{plan['gpg_expires']} -->\n"
        f"<!-- kvmnet:{plan['identity']} -->\n"
    )


# Concurrency serializes jobs but a retry can reuse an earlier plan after a newer release.
# Recheck both monotonic fields before each public write, including a release-only retry.
# https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs#re-running-failed-jobs-in-a-workflow
# https://docs.github.com/en/rest/releases/releases#get-the-latest-release
def check_publication(candidate: BuildPlan) -> None:
    repo: str = os.environ["GITHUB_REPOSITORY"]
    previous: PreviousRelease | None = last_release(repo)
    if previous:
        linux, serial, _ = previous
        if version_key(candidate["linux"]) < version_key(linux) or candidate["serial"] <= serial:
            raise ValueError("Stale release plan. Start a new workflow run.")

    # GitHub ignores target_commitish when the tag already exists. Only a missing
    # ref permits automatic tag creation. Never retarget a conflicting tag.
    # https://docs.github.com/en/rest/releases/releases#create-a-release
    # https://docs.github.com/en/rest/git/refs#get-a-reference
    base: str = f"https://api.github.com/repos/{repo}"
    tag: str = quote(candidate["tag"])
    token: str = "Bearer " + os.environ["GH_TOKEN"]
    try:
        obj: object = read_json(f"{base}/git/ref/tags/{tag}", Authorization=token).get("object")
    except HTTPError as error:
        if error.code != 404:
            raise
        error.close()
        return
    # A lightweight tag points directly at a commit. For an annotated tag, resolve
    # the fully qualified ref. GitHub can return 422 for the abbreviated tags/<name>
    # even for an existing tag, for example git/git at v2.50.0.
    # https://docs.github.com/en/rest/git/tags#about-git-tags
    # https://docs.github.com/en/rest/commits/commits#get-a-commit
    # https://api.github.com/repos/git/git/commits/refs/tags/v2.50.0
    if isinstance(obj, dict):
        if obj.get("type") == "commit" and obj.get("sha") == candidate["commit"]:
            return
        if obj.get("type") == "tag":
            target: object = read_json(f"{base}/commits/refs/tags/{tag}", Authorization=token).get(
                "sha"
            )
            if target == candidate["commit"]:
                return
    raise ValueError("Release tag does not resolve to the planned commit")


# A full rerun keeps the original SHA even when it computes a new serial. Require the live
# branch tip before replacing Pages. Once deployed, archive those exact bytes even if the
# branch advances while we verify the site.
# https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs
# https://docs.github.com/en/rest/git/refs#get-a-reference
# https://docs.github.com/en/actions/reference/workflows-and-actions/variables#default-environment-variables
def check_deployment() -> None:
    candidate: BuildPlan = json.loads(os.environ["EXPECTED_PLAN"])
    repo: str = os.environ["GITHUB_REPOSITORY"]
    branch: str = quote(os.environ["GITHUB_REF_NAME"])
    head: object = read_json(
        f"https://api.github.com/repos/{repo}/git/ref/heads/{branch}",
        Authorization="Bearer " + os.environ["GH_TOKEN"],
    ).get("object")
    if not isinstance(head, dict) or head.get("sha") != candidate["commit"]:
        raise ValueError("Release branch moved. Start a new workflow run.")
    check_publication(candidate)


# Bind the target tag to the checked-out, signed project revision and its Git format. A default
# branch can advance while the build runs.
# https://git-scm.com/docs/git-rev-parse.html#SPECIFYING_REVISIONS
# https://cli.github.com/manual/gh_release_create#options
def main(*, preview: bool = False, output: Path | None = None) -> None:
    files: Path = Path("assets")
    plan: ReleaseManifest = json.loads((files / "manifest.json").read_text())
    project: Checkout = checkout()
    if plan["commit"] != project["commit"] or plan["object_format"] != project["object_format"]:
        raise ValueError("Release target differs from the signed manifest")
    # Run the same renderer before deployment without a release token. Pass the final Markdown
    # on stdin to gh so shell expansion and option parsing cannot change its bytes.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#adding-a-job-summary
    # https://cli.github.com/manual/gh_release_create#options
    notes: str = release_notes(plan)
    # Keep the verification container out of the input directory. It contains the signatures
    # themselves, so consumers authenticate the named members, never a self-referential checksum.
    # https://docs.python.org/3.11/library/tempfile.html#tempfile.TemporaryDirectory
    with tempfile.TemporaryDirectory() as tmp:
        paths: list[Path] = release_assets(files, Path(tmp), plan)
        if preview:
            # Emit the exact upload inputs only after verifying the signed file set.
            # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#setting-an-output-parameter
            if output is not None:
                upload_paths(plan, output)
            print("**发布预览**\n")
            print(notes, end="")
            return
        check_publication(plan)
        subprocess.run(
            [
                "gh",
                "release",
                "create",
                plan["tag"],
                "--target",
                plan["commit"],
                "--title",
                plan["tag"],
                "--notes-file",
                "-",
                "--latest",
                *paths,
            ],
            input=notes,
            encoding="utf-8",
            check=True,
        )


if __name__ == "__main__":
    parser: argparse.ArgumentParser = argparse.ArgumentParser()
    # Deployment preflight only reads GitHub. Keep it separate from uploading the assets.
    # https://docs.python.org/3.11/library/argparse.html#argparse.ArgumentParser.add_mutually_exclusive_group
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--check-deployment", action="store_true")
    args: argparse.Namespace = parser.parse_args()
    if args.check_deployment:
        check_deployment()
    else:
        output = os.environ.get("GITHUB_OUTPUT") if args.preview else None
        main(preview=args.preview, output=Path(output) if output else None)
