"""Check the memory book PDF against Peecho's hardcover file spec before uploading.

Spec source: Peecho "File set up guidelines – Hardcover photo books" (May 2025) and the
hardcover product page. Checked: A4 page size, even page count within 24-298 (200 gsm gloss),
embedded fonts, RGB, no transparency, no bleed/trim boxes, >= 300 DPI images, and at least
10 mm between any content and the page edge.

Usage:
    python src/check_book.py                             # the Póvoa book
    python src/check_book.py photos/olomouc-2027-01-02   # a trip's book
"""

import re
import sys
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageChops

ROOT_DIR = Path(__file__).resolve().parent.parent
BOOK_PDF = ROOT_DIR / "output" / "memory_book.pdf"


def book_pdf(arg=None):
    """No argument: the Póvoa book. A trip folder (photos/olomouc-2027-01-02) or a PDF path: that book."""
    if not arg:
        return BOOK_PDF
    path = Path(arg)
    return path if path.suffix.lower() == ".pdf" else ROOT_DIR / "output" / path.name / "memory_book.pdf"

PAGE_SIZE_MM = (210.0, 297.0)  # A4, upright
MIN_PAGES, MAX_PAGES = 24, 298  # 200 gsm gloss hardcover
MIN_DPI = 295  # spec says 300; allow rounding
MIN_MARGIN_MM = 10
BACKGROUND = (0xFA, 0xF3, 0xE0)  # the book's sand colour; anything else counts as content


def main(args):
    book = book_pdf(args[0] if args else None)
    pdf = pdfium.PdfDocument(str(book))
    raw = book.read_bytes()
    n = len(pdf)
    failures = 0

    def report(passed, message):
        nonlocal failures
        failures += not passed
        print(f"{'PASS' if passed else 'FAIL'}  {message}")

    sizes = {tuple(round(v / 72 * 25.4, 1) for v in pdf[i].get_size()) for i in range(n)}
    report(sizes == {PAGE_SIZE_MM}, f"page size: {sorted(sizes)} mm (need {PAGE_SIZE_MM})")
    report(n % 2 == 0 and MIN_PAGES <= n <= MAX_PAGES,
           f"page count: {n} (need even, {MIN_PAGES}-{MAX_PAGES}, covers included)")

    fonts = sorted({f.decode() for f in re.findall(rb"/BaseFont\s*/([A-Za-z0-9+\-]+)", raw)})
    embedded = len(re.findall(rb"/FontFile[23]?\b", raw))
    report(embedded == len(fonts), f"fonts embedded: {embedded} of {len(fonts)} {fonts}")

    report(b"/DeviceCMYK" not in raw, "colour: RGB, no CMYK")
    report(not re.search(rb"/SMask|/CA |/ca ", raw), "no transparency")
    report(not re.search(rb"/TrimBox|/BleedBox", raw), "no bleed or trim boxes (Peecho adds its own)")

    dpis = []
    for i in range(n):
        for obj in pdf[i].get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]):
            px_w, px_h = obj.get_px_size()
            left, bottom, right, top = obj.get_bounds()
            dpis.append((round(min(px_w / ((right - left) / 72), px_h / ((top - bottom) / 72))), i + 1))
    lowest = min(dpis)
    report(lowest[0] >= MIN_DPI, f"lowest image resolution: {lowest[0]} DPI (page {lowest[1]})")

    mm_per_px = 25.4 / 72
    margins = []
    for i in range(n):
        img = pdf[i].render(scale=1).to_pil().convert("RGB")
        diff = ImageChops.difference(img, Image.new("RGB", img.size, BACKGROUND)).convert("L")
        box = diff.point(lambda v: 255 if v > 12 else 0).getbbox()
        if box is None:
            continue
        left, top, right, bottom = box
        gap = min(left, top, img.width - right, img.height - bottom) * mm_per_px
        margins.append((round(gap, 1), i + 1))
    tightest = min(margins)
    report(tightest[0] >= MIN_MARGIN_MM,
           f"tightest content margin: {tightest[0]} mm on page {tightest[1]} (need {MIN_MARGIN_MM})")

    print(f"\n{n} pages, {len(raw) / 1e6:.1f} MB - {'ready for Peecho' if not failures else f'{failures} problem(s)'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
