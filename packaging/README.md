# Arch-Paket für ScanSnap Linux Assistant

Das Verzeichnis [aur](aur/) enthält die Paketquellen für eine spätere AUR-Einreichung, einschließlich der versteckten Datei `.SRCINFO`. [ARCH.md](aur/ARCH.md) erklärt die Einrichtung aus Sicht der Anwender. Das Projekt und die Paketdateien stehen unter der MIT-Lizenz.

## Paket bauen und testen

Voraussetzungen sind ein aktuelles Arch Linux oder CachyOS mit `base-devel`, Python 3.14 oder neuer für den Test des Zstandard-Archivs und die in [PKGBUILD](aur/PKGBUILD) genannten Abhängigkeiten. Die folgenden Befehle starten im Projektverzeichnis. Sie installieren weder das Paket noch den Dienst.

```bash
mkdir -p dist
export PKGDEST="$PWD/dist" SRCPKGDEST="$PWD/dist"
export PACKAGER='ENRW <333042220+ENRW@users.noreply.github.com>'
cd packaging/aur
makepkg --printsrcinfo | cmp - .SRCINFO
makepkg --verifysource
makepkg --check
makepkg --source
python3 -B ../test_package.py "$(makepkg --packagelist | head -n 1)" -v
```

Bei einem erneuten Build mit gleicher Version ein leeres Ausgabeverzeichnis wählen. `check()` prüft die Programme und OCR-Sprachdaten und startet die Anwendungstests. Die separaten Pakettests entpacken die lokale Paketdatei in ein temporäres Verzeichnis. Sie simulieren USB, Skanpage und die systemd-Benutzersitzung. Sie prüfen unter anderem den Schutz vorhandener Benutzerdateien, das Aktivieren und Deaktivieren des Autostarts sowie den Abbruch bei fehlenden Programmen und Sprachdaten.

## Abhängigkeiten prüfen

Führe `namcap PKGBUILD` und `namcap "$PKGDEST"/*.pkg.tar.zst` mit allen Regeln aus. Ab Paketrevision 2 liegen die Module in einem gemeinsamen privaten Python-Paket. Der Starter verwendet den isolierten Python-Modus, die Module importieren sich gegenseitig über relative Importe. [package-imports.patch](aur/package-imports.patch) passt dazu die Kopie aus dem GitHub-Release an.

`namcap` 3.6.0 erkennt einige Aufrufe externer Programme und benötigte Datendateien nicht. Bei den folgenden Paketen meldet es deshalb „Dependency included, but may not be needed“. [test_package.py](test_package.py) vergleicht die deklarierten Abhängigkeiten im fertigen Archiv mit den von `pacman -Qqo` ermittelten Dateieigentümern. Der Befehl `scansnap-linux-assistant check` prüft zusätzlich die verfügbaren Programme und fragt die tatsächlich von Tesseract gefundenen Sprachdaten ab.

| Paket | Verwendete Datei oder Funktion |
|---|---|
| `imagemagick` | `magick` dreht und beschneidet Seiten und komprimiert sie als JPEG. |
| `libnotify` | `notify-send` meldet Abschluss und Fehler auf dem Desktop. |
| `procps-ng` | `pgrep` erkennt eine laufende Skanpage-Sitzung. |
| `qpdf` | Führt Seiten zusammen und prüft Seitenzahl und PDF-Struktur. |
| `skanpage` | Der C-Helfer überwacht `/usr/bin/skanpage` mit inotify, um den Scanner beim Öffnen sofort freizugeben. |
| `systemd` | `systemctl --user` verwaltet Dienst und Autostart. |
| `tesseract` | Erstellt den OCR-Text und die durchsuchbare PDF. |
| `tesseract-data-deu` | `deu.traineddata` für deutschen Text. |
| `tesseract-data-eng` | `eng.traineddata` für englischen Text. |
| `tesseract-data-osd` | `osd.traineddata` für die Seitenausrichtung. |
| `xdg-user-dirs` | `xdg-user-dir DOCUMENTS` ermittelt den Dokumentenordner. |

Die Tabelle beschreibt den geprüften Stand. Nach Änderungen jede Meldung erneut mit den im Programm tatsächlich verwendeten Funktionen abgleichen.

## Neue Version vorbereiten

Die lokale Paketrevision 14 enthält die Änderungen seit v0.1.0 in [batch-processing.patch](aur/batch-processing.patch). Einfacher Scan und Automatik prüfen umgeklappte Ecken und Strichcodefragmente auf eingerissenen Lochrändern. Sie gleichen auch kleine wechselnde Neigungen von Kopf, Text und Fußzeile aus und berücksichtigen ungleichmäßige Einzugsschatten und randnahen Druck. Die Automatik prüft zusätzlich Überschriften, Belegnummern, Kurznummern und Seitenzähler. Sie liest auch unvollständig erkannte und in getrennten Textspalten stehende Seitenzähler nach. Der Patch enthält außerdem die Tastenabfrage mit sofortiger Modusanzeige, Stapeltrennung, Absendererkennung, den KDE-Fortschritt mit Blattzähler und die zugehörigen Tests. Wenn das nächste GitHub-Release die Änderungen enthält, entferne den Patch aus `source`, `sha256sums` und `prepare()` sowie aus dem AUR-Verzeichnis.

1. Für ein neues GitHub-Release `pkgver` ändern und `pkgrel` auf `1` setzen. Bei einer reinen Änderung am Paket `pkgrel` erhöhen.
2. Den Quellstand, die Anwendbarkeit des Patches und die Prüfsummen im PKGBUILD prüfen. Im Ordner `packaging/aur` mit `makepkg --printsrcinfo > .SRCINFO` die Metadaten erneuern.
3. Beide Testreihen ausführen. Für die spätere Veröffentlichung nur die Paketquellen aus `aur/` verwenden. Binärpakete, Build-Verzeichnisse und echte Belege gehören nicht in das AUR-Repository.

Als Kontakt dient [ENRW auf GitHub](https://github.com/ENRW/scansnap-linux-assistant/issues). Für öffentliche Git-Commits im separaten AUR-Repository sind `ENRW` und `333042220+ENRW@users.noreply.github.com` vorgesehen. Vor einer Einreichung die [AUR-Richtlinien](https://wiki.archlinux.org/index.php/AUR_submission_guidelines) prüfen.
