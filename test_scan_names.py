"""Erkennung von Dokumentdaten mit erfundenen OCR-Beispielen."""
import unittest

from scan_names import Title, classify, confirm_header, document_stem, needs_header_check, safe_part

SCAN = "Scan_2026-12-26_10-02-00"


def name(text, *continuations, receipt=False):
    title = Title("Bons") if receipt else classify(text)
    return document_stem(title, [text, *continuations], SCAN)


class NameTest(unittest.TestCase):
    def test_header_read_last_in_ocr_column_order(self):
        body = "Artikel\n" * 60
        header = "Lieferschein 4321/2\nBeleg-Nr.: 98764321/2 vom 10.02.2026"
        source = body + header
        title = classify(source)
        self.assertFalse(title.heading)
        self.assertTrue(needs_header_check(title, source))
        self.assertEqual(confirm_header(title, header, source).reference, "98764321/2")
        self.assertEqual(confirm_header(title, body, source), title)
        self.assertEqual(confirm_header(title, header.replace("Lieferschein", "Rechnung"), source), title)
        for text in (body + "siehe Lieferschein", body + "Beleg-Nr.: 1234", "Rechnung 8877\n" + source):
            self.assertFalse(needs_header_check(classify(text), text))

    def test_isolated_digit_under_label_requires_three_agreeing_fields(self):
        text = "Beleg-Nr.:\n1\nSeite: 1/1\nLieferschein 4321/2\n98764321/2 vom 10.02.2026"
        header = "Lieferschein 4321/2\nBeleg-Nr.: 98764321/2 vom 10.02.2026"
        initial = classify(text)
        self.assertEqual(initial.reference, "1")
        self.assertEqual(confirm_header(initial, header, text).reference, "98764321/2")
        for bad in (text.replace("Lieferschein 4321/2", "Lieferschein 4321/3"),
                    text.replace("98764321", "99884321"), text.replace(":\n1", ": 1"),
                    text.replace("Lieferschein", "Rechnung")):
            self.assertEqual(confirm_header(initial, header, bad), initial)

    def test_short_number_with_slash_read_as_one_needs_both_readings(self):
        source = "Beleg-Nr.:\nKunden-Nr.: 9\nLieferschein 432112\n98764321/2 vom 10.02.2026"
        header = "Lieferschein 4321/2\nBeleg-Nr.: 98764321/2 vom 10.02.2026"
        initial = classify(source)
        self.assertEqual(initial.reference, "432112")
        self.assertEqual(confirm_header(initial, header, source).reference, "98764321/2")
        for bad in (source.replace("/2", "/3"), source.replace("vom", "bis"), ""):
            self.assertEqual(confirm_header(initial, header, bad), initial)
        other = classify("Lieferschein 432113")
        self.assertEqual(confirm_header(other, header, source), other)

    def test_issue_date_next_to_matching_reference(self):
        first = "15.03.2026 10:11:12\nLieferschein 4321/2\nBeleg-Nr.: 98764321/2 vom 02.04.2026"
        self.assertTrue(name(first, "Nächste Warenlieferung 15.03.2026").startswith("2026-04-02_"))
        self.assertTrue(name(first + "\nLieferscheindatum 03.04.2026").startswith("2026-04-03_"))
        self.assertTrue(name("Rechnung Nr. 12345\nDruck 07.11.2026\n12345 vom 09.11.2026")
                        .startswith("2026-11-09_"))
        self.assertTrue(name("Rechnung Nr. 12345\n07.11.2026\nBeleg-Nr. 98765 vom 08.11.2026")
                        .startswith("2026-11-07_"))

    def test_company_footer_confirms_short_brand(self):
        doc = ("Lieferschein 512\nEmpfänger: Kunde GmbH\nwww.abc.de\n"
               "ABC Handel GmbH\nE-Mail: info@a-b-c.de")
        self.assertIn("_ABC_", name(doc))
        for bad in ("ABC", "GmbH", "info@", "www.abc.de", "a-b-c.de"):
            self.assertIn("_Unbekannt_", name(doc.replace(bad, "")))
        self.assertIn("_Unbekannt_", name(doc + "\nwww.andere.de"))
        self.assertIn("_Sender_AG_", name(doc + "\nAbsender: Sender AG"))

    def test_header_check_requires_agreeing_reference(self):
        header = "Lieferschein 4321/2\nBeleg-Nr.: 98764321/2 vom 10.02.2026"
        for source in ("Lieferschein 4321/2\nBeleg-Nr.:\nKunden-Nr.: 9",
                       "Lieferschein 4321/2\nBeleg-Nr.: 987643212",
                       "Unleserlich\nBeleg-Nr.: 98764321/2"):
            initial = classify(source)
            self.assertTrue(needs_header_check(initial, source))
            confirmed = confirm_header(initial, header)
            self.assertEqual(confirmed.folder, "Lieferscheine")
            self.assertEqual(confirmed.reference, "98764321/2")
        for source in ("Rechnung 4321/2", "Lieferschein 4321/3", "Lieferschein Nr. 4711"):
            initial = classify(source)
            self.assertEqual(confirm_header(initial, header), initial)
        self.assertFalse(needs_header_check(classify(header), header))

    def test_receipt_merchant_and_purchase_date(self):
        text = ("BlumenxWelt\nBLUMEN WELT FILIALE ALTSTADT\nwww . blumenwelt .de\n"
                "Datum: 04.0\nStartdatum: 04.03.2026 10:30\nEnddatum: 04.03.2026\n"
                "Rechnung Nr. 452\nAngebot bis 25.03.2026")
        self.assertEqual(name(text, receipt=True), "2026-03-04_BlumenWelt_Bon")

    def test_invoice_ignores_delivery_reference_and_recipient(self):
        text = ("Büromöbel König GmbH & Co. KG · Marktweg 11\nRechnungsanschrift\n"
                "Kundenfirma GmbH\nRechnung\nKundennummer: 111\nBestellnummer 48\n"
                "Lieferschein-Nr.: LS-12345\nLieferdatum: 01.02.2026\n"
                "Rechnungs-Nr. RE-2026/0035-B\nRechnungsdatum: 4. Februar 2026\n"
                "Zahlbar bis 28.02.2026")
        self.assertEqual(name(text), "2026-02-04_Büromöbel_König_GmbH_und_Co._KG_Rechnung_RE-2026-0035-B")

    def test_delivery_note_ignores_invoice_reference_and_customer(self):
        text = ("Empfänger:\nEmpfang GmbH\nLieferant: Wald & Wiese e.K.\n"
                "Lieferschein LS-2025/0017b\nRechnungsnummer 3399\nRechnungsdatum: 15.01.2026\n"
                "Lieferscheindatum 2025-12-28\nLieferdatum 05.01.2026")
        self.assertEqual(name(text), "2025-12-28_Wald_und_Wiese_e.K_Lieferschein_LS-2025-0017b")

    def test_separate_fields_and_continuation(self):
        self.assertEqual(name("Muster AG\nR E C H N U N G\nBestelldatum: 15.05.26",
                              "Seite 2 von 2\nRechnungsnummer:\nAB-0007/x\nRechnungsdatum\n18.05.26"),
                         "2026-05-18_Muster_AG_Rechnung_AB-0007-x")
        self.assertEqual(name("Baumarkt GmbH\nLieferschein\nLS-Nr.: 003/54\nDatum 2.8.25"),
                         "2025-08-02_Baumarkt_GmbH_Lieferschein_003-54")
        self.assertEqual(name("Werkstatt Meyer\nRechnung\nNr. 001122\nDatum: 7. März 2026"),
                         "2026-03-07_Werkstatt_Meyer_Rechnung_001122")

    def test_table_column_and_mixed_references(self):
        self.assertEqual(name("Einkauf AG\nRechnung\nKundennr. Rechnungsnummer Datum\n"
                              "71234 R-0058 25.11.2026\nLieferschein-Nr. LS-010"),
                         "2026-11-25_Einkauf_AG_Rechnung_R-0058")
        self.assertEqual(name("Einkauf AG\nLieferschein\nLieferdatum Kunden-Nr. LS-Nr.\n"
                              "21.11.2026 77854 LS-0018"),
                         "2026-11-21_Einkauf_AG_Lieferschein_LS-0018")
        self.assertEqual(name("Einkauf AG\nRechnung\n12345 Musterstadt\nDatum: 09.09.26"),
                         "2026-09-09_Einkauf_AG_Rechnung_ohne-Nr")

    def test_date_in_heading_is_not_a_reference(self):
        self.assertEqual(name("Aussteller: Blaupunkt Handel\nRechnung vom 15.03.2024\nKundennr. 2255"),
                         "2024-03-15_Blaupunkt_Handel_Rechnung_ohne-Nr")
        self.assertEqual(name("Eine Firma GmbH\nRechnung 15.03.2024\nKunden-Nr. 44126"),
                         "2024-03-15_Eine_Firma_GmbH_Rechnung_ohne-Nr")

    def test_missing_fields_and_invalid_date(self):
        self.assertEqual(name(""), "2026-12-26_Unbekannt_Dokument")
        self.assertEqual(name("Kassenbon\nDatum: 31.02.2026\nIBAN: DE001234", receipt=True),
                         "2026-12-26_Unbekannt_Bon")
        self.assertEqual(name("Rechnung\nKunden-Nr. 221113\nLieferdatum: 03.02.2026\n"
                              "Zahlbar bis 03.03.2026\nUSt-IdNr. DE999"),
                         "2026-12-26_Unbekannt_Rechnung_ohne-Nr")

    def test_formatted_numbers(self):
        for label in ("Rechnungsnummer", "Rechnung Nr.", "Rechnungs-Nr.", "Rechnungsnr.",
                      "Rechn.-Nr.", "RG-Nr.", "RE-Nr."):
            with self.subTest(label=label):
                self.assertEqual(name(f"Test GmbH\nRechnung\n{label}: RE-0001/09A\nDatum: 31.12.25"),
                                 "2025-12-31_Test_GmbH_Rechnung_RE-0001-09A")
        for label in ("Lieferscheinnummer", "Lieferschein Nr.", "Lieferschein-Nr.",
                      "Lieferscheinnr.", "LS-Nr."):
            with self.subTest(label=label):
                self.assertEqual(name(f"Test GmbH\nLieferschein\n{label}: a-005z\nDatum: 31.12.25"),
                                 "2025-12-31_Test_GmbH_Lieferschein_a-005z")

    def test_ordinary_documents_and_no_wrong_address(self):
        self.assertEqual(name("Feldmann GmbH\nBestätigung\nDatum: 01.02.2025"),
                         "2025-02-01_Feldmann_GmbH_Dokument")
        self.assertEqual(name("Rechnung Nr.: 007\nEmpfänger:\nKunde GmbH\nRechnungsdatum 11.03.2025"),
                         "2025-03-11_Unbekannt_Rechnung_007")

    def test_unicode_and_path_separators(self):
        raw = "../../Ää Öö/???<>*:\\\x00\n" + "ß" * 500
        part = safe_part(raw, 110)
        self.assertLessEqual(len(part.encode()), 110)
        self.assertIn("Ää_Öö", part)
        self.assertNotRegex(part, r'[/\\\x00\n:<>*?]|\.\.|^\.')
        self.assertLess(len(name(f'Firma: {"Ö"*90}\nRechnung Nr. {"1"*120}').encode()), 240)

    def test_sender_versus_address_block(self):
        for marker in ("Firma", "Empfänger", "Versand an", "Bill to", "Rechnungsempfänger",
                       "Auftraggeber", "Lieferanschrift", "Rechnung an"):
            text = f"{marker}:\nFremde GmbH\nHafenweg 4\n12345 Hafen\nRechnung Nr. R7"
            with self.subTest(marker=marker):
                self.assertIn("_Unbekannt_", name(text))
                self.assertIn("_Sender_AG_", name(text, "Rechnungssteller:\nSender AG"))
        self.assertIn("_Unbekannt_", name("Fremde AG\nBergweg 17\n12345 Ort\nRechnung Nr. R9"))
        self.assertIn("_Unbekannt_", name("Rot AG\nBlau GmbH\nRechnung 42"))
        self.assertIn("_Unbekannt_", name("Absender: Rot AG\nLieferant: Blau KG\nRechnung 42"))
        self.assertIn("_Sender_AG_", name("Rot AG\nRechnung 45", "Seite 2\nAbsender: Sender AG"))

    def test_multicolumn_header(self):
        text = ("Firma 03.10.2026 Seite: 1/3\nKundenhandel GmbH Lieferschein 2026/1\n"
                "12345 Hafen Beleg-Nr.: 00099872/3 vom 03.10.2026\nKunden-Nr.: 111222\n"
                "www.xyz.de   www.x-y-z.de")
        self.assertEqual(name(text), "2026-10-03_XYZ_Lieferschein_00099872-3")
        self.assertEqual(classify(text).total_pages, 3)
        self.assertEqual(classify(text.replace("Lieferschein", "Lleferscheln")).folder,
                         "Lieferscheine")
        self.assertEqual(classify("Lieferschein 2026/1\nBeleg-Nr.:\nKunden-Nr.:\nTelefon:\n"
                                  "000078/3 vom 03.10.2026\n111222").reference, "000078/3")
        self.assertEqual(classify("Rechnung\nBeleg-Nr.:\nKunden-Nr.: 234").reference, "")
        self.assertEqual(classify("Rechnung Nr. 703\nBeleg-Nr. 9876").reference, "703")

    def test_page_counters_and_references(self):
        for text, expected in (("Blatt 2 von 3", (2, 3)), ("Seite: 1/4", (1, 4)),
                               ("Page 2 of 7", (2, 7)), ("S. 1", (1, 0)),
                               ("Artikel\n- 2 / 4 -", (2, 4)), ("Siehe Seite 1 von 3", (0, 0)),
                               ("Seite: 213", (0, 0)), ("LS-Nr.\n1/9", (0, 0)),
                               ("Rechnungsdatum: 1/2/2026", (0, 0))):
            with self.subTest(text=text):
                title = classify(text)
                self.assertEqual((title.page_number, title.total_pages), expected)
        for text in ("Siehe Rechnung Nr. R22", "gemäß Lieferschein-Nr. 54", "laut Beleg-Nr. 18"):
            self.assertFalse(classify(text).heading)
            self.assertFalse(classify(text).reference)


if __name__ == "__main__":
    unittest.main()
