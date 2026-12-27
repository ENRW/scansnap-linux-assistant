"""ScanSnap iX1400: lokale Stapelscans per Taste, mit durchsuchbarem PDF."""
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps

# Der Dienst läuft mit python -I. Nur das eigene Installationsverzeichnis
# für das lokale Modul freigeben, unabhängig vom aktuellen Arbeitsverzeichnis.
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from scan_names import Title, classify, confirm_header, document_stem, needs_header_check
from scan_ocr import corrected_stream, refine
from scan_progress import Progress


class Mode(Enum):
    AUTO = "Automatik"
    SIMPLE = "Einfacher Scan"
    DUPLEX = "A4-Duplex"


BUTTON = Path(__file__).with_name("button")
# Impulszahl, Rückgabecode aus button.c, Modus und Vorschau zusammenhalten.
PRESS_MODES = {
    "1": (10, Mode.SIMPLE, "Eine A4-PDF ohne leere Seiten"),
    "2": (12, Mode.AUTO, "Belege trennen und benennen"),
    "3": (13, Mode.DUPLEX, "Eine A4-PDF mit allen Vorder- und Rückseiten"),
}
BUTTON_MODES = {code: mode for code, mode, _ in PRESS_MODES.values()}
PAUSE = 11
SCAN_OPTIONS = [
    "--source", "ADF Duplex", "--mode", "Color", "--resolution", "300",
    "--page-width", "215.87", "--page-height", "1000", "--overscan=On",
    "-x", "221.1", "-y", "1012", "--ald=yes", "--swdeskew=no",
    "--swcrop=no", "--format=pnm",
]
PX_MM = 300 / 25.4
A4_PIXELS = (round(210 * PX_MM), round(297 * PX_MM))
A4_POINTS = tuple(round(mm * 72 / 25.4, 6) for mm in (210, 297))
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


def preview_press(count, previous_id):
    """Pro Tastensequenz eine kurzlebige Meldung ohne Rückfrage anzeigen."""
    _, mode, detail = PRESS_MODES[count]
    command = ["notify-send", "--app-name=ScanSnap", "--icon=scanner", "--print-id",
               "--expire-time=2200", "--hint=boolean:transient:true",
               "--hint=boolean:suppress-sound:true"]
    if previous_id:
        command.append(f"--replace-id={previous_id}")
    try:
        number = subprocess.check_output(
            [*command, f"ScanSnap · {count}× {mode.value}", detail],
            stderr=subprocess.DEVNULL, timeout=0.5, text=True).strip()
        if number.isdecimal():
            return number
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass  # Auch ohne Desktop oder bei verzögerter Antwort weiter scannen.
    return previous_id


def wait_for_button(device):
    # Der C-Helfer zählt während der Desktopmeldung unabhängig weiter.
    # Eine neue Sequenz darf keine Meldung eines anderen Auftrags ersetzen.
    with subprocess.Popen([BUTTON, device], stdout=subprocess.PIPE,
                          text=True, encoding="ascii", errors="replace") as helper:
        notification = None
        for line in helper.stdout:
            count = line.strip()
            if count in PRESS_MODES:
                notification = preview_press(count, notification)
        return helper.wait()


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


def a4_size(gray, width=None):
    # Der Einzug liefert zusätzlich die Ränder der Scannerfläche (Overscan).
    return ((width is None or width >= 198) and 198 <= gray.width / PX_MM <= 225
            and 293 <= gray.height / PX_MM <= 318)


def paper_origin(pixels, length):
    """Die Kanten des begradigten Blatts im Overscan suchen, nicht den Text."""
    extra = len(pixels) - length
    center = extra // 2
    if extra < 6:
        return center

    def edge(side):
        radius = min(center, round(5 * PX_MM))
        start = center - radius
        # Der Median quer zum Rand unterdrückt Schrift und einzelne Löcher.
        strip = side[start:center + radius, side.shape[1] // 10:-side.shape[1] // 10:8]
        profile = np.median(strip, axis=1)
        dark = np.flatnonzero(profile < 210)
        if len(dark) >= 3 and np.ptp(dark) < 2 * PX_MM:
            # Der iX1400 wirft an einer Querkante einen dunklen Schatten.
            shadow = (strip[dark] < 210).any(axis=0)
            if profile[dark].min() < 175 and shadow.mean() > 0.9:
                # Auch bei leichter Neigung das Ende des Schattens erfassen.
                end = min(len(strip), dark[-1] + round(PX_MM))
                last = end - (strip[:end, shadow][::-1] < 210).argmax(axis=0)
                return start + int(np.percentile(last, 98)) + 1, True
        # Ein dunkler Scannerhintergrund kann direkt am Papier enden.
        if profile[0] < 150 and profile[-1] > 210:
            return start + int(np.argmax(profile > 200)), True
        peak = int(profile.argmin())
        if 0 < peak < len(profile) - 1 and profile[peak] < np.median(profile) - 9:
            return start + peak, False
        return None, False

    left, first = edge(pixels)
    right, last = edge(pixels[::-1])
    if first != last:
        return left if first else extra - right
    if left is not None and right is not None and abs(left + right - extra) < 3 * PX_MM:
        return round((left + extra - right) / 2)
    return center


def protect_side_edges(pixels, x, width):
    """Den A4-Rahmen nur dann verschieben, wenn er durch Druck schneiden würde."""
    room = min(x, pixels.shape[1] - x - width, round(4 * PX_MM))
    if room < 2:
        return x
    for edge, sign in ((x, 1), (x + width - 1, -1)):
        # Nur zusammenhängende Einträge beiderseits der Schnittlinie.
        # Ein langer senkrechter Scannerrand ist kein solcher Eintrag.
        rows = (pixels[:, edge] < 150) & (pixels[:, edge - sign] < 150)
        if not 6 <= rows.sum() <= len(rows) // 2:
            continue
        outside = edge - sign * np.arange(1, room + 1)
        last = np.flatnonzero((pixels[:, outside] < 150).any(axis=0))[-1] + 1
        shift = min(room, last + round(PX_MM))
        other = edge + sign * (width - 1 - np.arange(shift + round(PX_MM)))
        if pixels[:, other].min() >= 200:
            return x - sign * shift
    return x


def crop_a4(image, *, protect_print=False):
    """A4 bei 300 dpi ohne Verzerrung, bei fehlendem Rand weiß unterlegen."""
    width, height = A4_PIXELS
    pixels = np.asarray(image.convert("L"))
    x = paper_origin(pixels.T, width)
    y = paper_origin(pixels, height)
    if protect_print and y >= 0:
        x = protect_side_edges(pixels[y:y + height], x, width)
    sheet = Image.new(image.mode, A4_PIXELS, "white")
    sheet.paste(image, (-x, -y))
    return sheet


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
    # Vereinzelte Punkte entlang einer Falte bilden keine zusammenhängenden Striche.
    neighbors = ((fields[:, 1:] & fields[:, :-1]).sum(axis=(1, 2)) +
                 (fields[:, :, 1:] & fields[:, :, :-1]).sum(axis=(1, 2)))
    return bool((neighbors >= 22).any())


def crossing_marks(faint, slope, offset, radius, *, fold=False):
    """Blasse Striche neben einem Schatten in einem 5-mm-Bereich schützen."""
    y, x = np.nonzero(faint)
    distance = abs(y - (slope * x + offset))
    near = (distance > radius) & (distance < radius + 3 * PX_MM / 2)
    if near.sum() < 12:
        return False
    counts = np.bincount(x[near], minlength=faint.shape[1])
    groups = np.convolve(counts, np.ones(30, dtype=int), mode="same") >= 12
    if not fold or not groups.any():
        return bool(groups.any())
    # Eine zweite parallele Schattenlinie ist kein kreuzender Strich.
    strokes = np.zeros_like(faint)
    strokes[y[near], x[near]] = True
    crossing = strokes[:-2] & strokes[1:-1] & strokes[2:] & groups
    # Ein einzelnes Tripel zwischen zwei Schatten kann auch aus Rauschen
    # stammen. Ein vierter Punkt oder eine zweite Spur daneben genügt.
    return bool(np.convolve(crossing.sum(axis=0), np.ones(30), mode="same").max() >= 2)


def ignore_folds(mask, pixels, faint):
    """Nur schwache, fast durchgehende Knickspuren auf sonst dünn belegtem Papier."""
    for ink, gray, light in ((mask, pixels, faint), (mask.T, pixels.T, faint.T)):
        y, x = np.nonzero(ink)
        height, width = ink.shape
        # Auch eine unterbrochene Falte muss über das Blatt hinweg nachweisbar sein.
        radius = round(4 * PX_MM / 2)
        if len(x) < width / 6 or height <= 2 * radius:
            continue
        rows = np.bincount(y, minlength=height)
        counts = np.convolve(rows, np.ones(2 * radius + 1, dtype=int), mode="same")
        for _ in range(3):
            center = counts.argmax()
            if counts[center] < width / 6:
                break
            counts[max(0, center - 2 * radius):center + 2 * radius + 1] = 0
            band = abs(y - center) <= radius
            u, v = x[band], y[band]
            if np.ptp(u) < 0.75 * width or len(np.unique(u)) < width / 6:
                continue
            slope, offset = np.polyfit(u, v, 1)
            distance = abs(v - (slope * u + offset))
            # Keine Schriftzeile ausblenden. Die Schatten müssen hell, dünn
            # und über mindestens sieben von acht Abschnitten verteilt sein.
            tolerance = 0.75 * PX_MM / 2
            on_fold = (distance <= tolerance) & (gray[v, u] >= 170)
            if (abs(slope) > 0.06 or on_fold.mean() < 0.9
                    or len(np.unique(8 * u[on_fold] // width)) < 7
                    or np.median(gray[v, u]) < 200):
                continue
            top = max(0, center - 2 * radius)
            strip = slice(top, center + 2 * radius)
            if crossing_marks(light[strip], slope, offset - top, tolerance, fold=True):
                # Auch vor dem Zuschnitt können einzelne blasse Buchstaben
                # erst mit der feineren Maske zusammenhängend erkennbar sein.
                ink[strip] |= light[strip]
            else:
                ink[v[on_fold], u[on_fold]] = False


def folded_tear(margin, pixels, faint, scale):
    """Zwei Schatten am gelochten Rand mit hellem Papier dazwischen und schmaler Spitze."""
    y, x = np.nonzero(margin)
    if not 80 <= len(y) <= 500:
        return
    near = abs(y - np.median(y)) < 10 * scale
    y, x = y[near], x[near]
    if (len(x) < 80 or x.min() > 1 or not 5 * scale <= x.max() < margin.shape[1] - 2
            or np.ptp(y) > 15 * scale or np.median(pixels[y, x]) < 155
            or np.count_nonzero(pixels[y, x] < 100) > 0.03 * len(x)):
        return
    # Am Blattrand öffnet sich die Falte. Im Inneren laufen die Kanten zusammen.
    outer = np.unique(y[x < scale])
    tip = y[x >= x.max() - 2 * scale]
    if (len(outer) < 8 or len(tip) < 8 or np.ptp(tip) > 2.5 * scale
            or len(np.unique(x)) < 0.75 * x.max()):
        return
    gap = np.diff(outer).argmax()
    top, bottom = outer[gap:gap + 2]
    if (gap < 2 or len(outer) - gap < 4 or bottom - top < 3 * scale
            or not top < np.median(tip) < bottom):
        return
    flap = pixels[top:bottom, :round(2 * scale)]
    if np.count_nonzero(flap >= 252) < 20 or np.median(pixels) >= 252:
        return
    # Ein Haken neben der Rissspitze darf nicht zusammen mit ihr verschwinden.
    start = int(0.4 * x.max()) + 1
    inner = x >= start
    if len(np.unique(x[inner])) < 8:
        return
    slope, offset = np.polyfit(x[inner], y[inner], 1)
    if np.std(y[inner] - slope * x[inner]) > 3:
        return
    if not crossing_marks(faint[:, start:], slope, offset + slope * start, 1.25 * scale):
        margin[y, x] = False


def ignore_folded_corners(mask, pixels, faint):
    """Nur einen dünnen Schatten von einer Blattkante zur benachbarten ausblenden."""
    scale = PX_MM / 2
    size = round(12 * scale)
    for dy in (1, -1):
        for dx in (1, -1):
            corner = np.s_[::dy, ::dx]
            ink = mask[corner][:size, :size]
            if not (ink[:3].any() and ink[:, :3].any()):
                continue
            gray = pixels[corner][:size, :size]
            y, x = np.nonzero(faint[corner][:size, :size])
            # Beide Enden müssen die Kanten erreichen, der Schatten darf
            # weder tiefschwarz sein noch sich ins Blattinnere fortsetzen.
            if (min(x.max(), y.max()) < 4 * scale or max(x.max(), y.max()) >= size - 2
                    or gray[y, x].min() < 135 or np.median(gray[y, x]) < 180):
                continue
            # Mit 45° gedrehten Koordinaten auch geknickte Konturen prüfen.
            # Pro Diagonale nur eine schmale Spur zulassen, ohne Verzweigungen.
            along, across = x - y + size, x + y
            lo, hi = np.full(2 * size, 2 * size), np.zeros(2 * size, dtype=int)
            np.minimum.at(lo, along, across)
            np.maximum.at(hi, along, across)
            if (np.count_nonzero(hi) < 0.85 * np.ptp(along) or (hi - lo).max() > 1.5 * scale
                    or across.min() < 3 * scale):
                continue
            # Aufgeworfenes Papier erzeugt innerhalb der Kontur einen hellen Reflex.
            v, u = np.indices(gray.shape)
            inner = gray[v + u < across.min()]
            if np.median(gray) < 252 and np.mean(inner >= 252) > 0.12:
                ink[y, x] = False


def folded_barcode(margin, pixels, faint, scale):
    """Ein auf den gelochten Rand umgeschlagenes Stück eines Strichcodes."""
    rows = np.nonzero(margin)[0]
    if not 400 <= len(rows) <= 3000:
        return
    # Nur die Umgebung des Risses betrachten. Die Lochungen und entfernte
    # Notizen dürfen weder in die Messung noch in die Korrektur eingehen.
    center, radius = int(np.median(rows)), round(18 * scale)
    window = slice(max(0, center - radius), center + radius)
    margin, pixels, faint = margin[window], pixels[window], faint[window]
    y, x = np.nonzero(margin)
    if len(y) < 400 or x.min() > 2:
        return
    extent = x.max()
    if (not 6 * scale <= extent < margin.shape[1] - 2 or np.ptp(y) > 24 * scale
            or np.median(pixels) >= 252):
        return
    # Zwei gegenläufige Schatten müssen vom Rand bis zur gleichen Spitze
    # reichen. Die äußersten Spalten sind durch Knick und Spitze unscharf.
    cols = np.arange(round(scale), round(extent * 0.92))
    top = margin[:, cols].argmax(axis=0)
    bottom = len(margin) - 1 - margin[::-1, cols].argmax(axis=0)
    paired = bottom - top >= scale
    if paired.mean() < 0.85:
        return
    cols = cols[paired]
    slopes = []
    for boundary in (top[paired], bottom[paired]):
        slope, intercept = np.polyfit(cols, boundary, 1)
        if np.percentile(abs(slope * cols + intercept - boundary), 90) > 0.8 * scale:
            return
        slopes.append((slope, intercept))
    (a, b), (c, d) = slopes
    if (a < 0.3 or c > -0.3 or d - b < 7 * scale
            or abs((a - c) * extent + b - d) > 2 * scale):
        return
    # Schwarze Striche nur innerhalb der Kontur zulassen. Einen hellen
    # Reflex am Falz und mindestens drei getrennte Balken nachweisen.
    v, u = np.indices(margin.shape)
    distance = np.maximum(a * u + b - v, v - c * u - d)
    if (np.count_nonzero((distance < 0) & (u < 3 * scale) & (pixels >= 252)) < 30
            or np.count_nonzero(faint & (distance > scale)) >= 12):
        return
    dark = pixels < 90
    if (dark & (distance > 0)).any():
        return
    bars = np.count_nonzero(np.diff(dark, axis=0), axis=0) >= 6
    if bars.sum() >= 2 * scale:
        margin[distance <= scale] = False


def ignore_punches(mask, pixels=None, faint=None):
    """Nur in der Prüfmaske zwei Lochungen im Abstand von 80 mm ausblenden."""
    scale = PX_MM / 2
    for direction in (1, -1):
        edge = mask[:, ::direction]
        holes = []
        for offset in (-40, 40):
            top = round(len(edge) / 2 + (offset - 10) * scale)
            y, x = np.nonzero(edge[top:top + round(20 * scale), :round(18 * scale)])
            if not 100 <= len(y) <= 650:
                break
            cx, cy = int(np.median(x)), int(np.median(y))
            if (np.hypot(x - cx, y - cy) < 5 * scale).mean() < 0.9:
                break
            holes.append((cx, cy + top))
        if len(holes) != 2:
            continue
        (x1, y1), (x2, y2) = holes
        if abs(x2 - x1) > 4 * scale or abs(y2 - y1 - 80 * scale) > 4 * scale:
            continue
        for x, y in holes:
            r = round(5 * scale)
            edge[y-r:y+r, max(0, x-r):x+r] = False
        # Bei gelochten Stapeln bleiben gelegentlich zwei kleine Einstiche
        # einer Heftklammer in der Ecke oder ein schmaler Riss am Rand.
        for side in (edge, edge[::-1]):
            corner = side[:round(18 * scale), :round(20 * scale)]
            y, x = np.nonzero(corner)
            if 30 <= len(x) <= 160:
                left, right = x < 9 * scale, x >= 9 * scale
                if (min(left.sum(), right.sum()) >= 12 and
                        7 * scale < np.median(x[right]) - np.median(x[left]) < 14 * scale
                        and np.ptp(y) < 10 * scale):
                    corner[:] = False
        # An einem gelochten Rand kann ein schräger Einriss einen Schatten
        # werfen. Seine Spitze ist teils heller als die Erkennungsschwelle.
        margin = edge[:, :round(11 * scale)]
        if pixels is not None and faint is not None:
            stripe = np.s_[:, ::direction]
            depth = margin.shape[1]
            folded_tear(margin, pixels[stripe][:, :depth], faint[stripe][:, :depth], scale)
            depth = round(15 * scale)
            folded_barcode(edge[:, :depth], pixels[stripe][:, :depth], faint[stripe][:, :depth], scale)
        y, x = np.nonzero(margin)
        if not 25 <= len(x) <= 260:
            continue
        near = abs(y - np.median(y)) < 5 * scale
        x, y = x[near], y[near]
        if len(x) < 25 or np.ptp(x) < 4.5 * scale:
            continue
        across, along = np.linalg.eigvalsh(np.cov(x, y))
        if pixels is not None and np.median(pixels[:, ::direction][y, x]) < 155:
            continue
        line = 60 <= len(x) <= 200 and x.min() <= 2 and np.ptp(x) >= 6 * scale and across < 6
        # Für unterbrochene Schatten zusätzlich Schräglage, Helligkeit und
        # Streuung prüfen. Dunkle Schrift und Häkchen am Rand behalten.
        shadow = (pixels is not None and x.min() <= 5 * scale and x.max() >= 6 * scale
                  and 0.3 <= np.ptp(y) / np.ptp(x) <= 1.1 and across < 12
                  and along > 18 * across)
        if line or shadow:
            margin[y, x] = False


def page_content(page, gray, *, a4):
    """Beide Seiten unabhängig prüfen. Dafür ist keine erfolgreiche OCR nötig."""
    small = gray.reduce(2)
    w, h = small.size
    if min(w, h) < 60:
        return True
    # Nur die Messung verkleinern. Die PDF behält den vollständigen Scan.
    dx = max(12, round((w - 210 * PX_MM / 2) / 2) + 12) if a4 else 12
    dy = max(12, round((h - 297 * PX_MM / 2) / 2) + 12) if a4 else 12
    region = np.s_[dy:-dy, dx:-dx]
    pixels = np.asarray(small, dtype=np.int16)[region]
    local = np.asarray(small.filter(ImageFilter.BoxBlur(6)), dtype=np.int16)[region]
    paper = int(np.argmax(small.histogram()))
    contrast = local - pixels
    ink = (contrast >= 22) | (pixels <= paper - 52)
    if a4:
        # Schwächeren Kontrast nur als Gegenprobe nutzen, sonst scheint
        # bei dünnem Papier der Druck der Vorderseite durch.
        faint = (contrast >= 15) | ink if np.count_nonzero(ink) < ink.size // 100 else None
        ignore_punches(ink, pixels, faint)
        if faint is not None:
            ignore_folds(ink, pixels, faint)
            ignore_folded_corners(ink, pixels, faint)
    if has_strokes(ink):
        return True
    # Helle farbige Stifte können in Graustufen fast unsichtbar sein.
    with Image.open(page) as original:
        if original.mode != "RGB":
            return False
        saturation = np.ptp(np.asarray(original.reduce(2))[region], axis=2)
    return has_strokes(saturation > int(np.median(saturation)) + 36)


def a4_content(page, gray):
    return page_content(page, gray, a4=True)


def measure(page):
    with Image.open(page) as image:
        gray = image.convert("L")
    return gray, paper_width(gray)


def line_angle(gray, default=0.0, *, precise=False):
    """Der richtige Winkel bündelt die Druckpunkte in wenigen horizontalen Zeilen."""
    data = np.asarray(gray.reduce(2))
    h, w = data.shape
    ink = data < 155 if precise else (data < 179) & (data > 8)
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
        if precise:
            # Quadratische Gewichte verteilen jeden Punkt auf drei Zeilen.
            # So haben ganzzahlige Zeilen (besonders bei 0°) keinen Vorteil.
            hist = np.bincount(idx, weights=0.5 * (1 - fraction)**2, minlength=h + 2 * w)
            hist[1:] += np.bincount(idx, weights=0.75 - (fraction - 0.5)**2, minlength=len(hist) - 1)
            hist[2:] += np.bincount(idx, weights=0.5 * fraction**2, minlength=len(hist) - 2)
            hist = np.convolve(hist, [1, 2, 1], mode="same")
            return np.sum(hist * hist)
        hist = np.bincount(idx, weights=1 - fraction, minlength=h + 2 * w)
        hist[1:] += np.bincount(idx, weights=fraction, minlength=len(hist) - 1)
        return np.sum(hist * hist)

    angles = np.arange(-6, 6.01, 0.25)
    scores = np.array([score(a) for a in angles])
    peak = angles[scores.argmax()]
    if abs(peak) == 6 or scores.max() < np.median(scores) * 1.06:
        return default
    best = max(peak + np.arange(-0.25, 0.251, 0.025), key=score)
    return round(float(best), 3) if precise or abs(best) >= 0.08 else 0.0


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
    width = roll.mm if roll else width
    logging.info("%s: Papierbreite %s, erfasste Länge %.1f mm, Drehung %d°%s",
                 page.name, f"{width:.1f} mm" if width else "unklar", gray.height / PX_MM,
                 turn, " (Bon)" if receipt else "")
    output = page.with_name("pdf-" + page.stem + ".jpg")
    if not receipt and a4_size(gray, width):
        with Image.open(page) as original:
            save_a4(original, output, turn)
        return output
    # Beim Drehen auch die äußersten Ecken eines langen Bons erhalten.
    tilt = roll.angle if roll else line_angle(area)
    frame = receipt_frame(area, tilt, turn, roll) if roll else []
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


def a4_edge_angle(gray, *, check_inner=False):
    """Neigung des schmalen Einzugsschattens im oberen A4-Rand messen."""
    center = (gray.height - A4_PIXELS[1]) // 2
    radius = round(7 * PX_MM)
    if not radius <= center <= round(12 * PX_MM) or gray.width < A4_PIXELS[0]:
        return 0.0
    # Nur die mittleren 80 % des Rands betrachten. Eine Kante muss fast
    # durchgehend, schmal und gerade sein, auch auf einem leeren Blatt.
    strip = np.asarray(gray.crop((gray.width // 10, center - radius,
                                  gray.width * 9 // 10, center + radius)))[:, ::6]
    dark = strip < 175
    thickness = dark.sum(axis=0)
    columns = (thickness >= 4) & (thickness <= 2 * PX_MM)
    if columns.mean() < 0.9:
        return 0.0
    x = np.flatnonzero(columns) * 6
    y = dark[:, columns].argmax(axis=0)
    slope, offset = np.polyfit(x, y, 1)
    if (np.abs(y - (slope * x + offset)) < 2).mean() < 0.9:
        if not check_inner:
            return 0.0
        # Die Breite des Schattens kann sich über das Blatt ändern.
        # Seine papierseitige Kante bleibt dabei oft durchgehend gerade.
        y = len(strip) - 1 - dark[::-1, columns].argmax(axis=0)
        slope, offset = np.polyfit(x, y, 1)
        if (np.abs(y - (slope * x + offset)) < 2).mean() < 0.9:
            return 0.0
    angle = float(np.degrees(np.arctan(slope)))
    return angle if 0.08 <= abs(angle) <= 3.5 else 0.0


def has_separate_lines(area, angle):
    """Mehrere breite Druckzeilen statt einer einzelnen Linie oder Randnotiz."""
    data = np.asarray(area.reduce(2))
    y, x = np.nonzero(data < 155)
    if not len(x):
        return False
    rows = np.rint(y - x * np.tan(np.radians(angle))).astype(int)
    rows -= rows.min()
    width = data.shape[1]
    left = np.bincount(rows[x < 0.4 * width], minlength=rows.max() + 1)
    right = np.bincount(rows[x > 0.6 * width], minlength=rows.max() + 1)
    wide = np.flatnonzero((left >= 4) & (right >= 4))
    return len(wide) >= 8 and np.ptp(wide) >= 2 * PX_MM and np.diff(wide).max() >= 3


def balanced_alignment(angles, readings, fallback):
    """Kleine wechselnde Neigungen an der größten Restschieflage ausrichten."""
    # Die schmalen Messfenster liegen etwa bei 15, 50 und 92 % der Höhe.
    # Bei kleinem Unterschied zwischen den Enden reicht eine Drehung.
    drift = readings[2] - readings[0]
    if abs(drift) < 100:
        drift = 0
    residuals = [value - position * drift for sample in (angles, readings)
                 for value, position in zip(sample, (-0.35, 0, 0.42))]
    # Die Mitte zwischen den Extremen minimiert den größten Restwinkel.
    tilt = (min(residuals) + max(residuals)) / 2
    worst = max(residuals) - tilt
    previous = max(abs(a - fallback) for a in angles + readings)
    if worst > 175 or previous - worst < 35 or abs(tilt) > 3500:
        return None
    return tilt / 1000, drift / 1000


def confirmed_alignment(gray, angles, fallback):
    """Nur Abweichungen korrigieren, die in engeren Fenstern erneut messbar sind."""
    top, middle, bottom = angles
    span = abs(top - bottom)
    if max(map(abs, angles)) > 3500:
        return None
    direction = 1 if bottom > top else -1
    gradual = (300 <= span <= 1000
               and min(direction * (middle - top), direction * (bottom - middle)) >= 50)
    if not gradual and (max(angles) - min(angles) > 500
                        or max(abs(a - fallback) for a in angles) < 120):
        return None
    # Schmalere Fenster begrenzen den Einfluss von Logos, Abbildungen
    # und einzelnen Tabellenlinien auf die Messung der ganzen Drittel.
    h, x = gray.height, round(7 * PX_MM)
    readings = []
    for (start, end), expected in zip(((9, 22), (36, 62), (86, 97)), angles):
        area = gray.crop((x, start * h // 100, gray.width - x, end * h // 100))
        value = line_angle(area, default=None, precise=True)
        if (value is None or abs(round(value * 1000) - expected) > 125
                or (not gradual and not has_separate_lines(area, value))):
            return None
        readings.append(round(value * 1000))
    if not gradual:
        return balanced_alignment(angles, readings, fallback)
    top, middle, bottom = readings
    drift = bottom - top
    # Mindestens ein Fünftel der Änderung muss auf jeder Seite der
    # Mitte nachweisbar sein. Eine isoliert schräge Fußzeile genügt nicht.
    if (abs(drift) > 1000 or min(direction * (middle - top),
                                 direction * (bottom - middle)) < max(75, abs(drift) / 5)):
        return None
    return (top + 2 * middle + bottom) / 4000, drift / 1000


def a4_print_alignment(gray, *, verify_drift=False):
    """Neigung in der Blattmitte und Änderung von oben nach unten in Grad."""
    x, y = round(7 * PX_MM), round(8 * PX_MM)
    third = gray.height // 3
    angles = []
    # Alle drei Bereiche unabhängig messen. line_angle liefert Tausendstel
    # Grad. In dieser Einheit bleiben auch die Grenzvergleiche exakt.
    for top, bottom in ((y, third), (third, 2 * third), (2 * third, gray.height - y)):
        area = gray.crop((x, top, gray.width - x, bottom))
        angle = line_angle(area, default=None, precise=True)
        if angle is not None:
            angles.append(round(angle * 1000))
    # Bei widersprüchlichen Ergebnissen oder fehlender Schrift die Kante verwenden.
    if not angles:
        return 0.0, 0.0
    tilt = sum(angles[:2]) / len(angles[:2])
    limit = 1000 if len(angles) == 1 else 3500
    fallback = tilt if 120 <= abs(tilt) <= limit else 0
    if len(angles) == 3:
        top, middle, bottom = angles
        tilt = (top + 2 * middle + bottom) / 4
        drift = bottom - top
        # Nur einen kleinen, stetigen Verlauf ausgleichen. Eine einzelne
        # schiefe Fußzeile ist kein Grund, das ganze Blatt zu verformen.
        # Die Mitte darf um höchstens 0,15° und höchstens 40 % der
        # gesamten Änderung vom Mittelwert der beiden Enden abweichen.
        deviation = abs(middle - (top + bottom) / 2)
        if (120 <= abs(drift) <= 650 and abs(tilt) <= 3500
                and deviation <= 150 and 5 * deviation <= 2 * abs(drift)):
            return tilt / 1000, drift / 1000
        if verify_drift:
            correction = confirmed_alignment(gray, angles, fallback)
            if correction is not None:
                return correction
    if max(angles) - min(angles) > 750:
        return 0.0, 0.0
    return fallback / 1000, 0.0


def align_varying_lines(sheet, angle, drift):
    """Eine stetige Korrektur ohne Naht zwischen Kopf, Text und Fußzeile."""
    w, h = sheet.size
    sin, cos = np.sin(np.radians(angle)), np.cos(np.radians(angle))
    delta = np.radians(drift)
    # Die Rückabbildung der vier Ecken interpoliert den vertikalen Versatz
    # über die Blatthöhe. Genug Platz zum Schutz der äußeren Ecken lassen.
    x = w / 2 + np.ceil(h * abs(sin) / 2) + 2
    y = h / 2 + np.ceil(w * (abs(sin) + abs(delta) / 2) / 2) + 2
    corners = []
    for u, v in ((-x, -y), (-x, y), (x, y), (x, -y)):
        corners.extend((w / 2 + u * cos - v * sin,
                        h / 2 + u * (sin + delta * v / h) + v * cos))
    return sheet.transform((int(2 * x), int(2 * y)), Image.Transform.QUAD, corners,
                           resample=Image.Resampling.BICUBIC, fillcolor="white")


def straighten_a4(sheet, *, verify_drift=False):
    """Die Druckzeilen begradigen und auch randnahe Einträge erhalten."""
    angle, drift = a4_print_alignment(sheet.convert("L"), verify_drift=verify_drift)
    if not angle and not drift:
        return sheet
    if drift:
        rotated = align_varying_lines(sheet, angle, drift)
    else:
        rotated = sheet.rotate(angle, resample=Image.Resampling.BICUBIC,
                               expand=True, fillcolor="white")
    w, h = rotated.size
    x, y = (w - sheet.width) // 2, (h - sheet.height) // 2
    margins = ((0, 0, w, y), (0, h - y, w, h), (0, 0, x, h), (w - x, 0, w, h))
    if any(rotated.crop(box).convert("L").getextrema()[0] < 200 for box in margins):
        return ImageOps.pad(rotated, sheet.size, method=Image.Resampling.LANCZOS, color="white")
    return rotated.crop((x, y, x + sheet.width, y + sheet.height))


def save_a4(original, dest, turn, *, duplex=False):
    """Erst am Einzug ausrichten, dann die Druckzeilen auf dem Blatt messen."""
    # Der Einzugsschatten liegt unabhängig von der Textrichtung am selben
    # Sensorende. Ihn vor der Feinkorrektur aus dem Bild schneiden.
    image = original.transpose(Image.Transpose.ROTATE_180)
    refine_print = not duplex and a4_size(original)
    tilt = a4_edge_angle(image.convert("L"), check_inner=refine_print)
    if tilt:
        image = image.rotate(tilt, resample=Image.Resampling.BICUBIC,
                             expand=True, fillcolor="white")
    sheet = crop_a4(image, protect_print=refine_print)
    if turn == 0:
        sheet = sheet.transpose(Image.Transpose.ROTATE_180)
    if a4_size(original):
        sheet = straighten_a4(sheet, verify_drift=refine_print)
    sheet.save(dest, "JPEG", dpi=(300, 300), quality=84, optimize=True)


def fixed_a4(page, *, skip_blank=False):
    """Den A4-Ausschnitt des iX1400 in den beiden unsortierten Modi übernehmen."""
    dest = page.with_name("pdf-" + page.stem + ".jpg")
    with Image.open(page) as original:
        if skip_blank:
            gray = original.convert("L")
            if a4_size(gray) and not a4_content(page, gray):
                logging.info("%s: Leere Seite ausgelassen.", page.name)
                return None
        # Der Duplex-Modus kommt weiterhin ganz ohne Texterkennung aus.
        save_a4(original, dest, rotation(gray) if skip_blank else 180, duplex=not skip_blank)
    if skip_blank:
        # Erst im A4-Ausschnitt liegen Lochungen an ihrer Sollposition.
        with Image.open(dest) as result:
            if not a4_content(dest, result.convert("L")):
                logging.info("%s: Nach Zuschnitt leer, ausgelassen.", page.name)
                return None
    return Prepared(dest)


def prepare_batch(pages, progress=None, *, mode=Mode.AUTO):
    receipt_side, skip_blank_a4 = scan_preferences()
    keep = []
    pairs = zip(pages[::2], pages[1::2], strict=True)
    sheets = len(pages) // 2
    for index, (first, second) in enumerate(pairs):
        if progress:
            stage = {Mode.SIMPLE: "Auf A4 zuschneiden und leere Seiten prüfen",
                     Mode.DUPLEX: "Beide Seiten zuschneiden",
                     Mode.AUTO: "Papierformat prüfen"}[mode]
            progress.update(f"{stage} · Blatt {index + 1} von {sheets}",
                            (50 if mode is Mode.AUTO else 90) * index // sheets)
        if mode in (Mode.SIMPLE, Mode.DUPLEX):
            for path in (first, second):
                page = fixed_a4(path, skip_blank=mode is Mode.SIMPLE)
                if page is not None:
                    keep.append(page)
            continue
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
            if progress:
                progress.update(f"Bon zuschneiden · Blatt {index + 1} von {sheets}", 50 * index // sheets)
            side = (first, a, roll_a) if receipt_side == 1 else (second, b, roll_b)
            path, measurement, roll = side
            keep.append(Prepared(prepare(path, measurement, receipt=True, roll=roll), True))
            continue
        for path, measurement, back in ((first, a, False), (second, b, True)):
            if progress:
                side = "Rückseite" if back else "Vorderseite"
                progress.update(f"{side} prüfen und zuschneiden · Blatt {index + 1} von {sheets}",
                                50 * (2 * index + int(back)) // (2 * sheets))
            gray = measurement[0]
            is_a4 = a4_size(gray, measurement[1][0])
            if is_a4 and skip_blank_a4 and not a4_content(path, gray):
                logging.info("%s: A4 ohne erkennbare Schrift oder Zeichnung ausgelassen.", path.name)
                continue
            image = prepare(path, measurement, back=back and not is_a4)
            if image is None:
                continue
            # Erst im fertigen Ausschnitt sitzen die Randmerkmale an ihrer
            # tatsächlichen Position. Leere Seiten dürfen nicht mitgezählt werden.
            if is_a4 and skip_blank_a4:
                with Image.open(image) as result:
                    if not page_content(image, result.convert("L"), a4=is_a4):
                        logging.info("%s: Nach Zuschnitt leer, ausgelassen.", path.name)
                        continue
            keep.append(Prepared(image))
    return keep


@dataclass
class Document:
    title: Title
    pages: list[Path]
    page_number: int = 0
    total_pages: int = 0

    def starts_new(self, title):
        if "Bons" in (self.title.folder, title.folder) or title.page_number == 1:
            return True
        # Eindeutige Belegmerkmale wiegen stärker als ein Fortsetzungsvermerk.
        if (title.heading and self.title.heading and self.title.folder and title.folder
                and title.folder != self.title.folder):
            return True
        if self.title.reference and title.reference:
            if self.title.reference.casefold() != title.reference.casefold():
                return True
            # Ein unnummeriertes Zwischenblatt kann den geschätzten Zähler
            # verschieben. Die gedruckte Folgeseite desselben Belegs hat Vorrang.
            if title.page_number > 1:
                return False
        if self.total_pages and self.page_number >= self.total_pages:
            return True
        if self.title.reference and title.reference:
            return False
        if not title.heading:
            return False
        return not (title.continuation or self.total_pages)

    def append(self, pdf, title):
        if not self.title.heading and title.heading:
            self.title = title
        elif not self.title.folder and title.folder:
            self.title = replace(self.title, folder=title.folder)
        elif title.folder == self.title.folder and not self.title.reference and title.reference:
            self.title = replace(self.title, reference=title.reference)
        self.page_number = title.page_number or self.page_number + 1
        if title.total_pages:
            self.total_pages = title.total_pages
        self.pages.append(pdf)


def group_pages(recognized):
    documents = []
    for pdf, title in recognized:
        if not documents or documents[-1].starts_new(title):
            documents.append(Document(title, []))
        documents[-1].append(pdf, title)
    return documents


def set_a4_box(pdf, changes=()):
    """DIN A4 exakt setzen und bestätigte Lesungen in die Textschicht übernehmen."""
    data = json.loads(subprocess.check_output(
        ["qpdf", "--json", "--json-key=pages", "--json-key=qpdf", "--json-stream-data=none", pdf],
        timeout=30))
    page, = data["pages"]
    key = "obj:" + page["object"]
    obj = data["qpdf"][1][key]
    obj["value"]["/MediaBox"] = [0, 0, *A4_POINTS]
    updates = {key: obj}
    if changes and len(page["contents"]) == 1:
        ref = page["contents"][0]
        try:
            stream = subprocess.check_output(
                ["qpdf", "--show-object=" + ref.split()[0], "--filtered-stream-data", pdf],
                timeout=30)
            revised = corrected_stream(stream, changes)
            if revised is not None:
                # Nur den Befehlsstrom ändern. Das JPEG bleibt unangetastet.
                updates["obj:" + ref] = {"stream": {"dict": {}, "data": b64encode(revised).decode()}}
            else:
                logging.info("Unbekanntes Textformat, ursprüngliche PDF-Textschicht beibehalten.")
        except (OSError, ValueError, subprocess.SubprocessError):
            logging.info("Zusätzliche Korrektur der PDF-Textschicht übersprungen.")
    with tempfile.NamedTemporaryFile(mode="w", dir=pdf.parent) as patch:
        json.dump({"qpdf": [{"jsonversion": 2}, updates]}, patch)
        patch.flush()
        subprocess.run(["qpdf", pdf, "--update-from-json=" + patch.name, "--replace-input"],
                       check=True, timeout=30)


def recognize(page):
    """Dieselbe Lesung für die PDF-Suche, Belegtrennung und Benennung nutzen."""
    image = page.image
    with Image.open(image) as jpg:
        check_fields = not page.receipt and jpg.size == A4_PIXELS
    subprocess.run(["tesseract", image.name, image.stem, "-l", "deu+eng",
                    "--dpi", "300", "-c", "thresholding_method=2",
                    "-c", "thresholding_kfactor=0.12", *(["tsv"] if check_fields else []),
                    "txt", "pdf"],
                   cwd=image.parent, check=True, timeout=180,
                   env={**os.environ, "OMP_THREAD_LIMIT": "2"})
    pdf = image.with_suffix(".pdf")
    if page.receipt:
        return pdf, Title("Bons")
    text = image.with_suffix(".txt").read_text(encoding="utf-8")
    if check_fields:
        with Image.open(image) as jpg:
            changes = []
            try:
                tsv = image.with_suffix(".tsv").read_text(encoding="utf-8")
                text, changes = refine(jpg, tsv, text)
            except (OSError, ValueError):
                logging.info("Zusätzliche Feldprüfung übersprungen.")
            if changes:
                image.with_suffix(".txt").write_text(text, encoding="utf-8")
            set_a4_box(pdf, changes)
            title = classify(text)
            if needs_header_check(title, text):
                # Die zweite Lesung ordnet die Spalten zeilenweise an. Ein
                # Fehler hier darf einen bereits lesbaren Scan nicht blockieren.
                data = BytesIO()
                jpg.crop((0, 0, jpg.width, jpg.height // 2)).convert("L").save(data, "PPM")
                try:
                    header = subprocess.check_output(
                        ["tesseract", "stdin", "stdout", "--psm", "6", "-l", "deu+eng", "--dpi", "300"],
                        input=data.getvalue(), timeout=30, stderr=subprocess.DEVNULL,
                        env={**os.environ, "OMP_THREAD_LIMIT": "2"})
                    title = confirm_header(title, header.decode("utf-8", errors="replace"), text)
                except (OSError, subprocess.SubprocessError):
                    logging.info("Zusätzliche Prüfung des Nummernfelds übersprungen.")
    else:
        title = classify(text)
    return pdf, title


def simple_pdf(job, prepared):
    """Unveränderte JPEG-Daten in Einzugsreihenfolge in eine Bild-PDF einbetten."""
    kids = []
    objects = {
        "obj:1 0 R": {"value": {"/Type": "/Catalog", "/Pages": "2 0 R"}},
        "obj:2 0 R": {"value": {"/Type": "/Pages", "/Kids": kids, "/Count": len(prepared)}},
        "trailer": {"value": {"/Root": "1 0 R", "/Size": 3 + 3 * len(prepared)}},
    }
    for index, page in enumerate(prepared):
        with Image.open(page.image) as image:
            w, h = image.size
            space = {"RGB": "/DeviceRGB", "L": "/DeviceGray"}[image.mode]
        width, height = (w * 72 / 300, h * 72 / 300)
        if (w, h) == A4_PIXELS:
            width, height = A4_POINTS
        sheet, drawing, photo = [f"{3 + index * 3 + n} 0 R" for n in range(3)]
        kids.append(sheet)
        objects["obj:" + sheet] = {"value": {
            "/Type": "/Page", "/Parent": "2 0 R", "/MediaBox": [0, 0, width, height],
            "/Resources": {"/XObject": {"/Im": photo}}, "/Contents": drawing}}
        command = f"q {width} 0 0 {height} 0 0 cm /Im Do Q\n".encode("ascii")
        objects["obj:" + drawing] = {"stream": {"dict": {}, "data": b64encode(command).decode("ascii")}}
        objects["obj:" + photo] = {"stream": {
            "dict": {"/Type": "/XObject", "/Subtype": "/Image", "/Width": w, "/Height": h,
                     "/ColorSpace": space, "/BitsPerComponent": 8, "/Filter": "/DCTDecode"},
            "datafile": str(page.image.resolve())}}
    pdf = job / "dokument.pdf"
    with tempfile.NamedTemporaryFile(mode="w", dir=job) as manifest:
        json.dump({"qpdf": [{"jsonversion": 2, "pdfversion": "1.5"}, objects]}, manifest)
        manifest.flush()
        subprocess.run(["qpdf", "--json-input", manifest.name, pdf],
                       check=True, timeout=max(60, 10 * len(prepared)))
    return pdf


def verify_pdf(pdf, count):
    if int(subprocess.check_output(["qpdf", "--show-npages", pdf], timeout=30)) != count:
        raise ValueError("Seitenzahl im fertigen PDF stimmt nicht.")
    subprocess.run(["qpdf", "--check", pdf], stdout=subprocess.DEVNULL, check=True, timeout=60)


def assemble(job, documents, scan_stem, progress=None):
    """Zuerst alle Dokumente des Auftrags zusammensetzen und prüfen."""
    checked = []
    for index, document in enumerate(documents, 1):
        if progress:
            progress.update(f"PDF prüfen · Dokument {index} von {len(documents)}",
                            95 + 4 * (index - 1) // len(documents))
        count = len(document.pages)
        pdf = document.pages[0]
        if count > 1:
            pdf = job / f"dokument-{index}.pdf"
            subprocess.run(["qpdf", "--empty", "--pages", *document.pages, "--", pdf],
                           check=True, timeout=max(60, 10 * count))
        verify_pdf(pdf, count)
        folder = job.parent / document.title.folder
        folder.mkdir(mode=0o700, exist_ok=True)
        texts = (p.with_suffix(".txt").read_text(encoding="utf-8") for p in document.pages)
        name = document_stem(document.title, texts, scan_stem)
        checked.append((pdf, folder, count, name))
    return checked


def build_documents(job, stem, prepared, progress, mode):
    if not prepared:
        return []
    if mode is not Mode.AUTO:
        if progress:
            progress.update(f"Eine PDF erstellen · {len(prepared)} Seiten", 90)
        pdf = simple_pdf(job, prepared)
        if progress:
            progress.update("PDF prüfen", 96)
        verify_pdf(pdf, len(prepared))
        return [(pdf, job.parent, len(prepared), stem)]

    recognized = []
    for index, page in enumerate(prepared):
        if progress:
            progress.update(f"Texterkennung · Seite {index + 1} von {len(prepared)}",
                            50 + 45 * index // len(prepared))
        recognized.append(recognize(page))
    if progress:
        progress.update("Belege trennen", 95)
    documents = group_pages(recognized)
    return assemble(job, documents, stem, progress)


def publish(job, stem, pages, progress=None, *, mode=Mode.AUTO):
    prepared = prepare_batch(pages, progress, mode=mode)
    if mode is Mode.DUPLEX and len(prepared) != len(pages):
        raise ValueError("A4-Duplex: Eine Seite fehlt.")
    checked = build_documents(job, stem, prepared, progress, mode)
    if progress and checked:
        progress.update("PDF speichern …" if len(checked) == 1 else "PDFs speichern …", 99)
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
    if progress:
        progress.update("Gespeichert" if published else "Alle Seiten waren leer", 100)
    return published


def failed(job):
    logging.exception("Auftrag fehlgeschlagen: %s", job)
    if any(job.iterdir()):
        notify(f"Scan unvollständig. Zwischenstände sind gesichert in {job}", True)
    else:
        job.rmdir()
        notify("Scan fehlgeschlagen. Bitte Einzug und USB-Verbindung prüfen.", True)


def finish(job, stem, pages, progress=None, *, mode=Mode.AUTO):
    try:
        published = publish(job, stem, pages, progress, mode=mode)
    except Exception:
        if progress:
            progress.close("Scan konnte nicht gespeichert werden.")
        failed(job)
        return
    if progress:
        progress.close()
    if not published:
        notify(f"{mode.value} · Alle Seiten waren leer. Keine PDF gespeichert.")
        return
    count = sum(n for _, n in published)
    skipped = len(pages) - count
    info = f"{count} {'Seite' if count == 1 else 'Seiten'}"
    if skipped:
        info += f", {skipped} ausgelassen"
    # Firmen und Belegnummern nur im Dateinamen und in der Desktopmeldung anzeigen.
    logging.info("%s · Gespeichert: %d PDF(s), %s.", mode.value, len(published), info)
    if len(published) == 1:
        dest = published[0][0]
        notify(f"{mode.value} · {info}\n{dest.name}\n{dest.parent}", log=False)
    else:
        folders = ", ".join(dict.fromkeys(dest.parent.name for dest, _ in published))
        notify(f"{mode.value} · {len(published)} PDFs · {info}\n{folders}")


def sheet_started(job, sheet):
    """Ein Blatt beginnt mit den ersten Bilddaten seiner Vorderseite."""
    # scanimage legt beim Prüfen des leeren Einzugs noch eine leere .part
    # an. Die nächste Nummer im Treiberprotokoll allein wäre daher zu früh.
    front = f"seite-{2 * sheet - 1:05d}.pnm"
    for name in (front + ".part", front):
        try:
            if (job / name).stat().st_size:
                return True
        except FileNotFoundError:
            continue  # noch nicht begonnen oder gerade fertig umbenannt
        except OSError:
            return False  # Die Anzeige darf den Einzug nicht abbrechen.
    return False


def scan_feeder(device, job, progress):
    command = ["scanimage", "-d", device, *SCAN_OPTIONS, "--batch=seite-%05d.pnm"]
    if progress.view is None:
        return subprocess.run(command, cwd=job, timeout=900)

    # Der bisherige Verarbeitungs-Thread kann noch mit dem vorigen Stapel
    # beschäftigt sein. Die KDE-Aufrufe bleiben während des Einzugs hier.
    with ThreadPoolExecutor(max_workers=1) as feeder:
        scan = feeder.submit(subprocess.run, command, cwd=job, timeout=900)
        sheet = 1
        while progress.view is not None:
            finished = scan.done()
            while sheet_started(job, sheet):
                progress.update(f"Einzug · Blatt {sheet}")
                sheet += 1
            if finished:
                break
            time.sleep(0.1)
        return scan.result()


def capture(device, folder, worker, *, mode=Mode.AUTO):
    stem = datetime.now().strftime("Scan_%Y-%m-%d_%H-%M-%S")
    job = Path(tempfile.mkdtemp(prefix=f".{stem}-", dir=folder))
    progress = Progress(mode.value)
    try:
        logging.info("Scan-Taste gedrückt. Einzug gestartet (%s).", mode.value)
        progress.update("Papier wird eingezogen …")
        scan = scan_feeder(device, job, progress)
        pages = sorted(job.glob("seite-*.pnm"))
        # SANE_STATUS_NO_DOCS (7) beendet bei manchen Versionen den Stapel.
        if scan.returncode not in (0, 7):
            scan.check_returncode()
        if not pages:
            # Beim Test mit leerem Einzug kann scanimage einen leeren
            # Platzhalter hinterlassen. Teilweise erfasste Bilddaten behalten.
            first = job / "seite-00001.pnm.part"
            if first.is_file() and first.stat().st_size == 0:
                first.unlink()
            job.rmdir()
            progress.close("Kein Papier im Einzug.")
            notify(f"{mode.value} · Kein Papier im Einzug. Bitte Papier einlegen und die Scan-Taste drücken.")
            return
        if len(pages) % 2:
            raise ValueError("Duplex-Scan unvollständig.")
        progress.update(f"Warte auf Verarbeitung · {len(pages) // 2} Blatt eingezogen", 0)
        if progress.view is None:
            notify(f"{mode.value} · Einzug beendet. Die Verarbeitung läuft.")
        else:
            logging.info("Einzug beendet. %d Seiten erfasst.", len(pages))
        worker.submit(finish, job, stem, pages, progress, mode=mode)
    except Exception:
        progress.close("Einzug fehlgeschlagen.")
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
                status = wait_for_button(device)
                if status in BUTTON_MODES:
                    capture(device, folder, worker, mode=BUTTON_MODES[status])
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
