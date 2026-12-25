"""Read back the deployment selected by the Pages job."""

import os

from ci.core.artifacts import ASSETS
from ci.jobs import job_parser
from ci.publish import pages


# The deployment output includes custom domains. Verify exactly the signed release
# against that URL before the workflow can create a public release.
# https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages#deploying-github-pages-artifacts
def main() -> None:
    job_parser(__doc__).parse_args()
    base = pages.base_url(os.environ["PAGE_URL"])
    pages.verify(base, pages.published_files(ASSETS))


if __name__ == "__main__":
    main()
