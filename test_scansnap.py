"""Lokale Tests ohne echten Scanner und ohne Desktop-Mitteilungen."""
import os
import re
import subprocess
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from threading import Event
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

    @patch("scansnap.subprocess.check_output")
    @patch("scansnap.subprocess.Popen")
    def test_button_preview_replaces_the_current_notification(self, popen, notify):
        helper = popen.return_value.__enter__.return_value
        helper.stdout = ["1\n", "2\n", "3\n"]
        helper.wait.return_value = 13
        notify.return_value = "75\n"
        self.assertEqual(scansnap.wait_for_button("test:0"), 13)
        commands = [call.args[0] for call in notify.call_args_list]
        self.assertEqual([cmd[-2] for cmd in commands], [
            "ScanSnap · 1× Einfacher Scan", "ScanSnap · 2× Automatik", "ScanSnap · 3× A4-Duplex"])
        self.assertIn("A4-PDF ohne leere Seiten", commands[0][-1])
        self.assertIn("Belege trennen", commands[1][-1])
        self.assertNotIn("--replace-id=75", commands[0])
        for cmd in commands[1:]:
            self.assertIn("--replace-id=75", cmd)
        helper.stdout = ["1\n"]
        helper.wait.return_value = 10
        self.assertEqual(scansnap.wait_for_button("test:0"), 10)
        self.assertNotIn("--replace-id=75", notify.call_args.args[0])

    @patch("scansnap.subprocess.check_output")
    @patch("scansnap.subprocess.Popen")
    def test_missing_preview_cannot_change_double_press(self, popen, notify):
        helper = popen.return_value.__enter__.return_value
        helper.stdout = ["1\n", "ignored\n", "2\n"]
        helper.wait.return_value = 12
        notify.side_effect = [subprocess.TimeoutExpired("notify-send", 0.5), FileNotFoundError()]
        self.assertIs(scansnap.BUTTON_MODES[scansnap.wait_for_button("test:0")], scansnap.Mode.AUTO)
        self.assertEqual(notify.call_count, 2)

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

    def test_punched_paper_preserves_handwriting(self):
        blank = Image.new("L", (1216, 1730))
        draw = ImageDraw.Draw(blank)
        for y in (628, 1100):
            draw.ellipse((35, y - 17, 69, y + 17), outline=1, width=3)
        for flip in (False, True):
            ink = np.array(blank, dtype=bool)
            if flip:
                ink = ink[:, ::-1]
            self.assertTrue(scansnap.has_strokes(ink))
            scansnap.ignore_punches(ink)
            self.assertFalse(scansnap.has_strokes(ink))
            ink[300:310, 50:60] = True
            scansnap.ignore_punches(ink)
            self.assertTrue(scansnap.has_strokes(ink))

    def test_punched_edge_tear_and_light_handwriting(self):
        blank = Image.new("L", (1216, 1730), 245)
        draw = ImageDraw.Draw(blank)
        for y in (628, 1100):
            draw.ellipse((35, y - 17, 69, y + 17), outline=110, width=3)
        for points, color, width, keep in (
                ([(18, 784), (51, 806)], 185, 2, False),
                ([(18, 784), (51, 806)], 80, 2, True),
                ([(14, 784), (28, 801), (51, 773)], 180, 2, True)):
            page = blank.copy()
            ImageDraw.Draw(page).line(points, fill=color, width=width)
            for direction in (1, -1):
                pixels = np.asarray(page)[:, ::direction]
                ink = pixels < 200
                scansnap.ignore_punches(ink, pixels)
                self.assertEqual(scansnap.has_strokes(ink), keep, (points, color, direction))

    def test_irregular_fold_preserves_a_mark_on_the_crease(self):
        blank = Image.new("L", (1216, 1730), 245)
        draw = ImageDraw.Draw(blank)
        # Ein langer unterbrochener Schatten mit einer kurzen, welligen Stelle.
        for x in range(10, 1190, 7):
            y = 1100 + x // 80 + (x // 7) % 3
            draw.line((x, y, x + 3, y), fill=212)
        for x in range(580, 616, 6):
            draw.line((x, 1106, x + 3, 1112, x + 6, 1106), fill=202, width=2)
        for vertical in (False, True):
            for mark in ("none", "pencil", "text", "dark"):
                page = blank.copy()
                pen = ImageDraw.Draw(page)
                if mark == "pencil":
                    pen.line((575, 1103, 584, 1113, 601, 1095), fill=205, width=2)
                elif mark == "text":
                    pen.text((515, 1090), "OK", fill=200, font=ImageFont.truetype("DejaVuSans.ttf", 20))
                elif mark == "dark":
                    pen.rectangle((586, 1105, 600, 1111), fill=25)
                pixels = np.asarray(page)
                if vertical:
                    pixels = pixels.T
                ink = pixels < 230
                self.assertTrue(scansnap.has_strokes(ink))
                scansnap.ignore_folds(ink, pixels, ink.copy())
                self.assertEqual(scansnap.has_strokes(ink), mark != "none", (vertical, mark))

    def test_short_pencil_strokes_are_not_a_fold(self):
        page = Image.new("L", (1216, 1730), 245)
        pen = ImageDraw.Draw(page)
        for x in range(555, 805, 5):
            pen.line((x, 808, x + 2, 815, x + 5, 808), fill=209, width=2)
        pixels = np.asarray(page)
        ink = pixels < 230
        scansnap.ignore_folds(ink, pixels, ink.copy())
        self.assertTrue(scansnap.has_strokes(ink))

    def test_faint_crossing_strokes_but_not_double_shadow(self):
        pixels = np.full((300, 480), 244, dtype=np.uint8)
        pixels[150, 8:-8] = 212
        ink = pixels < 230
        for mark in ("parallel", "letter"):
            main, faint = ink.copy(), ink.copy()
            faint[141, 200:228] = True
            if mark == "letter":
                faint[140:158, 204:206] = True
                faint[140:158, 222:224] = True
            self.assertFalse(scansnap.has_strokes(main))
            scansnap.ignore_folds(main, pixels, faint)
            self.assertEqual(scansnap.has_strokes(main), mark == "letter")

    def test_folded_tear_needs_punches_bright_flap_and_taper(self):
        for mode in ("tear", "no holes", "no highlight", "dark ink", "check mark", "no taper", "faint"):
            sheet = Image.new("L", (1216, 1730), 245)
            pen = ImageDraw.Draw(sheet)
            if mode != "no holes":
                for y in (628, 1100):
                    pen.ellipse((35, y - 17, 69, y + 17), outline=110, width=3)
            if mode != "no highlight":
                pen.rectangle((0, 790, 10, 799), fill=255)
            pen.line((0, 780, 10, 770, 15, 776), fill=182, width=2)
            pen.line((0, 823, 52, 795), fill=165, width=4)
            if mode == "dark ink":
                pen.rectangle((8, 808, 21, 817), fill=55)
            elif mode == "check mark":
                pen.line((34, 840, 44, 850, 59, 831), fill=190, width=3)
            elif mode == "no taper":
                pen.line((12, 775, 55, 775), fill=165, width=3)
            elif mode == "faint":
                pen.line((33, 814, 39, 822, 48, 810), fill=221, width=2)
            for horizontal, vertical in ((1, 1), (-1, 1), (-1, -1), (1, -1)):
                pixels = np.asarray(sheet)[::vertical, ::horizontal]
                ink = pixels < 200
                self.assertTrue(scansnap.has_strokes(ink))
                scansnap.ignore_punches(ink, pixels, pixels < 230)
                self.assertEqual(scansnap.has_strokes(ink), mode != "tear", (mode, horizontal, vertical))

    def test_folded_corner_needs_two_edges_and_reflection_without_notes(self):
        for case in ("corner", "no reflection", "one edge", "ink", "pencil"):
            sheet = Image.new("L", (160, 180), 245)
            pen = ImageDraw.Draw(sheet)
            if case != "no reflection":
                pen.polygon([(0, 15), (15, 0), (26, 0), (0, 26)], fill=255)
            end = 7 if case == "one edge" else 0
            pen.line([(end, 41), (11, 46), (30, 5), (42, 0)], fill=190, width=2)
            if case == "ink":
                pen.line([(16, 21), (23, 24), (35, 13)], fill=40, width=3)
            if case == "pencil":
                pen.line([(32, 32), (41, 41), (57, 22)], fill=219, width=2)
            for dx, dy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
                pixels = np.asarray(sheet)[::dy, ::dx]
                ink = pixels < 210
                self.assertTrue(scansnap.has_strokes(ink))
                scansnap.ignore_folded_corners(ink, pixels, pixels < 230)
                self.assertEqual(scansnap.has_strokes(ink), case != "corner", (case, dx, dy))

    def test_barcode_on_a_torn_flap_is_not_a_printed_back(self):
        for case in ("flap", "no holes", "no reflection", "no tip", "solid", "mark", "pencil"):
            sheet = Image.new("L", (1216, 1730), 245)
            pen = ImageDraw.Draw(sheet)
            if case != "no holes":
                for y in (628, 1100):
                    pen.ellipse((35, y - 17, 69, y + 17), outline=110, width=3)
            pen.line((0, 795, 58, 853), fill=185, width=2)
            pen.line((0, 904, 58, 904 if case == "no tip" else 853), fill=154, width=4)
            if case != "no reflection":
                pen.rectangle((0, 835, 13, 842), fill=255)
            if case == "solid":
                pen.rectangle((17, 834, 38, 858), fill=45)
            else:
                for y in (834, 842, 850, 856):
                    pen.rectangle((17, y, 35, y + 3), fill=45)
            if case in ("mark", "pencil"):
                pen.line((52, 813, 60, 826, 78, 803), fill=219 if case == "pencil" else 80, width=2)
            for dx, dy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
                pixels = np.asarray(sheet)[::dy, ::dx]
                ink = pixels < 210
                scansnap.ignore_punches(ink, pixels, pixels < 230)
                self.assertEqual(scansnap.has_strokes(ink), case != "flap", (case, dx, dy))

    def test_feeder_counter_tracks_front_data_only(self):
        active = Event()
        def display(label):
            if label == "Einzug · Blatt 1":
                active.set()

        def feed(command, *, cwd, timeout):
            self.assertEqual(timeout, 900)
            first = cwd / "seite-00001.pnm.part"
            first.write_bytes(b"front")
            self.assertTrue(active.wait(3), "First sheet should appear during the scan")
            first.rename(cwd / "seite-00001.pnm")
            for n in range(2, 77):
                (cwd / f"seite-{n:05d}.pnm").write_bytes(b"side")
            (cwd / "seite-00077.pnm.part").touch()  # empty feeder check
            return subprocess.CompletedProcess(command, 7)

        progress = Mock()
        progress.update.side_effect = display
        with patch("scansnap.subprocess.run", side_effect=feed):
            result = scansnap.scan_feeder("test:0", self.folder, progress)
        self.assertEqual(result.returncode, 7)
        self.assertEqual([call.args for call in progress.update.call_args_list],
                         [(f"Einzug · Blatt {n}",) for n in range(1, 39)])

    def test_counter_ignores_empty_attempts_and_missing_desktop(self):
        (self.folder / "seite-00001.pnm.part").touch()
        self.assertFalse(scansnap.sheet_started(self.folder, 1))
        (self.folder / "seite-00002.pnm").write_bytes(b"back")
        self.assertFalse(scansnap.sheet_started(self.folder, 2))
        progress = Mock(view=None)
        with patch("scansnap.subprocess.run") as run:
            scansnap.scan_feeder("test:0", self.folder, progress)
        run.assert_called_once()
        progress.update.assert_not_called()

    def test_a4_overscan_and_shifted_paper(self):
        w, h = scansnap.A4_PIXELS
        image = Image.new("L", (w + 130, h + 190), 243)
        pen = ImageDraw.Draw(image)
        x, y = 81, 119
        pen.rectangle((x, y, x + w - 1, y + h - 1), fill=249)
        pen.rectangle((x, y - 14, x + w - 1, y - 1), fill=92)
        for pos in (x - 3, x + w):
            pen.rectangle((pos, y, pos + 2, y + h - 1), fill=215)
        for a in (x + 5, x + w - 13):
            for b in (y + 5, y + h - 13):
                pen.rectangle((a, b, a + 7, b + 7), fill=10)
        for turn in (0, 180):
            page = scansnap.crop_a4(image.rotate(turn))
            self.assertEqual(page.size, (2480, 3508))
            self.assertEqual(page.histogram()[10], 4 * 64)
            self.assertEqual(page.histogram()[92], 0)
        self.assertFalse(scansnap.a4_size(image, 80))
        self.assertFalse(scansnap.a4_size(Image.new("L", (2611, 4900))))
        short = scansnap.crop_a4(Image.new("L", (w - 8, h - 8), 200))
        self.assertEqual(short.getpixel((0, 0)), 255)
        self.assertEqual(short.getpixel((4, 4)), 200)

    def test_move_a4_crop_only_if_print_crosses_the_boundary_and_room_is_available(self):
        w, h = scansnap.A4_PIXELS
        page = Image.new("L", (w + 130, h + 190), 245)
        pen = ImageDraw.Draw(page)
        pen.rectangle((63, 524, 1430, 545), fill=25)
        for src in (page, page.transpose(Image.Transpose.FLIP_LEFT_RIGHT)):
            result = scansnap.crop_a4(src, protect_print=True)
            self.assertEqual(result.size, (w, h))
            self.assertEqual(result.histogram()[25], src.histogram()[25])
        pen.rectangle((65 + w - 9, 600, 65 + w - 2, 610), fill=80)
        result = scansnap.crop_a4(page, protect_print=True)
        self.assertEqual(result.histogram()[80], page.histogram()[80])
        self.assertEqual(result.tobytes(), scansnap.crop_a4(page).tobytes())

    def test_new_document_by_reference_or_first_page(self):
        pages = ["Rechnung Nr. 0001\nSeite 1 von 3", "Rechnungsnummer 0001\nSeite: 213",
                 "Rechnung 0001\nSeite 3/3", "Rechnung 0001\nSeite 1/2", "Seite 2/2",
                 "ohne Titel", "Lieferschein\nBeleg-Nr. 43", "Beleg-Nr. 43\nSeite 2 von 3",
                 "Lieferschein\nBeleg-Nr. 44\nSeite 2 von 3", "Seite 3/3",
                 "Rechnung Nr. 89", "Rechnung Nr. 89", "Rechnung Nr. 89\nSeite 1",
                 "Datum 05.03.2026 Rechnungs-Nr. 90", "siehe Rechnung Nr. 91"]
        docs = scansnap.group_pages((i, scansnap.classify(p)) for i, p in enumerate(pages))
        self.assertEqual([d.pages for d in docs], [[0, 1, 2], [3, 4], [5], [6, 7],
                                                  [8, 9], [10, 11], [12], [13, 14]])

    def test_insert_does_not_split_last_numbered_page(self):
        pages = ["Rechnung R30\nSeite 1/3", "Anlage", "Rechnung R30\nSeite 213",
                 "Rechnung R30\nSeite 3/3", "Rechnung R31\nSeite 1/1"]
        docs = scansnap.group_pages((i, scansnap.classify(p)) for i, p in enumerate(pages))
        self.assertEqual([d.pages for d in docs], [[0, 1, 2, 3], [4]])

    @patch("scansnap.rotation", return_value=0)
    @patch("scansnap.recognize", side_effect=AssertionError("unexpected OCR"))
    @patch("scansnap.document_stem", side_effect=AssertionError("unexpected naming"))
    def test_simple_mixed_stack_keeps_printed_backs_in_order(self, naming, ocr, rotation):
        job = self.folder / "auftrag"
        job.mkdir()
        stem = "Scan_2026-03-26_11-15-00"
        existing = self.folder / (stem + ".pdf")
        existing.write_bytes(b"unveraendert")
        # A4, blank back, two printed receipt-width sides and one printed back.
        markers = ("red", None, "blue", "green", None, "purple")
        for i, color in enumerate(markers):
            size = (945, 1720) if i in (2, 3) else scansnap.A4_PIXELS
            image = Image.new("RGB", size, "white")
            if color:
                pen = ImageDraw.Draw(image)
                pen.rectangle((150, 150, 450, 450), fill=color)
                pen.text((150, 600), "Lieferschein" if i % 2 else "Rechnung",
                         font=ImageFont.truetype("DejaVuSans.ttf", 46), fill="black")
            image.save(job / f"blatt-{i}.ppm")
        progress = Mock()
        with patch("scansnap.detect_roll", side_effect=AssertionError("unexpected receipt check")):
            output = scansnap.publish(job, stem, sorted(job.glob("*.ppm")), progress,
                                      mode=scansnap.BUTTON_MODES[10])
        dest = self.folder / (stem + "-2.pdf")
        self.assertEqual(output, [(dest, 4)])
        self.assertEqual(existing.read_bytes(), b"unveraendert")
        self.assertEqual(set(self.folder.iterdir()), {existing, dest})
        ocr.assert_not_called()
        naming.assert_not_called()
        percent = [call.args[1] for call in progress.update.call_args_list]
        self.assertEqual(percent, sorted(percent))
        self.assertEqual(percent[-1], 100)
        self.assertFalse(subprocess.check_output(["pdftotext", dest, "-"]).strip())
        expected = [(255, 0, 0), (0, 0, 255), (0, 128, 0), (128, 0, 128)]
        for n, rgb in enumerate(expected, 1):
            png = subprocess.check_output(["pdftoppm", "-png", "-r", "60", "-singlefile",
                                           "-f", str(n), "-l", str(n), dest])
            with Image.open(BytesIO(png)) as im:
                point = (213, 239) if n in (2, 3) else (60, 60)
                self.assertLess(max(abs(a-b) for a,b in zip(im.getpixel(point), rgb)), 8)
                self.assertAlmostEqual(im.width * 25.4 / 60, 210, delta=0.5)
                self.assertAlmostEqual(im.height * 25.4 / 60, 297, delta=0.5)

    @patch("scansnap.notify")
    @patch("scansnap.Progress")
    @patch("scansnap.subprocess.run")
    def test_capture_transfers_selected_mode_to_worker_and_display(self, run, progress, notify):
        def scan(cmd, cwd, **kwargs):
            for n in (1, 2):
                (cwd / f"seite-{n:05d}.pnm").touch()
            return subprocess.CompletedProcess(cmd, 0)
        run.side_effect = scan
        worker = Mock()
        for code, label in ((10, "Einfacher Scan"), (12, "Automatik"), (13, "A4-Duplex")):
            mode = scansnap.BUTTON_MODES[code]
            scansnap.capture("test:0", self.folder, worker, mode=mode)
            self.assertIs(worker.submit.call_args.kwargs["mode"], mode)
            progress.assert_called_with(label)
            self.assertIn("Warte auf Verarbeitung", progress.return_value.update.call_args.args[0])

    def test_simple_all_blank_skips_pdf(self):
        job = self.folder / "leer"
        job.mkdir()
        for i in [1, 2]:
            Image.new("L", scansnap.A4_PIXELS, 245).save(job / f"blatt-{i}.pgm")
        os.environ["SCANSNAP_SKIP_BLANK_A4"] = "no"
        self.assertEqual(scansnap.publish(job, "Scan", sorted(job.glob("*.pgm")),
                                         mode=scansnap.Mode.SIMPLE), [])
        self.assertFalse(list(self.folder.iterdir()))

    def test_duplex_straightens_paper_edge_without_printed_text(self):
        image = Image.new("L", (2611, 3699), 245)
        self.assertEqual(scansnap.a4_edge_angle(image), 0)
        ImageDraw.Draw(image).line((300, 70, 650, 85), 65, width=9)
        self.assertEqual(scansnap.a4_edge_angle(image), 0)
        for delta in (-38, 38):
            blank = Image.new("L", (2611, 3699), 245)
            ImageDraw.Draw(blank).line((0, 110 - delta, 2610, 110 + delta), 55, width=10)
            angle = scansnap.a4_edge_angle(blank)
            self.assertAlmostEqual(angle, np.degrees(np.arctan(2 * delta / 2610)), delta=0.03)
            path = self.folder / "blank.pgm"
            blank.transpose(Image.Transpose.ROTATE_180).save(path)
            with Image.open(scansnap.fixed_a4(path).image) as result:
                self.assertEqual(result.size, scansnap.A4_PIXELS)
                self.assertGreater(result.getextrema()[0], 200)

    def test_variable_shadow_width_uses_only_a_straight_inner_edge(self):
        page = Image.new("L", (2610, 3698), 245)
        pen = ImageDraw.Draw(page)
        for x in range(page.width):
            bottom = 115 - round(x * 0.008)
            pen.line((x, bottom - (5 if x < 1300 else 15), x, bottom), fill=90)
        self.assertEqual(scansnap.a4_edge_angle(page), 0.0)
        angle = scansnap.a4_edge_angle(page, check_inner=True)
        self.assertAlmostEqual(angle, np.degrees(np.arctan(-0.008)), delta=0.02)
        pen.rectangle((1000, 100, 1600, 119), fill=90)
        self.assertEqual(scansnap.a4_edge_angle(page, check_inner=True), 0.0)

    @patch("scansnap.rotation", return_value=180)
    def test_fixed_a4_aligns_print_independently_of_feeder_shadow(self, rotation):
        for simple, angle in ((True, 0.6), (False, -0.7)):
            with self.subTest(simple=simple):
                page = Image.new("L", scansnap.A4_PIXELS, 245)
                draw = ImageDraw.Draw(page)
                font = ImageFont.truetype("DejaVuSans.ttf", 40)
                for y in range(350, 3020, 94):
                    for x in range(180, 2180, 130):
                        draw.text((x, y), "Text", font=font, anchor="lt", fill=44)
                raw = Image.new("L", (2611, 3698), 245)
                raw.paste(page.rotate(-angle, fillcolor=245), (65, 95))
                ImageDraw.Draw(raw).rectangle((0, 84, 2610, 93), fill=55)
                src = self.folder / "page.pgm"
                raw.transpose(Image.Transpose.ROTATE_180).save(src)
                output = scansnap.fixed_a4(src, skip_blank=simple)
                with Image.open(output.image) as image:
                    self.assertEqual(image.size, scansnap.A4_PIXELS)
                    pixels = np.asarray(image)
                    self.assertGreater(pixels[:30].min(), 195)
                    y, x = np.nonzero(pixels[300:410] < 100)
                    self.assertGreater(len(x), 5000)
                    self.assertLess(abs(np.degrees(np.arctan(np.polyfit(x, y, 1)[0]))), 0.10)
        rotation.assert_called_once()

    def test_all_a4_modes_straighten_gradual_skew(self):
        # Bei wechselndem Einzug liegen Kopf- und Fußzeile in verschiedenen
        # Winkeln, obwohl die Papierkante selbst waagerecht ist.
        for mode, turn, direction in ((scansnap.Mode.AUTO, 180, 1),
                                      (scansnap.Mode.AUTO, 0, -1),
                                      (scansnap.Mode.SIMPLE, 0, 1),
                                      (scansnap.Mode.DUPLEX, 180, -1)):
            with self.subTest(mode=mode, turn=turn):
                w, h = scansnap.A4_PIXELS
                page = Image.new("L", (w, h), 245)
                pen = ImageDraw.Draw(page)
                # Die Messlinien allein sind für die Leerprüfung kein Text.
                pen.text((330, 115), "Test der Druckausrichtung", fill=25,
                         font=ImageFont.truetype("DejaVuSans.ttf", 36))
                rows = range(250, h - 110, 125)
                for y in rows:
                    slope = np.tan(np.radians(direction * (0.32 - 0.53 * y / h)))
                    for x in range(150, w - 200, 125):
                        pos = round(y + slope * (x - w / 2))
                        pen.rectangle((x, pos, x + 65, pos + 7), fill=25)
                raw = Image.new("L", (2611, 3698), 245)
                raw.paste(page if turn else page.transpose(Image.Transpose.ROTATE_180), (65, 95))
                ImageDraw.Draw(raw).rectangle((0, 84, 2610, 93), fill=55)
                gray = raw.transpose(Image.Transpose.ROTATE_180)
                src = self.folder / "auto.pgm"
                gray.save(src)
                with patch("scansnap.rotation", return_value=turn) as rotation:
                    if mode == scansnap.Mode.AUTO:
                        dest = scansnap.prepare(src, (gray, (221.1, 0, gray.width)))
                    else:
                        dest = scansnap.fixed_a4(src, skip_blank=mode == scansnap.Mode.SIMPLE).image
                    if mode == scansnap.Mode.DUPLEX:
                        rotation.assert_not_called()
                with Image.open(dest) as result:
                    self.assertEqual(result.size, (w, h))
                    pixels = np.asarray(result)
                    self.assertGreater(min(pixels[:30].min(), pixels[-30:].min()), 195)
                    for y in (rows[0], rows[len(rows) // 2], rows[-1]):
                        v, u = np.nonzero(pixels[y - 40:y + 40] < 100)
                        self.assertGreater(len(u), 5000)
                        tilt = np.degrees(np.arctan(np.polyfit(u, v, 1)[0]))
                        self.assertLess(abs(tilt), 0.11)

    def test_a4_alignment_includes_exact_boundaries_without_relaxing_limits(self):
        page = Image.new("L", scansnap.A4_PIXELS, 245)
        # 0,15° Abstand vom Mittelwert und 40 % der Änderung sind inklusive.
        for readings, expected in (
                ((0.025, -0.400, -0.525), (-0.325, -0.55)),
                ((-0.025, 0.400, 0.525), (0.325, 0.55)),
                ((0.025, -0.401, -0.525), (-0.188, 0.0)),
                ((0.100, 0.325, 0.350), (0.275, 0.25)),
                ((0.100, 0.326, 0.350), (0.213, 0.0)),
                ((-0.025, -0.300, -0.675), (-0.325, -0.65)),
                ((-0.025, -0.300, -0.676), (-0.1625, 0.0))):
            with self.subTest(readings=readings), patch("scansnap.line_angle", side_effect=readings):
                self.assertEqual(scansnap.a4_print_alignment(page), expected)

    def test_stronger_skew_needs_three_consistent_follow_up_readings(self):
        page = Image.new("L", scansnap.A4_PIXELS, 245)
        cases = (
            ((0.075, -0.175, -0.75), (0.100, -0.150, -0.750), (-0.2375, -0.85)),
            ((-0.2, 0.2, 0.275), (-0.225, 0.2, 0.350), (0.13125, 0.575)),
            ((0.075, -0.175, -0.75), (0.100, None, -0.750), (0, 0)),
            ((0.075, -0.175, -0.75), (0.100, -0.150, 0.0), (0, 0)),
            ((0.075, -0.175, -0.75), (0.025, -0.050, -0.750), (0, 0)),
            ((0.1, 0.1, -0.75), (), (0, 0)),
            ((0.4, -0.2, -0.8), (), (0, 0)),
        )
        for first, second, expected in cases:
            with self.subTest(first=first, second=second), patch("scansnap.line_angle",
                                                                 side_effect=first + second):
                self.assertEqual(scansnap.a4_print_alignment(page, verify_drift=True), expected)

    @staticmethod
    def printed_regions(angles, *, single_footer=False):
        w, h = scansnap.A4_PIXELS
        sheet = Image.new("L", (w, h), 245)
        pen = ImageDraw.Draw(sheet)
        centers = [round(h * y) for y in (0.15, 0.5, 0.92)]
        for center, angle in zip(centers, angles):
            rows = (center,) if single_footer and center == centers[-1] else (center - 92, center, center + 92)
            for y in rows:
                for x in range(150, w - 180, 110):
                    pos = round(y + np.tan(np.radians(angle)) * (x - w / 2))
                    pen.rectangle((x, pos, x + 58, pos + 7), fill=25)
        return sheet, centers

    def test_verified_skew_straightens_print_across_all_three_regions(self):
        for angles in ((0.10, -0.15, -0.75), (-0.2, 0.20, 0.30),
                       (0.17, 0, 0.24), (0.02, -0.06, 0.25), (0.03, 0, 0.23),
                       (-0.12, -0.205, -0.055), (0.21, 0.105, 0.165), (-0.01, -0.06, 0.30),
                       (-0.325, -0.375, 0.10), (0.325, 0.375, -0.10)):
            sheet, centers = self.printed_regions(angles)
            aligned = scansnap.straighten_a4(sheet, verify_drift=True)
            self.assertEqual(aligned.size, sheet.size)
            for center in centers:
                v, u = np.nonzero(np.asarray(aligned)[center - 40:center + 40] < 100)
                self.assertGreater(len(v), 5000)
                self.assertLess(abs(np.degrees(np.arctan(np.polyfit(u, v, 1)[0]))), 0.2, angles)

    def test_balanced_alignment_needs_several_lines_and_consistent_readings(self):
        page, _ = self.printed_regions((0, 0, 0.3), single_footer=True)
        for follow_up in ((0, 0, 0.3), (0, 0, None), (0, 0, -0.3)):
            with patch("scansnap.line_angle", side_effect=(0, 0, 0.3) + follow_up):
                self.assertIs(scansnap.straighten_a4(page, verify_drift=True), page)
        page, _ = self.printed_regions((0, 0, 0.3))
        with patch("scansnap.line_angle", side_effect=(0, 0, 0.3, 0, 0, 0.05)):
            self.assertIs(scansnap.straighten_a4(page, verify_drift=True), page)
        # Der Duplexmodus behält die bisherige Ausrichtung bei.
        with patch("scansnap.line_angle", side_effect=(0, 0, 0.3)):
            self.assertIs(scansnap.straighten_a4(page), page)

    def test_balanced_alignment_rejects_small_gain_and_unresolved_conflicts(self):
        for angles in ([100, -100, 100], [200, -200, 200]):
            self.assertIsNone(scansnap.balanced_alignment(angles, angles, 0))
        tilt, drift = scansnap.balanced_alignment([-75, -100, 325], [-100, -125, 300], 0)
        self.assertAlmostEqual(drift, 0.4)
        for angle, position in zip((-0.075, -0.10, 0.325), (-0.35, 0, 0.42)):
            self.assertLess(abs(angle - tilt - position * drift), 0.175)

    def test_a4_ignores_isolated_slanted_footer_and_conflicting_text(self):
        page = Image.new("L", scansnap.A4_PIXELS, 245)
        for angles in ((0, 0, 0.20), (1.0, -1.0, 1.0), (None, None, None)):
            with self.subTest(angles=angles), patch("scansnap.line_angle", side_effect=angles):
                self.assertIs(scansnap.straighten_a4(page), page)

    def test_a4_rotation_preserves_marks_in_corners(self):
        sheet = Image.new("RGB", scansnap.A4_PIXELS, "white")
        pen = ImageDraw.Draw(sheet)
        for x in (4, sheet.width - 24):
            for y in (4, sheet.height - 24):
                pen.rectangle((x, y, x + 20, y + 20), fill="red")
        for angles in ((1.5, 0), (1.5, -0.5), (-1.5, 0.5)):
            with self.subTest(angles=angles), patch("scansnap.a4_print_alignment", return_value=angles):
                result = scansnap.straighten_a4(sheet)
                self.assertEqual(result.size, sheet.size)
                pixels = np.asarray(result)
                for row in (pixels[:160], pixels[-160:]):
                    for corner in (row[:, :160], row[:, -160:]):
                        self.assertGreater((corner[:, :, 1] < 100).sum(), 200)

    @patch("scansnap.recognize", side_effect=AssertionError("unexpected OCR"))
    @patch("scansnap.rotation", side_effect=AssertionError("unexpected orientation OCR"))
    @patch("scansnap.page_content", side_effect=AssertionError("unexpected blank filter"))
    @patch("scansnap.detect_roll", side_effect=AssertionError("unexpected receipt check"))
    def test_duplex_fixed_a4_keeps_blanks_and_order(self, roll, blank, rotation, ocr):
        job = self.folder / "duplex"
        job.mkdir()
        # A4 with extra sensor margins, a blank back, a blank front and a
        # short final side. The raw images arrive upside down.
        markers = ("red", "blue", "white", "white", "green", "purple")
        for i, color in enumerate(markers):
            size = (945, 1720) if i == 5 else (2610, 3696)
            image = Image.new("RGB", size, "white")
            ImageDraw.Draw(image).rectangle((size[0] - 580, size[1] - 580,
                                             size[0] - 180, size[1] - 180), fill=color)
            image.save(job / f"seite-{i:05d}.pnm")
        progress = Mock()
        dest = self.folder / "Scan.pdf"
        files = scansnap.publish(job, "Scan", sorted(job.glob("*.pnm")), progress,
                                 mode=scansnap.BUTTON_MODES[13])
        self.assertEqual(files, [(dest, 6)])
        self.assertEqual(list(self.folder.iterdir()), [dest])
        self.assertFalse(subprocess.check_output(["pdftotext", dest, "-"]).strip())
        labels, percentages = zip(*(call.args for call in progress.update.call_args_list))
        self.assertIn("Beide Seiten zuschneiden · Blatt 3 von 3", labels)
        self.assertIn("Eine PDF erstellen · 6 Seiten", labels)
        self.assertEqual(list(percentages), sorted(percentages))
        self.assertEqual(percentages[-1], 100)
        for i, color in enumerate(markers, 1):
            png = subprocess.check_output(["pdftoppm", "-png", "-r", "60", "-singlefile",
                                           "-f", str(i), "-l", str(i), dest])
            with Image.open(BytesIO(png)) as image:
                self.assertAlmostEqual(image.width * 25.4 / 60, 210, delta=0.5)
                self.assertAlmostEqual(image.height * 25.4 / 60, 297, delta=0.5)
                point = (230, 255) if i == 6 else (60, 60)
                expected = Image.new("RGB", (1, 1), color).getpixel((0, 0))
                self.assertLess(max(abs(a-b) for a,b in zip(image.getpixel(point), expected)), 8)

    def test_duplex_incomplete_pair_preserves_input(self):
        job = self.folder / "duplex"
        job.mkdir()
        page = job / "seite-00001.pnm"
        Image.new("RGB", (100, 100), "white").save(page)
        with self.assertRaises(ValueError):
            scansnap.publish(job, "Scan", [page], mode=scansnap.Mode.DUPLEX)
        self.assertTrue(page.exists())
        self.assertFalse(list(self.folder.glob("*.pdf")))

    def test_job_messages_keep_mode_through_completion(self):
        for mode in scansnap.Mode:
            dbus, view = Mock(), Mock()
            dbus.Interface.side_effect = [Mock(), view]
            with patch.dict("sys.modules", {"dbus": dbus}):
                job = scansnap.Progress(mode.value)
                for step in ("Einzug · Blatt 1", "Warte auf Verarbeitung", "PDF prüfen", "Gespeichert"):
                    job.update(step)
                    view.setInfoMessage.assert_called_with(f"{mode.value} · {step}",
                                                           signature="s", ignore_reply=True)
                job.close()
                view.terminate.assert_called_once_with("", signature="s", ignore_reply=True)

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
        progress = Mock()
        files = scansnap.publish(job, "Scan_2026-12-26_10-02-00", sorted(job.glob("seite-*.pnm")),
                                 progress, mode=scansnap.BUTTON_MODES[12])
        labels, percentages = zip(*(call.args for call in progress.update.call_args_list))
        self.assertIn("Papierformat prüfen · Blatt 3 von 3", labels)
        self.assertIn("Belege trennen", labels)
        self.assertIn("Texterkennung · Seite 4 von 4", labels)
        self.assertIn("PDF prüfen · Dokument 3 von 3", labels)
        self.assertEqual(list(percentages), sorted(percentages))
        self.assertEqual(percentages[-1], 100)
        self.assertFalse(any("Testmarkt" in s for s in labels))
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
        for path, count in files:
            info = subprocess.check_output(["pdfinfo", "-f", "1", "-l", str(count), path], text=True)
            sizes = re.findall(r"size:\s+([\d.]+) x ([\d.]+) pts", info)
            self.assertEqual(len(sizes), count)
            for w, h in sizes:
                if path.parent.name == "Bons":
                    self.assertLess(float(w) * 25.4 / 72, 105)
                else:
                    self.assertAlmostEqual(float(w) * 25.4 / 72, 210, places=3)
                    self.assertAlmostEqual(float(h) * 25.4 / 72, 297, places=3)

    @patch("scansnap.Progress")
    @patch("scansnap.notify")
    @patch("scansnap.subprocess.run")
    def test_no_paper(self, run, notify, progress):
        run.return_value = subprocess.CompletedProcess("scanimage", 7)
        worker = Mock()
        scansnap.capture("test:0", self.folder, worker)
        worker.submit.assert_not_called()
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertIn("Kein Papier", notify.call_args.args[0])
        progress.return_value.close.assert_called_once()

    @patch("scansnap.Progress")
    @patch("scansnap.notify")
    @patch("scansnap.subprocess.run")
    def test_empty_feeder_reports_selected_mode(self, run, notify, progress):
        def empty(cmd, cwd, **kwargs):
            (cwd / "seite-00001.pnm.part").touch()
            return subprocess.CompletedProcess(cmd, 7)
        run.side_effect = empty
        worker = Mock()
        for mode in scansnap.Mode:
            scansnap.capture("test:0", self.folder, worker, mode=mode)
            self.assertIn(mode.value + " · Kein Papier", notify.call_args.args[0])
            self.assertFalse(list(self.folder.iterdir()))
        worker.submit.assert_not_called()

    def test_kde_progress_is_optional_and_stops_cleanly(self):
        with patch.dict("sys.modules", {"dbus": None}):
            job = scansnap.Progress("Automatik")
            self.assertIsNone(job.view)
            job.update("Einzug")
            job.close()
        dbus = Mock()
        server, view = Mock(), Mock()
        dbus.Interface.side_effect = [server, view]
        with patch.dict("sys.modules", {"dbus": dbus}):
            job = scansnap.Progress("Automatik")
            job.update("Einzug")
            view.setPercent.assert_not_called()
            job.update("Texterkennung", 55)
            view.setInfoMessage.assert_called_with("Automatik · Texterkennung",
                                                   signature="s", ignore_reply=True)
            view.setPercent.assert_called_once_with(55, signature="u", ignore_reply=True)
            view.setInfoMessage.side_effect = OSError("KDE beendet")
            job.update("PDF", 99)
            job.close()
            view.terminate.assert_called_once()
            dbus.SessionBus.return_value.close.assert_called_once()

    @patch("scansnap.Progress")
    @patch("scansnap.notify")
    @patch("scansnap.subprocess.run")
    def test_queued_jobs_have_independent_progress(self, run, notify, progress):
        def scan(cmd, cwd, **kwargs):
            for index in (1, 2):
                (cwd / f"seite-{index:05d}.pnm").touch()
            return subprocess.CompletedProcess(cmd, 0)
        run.side_effect = scan
        jobs = [Mock(), Mock()]
        progress.side_effect = jobs
        worker = Mock()
        for _ in jobs:
            scansnap.capture("test:0", self.folder, worker)
        self.assertEqual(worker.submit.call_count, 2)
        notify.assert_not_called()
        for report, submission in zip(jobs, worker.submit.call_args_list, strict=True):
            report.close.assert_not_called()
            action, *args = submission.args
            self.assertIs(args[-1], report)
            with patch("scansnap.prepare_batch", return_value=[]):
                action(*args)
            report.update.assert_called_with("Alle Seiten waren leer", 100)
            report.close.assert_called_once_with()
        self.assertFalse(list(self.folder.iterdir()))

    @patch("scansnap.Progress")
    @patch("scansnap.notify")
    @patch("scansnap.subprocess.run")
    def test_paper_jam_keeps_pages(self, run, notify, progress):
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
        progress.return_value.close.assert_called_once()

    @patch("scansnap.notify")
    def test_ocr_failure_keeps_pages(self, notify):
        job = self.folder / "auftrag"
        job.mkdir()
        page = job / "seite-00001.pnm"
        page.write_bytes(b"erste Seite")
        with patch("scansnap.prepare_batch", return_value=[scansnap.Prepared(page)]), \
                patch("scansnap.subprocess.run", side_effect=OSError), self.assertLogs(level="ERROR"):
            progress = Mock()
            scansnap.finish(job, "Test", [page], progress)
            self.assertTrue(progress.close.call_args.args[0])
        self.assertTrue(notify.call_args.args[1])
        self.assertTrue(page.exists())
        self.assertFalse(list(self.folder.glob("*.pdf")))


if __name__ == "__main__":
    unittest.main()
