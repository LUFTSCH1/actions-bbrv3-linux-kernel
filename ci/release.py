"""Publish only after Pages deployment. The release body is the success marker."""

import argparse
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from string import Template

from ci.models import LLVM, Checkout, ReleaseManifest
from ci.naming import ARCHES, FORMATS, NVIDIA_VERSION, PACKAGE, homepage, kernel_abi
from ci.pages import base_url
from ci.plan import checkout


# A verified checksum file covers only its named assets. Refuse extra uploads, duplicate entries
# and symlinks, allowing just the list and its two detached signatures outside the list.
# https://cli.github.com/manual/gh_release_create#options
# https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
def release_assets(directory: Path) -> list[Path]:
    # The preceding verification step checks every listed file. Also reject
    # unlisted files that a wildcard upload would publish without signatures.
    lines: list[str] = (directory / "SHA256SUMS").read_text().splitlines()
    names: set[str] = {line.split("  ", 1)[1] for line in lines}
    # Every matrix link in the release body must resolve to a signed attachment. A complete
    # checksum file for an incomplete matrix would otherwise pass signature verification.
    # https://docs.github.com/en/repositories/releasing-projects-on-github/linking-to-releases#linking-to-an-older-release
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


# Generate every asset link from the build matrix. Release notes render outside the repository
# tree, so pin documentation and downloads to this release, including on forks.
# https://docs.github.com/en/repositories/releasing-projects-on-github/linking-to-releases#linking-to-an-older-release
# https://docs.github.com/en/get-started/writing-on-github/working-with-advanced-formatting/organizing-information-with-tables#creating-a-table
def artifact_table(tag: str) -> str:
    rows: list[str] = []
    for fmt in FORMATS:
        cells: list[str] = [fmt.upper()]
        for arch in ARCHES:
            prefix: str = f"{homepage()}/releases/download/{tag}/{fmt}-{arch}"
            cells.append(f"[模块]({prefix}-modules.txt) · [配置]({prefix}-kernel.config)")
        rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows)


# Group user-visible defaults and drivers together. Resolve placeholders strictly so a typo
# fails the preview. Keep the planner's machine-readable markers outside the editable template.
# https://keepachangelog.com/en/1.1.0/#principles
# https://docs.python.org/3.11/library/string.html#template-strings
# https://docs.python.org/3.11/library/datetime.html#datetime.datetime.fromtimestamp
def release_notes(plan: ReleaseManifest, site: str) -> str:
    llvm: LLVM = plan["llvm"]
    source: str = (
        f"APT `{llvm['package']}`" if "package" in llvm else "ClangBuiltLinux (kernel.org)"
    )
    expiry: datetime = datetime.fromtimestamp(plan["gpg_expires"], UTC)
    template: Template = Template(Path(__file__).with_suffix(".md").read_text(encoding="utf-8"))
    body: str = template.substitute(
        repo=homepage().removeprefix("https://github.com/"),
        site=site,
        tag=plan["tag"],
        linux=plan["linux"],
        google_tip=plan["google_tip"],
        google_short=plan["google_tip"][:12],
        package=PACKAGE,
        abi=plan["abi"],
        apk_abi=kernel_abi(plan, "apk"),
        nvidia=NVIDIA_VERSION,
        artifacts=artifact_table(plan["tag"]),
        ubuntu=llvm["ubuntu"],
        llvm=llvm["version"],
        toolchain=source,
        llvm_short=llvm["commit"][:12],
        llvm_commit=llvm["commit"],
        object_format=plan["object_format"],
        commit=plan["commit"],
        identity=plan["identity"],
        fingerprint=plan["fingerprint"],
        expiry=expiry.strftime("%Y-%m-%d %H:%M:%S"),
        archive_pin=plan["keys"]["archive.asc"],
        apk_pin=plan["keys"]["kvmnet.ec.pub"],
        mldsa_pin=plan["keys"]["kvmnet.mldsa.pub"],
    )
    return (
        f"{body}\n<!-- kvmnet-gpg-expires:{plan['gpg_expires']} -->\n"
        f"<!-- kvmnet:{plan['identity']} -->\n"
    )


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
    if preview:
        print(release_notes(plan, "**发布预览，链接在正式发布后生效。请勿导入试跑公钥。**"), end="")
        return
    notes: str = release_notes(plan, f"软件源根地址 `{base_url()}`")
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
    parser.add_argument("--preview", action="store_true")
    main(preview=parser.parse_args().preview)
