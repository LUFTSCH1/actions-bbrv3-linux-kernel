"""Publish only after Pages deployment. The release body is the success marker."""

import argparse
import json
import os
import subprocess
from pathlib import Path
from string import Template
from urllib.parse import quote

from ci.metadata import read_json
from ci.models import BuildPlan, Checkout, Plan, ReleaseManifest
from ci.naming import ARCHES, FORMATS, homepage
from ci.plan import PreviousRelease, checkout, last_release, version_key


# A verified checksum file covers only its named assets. Refuse extra uploads, duplicate entries
# and symlinks, allowing just the list and its two detached signatures outside the list.
# https://cli.github.com/manual/gh_release_create#options
# https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
def release_assets(directory: Path) -> list[Path]:
    # The preceding verification step checks every listed file. Also reject
    # unlisted files that a wildcard upload would publish without signatures.
    lines: list[str] = (directory / "SHA256SUMS").read_text().splitlines()
    names: set[str] = {line.split("  ", 1)[1] for line in lines}
    # Require the final config and inventory for every target. The signatures alone would
    # also verify a checksum list generated from an incomplete matrix.
    # https://docs.kernel.org/kbuild/kbuild.html#modules-builtin
    # https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
    for fmt in FORMATS:
        for arch in ARCHES:
            prefix: str = f"{fmt}-{arch}"
            if not {f"{prefix}-modules.txt", f"{prefix}-kernel.config"} <= names:
                raise ValueError(f"Missing release attachments for {prefix}")
    expected: set[str] = names | {"SHA256SUMS", "SHA256SUMS.asc", "SHA256SUMS.mldsa"}
    paths: list[Path] = sorted(directory.iterdir())
    if (
        len(expected) != len(lines) + 3
        or {p.name for p in paths} != expected
        or any(p.is_symlink() or not p.is_file() for p in paths)
    ):
        raise ValueError("Release assets differ from the signed checksum list")
    return paths


# Link to the exact instructions used by this build, even in previews before the tag exists.
# Strict substitution catches unknown fields. Keep both planner markers outside the template.
# https://docs.github.com/en/repositories/working-with-files/using-files/getting-permanent-links-to-files#press-y-to-permalink-to-a-file-in-a-specific-commit
# https://docs.python.org/3.11/library/string.html#template-strings
def release_notes(plan: ReleaseManifest) -> str:
    template: Template = Template(Path(__file__).with_suffix(".md").read_text(encoding="utf-8"))
    body: str = template.substitute(
        repo=homepage().removeprefix("https://github.com/"),
        commit=plan["commit"],
    )
    return (
        f"{body}\n<!-- kvmnet-gpg-expires:{plan['gpg_expires']} -->\n"
        f"<!-- kvmnet:{plan['identity']} -->\n"
    )


# Concurrency serializes jobs but a retry can reuse an earlier plan after a newer release.
# Recheck both monotonic fields before each public write, including a release-only retry.
# https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs#re-running-failed-jobs-in-a-workflow
# https://docs.github.com/en/rest/releases/releases#get-the-latest-release
def require_newer(candidate: Plan) -> None:
    previous: PreviousRelease | None = last_release(os.environ["GITHUB_REPOSITORY"])
    if previous:
        linux, serial, _ = previous
        if version_key(candidate["linux"]) < version_key(linux) or candidate["serial"] <= serial:
            raise ValueError("Stale release plan. Start a new workflow run.")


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
    require_newer(candidate)


# Bind the target tag to the checked-out, signed project revision and its Git format. A default
# branch can advance while the build runs.
# https://git-scm.com/docs/git-rev-parse.html#SPECIFYING_REVISIONS
# https://cli.github.com/manual/gh_release_create#options
def main(*, preview: bool = False) -> None:
    files: Path = Path("assets")
    plan: ReleaseManifest = json.loads((files / "manifest.json").read_text())
    project: Checkout = checkout()
    if plan["commit"] != project["commit"] or plan["object_format"] != project["object_format"]:
        raise ValueError("Release target differs from the signed manifest")
    paths: list[Path] = release_assets(files)
    # Run the same renderer before deployment without a release token. Pass the final Markdown
    # on stdin to gh so shell expansion and option parsing cannot change its bytes.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#adding-a-job-summary
    # https://cli.github.com/manual/gh_release_create#options
    notes: str = release_notes(plan)
    if preview:
        print("**发布预览。试跑密钥仅供隔离测试。**\n")
        print(notes, end="")
        return
    require_newer(plan)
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
        main(preview=args.preview)
