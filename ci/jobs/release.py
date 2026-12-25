"""Publish only after Pages deployment. The release body is the success marker."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote

from ci.core.artifacts import ASSETS
from ci.core.http import read_json
from ci.core.models import BuildPlan, Checkout, ReleaseManifest
from ci.jobs import job_parser
from ci.publish.downloads import release_assets, release_notes, upload_paths
from ci.upstream.planning import PreviousRelease, checkout, last_release, version_key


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
    plan: ReleaseManifest = json.loads((ASSETS / "manifest.json").read_text())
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
        paths: list[Path] = release_assets(ASSETS, Path(tmp), plan)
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
    parser: argparse.ArgumentParser = job_parser(__doc__)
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
