"""Exercise both object formats offline, including a nested Google checkout."""

import io
import json
import os
import re
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from ci.core.artifacts import digest
from ci.core.models import Checkout, Plan
from ci.core.naming import ARCHES, FORMATS, package_files
from ci.publish import github
from ci.publish.downloads import PAYLOADS, PUBLIC_KEYS, SIGNATURES, VERIFICATION, upload_paths
from ci.upstream.bbr import git, resolve_google
from ci.upstream.planning import PreviousRelease, checkout, google_refs, last_release, plan, recipe
from tests.fixtures import PLAN, SOURCE


# Choose each test repository's storage format explicitly so global Git defaults cannot hide a
# mixed-format assumption.
# https://git-scm.com/docs/git-init.html#Documentation/git-init.txt---object-formatformat
def fixture(path: Path, fmt: str, branch: str) -> str:
    path.mkdir()
    git(path, "init", "-q", "--object-format=" + fmt, "-b", branch)
    git(
        path,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "--allow-empty",
        "-qm",
        "fixture",
    )
    return git(path, "rev-parse", "HEAD").strip()


# Keep project and upstream object identities independent. Test full IDs across SHA-256 and SHA-1
# repositories.
# https://git-scm.com/docs/git-rev-parse.html#Documentation/git-rev-parse.txt---show-object-formatstorageinputoutputcompat
class GitFormats(unittest.TestCase):
    def test_sha256_project_and_independent_upstream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root: Path = Path(tmp)
            project: Path = root / "project"
            commit: str = fixture(project, "sha256", "main")
            with chdir(project), patch.dict(os.environ, GITHUB_SHA=commit):
                self.assertEqual(checkout(), {"commit": commit, "object_format": "sha256"})
                self.assertEqual(len(commit), 64)
                with patch.dict(os.environ, GITHUB_SHA=commit[:40]):
                    with self.assertRaisesRegex(ValueError, "commits differ"):
                        checkout()

            for fmt in ("sha1", "sha256"):
                with self.subTest(fmt=fmt):
                    source: Path = root / fmt
                    tip: str = fixture(source, fmt, "v3")
                    bundle: Path = source.with_suffix(".bundle")
                    git(source, "bundle", "create", str(bundle), "--all")
                    refs: dict[str, str] = google_refs(
                        git(project, "ls-remote", str(bundle), "refs/heads/v3")
                    )
                    work: Path = project / fmt
                    work.mkdir()
                    with (
                        patch("ci.upstream.bbr.GOOGLE", str(bundle)),
                        patch.dict(os.environ, GIT_DEFAULT_HASH="sha256"),
                    ):
                        self.assertEqual(resolve_google(work, refs), tip)
                    self.assertEqual(git(work, "rev-parse", "--show-object-format").strip(), fmt)
                    self.assertEqual(git(project, "rev-parse", "HEAD").strip(), commit)

    # Change a build input and a non-build file separately to establish exactly which tracked
    # blobs trigger a rebuild.
    # https://git-scm.com/docs/git-ls-files.html#_options
    def test_recipe_tracks_build_inputs_but_ignores_documentation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project: Path = Path(tmp) / "project"
            fixture(project, "sha256", "main")
            with chdir(project):
                previous: str = recipe()
                for name in (
                    "README.md",
                    "docs/maintainers/release.md",
                    "tests/upstream/test_plan.py",
                ):
                    path: Path = Path(name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("fixture")
                    git(project, "add", name)
                    self.assertEqual(recipe(), previous)
                for name in (
                    "LICENSE",
                    "ci/kernel/build.py",
                    "config/common/network.config",
                    "packaging/apk/daily",
                    "patches/7.4/fix.patch",
                    "packaging/common/kvmnet",
                    "setup/install.sh",
                    ".github/workflows/release.yml",
                ):
                    path = Path(name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("fixture")
                    git(project, "add", name)
                    current: str = recipe()
                    self.assertNotEqual(current, previous, name)
                    previous = current

    # Use deliberately inverted timestamps. Git ancestry must determine the descendant even with
    # clock skew.
    # https://git-scm.com/docs/git-merge-base.html#_description
    def test_google_descendant_wins_over_newer_parent_timestamp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source: Path = Path(tmp) / "upstream"
            parent: str = fixture(source, "sha1", "v3")
            git(source, "switch", "-qc", "bbr-v3-2026-10-01-01")
            with patch.dict(os.environ, GIT_COMMITTER_DATE="2001-01-01T00:00:00Z"):
                git(
                    source,
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=test@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "--allow-empty",
                    "-qm",
                    "child",
                )
            child: str = git(source, "rev-parse", "HEAD").strip()
            bundle: Path = source.with_suffix(".bundle")
            git(source, "bundle", "create", str(bundle), "--all")
            refs: dict[str, str] = google_refs(git(source, "ls-remote", str(bundle)))
            self.assertEqual(refs["v3"], parent)
            work: Path = Path(tmp) / "checkout"
            work.mkdir()
            with patch("ci.upstream.bbr.GOOGLE", str(bundle)):
                self.assertEqual(resolve_google(work, refs), child)

    # A rerun keeps the event SHA. Simulate both a later push and two builds of one
    # commit, including a legitimate rebuild with a higher serial and the same identity.
    # https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs
    # https://docs.github.com/en/rest/git/refs#get-a-reference
    def test_deploy_only_the_current_branch_and_a_newer_revision(self) -> None:
        inputs: Plan = plan("7.4", {"v3": "e" * 40}, "recipe", None, 100)
        commit: str = "d" * 64
        with (
            patch.dict(
                os.environ,
                GITHUB_REPOSITORY="owner/repo",
                GITHUB_REF_NAME="main",
                EXPECTED_PLAN=json.dumps({**PLAN, **inputs, "commit": commit}),
                GH_TOKEN="test",
            ),
            patch("ci.publish.github.last_release", return_value=None) as latest,
            patch("ci.publish.github.read_json", return_value={"object": {"sha": commit}}) as read,
        ):
            # A pre-existing tag can silently override --target. Check it on both
            # sides of deployment and distinguish missing refs from API failures.
            # https://docs.github.com/en/rest/releases/releases#create-a-release
            # https://docs.github.com/en/rest/git/refs#get-a-reference
            head: dict[str, object] = {"object": {"sha": commit}}
            tag_url: str = f"https://api.github.com/repos/owner/repo/git/ref/tags/{inputs['tag']}"
            missing: HTTPError = HTTPError(tag_url, 404, "missing", Message(), None)
            self.addCleanup(missing.close)
            read.side_effect = [head, missing]
            github.check_deployment()
            self.assertTrue(missing.closed)
            read.assert_any_call(
                "https://api.github.com/repos/owner/repo/git/ref/heads/main",
                Authorization="Bearer test",
            )
            read.assert_called_with(tag_url, Authorization="Bearer test")
            denied: HTTPError = HTTPError(tag_url, 403, "denied", Message(), None)
            self.addCleanup(denied.close)
            read.side_effect = [head, denied]
            with self.assertRaises(HTTPError):
                github.check_deployment()
            for obj in (None, {"type": "commit", "sha": "a" * 64}, {"type": "tree", "sha": commit}):
                read.side_effect = [head, {"object": obj}]
                with self.subTest(obj=obj), self.assertRaisesRegex(ValueError, "Release tag"):
                    github.check_deployment()
            read.side_effect = [head, {"object": {"type": "commit", "sha": commit}}]
            latest.return_value = ("7.4.0", 99, inputs["identity"])
            github.check_deployment()
            read.side_effect = None
            for linux, serial in (("7.4.0", 100), ("7.4.0", 101), ("7.4.1", 99)):
                latest.return_value = (linux, serial, inputs["identity"])
                with (
                    self.subTest(linux=linux, serial=serial),
                    self.assertRaisesRegex(ValueError, "Stale release plan"),
                ):
                    github.check_deployment()
            latest.return_value = None
            for ref in ({}, {"object": {"sha": commit[:40]}}, {"object": {"sha": "a" * 64}}):
                read.return_value = ref
                with self.assertRaisesRegex(ValueError, "branch moved"):
                    github.check_deployment()

    # A missing report input must stop both uploads. Check the actual sibling paths
    # and output delimiters independently of the code that builds the file sets.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#multiline-strings
    def test_exact_artifact_paths(self) -> None:
        inputs = plan("7.3.10", {"v3": "e" * 40}, "recipe", None, 100)
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            shared = {*VERIFICATION, "LICENSE", "install.sh"}
            trial = (
                shared
                | {"project-source.tar.gz"}
                | {
                    f"{fmt}-{arch}-{name}"
                    for fmt in FORMATS
                    for arch in ARCHES
                    for name in ("kernel.config", "modules.txt")
                }
            )
            publisher = (
                shared
                | {"source.tar"}
                | {
                    name
                    for fmt in FORMATS
                    for arch in ARCHES
                    for name in package_files(inputs, fmt, arch).values()
                }
            )
            assets = Path("assets")
            assets.mkdir()
            output = Path("step-output")
            for name in (trial | publisher) - {"project-source.tar.gz"}:
                (assets / name).touch()
            with self.assertRaisesRegex(ValueError, "project-source"):
                upload_paths(inputs, output)
            self.assertFalse(output.exists())
            (assets / "project-source.tar.gz").touch()
            (assets / "unrelated.log").touch()
            upload_paths(inputs, output)
            paths = output.read_text().splitlines()
            for key, expected_files in (("trial", trial), ("publisher", publisher)):
                self.assertEqual(paths.pop(0), f"{key}<<END_PATHS")
                end = paths.index("END_PATHS")
                self.assertCountEqual(paths[:end], [f"assets/{name}" for name in expected_files])
                paths = paths[end + 1 :]
            self.assertFalse(paths)

    # Check that release creation targets the complete project ID and that the saved release
    # marker can be read back.
    # https://cli.github.com/manual/gh_release_create#options
    # https://docs.github.com/en/rest/releases/releases#get-the-latest-release
    def test_release_uses_the_full_project_commit(self) -> None:
        project: Checkout = {"commit": "d" * 64, "object_format": "sha256"}
        inputs: Plan = plan("7.3.10", {"v3": "e" * 40}, "recipe", None, 100)
        with (
            tempfile.TemporaryDirectory() as tmp,
            chdir(tmp),
            patch.dict(os.environ, GITHUB_REPOSITORY="owner/repo", GH_TOKEN="test"),
            patch("ci.publish.github.read_json") as read,
            patch("ci.publish.github.checkout", return_value=project),
            patch("ci.publish.github.last_release", return_value=None) as latest,
            patch("ci.publish.github.subprocess.run") as run,
        ):
            path: Path = Path("assets/manifest.json")
            path.parent.mkdir()
            # Distinct fixture bytes catch a digest placed next to the wrong filename.
            # https://docs.python.org/3.11/library/hashlib.html#hashlib.file_digest
            for name in PUBLIC_KEYS:
                (path.parent / name).write_bytes(name.encode())
            pins: dict[str, str] = {name: digest(path.parent / name) for name in PUBLIC_KEYS}
            manifest: dict[str, object] = {
                **SOURCE,
                "builds": [],
                "repository_sha256": {},
                **inputs,
                **project,
                "fingerprint": "AB" * 20,
                "keys": pins,
                "gpg_expires": 1893456000,
            }
            path.write_text(json.dumps(manifest))
            checksums: Path = path.parent / "SHA256SUMS"
            checksums.write_text(f"{digest(path)}  manifest.json\n")
            with self.assertRaisesRegex(ValueError, "Missing release attachments"):
                github.release(preview=True)
            for filename in {*PAYLOADS, *VERIFICATION, "LICENSE"} - set(SIGNATURES):
                (path.parent / filename).touch()
            for fmt in FORMATS:
                for arch in ARCHES:
                    for package in package_files(inputs, fmt, arch).values():
                        (path.parent / package).touch()
                    for name in ("kernel.config", "modules.txt"):
                        (path.parent / f"{fmt}-{arch}-{name}").write_text("sample\n")
            checksums.write_text(
                "".join(f"{digest(p)}  {p.name}\n" for p in path.parent.iterdir() if p != checksums)
            )
            for suffix in ("asc", "mldsa"):
                (path.parent / f"SHA256SUMS.{suffix}").touch()
            changed: Path = path.parent / "archive.asc"
            changed.write_bytes(b"unrelated key")
            with self.assertRaisesRegex(ValueError, "Public keys differ"):
                github.release(preview=True)
            changed.write_bytes(changed.name.encode())
            with redirect_stdout(io.StringIO()) as preview:
                github.release(preview=True)
            self.assertIn("发布预览", preview.getvalue())
            run.assert_not_called()
            latest.assert_not_called()
            read.assert_not_called()
            # A tag can appear between Pages deployment and release creation. Resolve an
            # annotated tag to its commit, including a conflicting target on a retry.
            # https://docs.github.com/en/rest/commits/commits#get-a-commit
            annotated: dict[str, object] = {"object": {"type": "tag", "sha": "a" * 64}}
            read.side_effect = [annotated, {"sha": "b" * 64}]
            with self.assertRaisesRegex(ValueError, "Release tag"):
                github.release(preview=False)
            run.assert_not_called()
            read.side_effect = [annotated, {"sha": project["commit"]}]
            github.release(preview=False)
            read.assert_called_with(
                f"https://api.github.com/repos/owner/repo/commits/refs/tags/{inputs['tag']}",
                Authorization="Bearer test",
            )
            latest.return_value = (inputs["linux"], inputs["serial"] + 1, inputs["identity"])
            with self.assertRaisesRegex(ValueError, "Stale release plan"):
                github.release(preview=False)
            args: list[str] = run.call_args.args[0]
            self.assertEqual(args[args.index("--target") + 1], project["commit"])
            self.assertEqual(args[args.index("--notes-file") + 1], "-")
            data: dict[str, str] = {"tag_name": args[3], "body": run.call_args.kwargs["input"]}
            body: str = data["body"]
            self.assertTrue(preview.getvalue().endswith(body))
            self.assertNotIn("发布预览", body)
            self.assertIn("AB" * 20, body)
            self.assertIn("2030-01-01 00:00:00 UTC", body)
            for name, pin in pins.items():
                self.assertIn(f"| `{name}` | `{pin}` |", body)
            for guide in (
                "install/apt.md",
                "install/dnf.md",
                "install/apk.md",
                "reference/drivers.md",
                "install/verify.md#验证下载",
            ):
                self.assertIn(
                    f"(https://github.com/owner/repo/blob/{project['commit']}/docs/{guide})",
                    body,
                )
            # Check the actual gh upload operands, not the much larger signing directory.
            # A new CI artifact must never become a public download by accident.
            # https://cli.github.com/manual/gh_release_create#options
            # https://docs.github.com/en/get-started/writing-on-github/working-with-advanced-formatting/organizing-information-with-tables#creating-a-table
            public: set[str] = {
                name
                for fmt in FORMATS
                for arch in ARCHES
                for name in package_files(inputs, fmt, arch).values()
            }
            public.update({"install.sh", "source.tar", "verification.tar"})
            uploaded: list[str] = [Path(arg).name for arg in args[args.index("--latest") + 1 :]]
            self.assertEqual(len(public), 33)
            self.assertCountEqual(uploaded, public)
            prefix: str = f"https://github.com/owner/repo/releases/download/{inputs['tag']}/"
            self.assertCountEqual(
                re.findall(re.escape(prefix) + r"([a-zA-Z0-9_.+-]+)\)", body), public
            )
            self.assertNotIn("boot.log", body)
            with (
                patch("ci.upstream.planning.read_json", return_value=data),
                patch.dict(os.environ, GH_TOKEN="test"),
            ):
                with (
                    patch("ci.upstream.planning.time.time", return_value=1893456000),
                    patch("builtins.print") as warn,
                ):
                    previous: PreviousRelease | None = last_release("owner/repo")
                    self.assertIn("::warning::", warn.call_args.args[0])
            self.assertEqual(previous, ("7.3.10", 100, manifest["identity"]))
            # An incomplete matrix must fail even when the remaining files match the list.
            # https://docs.github.com/en/rest/releases/assets#upload-a-release-asset
            missing: Path = next(path.parent.glob("*.apk"))
            saved: str = checksums.read_text()
            missing.unlink()
            checksums.write_text(
                "".join(row for row in saved.splitlines(True) if missing.name not in row)
            )
            with self.assertRaisesRegex(ValueError, "signed checksum list"):
                github.release(preview=True)
            missing.touch()
            checksums.write_text(saved + saved)
            with self.assertRaisesRegex(ValueError, "Invalid signed checksum list"):
                github.release(preview=True)
            checksums.write_text(saved)
            (path.parent / "unlisted.deb").touch()
            with self.assertRaisesRegex(ValueError, "signed checksum list"):
                github.release(preview=False)
            checksums.write_text(saved + f"{digest(path.parent / 'unlisted.deb')}  unlisted.deb\n")
            with self.assertRaisesRegex(ValueError, "signed checksum list"):
                github.release(preview=True)
            path.write_text(json.dumps(dict(manifest, commit=project["commit"][:40])))
            with self.assertRaisesRegex(ValueError, "Release target"):
                github.release(preview=False)
            run.assert_called_once()

    # Reject an inconsistent remote object format before a transport operation can start.
    # https://git-scm.com/docs/git-init.html#Documentation/git-init.txt---object-formatformat
    def test_mixed_object_ids_rejected_before_fetch(self) -> None:
        with self.assertRaisesRegex(ValueError, "mixed"):
            resolve_google(Path("unused"), {"v3": "c" * 40, "other": "e" * 64})
