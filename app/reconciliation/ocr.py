"""Read text from an invoice photo with Tesseract.

Clean-up before OCR: fix phone rotation (EXIF), grayscale, stretch contrast,
straighten small tilts (deskew), then black-and-white threshold (Otsu).
Uses Urdu + English when the Urdu language pack is installed, else English.
"""
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

MIN_SIDE = 1500   # upscale small photos: Tesseract wants roughly 300 dpi text
MAX_SIDE = 3500   # downscale huge ones: slower, no more accurate
SKEW_RANGE = 6.0  # degrees either way


class OcrUnavailable(RuntimeError):
    """Tesseract is not installed on the server."""


def otsu_threshold(gray: np.ndarray) -> int:
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    levels = np.arange(256)
    w0 = np.cumsum(hist)
    w1 = w0[-1] - w0
    s0 = np.cumsum(levels * hist)
    m0 = s0 / np.where(w0 == 0, 1, w0)
    m1 = (s0[-1] - s0) / np.where(w1 == 0, 1, w1)
    return int(np.argmax(w0 * w1 * (m0 - m1) ** 2))


def _skew_score(ink: Image.Image, angle: float) -> float:
    rows = np.asarray(ink.rotate(angle, resample=Image.Resampling.NEAREST, fillcolor=0)).sum(axis=1, dtype=np.float64)
    return float(np.sum(np.diff(rows) ** 2))  # sharp line/gap edges score high when text rows are level


def estimate_skew(gray: Image.Image) -> float:
    """Angle (degrees, counter-clockwise) that makes the text rows level."""
    small = gray.copy()
    small.thumbnail((900, 900))
    arr = np.asarray(small)
    ink = Image.fromarray(((arr <= otsu_threshold(arr)) * 255).astype(np.uint8))
    coarse = max(np.arange(-SKEW_RANGE, SKEW_RANGE + 0.01, 0.5), key=lambda a: _skew_score(ink, a))
    fine = max(np.arange(coarse - 0.5, coarse + 0.51, 0.1), key=lambda a: _skew_score(ink, a))
    return round(float(fine), 1)


def preprocess(image: Image.Image) -> Image.Image:
    gray = ImageOps.grayscale(ImageOps.exif_transpose(image))
    longest = max(gray.size)
    if longest < MIN_SIDE or longest > MAX_SIDE:
        scale = (MIN_SIDE if longest < MIN_SIDE else MAX_SIDE) / longest
        gray = gray.resize((round(gray.width * scale), round(gray.height * scale)), Image.Resampling.LANCZOS)
    gray = ImageOps.autocontrast(gray, cutoff=1)
    angle = estimate_skew(gray)
    if abs(angle) >= 0.3:
        gray = gray.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255)
    arr = np.asarray(gray)
    return Image.fromarray(np.where(arr > otsu_threshold(arr), 255, 0).astype(np.uint8))


def image_to_text(path: Path) -> str:
    try:
        import pytesseract
        languages = set(pytesseract.get_languages(config=""))
    except Exception as exc:  # binary missing or broken
        raise OcrUnavailable("Invoice reading (OCR) is not set up on the server yet. "
                             "Enter the lines by hand for now.") from exc
    lang = "urd+eng" if "urd" in languages else "eng"
    with Image.open(path) as img:
        cleaned = preprocess(img)
    return pytesseract.image_to_string(cleaned, lang=lang, config="--psm 6 -c preserve_interword_spaces=1")
