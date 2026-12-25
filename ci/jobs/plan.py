"""Resolve one build plan for the workflow."""

import argparse
import json
import os
import subprocess
import time

from ci.core.artifacts import PLAN
from ci.core.http import read_json
from ci.core.models import BuildPlan, Checkout, Plan
from ci.jobs import job_parser
from ci.upstream import llvm
from ci.upstream.planning import (
    GOOGLE,
    KERNEL,
    PreviousRelease,
    checkout,
    google_refs,
    last_release,
    plan,
    recipe,
    stable,
)


def main() -> None:
    parser: argparse.ArgumentParser = job_parser(__doc__)
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--force", action="store_true")
    options: argparse.Namespace = parser.parse_args()
    project: Checkout = checkout()
    # Request only v3 and dated candidates. A finite timeout keeps an unavailable remote from
    # blocking the whole planning job.
    # https://git-scm.com/docs/git-ls-remote.html#_options
    linux: str = stable(read_json(KERNEL))
    refs: str = subprocess.check_output(
        ["git", "ls-remote", GOOGLE, "refs/heads/v3", "refs/heads/bbr*v3-*", "refs/tags/bbr*v3-*"],
        text=True,
        timeout=90,
    )
    previous: PreviousRelease | None = (
        last_release(os.environ["GITHUB_REPOSITORY"]) if options.publish else None
    )
    request: Plan | None = plan(
        linux, google_refs(refs), recipe(), previous, int(time.time()), options.force
    )
    build: BuildPlan | None = None
    if request:
        # A scheduled poll can wait for the next interval when the two architectures are out of
        # sync. Explicit builds must report the missing tools as a failure.
        # https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule
        # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#adding-a-job-summary
        # Resolve LLVM once, after deduplication, so toolchain releases never trigger builds.
        try:
            build = {**request, **project, "llvm": llvm.resolve()}
        except llvm.PackagesPending as error:
            if (
                not options.publish
                or options.force
                or os.environ.get("GITHUB_EVENT_NAME") != "schedule"
            ):
                raise SystemExit(str(error)) from error
            message: str = f"{error} Will check again on the next poll."
            print(f"::notice title=Build deferred::{message}")
            if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
                with open(summary, "a", encoding="utf8") as report:
                    print(f"### Build deferred\n\n{message}", file=report)
        else:
            print(json.dumps(build, indent=2))
    else:
        print("Already published")
    # One physical record per job output. Compact JSON escapes embedded newlines and preserves one
    # immutable plan for all matrix jobs.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#setting-an-output-parameter
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as output:
            print("build=" + ("true" if build else "false"), file=output)
            print("plan=" + json.dumps(build, separators=(",", ":")), file=output)
            if build:
                print(f"ubuntu={build['llvm']['ubuntu']}", file=output)
    elif build:
        PLAN.parent.mkdir(exist_ok=True)
        PLAN.write_text(json.dumps(build, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
