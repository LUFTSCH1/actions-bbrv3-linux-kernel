"""Prepare the common source bundle and record its provenance."""

import json
import subprocess
from pathlib import Path

from ci.core.artifacts import PLAN, ROOT, SOURCE, read_record
from ci.core.models import BBR, BuildPlan, SourceManifest
from ci.core.transfer import download_input
from ci.jobs import job_parser
from ci.upstream.archives import (
    NVIDIA_COMMIT,
    NVIDIA_SOURCE,
    download,
    nvidia_archive,
    source_hashes,
)
from ci.upstream.bbr import resolve_google, transplant, verified_base


# Build the common source bundle once. Reject an unexpected NVIDIA archive before touching the
# source checkout.
# https://docs.github.com/en/repositories/working-with-files/using-files/downloading-source-code-archives#stability-of-source-code-archives
# https://curl.se/docs/manpage.html#--proto
def main() -> None:
    job_parser(__doc__).parse_args()
    plan = read_record(PLAN.read_text(), BuildPlan)
    target: Path = SOURCE
    target.mkdir(parents=True, exist_ok=True)
    archive, signer = download(plan, target)
    download_input(
        f"https://codeload.github.com/NVIDIA/open-gpu-kernel-modules/tar.gz/{NVIDIA_COMMIT}",
        target / NVIDIA_SOURCE,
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
    port: Path = ROOT / "patches" / series / f"{tip}.patch"
    diff: Path = target / "bbr.patch"
    bbr: BBR = transplant(tree, base, tip, diff, port)
    manifest: SourceManifest = {
        **plan,
        "linux_signer": signer,
        "google_base": base,
        "google_tip": tip,
        "bbr": bbr,
        "source_sha256": source_hashes(archive),
        "port": port.relative_to(ROOT).as_posix() if port.is_file() else None,
    }
    data: str = json.dumps(manifest, indent=2)
    (target / "manifest.json").write_text(data + "\n", encoding="utf-8")
    print(data)


if __name__ == "__main__":
    main()
