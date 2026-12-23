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
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader, simpleSplit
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
PHOTO_BOX = (0.05, 0.12, 0.9, 0.8)  # x, y, width, height as fractions of the page
CAPTION_Y = 0.06
CAPTION_FONT = ("Helvetica", 12)
VIDEO_EXTENSIONS = {".mov", ".mp4"}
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

    cx.add_basemap(ax, source=cx.providers.CartoDB.Voyager)
    ax.set_axis_off()


def to_jpeg_reader(image):
    """Encode a PIL image as JPEG in memory; reportlab embeds JPEG data without re-encoding."""
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    buffer.seek(0)
    return ImageReader(buffer)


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
    pdf = canvas.Canvas(str(BOOK_PDF), pagesize=A4)
    pdf.setTitle("Summer 2026 — Póvoa de Varzim")
    draw_map_page(pdf, task_points)
    for page in pages:
        draw_photo_page(pdf, page)
    pdf.save()

    size_mb = BOOK_PDF.stat().st_size / 1_000_000
    print(f"{len(task_points)} tasks, {len(pages)} photo pages")
    print(f"wrote {BOOK_PDF} ({size_mb:.1f} MB)")


if __name__ == "__main__":
    main()
