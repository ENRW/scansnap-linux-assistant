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
        self.assertTrue((self.app / "scan_progress.py").is_file())
        self.assertTrue((self.app / "scan_ocr.py").is_file())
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

    def test_scanner_button_events(self):
        # Replay the sensor's short pulses with a monotonic clock, without USB.
        source = """
#define main button_program_main
#include "button.c"
#undef main
#include <assert.h>
int main(void) {
    struct press key = {0};
    assert(sample_interval(&key, 0) == 80);
    assert(sample_interval(&key, 1) == 10);
    assert(!button_event(&key, 1, 0));  /* held when opened */
    assert(!button_event(&key, 0, 40));
    assert(!button_event(&key, 1, 200));
    assert(sample_interval(&key, 0) == 10);
    assert(!button_event(&key, 1, 210));
    assert(!button_event(&key, 0, 225));
    assert(!button_event(&key, 1, 249)); /* contact bounce */
    assert(key.count == 1);
    assert(!button_event(&key, 0, 330));
    assert(!button_event(&key, 0, 1499));
    assert(button_event(&key, 0, 1500) == 10);
    key = (struct press){0};
    assert(!button_event(&key, 0, 0));
    assert(!button_event(&key, 1, 22099));
    assert(!button_event(&key, 0, 22166));
    assert(!button_event(&key, 1, 22499));
    assert(!button_event(&key, 0, 22525));
    assert(!button_event(&key, 1, 22550)); /* bounce after press two */
    assert(!button_event(&key, 0, 23798));
    assert(button_event(&key, 0, 23799) == 12);
    /* A short second pulse with the feeder loaded used to be lost. */
    for (int gap = 70; gap <= 720; gap += 10) {
        key = (struct press){0};
        assert(!button_event(&key, 0, 0));
        assert(!button_event(&key, 1, 500));
        assert(!button_event(&key, 0, 511));
        assert(!button_event(&key, 1, 500 + gap));
        assert(key.count == 2);
        assert(!button_event(&key, 0, 511 + gap));
        assert(button_event(&key, 0, 500 + gap + PRESS_GAP_MS) == 12);
    }
    key = (struct press){0};
    assert(!button_event(&key, 0, 0));
    assert(!button_event(&key, 1, 100));
    assert(!button_event(&key, 0, 140));
    assert(!button_event(&key, 1, 1210)); /* slow second press */
    assert(!button_event(&key, 0, 1235));
    assert(button_event(&key, 1, 2400) == 13); /* full window for press three */
    key = (struct press){0};
    for (int i = 0; i < 3; i++) {
        assert(!button_event(&key, 0, i * 125));
        assert(button_event(&key, 1, i * 125 + 25) == (i == 2 ? 13 : 0));
    }
    key = (struct press){0};
    assert(!button_event(&key, 0, 0));
    assert(!button_event(&key, 1, 100));
    assert(!button_event(&key, 1, 750));
    assert(button_event(&key, 1, 1400) == 10); /* held button */
    return 0;
}
"""
        executable = self.home / "events"
        subprocess.run(["gcc", "-std=c17", "-Wall", "-Wextra", "-Werror",
                        "-I", SCRIPT.parent, "-x", "c", "-", "-lsane", "-o", executable],
                       text=True, input=source, cwd=self.home, check=True)
        subprocess.run([executable], check=True, timeout=5)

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
