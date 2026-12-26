"""Lokale Tests ohne echten Scanner und ohne Desktop-Mitteilungen."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import scansnap


class ScanTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("SCANSNAP_RECEIPT_SIDE", None)
        os.environ.pop("SCANSNAP_SKIP_BLANK_A4", None)
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name)

    @patch("scansnap.detect_roll", return_value=None)
    @patch("scansnap.prepare", side_effect=lambda path, *args, **kwargs: path)
    @patch("scansnap.measure")
    def test_select_receipt_side(self, measure, prepare, detect):
        measure.return_value = (Image.new("L", (945, 1200)), (80, 0, 945))
        for side in ("2", "1"):
            os.environ["SCANSNAP_RECEIPT_SIDE"] = side
            self.assertEqual(scansnap.prepare_batch(["1", "2"]), [scansnap.Prepared(side, True)])

    @patch("scansnap.detect_roll", return_value=None)
    @patch("scansnap.prepare", side_effect=lambda path, *args, **kwargs: path)
    @patch("scansnap.measure")
    def test_preserve_both_a4_sides(self, measure, prepare, detect):
        os.environ["SCANSNAP_SKIP_BLANK_A4"] = "no"
        measure.return_value = (Image.new("L", (2480, 3508), 245), (210, 0, 2480))
        self.assertEqual(scansnap.prepare_batch(["1", "2"]),
                         [scansnap.Prepared("1"), scansnap.Prepared("2")])
        self.assertTrue(all(not call.kwargs["back"] for call in prepare.call_args_list))

    def test_config_error_before_scanning(self):
        self.assertEqual(scansnap.scan_preferences(), (2, True))
        for key in ("SCANSNAP_RECEIPT_SIDE", "SCANSNAP_SKIP_BLANK_A4"):
            with patch.dict(os.environ, {key: "?"}), self.assertRaisesRegex(ValueError, key):
                scansnap.scan_preferences()

    def test_receipt_against_light_backing(self):
        # Helle Unterlage und schwarzer Keil durch die Begradigung des iX1400.
        height, width = 3000, 2611
        data = np.full((height, width), 244, dtype=np.uint8)
        data[np.arange(width)[None, :] > 1820 + np.arange(height)[:, None] / 18] = 0
        for mm in (58, 80):
            raw = data.copy()
            edge = round(mm * scansnap.PX_MM)
            raw[::8, :edge] = 180
            raw[1::8, :edge] = 180
            for mirrored in (False, True):
                gray = Image.fromarray(raw[:, ::-1] if mirrored else raw)
                measure, x1, x2 = scansnap.paper_width(gray)
                self.assertAlmostEqual(measure, mm, delta=3)
                self.assertGreaterEqual(x2 - x1, edge)
                self.assertLess(x2 - x1, edge + 7 * scansnap.PX_MM)
                self.assertTrue(x2 == width if mirrored else x1 == 0)

    def test_slanted_rolls(self):
        # Heller Scannerhintergrund, Papierschatten und künstliche Druckzeilen.
        # Der Rand ist absichtlich einseitig breiter, wie beim Testeinzug.
        for mm, slope, turn in ((80, 2.25, 0), (58, -1.75, 180)):
            with self.subTest(width=mm):
                w = round(mm * scansnap.PX_MM)
                h = 3400
                path = self.folder / f"bon-{mm}.ppm"
                lines = " ".join(
                    f"rectangle 32,{y} {w - 36 - (y % 39)},{y + 6}"
                    for y in range(90, h - 80, 77))
                subprocess.run(["magick", "-size", f"{w - 8}x{h}", "xc:#fafafa",
                                "-fill", "#404040", "-draw", lines,
                                "-bordercolor", "#d0d0d0", "-border", "4x4",
                                "-background", "#f4f4f4", "-rotate", str(slope),
                                "+repage", "-gravity", "west", "-splice", "100x0",
                                "-depth", "8", path], check=True)
                gray = Image.open(path).convert("L")
                self.assertAlmostEqual(scansnap.line_angle(gray), slope, delta=0.08)
                with patch("scansnap.rotation", return_value=turn):
                    out = scansnap.prepare(path, (gray, (mm, 0, gray.width)), receipt=True)
                straight = Image.open(out).convert("L")
                self.assertEqual(straight.width, w)
                self.assertLessEqual(abs(scansnap.line_angle(straight)), 0.08)
                ink_y, ink_x = np.nonzero(np.asarray(straight) < 150)
                self.assertGreater(min(ink_x.min(), w - ink_x.max()), 15)
                self.assertGreater(np.ptp(ink_y), h - 275)

    def test_empty_paper_does_not_invent_an_angle(self):
        paper = Image.new("L", (900, 2000), 245)
        self.assertEqual(scansnap.line_angle(paper), 0)
        self.assertEqual(scansnap.receipt_frame(paper, 0, 0), [])

    @patch("scansnap.measure")
    @patch("scansnap.prepare")
    def test_inconsistent_widths_preserve_duplex(self, prepare, measure):
        gray = Image.new("L", (2611, 1500), 245)
        measure.side_effect = [(gray, (80, 0, 965)), (gray, (210, 0, 2611))]
        prepare.side_effect = ["a", "b"]
        self.assertEqual([p.image for p in scansnap.prepare_batch(["front", "back"])], ["a", "b"])

    @patch("scansnap.rotation", return_value=180)
    def test_shifted_duplex_roll(self, rotation):
        # Unterschiedliche Kamerapositionen und Neigungen des echten Fehlers.
        height, width = 3700, 2611
        y, x = np.ogrid[:height, :width]
        paths = []
        for center, tilt in ((1307, -0.71), (590, 2.01)):
            data = np.full((height, width), 244, dtype=np.uint8)
            slope = np.tan(np.radians(tilt))
            offset = abs(x - center + (y - height / 2) * slope)
            data[offset < 472] = 211
            data[offset < 467] = 248
            data[(offset < 408) & ((y - (x - center) * slope) % 70 < 5)] = 94
            if center == 590:
                data[(x > 1680 + y / 22) | (y > height - 90 + x / 35)] = 0
            path = self.folder / f"{center}.pgm"
            Image.fromarray(data).save(path)
            paths.append(path)
        result = scansnap.prepare_batch(paths)
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0].receipt)
        self.assertIn("590", result[0].image.name)
        with Image.open(result[0].image) as jpeg:
            self.assertEqual(jpeg.mode, "L")
            self.assertEqual(jpeg.width, 945)
            self.assertEqual(jpeg.info["dpi"], (300, 300))
            self.assertLessEqual(abs(scansnap.line_angle(jpeg)), 0.08)

    def test_colored_receipt_and_faint_gray(self):
        page = Image.new("RGB", (945, 1200), (245, 245, 245))
        target = self.folder / "result.jpg"
        ImageDraw.Draw(page).line((130, 120, 450, 120), fill="#dddddd", width=12)
        scansnap.save_receipt(page, target, None)
        with Image.open(target) as jpeg:
            self.assertEqual(jpeg.mode, "L")
            self.assertLess(jpeg.getpixel((240, 120)), 228)
        ImageDraw.Draw(page).rectangle((130, 150, 210, 230), fill="red")
        scansnap.save_receipt(page, target, None)
        with Image.open(target) as jpeg:
            self.assertEqual(jpeg.mode, "RGB")

    @patch("scansnap.rotation", return_value=180)
    def test_bent_receipt_changes_direction_in_feeder(self, rotation):
        # Am einen Ende verläuft das Papier annähernd senkrecht, am anderen
        # um vier Grad versetzt. Der Hintergrund ist fast so hell wie das Papier.
        height, width = 4100, 2611
        y, x = np.ogrid[:height, :width]
        center = 1305 + 0.07 * np.maximum(0, y - 2050)
        distance = (x - center).astype(np.float32)
        slope = np.where(y < 2050, 0, 0.07)
        raw = np.full((height, width), 243, dtype=np.uint8)
        raw[abs(distance) <= 473] = 217
        raw[abs(distance) < 467] = 247
        # Unterbrochene Zeilen wie bei Text, durchgehende Balken würden
        # in der Winkelmessung als möglicher Papierrand herausgefiltert.
        marks = (abs(distance) < 395) & ((y + distance * slope) % 70 < 6) & (distance % 80 < 54)
        raw[marks] = 85
        first, second = self.folder / "a.pgm", self.folder / "b.pgm"
        Image.fromarray(raw[:, ::-1]).save(first)
        Image.fromarray(raw).save(second)
        result = scansnap.prepare_batch([first, second])
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0].receipt)
        with Image.open(result[0].image) as jpeg:
            self.assertEqual(jpeg.width, 945)
            for start in (200, 2900):
                section = jpeg.crop((0, start, jpeg.width, start + 850))
                angle = scansnap.line_angle(section, default=None)
                self.assertIsNotNone(angle)
                self.assertAlmostEqual(angle, 0, delta=0.15)

    def test_a4_noise_folds_and_handwriting(self):
        path = self.folder / "blatt.ppm"
        pixels = np.random.default_rng(42).integers(239, 251, (3508, 2480), dtype=np.uint8)
        image = Image.fromarray(pixels).convert("RGB")
        pen = ImageDraw.Draw(image)
        pen.rectangle((0, 0, 2479, 3507), outline="#434343", width=9)
        pen.line((0, 1180, 2480, 1196), fill="#999999", width=4)
        pen.ellipse((227, 326, 236, 335), fill="black")
        image.save(path)
        self.assertFalse(scansnap.a4_content(path, image.convert("L")))
        for color in ("#c8c8c8", "yellow"):
            copy = image.copy()
            ImageDraw.Draw(copy).line([(425, 413), (439, 425), (458, 398)], fill=color, width=3)
            copy.save(path)
            self.assertTrue(scansnap.a4_content(path, copy.convert("L")), color)
        pen.text((285, 313), "Blasser Druck", font=ImageFont.truetype("DejaVuSans.ttf", 35),
                 fill="#d9d9d9")
        image.save(path)
        self.assertTrue(scansnap.a4_content(path, image.convert("L")))

    @patch("scansnap.notify")
    def test_all_blank_a4_no_pdf(self, notify):
        job = self.folder / "leer"
        job.mkdir()
        for i in [1, 2]:
            Image.new("L", (2611, 3650), 245).save(job / f"blatt-{i}.pgm")
        scansnap.finish(job, "Leer", sorted(job.glob("*.pgm")))
        self.assertIn("Keine PDF", notify.call_args.args[0])
        self.assertFalse(list(self.folder.iterdir()))

    def test_titles_continuations_and_bons(self):
        pages = [
            "Kunde\nGemäß Lieferschein A4\nR E C H N U N G Nr. 122",
            "Zwischenstand",
            "Rechnung\nSeite 2 von 3",
            "Rechnung Nr. 122",
            "Rechnung Nr. 123",
            "Lieferschein LS-987\nZu Ihrer Rechnung",
            "Fortsetzung\nLIEFERSCHEIN",
            "Bon", "Bon", "Ohne Zuordnung",
        ]
        docs = scansnap.group_pages(
            (i, scansnap.Title("Bons") if t == "Bon" else scansnap.classify(t))
            for i, t in enumerate(pages))
        self.assertEqual([(d.title.folder, d.pages) for d in docs], [
            ("Rechnungen", [0, 1, 2, 3]), ("Rechnungen", [4]),
            ("Lieferscheine", [5, 6]), ("Bons", [7]), ("Bons", [8]), ("", [9])])
        self.assertEqual(scansnap.classify("Ihre Rechnung liegt bei").folder, "Rechnungen")
        self.assertFalse(scansnap.classify("Abrechnung und Rechnungsanschrift").folder)

    @patch("scansnap.rotation", return_value=180)
    def test_receipt_duplex_ocr_and_collision(self, rotation):
        job = self.folder / "auftrag"
        job.mkdir()
        for i, (size, text, color) in enumerate([
            ("944x1750", "Rückseitentext", "black"),
            ("944x1750", "Testmarkt GmbH\nKassenbon Rechnung\nDatum 04.03.2026", "black"),
            ("2480x3508", "Papierhaus GmbH\nRechnung für Büromaterial\n"
             "Rechnungsnummer: 00452\nRechnungsdatum: 02.03.2026", "black"),
            ("2480x3508", "Rückseite Gutschrift", "#d4d4d4"),
            ("2480x3508", "", "white"),
            ("2480x3508", "Holzhandel GmbH\nLieferschein Nr. 12345\n"
             "Lieferdatum: 05.03.2026", "black"),
        ], start=1):
            subprocess.run(["magick", "-units", "PixelsPerInch", "-density", "300",
                            "-size", size, "xc:white", "-font", "DejaVu-Sans",
                            "-pointsize", "11", "-fill", color, "-annotate", "+80+115",
                            text, "-rotate", "180", "-gravity", "center", "-background",
                            "#141414", "-extent", "2610x" + size.split("x")[1],
                            "-depth", "8", "ppm:" + str(job / f"seite-{i:05d}.pnm")], check=True)
        existing = self.folder / "Bons" / "2026-03-04_Testmarkt_GmbH_Bon.pdf"
        existing.parent.mkdir()
        existing.write_bytes(b"bestehende Datei")
        files = scansnap.publish(job, "Scan_2026-12-26_10-02-00", sorted(job.glob("seite-*.pnm")))
        self.assertEqual(existing.read_bytes(), b"bestehende Datei")
        self.assertEqual([dest.name for dest, _ in files], [
            "2026-03-04_Testmarkt_GmbH_Bon-2.pdf",
            "2026-03-02_Papierhaus_GmbH_Rechnung_00452.pdf",
            "2026-03-05_Holzhandel_GmbH_Lieferschein_12345.pdf"])
        self.assertFalse(job.exists())
        self.assertEqual([(dest.parent.name, n) for dest, n in files],
                         [("Bons", 1), ("Rechnungen", 2), ("Lieferscheine", 1)])
        self.assertEqual(rotation.call_count, 4)
        text = [part for dest, _ in files for part in
                subprocess.check_output(["pdftotext", dest, "-"], text=True).split("\f") if part.strip()]
        self.assertNotIn("Rückseitentext", "".join(text))
        for page, word in enumerate(("Kassenbon", "Büromaterial", "Gutschrift", "Lieferschein")):
            self.assertIn(word, text[page])

    @patch("scansnap.notify")
    @patch("scansnap.subprocess.run")
    def test_no_paper(self, run, notify):
        run.return_value = subprocess.CompletedProcess("scanimage", 7)
        worker = Mock()
        scansnap.capture("test:0", self.folder, worker)
        worker.submit.assert_not_called()
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertIn("Kein Papier", notify.call_args.args[0])

    @patch("scansnap.notify")
    @patch("scansnap.subprocess.run")
    def test_paper_jam_keeps_pages(self, run, notify):
        def jammed(cmd, cwd, **kwargs):
            (cwd / "seite-00001.pnm").write_bytes(b"erste Seite")
            return subprocess.CompletedProcess(cmd, 6)
        run.side_effect = jammed
        worker = Mock()
        with self.assertLogs(level="ERROR"):
            scansnap.capture("test:0", self.folder, worker)
        worker.submit.assert_not_called()
        self.assertTrue(notify.call_args.args[1])
        self.assertEqual(next(self.folder.rglob("*.pnm")).read_bytes(), b"erste Seite")
        self.assertFalse(list(self.folder.glob("*.pdf")))

    @patch("scansnap.notify")
    def test_ocr_failure_keeps_pages(self, notify):
        job = self.folder / "auftrag"
        job.mkdir()
        page = job / "seite-00001.pnm"
        page.write_bytes(b"erste Seite")
        with patch("scansnap.prepare_batch", return_value=[scansnap.Prepared(page)]), \
                patch("scansnap.subprocess.run", side_effect=OSError), self.assertLogs(level="ERROR"):
            scansnap.finish(job, "Test", [page])
        self.assertTrue(notify.call_args.args[1])
        self.assertTrue(page.exists())
        self.assertFalse(list(self.folder.glob("*.pdf")))


if __name__ == "__main__":
    unittest.main()
