"""Step 4: build the print-ready PDF memory book (map page + one page per photo).

matplotlib draws the map, reportlab assembles the PDF. Every page image is embedded
as a JPEG stream, which reportlab copies into the PDF as-is; matplotlib's PDF backend
would instead store raw pixels and blow the file up to hundreds of MB.
"""

import csv
import io
import json
import math
from pathlib import Path

import contextily as cx
import matplotlib.pyplot as plt
import pillow_heif
from PIL import Image, ImageOps
from reportlab import rl_config
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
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
PHOTO_BOX = (0.05, 0.12, 0.9, 0.8)  # x, y, width, height as fractions of the page
CAPTION_Y = 0.06
CAPTION_FONT = ("Helvetica", 12)
VIDEO_EXTENSIONS = {".mov", ".mp4"}

# Cover page. Colours match the field app (index.html) so the book and the game feel like one thing.
COVER_PHOTO = "IMG_1561"  # filename stem in photos/
COVER_CROP_ANCHOR = 0.85  # where to crop when the photo doesn't fit: 0 keeps the top, 0.5 centre, 1 keeps the bottom
COVER_TITLE = "Portugal 2026"
COVER_SUBTITLE = "Póvoa de Varzim · August 2026"
COVER_NAMES = "T & E"  # left empty, the line is skipped
SAND = HexColor("#faf3e0")
OCEAN = HexColor("#1a4b7a")
TERRACOTTA = HexColor("#c1440e")
TEXT_MUTED = HexColor("#8b7d6b")
COVER_MARGIN = 36  # points; 1.27 cm, clears Peecho's 1 cm minimum on cover borders
SERIF_FONT, SERIF_ITALIC = "Helvetica", "Helvetica-Oblique"
for name, filename in (("Georgia", "georgia.ttf"), ("Georgia-Italic", "georgiai.ttf")):
    font_path = Path("C:/Windows/Fonts") / filename
    if font_path.exists():
        pdfmetrics.registerFont(TTFont(name, str(font_path)))
if "Georgia" in pdfmetrics.getRegisteredFontNames():
    SERIF_FONT = "Georgia"
if "Georgia-Italic" in pdfmetrics.getRegisteredFontNames():
    SERIF_ITALIC = "Georgia-Italic"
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


def load_photo_gps():
    gps = {}
    with open(METADATA_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["lat"] and row["lng"]:
                gps[row["filename"]] = (float(row["lat"]), float(row["lng"]))
    return gps


def resolve_photo_path(filename):
    stem = Path(filename).stem
    for path in sorted(PHOTOS_DIR.glob(f"{stem}.*")):
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            continue
        return path
    return None


def build_task_pages(tasks, completions, photo_gps):
    pages = []
    task_points = []
    for task in tasks:
        entry = completions.get(task["id"])
        if not entry or not entry.get("photo_filenames"):
            continue

        resolved = []
        for filename in entry["photo_filenames"]:
            photo_path = resolve_photo_path(filename)
            if photo_path is None:
                print(f"warning: no photo file found for {filename} ({task['id']})")
                continue
            resolved.append(photo_path)

        if not resolved:
            continue

        lats = [photo_gps[p.name][0] for p in resolved if p.name in photo_gps]
        lngs = [photo_gps[p.name][1] for p in resolved if p.name in photo_gps]
        pin_lat = sum(lats) / len(lats) if lats else task["lat"]
        pin_lng = sum(lngs) / len(lngs) if lngs else task["lng"]

        task_points.append({"title": task["title"], "lat": pin_lat, "lng": pin_lng})
        for i, photo_path in enumerate(resolved, start=1):
            pages.append(
                {"task_title": task["title"], "photo_path": photo_path, "index": i, "total": len(resolved)}
            )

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


def draw_map_panel(fig, rect, points):
    ax = fig.add_axes(rect)
    xs = [p["x"] for p in points]
    ys = [p["y"] for p in points]
    ax.scatter(xs, ys, color="#c0392b", s=180, zorder=3, edgecolor="white", linewidth=1.5)
    for p in points:
        ax.annotate(
            str(p["num"]), xy=(p["x"], p["y"]), ha="center", va="center", color="white",
            fontsize=8, fontweight="bold", zorder=4,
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

    cx.add_basemap(ax, source=BASEMAP, headers=TILE_HEADERS)
    ax.set_axis_off()


def to_jpeg_reader(image):
    """Encode a PIL image as JPEG in memory; reportlab embeds JPEG data without re-encoding."""
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    buffer.seek(0)
    return ImageReader(buffer)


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


def draw_cover_page(pdf, adventure_count):
    pdf.setFillColor(SAND)
    pdf.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)

    photo_x = COVER_MARGIN
    photo_w = PAGE_W - 2 * COVER_MARGIN
    photo_h = PAGE_H * 0.64
    photo_y = PAGE_H - COVER_MARGIN - photo_h
    photo_path = resolve_photo_path(COVER_PHOTO)
    if photo_path is None:
        print(f"warning: cover photo {COVER_PHOTO} not found, cover has no photo")
    else:
        with Image.open(photo_path) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")
        image = crop_to_fill(image, photo_w, photo_h, COVER_CROP_ANCHOR)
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


def draw_map_page(pdf, task_points):
    points = []
    for i, t in enumerate(task_points, start=1):
        x, y = lat_lng_to_web_mercator(t["lat"], t["lng"])
        points.append({"num": i, "title": t["title"], "x": x, "y": y})

    clusters = sorted(cluster_points(points, CLUSTER_THRESHOLD_M), key=len, reverse=True)
    main_cluster, inset_clusters = clusters[0], clusters[1:]

    fig = plt.figure(figsize=A4_PORTRAIT)
    fig.text(0.5, 0.96, "Summer 2026 — Póvoa de Varzim", ha="center", fontsize=16)

    if inset_clusters:
        draw_map_panel(fig, (0.05, 0.46, 0.9, 0.46), main_cluster)
        gap = 0.04
        width = (0.9 - gap * (len(inset_clusters) - 1)) / len(inset_clusters)
        x0 = 0.05
        for cluster in inset_clusters:
            draw_map_panel(fig, (x0, 0.28, width, 0.16), cluster)
            x0 += width + gap
        legend_top = 0.24
    else:
        draw_map_panel(fig, (0.05, 0.30, 0.9, 0.62), main_cluster)
        legend_top = 0.28

    legend_lines = [f"{p['num']}. {p['title']}" for p in points]
    fig.text(0.08, legend_top, "\n".join(legend_lines), ha="left", va="top", fontsize=10, linespacing=1.8)

    png = io.BytesIO()
    fig.savefig(png, format="png", dpi=PRINT_DPI)
    plt.close(fig)
    png.seek(0)
    with Image.open(png) as image:
        page_image = image.convert("RGB")

    pdf.drawImage(to_jpeg_reader(page_image), 0, 0, width=PAGE_W, height=PAGE_H)
    pdf.showPage()


def draw_photo_page(pdf, page):
    box_x, box_y = PHOTO_BOX[0] * PAGE_W, PHOTO_BOX[1] * PAGE_H
    box_w, box_h = PHOTO_BOX[2] * PAGE_W, PHOTO_BOX[3] * PAGE_H

    with Image.open(page["photo_path"]) as image:
        image = ImageOps.exif_transpose(image).convert("RGB")
    # Downscale to exactly what the photo box needs at print resolution; anything more is wasted bytes.
    max_px = (round(box_w / 72 * PRINT_DPI), round(box_h / 72 * PRINT_DPI))
    image.thumbnail(max_px, Image.LANCZOS)

    scale = min(box_w / image.width, box_h / image.height)
    draw_w, draw_h = image.width * scale, image.height * scale
    draw_x = box_x + (box_w - draw_w) / 2
    draw_y = box_y + (box_h - draw_h) / 2
    pdf.drawImage(to_jpeg_reader(image), draw_x, draw_y, width=draw_w, height=draw_h)

    caption = page["task_title"]
    if page["total"] > 1:
        caption += f"  ({page['index']}/{page['total']})"
    font_name, font_size = CAPTION_FONT
    pdf.setFont(font_name, font_size)
    lines = simpleSplit(caption, font_name, font_size, box_w)
    y = CAPTION_Y * PAGE_H + (len(lines) - 1) * font_size * 1.3
    for line in lines:
        pdf.drawCentredString(PAGE_W / 2, y, line)
        y -= font_size * 1.3

    pdf.showPage()


def main():
    tasks = load_tasks()
    completions = load_completions()
    photo_gps = load_photo_gps()

    pages, task_points = build_task_pages(tasks, completions, photo_gps)
    if not pages:
        print("no completed tasks with photos found, nothing to build")
        return

    BOOK_PDF.parent.mkdir(exist_ok=True)
    TILE_CACHE_DIR.mkdir(exist_ok=True)
    cx.set_cache_dir(str(TILE_CACHE_DIR))
    pdf = canvas.Canvas(str(BOOK_PDF), pagesize=A4)
    pdf.setTitle(f"{COVER_TITLE} — Póvoa de Varzim")
    draw_cover_page(pdf, len(task_points))
    draw_map_page(pdf, task_points)
    for page in pages:
        draw_photo_page(pdf, page)
    pdf.save()

    size_mb = BOOK_PDF.stat().st_size / 1_000_000
    print(f"cover + map + {len(pages)} photo pages ({len(task_points)} tasks)")
    print(f"wrote {BOOK_PDF} ({size_mb:.1f} MB)")


if __name__ == "__main__":
    main()
