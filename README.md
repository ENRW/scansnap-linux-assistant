# ScanSnap Linux Assistant

[English guide](README.en.md) · [MIT-Lizenz](LICENSE) · [Fehler melden](https://github.com/ENRW/scansnap-linux-assistant/issues)

**Die blaue Taste des ScanSnap iX1400 unterstützt drei Scanarten unter Linux.** Ein Druck speichert eine A4-PDF ohne leere Seiten. Zwei Tastendrücke starten die Belegautomatik mit lokaler Texterkennung für Deutsch und Englisch. Drei Tastendrücke speichern sämtliche Vorder- und Rückseiten in einer A4-PDF. Die Ablageregeln und Meldungen sind auf Deutsch.

Getestet mit **iX1400 über USB, CachyOS, KDE Plasma 6 und SANE 1.4**. Das unabhängige Community-Projekt verwendet den vorhandenen SANE-Treiber `fujitsu`. Die USB-Erkennung und die Sensorabfrage sind auf den iX1400 abgestimmt. Andere Modelle und Desktop-Umgebungen sind bisher ungetestet.

## Installation unter CachyOS und Arch Linux

Du brauchst eine grafische Benutzersitzung mit systemd und das native Skanpage-Paket mit `/usr/bin/skanpage`. Installiere die Pakete auf einem aktuellen System.

```bash
sudo pacman -S --needed git gcc sane skanpage kconfig python python-numpy python-pillow python-dbus \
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

## Die blaue Taste

| Tastendruck | Ergebnis |
|---|---|
| Einmal kurz | **Einfacher Scan** speichert alle bedruckten oder beschriebenen Seiten in einer A4-PDF und überspringt leere Seiten. |
| Zweimal kurz | **Automatik** trennt Belege, erstellt durchsuchbare PDFs und vergibt Namen und Zielordner. |
| Dreimal kurz | **A4-Duplex** speichert jede Vorder- und Rückseite, auch leere Seiten, in einer A4-PDF. |

Beide Bildmodi speichern direkt unter `Scans/Scan_JJJJ-MM-TT_HH-MM-SS.pdf`. Sie führen keine Belegsortierung durch.

Beim **einfachen Scan** bleiben bedruckte Vorder- und Rückseiten in Einzugsreihenfolge zusammen, auch bei schmalen Belegen. Der Assistent richtet die Bilder aus, schneidet sie auf DIN A4 zu und lässt als leer erkannte Seiten aus. Kleinere Vorlagen erhalten einen weißen Rand. Für lange Bons empfiehlt sich die Automatik per Doppeldruck. Er liest keine Belegdaten für die Ablage aus. Die Bild-PDF hat keine durchsuchbare Textschicht. Enthält der Stapel nur leere Seiten, erscheint eine Meldung und es entsteht keine Datei.

Für **A4-Duplex** A4-Blätter mit der Oberkante zuerst einlegen. Die Ausrichtung folgt der Einlegerichtung. Der Assistent nutzt die Papierkante für den Zuschnitt auf 210 × 297 mm bei 300 dpi. Jede Seite bleibt erhalten. Bei zehn Blättern umfasst die PDF immer 20 Seiten. Es gibt keine Texterkennung, automatische Formatauswahl oder Prüfung auf leere Seiten.

In allen drei Modi misst der Assistent die Neigung der Druckzeilen im Kopf, in der Mitte und am Fuß eines A4-Blatts. Kleine, gleichmäßige Änderungen über die Blatthöhe gleicht er stufenlos aus. Bei Bedarf verkleinert er das Bild etwas, damit Einträge am Rand sichtbar bleiben.

Im **einfachen Scan und in der Automatik** misst der Assistent in drei schmaleren Bereichen nach. Bestätigen sich kleine, wechselnde Neigungen an mehreren breiten Druckzeilen, gleicht er Kopf, Text und Fußzeile so aus, dass die größte verbleibende Neigung sinkt. Eine einzelne schräge Linie reicht dafür nicht aus. Bei stetigem Verzug kann er einen bestätigten Unterschied bis zu einem Grad ausgleichen.

Bei einem ungleichmäßigen Einzugsschatten prüft der Assistent zusätzlich dessen innere Kante. Würde der seitliche Zuschnitt durch Druck verlaufen, kann er den A4-Ausschnitt etwas verschieben, sofern auf der Gegenseite genug Platz ist.

Die Taste zwischen den Drücken vollständig loslassen. Mit eingelegtem Papier hat sich ein Abstand von etwa **0,7 Sekunden** bewährt. Bei sehr schnellem Doppeldruck kann der iX1400 nur einen Impuls liefern. Gedrückthalten meldete der getestete Scanner ebenfalls nur als einen Impuls.

Direkt nach dem ersten erkannten Druck erscheint eine kurze Desktopmeldung mit „1× Einfacher Scan“. Ein weiterer erkannter Druck aktualisiert sie auf „2× Automatik“, ein dritter auf „3× A4-Duplex“. Solange die Meldung noch „1×“ zeigt und der Einzug noch nicht begonnen hat, kannst du für die Automatik erneut drücken. Nach dem ersten und zweiten Impuls wartet der Assistent jeweils bis zu 1,3 Sekunden. Nach dem dritten Impuls beginnt der Einzug sofort. Es gibt keine Bestätigungsabfrage.

## Der erste Scan

1. Nimm einen unkritischen Testbon und markiere bei Bedarf beide Seiten unterschiedlich. Lege ihn gerade mit der Oberkante zuerst ein und schiebe die Seitenführungen ans Papier.
2. Drücke die blaue Taste zweimal und achte auf „2× Automatik“. KDE zeigt zuerst den Einzug und dann pro Auftrag einen Fortschrittsbalken für Bildverarbeitung, Texterkennung und PDF-Prüfung. Warte auf die Abschlussmeldung.
3. Öffne den Ordner `Scans` in deinem Dokumentenverzeichnis. Prüfe, ob die PDF die bedruckte Seite und beide Enden des Bons zeigt. Falls die Rückseite erscheint, stelle `SCANSNAP_RECEIPT_SIDE=1` ein und starte den Dienst neu.

**Prüfe die Ergebnisse, bevor du Originale ablegst oder entsorgst.** Die Automatik kann schwache Randnotizen übersehen, schmale zweiseitige Dokumente als Bon einordnen oder Überschriften falsch lesen. Für solche Vorlagen, Fotos und manuelle Einstellungen öffne Skanpage. Solange es geöffnet ist, pausiert die Tastenautomatik.

## Was speichert die Automatik?

| Vorlage | Beispiel im Ordner `Scans` |
|---|---|
| Bon | `Bons/2026-03-04_Testmarkt_GmbH_Bon.pdf` |
| Rechnung | `Rechnungen/2026-03-02_Papierhaus_GmbH_Rechnung_RE-00452.pdf` |
| Lieferschein | `Lieferscheine/2026-03-05_Holzhandel_GmbH_Lieferschein_LS-12345.pdf` |
| Anderes Dokument | `2026-03-07_Feldmann_AG_Dokument.pdf` |

- **Bons** werden beidseitig eingezogen. Die Software vergleicht beide Papierbreiten und speichert bei erkanntem Bon genau eine Seite pro PDF. Sie erkennt typische Rollen mit 58 und 80 mm Breite sowie weitere schmale Belege von etwa 45 bis 105 mm. Bei wechselnder Schräglage richtet sie lange Bons abschnittsweise aus.
- **A4** wird anhand der Papierkanten auf 210 × 297 mm zugeschnitten. Die Automatik und der einfache Scan prüfen beide Seiten einzeln auf Schrift und Zeichnungen. Die Leerblattprüfung berücksichtigt Lochungen, lange Knickspuren, umgeklappte Ecken und kleine Risse. Am gelochten Rand kann sie auch ein umgeschlagenes Stück eines Strichcodes anhand der zulaufenden Schatten und der hellen Falte erkennen. Sie prüft dabei auf blasse Striche neben der Falte. Das gespeicherte Bild bleibt an diesen Stellen unverändert. Beschädigte Ränder vor dem Einlegen möglichst glattstreichen. Bei vollständig leeren Stapeln gibt es eine Meldung und keine PDF. Bei anderen Formaten können nahezu weiße Rückseiten entfallen.
- **Stapel** werden bei einem Bon, einer neuen Belegnummer oder einer ersten Seite wie „Seite 1 von 3“ getrennt. Eine neue Überschrift kann ebenfalls ein Dokument beginnen. Wiederholte Nummern und Seitenzähler halten Folgeseiten zusammen. Unabhängige Dokumente ohne klare Merkmale besser getrennt scannen.
- **Überschriften und Seitenzahlen** prüft die Automatik auf A4 bei Bedarf erneut. Sie verbindet getrennte Wortteile von „Rechnung“ und „Lieferschein“ und ordnet Seitenzähler anhand ihrer Position der passenden Beschriftung zu. Erkennt die Texterkennung bei „1/1“ nur eine „1“ oder steht der Zähler in einer anderen Textspalte, prüft sie den gedruckten Schrägstrich und liest beide Zahlen neu. Bei einem vollständig übersehenen Feld hinter „Seite:“ oder einer unsicher gelesenen, plausiblen Seitenzahl müssen zwei Nachprüfungen übereinstimmen. Eine einzeln gedruckte Seitenzahl bleibt erhalten. Bestätigte Korrekturen fließen in die Stapeltrennung und den durchsuchbaren PDF-Text ein. Das sichtbare Bild bleibt dabei unverändert.
- **Belegnummern** prüft die Automatik anhand ihrer Beschriftung im A4-Briefkopf. Bei Ziffernfolgen ergänzt sie einen fehlenden oder als „1“ oder „7“ gelesenen Schrägstrich nur, wenn der Strich im Bild erkennbar ist und eine zweite Lesung des Felds die Nummer bestätigt. Endet die erste Lesung am Schrägstrich, müssen zwei weitere Lesungen die sichtbaren Endziffern bestätigen. Führende Nullen bleiben erhalten. Im PDF kannst du nach der Nummer mit Schrägstrich suchen.
- **Kurznummern** neben einer Überschrift können bei der Texterkennung in mehrere Teile zerfallen oder einen Schrägstrich verlieren. Die Automatik korrigiert sie nur, wenn das Druckbild, eine zweite Lesung der Kurznummer und das Ende der vollständigen Belegnummer übereinstimmen.
- **Dateinamen** verwenden den erkannten Absender. Die Software wertet Absenderfelder, Briefkopf und Firmenangaben in der Fußzeile aus und überspringt erkannte Empfängeranschriften. Ein Datum direkt bei der passenden Belegnummer hat Vorrang vor einem Druckzeitpunkt. Wenn Angaben fehlen oder widersprüchlich sind, verwendet sie das Scandatum, `Unbekannt` oder `ohne-Nr`. Schrägstriche in Nummern werden zu Bindestrichen. Bei gleichen Namen folgen `-2`, `-3` und so weiter. Vorhandene PDFs bleiben erhalten.
- **Bildqualität** wird mit 300 dpi und JPEG-Komprimierung auf eine kompakte PDF abgestimmt. Farbneutrale Bons werden in Graustufen gespeichert. Das Profil erfasst bis zu einen Meter Papierlänge. Bei zu wenig Text für die Orientierung dreht die Software das Bild um 180°.

## Einstellungen und Betrieb

KDE zeigt den aktiven Modus und den aktuellen Arbeitsschritt an, etwa „A4-Duplex · Einzug · Blatt 7“. Der Zähler steigt, sobald die ersten Bilddaten eines neuen Blatts eintreffen. Vorder- und Rückseite zählen zusammen als ein Blatt. Die Gesamtzahl steht nach dem Einzug fest. Ein weiterer Stapel kann auf die Verarbeitung warten, während der vorherige noch bearbeitet wird. Jeder Auftrag behält seine eigene Anzeige. Beim Zuschnitt zählt der Assistent Blätter, bei der automatischen Texterkennung Seiten. Die PDF-Prüfung und das Speichern schließen den Auftrag ab. Falls `python-dbus` oder die KDE-Auftragsanzeige fehlt, arbeitet der Dienst mit den üblichen Desktopmeldungen weiter.

Bearbeite `~/.config/scansnap.conf` und starte den Dienst zwischen zwei Aufträgen neu.

| Einstellung | Bedeutung |
|---|---|
| `SCANSNAP_RECEIPT_SIDE=2` | Bonseite in der Automatik. Für die andere Einlegerichtung `1` wählen. |
| `SCANSNAP_SKIP_BLANK_A4=yes` | Mit `no` in der Automatik beide A4-Seiten erhalten, auch bei sehr blasser Schrift. Beim einfachen Scan ist die Leerprüfung immer aktiv. |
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
