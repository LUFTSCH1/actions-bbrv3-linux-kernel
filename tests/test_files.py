import ast
import io
import os
import re
import subprocess
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from ci.core.naming import PACKAGE, PROJECT_NAME, homepage
from ci.jobs import job_parser, release
from ci.publish.downloads import VERIFICATION_GUIDE
from tests.project import project_files

# Our review rule requires a reason and a nearby source. Match comment lines only so a URL
# used by the program itself does not satisfy the check. Reviewers check the actual claim.
# https://peps.python.org/pep-0008/#comments
# https://docs.kernel.org/process/coding-style.html#commenting
BASIS: re.Pattern[str] = re.compile(
    r"^[ \t]*(?:#|//) (?!https://)\S.*\n[ \t]*(?:#|//) https://\S+$", re.MULTILINE
)


# Check the simple ATX headings used in our Markdown guides. GitHub lowercases the text,
# removes punctuation, converts spaces to hyphens and numbers duplicate anchors from one.
# Ignore shell comments inside fenced examples.
# https://docs.github.com/en/get-started/writing-on-github/getting-started-with-writing-and-formatting-on-github/basic-writing-and-formatting-syntax#section-links
# https://spec.commonmark.org/0.31.2/#fenced-code-blocks
def section_ids(text: str) -> set[str]:
    headings: set[str] = set()
    fenced: bool = False
    for line in text.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        if fenced or not re.match(r"^#{1,6} +", line):
            continue
        title: str = line.lstrip("# ").rstrip().lower()
        base: str = re.sub(r"[^\w -]", "", title).replace(" ", "-")
        anchor: str = base
        n: int = 0
        while anchor in headings:
            n += 1
            anchor = f"{base}-{n}"
        headings.add(anchor)
    return headings


class Repository(unittest.TestCase):
    # GitHub redirects repository URLs after a rename, but project Pages URLs change. Check
    # the documented first-install commands against the upstream defaults even on forks.
    # https://docs.github.com/en/repositories/creating-and-managing-repositories/renaming-a-repository
    # https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages#types-of-github-pages-sites
    def test_public_installation_names(self) -> None:
        with patch.dict(os.environ, clear=True):
            upstream: str = homepage()
        self.assertEqual(upstream, f"https://github.com/LUFTSCH1/{PROJECT_NAME}")
        self.assertIn(f"({upstream}/releases)", Path("README.md").read_text(encoding="utf8"))
        installer: list[str] = Path("setup/install.sh").read_text(encoding="utf8").splitlines()
        self.assertIn(f"tracker={PACKAGE}", installer)
        self.assertIn(f"name={PROJECT_NAME}", installer)
        # The first fenced block is the whole interactive install. Check it in isolation so
        # a package name in the update notes cannot hide a missing command in the example.
        # https://spec.commonmark.org/0.31.2/#fenced-code-blocks
        # https://manpages.debian.org/trixie/dash/dash.1.en.html#noexec
        for guide in ("apt", "dnf", "apk"):
            with self.subTest(guide=guide):
                text: str = Path(f"docs/install/{guide}.md").read_text(encoding="utf8")
                block: str = text.partition("```sh\n")[2].partition("\n```")[0]
                subprocess.run(["sh", "-n"], input=block, text=True, check=True)
                self.assertNotIn("REPLACE_WITH_", block)
                self.assertIn(f"BASE=https://luftsch1.github.io/{PROJECT_NAME}", block.splitlines())
                package: str = f"{PACKAGE}@kvmnet" if guide == "apk" else f"install {PACKAGE}"
                self.assertIn(package, block)
                self.assertIn("kvmnet status", block.splitlines())

                # Compare the source declaration before shell expansion. Preserve the escaped
                # DNF $basearch and APK's explicit v3 tag. Only the base URL variable differs.
                # https://manpages.debian.org/trixie/dash/dash.1.en.html#Redirections
                # https://dnf.readthedocs.io/en/latest/conf_ref.html#variable-basearch-label
                # https://man.archlinux.org/man/extra/apk-tools/apk-repositories.5.en#FILE_FORMAT
                if guide == "apk":
                    source: str = next(s for s in block.splitlines() if s.startswith("printf 'v3 "))
                else:
                    start: int = block.index("cat > /etc/")
                    source = block[start : block.index("\nEOF\n", start) + len("\nEOF")]
                self.assertIn(source.replace("$BASE", "$base"), "\n".join(installer))

    # Compare bytes before newline translation. Relative links also have to work in a checkout
    # without a documentation renderer.
    # https://git-scm.com/docs/gitattributes.html#_checking_out_and_checking_in
    def test_text_and_relative_links(self) -> None:
        sections: dict[Path, set[str]] = {}
        for path in project_files():
            with self.subTest(path=path):
                text: str = path.read_bytes().decode("utf8")
                self.assertNotIn("\r", text)
                self.assertFalse(text.startswith("\ufeff"))
                self.assertTrue(text.endswith("\n"))
                if path.suffix == ".md":
                    # Validate links relative to the document, including references to a
                    # section of the current file. A renamed heading leaves the file intact.
                    # https://docs.github.com/en/get-started/writing-on-github/getting-started-with-writing-and-formatting-on-github/basic-writing-and-formatting-syntax#relative-links
                    for link in re.findall(r"\]\(([^) ]+)\)", text):
                        # The release template uses fully qualified, revision-pinned links.
                        # Resolve these against the local tree before ignoring external links.
                        # https://docs.github.com/en/repositories/working-with-files/using-files/getting-permanent-links-to-files#press-y-to-permalink-to-a-file-in-a-specific-commit
                        base: Path = path.parent
                        if link.startswith("https://github.com/$repo/blob/$commit/"):
                            base = Path(".")
                            link = link.split("/$commit/", 1)[1].replace(
                                "$guide", VERIFICATION_GUIDE
                            )
                        elif "://" in link:
                            continue
                        name, _, anchor = link.partition("#")
                        target: Path = base / name if name else path
                        self.assertTrue(target.is_file(), link)
                        if anchor and target.suffix == ".md":
                            if target not in sections:
                                sections[target] = section_ids(target.read_text(encoding="utf8"))
                            self.assertIn(anchor, sections[target], link)

    # Check each maintained source format offline. JSON has no comment syntax, so its consumer
    # documents the contract. A moving branch would invalidate a line-specific reference.
    # https://docs.github.com/en/repositories/working-with-files/using-files/getting-permanent-links-to-files#creating-a-permanent-link-to-a-code-snippet
    # https://www.rfc-editor.org/rfc/rfc8259.html#section-2
    def test_sources_document_their_basis(self) -> None:
        for path in project_files():
            if path.name == "LICENSE" or path.suffix in {".md", ".8", ".json"}:
                continue
            with self.subTest(path=path):
                text: str = path.read_text(encoding="utf8")
                self.assertIsNotNone(BASIS.search(text), "Missing rationale and source link")
                for url in re.findall(
                    r"(?m)^[ \t]*(?:#|//) (https://github\.com/\S+/blob/\S+)$", text
                ):
                    self.assertNotRegex(url, r"/blob/(?:main|master|HEAD)/")
                    self.assertRegex(url, r"#L[1-9]\d*(?:-L[1-9]\d*)?$")

    # Python 3.11 discovery skips nested directories without __init__.py. Check the
    # filesystem independently so an entire new test suite cannot silently disappear.
    # https://docs.python.org/3.11/library/unittest.html#test-discovery
    # https://docs.python.org/3.11/reference/import.html#regular-packages
    def test_python_packages_are_discoverable(self) -> None:
        for path in project_files():
            if path.parts[0] not in {"tests", "ci"} or path.suffix != ".py":
                continue
            with self.subTest(path=path):
                self.assertTrue(path.stem.isidentifier())
                for directory in path.parents:
                    if directory == Path("."):
                        break
                    self.assertTrue(directory.name.isidentifier())
                    self.assertTrue((directory / "__init__.py").is_file(), directory)

    # Check the commands actually dispatched by Actions and the tool installer. Help must work
    # without a plan, network or secrets. Reject partial flags before the job does any work.
    # https://docs.python.org/3.11/using/cmdline.html#cmdoption-m
    # https://docs.python.org/3.11/library/argparse.html#allow-abbrev
    def test_job_commands(self) -> None:
        sources = [*Path(".github/workflows").glob("*.yml"), *Path("ci/scripts").glob("*.sh")]
        called = {
            name
            for path in sources
            for name in re.findall(r"\bpython3 -m (ci\.[\w.]+)", path.read_text())
        }
        jobs = {f"ci.jobs.{p.stem}" for p in Path("ci/jobs").glob("[a-z]*.py")}
        self.assertEqual(called, jobs)
        self.assertIn("ci.jobs.sign", jobs)
        for job in sorted(jobs):
            with self.subTest(job=job):
                help_text = subprocess.check_output(
                    [sys.executable, "-m", job, "--help"], text=True
                )
                self.assertIn("--help", help_text)

    # Exercise abbreviations against a local parser only. A test must never invoke the actual
    # signing or publishing command to check that it would refuse a partial flag.
    # https://docs.python.org/3.11/library/argparse.html#allow-abbrev
    def test_production_switches_require_full_names(self) -> None:
        for flag in ("--production", "--publish"):
            parser = job_parser(None)
            parser.add_argument(flag, action="store_true")
            with (
                self.subTest(flag=flag),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as error,
            ):
                parser.parse_args([flag[:5]])
            self.assertEqual(error.exception.code, 2)

    # Exercise the actual CLI with both network operations replaced. Missing,
    # abbreviated or conflicting modes must fail before reading any artifacts.
    # https://docs.python.org/3.11/library/argparse.html#argparse.ArgumentParser.add_mutually_exclusive_group
    def test_release_dispatch(self) -> None:
        with (
            patch("ci.publish.github.release") as send,
            patch("ci.publish.github.check_deployment") as check,
        ):
            for args in (
                [],
                ["--pub"],
                ["--preview", "--publish"],
                ["--check-deployment", "--publish"],
            ):
                with (
                    self.subTest(args=args),
                    patch.object(sys, "argv", ["release", *args]),
                    redirect_stderr(io.StringIO()),
                    self.assertRaises(SystemExit) as error,
                ):
                    release.main()
                self.assertEqual(error.exception.code, 2)
            send.assert_not_called()
            check.assert_not_called()
            with patch.object(sys, "argv", ["release", "--check-deployment"]):
                release.main()
            check.assert_called_once_with()
            send.assert_not_called()
            with (
                patch.object(sys, "argv", ["release", "--preview"]),
                patch.dict(os.environ, GITHUB_OUTPUT="steps"),
            ):
                release.main()
            send.assert_called_once_with(preview=True, output=Path("steps"))
            send.reset_mock()
            with patch.object(sys, "argv", ["release", "--publish"]):
                release.main()
            send.assert_called_once_with(preview=False)
            workflow = Path(".github/workflows/release.yml").read_text()
            self.assertEqual(workflow.count("python3 -m ci.jobs.release --publish"), 1)

    # Import each job in a fresh process. Check transitive dependencies too, since a helper
    # can load a package writer or signing code indirectly. Allow the signer to replay the
    # shared kernel validation logic without importing builders.
    # https://docs.python.org/3.11/library/sys.html#sys.modules
    # https://docs.python.org/3.11/library/importlib.html#importlib.import_module
    def test_job_import_boundaries(self) -> None:
        probe = (
            "import importlib, sys\n"
            "importlib.import_module(sys.argv[1])\n"
            "print(*(m for m in sys.modules.copy() if m.startswith('ci.')), sep='\\n')"
        )
        for path in sorted(Path("ci/jobs").glob("[a-z]*.py")):
            job = f"ci.jobs.{path.stem}"
            with self.subTest(job=job):
                output = subprocess.check_output([sys.executable, "-c", probe, job], text=True)
                imported = set(output.splitlines())
                self.assertEqual({m for m in imported if m.startswith("ci.jobs.")}, {job})
                if path.stem != "build":
                    self.assertNotIn("ci.packaging", imported)
                    self.assertFalse(
                        {"ci.kernel.build", "ci.kernel.nvidia", "ci.kernel.amdgpu"} & imported
                    )
                if path.stem != "sign":
                    self.assertNotIn("ci.publish.keys", imported)

    # Source positions are one-based. Include the block immediately above a definition as
    # well as internal branch notes. Overload declarations share their implementation's policy.
    # https://docs.python.org/3.11/library/ast.html#ast.AST.lineno
    # https://docs.python.org/3.11/library/typing.html#typing.overload
    def test_ci_definitions_have_local_references(self) -> None:
        for path in Path("ci").rglob("*.py"):
            text: str = path.read_text(encoding="utf8")
            lines: list[str] = text.splitlines()
            for node in ast.parse(text).body:
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                if any(isinstance(d, ast.Name) and d.id == "overload" for d in node.decorator_list):
                    continue
                start: int = min((d.lineno for d in node.decorator_list), default=node.lineno) - 1
                while start and (not lines[start - 1].strip() or lines[start - 1].startswith("#")):
                    start -= 1
                with self.subTest(path=path, definition=node.name):
                    self.assertIsNotNone(BASIS.search("\n".join(lines[start : node.end_lineno])))

    # APT normally tolerates some transient index errors. Cover both spellings used by the
    # installer, CI wrappers and disposable test images. Retries alone do not change this mode.
    # https://manpages.debian.org/trixie/apt/apt-get.8.en.html#OPTIONS
    # https://github.com/Debian/apt/blob/2.9.26/apt-pkg/update.cc#L49-L61
    def test_apt_refresh_rejects_partial_indexes(self) -> None:
        for path in project_files():
            if path.suffix not in {".yml", ".yaml", ".sh", ".Dockerfile"} and path.name != "kvmnet":
                continue
            script: str = path.read_text(encoding="utf8").replace("\\\n", " ")
            for line in script.splitlines():
                if line.lstrip().startswith("#"):
                    continue
                for command in re.split(r"&&|\|\||;", line):
                    if re.search(r"\b(?:apt-get|llvm_apt)\b.*\bupdate\b", command):
                        with self.subTest(path=path, command=command):
                            self.assertRegex(
                                command, r"(?:--error-on|APT::Update::Error-Mode)=any\b"
                            )

    # Standalone downloads need the copyright and permission notice in the file itself.
    # https://opensource.org/license/mit
    def test_standalone_scripts_carry_the_project_license(self) -> None:
        license_text: str = Path("LICENSE").read_text(encoding="utf8")
        self.assertIn("Copyright (c) 2026 LUFTSCH1", license_text)
        header: str = "\n".join(("# " + line).rstrip() for line in license_text.splitlines())
        for path in ("setup/install.sh", "setup/verify-release.sh"):
            with self.subTest(path=path):
                self.assertTrue(Path(path).read_text().startswith(f"#!/bin/sh\n{header}\n"))

    # In our two-space YAML layout a step belongs directly under steps. Check the
    # adjacent comment block, ignoring the more deeply indented contents of run scripts.
    # actionlint separately validates the complete workflow syntax.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idsteps
    # https://spec.editorconfig.org/#supported-pairs
    def test_workflow_steps_have_local_references(self) -> None:
        for path in Path(".github/workflows").iterdir():
            if path.suffix not in {".yml", ".yaml"}:
                continue
            lines: list[str] = path.read_text(encoding="utf8").splitlines()
            prefix: str | None = None
            for index, line in enumerate(lines):
                if line.strip() == "steps:":
                    prefix = line.removesuffix("steps:") + "  "
                    continue
                if prefix is None or not line.strip() or line.lstrip().startswith("#"):
                    continue
                if not line.startswith(prefix):
                    prefix = None
                    continue
                if not line.startswith(prefix + "- "):
                    continue
                start: int = index
                while start and lines[start - 1].startswith(prefix + "#"):
                    start -= 1
                with self.subTest(path=path, step=line.strip()):
                    self.assertIsNotNone(BASIS.search("\n".join(lines[start:index])))

    # This project follows the official actions' major release series through Dependabot.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idstepsuses
    def test_actions_use_major_versions(self) -> None:
        for file in Path(".github/workflows").glob("*.yml"):
            actions: list[str] = re.findall(r"uses:\s+([^ \n]+)", file.read_text())
            self.assertTrue(actions)
            for name in actions:
                self.assertRegex(name, r"^actions/[\w-]+@v[1-9][0-9]*$")

    # Polls and manual runs share a publisher. Require one workflow-level queue, no job-level
    # queue keys and no cancellation. Check the exact syntax missing from actionlint 1.7.9.
    # https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency#example-queueing-multiple-pending-runs
    # https://github.com/rhysd/actionlint/blob/v1.7.9/parse.go#L678-L695
    def test_release_queue(self) -> None:
        workflow: str = Path(".github/workflows/release.yml").read_text()
        settings: list[str] = re.findall(
            r"(?m)^ *(?:concurrency|group|queue|cancel-in-progress):.*$", workflow
        )
        self.assertEqual(settings, ["concurrency:", "  group: kvmnet-release", "  queue: max"])
