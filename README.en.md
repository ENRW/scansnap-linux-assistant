# ScanSnap Linux Assistant

[Deutsche Anleitung](README.md) · [MIT license](LICENSE) · [Report an issue](https://github.com/ENRW/scansnap-linux-assistant/issues)

**Press the blue button on a ScanSnap iX1400 to create searchable PDFs on Linux.** The assistant straightens receipts, skips blank A4 pages and names documents using the date, issuer and document number. Tesseract reads German and English locally. Notifications, folder names and rules for identifying invoices and delivery notes are in German.

The hardware setup was tested with a **USB iX1400 on CachyOS, KDE Plasma 6 and SANE 1.4**. This independent community project uses the existing SANE `fujitsu` backend. USB detection and button handling are specific to the iX1400. Other models and desktop environments are untested.

## Install on CachyOS or Arch Linux

Use a graphical session with a systemd user manager and the native Skanpage package providing `/usr/bin/skanpage`. Install the dependencies on an up-to-date system.

```bash
sudo pacman -S --needed git gcc sane skanpage kconfig python python-numpy python-pillow \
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

## First scan

1. Use a disposable receipt with distinct markings on each side. Feed the top edge first and adjust the paper guides.
2. Press the blue button once. Wait for the final KDE notification after OCR finishes.
3. Open `Scans` in your Documents directory. Check the printed side and both ends of the receipt. If you see the wrong side, set `SCANSNAP_RECEIPT_SIDE=1` and restart the service.

**Check the output before filing or discarding originals.** Faint notes near the edges can be missed. Narrow two-sided sheets can be mistaken for receipts. Use Skanpage for these, photos and custom settings. The button service pauses while Skanpage is open.

## Files and batches

| Document | Example path under `Scans` |
|---|---|
| Receipt | `Bons/2026-03-04_Testmarkt_GmbH_Bon.pdf` |
| Invoice | `Rechnungen/2026-03-02_Papierhaus_GmbH_Rechnung_RE-00452.pdf` |
| Delivery note | `Lieferscheine/2026-03-05_Holzhandel_GmbH_Lieferschein_LS-12345.pdf` |
| Other | `2026-03-07_Feldmann_AG_Dokument.pdf` |

- **Receipts** are scanned in duplex. The software compares both measured widths and saves one side per detected receipt in its own PDF. It handles common 58 and 80 mm rolls and can also detect other narrow sheets around 45–105 mm. It corrects changing skew along long receipts in sections.
- **A4 pages** are checked individually for visible marks, including handwriting. An all-blank batch results in a notification and no PDF. Almost white backs of other formats may be omitted.
- **Batches** split at each new German invoice or delivery note heading and at every receipt. Repeated reference numbers and page markers help keep continuations together. Without a heading, body text may determine the folder. Scan unrelated documents without clear headings separately.
- **File names** fall back to the scan date, `Unbekannt` (unknown) or `ohne-Nr` (no number). Slashes in numbers become hyphens. Existing files are kept and name collisions get suffixes like `-2` and `-3`.
- **Images** use 300 dpi JPEG compression. Neutral receipts are saved in grayscale. The scan profile covers lengths up to one metre. When orientation is unclear the software rotates the image by 180°.

## Configure and troubleshoot

Edit `~/.config/scansnap.conf` and restart the user service between jobs.

| Setting | Meaning |
|---|---|
| `SCANSNAP_RECEIPT_SIDE=2` | Keep the second image of a duplex pair. Choose `1` for the other side. |
| `SCANSNAP_SKIP_BLANK_A4=yes` | Use `no` to retain both A4 sides even when marks are faint. |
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
