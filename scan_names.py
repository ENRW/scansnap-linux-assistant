"""Lokale Auswertung des Tesseract-Textes für Stapeltrennung und Dateinamen."""
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date


FOLDERS = {"rechnung": "Rechnungen", "lieferschein": "Lieferscheine"}
TYPES = {"Bons": "Bon", "Rechnungen": "Rechnung", "Lieferscheine": "Lieferschein", "": "Dokument"}
KEYWORD = re.compile(r"\b(" + "|".join(r"\s*".join(word) for word in FOLDERS) + r")\b", re.I)
PAGE = re.compile(
    r"\b(?:seite|page|blatt|s\.)\s*(?:nr\.?)?\s*:?\s*(?P<current>\d{1,4}|[il])"
    r"(?:\s*(?:von|of|v\.|/)\s*(?P<total>\d{1,4}|[il]))?(?![\w/]|[.,]\d)", re.I)
PAGE_ONLY = re.compile(r"[-–( ]*(?P<current>\d{1,3})\s*(?:von|of|/)\s*(?P<total>\d{1,3})[-–) ]*", re.I)
PAGE_LINK = re.compile(r"\b(?:siehe|vgl|beachte\w*|verweis|laut|auf|ab|bis|von|wie|aus|folgt)\b", re.I)
CONTINUATION = re.compile(r"^(?:\S+\s*[-:]\s*)?fortsetzung\b(?!\s+(?:folgt|auf))", re.I)
NUMBER = r"\s*\.?\s*-?\s*(?:nr\.?|nummer|no\.?|#)(?![a-z])"
LABELS = {
    "Rechnungen": re.compile(r"\b(?:rechnung(?:s)?|rechn|rg|re)" + NUMBER, re.I),
    "Lieferscheine": re.compile(r"\b(?:lieferschein(?:s)?|liefersch|ls)" + NUMBER, re.I),
}
GENERIC = re.compile(r"\b(?:beleg|dokument)" + NUMBER, re.I)
OCR_TITLE = {
    "Lieferscheine": re.compile(r"\bl[il1]efe\s*rsche(?:[il1]n|m)\b", re.I),
    "Rechnungen": re.compile(r"\brechnun[qg]\b", re.I),
}
REFERENCE_LINK = re.compile(
    r"\b(?:siehe|vgl|gemäß|gemäss|nach|laut|bezug|betrifft|zu|zur|zum|für|aus|"
    r"verweis|bezieht|entspricht|begleichen|nennen|angeben)\b", re.I)
COLUMN = re.compile(
    r"\b(?:rechnung(?:s)?|rechn|rg|re|lieferschein(?:s)?|liefersch|ls|kunde[n]?|kd|"
    r"bestell|auftrag[s]?|beleg)" + NUMBER +
    r"|\b(?:rechnungs|lieferschein|liefer|bestell|beleg)?datum\b", re.I)
MONTHS = "jan feb mär apr mai jun jul aug sep okt nov dez".split()
DATES = re.compile(
    r"(?<![\w./-])(?:(?P<iso>(?:19|20)\d{2})[-/.](?P<im>\d{1,2})[-/.](?P<id>\d{1,2})"
    r"|(?P<day>\d{1,2})\s*(?:(?P<sep>[./-])\s*(?P<month>\d{1,2})\s*(?P=sep)"
    r"|\.?\s+(?P<word>Jan(?:uar)?|Feb(?:ruar)?|März?|April|Apr|Mai|Juni?|Juli?|Aug(?:ust)?|"
    r"Sept?(?:ember)?|Okt(?:ober)?|Nov(?:ember)?|Dez(?:ember)?)\.?)\s*"
    r"(?P<year>(?:19|20)\d{2}|\d{2}))(?!\w)", re.I)


def lines_of(text):
    text = unicodedata.normalize("NFKC", text).translate(str.maketrans("‐‑–—−", "-----"))
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def read_number(value):
    """Großschreibung, Präfixe, führende Nullen und Buchstaben am Ende behalten."""
    value = value.lstrip(" #:=.-")
    value = re.sub(r"(?<=\w)\s*([/-])\s*(?=\w)", r"\1", value)
    if DATES.match(value):
        return ""
    match = re.match(r"(?:([A-Za-z]{1,6})\s+(?=\d))?([A-Za-z0-9][A-Za-z0-9._/-]*)", value)
    if not match:
        return ""
    prefix, token = match.groups()
    if prefix and prefix.casefold() not in ("re", "rg", "ls", "inv", "nr", "rn", "r"):
        return ""
    token = token.rstrip("._-/")
    if not re.search(r"\d", token):
        return ""
    return f"{prefix}-{token}" if prefix and prefix.lower() != "nr" else token


def labelled_number(lines, label):
    for i, line in enumerate(lines):
        match = label.search(line)
        if not match or REFERENCE_LINK.search(line[:match.start()]):
            continue
        value = line[match.end():].lstrip(" #:=.-")
        if i + 1 < len(lines):
            # Tabellenkopf mit nebeneinanderliegenden Kunden- und Belegnummern.
            columns = list(COLUMN.finditer(line))
            if len(columns) > 1 and not re.search(r"\d", line):
                values = lines[i + 1].split()
                col = next((j for j, field in enumerate(columns)
                            if field.start() == match.start()), None)
                if col is None or len(values) != len(columns):
                    continue
                value = values[col]
            elif not value:
                # Manche OCR-Blöcke enthalten zuerst die Spalte der Feldnamen
                # und danach die Werte. Nur das erste Feld darf sie zuordnen.
                if i and lines[i - 1].endswith(":") and COLUMN.search(lines[i - 1]):
                    continue
                for n, following in enumerate(lines[i + 1:i + 13]):
                    if not re.fullmatch(r"[\w .-]{2,32}:", following):
                        value = following
                        if n >= 2 and not read_number(value):
                            # Fremde Spalte zwischen Feldnamen und Werteblock.
                            for row in lines[i + n + 2:i + 13]:
                                if re.match(r"^[\w./-]+\s+vom\s+\d", row, re.I):
                                    value = row
                                    break
                        break
        number = read_number(value)
        if number:
            return number
    return ""


@dataclass(frozen=True)
class Title:
    folder: str = ""
    heading: bool = False
    reference: str = ""
    continuation: bool = False
    page_number: int = 0
    total_pages: int = 0


def page_counter(lines):
    """Seitenzähler auch ohne Dokumenttitel auswerten. Verweise im Satz übergehen."""
    best = (0, 0)
    for i, line in enumerate(lines):
        match = PAGE.search(line)
        if match:
            if PAGE_LINK.search(line[:match.start()]):
                continue
        elif i < 4 or i >= len(lines) - 4:
            # Nur freistehende Brüche am Seitenrand, keine Artikelnummern im Text.
            match = PAGE_ONLY.fullmatch(line)
            if i and any(label.search(lines[i - 1]) for label in (*LABELS.values(), GENERIC)):
                continue
        if not match:
            continue
        def value(part):
            return 1 if part and part.casefold() in ("i", "l") else int(part or 0)
        current, total = value(match["current"]), value(match["total"])
        if not current or (match["total"] and total < current) or (not total and current > 99):
            continue
        if total:
            return current, total
        if not best[0]:
            best = current, 0
    return best


def classify(text):
    """Eine Überschrift hat Vorrang vor Verweisen im Fließtext."""
    lines = lines_of(text)
    page, total = page_counter(lines)
    continued = page > 1 or (not page and any(CONTINUATION.search(line) for line in lines))
    def title(folder, heading=False, reference=""):
        return Title(folder, heading, reference, continued, page, total)

    # Der Briefkopf kann als mehrere aufeinanderfolgende Spalten gelesen werden.
    header = lines[:40]
    generic = labelled_number(header, GENERIC)
    fallback = ""
    headings = []
    for index, line in enumerate(lines):
        match = KEYWORD.search(line)
        if not match:
            continue
        folder = FOLDERS["".join(match[1].split()).casefold()]
        fallback = fallback or folder
        before = line[:match.start()].strip(" #*:-").casefold()
        after = line[match.end():].strip(" #*:-")
        if index >= len(header) or REFERENCE_LINK.search(before):
            continue
        inline = before not in ("", "ihre", "ihr", "original", "kopie", "storno")
        if inline and not generic:
            continue
        bare = re.sub(r"^(?:nr\.?|nummer|no\.?)\s*[-:#]?\s*", "", after, flags=re.I)
        number = read_number(bare)
        if after and not number and not re.match(r"(nr\b|nummer\b|vom\b|seite\b|für\b|zu\b|\d)", after, re.I):
            continue
        # Eine Jahres-/Formularkennung der Überschrift kann auf allen Belegen
        # gleich sein. Beschriftete Nummern sind dann verlässlicher.
        if generic and (inline or (after == bare and re.fullmatch(r"[\d/]+", number))):
            number = labelled_number(header, LABELS[folder]) or generic
        number = number or labelled_number(header, LABELS[folder])
        if not number and not bare.strip() and index + 1 < len(lines):
            following = lines[index + 1]
            marker = re.match(NUMBER, following, re.I)
            if marker or (not PAGE_ONLY.fullmatch(following) and
                          re.fullmatch(r"(?:[a-z]{1,6}\s+)?[\w./-]+", following, re.I)):
                number = read_number(following[marker.end():] if marker else following)
        # Eine eigenständige Überschrift hat Vorrang vor Nummern anderer Belege.
        headings.append(((not inline, not after), title(folder, True, number or generic)))
    if headings:
        return max(headings, key=lambda item: item[0])[1]
    # Auch ein beschriftetes Feld neben Datum oder Kundennummer kann ein Dokument beginnen.
    for folder, label in LABELS.items():
        number = labelled_number(header, label)
        if number:
            return title(folder, True, number)
    if generic:
        # OCR-Verwechslungen I/l/1 und rn/m nur mit einem zweiten Belegmerkmal.
        for folder, pattern in OCR_TITLE.items():
            if any(pattern.search(line) and not REFERENCE_LINK.search(line) for line in header):
                return title(folder, True, generic)
    return title(fallback, reference=generic)


def needs_header_check(title, text):
    """Ein mehrspaltiges Nummernfeld kann im OCR-Text hinter den Werten stehen."""
    lines = lines_of(text)
    header = lines[:54]
    if not any(GENERIC.search(line) for line in header):
        # Bei vertauschten Spalten kann der gesamte Briefkopf zuletzt kommen.
        # Nur eine zweite Lesung des oberen Bildteils darf ihn bestätigen.
        return bool(title.folder and not title.heading and not title.reference
                    and any(GENERIC.search(line) for line in lines[54:]))
    return (not title.heading or not title.reference or title.reference.isdigit()
            or not labelled_number(header[:40], GENERIC))


def agrees_with_short_number(title, other, text):
    """Die Langform muss auch im ersten Durchlauf beim Belegdatum stehen."""
    rows = lines_of(text)[:54]
    ref = other.reference
    if not (re.fullmatch(r"\d{5,}/\d+", ref)
            and any(re.match(re.escape(ref) + r"\s+vom\s+\d", row, re.I) for row in rows)):
        return False
    # Der Schrägstrich der Kurznummer kann wie eine 1 aussehen.
    if re.fullmatch(r"\d{6,}", title.reference):
        return len(title.reference) < len(ref) and ref.replace("/", "1").endswith(title.reference)
    # Bei spaltenweiser OCR rutscht bisweilen eine einzelne Ziffer unter
    # das leere Nummernfeld. Dann zusätzlich die Überschrift abgleichen.
    if not (re.fullmatch(r"\d{1,2}", title.reference)
            and any(row == title.reference and (field := GENERIC.search(previous))
                    and not previous[field.end():].strip(" #:=.-")
                    for previous, row in zip(rows, rows[1:]))):
        return False
    for row in rows:
        heading = KEYWORD.match(row)
        if heading and FOLDERS["".join(heading[1].split()).casefold()] == other.folder:
            short = row[heading.end():].strip(" #:=.-")
            if re.fullmatch(r"\d{4,}/\d+", short) and ref.endswith(short):
                return True
    return False


def confirm_header(title, header, text=""):
    """Nur eine durch das beschriftete Feld bestätigte Nummer übernehmen."""
    other = classify(header)
    if (not other.heading or not other.reference or
            other.reference != labelled_number(lines_of(header), GENERIC) or
            (title.folder and title.folder != other.folder)):
        return title
    # Bei einer Kurznummer im Titel oder einem fehlenden Schrägstrich müssen
    # die erkannten Ziffern mit dem vollständigen Nummernfeld übereinstimmen.
    before = title.reference.replace("/", "").casefold()
    full = other.reference.replace("/", "").casefold()
    if (before and before != full and not (len(before) >= 4 and full.endswith(before))
            and not agrees_with_short_number(title, other, text)):
        return title
    return replace(title, folder=other.folder, heading=True, reference=other.reference)


def parse_date(match):
    if match["iso"]:
        return date(int(match["iso"]), int(match["im"]), int(match["id"]))
    year = int(match["year"])
    if year < 100:
        year += 2000 if year < 70 else 1900
    month = MONTHS.index(match["word"][:3].casefold()) + 1 if match["word"] else int(match["month"])
    return date(year, month, int(match["day"]))


DATE_LABEL = {
    "Rechnungen": r"rechnung(?:s?[- ]?datum|\s+vom)?|fakturadatum",
    "Lieferscheine": r"lieferschein(?:s?[- ]?datum|\s+vom)?",
    "Bons": r"kaufdatum|verkaufsdatum|bondatum|transaktionsdatum",
}
UNRELATED = re.compile(
    r"\b(?:zahlbar|zahlung|fällig|faellig|geburt|bestell|auftrag|leistungs|liefer|rechnung|"
    r"lieferschein|versand|gültig|skonto|buchung|wertstellung|mahn|abhol|frist|zeitraum)\w*", re.I)


def issue_date(pages, folder, reference=""):
    """Vorrang für das Datum des Belegs, danach für wiederholte Datumsangaben."""
    specific = DATE_LABEL.get(folder, r"(?!)")
    # Bei getrennt erkannten Spalten steht der Wert auch allein auf einer
    # Zeile. Nur die Nummer dieses Belegs darf sein Datum kennzeichnen.
    dated_ref = None
    if reference and folder in LABELS:
        dated_ref = re.compile(
            rf"(?:^|(?:{GENERIC.pattern}|{LABELS[folder].pattern})\s*[:#=-]?\s*)"
            rf"{re.escape(reference)}\s+vom$", re.I)
    dates = {}
    frequency = Counter()
    for page in pages:
        for i, line in enumerate(page):
            for m in DATES.finditer(line):
                try:
                    value = parse_date(m)
                except ValueError:
                    continue
                prefix = line[:m.start()].rstrip(" :.-").casefold()
                if not prefix and i and re.fullmatch(r"[\w -]*datum[: ]*", page[i - 1], re.I):
                    prefix = page[i - 1].rstrip(" :.-").casefold()
                if re.search(r"\b(?:" + specific + r")$", prefix):
                    score = 5
                elif dated_ref and dated_ref.search(prefix):
                    score = 4
                elif re.search(r"\b(?:belegdatum|ausstellungsdatum|dokumentdatum|kassendatum)$", prefix):
                    score = 4
                elif (re.search(r"\b(?:datum|date)$", prefix)
                      and not re.search(r"(?:liefer|bestell|auftrag|fälligkeits|leistungs)[ -]datum$", prefix)):
                    score = 3
                elif folder == "Lieferscheine" and prefix.endswith("lieferdatum"):
                    score = 2
                elif UNRELATED.search(prefix) or re.search(r"\b(?:bis|iban|nr|nummer|kunden[- ]?nr)$", prefix):
                    continue
                else:
                    score = 1
                frequency[value] += 1
                dates[value] = max(score, dates.get(value, 0))
    return max(dates, key=lambda d: (dates[d], frequency[d]), default=None)


LEGAL = re.compile(
    r"\b(?:(?:GmbH|AG|UG|SE)\s*(?:&|und)\s*Co\.?\s*(?:KG(?:aA)?|OHG)|"
    r"UG\s*\(haftungsbeschränkt\)|(?:GmbH|mbH|AG|SE|KG(?:aA)?|OHG|GbR|UG|eG|Ltd|Inc|"
    r"e\.\s?[KV]|B\.V)\b)", re.I)
ISSUER = re.compile(
    r"^(?:absender|lieferant|verkäufer|händler|versender|aussteller|rechnungs(?:aus)?steller|"
    r"auftragnehmer|leistungserbringer|rechnung von|lieferung von|seller|supplier)\s*(?:[:\-]\s*|$)", re.I)
RECIPIENT = re.compile(
    r"^(?:an\b|herr[n]?\b|frau\b|familie\b|firma\b|kunde\b|empfänger|besteller\b|auftraggeber|"
    r"rechnung(?:s[- ]?(?:adresse|anschrift|empfänger)| an\b)|liefer(?:adresse|anschrift|ung an\b)|"
    r"versand(?:adresse| an\b)|warenempfänger|z\.\s*h|bill to|ship to)", re.I)
POSTAL = re.compile(r"(?:\b\d{5}\s+\D|(?:str\.|straße|strasse|weg|platz|gasse|ring)\s+\d)", re.I)
NON_NAME = re.compile(
    r"(?:\b(?:datum|beleg|kunden?[- ]?nr|kassenbon|quittung|kopie|seite|kontakt|anschrift|"
    r"bestellung|angebot|vielen dank|willkommen|tel|telefon|fax|mobil|ust|steuer|iban|bic|bank|"
    r"postfach|summe|eur|artikel|zahlart|unterschrift|original|fortsetzung|www)\b|"
    r"rechnung|lieferschein|str(?:asse|aße|\.)|[@:=]|\d{5,})", re.I)
WEB = re.compile(r"\bwww\s*\.\s*([\w-]+)\s*\.\s*[a-z]{2,}\b", re.I)
CONTACT = re.compile(r"\b(?:info|kontakt|office|service)@([\w-]+)\.[a-z]{2,}\b", re.I)


def sender_candidates(lines, receipt):
    """Absenderhinweise aus Kopf, Absenderzeile und Firmenwebseite gewichten."""
    sites = {s.casefold() for s in WEB.findall(" ".join(lines))}
    domains = {s.replace("-", "") for s in sites}
    # Zwei Schreibweisen derselben Kurzmarke, z. B. www.abc.de und www.a-b-c.de.
    if not receipt and len(domains) == 1:
        brand = next(iter(domains))
        if brand.isalpha() and 2 <= len(brand) <= 5:
            if len(sites) > 1:
                yield 8, brand.upper()
            else:
                # Die zweite Schreibweise kann auch in der Kontaktadresse
                # im Firmenfuß stehen. Zusätzlich die gedruckte Kurzmarke
                # und einen Firmenzusatz verlangen.
                footer = " ".join(lines[-10:])
                contacts = {s.casefold() for s in CONTACT.findall(footer)}
                if (len(contacts) == 1 and contacts != sites
                        and next(iter(contacts)).replace("-", "") == brand
                        and LEGAL.search(footer)
                        and re.search(rf"\b{re.escape(brand.upper())}\b", footer)):
                    yield 6, brand.upper()
    recipient = False
    for i, original in enumerate(lines):
        label = ISSUER.match(original)
        if RECIPIENT.match(original):
            recipient = True
        if not label and (i >= 18 or recipient):
            continue
        line = original
        following = lines[i + 1] if i + 1 < len(lines) else ""
        if label:
            line = line[label.end():] or following
            if RECIPIENT.match(line):
                continue
        elif not receipt and KEYWORD.search(line):
            # Der Adressat kann mit der Überschrift in einer Zeile stehen.
            recipient = True
            continue
        elif not receipt and POSTAL.search(following):
            # Ein unbeschrifteter mehrzeiliger Anschriftenblock ist mehrdeutig.
            continue
        line = re.split(r"[|•·;]|\s+-\s+", line, maxsplit=1)[0].strip("*# -.,")
        legal = LEGAL.search(line)
        if legal:
            if not line[:legal.start()].strip():
                continue
            line = line[:legal.end()]
        if not 2 <= len(line) <= 100 or NON_NAME.search(line) or sum(c.isalpha() for c in line) < 2:
            continue
        # Eine Domain im Kopf bestätigt einen in mehreren Wörtern gedruckten
        # Handelsnamen. Abweichende OCR des Bildlogos erhält weniger Gewicht.
        words = line.split()
        for n in range(1, min(4, len(words)) + 1):
            brand = "".join(words[:n])
            if brand.casefold().replace("-", "") in domains:
                if n > 1:
                    brand = "".join(w.capitalize() if w.isupper() else w for w in words[:n])
                yield 9, brand
        if label:
            yield 12, line
        elif legal and (i < 3 or receipt or POSTAL.search(original)):
            yield 10 if POSTAL.search(original) else 7, line
        elif i < 2 and len(words) <= 6 and not any(c.isdigit() for c in line):
            if receipt or re.match(r"^(?:rechnung|lieferschein)\b", following, re.I):
                yield 4 if i == 0 else 3, line


def sender(pages, receipt):
    """Bei widersprüchlichen gleichwertigen Absenderangaben keinen Namen raten."""
    best = 0
    choices = {}
    for page in pages:
        for score, value in sender_candidates(page, receipt):
            if score > best:
                choices.clear()
                best = score
            if score == best:
                choices.setdefault(value.casefold(), value)
    return next(iter(choices.values())) if len(choices) == 1 else ""


def safe_part(value, limit):
    """Nur einzelne Dateinamensbestandteile, auch bei fremden OCR-Daten."""
    value = unicodedata.normalize("NFKC", value).replace("&", " und ")
    value = re.sub(r"[/\\]+", "-", value)
    value = re.sub(r"[^\w.-]+", "_", value)
    value = re.sub(r"_+", "_", re.sub(r"\.{2,}", "-", value))
    return value.encode("utf-8")[:limit].decode("utf-8", "ignore").strip("._-")


def document_stem(title, texts, scan_stem):
    pages = [lines_of(text) for text in texts]
    folder = title.folder
    issued = issue_date(pages, folder, title.reference)
    scanned = re.match(r"Scan_(\d{4}-\d\d-\d\d)_", scan_stem)
    day = issued.isoformat() if issued else (scanned[1] if scanned else date.today().isoformat())
    seller = sender(pages, folder == "Bons")
    parts = [day, safe_part(seller, 110) or "Unbekannt", TYPES[folder]]
    if folder in LABELS:
        lines = [line for page in pages for line in page]
        ref = title.reference or labelled_number(lines, LABELS[folder]) or labelled_number(lines, GENERIC)
        parts.append(safe_part(ref, 72) or "ohne-Nr")
    return "_".join(parts)
