"""Collect the matrix, sign native repositories and stage publication."""

import argparse
import os

from ci.core.artifacts import ASSETS, SITE, read_record
from ci.core.models import BuildPlan, RepositoryManifest
from ci.jobs import job_parser
from ci.publish.collect import collect
from ci.publish.indexes import apk, apt, rpm
from ci.publish.keys import prepare_keys, signing_home, take_signing_keys
from ci.publish.site import publish_files, stage_sources


# Keep the workflow's production switch explicit and remove private inputs before launching
# any process that verifies public artifacts.
# https://docs.github.com/en/actions/reference/security/secure-use#use-secrets-for-sensitive-information
def main() -> None:
    parser: argparse.ArgumentParser = job_parser(__doc__)
    parser.add_argument("--production", action="store_true")
    options: argparse.Namespace = parser.parse_args()
    secrets: dict[str, str] | None = take_signing_keys(options.production)
    # Actions supplies the independent planner output for both modes. Only a local
    # trial may collect without it. GitHub sets GITHUB_ACTIONS=true on the runner.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#needs-context
    # https://docs.github.com/en/actions/reference/workflows-and-actions/variables#default-environment-variables
    raw = os.environ.get("EXPECTED_PLAN")
    if raw is None and (options.production or os.environ.get("GITHUB_ACTIONS") == "true"):
        raise ValueError("Signing this release requires EXPECTED_PLAN")
    expected = read_record(raw, BuildPlan) if raw is not None else None
    SITE.mkdir()
    ASSETS.mkdir()
    plan: RepositoryManifest = collect(expected)
    stage_sources(plan)
    with signing_home() as home:
        identity, ec, pq = prepare_keys(home, secrets)
        del secrets
        apt(plan, identity["fingerprint"])
        rpm(home, identity["fingerprint"])
        apk(ec)
        publish_files(plan, identity, pq)


if __name__ == "__main__":
    main()
