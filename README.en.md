# ScanSnap Linux Assistant

[Deutsche Anleitung](README.md) · [MIT license](LICENSE) · [Report an issue](https://github.com/ENRW/scansnap-linux-assistant/issues)

**The blue button on a ScanSnap iX1400 supports three scan modes on Linux.** Press once to save one A4 image PDF without blank sides. Press twice for automatic sorting with local German and English OCR. Press three times for one A4 PDF with both sides of every sheet. Notifications, folder names and rules for identifying invoices and delivery notes are in German.

The hardware setup was tested with a **USB iX1400 on CachyOS, KDE Plasma 6 and SANE 1.4**. This independent community project uses the existing SANE `fujitsu` backend. USB detection and button handling are specific to the iX1400. Other models and desktop environments are untested.

## Install on CachyOS or Arch Linux

Use a graphical session with a systemd user manager and the native Skanpage package providing `/usr/bin/skanpage`. Install the dependencies on an up-to-date system.

```bash
sudo pacman -S --needed git gcc sane skanpage kconfig python python-numpy python-pillow python-dbus \
  imagemagick tesseract tesseract-data-deu tesseract-data-eng tesseract-data-osd \
  qpdf libnotify procps-ng xdg-user-dirs
```

Connect the scanner over USB, open the lid and close Skanpage. Run the following as your regular user **without sudo**. If you downloaded a ZIP archive, open a terminal in the extracted directory and start at `bash einrichten.sh --check`.

```bash
git clone https://github.com/ENRW/scansnap-linux-assistant.git
cd scansnap-linux-assistant
bash einrichten.sh --check
scanimage -L
bash einrichten.sh
```

- The check verifies the tools and OCR languages and builds the button helper without accessing the scanner.
- Look for `fujitsu:ScanSnap iX1400:…` in the output of `scanimage -L`. If multiple iX1400 devices are present, pass the full device name in quotes to `bash einrichten.sh`. This name contains the serial number.
- The installer checks the sensors and scan options without feeding paper. It installs files under `~/.local/lib/scansnap/` and enables the `scansnap.service` user unit. It refuses to overwrite an existing installation.
- Optionally replace the last command with `bash einrichten.sh --configure-skanpage` to also set the device, A4 duplex profile, OCR and output directory in Skanpage. These optional preferences survive uninstallation.

## Blue button controls

| Action | Result |
|---|---|
| Press once | Simple mode saves all sides with visible content in one A4 PDF and skips blank sides. |
| Press twice | Automatic mode splits and names documents and creates searchable PDFs in the appropriate folders. |
| Press three times | A4 duplex keeps every front and back, including blank sides. |

Both image modes save one PDF directly to `Scans/Scan_YYYY-MM-DD_HH-MM-SS.pdf` without sorting documents.

**Simple mode** keeps nonblank fronts and backs in feeder order, including both sides of narrow documents. It straightens and crops images to A4, adds white margins for smaller sheets and skips detected blank sides. Use automatic mode for long receipts. There is no document classification, automatic splitting or searchable text layer. An all-blank stack produces a notification and no PDF.

For **A4 duplex**, feed A4 sheets top edge first. Orientation follows the feed direction. The assistant uses the paper edge to crop each side to 210 × 297 mm at 300 dpi. Ten sheets yield 20 pages. OCR, paper format detection and blank filtering are disabled.

All three modes measure the angle of printed lines in the header, body and footer of each A4 sheet. They compensate for small, gradual changes in tilt across the sheet. When needed, the assistant scales the image down slightly to keep marks near the margins visible.

In **simple and automatic modes**, the assistant checks three narrower regions. When several wide lines confirm small, uneven changes in tilt, it balances the header, body and footer to reduce the largest remaining angle. A single slanted line cannot trigger this adjustment. For gradual changes, it can correct a confirmed difference of up to one degree.

When the feeder shadow varies in width, the assistant also checks its inner edge. If a side of the A4 frame would cut through print, the assistant can move the frame slightly when the opposite margin has enough free space.

Release the button fully between presses. With paper loaded, a gap of about **0.7 seconds** worked well. The tested iX1400 sometimes reported just one pulse for two very fast presses. Holding the button also produced only one pulse.

The first detected press immediately shows “1× Einfacher Scan” in a short desktop notification. Further presses update the notification to “2× Automatik” and then “3× A4-Duplex”. If it still shows “1×” and feeding has yet to start, press again for automatic mode. After each of the first two pulses the assistant waits up to 1.3 seconds. The third pulse starts feeding immediately. No confirmation is required.

## First scan

1. Use a disposable receipt with distinct markings on each side. Feed the top edge first and adjust the paper guides.
2. Press the blue button twice and check for “2× Automatik”. KDE shows the paper feed, followed by progress for image processing, OCR and PDF verification. Wait for the final notification.
3. Open `Scans` in your Documents directory. Check the printed side and both ends of the receipt. If you see the wrong side, set `SCANSNAP_RECEIPT_SIDE=1` and restart the service.

**Check the output before filing or discarding originals.** Faint notes near the edges can be missed. Narrow two-sided sheets can be mistaken for receipts. Use Skanpage for these, photos and custom settings. The button service pauses while Skanpage is open.

## Automatic mode

| Document | Example path under `Scans` |
|---|---|
| Receipt | `Bons/2026-03-04_Testmarkt_GmbH_Bon.pdf` |
| Invoice | `Rechnungen/2026-03-02_Papierhaus_GmbH_Rechnung_RE-00452.pdf` |
| Delivery note | `Lieferscheine/2026-03-05_Holzhandel_GmbH_Lieferschein_LS-12345.pdf` |
| Other | `2026-03-07_Feldmann_AG_Dokument.pdf` |

- **Receipts** are scanned in duplex. The software compares both measured widths and saves one side per detected receipt in its own PDF. It handles common 58 and 80 mm rolls and can also detect other narrow sheets around 45–105 mm. It corrects changing skew along long receipts in sections.
- **A4 pages** are cropped to 210 × 297 mm using the paper edges in the overscan area. Simple and automatic modes check both sides for handwriting and print. Blank detection accounts for punch holes, long creases, folded corners and small tears. On a punched edge, it can also recognize a barcode fragment on a folded flap by its converging shadows and bright reflection. It checks for faint strokes near the fold. These checks leave the image intact on saved pages. Flatten damaged edges before feeding the sheets. An all-blank batch results in a notification and no PDF. Almost white backs of other formats may be omitted.
- **Batches** split at each receipt, a changed reference number or a first page such as “Seite 1 von 3”. A new German invoice or delivery note heading can also start a document. Repeated numbers and page counters help keep continuations together. Scan unrelated documents without clear identifiers separately.
- **Headings and page numbers** get a targeted second check on A4 in automatic mode. The assistant joins split words in “Rechnung” and “Lieferschein” and uses the position of a page number to associate it with its label. If OCR reads “1/1” as “1” or places the number in a separate text column, the assistant checks for a printed slash and reads the digits on either side again. Recovering a missing field after “Seite:” or changing a plausible page number with low OCR confidence requires two matching follow-up readings. A standalone printed page number stays as printed. Confirmed corrections improve document separation and searchable PDF text while preserving the visible image.
- **Document numbers** are checked against the field label in the A4 header. If OCR drops a slash in a numeric reference or reads it as “1” or “7”, automatic mode restores it only when the slash is visible in the image and a second reading of the field confirms the number. If the first reading ends at the slash, two further readings must agree on the visible trailing digits. The searchable PDF text preserves the slash and leading zeros.
- **Short references** next to a heading can lose a slash or split into separate words during OCR. The assistant corrects them only when the printed image, a second reading of the short reference and the end of the full document number agree.
- **File names** use sender labels, letterhead and company details in the footer while excluding recognized recipient addresses. A date next to the matching document number takes priority over a print timestamp. Missing or ambiguous details fall back to the scan date, `Unbekannt` (unknown) or `ohne-Nr` (no number). Slashes in numbers become hyphens. Existing files are kept and name collisions get suffixes like `-2` and `-3`.
- **Images** use 300 dpi JPEG compression. Neutral receipts are saved in grayscale. The scan profile covers lengths up to one metre. When orientation is unclear the software rotates the image by 180°.

KDE shows the selected mode and current task throughout each job, for example “A4-Duplex · Einzug · Blatt 7”. The counter advances when the first image data arrives for each sheet. Both sides count as one sheet. The total becomes available when feeding finishes. A new batch may wait while the previous batch is processed. Each has its own progress display. Cropping shows the sheet count and automatic OCR shows the page count. PDF verification and saving finish the job. If `python-dbus` or KDE job tracking is unavailable, the service continues with desktop notifications.

## Configure and troubleshoot

Edit `~/.config/scansnap.conf` and restart the user service between jobs.

| Setting | Meaning |
|---|---|
| `SCANSNAP_RECEIPT_SIDE=2` | Receipt side in automatic mode. Choose `1` for the other side. |
| `SCANSNAP_SKIP_BLANK_A4=yes` | Use `no` to retain both A4 sides in automatic mode even when marks are faint. Blank detection is always enabled in simple mode. |
| `SCANSNAP_FOLDER` | Quoted absolute path on a local filesystem supporting hard links. |
| `SCANSNAP_DEVICE` | Full quoted SANE device name. |

```bash
systemctl --user status scansnap.service
journalctl --user -u scansnap.service -n 40
systemctl --user restart scansnap.service
```

After a paper jam or processing error, check the reported hidden job directory for intermediate files. Use **Ctrl+H** in Dolphin. Raw images are removed after successful processing, including for all-blank batches. Desktop notifications can show the issuer and reference number. If you sync the output directory, temporary files may be synced as well.

## Uninstall

Wait for all jobs to finish. Run `bash einrichten.sh --uninstall` from the source directory to remove the service, programs and configuration. It leaves scanned documents and system packages in place. To pause the service, run `systemctl --user disable --now scansnap.service`. To resume, run `systemctl --user enable --now scansnap.service`.

## Tests and contributions

Tests use synthetic documents and a temporary home directory. No scanner is needed.

```bash
sudo pacman -S --needed poppler ttf-dejavu
python3 -B -m unittest -v
```

For bug reports, include the distribution, desktop, scanner model, SANE version and steps to reproduce. Remove serial numbers, personal paths and document details from logs. Please use synthetic examples to demonstrate issues.

Source code is available under the [MIT license](LICENSE). External packages are installed separately and retain their own licenses.
