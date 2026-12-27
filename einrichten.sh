#!/usr/bin/env bash
# ScanSnap Linux Assistant — installation for the current desktop user.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"

usage() {
    cat <<'HELP'
bash einrichten.sh [--configure-skanpage] [SANE-Gerätename]
bash einrichten.sh --check       Programme und Build ohne Scanner testen
bash einrichten.sh --uninstall   Dienst, Programme und Konfiguration entfernen

Ohne Gerätenamen wird ein einzelner USB-iX1400 automatisch gewählt.
--configure-skanpage  Zusätzlich A4-, OCR- und Ordner-Einstellungen in Skanpage setzen.
                      Diese Änderungen bleiben nach der Deinstallation erhalten.
Vor Installation oder Deinstallation laufende Scanaufträge abschließen.
HELP
}

die() {
    printf '%s\n' "$*" >&2
    exit 1
}

app="$HOME/.local/lib/scansnap"
config="$HOME/.config"
state="$HOME/.local/state/skanpagestaterc"
unit="$config/systemd/user/scansnap.service"
conf="$config/scansnap.conf"
marker='# ScanSnap Linux Assistant'

uninstall_assistant() {
    [[ -d "$app" && ! -L "$app" && -f "$unit" && -f "$conf" ]] &&
        grep -Fxq "$marker" "$unit" && grep -Fxq "$marker" "$conf" ||
        die "Keine passende Installation gefunden. Es wurde nichts entfernt."
    systemctl --user disable --now scansnap.service
    rm -f -- "$unit" "$conf" "$app/button" "$app/scan_names.py" "$app/scan_ocr.py" "$app/scan_progress.py" "$app/scansnap.py"
    rmdir -- "$app" || echo "Weitere Dateien bleiben in $app."
    systemctl --user daemon-reload
    echo "ScanSnap Linux Assistant entfernt. Die Scans bleiben erhalten."
}

configure_skanpage=false
check_only=false
case "${1:-}" in
    -h|--help) usage; exit 0 ;;
    --check) check_only=true; shift ;;
    --uninstall)
        [[ $# == 1 ]] || die "Bitte --uninstall einzeln verwenden."
        uninstall_assistant
        exit 0 ;;
    --configure-skanpage) configure_skanpage=true; shift ;;
esac
pattern='^fujitsu:ScanSnap iX1400:[0-9]+$'
device=${1:-}
if (( $# > 1 )) || [[ $# == 1 && ( $check_only == true || ! "$device" =~ $pattern ) ]]; then
    usage >&2
    exit 1
fi

if ! $check_only; then
    for target in "$unit" "$app" "$conf"; do
        [[ ! -e "$target" && ! -L "$target" ]] ||
            die "Bereits vorhanden, Einrichtung abgebrochen: $target"
    done
    [[ "${XDG_CONFIG_HOME:-$config}" == "$config" ]] ||
        die "Diese Version erwartet die Benutzerkonfiguration in ~/.config."
fi

required=(gcc scanimage magick tesseract qpdf notify-send pgrep systemctl xdg-user-dir skanpage)
if $configure_skanpage; then required+=(kwriteconfig6); fi
missing=()
for program in "${required[@]}"; do
    command -v "$program" >/dev/null || missing+=("$program")
done
(( ${#missing[@]} == 0 )) || die "Fehlende Programme: ${missing[*]}"
/usr/bin/python3 -I -B -c 'import numpy, PIL; from PIL import Image, ImageFilter' ||
    die "Die Systemversion von Python benötigt NumPy und Pillow."
/usr/bin/python3 -I -B -c 'import dbus' 2>/dev/null ||
    echo "Hinweis: Für den KDE-Fortschrittsbalken bitte python-dbus installieren." >&2
languages=$(tesseract --list-langs)
for lang in deu eng osd; do
    grep -Fxq "$lang" <<< "$languages" || die "Tesseract-Sprachdaten fehlen: $lang"
done
build=$(mktemp -d)
trap 'rm -f -- "$build/button"; rmdir -- "$build"' EXIT
gcc -std=c17 -O2 -Wall -Wextra -Werror -fstack-protector-strong -D_FORTIFY_SOURCE=3 \
    -o "$build/button" button.c -lsane
if $check_only; then
    [[ -x /usr/bin/skanpage ]] || die "Das native Paket mit /usr/bin/skanpage wird benötigt."
    echo "Programme, Sprachdaten und Kompilierung geprüft. Kein Scannerzugriff."
    exit 0
fi
if pgrep -u "$UID" -x skanpage >/dev/null; then
    die "Skanpage ist geöffnet. Vor der Ersteinrichtung bitte schließen."
fi
systemctl --user show --property=Version >/dev/null || die "Keine systemd-Benutzersitzung erreichbar."
if [[ -z "$device" ]]; then
    devices=$(scanimage -f '%d%n') || die "SANE-Geräte konnten nicht abgefragt werden."
    while IFS= read -r candidate; do
        [[ "$candidate" =~ $pattern ]] || continue
        [[ -z "$device" ]] || die "Mehrere iX1400 gefunden. Bitte den SANE-Gerätenamen angeben."
        device=$candidate
    done <<< "$devices"
    [[ -n "$device" ]] || die "Kein iX1400 gefunden. USB-Anschluss und scanimage -L prüfen."
fi
"$build/button" "$device" --probe
scanimage -d "$device" --dont-scan --source "ADF Duplex" --mode Color --resolution 300 \
    --page-width 215.87 --page-height 1000 --overscan=On -x 221.1 -y 1012 --ald=yes \
    --swdeskew=no --swcrop=no --format=pnm

documents=$(xdg-user-dir DOCUMENTS)
[[ "$documents" == /* && "$documents" != *$'\n'* ]] || die "Ungültiger Dokumentenordner."
folder="$documents/Scans"
mkdir -p "$config/systemd/user" "$HOME/.local/lib" \
    "$folder/Bons" "$folder/Rechnungen" "$folder/Lieferscheine"
mkdir "$app"
install -m 700 "$build/button" "$app/button"
install -m 600 scan_names.py scan_ocr.py scan_progress.py scansnap.py "$app/"
install -m 600 scansnap.service "$unit"
# EnvironmentFile uses systemd double quotes, not shell expansion.
escaped=${folder//\\/\\\\}
escaped=${escaped//\"/\\\"}
{
    echo "$marker"
    printf 'SCANSNAP_DEVICE="%s"\nSCANSNAP_FOLDER="%s"\n' "$device" "$escaped"
    echo 'SCANSNAP_RECEIPT_SIDE=2'
    echo 'SCANSNAP_SKIP_BLANK_A4=yes'
} > "$conf"

systemctl --user daemon-reload
systemctl --user enable --now scansnap.service
systemctl --user is-active scansnap.service
echo "ScanSnap Linux Assistant ist eingerichtet. Zielordner: $folder"

if $configure_skanpage; then
    mkdir -p "$HOME/.local/state"
    kwriteconfig6 --file skanpagerc --group General --key defaultFolder "file://$folder"
    kwriteconfig6 --file skanpagerc --group ocr --key ocrEnabled --type bool true
    kwriteconfig6 --file skanpagerc --group ocr --key ocrLanguages "deu,eng"
    kwriteconfig6 --file "$state" --group general --key deviceName "$device"
    kwriteconfig6 --file "$state" --group general --key deviceVendor FUJITSU
    kwriteconfig6 --file "$state" --group general --key deviceModel "ScanSnap iX1400"
    while read -r key value; do
        kwriteconfig6 --file "$state" --group "Options For $device" --key "$key" "$value"
    done <<'SETTINGS'
KSane::PageSize A4
mode Color
source ADF Duplex
resolution 300
ald true
swdeskew true
swcrop false
page-width 210
page-height 297
br-x 210
br-y 297
SETTINGS
fi
