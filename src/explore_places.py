"""Quest maker, step 1: explore what OpenStreetMap knows around a point.

Reads the place types and task templates from quest_templates.json, asks the Overpass API
(a free, read-only search service for OpenStreetMap data) for every matching place within a
radius, then prints them by place type together with the tasks each place would unlock.
Results are saved to output/ for the next step.

Usage:
    python src/explore_places.py                      # default: Valašské Meziříčí main square, 1 km
    python src/explore_places.py 49.4717 17.9713 800  # lat lng radius_m

Privacy: the repo is public, so use a public spot (a square, a park) as the centre, not a home.
"""

import json
import math
import sys
from pathlib import Path

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_FILE = ROOT_DIR / "quest_templates.json"
OUTPUT_DIR = ROOT_DIR / "output"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
# Overpass, like the OSM tile servers, asks clients to identify themselves.
HEADERS = {"User-Agent": "family-photo-book-generator/0.1 (personal, non-commercial)"}

DEFAULT_CENTRE = (49.4717, 17.9713)  # Masarykovo náměstí, Valašské Meziříčí (a public square)
DEFAULT_RADIUS_M = 1000
SEASONS = {"winter", "spring", "summer", "autumn", "any"}
TASK_TYPES = {"go-to-place", "find-and-count", "spot-a-detail"}


def load_templates():
    data = json.loads(TEMPLATES_FILE.read_text(encoding="utf-8"))
    place_types, templates = data["place_types"], data["templates"]

    problems = []
    ids = [t["id"] for t in templates]
    problems += [f"duplicate template id '{i}'" for i in sorted({i for i in ids if ids.count(i) > 1})]
    for t in templates:
        problems += [f"{t['id']}: unknown place type '{p}'" for p in t["places"] if p not in place_types]
        problems += [f"{t['id']}: unknown season '{s}'" for s in t["seasons"] if s not in SEASONS]
        if t["type"] not in TASK_TYPES:
            problems.append(f"{t['id']}: unknown type '{t['type']}'")
        if not (len(t["ages"]) == 2 and t["ages"][0] <= t["ages"][1]):
            problems.append(f"{t['id']}: ages should be [min, max]")
    if problems:
        sys.exit("quest_templates.json has problems:\n  " + "\n  ".join(problems))
    return place_types, templates


def haversine_m(lat1, lng1, lat2, lng2):
    """Great-circle distance in metres. Degrees aren't metres, so Pythagoras on lat/lng won't do."""
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def overpass_filter(tags):
    """{"natural": "water", "water": "pond"} -> ["natural"="water"]["water"="pond"]; '*' = any value."""
    return "".join(f'["{k}"]' if v == "*" else f'["{k}"="{v}"]' for k, v in tags.items())


def build_query(place_types, lat, lng, radius_m):
    """One Overpass QL query for every place type. nwr = nodes, ways and relations (points, lines,
    areas); 'out center tags' gives lines and areas a single centre point so everything can be a pin."""
    lines = [f"  nwr{overpass_filter(f)}(around:{radius_m},{lat},{lng});"
             for pt in place_types.values() for f in pt["osm"]]
    return "[out:json][timeout:60];\n(\n" + "\n".join(lines) + "\n);\nout center tags;"


def place_types_of(tags, place_types):
    def matches(f):
        return all(k in tags and (v == "*" or tags[k] == v) for k, v in f.items())
    return [name for name, pt in place_types.items() if any(matches(f) for f in pt["osm"])]


def tasks_for(place, templates):
    """Templates this place could become; {name} templates need a named place."""
    found = []
    for t in templates:
        if not set(t["places"]) & set(place["types"]):
            continue
        if "{name}" in t["text"] and not place["name"]:
            continue
        if t.get("name_contains") and t["name_contains"].lower() not in place["name"].lower():
            continue
        found.append(t)
    return found


def main(args):
    lat, lng = (float(args[0]), float(args[1])) if len(args) >= 2 else DEFAULT_CENTRE
    radius_m = int(args[2]) if len(args) >= 3 else DEFAULT_RADIUS_M
    place_types, templates = load_templates()

    print(f"Asking OpenStreetMap for places within {radius_m} m of {lat}, {lng} ...\n")
    response = requests.post(OVERPASS_URL, data={"data": build_query(place_types, lat, lng, radius_m)},
                             headers=HEADERS, timeout=90)
    response.raise_for_status()

    places, outside = [], 0
    for el in response.json()["elements"]:
        tags = el.get("tags", {})
        point = (el["lat"], el["lon"]) if "lat" in el else (el["center"]["lat"], el["center"]["lon"])
        distance = round(haversine_m(lat, lng, *point))
        # 'around' also matches lines and areas that only partly reach into the radius; a quest pin
        # sits at the centre, so judge by that.
        if distance > radius_m:
            outside += 1
            continue
        types = place_types_of(tags, place_types)
        if not types:
            continue
        place = {"osm": f"{el['type']}/{el['id']}", "types": types, "name": tags.get("name", ""),
                 "lat": point[0], "lng": point[1], "distance_m": distance, "tags": tags}
        place["task_ids"] = [t["id"] for t in tasks_for(place, templates)]
        places.append(place)

    for type_name, pt in place_types.items():
        items = sorted((p for p in places if type_name in p["types"]), key=lambda p: p["distance_m"])
        unlocks = sorted({tid for p in items for tid in p["task_ids"]
                          if type_name in next(t for t in templates if t["id"] == tid)["places"]})
        print(f"{pt['label']}: {len(items)}" + (f"  ->  tasks: {', '.join(unlocks)}" if unlocks else ""))
        for p in items[:4]:
            print(f"    {p['distance_m']:>5} m  {p['name'] or '(no name)'}")
        if len(items) > 4:
            print(f"    ... and {len(items) - 4} more")

    along = [t for t in templates if not t["places"]]
    print(f"\nAlong-the-way tasks (no place needed): {len(along)}")
    print(f"Skipped {outside} places whose centre lies outside {radius_m} m.")

    OUTPUT_DIR.mkdir(exist_ok=True)
    out_path = OUTPUT_DIR / f"places_{lat:.4f}_{lng:.4f}_{radius_m}m.json"
    out_path.write_text(json.dumps(places, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(places)} places saved to {out_path}")


if __name__ == "__main__":
    main(sys.argv[1:])
