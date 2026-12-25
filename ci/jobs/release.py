"""Choose one release operation for this job."""

import os
from pathlib import Path

from ci.jobs import job_parser
from ci.publish import github


# Require an explicit mode before touching local artifacts or GitHub. A missing argument
# must never select the only operation that uploads files.
# https://docs.python.org/3.11/library/argparse.html#argparse.ArgumentParser.add_mutually_exclusive_group
def main() -> None:
    parser = job_parser(__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--check-deployment", action="store_true")
    mode.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    if args.check_deployment:
        github.check_deployment()
    elif args.preview:
        output = os.environ.get("GITHUB_OUTPUT")
        github.release(preview=True, output=Path(output) if output else None)
    else:
        github.release(preview=False)


if __name__ == "__main__":
    main()
