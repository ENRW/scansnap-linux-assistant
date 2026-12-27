"""Configure the packaged ScanSnap service for the current graphical session."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


APP = Path(__file__).resolve().parent
PREFIX = APP.parents[2]
UNIT = "scansnap.service"
CONFIG = Path.home() / ".config/scansnap.conf"
DEVICE = re.compile(r"fujitsu:ScanSnap iX1400:[0-9]+")
TOOLS = ("magick", "notify-send", "pgrep", "qpdf", "scanimage",
         "/usr/bin/skanpage", "systemctl", "tesseract", "xdg-user-dir")
OCR_LANGUAGES = {"deu", "eng", "osd"}


def output(*args):
    return subprocess.check_output(args, text=True).removesuffix("\n")


def systemctl(*args):
    subprocess.run(["systemctl", "--user", *args], check=True)


def check_runtime():
    """Verify the installed tools and the data visible to Tesseract without USB access."""
    from .scansnap import BUTTON

    missing = [command for command in (*TOOLS, str(BUTTON)) if not shutil.which(command)]
    if missing:
        sys.exit("Missing executable(s): " + ", ".join(missing))
    available = output("tesseract", "--list-langs").splitlines()
    absent = OCR_LANGUAGES.difference(available)
    if absent:
        sys.exit("Missing Tesseract data: " + ", ".join(sorted(absent)))


def check_unit():
    if os.geteuid() == 0:
        sys.exit("Run this command as your desktop user, without sudo.")
    if Path(os.environ.get("XDG_CONFIG_HOME") or CONFIG.parent) != CONFIG.parent:
        sys.exit("This release requires the default ~/.config directory.")
    local = CONFIG.parent / "systemd/user" / UNIT
    if local.exists() or local.is_symlink():
        sys.exit("A local ~/.config/systemd/user/scansnap.service already exists. "
                 "Your setup has been left unchanged.")
    systemctl("daemon-reload")
    loaded = output("systemctl", "--user", "show", "--property=FragmentPath", "--value", UNIT)
    if Path(loaded).resolve() != PREFIX / "lib/systemd/user" / UNIT:
        sys.exit("The packaged scansnap.service is missing or shadowed by another unit.")


def setup(device):
    if CONFIG.exists() or CONFIG.is_symlink():
        sys.exit("Existing ~/.config/scansnap.conf preserved. Check it, then use "
                 "'scansnap-linux-assistant enable' to reuse it.")
    if subprocess.run(["pgrep", "-x", "-u", str(os.getuid()), "skanpage"],
                      stdout=subprocess.DEVNULL).returncode == 0:
        sys.exit("Close Skanpage and try again.")
    if device is None:
        devices = [line for line in output("scanimage", "-f", "%d%n").splitlines()
                   if DEVICE.fullmatch(line)]
        if not devices:
            sys.exit("No USB iX1400 found. Open the scanner and check 'scanimage -L'.")
        if len(devices) != 1:
            sys.exit("Multiple iX1400 scanners found. Pass a quoted device name from "
                     "'scanimage -L' after 'setup'.")
        device = devices[0]
    if not DEVICE.fullmatch(device):
        sys.exit("Expected a complete SANE device name for the USB iX1400.")

    # Probe exactly the options used for capture. Never feed paper during setup.
    from .scansnap import BUTTON, SCAN_OPTIONS
    subprocess.run([BUTTON, device, "--probe"], check=True)
    subprocess.run(["scanimage", "-d", device, "--dont-scan", *SCAN_OPTIONS], check=True)
    documents = output("xdg-user-dir", "DOCUMENTS")
    if not Path(documents).is_absolute() or any(ord(c) < 32 for c in documents):
        sys.exit("Invalid XDG documents directory.")
    folder = Path(documents) / "Scans"
    for subdir in ("Bons", "Rechnungen", "Lieferscheine"):
        (folder / subdir).mkdir(mode=0o700, parents=True, exist_ok=True)
    CONFIG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with CONFIG.open("x", encoding="utf-8") as conf:
        conf.write("# ScanSnap Linux Assistant\n"
                   f'SCANSNAP_DEVICE="{device}"\n'
                   f"SCANSNAP_FOLDER={json.dumps(str(folder), ensure_ascii=False)}\n"
                   "SCANSNAP_RECEIPT_SIDE=2\nSCANSNAP_SKIP_BLANK_A4=yes\n")
    print(f"Output directory: {folder}")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("check", help="check the installation without accessing the scanner")
    commands.add_parser("service", help="run the foreground worker managed by systemd")
    wizard = commands.add_parser("setup", help="probe the scanner, configure and enable autostart")
    wizard.add_argument("device", nargs="?", help="full SANE name if more than one iX1400 is connected")
    commands.add_parser("status", help="show current status and autostart settings")
    commands.add_parser("enable", help="start now and at desktop login using existing settings")
    commands.add_parser("disable", help="stop and disable autostart, keeping settings and scans")
    args = parser.parse_args()
    if args.action == "service":
        if not os.environ.get("SCANSNAP_DEVICE") or not os.environ.get("SCANSNAP_FOLDER"):
            sys.exit("Start scansnap.service through the systemd user manager.")
        from .scansnap import main as run_service
        run_service()
        return 0
    if args.action == "check":
        check_runtime()
        print("ScanSnap Linux Assistant: programs and Tesseract data (deu, eng, osd) available.")
        return 0
    if args.action == "status":
        return subprocess.call(["systemctl", "--user", "--no-pager", "status", UNIT])
    check_unit()
    if args.action == "disable":
        systemctl("disable", "--now", UNIT)
        return 0
    check_runtime()
    if args.action == "setup":
        setup(args.device)
    if not CONFIG.is_file() or CONFIG.is_symlink():
        sys.exit("Expected a regular ~/.config/scansnap.conf. Run 'scansnap-linux-assistant setup'.")
    systemctl("enable", "--now", UNIT)
    systemctl("is-active", UNIT)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as error:
        sys.exit(f"{Path(error.cmd[0]).name} failed (exit {error.returncode}).")
    except OSError as error:
        sys.exit(str(error))
