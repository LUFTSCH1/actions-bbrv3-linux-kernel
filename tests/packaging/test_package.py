"""Exercise native packaging and lifecycle scripts with disposable payloads."""

import gzip
import os
import platform
import shutil
import subprocess
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from typing import cast
from unittest.mock import patch

from ci.core import artifacts
from ci.core.models import Arch, PackageFormat
from ci.core.naming import (
    AMDGPU_PACKAGE,
    ARCHES,
    FORMATS,
    NVIDIA_PACKAGE,
    NVIDIA_VERSION,
    PACKAGE,
    PROJECT_NAME,
    homepage,
    kernel_abi,
    native_arch,
    package_files,
)
from ci.kernel import build
from ci.packaging import alpine, debian, native, payload, rpm
from ci.publish import indexes
from ci.upstream import licenses
from tests.fixtures import (
    PLAN,
    driver_fixture,
    kernel_fixture,
)


# The boot payload is a closed list. Debian and RPM store the ABI on the tracker, while
# Alpine already has a native release file for update-extlinux.
# https://www.debian.org/doc/debian-policy/ch-docs.html#copyright-information
# https://rpm.org/docs/latest/manual/spec.html#license-since-rpm--411
# https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/syslinux/update-extlinux#L182-L205
def boot_files(fmt: str, abi: str) -> set[str]:
    common = {"usr/sbin/kvmnet", "usr/lib/kvmnet/boot.sh", "usr/lib/kvmnet/fallback.sh"}
    if fmt != "rpm":
        common.add("usr/lib/kvmnet/menu.awk")
    if fmt == "apk":
        return common | {
            "lib/apk/commit_hooks.d/kvmnet",
            f"lib/modules/{abi}/kernel-suffix",
            "usr/share/kernel/kvmnet/kernel.release",
        }
    common.update({"usr/lib/kvmnet/abi", "usr/share/man/man8/kvmnet.8.gz"})
    if fmt == "deb":
        return common | {"etc/kernel/postinst.d/kvmnet", f"usr/share/doc/{PACKAGE}/copyright"}
    return common | {"etc/kernel/install.d/99-kvmnet.install", f"usr/share/licenses/{PACKAGE}/MIT"}


class PackageTemplates(unittest.TestCase):
    # A replacement can itself look like a placeholder. Preserve it literally and
    # fail on a template/input mismatch before touching the destination.
    # https://docs.python.org/3.11/library/re.html#re.sub
    def test_template_inputs_are_exact_and_literal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "in", Path(tmp) / "out"
            src.write_text("@PATH@ @VALUE@ @PATH@")
            for fields in ({"PATH": "x"}, {"PATH": "x", "VALUE": "y", "EXTRA": "z"}):
                with self.assertRaisesRegex(ValueError, "Template inputs"):
                    payload.template(str(src), out, **fields)
                self.assertFalse(out.exists())
            payload.template(str(src), out, PATH="/@VALUE@/lib", VALUE="test")
            self.assertEqual(out.read_text(), "/@VALUE@/lib test /@VALUE@/lib")

    # A scratch directory can have an old copy of a boot helper. Verify the selected
    # checkout supplies package inputs even when the caller changes cwd.
    # https://docs.python.org/3.11/library/pathlib.html#pathlib.Path.resolve
    def test_package_inputs_come_from_checkout(self) -> None:
        original = Path("packaging/common/kvmnet").read_bytes()
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            stale = Path("packaging/common/kvmnet")
            stale.parent.mkdir(parents=True)
            stale.write_bytes(b"stale")
            for fmt in FORMATS:
                root = Path(fmt)
                payload.tools(root, fmt, kernel_abi(PLAN, fmt))
                self.assertEqual((root / "usr/sbin/kvmnet").read_bytes(), original)

    # Invalid external values can still reach a typed function at runtime. Reject the
    # target before moving lib or handing the tree to chown.
    # https://docs.python.org/3.11/library/typing.html#typing.Literal
    def test_unknown_target_preserves_staging(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(native, "tools") as tools,
            patch("ci.packaging.native.subprocess.run") as run,
        ):
            root = Path(tmp)
            (root / "lib").mkdir()
            for arch, fmt in (("x86_64", "unknown"), ("unknown", "apk")):
                with self.assertRaisesRegex(ValueError, "Unsupported package target"):
                    native.package(root, root, PLAN, cast(Arch, arch), cast(PackageFormat, fmt))
                self.assertEqual(list(root.iterdir()), [root / "lib"])
            run.assert_not_called()
            tools.assert_not_called()

    # No package target may change the release clock of the next invocation.
    # https://docs.python.org/3.11/library/subprocess.html#subprocess.run
    def test_package_does_not_change_parent_epoch(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, SOURCE_DATE_EPOCH="1"),
            patch("ci.packaging.native.tools"),
            patch("ci.packaging.native.subprocess.run"),
            patch("ci.packaging.alpine.build"),
        ):
            native.package(Path(tmp), Path(tmp), PLAN, "x86_64", "apk")
            self.assertEqual(os.environ["SOURCE_DATE_EPOCH"], "1")

    # Compare complete file sets so an unrelated helper, unit or configuration fails the test.
    # The tracker owns boot selection. Only GRUB users need the menu parser.
    # https://www.debian.org/doc/debian-policy/ch-docs.html#manual-pages
    # https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks
    # https://man7.org/linux/man-pages/man8/kernel-install.8.html#DESCRIPTION
    # https://github.com/alpinelinux/aports/blob/ad30fb7df9d10685fc323bc2fa05df8b0bce18df/main/mkinitfs/mkinitfs.trigger#L15-L29
    def test_package_templates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ):
            for fmt in FORMATS:
                root: Path = Path(tmp) / fmt
                root.mkdir()
                abi: str = kernel_abi(PLAN, fmt)
                payload.tools(root, fmt, abi)
                self.assertEqual(
                    {f.relative_to(root).as_posix() for f in root.rglob("*") if f.is_file()},
                    boot_files(fmt, abi),
                )
                manual: Path = root / "usr/share/man/man8/kvmnet.8.gz"
                self.assertEqual(manual.is_file(), fmt != "apk")
                if fmt != "apk":
                    self.assertEqual(
                        gzip.decompress(manual.read_bytes()),
                        Path("packaging/common/kvmnet.8").read_bytes(),
                    )
                    self.assertEqual(
                        (root / "usr/lib/kvmnet/abi").read_bytes(), (abi + "\n").encode()
                    )
                else:
                    release: Path = root / "usr/share/kernel/kvmnet/kernel.release"
                    suffix: Path = root / "lib/modules" / abi / "kernel-suffix"
                    self.assertEqual(release.read_bytes(), (abi + "\n").encode())
                    self.assertEqual(suffix.read_bytes(), b"-kvmnet\n")
            spec: Path = Path(tmp) / "kernel.spec"
            payload.template(
                "packaging/rpm/kvmnet.spec.in",
                spec,
                ABI=PLAN["abi"],
                VERSION=PLAN["version"],
                SERIAL=PLAN["serial"],
                PACKAGE=PACKAGE,
                URL=homepage(),
                ROOT="r",
                META="m",
                NVIDIA="d",
                TRACKING="t",
                NVIDIA_PACKAGE=NVIDIA_PACKAGE,
                NVIDIA_VERSION=NVIDIA_VERSION,
                AMDGPU="a",
                DRM="s",
                AMDGPU_META="b",
                AMDGPU_PACKAGE=AMDGPU_PACKAGE,
                PREFLIGHT=Path("packaging/common/preflight").read_text().replace("%", "%%"),
            )
            self.assertNotRegex(spec.read_text(), "@[A-Z_]+@")
            self.assertIn("kvmnet-image-%{abi}", spec.read_text())
            self.assertIn("%posttrans\n/usr/sbin/kvmnet configure rpm", spec.read_text())
            for stage in ("preinst", "postinst", "prerm", "postrm"):
                hook: Path = Path(tmp) / stage
                payload.template("packaging/deb/hook", hook, ABI=PLAN["abi"], STAGE=stage)
                self.assertIn(f"stage='{stage}'", hook.read_text())
                self.assertIn(PLAN["abi"], hook.read_text())


# Use actual dpkg tooling when available. Replace the hook dispatchers in a private tree to check
# arguments and the legacy protocol without modifying the host.
# https://manpages.debian.org/trixie/linux-base/linux-run-hooks.1.en.html#SYNOPSIS
# https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html#s-kernel-hooks
@unittest.skipUnless(
    platform.system() == "Linux"
    and shutil.which("dpkg-gencontrol")
    and platform.machine() in build.ARCH,
    "requires native dpkg-dev",
)
class DebianPackageTests(unittest.TestCase):
    def test_kernel_hook_protocol(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base: Path = Path(tmp)
            hook: Path = base / "preinst"
            abi: str = PLAN["abi"]
            image: str = f"/boot/vmlinuz-{abi}"
            payload.template("packaging/deb/hook", hook, ABI=abi, STAGE="preinst")
            hook.write_text(
                hook.read_text()
                .replace("/etc/kernel/", f"{base}/etc/")
                .replace("/usr/share/kernel/", f"{base}/share/")
            )
            for directory in ("etc", "share"):
                (base / directory / "preinst.d").mkdir(parents=True)
            env: dict[str, str] = {"PATH": tmp, "STATUS": "0"}
            args: list[str | Path] = [hook, "upgrade", "7.3-1", "7.4-2"]
            for program in ("run-parts", "linux-run-hooks"):
                stub: Path = base / program
                stub.write_text(
                    "#!/bin/sh\n"
                    "if read -r line; then exit 1; fi\n"
                    'echo "$INITRD $*"\n'
                    'echo "$DEB_MAINT_PARAMS"\n'
                    'exit "$STATUS"\n'
                )
                stub.chmod(0o755)
                result: subprocess.CompletedProcess[str] = subprocess.run(
                    args, env=env, check=True, text=True, capture_output=True, input="debconf\n"
                )
                self.assertFalse(result.stdout)
                if program == "linux-run-hooks":
                    self.assertIn(
                        f"Yes image preinst {abi} {image} -- upgrade 7.3-1 7.4-2\n",
                        result.stderr,
                    )
                else:
                    # With both directories present, Noble's single-directory run-parts
                    # must still receive exactly the directory used by its official image.
                    # https://manpages.ubuntu.com/manpages/noble/en/man8/run-parts.8.html#synopsis
                    self.assertEqual(
                        result.stderr,
                        f"Yes --report --exit-on-error --arg={abi} --arg={image} "
                        f"{base}/etc/preinst.d\nupgrade 7.3-1 7.4-2\n",
                    )
                failed: subprocess.CompletedProcess[bytes] = subprocess.run(
                    args, env={**env, "STATUS": "5"}, capture_output=True
                )
                self.assertEqual(failed.returncode, 5)
                self.assertEqual(failed.stderr.count(b"Yes "), 1)

    # Keep the linux-base call ahead of the boot loader hooks. A reinstall must not
    # promote the kernel again, and an old postrm must never retire the new links.
    # https://manpages.debian.org/trixie/linux-base/linux-update-symlinks.1.en.html#DESCRIPTION
    # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-mscriptsinstact
    def test_image_link_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base: Path = Path(tmp)
            abi: str = PLAN["abi"]
            image: str = f"/boot/vmlinuz-{abi}"
            hook: Path = base / "hook"
            for tool in ("depmod", "linux-update-symlinks", "linux-run-hooks"):
                stub: Path = base / tool
                stub.write_text('#!/bin/sh\necho "' + tool + ' $*"\n')
                stub.chmod(0o755)
            (base / f"initrd.img-{abi}").write_text("init")
            for stage, args, change in (
                ("postinst", ["configure"], "install"),
                ("postinst", ["configure", "7.4-1"], "upgrade"),
                ("postrm", ["remove"], "remove"),
                ("postrm", ["purge"], "remove"),
                ("postrm", ["upgrade", "7.4-2"], ""),
            ):
                payload.template("packaging/deb/hook", hook, ABI=abi, STAGE=stage)
                hook.write_text(
                    hook.read_text()
                    .replace("/boot/initrd.", f"{base}/initrd.")
                    .replace("/usr/lib/modules/", f"{base}/modules/")
                )
                result: subprocess.CompletedProcess[str] = subprocess.run(
                    [hook, *args], env={"PATH": tmp}, text=True, capture_output=True, check=True
                )
                expected: list[str] = [f"depmod -a {abi}"] if stage == "postinst" else []
                if change:
                    expected.extend(
                        [
                            f"linux-update-symlinks {change} {abi} {image}",
                            f"linux-run-hooks image {stage} {abi} {image} -- {' '.join(args)}",
                        ]
                    )
                self.assertEqual(result.stderr.splitlines(), expected)
                self.assertFalse(result.stdout)

            # A failing link update must stop dispatch. A later purge can run
            # without linux-base after dependencies have already been removed.
            # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-mscriptsinstact
            payload.template("packaging/deb/hook", hook, ABI=abi, STAGE="postrm")
            hook.write_text(hook.read_text().replace("/usr/lib/modules/", f"{base}/modules/"))
            links: Path = base / "linux-update-symlinks"
            links.write_text("#!/bin/sh\nexit 5\n")
            failed: subprocess.CompletedProcess[bytes] = subprocess.run(
                [hook, "remove"], env={"PATH": tmp}, capture_output=True
            )
            self.assertEqual(failed.returncode, 5)
            self.assertFalse(failed.stderr)
            links.unlink()
            result = subprocess.run(
                [hook, "purge"], env={"PATH": tmp}, text=True, capture_output=True, check=True
            )
            self.assertEqual(
                result.stderr, f"linux-run-hooks image postrm {abi} {image} -- purge\n"
            )

    # A failed uname must block removal before dispatch. Only purge retires depmod
    # output, and the Debian postrm protocol allows a repeat after partial cleanup.
    # https://manpages.debian.org/trixie/linux-base/linux-check-removal.1.en.html#DESCRIPTION
    # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-removedetails
    # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-idempotency
    def test_image_removal_guards_and_index_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root: Path = Path(tmp)
            abi: str = PLAN["abi"]
            hook: Path = root / "hook"
            called: Path = root / "trace"
            for program in ("linux-run-hooks", "uname"):
                script: Path = root / program
                script.write_text(
                    '#!/bin/sh\necho "$*" >> "$TRACE"\n'
                    if program == "linux-run-hooks"
                    else '#!/bin/sh\necho "$RUNNING"\nexit "$STATUS"\n'
                )
                script.chmod(0o755)
            for tool in ("rm", "rmdir"):
                (root / tool).symlink_to(f"/usr/bin/{tool}")
            env: dict[str, str] = {"PATH": tmp, "TRACE": str(called)}
            payload.template("packaging/deb/hook", hook, ABI=abi, STAGE="prerm")
            for running, status in ((abi, "0"), ("", "0"), ("stock", "2"), ("stock", "0")):
                result = subprocess.run(
                    [hook, "remove"],
                    env={**env, "RUNNING": running, "STATUS": status},
                    capture_output=True,
                )
                allowed: bool = running == "stock" and status == "0"
                self.assertEqual(result.returncode == 0, allowed)
                self.assertEqual(called.exists(), allowed)
            payload.template("packaging/deb/hook", hook, ABI=abi, STAGE="postrm")
            hook.write_text(hook.read_text().replace("/usr/lib/modules/", f"{root}/"))
            modules: Path = root / abi
            modules.mkdir()
            for index in (*payload.DEPMOD_INDEXES, "local.bin"):
                (modules / f"modules.{index}").touch()
            subprocess.run([hook, "remove"], env=env, check=True)
            self.assertTrue((modules / "modules.dep.bin").exists())
            subprocess.run([hook, "purge"], env=env, check=True)
            self.assertEqual(list(modules.iterdir()), [modules / "modules.local.bin"])
            (modules / "modules.local.bin").unlink()
            subprocess.run([hook, "purge"], env=env, check=True)
            self.assertFalse(modules.exists())
            modules.symlink_to(root, target_is_directory=True)
            (root / "modules.dep").touch()
            subprocess.run([hook, "purge"], env=env, check=True)
            self.assertTrue((root / "modules.dep").exists())

    # Unpack native binaries and compare their actual control fields, license files, manuals and
    # maintainer modes with the staging contract.
    # https://manpages.debian.org/trixie/dpkg/dpkg-deb.1.en.html#OPTIONS
    # https://www.debian.org/doc/debian-policy/ch-controlfields.html#installed-size
    # https://www.debian.org/doc/debian-policy/ch-docs.html#manual-pages
    def test_image_and_tracking_package(self) -> None:
        # Build and unpack a tiny fixture without registering it or running its hooks.
        with tempfile.TemporaryDirectory() as tmp:
            base: Path = Path(tmp)
            arch: str = ARCHES[native_arch()]
            abi: str = PLAN["abi"]
            image: str = f"linux-image-{abi}"
            root, meta = base / "root", base / "meta"
            (root / "boot").mkdir(parents=True)
            (root / "boot" / f"vmlinuz-{abi}").write_bytes(b"test fixture")
            payload.tools(meta, "deb", abi)
            driver_fixture(root, abi, "deb")
            # Target depmod owns mutable indexes. Kbuild owns its module metadata.
            # https://docs.kernel.org/kbuild/kbuild.html#modules-builtin
            # https://manpages.debian.org/trixie/kmod/depmod.8.en.html#DESCRIPTION
            modules: Path = root / "usr/lib/modules" / abi
            modules.mkdir(parents=True)
            for suffix in (*payload.DEPMOD_INDEXES, "order", "builtin", "builtin.modinfo"):
                (modules / f"modules.{suffix}").touch()
            debian.build(root, meta, base, PLAN, arch)
            self.assertEqual(
                {file.name for file in base.glob("*.deb")},
                set(package_files(PLAN, "deb", native_arch())),
            )
            # Inspect the actual control archive of every package. dpkg can keep unpacking
            # independent archives after the image's preinst has rejected the transaction.
            # https://manpages.debian.org/trixie/dpkg/dpkg-deb.1.en.html#OPTIONS
            # https://manpages.debian.org/trixie/dpkg/dpkg.1.en.html#abort
            guard: bytes = Path("packaging/common/preflight").read_bytes()
            for file in base.glob("*.deb"):
                name: str = file.name.split("_", 1)[0]
                data: Path = base / name
                subprocess.run(["dpkg-deb", "-x", file, data], check=True)
                if name == image:
                    self.assertEqual(
                        {p.name for p in (data / "usr/lib/modules" / abi).glob("modules.*")},
                        {"modules.order", "modules.builtin", "modules.builtin.modinfo"},
                    )
                scripts: Path = base / f"{name}.control"
                subprocess.run(["dpkg-deb", "-e", file, scripts], check=True)
                preinst: Path = scripts / "preinst"
                self.assertTrue(os.access(preinst, os.X_OK))
                self.assertTrue(preinst.read_bytes().startswith(guard))
                subprocess.run(["sh", "-n", preinst], check=True)
                doc: Path = data / f"usr/share/doc/{name}"
                copyright_text: bytes = (doc / "copyright").read_bytes()
                self.assertIn(licenses.PROJECT.read_bytes(), copyright_text)
                if name in (PACKAGE, NVIDIA_PACKAGE, AMDGPU_PACKAGE):
                    self.assertNotIn(b"fixture", copyright_text)
                elif name.startswith("linux-nvidia-"):
                    self.assertIn(b"NVIDIA fixture", copyright_text)
                    self.assertNotIn(b"Linux fixture", copyright_text)
                else:
                    for license_file in licenses.LINUX_FILES:
                        self.assertIn(license_file.encode(), copyright_text)
                    self.assertEqual(
                        b"Permission for AMD" in copyright_text, name.startswith("linux-amdgpu-")
                    )
                    self.assertEqual(
                        b"Permission for DRM" in copyright_text, name.startswith("linux-drm-")
                    )
                log: bytes = gzip.decompress((doc / "changelog.Debian.gz").read_bytes())
                self.assertIn(abi.encode(), log)
                self.assertIn(
                    f"{PACKAGE} ({PLAN['version']}-{PLAN['serial']}) stable;".encode(), log
                )
                fields: str = subprocess.check_output(["dpkg-deb", "-f", file], text=True)
                if name != PACKAGE:
                    self.assertIn(f"Source: {PACKAGE}\n", fields)
                size: int = 1 + sum(
                    1 if p.is_dir() else (p.stat().st_size + 1023) // 1024 for p in data.rglob("*")
                )
                self.assertIn(f"Installed-Size: {size}\n", fields)

            pkg: Path = next(base.glob(f"{PACKAGE}_*_{arch}.deb"))
            subprocess.run(["dpkg-deb", "-e", pkg, base / "meta-control"], check=True)
            self.assertEqual(
                (base / "meta-control/conffiles").read_text(), "/etc/kernel/postinst.d/kvmnet\n"
            )
            self.assertEqual(
                (base / "meta-control/triggers").read_text(), "interest-noawait kvmnet-select\n"
            )
            deps: str = subprocess.check_output(["dpkg-deb", "-f", pkg, "Depends"], text=True)
            self.assertIn(f"{image} (= {PLAN['version']}-{PLAN['serial']})", deps)
            self.assertNotIn("nvidia", deps)
            self.assertNotIn("amdgpu", deps)
            self.assertNotIn("linux-drm-", deps)
            tracker: Path = next(base.glob(f"{NVIDIA_PACKAGE}_*.deb"))
            driver: Path = next(base.glob(f"linux-nvidia-{abi}_*.deb"))
            version: str = f"{PLAN['version']}-{PLAN['serial']}"
            self.assertEqual(
                subprocess.check_output(["dpkg-deb", "-f", tracker, "Depends"], text=True).strip(),
                f"{PACKAGE} (= {version}), linux-nvidia-{abi} (= {version})",
            )
            self.assertIn(
                f"{image} (= {version})",
                subprocess.check_output(["dpkg-deb", "-f", driver, "Depends"], text=True),
            )
            subprocess.run(["dpkg-deb", "-x", driver, base / "optional"], check=True)
            self.assertTrue(
                (base / "optional/usr/lib/modules" / abi / "updates/nvidia/nvidia-uvm.ko").is_file()
            )
            amd: Path = next(base.glob(f"linux-amdgpu-{abi}_*.deb"))
            amd_meta: Path = next(base.glob(f"{AMDGPU_PACKAGE}_*.deb"))
            self.assertEqual(
                subprocess.check_output(["dpkg-deb", "-f", amd_meta, "Depends"], text=True).strip(),
                f"{PACKAGE} (= {version}), linux-amdgpu-{abi} (= {version})",
            )
            self.assertIn(
                f"{image} (= {version})",
                subprocess.check_output(["dpkg-deb", "-f", amd, "Depends"], text=True),
            )
            shared: Path = next(base.glob(f"linux-drm-{abi}_*.deb"))
            for file in (driver, amd):
                self.assertIn(
                    f"linux-drm-{abi} (= {version})",
                    subprocess.check_output(["dpkg-deb", "-f", file, "Depends"], text=True),
                )
            for file in (amd, amd_meta, shared):
                subprocess.run(["dpkg-deb", "-x", file, base / "amd"], check=True)
            self.assertTrue(
                (base / "amd/usr/lib/modules" / abi / "kernel/drivers/gpu/drm/drm.ko").is_file()
            )
            self.assertEqual((base / "amd/usr/share/kvmnet/amdgpu-abi").read_text().strip(), abi)
            self.assertTrue(
                (
                    base
                    / "amd/usr/lib/modules"
                    / abi
                    / "kernel/drivers/gpu/drm/amd/amdgpu/amdgpu.ko"
                ).is_file()
            )
            self.assertFalse(any((base / "amd").rglob("nvidia*.ko")))
            tree: Path = base / "unpacked"
            subprocess.run(["dpkg-deb", "-x", pkg, tree], check=True)
            self.assertEqual((tree / "usr/lib/kvmnet/abi").read_text().strip(), abi)
            self.assertTrue(os.access(tree / "usr/sbin/kvmnet", os.X_OK))
            self.assertTrue((tree / "usr/share/man/man8/kvmnet.8.gz").is_file())
            # Check the built binary separately. dpkg-gencontrol also sees the Debian changelog.
            # https://www.debian.org/doc/debian-policy/ch-docs.html#changelog-files-and-release-notes
            # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-removedetails
            self.assertEqual(
                {f.relative_to(tree).as_posix() for f in tree.rglob("*") if f.is_file()},
                boot_files("deb", abi) | {f"usr/share/doc/{PACKAGE}/changelog.Debian.gz"},
            )
            # Check both halves of the ordinary-file transition in the built tracker.
            # https://www.debian.org/doc/debian-policy/ch-maintainerscripts.html#s-unpackphase
            for stage in ("preinst", "postrm"):
                script: Path = base / "meta-control" / stage
                self.assertTrue(os.access(script, os.X_OK))
                expected: bytes = (Path("packaging/deb") / stage).read_bytes()
                if stage == "preinst":
                    expected = guard + b"\n" + expected.removeprefix(b"#!/bin/sh\n")
                self.assertEqual(script.read_bytes(), expected)
            kernel: Path = next(base.glob(f"{image}_*_{arch}.deb"))
            # Image configuration needs linux-base even on systems without linux-run-hooks.
            # https://manpages.debian.org/trixie/linux-base/linux-update-symlinks.1.en.html#DESCRIPTION
            self.assertIn(
                "linux-base",
                subprocess.check_output(["dpkg-deb", "-f", kernel, "Depends"], text=True),
            )
            control: Path = base / "control"
            subprocess.run(["dpkg-deb", "-e", kernel, control], check=True)
            for stage in ("preinst", "postinst", "prerm", "postrm"):
                hook: Path = control / stage
                self.assertTrue(os.access(hook, os.X_OK))
                self.assertIn(abi, hook.read_text())
                subprocess.run(["sh", "-n", hook], check=True)


# Gate the native packaging tests on an explicit tools environment. The other unit tests require
# no container daemon.
# https://rpm.org/docs/6.1.x/man/rpmbuild.1#OPERATIONS
# https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-mkpkg.8.scd#L13-L34
@unittest.skipUnless(os.environ.get("KVMNET_TEST_NATIVE") == "1", "requires CI package tools")
class NativePackageTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp: str = self.enterContext(tempfile.TemporaryDirectory())
        self.client: Path = Path("tests/publish/apk-repository.sh").resolve()
        self.enterContext(chdir(tmp))
        self.root: Path = Path("root")
        (self.root / "boot").mkdir(parents=True)
        Path("work").mkdir()
        Path("out").mkdir()

    # Query the resulting RPM headers for unique file ownership, generated state, protected
    # configuration and license flags.
    # https://rpm.org/docs/latest/manual/spec.html#ghost
    # https://rpm.org/docs/latest/manual/spec.html#config
    # https://rpm.org/docs/latest/manual/spec.html#license-since-rpm--411
    def test_rpm_filenames(self) -> None:
        abi: str = kernel_abi(PLAN, "rpm")
        for name in ("vmlinuz", "config", "System.map"):
            (self.root / "boot" / f"{name}-{abi}").write_bytes(b"fixture")
        for name in (f"lib/modules/{abi}", f"share/licenses/kvmnet-image-{abi}"):
            directory: Path = self.root / "usr" / name
            directory.mkdir(parents=True)
            (directory / "fixture").touch()
        modules: Path = self.root / f"usr/lib/modules/{abi}"
        for entry in ("modules.dep", "modules.dep.bin", "modules.builtin", "modules.order"):
            (modules / entry).write_bytes(b"fixture")
        meta, dest = Path("meta"), Path("out")
        payload.tools(meta, "rpm", abi)
        driver_fixture(self.root, abi, "rpm")
        rpm.build(self.root, meta, dest, PLAN, native_arch())
        self.assertEqual(
            {p.name for p in dest.iterdir()}, set(package_files(PLAN, "rpm", native_arch()))
        )
        # A failed pre stops a single RPM. Check the expanded script in every header,
        # including literal printf formats that go through the RPM macro processor.
        # https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#EXIT_STATUS
        # https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
        guard: str = (artifacts.ROOT / "packaging/common/preflight").read_text().strip()
        for archive in dest.glob("*.rpm"):
            # Query the actual header. A misspelled --define silently leaves the host defaults.
            # https://github.com/rpm-software-management/rpm/blob/rpm-6.1.0-release/docs/man/rpmbuild-config.5.scd#L147-L161
            stamp: str = subprocess.check_output(
                ["rpm", "-qp", "--qf", "%{BUILDHOST} %{BUILDTIME}", archive], text=True
            )
            self.assertEqual(stamp, f"{PROJECT_NAME} {PLAN['serial']}", archive.name)
            pre: str = subprocess.check_output(
                ["rpm", "-qp", "--qf", "%{PREIN}", archive], text=True
            )
            self.assertTrue(pre.startswith(guard), archive.name)
            subprocess.run(["sh", "-n"], input=pre, text=True, check=True)
        image: Path = next(dest.glob("kvmnet-image-*.rpm"))
        driver: Path = next(dest.glob("kvmnet-nvidia-*.rpm"))
        amd: Path = next(dest.glob("kvmnet-amdgpu-*.rpm"))
        tracker: Path = next(dest.glob(f"{AMDGPU_PACKAGE}-*.rpm"))
        shared: Path = next(dest.glob("kvmnet-drm-*.rpm"))
        policy: Path = next(dest.glob(f"{PACKAGE}-{PLAN['version']}-*.rpm"))
        flags: str = subprocess.check_output(
            ["rpm", "-qp", "--qf", "[%{FILEFLAGS:fflags} %{FILENAMES}\\n]", image], text=True
        )
        # Verify the scriptlet phases and dependency in the built header. The native
        # plugins own boot entry creation and removal, including the optional Type 1 flag.
        # https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
        # https://rpm.org/docs/6.1.x/man/rpm-scriptlets.7#Transaction_scripts
        # https://man7.org/linux/man-pages/man8/kernel-install.8.html#OPTIONS
        post, preun = subprocess.check_output(
            ["rpm", "-qp", "--qf", "%{POSTTRANS}\n---\n%{PREUN}", image], text=True
        ).split("\n---\n")
        self.assertIn(f'kernel-install add {abi} "$source"', post)
        self.assertIn(f"set -- remove {abi}", preun)
        self.assertIn("--entry-type type1", preun)
        self.assertNotIn("grubby --add-kernel", post)
        self.assertNotIn("grubby --remove-kernel", preun)
        self.assertIn(
            "/usr/bin/kernel-install", subprocess.check_output(["rpm", "-qpR", image], text=True)
        )
        # Allow the distribution's preun plugins to remove the boot payload before
        # RPM erases the files. Only the pending marker and generated outputs are ghosts.
        # https://rpm.org/docs/latest/manual/spec.html#missingok-since-rpm--414-in-standalone-form
        # https://rpm.org/docs/latest/manual/spec.html#ghost
        for name in ("vmlinuz", "config", "System.map"):
            self.assertIn(f"m /boot/{name}-{abi}\n", flags)
        # Ghosts without a buildroot file otherwise verify against mode 0000.
        # Query all their recorded modes, including indexes absent from this fixture.
        # https://rpm.org/docs/latest/manual/spec.html#attrmode-user-group-filedirectory
        # https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
        modes: str = subprocess.check_output(
            ["rpm", "-qp", "--qf", "[%{FILEMODES:perms} %{FILENAMES}\\n]", image], text=True
        )
        self.assertIn(f"g /boot/initramfs-{abi}.img\n", flags)
        self.assertIn(f"g /var/lib/rpm-state/kvmnet-{abi}\n", flags)
        for entry in ("modules.dep", "modules.dep.bin", "modules.weakdep"):
            self.assertIn(f"g /usr/lib/modules/{abi}/{entry}\n", flags)
        for line in flags.splitlines():
            if line.startswith("g "):
                path = line[2:]
                expected = "-rw-------" if path.startswith("/boot/") else "-rw-r--r--"
                self.assertIn(f"{expected} {path}\n", modes)
        for entry in ("modules.builtin", "modules.order"):
            self.assertIn(f"\n /usr/lib/modules/{abi}/{entry}\n", flags)
        for archive in dest.glob("*.rpm"):
            license_files: str = subprocess.check_output(
                ["rpm", "-qp", "--licensefiles", archive], text=True
            )
            expression: str = subprocess.check_output(
                ["rpm", "-qp", "--qf", "%{LICENSE}", archive], text=True
            )
            self.assertIn("/MIT\n", license_files)
            if archive in (image, shared, driver, amd):
                self.assertIn("/copyright\n", license_files)
                self.assertIn("GPL-2.0-only", expression)
                self.assertIn("MIT", expression)
                self.assertEqual("BSD-3-Clause" in expression, archive == driver)
            else:
                self.assertEqual(expression, "MIT")
                self.assertNotIn("/copyright", license_files)
        listing: dict[Path, list[str]] = {
            file: subprocess.check_output(["rpm", "-qpl", file], text=True).splitlines()
            for file in dest.glob("*.rpm")
        }
        # rpm -qpl includes explicitly owned directories as well as files. Account for every
        # entry, including the directory shared by the optional GPU tracking packages.
        # https://rpm.org/docs/latest/manual/spec.html#dir
        # https://rpm.org/docs/6.1.x/man/rpm.8#QUERY_OPTIONS
        self.assertEqual(
            {name.removeprefix("/") for name in listing[policy]},
            boot_files("rpm", abi)
            | {"usr/share/kvmnet", "usr/lib/kvmnet", f"usr/share/licenses/{PACKAGE}"},
        )
        for owned_dir, owner in (
            ("/usr/share/kvmnet", policy),
            ("/usr/share/man/man8/kvmnet.8.gz", policy),
            (f"/usr/lib/modules/{abi}/kernel/drivers/gpu/drm", shared),
        ):
            self.assertEqual(
                [file for file, paths in listing.items() if owned_dir in paths], [owner]
            )
        for file in (driver, amd):
            self.assertIn(
                f"kvmnet-drm-{abi} =", subprocess.check_output(["rpm", "-qpR", file], text=True)
            )
            self.assertNotIn("/drm.ko", subprocess.check_output(["rpm", "-qpl", file], text=True))
        self.assertIn("/drm.ko", subprocess.check_output(["rpm", "-qpl", shared], text=True))
        self.assertNotIn("/gpu/drm", subprocess.check_output(["rpm", "-qpl", image], text=True))
        self.assertIn("amdgpu.ko", subprocess.check_output(["rpm", "-qpl", amd], text=True))
        self.assertIn(
            f"kvmnet-image-{abi} =", subprocess.check_output(["rpm", "-qpR", amd], text=True)
        )
        self.assertIn(
            f"kvmnet-amdgpu-{abi} =", subprocess.check_output(["rpm", "-qpR", tracker], text=True)
        )
        self.assertNotIn("/updates", subprocess.check_output(["rpm", "-qpl", image], text=True))
        self.assertIn("nvidia-uvm.ko", subprocess.check_output(["rpm", "-qpl", driver], text=True))
        self.assertIn(
            f"kvmnet-image-{abi} =", subprocess.check_output(["rpm", "-qpR", driver], text=True)
        )

    # Produce a small signed repository and use both Alpine client versions to check origin,
    # architecture and archive.
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-repositories.5.scd#L41-L50
    # https://github.com/alpinelinux/apk-tools/blob/84f46aecf4100b943c55eeab327da9ba28aff1d1/doc/apk-verify.8.scd#L9-L21
    def test_signed_apk_repositories(self) -> None:
        # Follow the unsigned build -> isolated signer -> fresh client path with tiny packages.
        abi: str = kernel_abi(PLAN, "apk")
        kernel_fixture(self.root, abi, "apk")
        payload.tools(self.root, "apk", abi)
        for arch in ARCHES:
            (self.root / "boot/vmlinuz-kvmnet").write_text(arch)
            dest: Path = Path("out") / arch
            dest.mkdir()
            alpine.build(self.root, dest, PLAN, arch)
            self.assertEqual(
                {p.name for p in dest.iterdir()}, set(package_files(PLAN, "apk", arch))
            )
            shutil.copytree(dest, artifacts.SITE / "apk" / arch, copy_function=shutil.copyfile)

        ec: Path = Path("work/test.ec")
        public: Path = artifacts.SITE / "keys/kvmnet.ec.pub"
        public.parent.mkdir()
        subprocess.run(
            [
                "openssl",
                "genpkey",
                "-algorithm",
                "EC",
                "-pkeyopt",
                "ec_paramgen_curve:P-384",
                "-out",
                ec,
            ],
            check=True,
        )
        subprocess.run(["openssl", "pkey", "-in", ec, "-pubout", "-out", public], check=True)
        indexes.apk(ec)
        shutil.copyfile(licenses.PROJECT, artifacts.SITE / "LICENSE")
        subprocess.run(["sh", self.client, abi], check=True)
