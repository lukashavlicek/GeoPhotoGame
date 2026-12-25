"""Quest maker, step 1: explore what OpenStreetMap knows around a place.

Reads the place types and task templates from quest_templates.json, looks up the centre by name
(Nominatim, OpenStreetMap's search), asks the Overpass API (a free, read-only search service for
OpenStreetMap data) for every matching place, then prints them by tier and place type together
with the tasks each place would unlock. Each tier has its own radius: nearby places for everyday
walks, day-trip places worth a drive. Results are saved to output/ for the next step.

Usage:
    python src/explore_places.py                         # default: Valašské Meziříčí
    python src/explore_places.py "Rožnov pod Radhoštěm"  # any place name
    python src/explore_places.py 49.4717 17.9713         # or lat lng

Privacy: the repo is public, so use a town or a public spot as the centre, never a home address.
"""

import json
import math
import re
import sys
import unicodedata
from pathlib import Path

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_FILE = ROOT_DIR / "quest_templates.json"
OUTPUT_DIR = ROOT_DIR / "output"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
# Overpass and Nominatim, like the OSM tile servers, ask clients to identify themselves.
HEADERS = {"User-Agent": "family-photo-book-generator/0.1 (personal, non-commercial)"}

DEFAULT_PLACE = "Valašské Meziříčí"
SEASONS = {"winter", "spring", "summer", "autumn", "any"}
TASK_TYPES = {"go-to-place", "find-and-count", "spot-a-detail"}
SHOW_PER_TYPE = {"nearby": 3, "day_trip": 5}


def load_templates():
    data = json.loads(TEMPLATES_FILE.read_text(encoding="utf-8"))
    tiers, place_types, templates = data["tiers"], data["place_types"], data["templates"]

    problems = []
    ids = [t["id"] for t in templates]
    problems += [f"duplicate template id '{i}'" for i in sorted({i for i in ids if ids.count(i) > 1})]
    problems += [f"place type '{n}': unknown tier '{pt.get('tier')}'"
                 for n, pt in place_types.items() if pt.get("tier") not in tiers]
    for t in templates:
        problems += [f"{t['id']}: unknown place type '{p}'" for p in t["places"] if p not in place_types]
        problems += [f"{t['id']}: unknown season '{s}'" for s in t["seasons"] if s not in SEASONS]
        if t["type"] not in TASK_TYPES:
            problems.append(f"{t['id']}: unknown type '{t['type']}'")
        if not (len(t["ages"]) == 2 and t["ages"][0] <= t["ages"][1]):
            problems.append(f"{t['id']}: ages should be [min, max]")
    if problems:
        sys.exit("quest_templates.json has problems:\n  " + "\n  ".join(problems))
    return tiers, place_types, templates


def geocode(name):
    """Place name -> (lat, lng, display name), via Nominatim. One request per run, as its policy asks."""
    response = requests.get(NOMINATIM_URL, params={"q": name, "format": "json", "limit": 1},
                            headers=HEADERS, timeout=30)
    response.raise_for_status()
    results = response.json()
    if not results:
        sys.exit(f"OpenStreetMap doesn't know a place called '{name}'")
    return float(results[0]["lat"]), float(results[0]["lon"]), results[0]["display_name"]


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


def build_query(tiers, place_types, lat, lng):
    """One Overpass QL query for every place type, each searched at its tier's radius.
    nwr = nodes, ways and relations (points, lines, areas); 'out center tags' gives lines and
    areas a single centre point so everything can be a pin."""
    lines = [f"  nwr{overpass_filter(f)}(around:{tiers[pt['tier']]['radius_m']},{lat},{lng});"
             for pt in place_types.values() for f in pt["osm"]]
    return "[out:json][timeout:120];\n(\n" + "\n".join(lines) + "\n);\nout center tags;"


def place_types_of(tags, place_types):
    def matches(f):
        return all(k in tags and (v == "*" or tags[k] == v) for k, v in f.items())
    return [name for name, pt in place_types.items() if any(matches(f) for f in pt["osm"])]


def is_notable(tags):
    """A Wikipedia or Wikidata link means someone thought the place worth an encyclopedia entry."""
    return "wikidata" in tags or "wikipedia" in tags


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


def slug(text):
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


def main(args):
    tiers, place_types, templates = load_templates()
    if len(args) >= 2 and all(re.fullmatch(r"-?\d+(\.\d+)?", a) for a in args[:2]):
        lat, lng = float(args[0]), float(args[1])
        label = f"{lat}, {lng}"
    else:
        label = " ".join(args) if args else DEFAULT_PLACE
        lat, lng, display = geocode(label)
        print(f"Centre: {display}\n        ({lat:.4f}, {lng:.4f})\n")

    print("Asking OpenStreetMap for places ("
          + ", ".join(f"{t['label']}: {t['radius_m'] / 1000:g} km" for t in tiers.values()) + ") ...\n")
    response = requests.post(OVERPASS_URL, data={"data": build_query(tiers, place_types, lat, lng)},
                             headers=HEADERS, timeout=180)
    response.raise_for_status()

    places, outside, seen = [], 0, set()
    for el in response.json()["elements"]:
        key = f"{el['type']}/{el['id']}"
        if key in seen:
            continue
        seen.add(key)
        tags = el.get("tags", {})
        point = (el["lat"], el["lon"]) if "lat" in el else (el["center"]["lat"], el["center"]["lon"])
        distance = round(haversine_m(lat, lng, *point))
        # Keep only the types whose tier radius reaches the place's centre: 'around' also matches lines
        # and areas that only partly reach in, and a nearby-tier type shouldn't count at day-trip range.
        types = [t for t in place_types_of(tags, place_types)
                 if distance <= tiers[place_types[t]["tier"]]["radius_m"]]
        if not types:
            outside += 1
            continue
        place = {"osm": key, "types": types, "name": tags.get("name", ""), "lat": point[0], "lng": point[1],
                 "distance_m": distance, "notable": is_notable(tags), "tags": tags}
        place["task_ids"] = [t["id"] for t in tasks_for(place, templates)]
        places.append(place)

    for tier_name, tier in tiers.items():
        print(f"=== {tier['label']}, up to {tier['radius_m'] / 1000:g} km ===")
        for type_name, pt in place_types.items():
            if pt["tier"] != tier_name:
                continue
            items = [p for p in places if type_name in p["types"]]
            # Notable and named places first, then by distance: a first, rough idea of "best picks".
            items.sort(key=lambda p: (not p["notable"], not p["name"], p["distance_m"]))
            notable = sum(p["notable"] for p in items)
            print(f"{pt['label']}: {len(items)}" + (f" ({notable} ★ notable)" if notable else ""))
            for p in items[:SHOW_PER_TYPE[tier_name]]:
                star = "★" if p["notable"] else " "
                print(f"   {star} {p['distance_m'] / 1000:5.1f} km  {p['name'] or '(no name)'}")
            if len(items) > SHOW_PER_TYPE[tier_name]:
                print(f"       ... and {len(items) - SHOW_PER_TYPE[tier_name]} more")
        print()

    along = [t for t in templates if not t["places"]]
    print(f"Along-the-way tasks (no place needed): {len(along)}")
    print(f"Skipped {outside} matches whose centre lies outside their tier's radius.")

    OUTPUT_DIR.mkdir(exist_ok=True)
    out_path = OUTPUT_DIR / f"places_{slug(label)}.json"
    out_path.write_text(json.dumps({"centre": {"label": label, "lat": lat, "lng": lng}, "places": places},
                                   ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(places)} places saved to {out_path}")


if __name__ == "__main__":
    main(sys.argv[1:])
