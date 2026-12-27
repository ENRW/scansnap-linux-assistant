# ScanSnap Linux Assistant unter Arch Linux

## Einmal pro Benutzer einrichten

1. Melde dich in KDE Plasma an. Schließe Skanpage und verbinde den aufgeklappten iX1400 über USB.
2. Führe `scansnap-linux-assistant setup` **ohne sudo** aus. Der Assistent kontrolliert die Programme und OCR-Sprachdaten und prüft dann den Scanner ohne Papiereinzug. Bei mehreren Geräten gib den vollständigen Namen aus `scanimage -L` in Anführungszeichen hinter `setup` an.
3. Lege einen Testbon ein und drücke die blaue Taste zweimal für die Automatik. Prüfe im Dokumentenordner unter `Scans/Bons`, welche Seite gespeichert wurde.

Der Dienst läuft sofort und bei jeder grafischen Anmeldung. Skanpage pausiert die Tastenautomatik. Ohne angeschlossenen Scanner wartet der Dienst auf die USB-Verbindung.

Ein Druck auf die blaue Taste speichert eine A4-Bild-PDF ohne leere Seiten. Zwei Tastendrücke starten die Automatik mit Texterkennung und Belegsortierung. Drei Tastendrücke speichern beide Seiten jedes Blatts in einer A4-PDF, einschließlich leerer Seiten. Die Taste jeweils ganz loslassen und nach etwa 0,7 Sekunden erneut drücken. Jeder erkannte Impuls aktualisiert die Modusmeldung. Zwischen zwei Drücken dürfen höchstens 1,3 Sekunden liegen.

| Befehl | Wirkung |
|---|---|
| `scansnap-linux-assistant check` | Python-Module, externe Programme und OCR-Sprachdaten ohne Scannerzugriff prüfen |
| `scansnap-linux-assistant status` | Dienststatus und Autostart anzeigen |
| `scansnap-linux-assistant disable` | Dienst stoppen und Autostart abschalten |
| `scansnap-linux-assistant enable` | Vorhandene Konfiguration verwenden und Autostart einschalten |
| `systemctl --user restart scansnap.service` | Geänderte Einstellungen oder Programmupdates laden |

Die Datei `~/.config/scansnap.conf` enthält den Zielordner und die Scannereinstellungen. Mit `SCANSNAP_RECEIPT_SIDE=1` wechselst du von der zweiten auf die erste Bonseite. Mit `SCANSNAP_SKIP_BLANK_A4=no` behältst du in der Automatik beide A4-Seiten. Starte den Dienst nach Änderungen zwischen zwei Aufträgen neu.

## Vorhandene Installation und Entfernen

Das Paket installiert Programme unter `/usr/lib/scansnap-linux-assistant` und einen systemd-Benutzerdienst unter `/usr/lib/systemd/user`. Eine lokale `~/.config/systemd/user/scansnap.service` hat Vorrang. Die Einrichtung bricht in diesem Fall ab. Für einen Wechsel zuerst die bisherige Konfiguration sichern und die bisherige Einrichtung nach deren Anleitung entfernen. Bei älteren Installationen ohne Deinstallationsfunktion die lokale Unit zuerst prüfen und sichern. Niemals beide Varianten gleichzeitig betreiben.

Warte vor dem Entfernen auf die Abschlussmeldung aller Scans. Führe für jeden eingerichteten Benutzer `scansnap-linux-assistant disable` aus. Entferne anschließend das Paket mit `sudo pacman -R scansnap-linux-assistant`. Die Konfiguration und die Scans bleiben erhalten.

Die [deutsche Anleitung](README.md) beschreibt die Belegerkennung. Verwende für die Paketinstallation und -entfernung die obigen Befehle. Das Skript `einrichten.sh` gehört zur separaten Installation aus dem Quellcode.

## English

Press once for a single A4 image PDF that skips blank sides, twice for automatic sorting or three times to save both sides of every sheet in a single A4 PDF, including blank sides. Release the button fully and allow about 0.7 seconds between presses. Each pulse updates the mode notification. The maximum gap is 1.3 seconds.

Connect the USB iX1400, open its lid and close Skanpage. Run `scansnap-linux-assistant setup` as your regular KDE desktop user. The command checks the scanner without feeding paper, writes `~/.config/scansnap.conf` and starts the service now and at each graphical login. If there are multiple devices, append a quoted SANE device name from `scanimage -L`.

Use `scansnap-linux-assistant check` to verify the programs and OCR data without accessing the scanner. Use `scansnap-linux-assistant status` to check the service. Test the saved side with a disposable receipt. See the [English guide](README.en.md) for scanning and configuration. Use the packaged commands for setup and removal. A pre-existing per-user unit takes priority and is left untouched. Back up your settings and remove any previous manual installation before switching.

After changing settings or upgrading, wait for pending jobs and run `systemctl --user restart scansnap.service`. Before removing the package, run `scansnap-linux-assistant disable` as each configured user, then `sudo pacman -R scansnap-linux-assistant`. Scans and settings remain in place. To reuse existing settings after reinstallation, run `scansnap-linux-assistant enable`.
