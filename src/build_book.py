"""Step 4: build the print-ready PDF memory book.

Usage:
    python src/build_book.py                          # the Póvoa 2026 book (tasks.geojson, completion-log.json, photos/)
    python src/build_book.py photos/olomouc-2027-01-02   # a quest played with the field app

A trip folder holds the trip file from the app's "Export for the book" button (trip-<quest>.json) and the
trip's photos. Optional book.json in the same folder changes the defaults, e.g.
    {"title": "Olomouc 2027", "subtitle": "Our winter weekend", "names": "T & E", "cover_photo": "IMG_2041",
     "back_photo": "IMG_2077", "exclude_photos": ["IMG_2050"], "exclude_tasks": ["..."]}
The book goes to output/<folder name>/memory_book.pdf.

Page order: front cover, map page, one page per photo, back cover. This follows Peecho's
hardcover spec: one PDF, single pages, first page = front cover, last page = back cover,
an even page count, 10 mm safety margin on every side, RGB, 300 DPI, fonts embedded.

matplotlib draws the map, reportlab assembles the PDF. Every page image is embedded
as a JPEG stream, which reportlab copies into the PDF as-is; matplotlib's PDF backend
would instead store raw pixels and blow the file up to hundreds of MB.
"""

import io
import json
import math
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import contextily as cx
import matplotlib.pyplot as plt
import pillow_heif
from matplotlib.patches import Rectangle
from PIL import Image, ImageOps
from reportlab import rl_config
from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from read_photos import read_photo_metadata

pillow_heif.register_heif_opener()
rl_config.useA85 = 0  # ASCII85 text-encodes binary streams, adding ~25% size for no benefit

ROOT_DIR = Path(__file__).resolve().parent.parent
PHOTOS_DIR = ROOT_DIR / "photos"
TASKS_GEOJSON = ROOT_DIR / "tasks.geojson"
COMPLETION_LOG = ROOT_DIR / "completion-log.json"
BOOK_PDF = ROOT_DIR / "output" / "memory_book.pdf"
OUTPUT_DIR = ROOT_DIR / "output"

A4_PORTRAIT = (8.27, 11.69)  # inches, for the matplotlib map figure
PAGE_W, PAGE_H = A4  # points (1/72 inch), for reportlab
PRINT_DPI = 300
JPEG_QUALITY = 90
# CARTO's free basemaps started returning "API KEY REQUIRED" tiles (found Dec 2026), so the book
# uses standard OpenStreetMap tiles, which need no key. OSM's tile usage policy requires a stable,
# descriptive User-Agent (contextily's default random one gets "403 Access blocked" tiles) and
# asks clients to cache, so tiles are kept on disk between builds.
BASEMAP = cx.providers.OpenStreetMap.Mapnik
TILE_HEADERS = {"user-agent": "family-photo-book-generator/0.1 (personal, non-commercial)"}
TILE_CACHE_DIR = ROOT_DIR / "output" / "tile_cache"
VIDEO_EXTENSIONS = {".mov", ".mp4"}

# The Póvoa 2026 book (no trip folder given). Trip folders use book.json for the same settings.
COVER_PHOTO = "IMG_1561"  # filename stem in photos/
COVER_CROP_ANCHOR = 0.85  # where to crop when the photo doesn't fit: 0 keeps the top, 0.5 centre, 1 keeps the bottom
COVER_TITLE = "Portugal 2026"
COVER_SUBTITLE = "Póvoa de Varzim · August 2026"
COVER_NAMES = "T & E"  # left empty, the line is skipped
BACK_PHOTO = "IMG_1770"  # small photo on the back cover; "" for none
BACK_CROP_ANCHOR = 0.5
# Photos left out of the book (filename stems, e.g. "IMG_1325"). The files and the completion log
# are untouched, so removing a name here brings the photo back. Peecho needs an even page count.
EXCLUDE_PHOTOS = {
    "IMG_1562",  # near-duplicate of IMG_1561
    "IMG_1099",
    "IMG_1769",
    "IMG_1772",
}
# Tasks left out of the book entirely (task ids from tasks.geojson): no photos, no map pin.
EXCLUDE_TASKS = {"brazil-sign"}
DEFAULT_NAMES = "T & E"  # trip books: the names line on the covers unless book.json says otherwise (D13)

# Colours match the field app (index.html) so the book and the game feel like one thing.
SAND_HEX, OCEAN_HEX, TERRACOTTA_HEX = "#faf3e0", "#1a4b7a", "#c1440e"
TEXT_HEX, TEXT_MUTED_HEX = "#2c2416", "#8b7d6b"
SAND, OCEAN, TERRACOTTA = HexColor(SAND_HEX), HexColor(OCEAN_HEX), HexColor(TERRACOTTA_HEX)
TEXT, TEXT_MUTED = HexColor(TEXT_HEX), HexColor(TEXT_MUTED_HEX)

# Peecho asks for at least 10 mm around important content; everything here stays well inside that.
COVER_MARGIN = 36  # points; 12.7 mm
PHOTO_BOX = (0.07, 0.15, 0.86, 0.78)  # x, y, width, height as fractions of the page
PHOTO_FRAME = 5  # points of white border around each photo, like a print
TITLE_Y = 0.088  # baseline of the (last line of the) task title, fraction of page height
DATE_Y = 0.058

# Georgia is embedded as a TrueType subset. The Helvetica fallback is NOT embedded, which
# Peecho asks for, so the build warns if it is ever used.
SERIF_FONT, SERIF_ITALIC = "Helvetica", "Helvetica-Oblique"
for name, filename in (("Georgia", "georgia.ttf"), ("Georgia-Italic", "georgiai.ttf")):
    font_path = Path("C:/Windows/Fonts") / filename
    if font_path.exists():
        pdfmetrics.registerFont(TTFont(name, str(font_path)))
if "Georgia" in pdfmetrics.getRegisteredFontNames():
    SERIF_FONT = "Georgia"
if "Georgia-Italic" in pdfmetrics.getRegisteredFontNames():
    SERIF_ITALIC = "Georgia-Italic"
plt.rcParams["font.family"] = ["Georgia", "DejaVu Serif"]

MERCATOR_ORIGIN_SHIFT = 2 * math.pi * 6378137 / 2.0
CLUSTER_THRESHOLD_M = 5000  # points farther apart than this get their own map panel


def lat_lng_to_web_mercator(lat, lng):
    x = lng * MERCATOR_ORIGIN_SHIFT / 180
    y = math.log(math.tan((90 + lat) * math.pi / 360)) / (math.pi / 180)
    y = y * MERCATOR_ORIGIN_SHIFT / 180
    return x, y


@dataclass
class Book:
    """Everything one book needs: what happened (tasks, completions), where the photos are, and its text."""
    tasks: list            # [{"id", "title", "lat", "lng"}]; lat/lng None for tasks without a place
    completions: dict      # task id -> completion log entry
    photos_dir: Path
    pdf_path: Path
    title: str | None      # None = from the place and the photos' dates (see main)
    subtitle: str | None
    names: str = ""
    cover_photo: str = ""  # filename stem; "" = chosen automatically
    cover_crop_anchor: float = 0.5
    back_photo: str = ""
    back_crop_anchor: float = 0.5
    exclude_photos: set = field(default_factory=set)
    exclude_tasks: set = field(default_factory=set)
    place: str = ""                      # trip books: for the automatic title
    fallback_dates: tuple | None = None  # trip books: (first, last) if the photos have no dates


def tasks_from_features(features):
    tasks = []
    for feature in features:
        geometry = feature.get("geometry") or {}
        lng, lat = geometry.get("coordinates") or (None, None)
        tasks.append({"id": feature["id"], "title": feature["properties"]["title"], "lat": lat, "lng": lng})
    return tasks


def povoa_book():
    data = json.loads(TASKS_GEOJSON.read_text(encoding="utf-8"))
    entries = json.loads(COMPLETION_LOG.read_text(encoding="utf-8"))
    return Book(
        tasks=tasks_from_features(data["features"]),
        completions={entry["task_id"]: entry for entry in entries},
        photos_dir=PHOTOS_DIR, pdf_path=BOOK_PDF,
        title=COVER_TITLE, subtitle=COVER_SUBTITLE, names=COVER_NAMES,
        cover_photo=COVER_PHOTO, cover_crop_anchor=COVER_CROP_ANCHOR,
        back_photo=BACK_PHOTO, back_crop_anchor=BACK_CROP_ANCHOR,
        exclude_photos=EXCLUDE_PHOTOS, exclude_tasks=EXCLUDE_TASKS,
    )


def date_range(first, last):
    """'2–4 January 2027', '28 February – 2 March 2027', '3 January 2027'."""
    if first == last:
        return f"{first.day} {first:%B %Y}"
    if (first.year, first.month) == (last.year, last.month):
        return f"{first.day}–{last.day} {last:%B %Y}"
    if first.year == last.year:
        return f"{first.day} {first:%B} – {last.day} {last:%B %Y}"
    return f"{first.day} {first:%B %Y} – {last.day} {last:%B %Y}"


def trip_book(folder):
    trip_files = sorted(folder.glob("trip-*.json"))
    if not trip_files:
        sys.exit(f"No trip file in {folder}: use the field app's 'Export for the book' button and put "
                 f"trip-<quest>.json in this folder, next to the photos.")
    if len(trip_files) > 1:
        print(f"note: several trip files, using {trip_files[-1].name}")
    trip = json.loads(trip_files[-1].read_text(encoding="utf-8"))
    quest, completions = trip["quest"], trip["completions"]
    props = quest.get("properties") or {}
    settings_file = folder / "book.json"
    settings = json.loads(settings_file.read_text(encoding="utf-8")) if settings_file.exists() else {}

    # When: the quest's trip dates; without them the photos' dates decide (in main), and the days tasks
    # were ticked off are the last resort.
    dates = props.get("dates") or {}
    trip_dates = None
    if dates.get("from") and dates.get("to"):
        trip_dates = (date.fromisoformat(dates["from"]), date.fromisoformat(dates["to"]))
    ticked = sorted(datetime.fromisoformat(c["timestamp"].replace("Z", "+00:00")).date()
                    for c in completions if c.get("timestamp"))
    fallback = trip_dates or ((ticked[0], ticked[-1]) if ticked else (date.today(), date.today()))
    place = (props.get("centre") or {}).get("label") or props.get("name") or folder.name

    return Book(
        tasks=tasks_from_features(quest["features"]),
        completions={c["task_id"]: c for c in completions},
        photos_dir=folder, pdf_path=OUTPUT_DIR / folder.name / "memory_book.pdf",
        title=settings.get("title", f"{place} {trip_dates[1].year}" if trip_dates else None),
        subtitle=settings.get("subtitle", date_range(*trip_dates) if trip_dates else None),
        names=settings.get("names", DEFAULT_NAMES),
        cover_photo=settings.get("cover_photo", ""),
        cover_crop_anchor=settings.get("cover_crop_anchor", 0.5),
        back_photo=settings.get("back_photo", ""),
        back_crop_anchor=settings.get("back_crop_anchor", 0.5),
        exclude_photos=set(settings.get("exclude_photos", [])),
        exclude_tasks=set(settings.get("exclude_tasks", [])),
        place=place, fallback_dates=fallback,
    )


def photo_metadata(paths):
    """filename -> {"gps": (lat, lng) or None, "taken": datetime or None}, read from each photo's EXIF."""
    metadata = {}
    for path in paths:
        row = read_photo_metadata(path)
        metadata[path.name] = {
            "gps": (row["lat"], row["lng"]) if row["lat"] is not None else None,
            "taken": datetime.fromisoformat(row["timestamp"]) if row["timestamp"] else None,
        }
    return metadata


def resolve_photo_path(filename, photos_dir):
    stem = Path(filename).stem
    for path in sorted(photos_dir.glob(f"{stem}.*")):
        if path.suffix.lower() in VIDEO_EXTENSIONS or path.suffix.lower() == ".json":
            continue
        return path
    return None


def build_task_pages(book):
    # First find every photo the book uses, then read their EXIF once.
    found = {}
    for task in book.tasks:
        entry = book.completions.get(task["id"])
        if task["id"] in book.exclude_tasks or not entry or not entry.get("photo_filenames"):
            continue
        resolved = []
        for filename in entry["photo_filenames"]:
            if Path(filename).stem in book.exclude_photos:
                continue
            photo_path = resolve_photo_path(filename, book.photos_dir)
            if photo_path is None:
                print(f"warning: no photo file found for {filename} ({task['id']})")
                continue
            resolved.append(photo_path)
        if resolved:
            found[task["id"]] = resolved
    photo_meta = photo_metadata([p for paths in found.values() for p in paths])

    pages = []
    task_points = []
    for task in book.tasks:
        resolved = found.get(task["id"])
        if not resolved:
            continue

        def taken(path):
            return photo_meta.get(path.name, {}).get("taken")

        # Chronological within a task; photos without a timestamp go last, in log order.
        resolved.sort(key=lambda p: (taken(p) is None, taken(p) or datetime.min))

        coords = [photo_meta[p.name]["gps"] for p in resolved if photo_meta.get(p.name, {}).get("gps")]
        pin_lat = sum(c[0] for c in coords) / len(coords) if coords else task["lat"]
        pin_lng = sum(c[1] for c in coords) / len(coords) if coords else task["lng"]

        task_number = len(task_points) + 1
        task_points.append({"title": task["title"], "lat": pin_lat, "lng": pin_lng,
                            "vote": book.completions[task["id"]].get("vote")})
        for i, photo_path in enumerate(resolved):
            pages.append({
                "task_title": task["title"],
                "task_number": task_number,
                "first_of_task": i == 0,
                "photo_path": photo_path,
                "taken": taken(photo_path),
            })

    return pages, task_points


def cluster_points(points, threshold):
    """Group points into clusters using union-find, so each cluster can get its own
    map panel rendered at a zoom level tight enough to stay sharp when printed."""
    parent = list(range(len(points)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(points)):
        for j in range(i + 1, len(points)):
            if math.hypot(points[i]["x"] - points[j]["x"], points[i]["y"] - points[j]["y"]) <= threshold:
                pi, pj = find(i), find(j)
                if pi != pj:
                    parent[pi] = pj

    groups = {}
    for i, point in enumerate(points):
        groups.setdefault(find(i), []).append(point)
    return list(groups.values())


def format_date(taken):
    return f"{taken.day} {taken:%B}" if taken else ""


# ---------------------------------------------------------------- shared drawing helpers

def to_jpeg_reader(image):
    """Encode a PIL image as JPEG in memory; reportlab embeds JPEG data without re-encoding."""
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    buffer.seek(0)
    return ImageReader(buffer)


def open_photo(path):
    with Image.open(path) as image:
        return ImageOps.exif_transpose(image).convert("RGB")


def crop_to_fill(image, box_w, box_h, anchor=0.5):
    """Crop an image to the box's aspect ratio, then size it for print resolution.
    anchor sets which part survives a crop: 0 keeps the top/left, 0.5 centre, 1 bottom/right."""
    target_ratio = box_w / box_h
    if image.width / image.height > target_ratio:
        new_w = round(image.height * target_ratio)
        left = round((image.width - new_w) * anchor)
        image = image.crop((left, 0, left + new_w, image.height))
    else:
        new_h = round(image.width / target_ratio)
        top = round((image.height - new_h) * anchor)
        image = image.crop((0, top, image.width, top + new_h))
    max_px = (round(box_w / 72 * PRINT_DPI), round(box_h / 72 * PRINT_DPI))
    image.thumbnail(max_px, Image.LANCZOS)
    return image


def fill_page(pdf, colour):
    pdf.setFillColor(colour)
    pdf.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)


def draw_framed_image(pdf, image, x, y, w, h):
    pdf.setFillColor(white)
    pdf.rect(x - PHOTO_FRAME, y - PHOTO_FRAME, w + 2 * PHOTO_FRAME, h + 2 * PHOTO_FRAME, stroke=0, fill=1)
    pdf.drawImage(to_jpeg_reader(image), x, y, width=w, height=h)


def draw_pin(pdf, x, y, number, radius=11):
    """A numbered terracotta pin, the same marker as on the map page."""
    pdf.setFillColor(TERRACOTTA)
    pdf.setStrokeColor(white)
    pdf.setLineWidth(1.5)
    pdf.circle(x, y, radius, stroke=1, fill=1)
    pdf.setFillColor(white)
    pdf.setFont(SERIF_FONT, radius * 1.05)
    pdf.drawCentredString(x, y - radius * 0.37, str(number))


# ---------------------------------------------------------------- pages

def draw_cover_page(pdf, book, adventure_count):
    fill_page(pdf, SAND)

    photo_x = COVER_MARGIN
    photo_w = PAGE_W - 2 * COVER_MARGIN
    photo_h = PAGE_H * 0.64
    photo_y = PAGE_H - COVER_MARGIN - photo_h
    photo_path = resolve_photo_path(book.cover_photo, book.photos_dir)
    if photo_path is None:
        print(f"warning: cover photo {book.cover_photo} not found, cover has no photo")
    else:
        image = crop_to_fill(open_photo(photo_path), photo_w, photo_h, book.cover_crop_anchor)
        pdf.drawImage(to_jpeg_reader(image), photo_x, photo_y, width=photo_w, height=photo_h)

    centre = PAGE_W / 2
    y = photo_y - 110 + (10 if book.names else 0)  # roughly centres the text block under the photo
    pdf.setFillColor(OCEAN)
    title_size = 48
    while title_size > 28 and pdf.stringWidth(book.title, SERIF_FONT, title_size) > PAGE_W - 2 * COVER_MARGIN:
        title_size -= 2   # long place names get a smaller title
    pdf.setFont(SERIF_FONT, title_size)
    pdf.drawCentredString(centre, y, book.title)

    y -= 34
    pdf.setFillColor(TERRACOTTA)
    pdf.setFont(SERIF_ITALIC, 16)
    pdf.drawCentredString(centre, y, book.subtitle)

    y -= 22
    pdf.setStrokeColor(TERRACOTTA)
    pdf.setLineWidth(1)
    pdf.line(centre - 30, y, centre + 30, y)

    pdf.setFillColor(TEXT_MUTED)
    y -= 28
    if book.names:
        pdf.setFont(SERIF_FONT, 16)
        y -= 4
        pdf.drawCentredString(centre, y, book.names)
        y -= 22
    pdf.setFont(SERIF_FONT, 12)
    pdf.drawCentredString(centre, y, f"{adventure_count} little adventure{'s' if adventure_count != 1 else ''}")

    pdf.showPage()


def draw_map_panel(fig, rect, points):
    ax = fig.add_axes(rect)
    xs = [p["x"] for p in points]
    ys = [p["y"] for p in points]
    ax.scatter(xs, ys, color=TERRACOTTA_HEX, s=200, zorder=3, edgecolor="white", linewidth=1.5)
    for p in points:
        ax.annotate(
            str(p["num"]), xy=(p["x"], p["y"]), ha="center", va="center", color="white",
            fontsize=8.5, zorder=4,
        )

    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    pad_x = max((maxx - minx) * 0.4, 400)
    pad_y = max((maxy - miny) * 0.4, 400)
    ax.set_xlim(minx - pad_x, maxx + pad_x)
    ax.set_ylim(miny - pad_y, maxy + pad_y)
    # One metre east must look as long as one metre north, otherwise the map is stretched to fit
    # the panel. 'datalim' widens the visible area instead; apply_aspect() makes that happen now,
    # before the basemap reads the limits to decide which tiles to fetch.
    ax.set_aspect("equal", adjustable="datalim")
    ax.apply_aspect()

    # The panel's white frame would cover contextily's in-map credit; the page prints it below instead.
    cx.add_basemap(ax, source=BASEMAP, headers=TILE_HEADERS, attribution=False)
    ax.set_axis_off()

    # White border around the panel, like the photo frames.
    x0, y0, w, h = rect
    fig.patches.append(Rectangle(
        (x0, y0), w, h, transform=fig.transFigure, fill=False, edgecolor="white", linewidth=5, zorder=5,
    ))


def draw_map_page(pdf, book, task_points):
    points, legend = [], []
    for i, t in enumerate(task_points, start=1):
        legend.append({"num": i, "title": t["title"]})
        if t["lat"] is not None:   # tasks without a place (and no GPS in their photos) get no pin
            x, y = lat_lng_to_web_mercator(t["lat"], t["lng"])
            points.append({"num": i, "title": t["title"], "x": x, "y": y})

    clusters = sorted(cluster_points(points, CLUSTER_THRESHOLD_M), key=len, reverse=True)
    main_cluster, inset_clusters = clusters[0], clusters[1:]

    fig = plt.figure(figsize=A4_PORTRAIT, facecolor=SAND_HEX)
    fig.text(0.5, 0.945, book.title, ha="center", va="top", fontsize=26, color=OCEAN_HEX)
    fig.text(0.5, 0.902, "Where the adventures happened", ha="center", va="top", fontsize=12,
             style="italic", color=TERRACOTTA_HEX)

    if inset_clusters:
        draw_map_panel(fig, (0.07, 0.445, 0.86, 0.42), main_cluster)
        gap = 0.03
        width = (0.86 - gap * (len(inset_clusters) - 1)) / len(inset_clusters)
        x0 = 0.07
        for cluster in inset_clusters:
            draw_map_panel(fig, (x0, 0.26, width, 0.16), cluster)
            x0 += width + gap
        legend_top = 0.225
    else:
        draw_map_panel(fig, (0.07, 0.30, 0.86, 0.565), main_cluster)
        legend_top = 0.265

    # OpenStreetMap's licence (ODbL) requires this credit wherever its map is shown.
    fig.text(0.93, 0.05, "Map data © OpenStreetMap contributors", ha="right", va="bottom",
             fontsize=7, color=TEXT_MUTED_HEX)

    step = 0.0235
    for i, p in enumerate(legend):
        y = legend_top - i * step
        fig.text(0.09, y, str(p["num"]), ha="right", va="top", fontsize=10.5, color=TERRACOTTA_HEX)
        fig.text(0.105, y, p["title"], ha="left", va="top", fontsize=10.5, color=TEXT_HEX)

    png = io.BytesIO()
    fig.savefig(png, format="png", dpi=PRINT_DPI, facecolor=SAND_HEX)
    plt.close(fig)
    png.seek(0)
    with Image.open(png) as image:
        page_image = image.convert("RGB")

    pdf.drawImage(to_jpeg_reader(page_image), 0, 0, width=PAGE_W, height=PAGE_H)
    pdf.showPage()


def draw_photo_page(pdf, page):
    fill_page(pdf, SAND)
    box_x, box_y = PHOTO_BOX[0] * PAGE_W, PHOTO_BOX[1] * PAGE_H
    box_w, box_h = PHOTO_BOX[2] * PAGE_W, PHOTO_BOX[3] * PAGE_H

    image = open_photo(page["photo_path"])
    # Downscale to exactly what the photo box needs at print resolution; anything more is wasted bytes.
    max_px = (round(box_w / 72 * PRINT_DPI), round(box_h / 72 * PRINT_DPI))
    image.thumbnail(max_px, Image.LANCZOS)

    scale = min(box_w / image.width, box_h / image.height)
    draw_w, draw_h = image.width * scale, image.height * scale
    draw_x = box_x + (box_w - draw_w) / 2
    draw_y = box_y + (box_h - draw_h)  # photos hang from the top of the box, caption sits below
    draw_framed_image(pdf, image, draw_x, draw_y, draw_w, draw_h)

    centre = PAGE_W / 2
    if page["first_of_task"]:
        # The task title appears once, on its first photo, with the same numbered pin as the map.
        draw_pin(pdf, draw_x, draw_y + draw_h, page["task_number"])
        font_size = 14
        pdf.setFillColor(OCEAN)
        pdf.setFont(SERIF_FONT, font_size)
        lines = simpleSplit(page["task_title"], SERIF_FONT, font_size, box_w)
        y = TITLE_Y * PAGE_H + (len(lines) - 1) * font_size * 1.3
        for line in lines:
            pdf.drawCentredString(centre, y, line)
            y -= font_size * 1.3

    if page["taken"]:
        pdf.setFillColor(TERRACOTTA)
        pdf.setFont(SERIF_ITALIC, 11)
        pdf.drawCentredString(centre, DATE_Y * PAGE_H, format_date(page["taken"]))

    pdf.showPage()


def draw_drawing_page(pdf, book):
    """'Draw your favourite adventure': an empty framed box for the kids. Added when the page count
    would be odd (Peecho needs an even number), so the book never ends on a blank page."""
    fill_page(pdf, SAND)
    box_x, box_y = PHOTO_BOX[0] * PAGE_W, PHOTO_BOX[1] * PAGE_H
    box_w, box_h = PHOTO_BOX[2] * PAGE_W, PHOTO_BOX[3] * PAGE_H
    pdf.setFillColor(white)
    pdf.setStrokeColor(HexColor("#e8dcc0"))
    pdf.setLineWidth(1)
    pdf.rect(box_x, box_y, box_w, box_h, stroke=1, fill=1)
    centre = PAGE_W / 2
    pdf.setFillColor(OCEAN)
    pdf.setFont(SERIF_FONT, 14)
    pdf.drawCentredString(centre, TITLE_Y * PAGE_H, "Draw your favourite adventure")
    if book.names:
        pdf.setFillColor(TERRACOTTA)
        pdf.setFont(SERIF_ITALIC, 11)
        pdf.drawCentredString(centre, DATE_Y * PAGE_H, f"by {book.names}")
    pdf.showPage()


def draw_back_cover(pdf, book):
    fill_page(pdf, SAND)
    centre = PAGE_W / 2

    photo_w = PAGE_W * 0.46
    photo_h = photo_w * 4 / 3
    photo_y = PAGE_H * 0.40
    photo_path = resolve_photo_path(book.back_photo, book.photos_dir) if book.back_photo else None
    if book.back_photo and photo_path is None:
        print(f"warning: back cover photo {book.back_photo} not found, back cover has no photo")
    if photo_path:
        image = crop_to_fill(open_photo(photo_path), photo_w, photo_h, book.back_crop_anchor)
        draw_framed_image(pdf, image, centre - photo_w / 2, photo_y, photo_w, photo_h)

    y = photo_y - 52
    pdf.setFillColor(OCEAN)
    pdf.setFont(SERIF_FONT, 24)
    pdf.drawCentredString(centre, y, book.title)

    y -= 26
    pdf.setFillColor(TERRACOTTA)
    pdf.setFont(SERIF_ITALIC, 13)
    pdf.drawCentredString(centre, y, book.subtitle)

    y -= 20
    pdf.setStrokeColor(TERRACOTTA)
    pdf.setLineWidth(1)
    pdf.line(centre - 30, y, centre + 30, y)

    if book.names:
        y -= 26
        pdf.setFillColor(TEXT_MUTED)
        pdf.setFont(SERIF_FONT, 13)
        pdf.drawCentredString(centre, y, book.names)

    pdf.showPage()


def main(args):
    if args:
        folder = Path(args[0])
        if not folder.is_dir():
            sys.exit(f"{folder} is not a folder (expected a trip folder such as photos/olomouc-2027-01-02)")
        book = trip_book(folder)
    else:
        book = povoa_book()

    pages, task_points = build_task_pages(book)
    if not pages:
        print("no completed tasks with photos found, nothing to build")
        return
    if SERIF_FONT == "Helvetica":
        print("warning: Georgia not found, falling back to Helvetica, which is not embedded (Peecho needs embedded fonts)")

    # Trip books without trip dates: the photos' dates say when it was.
    if book.title is None or book.subtitle is None:
        days = sorted(p["taken"].date() for p in pages if p["taken"])
        first, last = (days[0], days[-1]) if days else book.fallback_dates
        book.title = book.title or f"{book.place} {last.year}"
        book.subtitle = book.subtitle or date_range(first, last)

    # Cover photos chosen automatically: the first photo of a 👍 task (else the first photo) on the front,
    # the last photo on the back.
    if not book.cover_photo:
        liked = [p for p in pages if p["first_of_task"] and task_points[p["task_number"] - 1].get("vote") == "up"]
        book.cover_photo = (liked or pages)[0]["photo_path"].stem
    if not book.back_photo and len(pages) > 1 and pages[-1]["photo_path"].stem != book.cover_photo:
        book.back_photo = pages[-1]["photo_path"].stem

    book.pdf_path.parent.mkdir(parents=True, exist_ok=True)
    TILE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cx.set_cache_dir(str(TILE_CACHE_DIR))
    # reportlab declares its initial font on every page even if nothing is written in it; the default
    # (Helvetica) is not embedded and would trip Peecho's embedded-fonts check.
    pdf = canvas.Canvas(str(book.pdf_path), pagesize=A4, initialFontName=SERIF_FONT)
    pdf.setTitle(f"{book.title} — {book.subtitle}")
    draw_cover_page(pdf, book, len(task_points))
    draw_map_page(pdf, book, task_points)
    for page in pages:
        draw_photo_page(pdf, page)
    drawing_page = (len(pages) + 3) % 2 == 1   # cover + map + photos + back cover would be odd
    if drawing_page:
        draw_drawing_page(pdf, book)
    draw_back_cover(pdf, book)
    page_count = pdf.getPageNumber() - 1
    pdf.save()

    size_mb = book.pdf_path.stat().st_size / 1_000_000
    print(f"{book.title} · {book.subtitle}")
    print(f"front cover + map + {len(pages)} photo pages{' + drawing page' if drawing_page else ''} + back cover"
          f" = {page_count} pages ({len(task_points)} tasks)")
    print(f"cover photo {book.cover_photo}, back photo {book.back_photo or '(none)'}")
    if page_count % 2:
        print("warning: odd page count; Peecho needs an even number or it leaves the back cover white")
    if page_count < 24:
        print(f"note: {page_count} pages; Peecho's hardcover needs at least 24 (add photos, or pick a softcover)")
    print(f"wrote {book.pdf_path} ({size_mb:.1f} MB)")


if __name__ == "__main__":
    main(sys.argv[1:])
