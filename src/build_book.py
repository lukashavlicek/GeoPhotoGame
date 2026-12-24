"""Step 4: build the print-ready PDF memory book.

Page order: front cover, map page, one page per photo, back cover. This follows Peecho's
hardcover spec: one PDF, single pages, first page = front cover, last page = back cover,
an even page count, 10 mm safety margin on every side, RGB, 300 DPI, fonts embedded.

matplotlib draws the map, reportlab assembles the PDF. Every page image is embedded
as a JPEG stream, which reportlab copies into the PDF as-is; matplotlib's PDF backend
would instead store raw pixels and blow the file up to hundreds of MB.
"""

import csv
import io
import json
import math
from datetime import datetime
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

pillow_heif.register_heif_opener()
rl_config.useA85 = 0  # ASCII85 text-encodes binary streams, adding ~25% size for no benefit

ROOT_DIR = Path(__file__).resolve().parent.parent
PHOTOS_DIR = ROOT_DIR / "photos"
TASKS_GEOJSON = ROOT_DIR / "tasks.geojson"
COMPLETION_LOG = ROOT_DIR / "completion-log.json"
METADATA_CSV = ROOT_DIR / "output" / "photo_metadata.csv"
BOOK_PDF = ROOT_DIR / "output" / "memory_book.pdf"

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

# Book text and photos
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


def load_tasks():
    data = json.loads(TASKS_GEOJSON.read_text(encoding="utf-8"))
    tasks = []
    for feature in data["features"]:
        lng, lat = feature["geometry"]["coordinates"]
        tasks.append({"id": feature["id"], "title": feature["properties"]["title"], "lat": lat, "lng": lng})
    return tasks


def load_completions():
    entries = json.loads(COMPLETION_LOG.read_text(encoding="utf-8"))
    return {entry["task_id"]: entry for entry in entries}


def load_photo_metadata():
    """filename -> {"gps": (lat, lng) or None, "taken": datetime or None}, from read_photos.py output."""
    metadata = {}
    with open(METADATA_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            gps = (float(row["lat"]), float(row["lng"])) if row["lat"] and row["lng"] else None
            taken = datetime.fromisoformat(row["timestamp"]) if row["timestamp"] else None
            metadata[row["filename"]] = {"gps": gps, "taken": taken}
    return metadata


def resolve_photo_path(filename):
    stem = Path(filename).stem
    for path in sorted(PHOTOS_DIR.glob(f"{stem}.*")):
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            continue
        return path
    return None


def build_task_pages(tasks, completions, photo_meta):
    pages = []
    task_points = []
    for task in tasks:
        entry = completions.get(task["id"])
        if task["id"] in EXCLUDE_TASKS or not entry or not entry.get("photo_filenames"):
            continue

        resolved = []
        for filename in entry["photo_filenames"]:
            if Path(filename).stem in EXCLUDE_PHOTOS:
                continue
            photo_path = resolve_photo_path(filename)
            if photo_path is None:
                print(f"warning: no photo file found for {filename} ({task['id']})")
                continue
            resolved.append(photo_path)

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
        task_points.append({"title": task["title"], "lat": pin_lat, "lng": pin_lng})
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

def draw_cover_page(pdf, adventure_count):
    fill_page(pdf, SAND)

    photo_x = COVER_MARGIN
    photo_w = PAGE_W - 2 * COVER_MARGIN
    photo_h = PAGE_H * 0.64
    photo_y = PAGE_H - COVER_MARGIN - photo_h
    photo_path = resolve_photo_path(COVER_PHOTO)
    if photo_path is None:
        print(f"warning: cover photo {COVER_PHOTO} not found, cover has no photo")
    else:
        image = crop_to_fill(open_photo(photo_path), photo_w, photo_h, COVER_CROP_ANCHOR)
        pdf.drawImage(to_jpeg_reader(image), photo_x, photo_y, width=photo_w, height=photo_h)

    centre = PAGE_W / 2
    y = photo_y - 110 + (10 if COVER_NAMES else 0)  # roughly centres the text block under the photo
    pdf.setFillColor(OCEAN)
    pdf.setFont(SERIF_FONT, 48)
    pdf.drawCentredString(centre, y, COVER_TITLE)

    y -= 34
    pdf.setFillColor(TERRACOTTA)
    pdf.setFont(SERIF_ITALIC, 16)
    pdf.drawCentredString(centre, y, COVER_SUBTITLE)

    y -= 22
    pdf.setStrokeColor(TERRACOTTA)
    pdf.setLineWidth(1)
    pdf.line(centre - 30, y, centre + 30, y)

    pdf.setFillColor(TEXT_MUTED)
    y -= 28
    if COVER_NAMES:
        pdf.setFont(SERIF_FONT, 16)
        y -= 4
        pdf.drawCentredString(centre, y, COVER_NAMES)
        y -= 22
    pdf.setFont(SERIF_FONT, 12)
    pdf.drawCentredString(centre, y, f"{adventure_count} little adventures")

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


def draw_map_page(pdf, task_points):
    points = []
    for i, t in enumerate(task_points, start=1):
        x, y = lat_lng_to_web_mercator(t["lat"], t["lng"])
        points.append({"num": i, "title": t["title"], "x": x, "y": y})

    clusters = sorted(cluster_points(points, CLUSTER_THRESHOLD_M), key=len, reverse=True)
    main_cluster, inset_clusters = clusters[0], clusters[1:]

    fig = plt.figure(figsize=A4_PORTRAIT, facecolor=SAND_HEX)
    fig.text(0.5, 0.945, COVER_TITLE, ha="center", va="top", fontsize=26, color=OCEAN_HEX)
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
    for i, p in enumerate(points):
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


def draw_back_cover(pdf):
    fill_page(pdf, SAND)
    centre = PAGE_W / 2

    photo_w = PAGE_W * 0.46
    photo_h = photo_w * 4 / 3
    photo_y = PAGE_H * 0.40
    photo_path = resolve_photo_path(BACK_PHOTO) if BACK_PHOTO else None
    if BACK_PHOTO and photo_path is None:
        print(f"warning: back cover photo {BACK_PHOTO} not found, back cover has no photo")
    if photo_path:
        image = crop_to_fill(open_photo(photo_path), photo_w, photo_h, BACK_CROP_ANCHOR)
        draw_framed_image(pdf, image, centre - photo_w / 2, photo_y, photo_w, photo_h)

    y = photo_y - 52
    pdf.setFillColor(OCEAN)
    pdf.setFont(SERIF_FONT, 24)
    pdf.drawCentredString(centre, y, COVER_TITLE)

    y -= 26
    pdf.setFillColor(TERRACOTTA)
    pdf.setFont(SERIF_ITALIC, 13)
    pdf.drawCentredString(centre, y, COVER_SUBTITLE)

    y -= 20
    pdf.setStrokeColor(TERRACOTTA)
    pdf.setLineWidth(1)
    pdf.line(centre - 30, y, centre + 30, y)

    if COVER_NAMES:
        y -= 26
        pdf.setFillColor(TEXT_MUTED)
        pdf.setFont(SERIF_FONT, 13)
        pdf.drawCentredString(centre, y, COVER_NAMES)

    pdf.showPage()


def main():
    tasks = load_tasks()
    completions = load_completions()
    photo_meta = load_photo_metadata()

    pages, task_points = build_task_pages(tasks, completions, photo_meta)
    if not pages:
        print("no completed tasks with photos found, nothing to build")
        return
    if SERIF_FONT == "Helvetica":
        print("warning: Georgia not found, falling back to Helvetica, which is not embedded (Peecho needs embedded fonts)")

    BOOK_PDF.parent.mkdir(exist_ok=True)
    TILE_CACHE_DIR.mkdir(exist_ok=True)
    cx.set_cache_dir(str(TILE_CACHE_DIR))
    # reportlab declares its initial font on every page even if nothing is written in it; the default
    # (Helvetica) is not embedded and would trip Peecho's embedded-fonts check.
    pdf = canvas.Canvas(str(BOOK_PDF), pagesize=A4, initialFontName=SERIF_FONT)
    pdf.setTitle(f"{COVER_TITLE} — Póvoa de Varzim")
    draw_cover_page(pdf, len(task_points))
    draw_map_page(pdf, task_points)
    for page in pages:
        draw_photo_page(pdf, page)
    draw_back_cover(pdf)
    page_count = pdf.getPageNumber() - 1
    pdf.save()

    size_mb = BOOK_PDF.stat().st_size / 1_000_000
    print(f"front cover + map + {len(pages)} photo pages + back cover = {page_count} pages ({len(task_points)} tasks)")
    if page_count % 2:
        print("warning: odd page count; Peecho needs an even number or it leaves the back cover white")
    print(f"wrote {BOOK_PDF} ({size_mb:.1f} MB)")


if __name__ == "__main__":
    main()
