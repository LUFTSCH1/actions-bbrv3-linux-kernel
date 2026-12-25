"""Test the SSH transport locally. No test opens a network connection."""

import io
import shlex
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

from tests.remote import BOOTSTRAP, PATHS, bundle, command


# Verify that the bootstrap is a separate shell argument and that SSH options or a password cannot
# be smuggled into the destination.
# https://man.openbsd.org/ssh.1#DESCRIPTION
# https://man.openbsd.org/ssh_config.5#ClearAllForwardings
# https://docs.python.org/3.11/library/shlex.html#shlex.quote
class RemoteTests(unittest.TestCase):
    def test_destination_is_separate_from_script(self) -> None:
        target: str = "tester@host.example"
        args: list[str] = command(target, "2200")
        self.assertEqual(args[-2], target)
        self.assertIn("StrictHostKeyChecking=ask", args)
        self.assertIn("ClearAllForwardings=yes", args)
        self.assertEqual(shlex.split(args[-1]), ["sh", "-c", BOOTSTRAP])
        self.assertNotIn(target, args[-1])
        self.assertNotIn("2200", args[-1])
        subprocess.run(["sh", "-n"], input=BOOTSTRAP, text=True, check=True)

    def test_rejects_options_or_invalid_input(self) -> None:
        for target in ("-oProxyCommand=x", "a@host\nls", "user:secret@host", "user@host;echo"):
            with self.assertRaises(ValueError):
                command(target, "22")
        for port in ("", "-1", "65536", "22 -v"):
            with self.assertRaises(ValueError):
                command("a@host.example", port)

    # Archive a synthetic committed tree, including license and patch inputs, then change the
    # working copy. The archive must ignore both edits and unrelated files.
    # https://git-scm.com/docs/git-archive.html#_description
    # https://git-scm.com/docs/git-write-tree.html#_description
    def test_export_uses_git_objects_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo: Path = Path(tmp)
            subprocess.run(["git", "init", "-q", "--object-format=sha256"], cwd=repo, check=True)
            for path in PATHS:
                if path == "LICENSE" or path.endswith(".md"):
                    (repo / path).write_bytes(b"text\n")
                else:
                    (repo / path).mkdir(parents=True, exist_ok=True)
                    (repo / path / "sample").write_bytes(b"data\n")
            script: Path = repo / "tests/host.sh"
            script.write_bytes(b"echo tracked\n")
            # Keep discovery inputs independent of the export list. A missing directory must
            # fail this test even when the synthetic tree still contains the guides.
            # https://git-scm.com/docs/git-archive.html#_options
            guides: list[str] = [
                "README.md",
                "CONTRIBUTING.md",
                "docs/install/apt.md",
                "docs/install/dnf.md",
                "docs/install/apk.md",
                "docs/install/recovery.md",
            ]
            (repo / "docs/install").mkdir(parents=True, exist_ok=True)
            for guide in guides:
                (repo / guide).write_bytes(b"guide\n")
            (repo / "outside").write_bytes(b"private\n")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            tree: str = subprocess.check_output(["git", "write-tree"], cwd=repo, text=True).strip()
            script.write_bytes(b"echo modified\n")
            (repo / "tests/local-only").write_bytes(b"private\n")
            with tarfile.open(fileobj=io.BytesIO(bundle(repo, tree))) as tar:
                script_file = tar.extractfile("tests/host.sh")
                assert script_file is not None
                self.assertEqual(script_file.read(), b"echo tracked\n")
                self.assertTrue(tar.getmember("LICENSE").isfile())
                self.assertTrue(tar.getmember("patches/sample").isfile())
                self.assertLessEqual(set(guides), set(tar.getnames()))
                self.assertNotIn("tests/local-only", tar.getnames())
                self.assertNotIn("outside", tar.getnames())
                self.assertNotIn(".git", tar.getnames())
