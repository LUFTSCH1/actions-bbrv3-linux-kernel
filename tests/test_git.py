"""Exercise both object formats offline, including a nested Google checkout."""

import json
import os
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

from ci import release
from ci.models import Checkout
from ci.naming import ARCHES, FORMATS
from ci.plan import PreviousRelease, checkout, google_refs, last_release, plan, recipe
from ci.source import digest, git, resolve_google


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
                        patch("ci.source.GOOGLE", str(bundle)),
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
                for name in ("README.md", "docs/release.md", "tests/test_plan.py"):
                    path: Path = Path(name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("fixture")
                    git(project, "add", name)
                    self.assertEqual(recipe(), previous)
                for name in (
                    "LICENSE",
                    "ci/build.py",
                    "config/network.config",
                    "packaging/apk/daily",
                    "patches/7.4/fix.patch",
                    "setup/kvmnet",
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
            with patch("ci.source.GOOGLE", str(bundle)):
                self.assertEqual(resolve_google(work, refs), child)

    # Check that release creation targets the complete project ID and that the saved release
    # marker can be read back.
    # https://cli.github.com/manual/gh_release_create#options
    # https://docs.github.com/en/rest/releases/releases#get-the-latest-release
    def test_release_uses_the_full_project_commit(self) -> None:
        project: Checkout = {"commit": "d" * 64, "object_format": "sha256"}
        tip: str = "e" * 40
        manifest: dict[str, object] = {
            **plan("7.3.10", {"v3": tip}, "recipe", None, 100),
            **project,
            "google_tip": tip,
            "fingerprint": "test",
            "gpg_expires": 1893456000,
            "llvm": {
                "ubuntu": "26.04",
                "version": "23.1.8",
                "commit": "1" * 40,
                "sha256": {"x86_64": "a" * 64, "aarch64": "b" * 64},
            },
            "keys": {"archive.asc": "gpg", "kvmnet.ec.pub": "apk", "kvmnet.mldsa.pub": "pq"},
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            chdir(tmp),
            patch.dict(os.environ, PAGE_URL="https://example.org/linux/"),
            patch("ci.release.checkout", return_value=project),
            patch("ci.release.subprocess.run") as run,
        ):
            path: Path = Path("assets/manifest.json")
            path.parent.mkdir()
            path.write_text(json.dumps(manifest))
            checksums: Path = path.parent / "SHA256SUMS"
            checksums.write_text(f"{digest(path)}  manifest.json\n")
            with self.assertRaisesRegex(ValueError, "Missing release attachments"):
                release.main(preview=True)
            for fmt in FORMATS:
                for arch in ARCHES:
                    for name in ("kernel.config", "modules.txt"):
                        (path.parent / f"{fmt}-{arch}-{name}").write_text("sample\n")
            checksums.write_text(
                "".join(f"{digest(p)}  {p.name}\n" for p in path.parent.iterdir() if p != checksums)
            )
            for suffix in ("asc", "mldsa"):
                (path.parent / f"SHA256SUMS.{suffix}").touch()
            with patch("builtins.print") as preview:
                release.main(preview=True)
            self.assertIn("发布预览", preview.call_args.args[0])
            run.assert_not_called()
            release.main()
            args: list[str] = run.call_args.args[0]
            self.assertEqual(args[args.index("--target") + 1], project["commit"])
            self.assertEqual(args[args.index("--notes-file") + 1], "-")
            data: dict[str, str] = {"tag_name": args[3], "body": run.call_args.kwargs["input"]}
            self.assertIn("https://example.org/linux`", data["body"])
            self.assertIn("2030-01-01 00:00:00 UTC", data["body"])
            self.assertEqual(data["body"].count("-modules.txt)"), 6)
            self.assertEqual(data["body"].count("-kernel.config)"), 6)
            self.assertIn("Google BBR v3", data["body"])
            self.assertIn("net.core.default_qdisc", data["body"])
            self.assertNotIn("发布预览", data["body"])
            self.assertIn("LLVM/Clang `23.1.8`", data["body"])
            self.assertIn("ClangBuiltLinux", data["body"])
            self.assertIn("1" * 40, data["body"])
            self.assertIn("kvmnet.mldsa.pub", data["body"])
            with (
                patch("ci.plan.read_json", return_value=data),
                patch.dict(os.environ, GH_TOKEN="test"),
            ):
                with (
                    patch("ci.plan.time.time", return_value=1893456000),
                    patch("builtins.print") as warn,
                ):
                    previous: PreviousRelease | None = last_release("owner/repo")
                    self.assertIn("::warning::", warn.call_args.args[0])
            self.assertEqual(previous, ("7.3.10", 100, manifest["identity"]))
            (path.parent / "unlisted.deb").touch()
            with self.assertRaisesRegex(ValueError, "signed checksum list"):
                release.main()
            path.write_text(json.dumps(dict(manifest, commit=project["commit"][:40])))
            with self.assertRaisesRegex(ValueError, "Release target"):
                release.main()
            run.assert_called_once()

    # Reject an inconsistent remote object format before a transport operation can start.
    # https://git-scm.com/docs/git-init.html#Documentation/git-init.txt---object-formatformat
    def test_mixed_object_ids_rejected_before_fetch(self) -> None:
        with self.assertRaisesRegex(ValueError, "mixed"):
            resolve_google(Path("unused"), {"v3": "c" * 40, "other": "e" * 64})
