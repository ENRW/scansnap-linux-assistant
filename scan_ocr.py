"""Gezielte Nachprüfung von A4-Feldern und der Tesseract-Textschicht."""
import logging
import os
import re
import subprocess
from dataclasses import dataclass, replace
from difflib import get_close_matches
from io import BytesIO

import numpy as np
from PIL import Image, ImageOps

from scan_names import FOLDERS, GENERIC, LABELS


@dataclass(frozen=True)
class Word:
    x: int
    y: int
    w: int
    h: int
    text: str
    confidence: float = -1

    def follows(self, left, gap):
        overlap = min(self.y + self.h, left.y + left.h) - max(self.y, left.y)
        return (overlap >= min(self.h, left.h) / 2 and self.x > left.x
                and self.x - left.x - left.w <= gap * max(self.h, left.h))


@dataclass(frozen=True)
class Correction:
    start: int
    words: list[Word]
    value: str
    detached: Word | None = None


def read_line(image, *, counter=False):
    """Nur den kleinen Bildausschnitt für die zweite Lesung aufbereiten."""
    area = ImageOps.expand(image, border=10, fill=255)
    scale = 4 if counter else 2
    area = area.resize((area.width * scale, area.height * scale), Image.Resampling.LANCZOS)
    if counter:
        area = area.point(lambda v: 255 if v > 160 else 0)
    data = BytesIO()
    area.save(data, "PPM")
    try:
        result = subprocess.check_output(
            ["tesseract", "stdin", "stdout", "--psm", "7", "-l", "eng" if counter else "deu",
             "--dpi", "300"], input=data.getvalue(), timeout=12, stderr=subprocess.DEVNULL,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    except (OSError, subprocess.SubprocessError):
        logging.info("Zusätzliche Feldlesung übersprungen.")
        return ""
    return result.decode("utf-8", errors="replace").strip()


def bounds(words):
    return (min(w.x for w in words), min(w.y for w in words),
            max(w.x + w.w for w in words), max(w.y + w.h for w in words))


def field_image(image, words):
    x, y, right, bottom = bounds(words)
    return image.crop((x - 3, y - 3, right + 3, bottom + 3)).convert("L")


def printed_slash(area, max_chars):
    """Position und Zeichenzahl nur bei einem einzelnen klaren Schrägstrich."""
    ink = np.asarray(area) < 165
    # Durch helle Spalten getrennte Zeichen. Bei verbundenen Ziffern oder
    # uneindeutiger Trennung bleibt die erste Lesung erhalten.
    edges = np.diff(np.r_[False, ink.any(axis=0), False].astype(int))
    runs = list(zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)))
    if not 3 <= len(runs) <= max_chars:
        return None
    separators = []
    for i, (left, right) in enumerate(runs[1:-1], 1):
        y, x = np.nonzero(ink[:, left:right])
        height = np.ptp(y) + 1
        if height < max(10, area.height * 0.6):
            continue
        slope, _ = np.polyfit(y, x, 1)
        if -0.85 < slope < -0.15 and np.std(x - slope * y) < height * 0.07:
            separators.append((i, int(left), int(right)))
    if len(separators) == 1:
        i, left, right = separators[0]
        return i, len(runs) - i - 1, left, right
    return None


def read_fraction(area, *, original="", require_full=False):
    """Nur einen tatsächlich gedruckten Schrägstrich als Trenner verwenden."""
    slash = printed_slash(area, 9)
    if not slash:
        return ""
    before, after, left, right = slash
    # Den Schrägstrich aus der zweiten Lesung herausnehmen, sonst wird er
    # häufig erneut als 1 oder 7 gelesen. Die beiden Zahlen separat prüfen.
    def read_numbers(gap):
        digits = Image.new("L", (area.width - (right - left) + gap, area.height), 255)
        digits.paste(area.crop((0, 0, left, area.height)))
        digits.paste(area.crop((right, 0, area.width, area.height)), (left + gap, 0))
        return read_line(digits, counter=True).split()

    numbers = read_numbers(10)
    compact = (original.isdecimal() and len(original) == before + after + 1
               and original[before] in "17")
    if len(numbers) == 1 and numbers[0].isdecimal() and len(numbers[0]) == before + after:
        # Tesseract lässt mitunter auch den künstlichen Zwischenraum weg.
        # Nur nach der gemessenen Zeichenzahl teilen und das Original gegenlesen.
        numbers = [numbers[0][:before], numbers[0][before:]]
        require_full = True
    elif len(numbers) != 2 and (compact or len(original) == 1):
        # Bei schmalen Ziffern verschluckt die Lesung gelegentlich ein Zeichen.
        # Einen engeren Abstand nur zusammen mit dem vollständigen Zähler akzeptieren.
        numbers = read_numbers(4)
        require_full = True
    if len(numbers) != 2 or not all(re.fullmatch(r"[0-9]{1,4}", v) for v in numbers):
        return ""
    current, total = numbers
    if (len(current) != before or len(total) != after
            or not 1 <= int(current) <= int(total)):
        return ""
    # Wenn nur die aktuelle Seite erkannt wurde, darf die Nachlesung
    # deren Ziffer nicht ändern. Der Trenner muss im Bild nachgewiesen sein.
    if len(original) == 1 and current != ("1" if original in "Il" else original):
        return ""
    result = f"{current}/{total}"
    if require_full and result != "".join(read_line(area, counter=True).split()):
        return ""
    return result


def has_reference_label(words, word):
    """Die Beschriftung prüfen, auch bei spaltenweiser Lesereihenfolge."""
    # Nur die Beschriftung direkt links neben der Zahl zählt. Die OCR kann
    # Kunden- oder Bestellnummern im Text unmittelbar davor einsortieren.
    left = sorted((w for w in words if word.follows(w, 6)), key=lambda w: w.x, reverse=True)
    if not left:
        return False
    labels = [left[0].text.rstrip(":")]
    if len(left) > 1 and left[0].follows(left[1], 1):
        labels.append((left[1].text + " " + labels[0]).rstrip())
    return any(pattern.fullmatch(label) for label in labels
               for pattern in (GENERIC, *LABELS.values()))


def printed_reference(area, value):
    """Nur den Trenner rekonstruieren, wenn die gedruckten Stellen dazu passen."""
    slash = printed_slash(area, 32)
    if not slash:
        return ""
    before, after, _, _ = slash
    left, right = value[:before], value[-after:]
    if (len(value) not in (before + after, before + after + 1)
            or not left.isdecimal() or not right.isdecimal()):
        return ""
    # Der Strich fehlt oder wurde als Klammer, senkrechter Strich, 1 oder 7 gelesen.
    if len(value) > before + after and value[before] not in "/[]|\\Il17":
        return ""
    return left + "/" + right


def reference_field(words, start, image):
    word = words[start]
    if not has_reference_label(words, word):
        return None
    # Manchmal setzt Tesseract den Schrägstrich in ein eigenes PDF-Wort.
    group = [word]
    for following in words[start + 1:start + 3]:
        if not following.follows(group[-1], 0.75) or not re.fullmatch(r"/\d*|\d+", following.text):
            break
        group.append(following)
        value = "".join(w.text for w in group)
        if re.fullmatch(r"\d+/\d+", value):
            return Correction(start, group, value)
        if not value.endswith("/"):
            break
    area = field_image(image, [word])
    if word.text.endswith("/"):
        # Die Endziffern können im Bild noch innerhalb desselben Wortes liegen.
        # Nur ergänzen, wenn Stellenzahl, Präfix und beide Lesungen passen.
        slash = printed_slash(area, 32)
        if slash and slash[0] == len(word.text) - 1:
            full = "".join(read_line(area).split())
            if (full.startswith(word.text) and len(full) == len(word.text) + slash[1]
                    and full[len(word.text):].isdecimal()
                    and full == "".join(read_line(area, counter=True).split())):
                return Correction(start, [word], full)
        return None
    value = printed_reference(area, word.text)
    if value and "".join(read_line(area).split()) == value:
        return Correction(start, [word], value)
    return None


def checked_counter(image, group, *, detached=False):
    """Gleiche Bildprüfung für benachbarte und getrennt erkannte Seitenzähler."""
    value = "".join(w.text for w in group)
    uncertain = any(0 <= w.confidence < 50 for w in group)
    split = re.fullmatch(r"(\d{1,4})/(\d{1,4})", value)
    if split:
        # Spalten nur bei Bestätigung zusammenführen. Zum Ändern eines
        # vollständigen Zählers müssen zwei Lesungen übereinstimmen.
        if detached or uncertain:
            area = field_image(image, group)
            result = read_fraction(area)
            if result == value:
                return result
            if result and uncertain and "".join(read_line(area, counter=True).split()) == result:
                return result
            if detached:
                return ""
        return value if 1 <= int(split[1]) <= int(split[2]) else ""
    # Kurze Reste ohne erkennbare Zahl brauchen ebenfalls zwei Lesungen.
    if (detached or uncertain) and value not in ("I", "l") and (
            (value.isalpha() and len(value) <= 2)
            or (value.count("/") == 1 and len(value) <= 4 and not value[0].isdigit())):
        return read_fraction(field_image(image, group), require_full=True)
    # Auch ein verstümmelter Zähler wie „1./“ kann einen Slash enthalten.
    # Erst das Druckbild und die getrennte Lesung beider Zahlen entscheiden.
    if (not re.fullmatch(r"[0-9Il]\S{0,8}|[A-Z]{2}|/[A-Z]?\d{1,4}", value) or value.count("/") > 1
            or re.search(r"von|of", value, re.I)):
        return ""
    return read_fraction(field_image(image, group), original=value)


def counter_field(words, start, image):
    if start >= len(words) or not words[start].follows(words[start - 1], 5):
        return None
    group = [words[start]]
    for word in words[start + 1:start + 3]:
        if not word.follows(group[-1], 0.75):
            break
        group.append(word)
    result = checked_counter(image, group)
    if result and (len(group) > 1 or result != group[0].text):
        return Correction(start, group, result)
    return None


COUNTER_LABEL = re.compile(r"(?:Seite|Blatt|Page|S\.):?", re.I)


def counter_from_ink(image, label):
    """Ein fehlendes oder falsch aufgeteiltes Feld direkt am Druckbild messen."""
    if not label.text.endswith(":") or label.h < 14:
        return None
    # Nur die unmittelbare Nachbarschaft in dieser Druckzeile betrachten.
    left = label.x + label.w
    top = max(0, label.y - label.h // 4)
    if left >= image.width or top >= image.height:
        return None
    area = image.crop((left, top, min(image.width, left + 9 * label.h),
                       min(image.height, label.y + label.h + label.h // 4)))
    y, x = np.nonzero(np.asarray(area.convert("L")) < 165)
    if (not len(x) or x.min() == 0 or x.max() >= area.width - 1
            or y.min() == 0 or y.max() >= area.height - 1):
        return None
    field = Word(left + int(x.min()), top + int(y.min()), int(np.ptp(x)) + 1,
                 int(np.ptp(y)) + 1, "")
    if not field.follows(label, 5) or not 0.65 <= field.h / label.h <= 1.25:
        return None
    result = read_fraction(field_image(image, [field]), require_full=True)
    return replace(field, text=result) if result else None


def fragmented_counter(image, label, group):
    """Nur zusammenhängende, unsichere Wortteile eines einzigen Zahlenfelds zulassen."""
    if (len(group) > 3 or not all(0 <= w.confidence < 50 for w in group)
            or not all(b.follows(a, 0.5) for a, b in zip(group, group[1:]))):
        return None
    field = counter_from_ink(image, label)
    if field:
        left, _, right, _ = bounds(group)
        if max(abs(field.x - left), abs(field.x + field.w - right)) <= label.h / 4:
            return field
    return None


def detached_counters(words, image, changes):
    """Einzelne Zähler aus einer anderen OCR-Spalte zur Beschriftung zurückholen."""
    used = {i for c in changes for i in range(c.start, c.start + len(c.words))}
    for i, label in enumerate(words):
        if i in used or not COUNTER_LABEL.fullmatch(label.text):
            continue
        # Nur ein eindeutiges Feld in derselben Druckzeile kommt infrage.
        right = [(j, w) for j, w in enumerate(words) if w.follows(label, 5)]
        if not right:
            field = counter_from_ink(image, label)
            if field:
                yield Correction(i, [label], label.text + " " + field.text, detached=field)
            continue
        j, word = right[0]
        if any(k != j + offset or k in used for offset, (k, _) in enumerate(right)):
            continue
        group = [w for _, w in right]
        if len(group) > 1:
            field = fragmented_counter(image, label, group)
        else:
            if j == i + 1 or word.x < label.x + label.w or not 0.75 <= word.h / label.h <= 1.25:
                continue
            result = checked_counter(image, group, detached=True)
            field = replace(word, text=result) if result else None
        if not field:
            continue
        used.add(i)
        used.update(k for k, _ in right)
        yield Correction(i, [label], label.text + " " + field.text, detached=field)
        yield Correction(j, group, "")


def heading_field(words, start, image):
    group = [words[start]]
    if group[0].text.casefold() in FOLDERS:
        return None
    for word in words[start + 1:start + 12]:
        if not word.follows(group[-1], 0.5) or any(c.isdigit() for c in word.text):
            break
        group.append(word)
        value = "".join(w.text for w in group)
        if value.casefold() in FOLDERS:
            return Correction(start, group, value)
    value = "".join(w.text for w in group)
    if re.search(r"\d{2}", value):
        return None
    letters = re.sub("[^a-z]", "", value.casefold())
    if not 6 <= len(letters) <= 14:
        return None
    # In zerlegten Überschriften ersetzen Satzzeichen oft ganze Buchstaben.
    damaged = len(group) > 1 and sum(not c.isalpha() for c in value) >= 2
    candidates = get_close_matches(letters, FOLDERS, cutoff=0.70 if damaged else 0.76)
    if not candidates:
        return None
    # Ähnlichkeit allein ist kein Beleg für eine Überschrift.
    result = "".join(read_line(field_image(image, group)).split())
    if result.casefold() in candidates:
        return Correction(start, group, result)
    return None


def short_reference(words, start, image, references):
    """Eine Kurznummer neben der Überschrift mit dem beschrifteten Feld abgleichen."""
    word = words[start]
    group = [word]
    for following in words[start + 1:start + 5]:
        if not following.follows(group[-1], 0.75):
            break
        if not all(c.isdecimal() or c in "/[]|\\Il" for c in following.text):
            break
        group.append(following)
    value = "".join(w.text for w in group)
    if len(value) < 4 or (len(group) == 1 and re.fullmatch(r"\d+/\d+", value)):
        return None
    area = field_image(image, group)
    short = printed_reference(area, value)
    if not re.fullmatch(r"\d{3,}/\d+", short):
        return None
    if not any(ref.endswith(short) and len(ref) > len(short)
               and abs(field.y - word.y) <= 6 * max(field.h, word.h)
               for field, ref in references):
        return None
    if "".join(read_line(area).split()) != short:
        return None
    return Correction(start, group, short)


def spurious_dot(word, headings, image):
    """Nur doppelt erfasste i-Punkte oder ein als i gelesenes Strichmuster entfernen."""
    if any(h.x <= word.x and word.x + word.w <= h.x + h.w
           and h.y <= word.y and word.y + word.h <= h.y + h.h
           and max(word.w, word.h) <= h.h / 3 for h in headings):
        return True
    if word.w < 3 * word.h or word.h < 40:
        return False
    # Ein breiter Barcode kann als einzelnes „i“ in den Suchtext geraten.
    # Nur viele durchgehende, abwechselnd helle und dunkle Balken akzeptieren.
    area = image.crop((word.x, word.y + word.h // 3,
                       word.x + word.w, word.y + 2 * word.h // 3)).convert("L")
    columns = (np.asarray(area) < 150).mean(axis=0)
    bars = columns[(columns < 0.1) | (columns > 0.9)]
    return len(bars) >= 0.7 * word.w and np.count_nonzero(np.diff(bars > 0.5)) >= 40


def header_corrections(words, image, changes):
    """Erst nach der Titel- und Nummernprüfung sind beide Vergleichsfelder bekannt."""
    occupied = {i for c in changes for i in range(c.start, c.start + len(c.words))}
    header = [(i, w) for i, w in enumerate(words) if w.y < image.height / 2 and i not in occupied]
    fields = [w for _, w in header]
    for change in changes:
        x, y, right, bottom = bounds(change.words)
        fields.append(Word(x, y, right - x, bottom - y, change.value))
    headings = [w for w in fields if w.text.casefold() in FOLDERS]
    references = [(w, w.text) for w in fields if re.fullmatch(r"\d{4,}/\d+", w.text)
                  and has_reference_label(words, w)]
    for i, word in header:
        if i in occupied:
            continue
        if word.text == "i" and spurious_dot(word, headings, image):
            yield Correction(i, [word], "")
        elif (references and word.text[0].isdecimal()
              and any(word.follows(h, 10) for h in headings)):
            change = short_reference(words, i, image, references)
            if change and not occupied.intersection(range(i, i + len(change.words))):
                occupied.update(range(i, i + len(change.words)))
                yield change


def refine(image, tsv, text):
    """Die Wortpositionen nur nutzen, wenn sie zum selben OCR-Text gehören."""
    words = []
    for line in tsv.splitlines():
        fields = line.split("\t", 11)
        if len(fields) == 12 and fields[0] == "5" and fields[11].strip():
            words.append(Word(*map(int, fields[6:10]), fields[11].strip(), float(fields[10])))
    tokens = list(re.finditer(r"\S+", text))
    if ([w.text for w in words] != [m[0] for m in tokens]
            or any(w.w <= 0 or w.h <= 0 for w in words)):
        return text, []
    changes = []
    for i, word in enumerate(words):
        if changes and i < changes[-1].start + len(changes[-1].words):
            continue
        change = None
        if COUNTER_LABEL.fullmatch(word.text):
            change = counter_field(words, i + 1, image)
        elif word.y < image.height / 2 and re.fullmatch(r"\d{4,32}/?", word.text):
            change = reference_field(words, i, image)
        elif word.y < image.height * 0.45 and word.h >= 24 and not word.text.isdigit():
            change = heading_field(words, i, image)
        if change:
            changes.append(change)
    changes.extend(detached_counters(words, image, changes))
    changes = sorted([*changes, *header_corrections(words, image, changes)], key=lambda c: c.start)
    for change in reversed(changes):
        start = tokens[change.start].start()
        end = tokens[change.start + len(change.words) - 1].end()
        text = text[:start] + change.value + text[end:]
    return text, changes


# Tesseract setzt jedes unsichtbare Wort mit eigener Position, horizontaler
# Skalierung und UTF-16BE-Zeichen im GlyphLessFont. Nur dieses Format anfassen.
PDF_WORD = re.compile(rb"([\d.]+)\s+Tz\s*\[\s*<([0-9A-Fa-f]+)>\s*\]\s*TJ")


def corrected_stream(stream, changes):
    """Bestätigte Wörter ersetzen. Relative Positionen der übrigen Wörter erhalten."""
    matches = list(PDF_WORD.finditer(stream))
    if b"3 Tr" not in stream or not matches:
        return None
    edits = []
    for change in changes:
        words = change.words
        parts = matches[change.start:change.start + len(words)]
        if len(parts) != len(words):
            return None
        for match, word in zip(parts, words):
            value = bytes.fromhex(match[2].decode()).decode("utf-16-be")
            if value.strip() != word.text:
                return None
        if not change.value:
            edits.extend((part, b"[] TJ") for part in parts)
            continue
        if change.detached:
            # Bei 300 dpi den Zähler an seiner horizontalen Position in der
            # Zeile der Beschriftung ausgeben. Den Versatz für das folgende
            # relative Td sofort zurücknehmen. Das Bild bleibt unangetastet.
            label, counter = words[0], change.detached
            dx = (counter.x - label.x) * 72 / 300
            scale = float(parts[0][1]) * counter.w * len(label.text) / (label.w * len(counter.text))
            data = (counter.text + " ").encode("utf-16-be").hex().upper()
            extra = f" {dx:.2f} 0 Td {scale:.4f} Tz [ <{data}> ] TJ {-dx:.2f} 0 Td"
            edits.append((parts[0], parts[0][0] + extra.encode()))
            continue
        # Über die gesamte ursprüngliche Wortgruppe strecken. Die leeren
        # Folgegruppen behalten ihre Textmatrix, auch bei einem Blockwechsel.
        width = words[-1].x + words[-1].w - words[0].x
        scale = float(parts[0][1]) * width * len(words[0].text) / (words[0].w * len(change.value))
        data = (change.value + " ").encode("utf-16-be").hex().upper()
        edits.append((parts[0], f"{scale:.4f} Tz [ <{data}> ] TJ".encode()))
        edits.extend((part, b"[] TJ") for part in parts[1:])
    for match, replacement in reversed(edits):
        stream = stream[:match.start()] + replacement + stream[match.end():]
    return stream
