"""Lokale Auswertung des Tesseract-Textes für Stapeltrennung und Dateinamen."""
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import date


FOLDERS = {"rechnung": "Rechnungen", "lieferschein": "Lieferscheine"}
TYPES = {"Bons": "Bon", "Rechnungen": "Rechnung", "Lieferscheine": "Lieferschein", "": "Dokument"}
KEYWORD = re.compile(r"\b(" + "|".join(r"\s*".join(word) for word in FOLDERS) + r")\b", re.I)
CONTINUATION = re.compile(r"\b(?:seite|page|blatt)\s*:?\s*0*(?:[2-9]|[1-9]\d+)\b|\bfortsetzung\b", re.I)
NUMBER = r"\s*\.?\s*-?\s*(?:nr\.?|nummer|no\.?|#)(?![a-z])"
LABELS = {
    "Rechnungen": re.compile(r"\b(?:rechnung(?:s)?|rechn|rg|re)" + NUMBER, re.I),
    "Lieferscheine": re.compile(r"\b(?:lieferschein(?:s)?|liefersch|ls)" + NUMBER, re.I),
}
GENERIC = re.compile(r"^(?:beleg|dokument)" + NUMBER, re.I)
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
        if not match:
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
                value = lines[i + 1]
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


def classify(text):
    """Eine Überschrift hat Vorrang vor Verweisen im Fließtext."""
    lines = lines_of(text)
    continued = bool(CONTINUATION.search(text))
    fallback = ""
    for index, line in enumerate(lines):
        match = KEYWORD.search(line)
        if not match:
            continue
        folder = FOLDERS["".join(match[1].split()).casefold()]
        fallback = fallback or folder
        before = line[:match.start()].strip(" #*:-").casefold()
        after = line[match.end():].strip(" #*:-")
        if index >= 24 or before not in ("", "ihre", "ihr", "original", "kopie", "storno"):
            continue
        bare = re.sub(r"^(?:nr\.?|nummer|no\.?)\s*[-:#]?\s*", "", after, flags=re.I)
        number = read_number(bare)
        if after and not number and not re.match(r"(nr\b|nummer\b|vom\b|seite\b|für\b|zu\b|\d)", after, re.I):
            continue
        number = number or labelled_number(lines, LABELS[folder])
        if not number and not bare.strip() and index + 1 < len(lines):
            following = lines[index + 1]
            marker = re.match(NUMBER, following, re.I)
            if marker or re.fullmatch(r"(?:[a-z]{1,6}\s+)?[\w./-]+", following, re.I):
                number = read_number(following[marker.end():] if marker else following)
        return Title(folder, True, number, continued)
    # Eine eigenständige Nummernzeile hilft auch bei einer unlesbaren Überschrift.
    for folder, label in LABELS.items():
        if any(label.search(line) for line in lines[:24]):
            number = labelled_number(lines, label)
            if number:
                heading = any(label.match(line) for line in lines[:24])
                return Title(folder, heading, number, continued)
    return Title(fallback)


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


def issue_date(pages, folder):
    """Vorrang für das Datum des Belegs, danach für wiederholte Datumsangaben."""
    specific = DATE_LABEL.get(folder, r"(?!)")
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
ISSUER = re.compile(r"^(?:absender|lieferant|verkäufer|händler|rechnungsaussteller|aussteller|firma)\s*:\s*", re.I)
RECIPIENT = re.compile(
    r"^(?:an\b|herr[n]?\b|frau\b|familie\b|kunde\b|empfänger|rechnung(?:sadresse|sanschrift|sempfänger| an\b)|"
    r"liefer(?:adresse|anschrift)|versandadresse|warenempfänger|z\.\s*h|bill to|ship to)", re.I)
NON_NAME = re.compile(
    r"(?:\b(?:datum|beleg|kunden?[- ]?nr|kassenbon|quittung|kopie|seite|kontakt|anschrift|"
    r"bestellung|angebot|vielen dank|willkommen|tel|telefon|fax|mobil|ust|steuer|iban|bic|bank|"
    r"postfach|summe|eur|artikel|zahlart|unterschrift|original|fortsetzung|www)\b|"
    r"rechnung|lieferschein|str(?:asse|aße|\.)|[@:=]|\d{5,})", re.I)
WEB = re.compile(r"\bwww\s*\.\s*([\w-]+)\s*\.\s*[a-z]{2,}\b", re.I)


def company(lines, receipt):
    """Aussteller im Briefkopf suchen, Adressblock des Empfängers überspringen."""
    header = lines[:18]
    domains = {s.casefold().replace("-", "") for s in WEB.findall(" ".join(header))}
    candidates = []
    recipient = False
    for i, line in enumerate(header):
        if RECIPIENT.match(line):
            recipient = True
            continue
        label = ISSUER.match(line)
        if recipient and (not label or label[0].lower().startswith("firma")):
            continue
        if label:
            line = line[label.end():] or (header[i+1] if i+1 < len(header) else "")
        line = re.split(r"[|•·;]|\s+-\s+", line, maxsplit=1)[0].strip("*# -.,")
        legal = LEGAL.search(line)
        if legal:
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
                candidates.append((9 if receipt else 6, brand))
        if label or legal:
            candidates.append((10 if label else 8, line))
        elif i < 2 and len(words) <= 6 and not any(c.isdigit() for c in line):
            following = header[i+1] if i+1 < len(header) else ""
            if receipt or re.search(r"str\.|straße|strasse|weg\b|platz\b|^rechnung\b|^lieferschein\b", following, re.I):
                candidates.append((3, line))
    return max(candidates, key=lambda c: c[0], default=(0, ""))[1]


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
    issued = issue_date(pages, folder)
    scanned = re.match(r"Scan_(\d{4}-\d\d-\d\d)_", scan_stem)
    day = issued.isoformat() if issued else (scanned[1] if scanned else date.today().isoformat())
    seller = next(filter(None, (company(p, folder == "Bons") for p in pages)), "")
    parts = [day, safe_part(seller, 110) or "Unbekannt", TYPES[folder]]
    if folder in LABELS:
        lines = [line for page in pages for line in page]
        ref = title.reference or labelled_number(lines, LABELS[folder]) or labelled_number(lines, GENERIC)
        parts.append(safe_part(ref, 72) or "ohne-Nr")
    return "_".join(parts)
