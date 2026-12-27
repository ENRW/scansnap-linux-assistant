"""Reproduzierbare Tests mit künstlichen Wortpositionen und Druckbildern."""
import subprocess
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

import scan_ocr
from scan_names import classify


def tsv(fields):
    return "\n".join(f"5\t1\t1\t1\t1\t{i}\t{x}\t{y}\t{w}\t{h}\t80\t{word}"
                     for i, (word, x, y, w, h) in enumerate(fields, 1))


def counter_image(separator=True):
    image = Image.new("L", (600, 800), 255)
    draw = ImageDraw.Draw(image)
    for x in (100, 147):
        draw.rectangle((x, 30, x + 7, 54), fill=0)
    if separator:
        draw.line((130, 30, 122, 54), fill=0, width=2)
    else:
        draw.line((118, 30, 132, 30, 122, 54), fill=0, width=3)
    return image


def number_image(separator=True):
    image = Image.new("L", (600, 800), 255)
    draw = ImageDraw.Draw(image)
    for x in (200, 219, 238, 257, 296, 315):
        draw.rectangle((x, 30, x + 7, 54), fill=0)
    if separator:
        draw.line((286, 30, 278, 54), fill=0, width=2)
    return image


def encoded(word):
    return (word + " ").encode("utf-16-be").hex().upper().encode()


def op(word):
    return b"120 Tz [ <" + encoded(word) + b"> ] TJ"


class OCRTest(unittest.TestCase):
    def test_single_page_digit_checks_the_printed_field_and_pdf(self):
        for value, reading, expected in (("1", "1 1", "1/1"), ("2", "2 3", "2/3"),
                                         ("I", "1 4", "1/4"), ("1", "2 2", "1"),
                                         ("2", "2 1", "2"), ("1", "1 11", "1")):
            fields = [("Seite:", 10, 30, 65, 26), (value, 100, 30, 55, 25)]
            raw = "Seite: " + value
            with self.subTest(value=value, reading=reading), \
                    patch("scan_ocr.read_line", return_value=reading):
                result, changes = scan_ocr.refine(counter_image(), tsv(fields), raw)
                self.assertEqual(result, "Seite: " + expected)
                self.assertEqual(bool(changes), expected != value)
                if changes:
                    stream = b"BT 3 Tr " + op("Seite:") + op(value) + b" ET"
                    self.assertIn(encoded(expected), scan_ocr.corrected_stream(stream, changes))
                    self.assertEqual(classify(result).total_pages, int(expected.split("/")[1]))

    def test_single_digit_keeps_plain_page_numbers_and_uncertain_readings(self):
        fields = [("Seite:", 10, 30, 65, 26), ("1", 100, 30, 55, 25)]
        raw = "Seite: 1"
        with patch("scan_ocr.read_line") as reader:
            for width in (8, 55):
                word = ("1", 100, 30, width, 25)
                self.assertEqual(scan_ocr.refine(counter_image(False), tsv([fields[0], word]), raw),
                                 (raw, []))
            reader.assert_not_called()
        for full, expected in (("1/1", "Seite: 1/1"), ("1/4", raw), ("", raw)):
            with patch("scan_ocr.read_line", side_effect=["L", "1 1", full]):
                result, _ = scan_ocr.refine(counter_image(), tsv(fields), raw)
                self.assertEqual(result, expected)

    def test_uncertain_plausible_counter_requires_two_confirmations(self):
        fields = [("Seite:", 10, 30, 65, 26), ("1", 100, 30, 8, 25), ("/4", 122, 30, 33, 25)]
        raw = "Seite: 1 /4"
        for confidence, readings, expected in (
                (0, ["1 1", "1/1"], "1/1"), (45, ["1 2", "1 / 2"], "1/2"),
                (0, ["1 1", "1/4"], "1/4"), (20, ["1 1", ""], "1/4"),
                (15, ["4 2"], "1/4"), (90, [], "1/4")):
            data = tsv(fields).replace("\t80\t", f"\t{confidence}\t")
            with self.subTest(confidence=confidence, readings=readings), \
                    patch("scan_ocr.read_line", side_effect=readings):
                result, changes = scan_ocr.refine(counter_image(), data, raw)
                self.assertEqual(result, "Seite: " + expected)
                self.assertEqual(changes[0].value, expected)
        with patch("scan_ocr.read_line") as reader:
            data = tsv(fields).replace("\t80\t", "\t0\t")
            self.assertEqual(scan_ocr.refine(counter_image(False), data, raw)[0], "Seite: 1/4")
            reader.assert_not_called()

    def test_two_character_counter_needs_visible_separator(self):
        for value in ("1L", "1/", "11", "JA"):
            fields = [("Seite:", 10, 30, 65, 26), (value, 100, 30, 55, 25)]
            raw = "Seite: " + value
            with self.subTest(value=value), patch("scan_ocr.read_line", return_value="1 1") as read:
                self.assertEqual(scan_ocr.refine(counter_image(False), tsv(fields), raw), (raw, []))
                read.assert_not_called()
                self.assertEqual(scan_ocr.refine(counter_image(), tsv(fields), raw)[0], "Seite: 1/1")

    def test_compact_counter_must_match_the_printed_fraction(self):
        fields = [("Seite:", 10, 30, 65, 26), ("174", 100, 30, 55, 25)]
        raw = "Seite: 174"
        for readings, expected in ((["L", "1 1", "1/ 1"], "Seite: 1/1"),
                                   (["L", "1 1", "1/4"], raw), (["L", "2 1", "2/1"], raw),
                                   (["L", "", "1/1"], raw)):
            with self.subTest(readings=readings), patch("scan_ocr.read_line", side_effect=readings):
                result, changes = scan_ocr.refine(counter_image(), tsv(fields), raw)
                self.assertEqual(result, expected)
                self.assertEqual(bool(changes), result != raw)
        with patch("scan_ocr.read_line") as reader:
            self.assertEqual(scan_ocr.refine(counter_image(False), tsv(fields), raw), (raw, []))
            reader.assert_not_called()

    def test_counter_in_separate_column_keeps_text_position(self):
        label = ("Seite:", 10, 30, 65, 26)
        counter = ("1/1", 100, 30, 55, 25)
        title = ("Rechnung", 10, 80, 120, 30)
        for fields in ([counter, label, title], [label, title, counter]):
            raw = "\n".join(f[0] for f in fields)
            with patch("scan_ocr.read_line", return_value="1 1"):
                result, changes = scan_ocr.refine(counter_image(), tsv(fields), raw)
            self.assertEqual(result.strip(), "Seite: 1/1\nRechnung")
            self.assertEqual(classify(result).total_pages, 1)
            stream = b"BT 3 Tr " + b" ".join(op(f[0]) for f in fields) + b" ET"
            out = scan_ocr.corrected_stream(stream, changes)
            self.assertEqual(out.count(encoded("1/1")), 1)
            self.assertLess(out.index(encoded("Seite:")), out.index(encoded("1/1")))
            self.assertIn(b" 21.60 0 Td ", out)
            self.assertIn(b" -21.60 0 Td ", out)
            self.assertIn(op("Rechnung"), out)
            with patch("scan_ocr.read_line", return_value="1 2"):
                self.assertEqual(scan_ocr.refine(counter_image(), tsv(fields), raw), (raw, []))
        for other in (("x", 80, 30, 12, 24), ("1/2", 165, 30, 12, 24)):
            fields = [label, title, other, counter]
            raw = "\n".join(f[0] for f in fields)
            with patch("scan_ocr.read_line", return_value="1 1"):
                self.assertEqual(scan_ocr.refine(counter_image(), tsv(fields), raw), (raw, []))

    def test_detached_damaged_counter_moves_only_verified_digits_in_pdf(self):
        for token, confidence, readings, expected in (
                ("1", 85, ["1 1"], "1/1"), ("213", 80, ["2 3"], "2/3"),
                ("/A1", 40, ["1 1", "1/1"], "1/1"), ("A", 30, ["1 1", "1/1"], "1/1"),
                ("ıM", 57, ["1 1", "1/1"], "1/1"), ("8/3", 32, ["3 3", "3/3"], "3/3"),
                ("1", 85, ["2 3"], ""), ("A", 30, ["1 1", "1/2"], ""),
                ("8/3", 32, ["3 3", "8/3"], ""), ("1/2", 85, ["1 1"], "")):
            fields = [("Seite:", 10, 30, 65, 26), ("Rechnung", 10, 80, 120, 30),
                      (token, 100, 30, 55, 25)]
            data = tsv(fields).replace("\t80\t", f"\t{confidence}\t")
            raw = "\n".join(f[0] for f in fields)
            with self.subTest(token=token, expected=expected), patch("scan_ocr.read_line", side_effect=readings):
                result, changes = scan_ocr.refine(counter_image(), data, raw)
                if not expected:
                    self.assertEqual((result, changes), (raw, []))
                    continue
                self.assertEqual(result.strip(), f"Seite: {expected}\nRechnung")
                stream = b"BT 3 Tr " + b" ".join(op(f[0]) for f in fields) + b" ET"
                output = scan_ocr.corrected_stream(stream, changes)
                self.assertEqual(output.count(encoded(expected)), 1)
                self.assertNotIn(op(token), output)
                self.assertIn(op("Rechnung"), output)

    def test_detached_digit_needs_unique_neighbor_and_slash(self):
        fields = [("Seite:", 10, 30, 65, 26), ("Rechnung", 10, 80, 120, 30),
                  ("1", 100, 30, 55, 25)]
        for extra, visible in (([], False), ([("2", 80, 30, 10, 25)], True)):
            raw = "\n".join(f[0] for f in fields + extra)
            with patch("scan_ocr.read_line") as reader:
                self.assertEqual(scan_ocr.refine(counter_image(visible), tsv(fields + extra), raw),
                                 (raw, []))
                reader.assert_not_called()

    def test_missing_counter_needs_explicit_label_and_two_matching_readings(self):
        for label, visible, readings, expected in (
                ("Seite:", True, ["11", "1/1"], "Seite: 1/1"),
                ("Blatt:", True, ["2 3", "2 / 3"], "Blatt: 2/3"),
                ("Seite:", True, ["11", "1/2"], "Seite:"),
                ("Seite:", True, ["1 2", "1/1"], "Seite:"),
                ("Seite:", False, [], "Seite:"), ("Seite", True, [], "Seite")):
            fields = [(label, 10, 30, 65, 26)]
            with self.subTest(label=label, readings=readings), patch("scan_ocr.read_line", side_effect=readings):
                result, changes = scan_ocr.refine(counter_image(visible), tsv(fields), label)
                self.assertEqual(result, expected)
                if label != expected:
                    self.assertEqual(changes[0].detached.x, 100)
                    stream = b"BT 3 Tr " + op(label) + b" ET"
                    self.assertIn(encoded(expected.split()[1]), scan_ocr.corrected_stream(stream, changes))
                else:
                    self.assertEqual(changes, [])

    def test_fragmented_counter_needs_matching_ink_and_consecutive_words(self):
        label = ("Seite:", 10, 30, 65, 26)
        heading = ("Rechnung", 10, 80, 120, 30)
        first = ("al", 100, 26, 22, 41)
        last = ("/l", 124, 30, 31, 25)
        for group, confidence, expected in (
                ([heading, first, last], 0, True), ([heading, first, last], 80, False),
                ([first, heading, last], 0, False),
                ([heading, first, ("/l", 124, 30, 50, 25)], 0, False)):
            fields = [label, *group]
            raw = "\n".join(f[0] for f in fields)
            data = tsv(fields).replace("\t80\t", f"\t{confidence}\t")
            with patch("scan_ocr.read_line", side_effect=["11", "1/1"]):
                result, changes = scan_ocr.refine(counter_image(), data, raw)
            if expected:
                self.assertEqual(result.strip(), "Seite: 1/1\nRechnung")
                stream = b"BT 3 Tr " + b" ".join(op(f[0]) for f in fields) + b" ET"
                output = scan_ocr.corrected_stream(stream, changes)
                self.assertEqual(output.count(encoded("1/1")), 1)
                self.assertNotIn(encoded("al"), output)
                self.assertNotIn(encoded("/l"), output)
                self.assertIn(op("Rechnung"), output)
            else:
                self.assertEqual((result, changes), (raw, []))

    def test_short_reference_missing_or_misread_slash_in_single_word(self):
        for value in ("0042[03", "0042I03", "004203", "0042703", "0042103", "0042/03",
                      "0042903", "0042A03", "0043[03", "0042[04"):
            fields = [("Rechnung", 10, 30, 130, 25), (value, 200, 30, 124, 25),
                      ("Beleg-Nr.:", 10, 95, 140, 25), ("88770042/03", 200, 95, 160, 25)]
            raw = f"Rechnung {value}\nBeleg-Nr.: 88770042/03"
            with self.subTest(value=value), patch("scan_ocr.read_line", return_value="0042/03"):
                text, changes = scan_ocr.refine(number_image(), tsv(fields), raw)
                if value in ("0042903", "0042A03", "0043[03", "0042[04", "0042/03"):
                    self.assertEqual((text, changes), (raw, []))
                else:
                    self.assertEqual(text, "Rechnung 0042/03\nBeleg-Nr.: 88770042/03")
                    self.assertEqual(changes[0].start, 1)

    def test_damaged_heading_and_split_short_reference(self):
        fields = [("|_|efe", 10, 30, 50, 25), ('I"SChel', 63, 30, 70, 25),
                  ("n", 137, 34, 13, 19), ("00", 200, 30, 30, 25),
                  ("42", 238, 30, 30, 25), ("/03", 277, 30, 47, 25),
                  ("Beleg-Nr.:", 10, 95, 140, 25), ("88770042/03", 200, 95, 160, 25)]
        raw = " ".join(f[0] for f in fields)
        with patch("scan_ocr.read_line", side_effect=["Lieferschein", "0042/03"]):
            text, changes = scan_ocr.refine(number_image(), tsv(fields), raw)
            self.assertEqual(text, "Lieferschein 0042/03 Beleg-Nr.: 88770042/03")
            self.assertEqual([c.start for c in changes], [0, 3])
        with patch("scan_ocr.read_line", return_value="Angebot"):
            self.assertEqual(scan_ocr.refine(number_image(), tsv(fields), raw), (raw, []))

    def test_short_reference_follows_split_heading_and_confirmed_long_number(self):
        for separator in ("]", "/"):
            fields = [("Liefe", 10, 30, 60, 25), ("rschein", 75, 30, 80, 25),
                      ("0042", 200, 30, 70, 25), (separator + "03", 277, 30, 47, 25),
                      ("Beleg-Nr.:", 10, 95, 140, 25), ("88770042/03", 200, 95, 160, 25)]
            raw = f"Liefe rschein 0042 {separator}03\nBeleg-Nr.: 88770042/03"
            with self.subTest(separator=separator), patch("scan_ocr.read_line", return_value="0042/03"):
                text, changes = scan_ocr.refine(number_image(), tsv(fields), raw)
                self.assertEqual(text, "Lieferschein 0042/03\nBeleg-Nr.: 88770042/03")
                self.assertEqual(classify(text).reference, "88770042/03")
                stream = b"BT 3 Tr " + b" ".join(op(f[0]) for f in fields) + b" ET"
                output = scan_ocr.corrected_stream(stream, changes)
                self.assertIn(encoded("0042/03"), output)
                self.assertIn(encoded("Lieferschein"), output)
                self.assertIn(op("88770042/03"), output)

    def test_short_reference_requires_consistent_evidence(self):
        for title, label, reference, visible, reading in (
                ("Rechnung", "Beleg-Nr.:", "88770042/04", True, "0042/03"),
                ("Rechnung", "Kunden-Nr.:", "88770042/03", True, "0042/03"),
                ("Auftrag", "Beleg-Nr.:", "88770042/03", True, "0042/03"),
                ("Rechnung", "Beleg-Nr.:", "88770042/03", False, "0042/03"),
                ("Rechnung", "Beleg-Nr.:", "88770042/03", True, "0047/03"),
                ("Rechnung", "Beleg-Nr.:", "88770042/03", True, "")):
            fields = [(title, 10, 30, 130, 25), ("0042", 200, 30, 70, 25),
                      ("]03", 277, 30, 47, 25), (label, 10, 95, 140, 25),
                      (reference, 200, 95, 160, 25)]
            raw = f"{title} 0042 ]03\n{label} {reference}"
            with self.subTest(raw=raw, visible=visible, reading=reading), \
                    patch("scan_ocr.read_line", return_value=reading):
                result = scan_ocr.refine(number_image(visible), tsv(fields), raw)
                self.assertEqual(result, (raw, []))

    @patch("scan_ocr.read_line", return_value="0042/03")
    def test_short_reference_split_inside_digits(self, reader):
        for fragments in ([("00", 200, 30), ("42/03", 238, 86)],
                          [("004", 200, 50), ("2", 257, 12), ("/03", 277, 47)]):
            fields = [("Rechnung", 10, 30, 130, 25)]
            fields.extend((text, x, 30, w, 25) for text, x, w in fragments)
            fields.extend([("Beleg-Nr.:", 10, 95, 140, 25), ("88770042/03", 200, 95, 160, 25)])
            original = " ".join(f[0] for f in fields)
            result, changes = scan_ocr.refine(number_image(), tsv(fields), original)
            self.assertEqual(result, "Rechnung 0042/03 Beleg-Nr.: 88770042/03")
            self.assertEqual(len(changes), 1)

    def test_incomplete_fraction_with_slash_requires_printed_digits(self):
        for reading, visible, expected in (("1 1", True, "1/1"), ("1 1", False, ""),
                                            ("2 1", True, ""), ("", True, "")):
            fields = [("Seite:", 10, 30, 65, 26), ("1./", 100, 30, 55, 25)]
            with self.subTest(reading=reading, visible=visible), patch("scan_ocr.read_line", return_value=reading):
                for malformed in ("1./", "/4"):
                    fields[1] = (malformed, *fields[1][1:])
                    text, _ = scan_ocr.refine(counter_image(visible), tsv(fields), "Seite: " + malformed)
                    self.assertEqual(text, "Seite: " + (expected or malformed))
        with patch("scan_ocr.read_line") as reader:
            for value in ("1/2", "3/2", "1/2/3"):
                fields[1] = (value, *fields[1][1:])
                raw = "Seite: " + value
                self.assertEqual(scan_ocr.refine(counter_image(), tsv(fields), raw), (raw, []))
            reader.assert_not_called()

    def test_duplicate_dot_and_barcode_do_not_remove_real_letters(self):
        image = Image.new("L", (600, 800), 255)
        fields = [("i", 25, 30, 8, 8), ("Lieferschein", 10, 30, 180, 34),
                  ("i", 210, 30, 8, 25), ("i", 10, 110, 255, 60)]
        raw = "i Lieferschein i\ni"
        _, changes = scan_ocr.refine(image, tsv(fields), raw)
        self.assertEqual([c.start for c in changes], [0])
        pen = ImageDraw.Draw(image)
        for x in range(10, 260, 8):
            pen.rectangle((x, 110, x + 3, 169), fill=0)
        text, changes = scan_ocr.refine(image, tsv(fields), raw)
        self.assertEqual(text.split(), ["Lieferschein", "i"])
        self.assertEqual([c.start for c in changes], [0, 3])
        stream = b"BT 3 Tr " + b" ".join(op(f[0]) for f in fields) + b" ET"
        out = scan_ocr.corrected_stream(stream, changes)
        self.assertEqual(out.count(op("i")), 1)
        self.assertEqual(out.count(b"[] TJ"), 2)
        self.assertIsNone(scan_ocr.corrected_stream(stream.replace(b"3 Tr", b"0 Tr"), changes))

    @patch("scan_ocr.read_line", return_value="0042/03")
    def test_confirmed_reference_preserves_zeroes_and_updates_pdf(self, reader):
        for label in ("Beleg-Nr.:", "Dokument-Nr.", "Rechnungsnummer:", "Lieferschein-Nr."):
            for value in ("004203", "0042103", "0042703"):
                with self.subTest(label=label, value=value):
                    fields = [(label, 10, 30, 140, 25), (value, 200, 30, 124, 25)]
                    text, changes = scan_ocr.refine(number_image(), tsv(fields), f"{label} {value}")
                    self.assertEqual(text, label + " 0042/03")
                    self.assertEqual(classify(text).reference, "0042/03")
                    self.assertEqual(len(changes), 1)
                    # Dieselbe Zeichenfolge an anderer Stelle unverändert lassen.
                    source = b"BT 3 Tr " + op(label) + op(value) + op(value) + b" ET"
                    stream = scan_ocr.corrected_stream(source, changes)
                    self.assertIn(encoded("0042/03"), stream)
                    self.assertTrue(stream.endswith(op(value) + b" ET"))

    def test_slash_split_across_adjacent_words(self):
        for label, first, last, expected in (("Beleg-Nr.", "0012", "5", "0012/5"),
                                             ("Seite:", "1", "3", "1/3"),
                                             ("Seite:", "3", "1", "")):
            for parts in (("/", last), ("/" + last,)):
                fields = [(label, 10, 30, 140, 25), (first, 200, 30, 60, 25)]
                fields.extend((w, 266 + i * 19, 30, 15, 25) for i, w in enumerate(parts))
                raw = " ".join(w[0] for w in fields)
                text, changes = scan_ocr.refine(number_image(), tsv(fields), raw)
                self.assertEqual(text, label + " " + expected if expected else raw)
                self.assertEqual(bool(changes), bool(expected))

    def test_reference_needs_matching_image_and_second_reading(self):
        for label, raw, has_slash, reread in (
                ("Beleg-Nr.", "004203", False, "0042/03"),
                ("Beleg-Nr.", "004203", True, "0042/08"),
                ("Beleg-Nr.", "004203", True, "004/203"),
                ("Beleg-Nr.", "0042903", True, "0042/03"),
                ("Beleg-Nr.", "004203", True, ""),
                ("Kunden-Nr.", "004203", True, "0042/03"),
                ("Bestell-Nr.", "004203", True, "0042/03")):
            fields = [(label, 10, 30, 140, 25), (raw, 200, 30, 124, 25)]
            text = f"{label} {raw}"
            with self.subTest(label=label, raw=raw, reread=reread), \
                    patch("scan_ocr.read_line", return_value=reread):
                result = scan_ocr.refine(number_image(has_slash), tsv(fields), text)
                self.assertEqual(result, (text, []))

    def test_trailing_slash_needs_two_matching_readings_and_visible_suffix(self):
        fields = [("Beleg-Nr.", 10, 30, 140, 25), ("0042/", 200, 30, 124, 25),
                  ("vom", 385, 30, 45, 25)]
        raw = "Beleg-Nr. 0042/ vom"
        for readings, visible, correct in (
                (["0042/03", "0042/03"], True, True), (["0042/03", "0042/08"], True, False),
                (["0042/3"], True, False), (["0043/03"], True, False), ([], False, False)):
            with self.subTest(readings=readings), patch("scan_ocr.read_line", side_effect=readings):
                text, changes = scan_ocr.refine(number_image(visible), tsv(fields), raw)
                self.assertEqual(text, "Beleg-Nr. 0042/03 vom" if correct else raw)
                self.assertEqual(bool(changes), correct)
                if correct:
                    self.assertEqual(classify(text).reference, "0042/03")
                    stream = b"BT 3 Tr " + b" ".join(op(f[0]) for f in fields) + b" ET"
                    self.assertIn(encoded("0042/03"), scan_ocr.corrected_stream(stream, changes))

    @patch("scan_ocr.read_line", return_value="0042/03")
    def test_reference_uses_physical_row_across_ocr_columns(self, reader):
        fields = [("Rechnung", 10, 30, 95, 25), ("Nr.:", 110, 30, 45, 25),
                  ("Kunden-Nr.", 10, 80, 145, 25), ("004203", 200, 30, 124, 25),
                  ("004203", 200, 80, 124, 25)]
        raw = "Rechnung Nr.:\nKunden-Nr.\n004203\n004203"
        text, changes = scan_ocr.refine(number_image(), tsv(fields), raw)
        self.assertEqual(text, "Rechnung Nr.:\nKunden-Nr.\n0042/03\n004203")
        self.assertEqual(changes[0].start, 3)

    def test_split_titles_keep_adjacent_reference(self):
        for a, b in [("Rech", "nung"), ("Liefe", "rschein")]:
            with self.subTest(a=a):
                fields = [(a, 20, 50, 90, 40), (b, 115, 54, 100, 36),
                          ("34567", 230, 50, 130, 40)]
                text, changes = scan_ocr.refine(counter_image(), tsv(fields), f"{a} {b} 34567")
                self.assertEqual(text, f"{a}{b} 34567")
                self.assertEqual(classify(text).reference, "34567")
                self.assertEqual(len(changes), 1)

    def test_broken_word_requires_confirmation_in_image(self):
        fields = [("|_|efe", 30, 100, 130, 48), ("I'ScheI", 163, 101, 175, 48),
                  ("n", 343, 114, 20, 35)]
        raw = " ".join(w[0] for w in fields)
        for reading in ["Rechnung", "Lieferant", "", "Lieferschein"]:
            with patch("scan_ocr.read_line", return_value=reading):
                text, _ = scan_ocr.refine(counter_image(), tsv(fields), raw)
                self.assertEqual(text, reading if reading == "Lieferschein" else raw)

    @patch("scan_ocr.read_line", return_value="2 3")
    def test_counter_needs_visible_slash(self, reader):
        fields = [("Seite:", 10, 30, 65, 26), ("273", 100, 30, 55, 25)]
        for label in ("171", "273"):
            fields[1] = (label, *fields[1][1:])
            text = "Seite: " + label
            self.assertEqual(scan_ocr.refine(counter_image(False), tsv(fields), text), (text, []))
        reader.assert_not_called()
        text, changes = scan_ocr.refine(counter_image(), tsv(fields), text)
        self.assertEqual(text, "Seite: 2/3")
        self.assertTrue(classify(text).continuation)
        self.assertEqual(len(changes), 1)
        self.assertEqual(scan_ocr.refine(counter_image(), tsv(fields), "Seite: 999"),
                         ("Seite: 999", []))

    def test_counter_across_blocks_and_unreliable_second_pass(self):
        fields = [("Blatt", 10, 30, 65, 26), ("1", 100, 30, 10, 25), ("{A", 122, 30, 33, 25)]
        original = "Blatt 1\n{A"
        for result in ("1 1", "3 2", "0 1", "1 12", "11", ""):
            with patch("scan_ocr.read_line", return_value=result):
                text, _ = scan_ocr.refine(counter_image(), tsv(fields), original)
                self.assertEqual(text, "Blatt 1/1" if result == "1 1" else original)
        with patch("scan_ocr.subprocess.check_output",
                   side_effect=subprocess.TimeoutExpired("tesseract", 12)):
            self.assertEqual(scan_ocr.refine(counter_image(), tsv(fields), original), (original, []))

    def test_pdf_replacement_only_changes_matching_invisible_words(self):
        stream = b"BT 3 Tr " + op("Liefe") + b" 35 0 Td " + op("rschein") + b" 43 0 Td " + op("88") + b" ET"
        fields = [("Liefe", 20, 50, 90, 40), ("rschein", 115, 54, 100, 36)]
        _, changes = scan_ocr.refine(counter_image(), tsv(fields), "Liefe rschein")
        out = scan_ocr.corrected_stream(stream, changes)
        self.assertIn(encoded("Lieferschein"), out)
        self.assertNotIn(encoded("rschein") + b"> ] TJ 43", out)
        self.assertTrue(out.endswith(b" 43 0 Td " + op("88") + b" ET"))
        for other in (stream.replace(b"3 Tr", b"0 Tr"), stream.replace(op("Liefe"), op("Andere"))):
            self.assertIsNone(scan_ocr.corrected_stream(other, changes))
