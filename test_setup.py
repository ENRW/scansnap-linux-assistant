"""Exercise the installer in a disposable home with no desktop or USB access."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("einrichten.sh").resolve()
DEVICE = "fujitsu:ScanSnap iX1400:001"


class InstallerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.conf = self.home / ".config/scansnap.conf"
        self.unit = self.home / ".config/systemd/user/scansnap.service"
        self.app = self.home / ".local/lib/scansnap"
        self.scans = self.home / "Test Documents/Scans"
        self.env = dict(HOME=str(self.home), PATH=f"{self.bin}:/usr/bin",
                        TMPDIR=str(self.home), LANG="C.UTF-8", DEVICES=DEVICE)
        for command in ("notify-send", "skanpage", "kwriteconfig6"):
            self.stub(command, "exit 1")
        self.stub("pgrep", "exit 1")
        self.stub("xdg-user-dir", 'echo "$HOME/Test Documents"')
        self.stub("systemctl", 'echo "$*" >> "$HOME/service-calls"')
        self.stub("scanimage", """
            case "$1" in
                -f) [[ "$2" == '%d%n' ]] && echo "$DEVICES" ;;
                -d) [[ "$2" == "$EXPECTED" && "$3" == --dont-scan ]] ;;
                *) exit 1 ;;
            esac
        """)
        self.env["EXPECTED"] = DEVICE
        # The real C helper is compiled independently. Only the probe is simulated.
        self.stub("gcc", """
            while [[ "$1" != -o ]]; do shift; done
            cat > "$2" <<'PROBE'
#!/usr/bin/env bash
[[ "$1" == "$EXPECTED" && "$2" == --probe ]]
PROBE
            chmod 700 "$2"
        """)

    def stub(self, name, body):
        path = self.bin / name
        path.write_text("#!/usr/bin/env bash\nset -eu\n" + body + "\n")
        path.chmod(0o700)

    def run_setup(self, *args, success=True):
        result = subprocess.run(["bash", SCRIPT, *args], env=self.env, cwd=self.home,
                                text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def test_auto_install_and_uninstall(self):
        self.env["DEVICES"] = "test:0\n" + DEVICE
        self.run_setup()
        self.assertTrue(self.unit.is_file())
        self.assertTrue((self.app / "button").is_file())
        self.assertIn(f'SCANSNAP_FOLDER="{self.scans}"', self.conf.read_text())
        self.assertEqual(self.conf.stat().st_mode & 0o777, 0o600)
        self.assertIn("--user enable --now scansnap.service",
                      (self.home / "service-calls").read_text())
        pdf = self.scans / "Bons/test.pdf"
        pdf.write_bytes(b"existing file")
        self.run_setup(success=False)
        self.run_setup("--uninstall")
        self.assertEqual(pdf.read_bytes(), b"existing file")
        for path in (self.conf, self.app, self.unit):
            self.assertFalse(path.exists())

    def test_ambiguous_device_requires_a_choice(self):
        self.env["DEVICES"] = DEVICE + "\nfujitsu:ScanSnap iX1400:002"
        self.run_setup(success=False)
        self.assertFalse(self.conf.exists())
        self.run_setup(DEVICE)
        self.assertIn(f'SCANSNAP_DEVICE="{DEVICE}"', self.conf.read_text())

    def test_missing_scanner_and_invalid_arguments(self):
        self.env["DEVICES"] = "test:0"
        for args in ([], ["test:0"], ["--check", DEVICE], ["--uninstall", DEVICE]):
            self.run_setup(*args, success=False)
        self.assertFalse(self.unit.exists())

    def test_do_not_remove_unrelated_service(self):
        self.run_setup()
        self.unit.write_text("[Unit]\nDescription=Another service\n")
        self.run_setup("--uninstall", success=False)
        self.assertTrue(self.unit.exists())
        self.assertTrue(self.conf.exists())
        self.assertTrue(self.app.exists())


if __name__ == "__main__":
    unittest.main()
