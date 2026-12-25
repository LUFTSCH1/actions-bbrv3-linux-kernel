"""Check license scope and the source files offered with binary downloads."""

import os
import tarfile
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

from ci.core import artifacts
from ci.core.models import SourceManifest
from ci.core.naming import ARCHES, FORMATS
from ci.publish import site
from ci.upstream import licenses
from ci.upstream.archives import NVIDIA_PATCH, NVIDIA_SOURCE
from ci.upstream.bbr import git
from tests.fixtures import SOURCE


# Verify the license text and notices against the actual split, including the separately packaged
# DRM module.
# https://github.com/torvalds/linux/blob/v7.4/COPYING#L1-L17
# https://www.debian.org/doc/debian-policy/ch-docs.html#copyright-information
class Notices(unittest.TestCase):
    def test_drm_headers_retain_distinct_disclaimers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            files: list[Path] = [Path(tmp) / f"{i}.h" for i in range(3)]
            for path, author in zip(files, ("One", "One", "Two"), strict=True):
                path.write_text(f"/* Copyright {author}. Permission from {author}. */\nint x;\n")
            notices: bytes = licenses.source_notices(files)
            self.assertEqual(notices.count(b"Copyright One"), 1)
            self.assertIn(b"Copyright Two", notices)
            self.assertNotIn(b"int x;", notices)
            self.assertEqual(notices, licenses.source_notices(reversed(files)))
            with self.assertRaisesRegex(ValueError, "source license"):
                licenses.source_notices([])

    # Retain the individual notices embedded in NVIDIA source alongside the top-level dual-license
    # declaration.
    # https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/COPYING#L1-L24
    def test_nvidia_includes_bundled_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root: Path = Path(tmp)
            (root / "COPYING").write_bytes(b"Upstream terms")
            source: Path = root / "src/nvidia"
            source.mkdir(parents=True)
            (source / "helper.c").write_text(
                "/* Copyright NVIDIA, Olivier Gay, Jean-loup Gailly, Rich Felker, Simon Kallweit */\n"
                "/* Redistribution and use in source and binary forms */\nint y;\n"
            )
            vendor: Path = source / "vendor.h"
            vendor.write_text("// SPDX-License-Identifier: MIT\n// Copyright SciTech Software\n")
            notice: bytes = licenses.nvidia_notice(root)
            self.assertIn(b"Upstream terms", notice)
            self.assertIn(b"Redistribution and use", notice)
            self.assertIn(b"// Copyright SciTech Software", notice)
            self.assertNotIn(b"int y;", notice)
            vendor.write_text("/* new terms */")
            with self.assertRaisesRegex(ValueError, "SciTech Software"):
                licenses.nvidia_notice(root)


# Check equivalent access on both channels. Keep the selected patch and tracked scripts in the
# source offer and exclude unrelated workspace content.
# https://www.gnu.org/licenses/old-licenses/gpl-2.0.en.html#SEC3
# https://git-scm.com/docs/git-archive.html#_description
class CorrespondingSource(unittest.TestCase):
    def test_only_the_committed_project_and_selected_inputs_are_offered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            project: Path = Path(tmp)
            git(project, "init", "-q", "--object-format=sha256")
            Path("LICENSE").write_bytes(licenses.PROJECT.read_bytes())
            git(project, "add", "LICENSE")
            git(
                project,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "fixture",
            )
            commit: str = git(project, "rev-parse", "HEAD").strip()
            plan: SourceManifest = {**SOURCE, "commit": commit}
            Path("untracked").write_text("local file")
            artifacts.ASSETS.mkdir()
            artifacts.SITE.mkdir()
            sources: list[str] = [
                *plan["source_sha256"],
                NVIDIA_SOURCE,
                NVIDIA_PATCH.name,
                *(f"{fmt}-{arch}-kernel.config" for fmt in FORMATS for arch in ARCHES),
                *(f"{fmt}-{arch}-modules.txt" for fmt in FORMATS for arch in ARCHES),
            ]
            for name in sources:
                (artifacts.ASSETS / name).write_text(name)
            with patch.dict(os.environ, GITHUB_SHA=commit):
                with self.assertRaisesRegex(ValueError, "release plan"):
                    site.stage_sources(SOURCE)
                site.stage_sources(plan)
            source_dir: Path = artifacts.SITE / "source"
            for name in [*sources, "project-source.tar.gz"]:
                self.assertEqual(
                    (source_dir / name).read_bytes(), (artifacts.ASSETS / name).read_bytes()
                )
                self.assertIn(f'href="{name}"', (source_dir / "index.html").read_text())
            with tarfile.open(source_dir / "project-source.tar.gz") as archive:
                self.assertIn("project/LICENSE", archive.getnames())
                self.assertNotIn("project/untracked", archive.getnames())
            # A truncated archive or an omitted patch must stop signing even if every
            # package and native index is present.
            # https://github.com/torvalds/linux/blob/v7.4/LICENSES/preferred/GPL-2.0#L153-L189
            self.assertEqual(
                set(site.source_checksums(plan)),
                {f"source/{name}" for name in [*sources, "project-source.tar.gz"]},
            )
            (source_dir / "bbr.patch").write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "source/bbr.patch"):
                site.source_checksums(plan)
            (source_dir / "bbr.patch").unlink()
            with self.assertRaises(FileNotFoundError):
                site.source_checksums(plan)
