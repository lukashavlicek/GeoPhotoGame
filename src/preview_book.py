"""Render pages of the memory book PDF to PNG images for a quick visual check.

Usage:
    python src/preview_book.py            # first 3 pages
    python src/preview_book.py 1 5 12     # specific pages (1-based)
    python src/preview_book.py all        # every page
    python src/preview_book.py photos/olomouc-2027-01-02 all   # a trip's book (folder first)
"""

import sys
from pathlib import Path

import pypdfium2 as pdfium

ROOT_DIR = Path(__file__).resolve().parent.parent
BOOK_PDF = ROOT_DIR / "output" / "memory_book.pdf"
PREVIEW_DIR = ROOT_DIR / "output" / "preview"


def book_pdf(arg=None):
    """No argument: the Póvoa book. A trip folder (photos/olomouc-2027-01-02) or a PDF path: that book."""
    if not arg:
        return BOOK_PDF
    path = Path(arg)
    return path if path.suffix.lower() == ".pdf" else ROOT_DIR / "output" / path.name / "memory_book.pdf"
PREVIEW_DPI = 100


def main(args):
    book = BOOK_PDF
    if args and args[0] != "all" and not args[0].isdigit():
        book, args = book_pdf(args[0]), args[1:]
    pdf = pdfium.PdfDocument(str(book))
    preview_dir = PREVIEW_DIR if book == BOOK_PDF else book.parent / "preview"
    if args == ["all"]:
        page_numbers = range(1, len(pdf) + 1)
    elif args:
        page_numbers = [int(a) for a in args]
    else:
        page_numbers = range(1, min(3, len(pdf)) + 1)

    preview_dir.mkdir(parents=True, exist_ok=True)
    for number in page_numbers:
        image = pdf[number - 1].render(scale=PREVIEW_DPI / 72).to_pil()
        out_path = preview_dir / f"page_{number:02d}.png"
        image.save(out_path)
        print(f"wrote {out_path}")


if __name__ == "__main__":
    main(sys.argv[1:])
