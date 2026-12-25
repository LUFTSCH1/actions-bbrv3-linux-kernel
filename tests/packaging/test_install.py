import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from ci.core.naming import PACKAGE
from ci.jobs import pages

# Read exactly what a user copies, including continuation lines and here-documents.
# Use the interpreter named by each fence. Never execute publishing examples.
# https://spec.commonmark.org/0.31.2/#fenced-code-blocks
# https://manpages.debian.org/trixie/dash/dash.1.en.html#noexec
FENCE = re.compile(r"^ {0,3}```(sh|bash)\n(.*?)^ {0,3}```$", re.MULTILINE | re.DOTALL)


def examples(path: Path) -> list[tuple[str, str]]:
    return [
        (shell, textwrap.dedent(body))
        for shell, body in FENCE.findall(path.read_text(encoding="utf8"))
    ]


# Restrict PATH to fixture commands and basic utilities. Stub the package boundary,
# including successful stdout followed by failure. Real solver and boot transactions
# have separate tests. The selector writes selected only after a successful select.
# https://docs.python.org/3.11/library/subprocess.html#subprocess.run
# https://manpages.debian.org/trixie/dash/dash.1.en.html#Simple_Commands
COMMANDS = r"""#!/bin/sh
set -eu
cmd=${0##*/}
echo "$cmd $*" >> calls
case "$cmd" in
    id) echo 0 ;;
    uname) if [ "$1" = -m ]; then echo x86_64; else echo "$RUNNING"; fi ;;
    df) printf 'header\ndisk 1000000 1 999999 1%% /\n' ;;
    dpkg) echo amd64 ;;
    dpkg-query) echo "linux-image-$RUNNING: /boot/vmlinuz-$RUNNING" ;;
    grubby) if [ "$FAULT" != empty ]; then echo "$PWD/boot/vmlinuz-$RUNNING"; fi ;;
    # A probe inheriting stdin would consume the pin intended for read.
    # https://manpages.debian.org/trixie/dash/dash.1.en.html#Redirections
    dkms) if read -r line; then exit 19; fi ;;
    curl) test "$1" = --disable; while [ "$1" != -o ]; do shift; done; printf key > "$2" ;;
    kvmnet)
        if [ "$1" = status ]; then echo "fallback=$STOCK"
        elif [ "$FAULT" = select ]; then exit 1
        else test "$1" = select; echo selected > etc/kvmnet/selected
        fi ;;
    apk|dnf|apt-get)
        case "$*" in
            --version) echo 'apk-tools 3.0' ;;
            'query --installed '*) echo "Status: $STATUS" ;;
            *luft-linux-bbrv3-server*)
                if [ "$FAULT" = transaction ]; then exit 42; fi
                if [ "$FAULT" = replace ]; then
                    echo local > etc/kvmnet/new
                    mv etc/kvmnet/new etc/kvmnet/original
                    exit 42
                fi ;;
        esac ;;
esac
test "$cmd" != "$FAULT"
"""
PIN = hashlib.sha256(b"key").hexdigest()
STOCK = {"apt": "6.12.9-cloud-amd64", "dnf": "6.12.0-1.el10.x86_64", "apk": "6.18.2-0-lts"}


class Install(unittest.TestCase):
    def test_shell_examples_parse(self) -> None:
        # Exercise every directory under docs, including maintainer procedures. Parse each
        # fenced example with its stated shell, without executing privileged commands.
        # https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.rglob
        # https://manpages.debian.org/trixie/dash/dash.1.en.html#noexec
        for path in [Path("README.md"), Path("CONTRIBUTING.md"), *Path("docs").rglob("*.md")]:
            for index, (shell, body) in enumerate(examples(path)):
                with self.subTest(path=path, index=index):
                    subprocess.run([shell, "-n"], input=body, check=True, text=True)

    # Redirect all state and mount probes to a private root. Include a space
    # in TMPDIR to exercise quoting in the key download and cleanup paths.
    # https://docs.python.org/3.11/library/tempfile.html#tempfile.TemporaryDirectory
    # https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.symlink_to
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "etc/kvmnet"
        self.bin = self.root / "bin"
        for folder in ("etc", "boot/grub", "var/lib/dkms", "proc", "bin", "scratch dir"):
            (self.root / folder).mkdir(parents=True)
        (self.root / "boot/grub/grub.cfg").write_text("menu\n")
        (self.root / "proc/mounts").write_text("disk / ext4 rw 0 0\n")
        utilities = "awk cat chmod cp find grep install ln mkdir mktemp mv rm sed sha256sum stat"
        for tool in utilities.split():
            executable = shutil.which(tool)
            assert executable
            (self.bin / tool).symlink_to(executable)
        stubs = "apk apt-get curl df dkms dnf dpkg dpkg-query grubby id kvmnet rpm uname"
        for tool in stubs.split():
            target = self.bin / tool
            target.write_text(COMMANDS)
            target.chmod(0o755)

    # Keep the interactive example on stdin for its PIN only. For sh -c,
    # the first operand after the script supplies $0, then the installer arguments.
    # https://manpages.debian.org/trixie/dash/dash.1.en.html#Argument_List_Processing
    def invoke(
        self,
        guide: str,
        *,
        standalone: bool = False,
        fault: str = "",
        pin: str = PIN,
        base: str = "https://repo.invalid",
        running: str = "",
        status: str = "installed",
        remove: bool = False,
        options: tuple[str, ...] = (),
    ) -> int:
        stock = STOCK[guide]
        distro = {"apt": "debian", "dnf": "fedora", "apk": "alpine"}[guide]
        (self.root / "etc/os-release").write_text(f"ID={distro}\n")
        name = "lts" if guide == "apk" else stock
        initrd = {
            "apt": f"initrd.img-{name}",
            "dnf": f"initramfs-{name}.img",
            "apk": "initramfs-lts",
        }[guide]
        for item in (f"vmlinuz-{name}", initrd):
            (self.root / "boot" / item).write_text("fixture\n")
        args: list[str] = []
        if standalone:
            script = Path("setup/install.sh").read_text()
            args = ["install.sh", base, pin, *options]
        elif remove:
            script = examples(Path("docs/install/recovery.md"))[-1][1]
        else:
            script = examples(Path(f"docs/install/{guide}.md"))[0][1]
        script = script.replace("/usr/sbin/kvmnet", "kvmnet")
        for prefix in (
            "/etc/",
            "/boot",
            "/var/lib/",
            "/proc/",
            "/sys/",
            "/usr/share/",
            "/.dockerenv",
        ):
            script = script.replace(prefix, "." + prefix)
        result = subprocess.run(
            ["/bin/sh", "-c", script, *args],
            cwd=self.root,
            input=pin + "\n",
            text=True,
            capture_output=True,
            env={
                "PATH": str(self.bin),
                "TMPDIR": str(self.root / "scratch dir"),
                "RUNNING": running or stock,
                "STOCK": stock,
                "STATUS": status,
                "FAULT": fault,
                "LC_ALL": "C",
            },
        )
        self.output = result.stdout + result.stderr
        self.calls = (self.root / "calls").read_text()
        (self.root / "calls").write_text("")
        self.assertFalse(any((self.root / "scratch dir").iterdir()))
        return result.returncode

    # The installer runs before the packaged selector can enforce its file checks.
    # Even a dangling link must stop the transaction before fetching repository keys.
    # https://manpages.debian.org/trixie/dash/dash.1.en.html#Builtins
    def test_reject_redirected_policy_before_download(self) -> None:
        self.state.write_text("not a directory\n")
        self.assertNotEqual(self.invoke("apt", standalone=True), 0)
        self.assertNotIn("curl ", self.calls)
        self.state.unlink()
        self.state.mkdir()
        for guide, family in (("apt", "deb"), ("dnf", "rpm"), ("apk", "apk")):
            (self.state / "family").write_text(family + "\n")
            (self.state / "original").write_text(STOCK[guide] + "\n")
            for name in ("family", "original", "selected"):
                with self.subTest(guide=guide, name=name):
                    path = self.state / name
                    backup = self.root / name
                    if path.exists():
                        path.rename(backup)
                    path.symlink_to(backup)
                    self.assertNotEqual(self.invoke(guide, standalone=True), 0, self.output)
                    self.assertNotIn("curl ", self.calls)
                    self.assertTrue(path.is_symlink())
                    path.unlink()
                    if backup.exists():
                        backup.rename(path)

    # A failure before selection must permit the next native first install.
    # A recorded restore and a file replaced during the transaction must survive.
    # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-idempotency
    # https://manpages.debian.org/trixie/coreutils/ln.1.en.html#DESCRIPTION
    def test_retry_and_preserve_policy(self) -> None:
        for guide in STOCK:
            for fault in ("transaction", "select"):
                with self.subTest(guide=guide, fault=fault):
                    self.assertNotEqual(self.invoke(guide, standalone=True, fault=fault), 0)
                    self.assertIn(PACKAGE, self.calls)
                    self.assertEqual(list(self.state.iterdir()), [])
        self.assertEqual(self.invoke("apt", standalone=True), 0, self.output)
        (self.state / "selected").unlink()
        before = (self.state / "original").read_bytes()
        self.assertEqual(self.invoke("apt", standalone=True, fault="transaction"), 42)
        self.assertEqual((self.state / "original").read_bytes(), before)
        self.assertEqual((self.state / "family").read_text(), "deb\n")
        self.assertFalse((self.state / "selected").exists())

    # A missing optional tracker must prevent first selection even when
    # the package manager returned success for the main package.
    # https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#EXIT_STATUS
    def test_missing_requested_drivers(self) -> None:
        for guide in ("apt", "dnf"):
            for option in ("--amdgpu", "--nvidia=620.85.02"):
                with self.subTest(guide=guide, option=option):
                    self.assertNotEqual(self.invoke(guide, standalone=True, options=(option,)), 0)
                    self.assertIn("tracking package", self.output)
                    self.assertNotIn("kvmnet select", self.calls)
                    self.assertEqual(list(self.state.iterdir()), [])

    # After stock updates the original ABI may have disappeared. Validate
    # the current matching fallback before contacting the repository.
    # https://kernel-team.pages.debian.net/kernel-handbook/ch-packaging.html#s-arch-dep
    def test_reinstall_from_project(self) -> None:
        running = f"7.4.0-190-{PACKAGE}-0123456789ab"
        (self.root / "boot" / f"vmlinuz-{running}").write_text("fixture")
        self.state.mkdir()
        for guide, family in (("apt", "deb"), ("dnf", "rpm")):
            with self.subTest(guide=guide):
                (self.state / "family").write_text(family)
                (self.state / "original").write_text("older-release")
                self.assertNotEqual(
                    self.invoke(guide, standalone=True, running=running, fault="kvmnet"), 0
                )
                self.assertNotIn("curl ", self.calls)
                self.assertEqual(
                    self.invoke(guide, standalone=True, running=running), 0, self.output
                )
                self.assertIn("kvmnet status", self.calls)
                self.assertEqual((self.state / "original").read_text(), "older-release")

    def test_preserve_replacement(self) -> None:
        self.assertEqual(self.invoke("dnf", standalone=True, fault="replace"), 42, self.output)
        self.assertEqual((self.state / "original").read_text(), "local\n")

    # A rejected PIN or DKMS probe may never reach the kernel package.
    # https://manpages.debian.org/trixie/coreutils/sha256sum.1.en.html#DESCRIPTION
    # https://manpages.debian.org/trixie/dkms/dkms.8.en.html#ACTIONS
    def test_install_examples(self) -> None:
        for guide in STOCK:
            with self.subTest(guide=guide):
                for pin in ("short", "0" * 64):
                    self.assertNotEqual(self.invoke(guide, pin=pin), 0)
                    self.assertNotIn(PACKAGE, self.calls)
                self.assertNotEqual(self.invoke(guide, fault="dkms"), 0)
                self.assertNotIn("curl ", self.calls)
                self.assertEqual(self.invoke(guide), 0, self.output)
                self.assertIn(PACKAGE, self.calls)
                self.assertIn("kvmnet status", self.calls)
                if guide == "dnf":
                    self.assertIn("--setopt=kvmnet.skip_if_unavailable=false", self.calls)
                if guide == "apt":
                    source = self.root / "etc/apt/sources.list.d/kvmnet.sources"
                    self.assertIn("Architectures: amd64\n", source.read_text())

    # Drive both implementations with one URL set. Reject ambiguous inputs before
    # downloading or editing the host's trust settings.
    # https://www.rfc-editor.org/rfc/rfc3986#section-5.2.4
    def test_pages_and_installer_agree_on_repository_urls(self) -> None:
        for base in (
            "https:///missing",
            "https://-host.invalid",
            "https://host_.invalid",
            "https://host.invalid/a/./b",
            "https://host.invalid/.",
            "https://host.invalid/a//b",
            "https://host.invalid/path\nmore",
            "https://" + "x" * 64 + ".org",
        ):
            with self.subTest(base=base), patch.dict(os.environ, PAGE_URL=base):
                with self.assertRaises(ValueError):
                    pages.base_url()
                self.assertNotEqual(self.invoke("apt", standalone=True, base=base), 0)
                self.assertNotIn("curl ", self.calls)
        url = "https://hub-2.example.org/a_b/.repo///"
        with patch.dict(os.environ, PAGE_URL=url):
            self.assertEqual(self.invoke("apt", standalone=True, base=url), 0, self.output)
            source = self.root / "etc/apt/sources.list.d/kvmnet.sources"
            self.assertIn(f"URIs: {pages.base_url()}/apt\n", source.read_text())

    def test_failed_host_probes(self) -> None:
        for guide, fault in (
            ("apt", "dpkg"),
            ("apt", "dpkg-query"),
            ("dnf", "empty"),
            ("apk", "df"),
        ):
            with self.subTest(guide=guide, fault=fault):
                self.assertNotEqual(self.invoke(guide, standalone=True, fault=fault), 0)
                self.assertNotIn("curl ", self.calls)
                self.assertFalse(self.state.exists())

    # apk can continue after a failed deinstall script. Exercise the exact
    # command block before permitting a package removal in the fixture.
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/src/database.c#L3224-L3233
    def test_alpine_removal(self) -> None:
        self.assertNotEqual(self.invoke("apk", remove=True, running="test-kvmnet"), 0)
        self.assertNotIn("apk del", self.calls)
        self.assertNotEqual(self.invoke("apk", remove=True, status="installed broken-script"), 0)
        self.assertNotIn("apk del", self.calls)
        self.assertEqual(self.invoke("apk", remove=True), 0, self.output)
        self.assertIn(f"apk del {PACKAGE}", self.calls)
