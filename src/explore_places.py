"""Quest maker, step 1: explore what OpenStreetMap knows around a point.

Asks the Overpass API (a free, read-only search service for OpenStreetMap data) for
kid-friendly places within a radius, then prints them grouped by category with their
walking-distance estimate. Raw results are saved to output/ for the next steps.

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
OUTPUT_DIR = ROOT_DIR / "output"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
# Overpass, like the OSM tile servers, asks clients to identify themselves.
HEADERS = {"User-Agent": "family-photo-book-generator/0.1 (personal, non-commercial)"}

DEFAULT_CENTRE = (49.4717, 17.9713)  # Masarykovo náměstí, Valašské Meziříčí (a public square)
DEFAULT_RADIUS_M = 1000

# OpenStreetMap describes every place with key=value "tags". Each category below is a list of
# tag filters in Overpass syntax; a place matching any of them lands in that category.
CATEGORIES = {
    "Playgrounds": ['["leisure"="playground"]'],
    "Parks & gardens": ['["leisure"="park"]', '["leisure"="garden"]["access"!="private"]'],
    "Water (ponds, fountains, rivers)": ['["natural"="water"]', '["amenity"="fountain"]', '["waterway"="river"]'],
    "Treats (ice cream, bakery, café)": ['["amenity"="ice_cream"]', '["shop"="bakery"]', '["amenity"="cafe"]'],
    "Animals": ['["tourism"="zoo"]', '["leisure"="animal_enclosure"]', '["shop"="pet"]'],
    "Trains & transport": ['["railway"="station"]', '["railway"="tram_stop"]', '["amenity"="bus_station"]'],
    "Viewpoints & towers": ['["tourism"="viewpoint"]', '["man_made"="tower"]["tower:type"="observation"]'],
    "Art & statues": ['["tourism"="artwork"]', '["historic"="memorial"]', '["historic"="monument"]'],
    "History (castles, churches, old things)": ['["historic"="castle"]', '["amenity"="place_of_worship"]',
                                                '["historic"="building"]', '["historic"="archaeological_site"]'],
    "Museums & attractions": ['["tourism"="museum"]', '["tourism"="attraction"]', '["amenity"="library"]'],
}


def haversine_m(lat1, lng1, lat2, lng2):
    """Great-circle distance in metres. Degrees aren't metres, so Pythagoras on lat/lng won't do."""
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def build_query(lat, lng, radius_m):
    """One Overpass QL query for all categories. nwr = nodes, ways and relations (points, lines,
    areas); 'out center tags' gives areas a single centre point so everything can be a pin."""
    lines = []
    for filters in CATEGORIES.values():
        for f in filters:
            lines.append(f"  nwr{f}(around:{radius_m},{lat},{lng});")
    return "[out:json][timeout:60];\n(\n" + "\n".join(lines) + "\n);\nout center tags;"


def categorise(tags):
    for category, filters in CATEGORIES.items():
        for f in filters:
            conditions = [c.strip('[]').replace('"', '') for c in f.split('][')]
            if all(_matches(tags, cond) for cond in conditions):
                return category
    return None


def _matches(tags, condition):
    if "!=" in condition:
        key, value = condition.split("!=")
        return tags.get(key) != value
    key, value = condition.split("=")
    return tags.get(key) == value


def main(args):
    lat, lng = (float(args[0]), float(args[1])) if len(args) >= 2 else DEFAULT_CENTRE
    radius_m = int(args[2]) if len(args) >= 3 else DEFAULT_RADIUS_M

    print(f"Asking OpenStreetMap for places within {radius_m} m of {lat}, {lng} ...\n")
    response = requests.post(OVERPASS_URL, data={"data": build_query(lat, lng, radius_m)},
                             headers=HEADERS, timeout=90)
    response.raise_for_status()
    elements = response.json()["elements"]

    places = []
    for el in elements:
        tags = el.get("tags", {})
        point = (el["lat"], el["lon"]) if "lat" in el else (el["center"]["lat"], el["center"]["lon"])
        category = categorise(tags)
        if category is None:
            continue
        places.append({
            "osm": f"{el['type']}/{el['id']}",
            "category": category,
            "name": tags.get("name", ""),
            "lat": point[0],
            "lng": point[1],
            "distance_m": round(haversine_m(lat, lng, *point)),
            "tags": tags,
        })

    by_category = {c: sorted((p for p in places if p["category"] == c), key=lambda p: p["distance_m"])
                   for c in CATEGORIES}
    for category, items in by_category.items():
        named = sum(1 for p in items if p["name"])
        print(f"{category}: {len(items)} ({named} named)")
        for p in items[:6]:
            kind = next((f"{k}={p['tags'][k]}" for k in ("leisure", "amenity", "shop", "tourism",
                         "historic", "natural", "railway", "man_made", "waterway") if k in p["tags"]), "")
            print(f"    {p['distance_m']:>5} m  {p['name'] or '(no name)'}  [{kind}]")
        if len(items) > 6:
            print(f"    ... and {len(items) - 6} more")
        print()

    OUTPUT_DIR.mkdir(exist_ok=True)
    out_path = OUTPUT_DIR / f"places_{lat:.4f}_{lng:.4f}_{radius_m}m.json"
    out_path.write_text(json.dumps(places, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(places)} places in total, saved to {out_path}")


if __name__ == "__main__":
    main(sys.argv[1:])
