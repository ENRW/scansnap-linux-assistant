"""Check a locally built Arch package without installing it or accessing USB."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest


NAME = "scansnap-linux-assistant"
DEVICE = "fujitsu:ScanSnap iX1400:001"
ARCHIVE = Path(sys.argv[1]).resolve() if __name__ == "__main__" and len(sys.argv) > 1 else None


@unittest.skipUnless(ARCHIVE, "pass the built .pkg.tar.zst as the first argument")
class ArchPackageTest(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        root = Path(area.name)
        with tarfile.open(ARCHIVE) as package:
            package.extractall(path=root, filter="data")
        self.metadata = (root / ".PKGINFO").read_text()
        self.prefix = root / "usr"
        self.command = self.prefix / "bin" / NAME
        self.app = self.prefix / "lib" / NAME / "scansnap_assistant"
        self.button = self.app / "button"
        self.unit = self.prefix / "lib/systemd/user/scansnap.service"
        self.home = root / "home"
        self.home.mkdir()
        self.config = self.home / ".config/scansnap.conf"
        self.docs = self.home / 'Dokumente "Büro"'
        self.calls = self.home / "calls"
        self.calls.touch()
        self.bin = root / "stubs"
        self.bin.mkdir()
        self.env = dict(HOME=str(self.home), PATH=f"{self.bin}:/usr/bin", LANG="C.UTF-8",
                        OPENBLAS_NUM_THREADS="1", UNIT=str(self.unit), DEVICES=DEVICE,
                        DOCS=str(self.docs), CALLS=str(self.calls))
        self.stub(self.bin / "systemctl", """
            [[ "$1" == --user ]]
            echo "$*" >> "$CALLS"
            if [[ "$2" == show ]]; then echo "$UNIT"; fi
        """)
        self.stub(self.bin / "pgrep", "exit 1")
        self.stub(self.bin / "xdg-user-dir", 'echo "$DOCS"')
        self.stub(self.bin / "scanimage", """
            case "$1" in
                -f) [[ "$2" == '%d%n' ]] && echo "$DEVICES" ;;
                -d) [[ "$3" == --dont-scan ]] && echo "probe $2" >> "$CALLS" ;;
                *) exit 1 ;;
            esac
        """)
        # Keep the real executable for inspection. Replace it only in the temp copy.
        self.button.rename(self.button.with_suffix(".real"))
        self.stub(self.button, '[[ "$2" == --probe ]]')

    @staticmethod
    def stub(path, body):
        path.write_text("#!/usr/bin/bash\nset -eu\n" + body + "\n")
        path.chmod(0o700)

    def cli(self, *args, success=True):
        proc = subprocess.run([self.command, *args], env=self.env, cwd=self.home,
                              capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode == 0, success, proc.stderr + proc.stdout)
        return proc

    def test_artifacts(self):
        self.cli("--help")
        self.assertTrue((self.app / "scan_progress.py").is_file())
        self.assertTrue((self.app / "scan_ocr.py").is_file())
        self.assertTrue(os.access(self.button.with_suffix(".real"), os.X_OK))
        self.assertIn("MIT License", (self.prefix / "share/licenses" / NAME / "LICENSE").read_text())
        unit = self.unit.read_text()
        self.assertIn("WantedBy=graphical-session.target", unit)
        self.assertIn("ConditionPathExists=%h/.config/scansnap.conf", unit)
        self.assertIn(f"/usr/bin/{NAME} service", unit)
        self.assertNotIn(".local/lib/", unit)

    def test_external_dependencies_are_declared_and_present(self):
        # Commands invoked via subprocess and Tesseract models are invisible
        # to namcap's normal library and interpreter dependency analysis.
        programs = {
            "magick": "imagemagick", "notify-send": "libnotify", "pgrep": "procps-ng",
            "qpdf": "qpdf", "scanimage": "sane", "skanpage": "skanpage",
            "systemctl": "systemd", "tesseract": "tesseract", "xdg-user-dir": "xdg-user-dirs",
        }
        files = {f"/usr/bin/{cmd}": pkg for cmd, pkg in programs.items()}
        import dbus
        files[dbus.__file__] = "python-dbus"
        for lang in ("deu", "eng", "osd"):
            files[f"/usr/share/tessdata/{lang}.traineddata"] = f"tesseract-data-{lang}"
        declared = {line.split(" = ", 1)[1] for line in self.metadata.splitlines()
                    if line.startswith("depend = ")}
        for path, owner in files.items():
            with self.subTest(path=path):
                self.assertIn(owner, declared)
                self.assertEqual(subprocess.check_output(
                    ["pacman", "-Qqo", path], text=True, timeout=15).strip(), owner)

    def test_check_runs_without_scanner_or_user_service(self):
        self.stub(self.bin / "scanimage", 'echo "USB" >> "$CALLS"; exit 1')
        # Local or user-supplied modules must not shadow the packaged modules.
        for name in ("scan_names", "scan_ocr", "scan_progress", "scansnap", "scansnap_assistant"):
            (self.home / f"{name}.py").write_text("raise RuntimeError('wrong module')")
        self.env["PYTHONPATH"] = str(self.home)
        self.assertIn("deu, eng, osd", self.cli("check").stdout)
        self.assertEqual(self.calls.read_text(), "")
        self.assertFalse(self.config.exists())

    def test_missing_ocr_data_blocks_setup(self):
        self.stub(self.bin / "tesseract", '[[ "$1" == --list-langs ]] && echo eng')
        for action in ("check", "setup"):
            self.assertIn("deu, osd", self.cli(action, success=False).stderr)
        self.assertFalse(self.config.exists())
        self.assertNotIn("probe ", self.calls.read_text())
        self.assertNotIn("enable --now", self.calls.read_text())

    def test_missing_program_blocks_setup(self):
        for name in ("notify-send", "qpdf", "tesseract"):
            (self.bin / name).symlink_to(shutil.which(name))
        self.env["PATH"] = str(self.bin)
        self.assertIn("Missing executable(s): magick", self.cli("setup", success=False).stderr)
        self.assertNotIn("probe ", self.calls.read_text())
        self.assertFalse(self.config.exists())

    def test_service_uses_packaged_code(self):
        # Invalid options make the worker fail before checking USB or creating a folder.
        self.env.update(SCANSNAP_DEVICE=DEVICE, SCANSNAP_FOLDER=str(self.docs),
                        SCANSNAP_RECEIPT_SIDE="invalid")
        self.assertIn("SCANSNAP_RECEIPT_SIDE", self.cli("service", success=False).stderr)
        self.assertFalse(self.docs.exists())
        self.assertEqual(self.calls.read_text(), "")

    def test_config_and_autostart(self):
        self.cli("setup")
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        config = self.config.read_text()
        self.assertIn(f'SCANSNAP_DEVICE="{DEVICE}"', config)
        folder = self.docs / "Scans"
        self.assertIn("SCANSNAP_FOLDER=" + json.dumps(str(folder), ensure_ascii=False), config)
        for sub in ("Bons", "Rechnungen", "Lieferscheine"):
            self.assertTrue((folder / sub).is_dir())
        calls = self.calls.read_text()
        self.assertIn("probe " + DEVICE, calls)
        self.assertIn("--user enable --now scansnap.service", calls)
        self.assertIn("--user is-active scansnap.service", calls)
        document = folder / "Bons/test.pdf"
        document.write_bytes(b"synthetic test file")
        self.cli("status")
        self.cli("disable")
        self.assertIn("--user disable --now scansnap.service", self.calls.read_text())
        self.cli("enable")
        self.assertEqual(self.config.read_text(), config)
        self.assertEqual(document.read_bytes(), b"synthetic test file")

    def test_local_service_has_priority(self):
        local = self.config.parent / "systemd/user/scansnap.service"
        local.parent.mkdir(parents=True)
        local.write_text("manual service")
        for action in ("setup", "enable", "disable"):
            self.cli(action, success=False)
        self.assertEqual(self.calls.read_text(), "")
        self.assertEqual(local.read_text(), "manual service")

    def test_keep_existing_config(self):
        self.config.parent.mkdir()
        self.config.write_text("keep me")
        self.cli("setup", success=False)
        self.assertEqual(self.config.read_text(), "keep me")
        self.assertNotIn("enable --now", self.calls.read_text())

    def test_missing_and_multiple_devices(self):
        self.env["DEVICES"] = "test:0"
        self.cli("setup", success=False)
        self.env["DEVICES"] = DEVICE + "\nfujitsu:ScanSnap iX1400:002"
        self.cli("setup", success=False)
        self.cli("setup", "test:0", success=False)
        self.assertFalse(self.config.exists())
        self.assertNotIn("enable --now", self.calls.read_text())
        self.cli("setup", DEVICE)
        self.assertTrue(self.config.is_file())

    def test_busy_or_failed_probe(self):
        self.stub(self.bin / "pgrep", "exit 0")
        self.cli("setup", success=False)
        self.stub(self.bin / "pgrep", "exit 1")
        self.stub(self.button, "exit 1")
        self.cli("setup", success=False)
        self.assertFalse(self.config.exists())
        self.assertNotIn("enable --now", self.calls.read_text())


if __name__ == "__main__":
    if not ARCHIVE:
        sys.exit("Usage: python packaging/test_package.py <package.pkg.tar.zst>")
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
