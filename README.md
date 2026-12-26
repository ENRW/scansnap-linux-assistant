# ScanSnap Linux Assistant

[English guide](README.en.md) · [MIT-Lizenz](LICENSE) · [Fehler melden](https://github.com/ENRW/scansnap-linux-assistant/issues)

**Ein Druck auf die blaue Taste des ScanSnap iX1400 erzeugt durchsuchbare PDFs unter Linux.** Der Assistent richtet schiefe Bons aus, lässt leere A4-Seiten aus und benennt Belege nach Datum, Firma und Nummer. Tesseract erkennt deutschen und englischen Text lokal. Die Ablageregeln und Meldungen sind auf Deutsch.

Getestet mit **iX1400 über USB, CachyOS, KDE Plasma 6 und SANE 1.4**. Das unabhängige Community-Projekt verwendet den vorhandenen SANE-Treiber `fujitsu`. Die USB-Erkennung und die Sensorabfrage sind auf den iX1400 abgestimmt. Andere Modelle und Desktop-Umgebungen sind bisher ungetestet.

## Installation unter CachyOS und Arch Linux

Du brauchst eine grafische Benutzersitzung mit systemd und das native Skanpage-Paket mit `/usr/bin/skanpage`. Installiere die Pakete auf einem aktuellen System.

```bash
sudo pacman -S --needed git gcc sane skanpage kconfig python python-numpy python-pillow \
  imagemagick tesseract tesseract-data-deu tesseract-data-eng tesseract-data-osd \
  qpdf libnotify procps-ng xdg-user-dirs
```

Verbinde den Scanner per USB, klappe ihn auf und schließe Skanpage. Führe die folgenden Befehle als normaler Benutzer **ohne sudo** aus. Wer den Quellcode als ZIP heruntergeladen hat, öffnet das entpackte Verzeichnis im Terminal und beginnt mit `bash einrichten.sh --check`.

```bash
git clone https://github.com/ENRW/scansnap-linux-assistant.git
cd scansnap-linux-assistant
bash einrichten.sh --check
scanimage -L
bash einrichten.sh
```

- `--check` prüft Programme und OCR-Sprachen und kompiliert den Tastenhelfer ohne Zugriff auf den Scanner.
- `scanimage -L` sollte den iX1400 als `fujitsu:ScanSnap iX1400:…` anzeigen. Bei mehreren Geräten übergib den vollständigen Namen in Anführungszeichen an `bash einrichten.sh`. Der Name enthält die Seriennummer.
- Das Skript prüft Sensoren und Scanoptionen ohne Papiereinzug. Es installiert unter `~/.local/lib/scansnap/` und aktiviert `scansnap.service` für die eigene Sitzung. Eine bestehende Einrichtung bleibt unberührt.
- Optional ersetzt `bash einrichten.sh --configure-skanpage` den letzten Befehl. Damit werden auch Scanner, A4-Duplexprofil, OCR und Zielordner in Skanpage gesetzt. Diese Änderungen bleiben nach der Deinstallation bestehen.

## Der erste Scan

1. Nimm einen unkritischen Testbon und markiere bei Bedarf beide Seiten unterschiedlich. Lege ihn gerade mit der Oberkante zuerst ein und schiebe die Seitenführungen ans Papier.
2. Drücke die blaue Taste einmal. Warte nach dem Einzug auf die Abschlussmeldung von KDE.
3. Öffne den Ordner `Scans` in deinem Dokumentenverzeichnis. Prüfe, ob die PDF die bedruckte Seite und beide Enden des Bons zeigt. Falls die Rückseite erscheint, stelle `SCANSNAP_RECEIPT_SIDE=1` ein und starte den Dienst neu.

**Prüfe die Ergebnisse, bevor du Originale ablegst oder entsorgst.** Die Automatik kann schwache Randnotizen übersehen, schmale zweiseitige Dokumente als Bon einordnen oder Überschriften falsch lesen. Für solche Vorlagen, Fotos und manuelle Einstellungen öffne Skanpage. Solange es geöffnet ist, pausiert die Tastenautomatik.

## Was wird gespeichert?

| Vorlage | Beispiel im Ordner `Scans` |
|---|---|
| Bon | `Bons/2026-03-04_Testmarkt_GmbH_Bon.pdf` |
| Rechnung | `Rechnungen/2026-03-02_Papierhaus_GmbH_Rechnung_RE-00452.pdf` |
| Lieferschein | `Lieferscheine/2026-03-05_Holzhandel_GmbH_Lieferschein_LS-12345.pdf` |
| Anderes Dokument | `2026-03-07_Feldmann_AG_Dokument.pdf` |

- **Bons** werden beidseitig eingezogen. Die Software vergleicht beide Papierbreiten und speichert bei erkanntem Bon genau eine Seite pro PDF. Sie erkennt typische Rollen mit 58 und 80 mm Breite sowie weitere schmale Belege von etwa 45 bis 105 mm. Bei wechselnder Schräglage richtet sie lange Bons abschnittsweise aus.
- **A4** wird auf jeder Seite einzeln auf sichtbare Schrift und Zeichnungen geprüft. Bei einem vollständig leeren Stapel meldet der Assistent, dass keine PDF gespeichert wurde. Bei anderen Formaten können nahezu weiße Rückseiten entfallen.
- **Stapel** werden bei einer neuen Rechnungs- oder Lieferscheinüberschrift sowie bei jedem Bon getrennt. Wiederholte Belegnummern und Hinweise wie „Seite 2 von 3“ helfen, Folgeseiten zuzuordnen. Ohne Überschrift können Verweise im Text die Ablage bestimmen. Unabhängige Dokumente ohne klare Überschriften besser getrennt scannen.
- **Dateinamen** enthalten ersatzweise das Scandatum, `Unbekannt` oder `ohne-Nr`. Schrägstriche in Nummern werden zu Bindestrichen. Bei gleichen Namen folgen `-2`, `-3` und so weiter. Vorhandene PDFs bleiben erhalten.
- **Bildqualität** wird mit 300 dpi und JPEG-Komprimierung auf eine kompakte PDF abgestimmt. Farbneutrale Bons werden in Graustufen gespeichert. Das Profil erfasst bis zu einen Meter Papierlänge. Bei zu wenig Text für die Orientierung dreht die Software das Bild um 180°.

## Einstellungen und Betrieb

Bearbeite `~/.config/scansnap.conf` und starte den Dienst zwischen zwei Aufträgen neu.

| Einstellung | Bedeutung |
|---|---|
| `SCANSNAP_RECEIPT_SIDE=2` | Zweite Seite des Duplexpaars behalten. Für die andere Einlegerichtung `1` wählen. |
| `SCANSNAP_SKIP_BLANK_A4=yes` | Mit `no` beide A4-Seiten erhalten, auch bei sehr blasser Schrift. |
| `SCANSNAP_FOLDER` | Absoluter Pfad in Anführungszeichen. Das lokale Dateisystem muss Hardlinks unterstützen. |
| `SCANSNAP_DEVICE` | Vollständiger SANE-Gerätename in Anführungszeichen. |

```bash
systemctl --user status scansnap.service
journalctl --user -u scansnap.service -n 40
systemctl --user restart scansnap.service
```

Bei Papierstau oder Verarbeitungsfehlern bleiben vorhandene Zwischenstände im gemeldeten versteckten Auftragsordner. Dolphin zeigt ihn mit **Strg+H** an. Nach erfolgreicher Verarbeitung oder einem als leer erkannten Stapel werden die Rohbilder entfernt. Die Desktopmeldung kann einen Dateinamen mit Firma und Belegnummer zeigen. Wer den Zielordner synchronisiert, synchronisiert unter Umständen auch die Zwischenstände.

## Deinstallation

Warte, bis alle Aufträge abgeschlossen sind. Führe im Quellverzeichnis `bash einrichten.sh --uninstall` aus. Das entfernt Dienst, Programme und die zugehörige Konfiguration. Scans und Systempakete bleiben erhalten. Zum vorübergehenden Abschalten genügt `systemctl --user disable --now scansnap.service`. Mit `systemctl --user enable --now scansnap.service` schaltest du den Dienst wieder ein.

## Tests und Mitarbeit

Die Tests verwenden künstliche Belege und ein temporäres Benutzerverzeichnis. Sie benötigen keinen Scanner.

```bash
sudo pacman -S --needed poppler ttf-dejavu
python3 -B -m unittest -v
```

Gib bei Fehlern bitte Distribution, Desktop, Scanner-Modell, SANE-Version und reproduzierbare Schritte an. Entferne Seriennummern, persönliche Pfade und Belegdaten aus Protokollen. Verwende erfundene Beispiele anstelle echter Dokumente.

Der Quellcode steht unter der [MIT-Lizenz](LICENSE). Externe Pakete werden separat installiert und behalten ihre jeweiligen Lizenzen.
