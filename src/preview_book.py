"""Render pages of the memory book PDF to PNG images for a quick visual check.

Usage:
    python src/preview_book.py            # first 3 pages
    python src/preview_book.py 1 5 12     # specific pages (1-based)
    python src/preview_book.py all        # every page
"""

import sys
from pathlib import Path

import pypdfium2 as pdfium

ROOT_DIR = Path(__file__).resolve().parent.parent
BOOK_PDF = ROOT_DIR / "output" / "memory_book.pdf"
PREVIEW_DIR = ROOT_DIR / "output" / "preview"
PREVIEW_DPI = 100


def main(args):
    pdf = pdfium.PdfDocument(str(BOOK_PDF))
    if args == ["all"]:
        page_numbers = range(1, len(pdf) + 1)
    elif args:
        page_numbers = [int(a) for a in args]
    else:
        page_numbers = range(1, min(3, len(pdf)) + 1)

    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    for number in page_numbers:
        image = pdf[number - 1].render(scale=PREVIEW_DPI / 72).to_pil()
        out_path = PREVIEW_DIR / f"page_{number:02d}.png"
        image.save(out_path)
        print(f"wrote {out_path}")


if __name__ == "__main__":
    main(sys.argv[1:])
