"""ScanSnap iX1400: lokale Stapelscans per Taste, mit durchsuchbarem PDF."""
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

# Der Dienst läuft mit python -I. Nur das eigene Installationsverzeichnis
# für das lokale Modul freigeben, unabhängig vom aktuellen Arbeitsverzeichnis.
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from scan_names import Title, classify, document_stem


BUTTON = Path(__file__).with_name("button")
PRESSED, PAUSE = 10, 11  # siehe button.c
SCAN_OPTIONS = [
    "--source", "ADF Duplex", "--mode", "Color", "--resolution", "300",
    "--page-width", "215.87", "--page-height", "1000", "--overscan=On",
    "-x", "221.1", "-y", "1012", "--ald=yes", "--swdeskew=no",
    "--swcrop=no", "--format=pnm",
]
PX_MM = 300 / 25.4
RECEIPT_MM = 105


def notify(message, error=False, *, log=True):
    if log:
        logging.log(logging.ERROR if error else logging.INFO, "%s", message)
    try:
        subprocess.run(["notify-send", "--app-name=ScanSnap", "--icon=scanner",
                        "--urgency=critical" if error else "--urgency=normal",
                        "ScanSnap iX1400", message], timeout=4, check=False)
    except (OSError, subprocess.TimeoutExpired):
        logging.warning("KDE-Benachrichtigungen sind nicht erreichbar.")


def light_backing(small, scale, pixels):
    """Der iX1400 hat eine helle, sehr gleichmäßige Unterlage neben dem Papier.

    Nach der Begradigung ist außerdem oft ein schwarzer Keil am äußeren Rand.
    Seine schräge Kante gibt nicht die Belegbreite an.
    """
    strip = round(2 * PX_MM / scale)
    material = []
    for x in range(0, small.shape[1], strip):
        band = small[:, x:x + strip]
        valid = band[band > 60]
        if valid.size < band.size * 0.6:
            continue
        low, high = np.percentile(valid, (10, 90))
        if high - low >= 9:
            material.append(x)
    if not material:
        return None
    start, end = material[0], material[-1] + strip
    width = (end - start) * scale / PX_MM
    if not 45 <= width <= RECEIPT_MM or len(material) * strip < (end - start) * 0.65:
        return None
    # Bei der Begradigung verschiebt SANE die Kante bis an den Bildrand.
    pad = round(3 * PX_MM)
    x1, x2 = max(0, start * scale - pad), min(pixels, end * scale + pad)
    if x1 < 7 * PX_MM:
        x1 = 0
    if x2 > pixels - 7 * PX_MM:
        x2 = pixels
    return width, x1, x2


def paper_width(gray):
    """Breite und seitliche Sicherheitsränder bestimmen. Länge unverändert lassen."""
    scale = 4
    small = np.asarray(gray.reduce(scale))
    light = small >= 155
    left = light.argmax(axis=1)
    right = light.shape[1] - light[:, ::-1].argmax(axis=1)
    widths = (right - left) * scale / PX_MM
    usable = widths > 40
    if usable.mean() < 0.55:
        return None, 0, gray.width
    width = float(np.median(widths[usable]))
    if width > RECEIPT_MM:
        estimate = light_backing(small, scale, gray.width)
        if estimate:
            return estimate
        return width, 0, gray.width
    if (np.abs(widths[usable] - width) < 8).mean() < 0.65:
        return None, 0, gray.width
    # Bei schrägem Einzug äußerste Kanten verwenden. Links und rechts Reserve.
    margin = round(2 * PX_MM)
    x1 = max(0, int(np.percentile(left[usable], 0.5) * scale) - margin)
    x2 = min(gray.width, int(np.percentile(right[usable], 99.5) * scale) + margin)
    return width, x1, x2


def rotation(gray):
    """Bei wenig Text die erprobte Einlegerichtung dieses Scanners verwenden."""
    data = f"P5\n{gray.width} {gray.height}\n255\n".encode() + gray.tobytes()
    try:
        result = subprocess.run(["tesseract", "stdin", "stdout", "-l", "osd",
                                 "--psm", "0", "--dpi", "300"], input=data,
                                capture_output=True, timeout=30)
    except subprocess.TimeoutExpired:
        return 180
    angle = re.search(rb"Rotate: (\d+)", result.stdout)
    confidence = re.search(rb"Orientation confidence: ([\d.]+)", result.stdout)
    if angle and confidence and float(confidence[1]) >= 4 and int(angle[1]) in (0, 180):
        return int(angle[1])
    return 180


def blank_back(gray):
    """Im Zweifel behalten. Nur annähernd weiße Rückseiten überspringen."""
    if min(gray.size) < 100:
        return False
    hist = gray.crop((12, 12, gray.width - 12, gray.height - 12)).histogram()
    paper = max(range(256), key=hist.__getitem__)
    return paper >= 215 and sum(hist[:paper - 22]) < 40 and sum(hist[:150]) < 5


def a4_size(gray):
    # Der Einzug liefert zusätzlich die Ränder der Scannerfläche (Overscan).
    return 198 <= gray.width / PX_MM <= 225 and 283 <= gray.height / PX_MM <= 318


def has_strokes(mask):
    """In überlappenden 5-mm-Feldern Striche in beiden Richtungen suchen."""
    windows = np.lib.stride_tricks.sliding_window_view(mask, (30, 30))[::15, ::15]
    fields = windows[windows.sum(axis=(2, 3)) >= 20]
    # Einzelne Sprenkel und gerade Falz- oder Papierränder sind keine Schrift.
    for axis in (1, 2):
        spread = (fields.sum(axis=axis) >= 2).sum(axis=1)
        changes = np.count_nonzero(np.diff(fields, axis=axis), axis=(1, 2))
        fields = fields[(spread >= 6) & (changes >= 18)]
        if not len(fields):
            return False
    return True


def a4_content(page, gray):
    """Beide Seiten unabhängig prüfen. Dafür ist keine erfolgreiche OCR nötig."""
    small = gray.reduce(2)
    w, h = small.size
    # Nur die Messung verkleinern. Die PDF behält den vollständigen Scan.
    dx = max(12, round((w - 210 * PX_MM / 2) / 2) + 12)
    dy = max(12, round((h - 297 * PX_MM / 2) / 2) + 12)
    region = np.s_[dy:-dy, dx:-dx]
    pixels = np.asarray(small, dtype=np.int16)[region]
    local = np.asarray(small.filter(ImageFilter.BoxBlur(6)), dtype=np.int16)[region]
    paper = int(np.argmax(small.histogram()))
    if has_strokes((local - pixels >= 22) | (pixels <= paper - 52)):
        return True
    # Helle farbige Stifte können in Graustufen fast unsichtbar sein.
    with Image.open(page) as original:
        if original.mode != "RGB":
            return False
        saturation = np.ptp(np.asarray(original.reduce(2))[region], axis=2)
    return has_strokes(saturation > int(np.median(saturation)) + 36)


def measure(page):
    with Image.open(page) as image:
        gray = image.convert("L")
    return gray, paper_width(gray)


def line_angle(gray, default=0.0):
    """Der richtige Winkel bündelt die Druckpunkte in wenigen horizontalen Zeilen."""
    data = np.asarray(gray.reduce(2))
    h, w = data.shape
    ink = (data < 179) & (data > 8)
    border = max(h // 40, 4)
    ink[:border] = ink[-border:] = False
    ink[ink.mean(axis=1) > 0.8] = False
    y, x = np.nonzero(ink)
    if len(x) < 400 or np.ptp(y) < h * 0.15:
        return default
    step = max(1, len(x) // 90000)
    x = x[::step] - w / 2
    y = y[::step] + w

    def score(angle):
        rows = y - x * np.tan(np.radians(angle))
        idx = rows.astype(np.int32)
        fraction = rows - idx
        hist = np.bincount(idx, weights=1 - fraction, minlength=h + 2 * w)
        hist[1:] += np.bincount(idx, weights=fraction, minlength=len(hist) - 1)
        return np.sum(hist * hist)

    angles = np.arange(-6, 6.01, 0.25)
    scores = np.array([score(a) for a in angles])
    peak = angles[scores.argmax()]
    if abs(peak) == 6 or scores.max() < np.median(scores) * 1.06:
        return default
    best = max(peak + np.arange(-0.25, 0.251, 0.025), key=score)
    return round(float(best), 3) if abs(best) >= 0.08 else 0.0


@dataclass(frozen=True)
class Roll:
    mm: int
    center: float   # Mitte des Papiers auf halber Bildhöhe, in Pixeln
    angle: float    # Neigung der Papierkanten in Grad
    coverage: float
    path: tuple | None = None

    def span(self, gray):
        # Den ganzen schrägen Papierstreifen samt Reserve behalten.
        extra = gray.height * abs(np.tan(np.radians(self.angle))) / 2
        radius = (self.mm / 2 + 6) * PX_MM + extra
        return max(0, int(self.center - radius)), min(gray.width, int(self.center + radius + 1))


def sensor_area(a):
    """Schwarze Füllkeile des Treibers mitsamt dem Übergang ausklammern."""
    h, w = a.shape
    valid = a > 40
    y, x = np.ogrid[:h, :w]

    def edge(data, axis):
        start = data.argmax(axis=axis)
        return np.where(start > 0, start + 6, 0)

    return ((x >= edge(valid, 1)[:, None]) & (x < w - edge(valid[:, ::-1], 1)[:, None])
            & (y >= edge(valid, 0)) & (y < h - edge(valid[::-1], 0)))


def roll_path(y, left, right, pairs, height):
    """Den Verlauf der Papiermitte bei wechselnder Einzugsrichtung schätzen."""
    center = (left + right) / 2
    radius = np.median((right - left)[pairs]) / 2
    expected = np.interp(y, y[pairs], center[pairs])
    # Bei einer verdeckten Kante mit der gemessenen Breite weiterverfolgen.
    a, b = left + radius, right - radius
    near = np.where(abs(a - expected) < abs(b - expected), a, b)
    good = pairs | ((abs(near - expected) < 3.5 * PX_MM) & (right > left))
    center = np.where(pairs, center, near)
    step = round(4 * PX_MM)
    knots = []
    for start in range(0, height, step):
        take = good & (y >= start) & (y < start + step)
        if take.sum() >= step / 6:
            knots.append((np.median(y[take]), np.median(center[take])))
    if len(knots) < 5:
        return None
    ky, kx = np.transpose(knots)
    if max(np.diff(ky)) > max(12 * step, height * 0.18):
        return None
    # Lokale Geraden anpassen, dabei Ausreißer durch Falten geringer gewichten.
    u = np.arange(0, height + step, step)
    window = min(13 * PX_MM, height / 10)
    weights = np.exp(-0.5 * ((ky - u[:, None]) / window) ** 2)

    def fit(weights):
        total = weights.sum(axis=1)
        cy = weights @ ky / total
        cx = weights @ kx / total
        w = weights * (ky - cy[:, None])
        slope = (w @ kx) / np.sum(w * (ky - cy[:, None]), axis=1)
        return cx + slope * (u - cy), slope

    with np.errstate(divide="ignore", invalid="ignore"):
        x, _ = fit(weights)
        error = kx - np.interp(ky, u, x)
        x, slope = fit(weights / (1 + (error / 5) ** 2))
    if not np.all(np.isfinite(x)) or np.max(abs(slope)) > 0.15:
        return None
    return u, x, slope


def detect_roll(gray):
    """Beide Papierkanten verfolgen, unabhängig von der Position im Einzug."""
    a = np.asarray(gray.reduce(2).filter(ImageFilter.BoxBlur((0, 3))))
    h, w = a.shape
    valid = sensor_area(a)
    margin = max(1, round(0.025 * h))
    valid[:margin] = valid[-margin:] = False
    y = np.arange(h) * 2 + 1
    best = None
    # Die Helligkeit des Kantenschattens hängt von Papier und Sensor ab.
    for level in (218, 222, 226, 229, 232, 236, 241, 245):
        mask = (a < level) & valid
        left = mask.argmax(axis=1) * 2
        right = (w - mask[:, ::-1].argmax(axis=1)) * 2
        widths = (right - left) / PX_MM
        for mm in (58, 80):
            pairs = mask.any(axis=1) & (abs(widths - mm) < 2.5)
            if pairs.sum() < max(30, 0.35 * h) or np.ptp(y[pairs]) < 0.55 * gray.height:
                continue
            score = pairs.mean() - abs(np.median(widths[pairs]) - mm) * 0.06
            if best is None or score > best[0]:
                best = score, mm, left, right, pairs
    if best is None:
        return None
    _, mm, left, right, pairs = best
    yp = y[pairs] - gray.height / 2
    xp = (left[pairs] + right[pairs]) / 2
    slope, center = np.polyfit(yp, xp, 1)
    # Schon ein seitlicher Versatz von einem halben Millimeter kann am
    # Anfang oder Ende eines langen Bons sichtbar schräge Zeilen erzeugen.
    reliable = abs(xp - (center + slope * yp)) < 0.35 * PX_MM
    path = None
    if reliable.mean() >= 0.92:
        slope, center = np.polyfit(yp[reliable], xp[reliable], 1)
    else:
        path = roll_path(y, left, right, pairs, gray.height)
        if path is None:
            return None
    angle = -float(np.degrees(np.arctan(slope)))
    if abs(angle) > 8:
        return None
    return Roll(mm, float(center), angle, float(pairs.mean()), path)


def straighten_bends(image, gray, roll):
    """Papiermitte und Druckrichtung abschnittsweise korrigieren."""
    y, x, slopes = roll.path
    width = round(roll.mm * PX_MM)
    radius = width / 2
    # Eine Falte kann den Papierrand stärker verschieben als die Druckzeilen.
    # An diesen Stellen die Schrift im Inneren zur Feinjustierung verwenden.
    positions = np.arange(200, image.height, 250)
    angles = []
    for pos in positions:
        xc = np.interp(pos, y, x)
        band = gray.crop((max(0, xc - radius + 45), max(0, pos - 230),
                          min(gray.width, xc + radius - 45), min(gray.height, pos + 230)))
        estimate = np.degrees(np.arctan(np.interp(pos, y, slopes)))
        text = line_angle(band, default=None)
        angles.append(-text if text is not None and abs(text + estimate) < 3 else estimate)
    if len(positions):
        slopes = np.tan(np.radians(np.interp(y, positions, angles)))
    pad = round(radius * np.max(abs(slopes))) + 2
    rows = np.append(np.arange(-pad, image.height + pad, 24), image.height + pad)
    centers = np.interp(rows, y, x)
    centers += np.minimum(rows, 0) * slopes[0] + np.maximum(rows - y[-1], 0) * slopes[-1]
    tilt = np.arctan(np.interp(rows, y, slopes))
    dx, dy = radius * np.cos(tilt), radius * np.sin(tilt)
    left = np.column_stack((centers - dx, rows + dy))
    right = np.column_stack((centers + dx, rows - dy))
    mesh = []
    for i in range(len(rows) - 1):
        bounds = (0, int(rows[i] + pad), width, int(rows[i + 1] + pad))
        quad = (*left[i], *left[i + 1], *right[i + 1], *right[i])
        mesh.append((bounds, quad))
    logging.info("Bon: %d mm, abschnittsweise begradigt, Kanten auf %.0f %% der Höhe.",
                 roll.mm, 100 * roll.coverage)
    return image.transform((width, image.height + 2 * pad), Image.Transform.MESH, mesh,
                           resample=Image.Resampling.BICUBIC, fillcolor="white")


def receipt_frame(gray, angle, turn, roll=None):
    """Die Papiermitte in die gedrehte Fläche abbilden, die Länge beibehalten."""
    if roll is None:
        roll = detect_roll(gray)
    if roll is None:
        return []
    h, w = gray.height, gray.width
    s, c = np.sin(np.radians(angle)), np.cos(np.radians(angle))
    middle = (roll.center - w / 2) * c
    offset = round(-middle if turn == 180 else middle)
    outer = round(roll.mm * PX_MM)
    height = int(np.ceil(h * c + w * abs(s))) + (2 if angle else 0)
    # Der Scanneruntergrund darf den Ausschnitt nicht über die Rollenkanten
    # hinaus aufziehen. Nur den leichten Kantenschatten ohne Druck ausblenden.
    a = np.asarray(gray)
    ink = (a < 185) & sensor_area(a)
    rows = np.flatnonzero(ink.any(axis=1))
    inner = outer - 2 * round(1.2 * PX_MM)
    if len(rows):
        delta = (rows + 0.5 - h / 2) * s - middle
        left = (ink.argmax(axis=1)[rows] - w / 2) * c + delta
        right = (w / 2 - ink[:, ::-1].argmax(axis=1)[rows]) * c + delta
        radius = max(-left.min(), right.max())
        inner = min(outer, max(inner, int(np.ceil(2 * radius)) + 8))
    logging.info("Bon: %d mm, Kanten auf %.0f %% der Bildhöhe, Winkel %.3f°.",
                 roll.mm, 100 * roll.coverage, angle)
    return ["-gravity", "center", "-crop", f"{inner}x{height}{offset:+d}+0",
            "+repage", "-extent", f"{outer}x{height}"]


def scanner_leader(pixels):
    """Nur freie Scannerfläche vor einer eindeutig erkennbaren Papierkante entfernen."""
    limit = min(round(25 * PX_MM), len(pixels) // 5)
    dark = pixels[:limit] < 185
    shadow = np.flatnonzero(dark.mean(axis=1) > 0.92)
    if len(shadow) < 3 or np.ptp(shadow) > 2 * PX_MM:
        return 0
    start, end = shadow[0], shadow[-1] + 1
    pad = round(PX_MM)
    if start < 3 * pad or end + 4 * pad >= len(pixels):
        return 0
    # Keine Schrift davor oder unmittelbar dahinter. Die beiden Längskanten
    # müssen erst an diesem Schatten beginnen, sonst könnte es ein Druckstrich sein.
    before = pixels[:start - pad]
    after = pixels[end + pad:end + 4 * pad]
    if (before < 215).sum() > 30 or (pixels[end + pad:end + 2 * pad] < 185).any():
        return 0
    limit = min(244, int(np.median(before)) - 7)
    for side in (after[:, :2 * pad], after[:, -2 * pad:]):
        if (side.min(axis=1) < limit).mean() < 0.75:
            return 0
    return int(end + pad)


def save_receipt(image, output, roll):
    """300 dpi beibehalten, nur farbneutrale Bons in Graustufen speichern."""
    gray = image.convert("L")
    if roll:
        pixels = np.asarray(gray)
        top, bottom = scanner_leader(pixels), scanner_leader(pixels[::-1])
        if top or bottom:
            box = (0, top, image.width, image.height - bottom)
            image, gray = image.crop(box), gray.crop(box)
    sample = np.asarray(image.reduce(4))
    # Scannerrauschen von Farbdruck unterscheiden, auch bei kleinen farbigen Logos.
    color = (np.ptp(sample, axis=2) > 40).mean() > 0.00015
    quality = 84
    if not color:
        image = gray
        hist = gray.histogram()
        # Bei kräftigem Druck den grauen Papierhintergrund aufhellen. Für
        # verblasste Vorlagen die Tonwerte unverändert lassen.
        size = gray.width * gray.height
        strong_ink = sum(hist[:175]) > 0.02 * size
        quality = 73 if strong_ink else 80
        if strong_ink and hist[255] < 0.5 * size:
            image = gray.point(lambda v: (v - 42) * 255 / (233 - 42))
        if roll:
            # Helle Kantenschatten nur ausblenden, wenn kein Druck hineinragt.
            margin = round(PX_MM)
            for left in (0, image.width - margin):
                box = (left, 0, left + margin, image.height)
                if sum(gray.crop(box).histogram()[:186]) <= 3:
                    image.paste(255, box)
    image.save(output, "JPEG", dpi=(300, 300), quality=quality, optimize=True)
    logging.info("Bon: %s, 300 dpi, %.0f kB.", "Farbe" if color else "Graustufen",
                 output.stat().st_size / 1000)


def prepare(page, measurement, receipt=False, back=False, roll=None):
    gray, (width, left, right) = measurement
    if receipt:
        roll = roll or detect_roll(gray)
        if roll and roll.path is not None:
            with Image.open(page) as original:
                aligned = straighten_bends(original.convert("RGB"), gray, roll)
            if rotation(aligned.convert("L")) == 180:
                aligned = aligned.transpose(Image.Transpose.ROTATE_180)
            output = page.with_name("pdf-" + page.stem + ".jpg")
            save_receipt(aligned, output, roll)
            return output
        if roll:
            left, right = roll.span(gray)
            roll = replace(roll, center=roll.center - left)
    else:
        left, right = 0, gray.width
    area = gray.crop((left, 0, right, gray.height))
    if back and blank_back(area):
        return None
    turn = rotation(area)
    tilt = roll.angle if roll else line_angle(area)
    frame = receipt_frame(area, tilt, turn, roll) if roll else []
    width = roll.mm if roll else width
    logging.info("%s: Papierbreite %s, erfasste Länge %.1f mm, Drehung %d°%s",
                 page.name, f"{width:.1f} mm" if width else "unklar", gray.height / PX_MM,
                 turn, " (Bon)" if receipt else "")
    # Beim Drehen auch die äußersten Ecken eines langen Bons erhalten.
    output = page.with_name("pdf-" + page.stem + ".jpg")
    padding = []
    if receipt and any((np.asarray(area.crop((0, y, area.width, y + 1))) < 5).mean() > 0.05
                       for y in (0, area.height - 1)):
        # Nur mit der Außenkante zusammenhängende schwarze Füllung der Drehung.
        padding = ["-bordercolor", "black", "-border", "1", "-fuzz", "2%", "-fill",
                   "white", "-draw", "color 0,0 floodfill", "-shave", "1x1", "+repage"]
    command = ["magick", page, "-crop", f"{right-left}x{gray.height}+{left}+0",
               "+repage", *padding, "-background", "white", "-rotate", str(turn - tilt),
               "+repage", *frame]
    if receipt:
        aligned = subprocess.run([*command, "-depth", "8", "ppm:-"], stdout=subprocess.PIPE,
                                 check=True, timeout=120)
        with Image.open(BytesIO(aligned.stdout)) as image:
            save_receipt(image, output, roll)
    else:
        subprocess.run([*command, "-units", "PixelsPerInch", "-density", "300",
                        "-quality", "84", "-define", "jpeg:optimize-coding=true", output],
                       check=True, timeout=120)
    return output


@dataclass(frozen=True)
class Prepared:
    image: Path
    receipt: bool = False


def scan_preferences():
    """Vor dem ersten Einzug prüfen, welche Seiten gespeichert werden sollen."""
    side = os.environ.get("SCANSNAP_RECEIPT_SIDE", "2")
    skip = os.environ.get("SCANSNAP_SKIP_BLANK_A4", "yes").lower()
    if side not in ("1", "2"):
        raise ValueError("SCANSNAP_RECEIPT_SIDE muss 1 oder 2 sein.")
    if skip not in ("yes", "no"):
        raise ValueError("SCANSNAP_SKIP_BLANK_A4 muss yes oder no sein.")
    return int(side), skip == "yes"


def prepare_batch(pages):
    receipt_side, skip_blank_a4 = scan_preferences()
    keep = []
    for first, second in zip(pages[::2], pages[1::2], strict=True):
        a = measure(first)
        b = measure(second)
        w1, w2 = a[1][0], b[1][0]
        roll_a, roll_b = detect_roll(a[0]), detect_roll(b[0])
        # Die beiden Sensoren liefern teils seitlich versetzte Bilder.
        # Zwei sicher erkannte Rollenbreiten haben Vorrang vor den Bildpositionen.
        center_a = sum(a[1][1:]) / 2
        center_b = b[0].width - sum(b[1][1:]) / 2
        if roll_a and roll_b:
            receipt = roll_a.mm == roll_b.mm
        else:
            roll = roll_a or roll_b
            consistent = (w1 and w2 and 45 <= min(w1, w2)
                          and max(w1, w2) <= RECEIPT_MM and abs(w1 - w2) <= 12)
            receipt = consistent and (abs(center_a - center_b) <= 12 * PX_MM
                                      or (roll and max(abs(roll.mm - w) for w in (w1, w2)) <= 10))
        if receipt:
            side = (first, a, roll_a) if receipt_side == 1 else (second, b, roll_b)
            path, measurement, roll = side
            keep.append(Prepared(prepare(path, measurement, receipt=True, roll=roll), True))
            continue
        for path, measurement, back in ((first, a, False), (second, b, True)):
            gray = measurement[0]
            is_a4 = a4_size(gray)
            if is_a4 and skip_blank_a4 and not a4_content(path, gray):
                logging.info("%s: A4 ohne erkennbare Schrift oder Zeichnung ausgelassen.", path.name)
                continue
            image = prepare(path, measurement, back=back and not is_a4)
            if image is not None:
                keep.append(Prepared(image))
    return keep


@dataclass
class Document:
    title: Title
    pages: list[Path]


def group_pages(recognized):
    documents = []
    for pdf, title in recognized:
        last = documents[-1] if documents else None
        new = last is None or title.folder == "Bons" or last.title.folder == "Bons"
        if not new and title.heading:
            same_type = title.folder == last.title.folder
            same_number = (title.reference and
                           title.reference.casefold() == last.title.reference.casefold())
            new = not (same_type and (same_number or title.continuation))
        if new:
            documents.append(Document(title, [pdf]))
        else:
            if not last.title.folder and title.folder:
                last.title = title
            last.pages.append(pdf)
    return documents


def recognize(page):
    """Eine Texterkennung liefert sowohl die Textschicht als auch die Sortierhilfe."""
    image = page.image
    subprocess.run(["tesseract", image.name, image.stem, "-l", "deu+eng",
                    "--dpi", "300", "-c", "thresholding_method=2",
                    "-c", "thresholding_kfactor=0.12", "txt", "pdf"],
                   cwd=image.parent, check=True, timeout=180,
                   env={**os.environ, "OMP_THREAD_LIMIT": "2"})
    title = Title("Bons") if page.receipt else classify(image.with_suffix(".txt").read_text(encoding="utf-8"))
    return image.with_suffix(".pdf"), title


def assemble(job, documents, scan_stem):
    """Zuerst alle Dokumente des Auftrags zusammensetzen und prüfen."""
    checked = []
    for index, document in enumerate(documents, 1):
        count = len(document.pages)
        pdf = document.pages[0]
        if count > 1:
            pdf = job / f"dokument-{index}.pdf"
            subprocess.run(["qpdf", "--empty", "--pages", *document.pages, "--", pdf],
                           check=True, timeout=max(60, 10 * count))
        if int(subprocess.check_output(["qpdf", "--show-npages", pdf], timeout=30)) != count:
            raise ValueError("Seitenzahl nach der Texterkennung stimmt nicht.")
        subprocess.run(["qpdf", "--check", pdf], stdout=subprocess.DEVNULL, check=True, timeout=60)
        folder = job.parent / document.title.folder
        folder.mkdir(mode=0o700, exist_ok=True)
        texts = (p.with_suffix(".txt").read_text(encoding="utf-8") for p in document.pages)
        name = document_stem(document.title, texts, scan_stem)
        checked.append((pdf, folder, count, name))
    return checked


def publish(job, stem, pages):
    prepared = prepare_batch(pages)
    documents = group_pages(recognize(page) for page in prepared)
    checked = assemble(job, documents, stem)
    published = []
    try:
        for pdf, folder, count, name in checked:
            seq = 1
            while True:
                suffix = "" if seq == 1 else f"-{seq}"
                dest = folder / f"{name}{suffix}.pdf"
                seq += 1
                try:
                    os.link(pdf, dest)
                    break
                except FileExistsError:
                    continue
            published.append((dest, count))
    except OSError:
        # Nur eigene Verknüpfungen dieses Auftrags zurücknehmen. Alle Rohdaten
        # und fertigen PDF-Dateien liegen dann noch im privaten Auftragsordner.
        for (src, *_), (dest, _) in zip(checked, published):
            if dest.exists() and dest.samefile(src):
                dest.unlink()
        raise
    shutil.rmtree(job)
    return published


def failed(job):
    logging.exception("Auftrag fehlgeschlagen: %s", job)
    if any(job.iterdir()):
        notify(f"Scan unvollständig. Zwischenstände sind gesichert in {job}", True)
    else:
        job.rmdir()
        notify("Scan fehlgeschlagen. Bitte Einzug und USB-Verbindung prüfen.", True)


def finish(job, stem, pages):
    try:
        published = publish(job, stem, pages)
    except Exception:
        failed(job)
        return
    if not published:
        notify("Alle Seiten waren leer. Keine PDF gespeichert.")
        return
    count = sum(n for _, n in published)
    skipped = len(pages) - count
    info = f"{count} {'Seite' if count == 1 else 'Seiten'}"
    if skipped:
        info += f", {skipped} ausgelassen"
    # Firmen und Belegnummern nur im Dateinamen und in der Desktopmeldung anzeigen.
    logging.info("Gespeichert: %d PDF(s), %s.", len(published), info)
    if len(published) == 1:
        dest = published[0][0]
        notify(f"{dest.name}\n{info} · {dest.parent}", log=False)
    else:
        folders = ", ".join(dict.fromkeys(dest.parent.name for dest, _ in published))
        notify(f"{len(published)} PDFs · {info}\n{folders}")


def capture(device, folder, worker):
    stem = datetime.now().strftime("Scan_%Y-%m-%d_%H-%M-%S")
    job = Path(tempfile.mkdtemp(prefix=f".{stem}-", dir=folder))
    try:
        logging.info("Scan-Taste gedrückt. Einzug gestartet.")
        scan = subprocess.run(["scanimage", "-d", device, *SCAN_OPTIONS,
                               "--batch=seite-%05d.pnm"], cwd=job, timeout=900)
        pages = sorted(job.glob("seite-*.pnm"))
        # SANE_STATUS_NO_DOCS (7) beendet bei manchen Versionen den Stapel.
        if scan.returncode not in (0, 7):
            scan.check_returncode()
        if not pages:
            job.rmdir()
            notify("Kein Papier im Einzug. Bitte Papier einlegen und die Scan-Taste drücken.")
            return
        if len(pages) % 2:
            raise ValueError("Duplex-Scan unvollständig.")
        notify("Einzug beendet. Die Texterkennung läuft.")
        worker.submit(finish, job, stem, pages)
    except Exception:
        failed(job)


def connected():
    for product in Path("/sys/bus/usb/devices").glob("*/idProduct"):
        try:
            if (product.read_text().strip() == "1630" and
                    product.with_name("idVendor").read_text().strip() == "04c5"):
                return True
        except OSError:  # während der Abfrage abgezogen
            continue
    return False


def main():
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    device = os.environ["SCANSNAP_DEVICE"]
    folder = Path(os.environ["SCANSNAP_FOLDER"])
    scan_preferences()
    if not folder.is_absolute():
        raise ValueError("SCANSNAP_FOLDER muss ein absoluter Pfad sein.")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    last = None
    with ThreadPoolExecutor(max_workers=1) as worker:
        while True:
            if not connected():
                state = "Warte auf den iX1400."
            elif subprocess.run(["pgrep", "-x", "-u", str(os.getuid()), "skanpage"],
                                stdout=subprocess.DEVNULL).returncode == 0:
                state = "Skanpage ist geöffnet. Tastenautomatik pausiert."
            else:
                status = subprocess.run([BUTTON, device]).returncode
                if status == PRESSED:
                    capture(device, folder, worker)
                    last = None
                    continue
                if status == PAUSE:
                    time.sleep(0.5)
                    continue
                state = "Scanner getrennt oder belegt. Neuer Versuch folgt."
            if state != last:
                logging.info(state)
                last = state
            time.sleep(2)


if __name__ == "__main__":
    main()
