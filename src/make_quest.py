"""Quest maker, step 2: choose a balanced quest from the places explore_places.py found.

Reads output/places_<place>.json and quest_templates.json, keeps the templates that fit the
season and the kids' age, scores every (place, task) pair, then picks greedily: highest score
first, at most one place per place type, and never two picks closer than a minimum distance
(which also merges duplicates, e.g. one footbridge mapped as several pieces). Adds a few
along-the-way tasks, then writes the quest as GeoJSON to quests/ and a map preview to output/.

Usage:
    python src/explore_places.py "Valašské Meziříčí"     # first, once per place
    python src/make_quest.py "Valašské Meziříčí"
    python src/make_quest.py "Valašské Meziříčí" --season summer --age 4 --nearby 6 --day-trips 4
    python src/make_quest.py "Valašské Meziříčí" --seed 7   # a different mix among similar picks
    python src/make_quest.py --open                          # also show the map preview in the browser
    python src/make_quest.py --exclude zoo --exclude Pustevny  # leave out a place type, task id or place name

The preview must be opened through a web server (--open does that): opened as a plain file, the
browser sends no Referer header, and OpenStreetMap's tile servers answer with "Access blocked".
"""

import argparse
import functools
import http.server
import json
import random
import sys
import unicodedata
import webbrowser
from datetime import date
from pathlib import Path

import folium

from explore_places import DEFAULT_PLACE, haversine_m, load_templates, slug

ROOT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = ROOT_DIR / "output"
QUESTS_DIR = ROOT_DIR / "quests"

DEFAULT_AGE = 3  # T & E, winter 2026/27
MIN_SPACING_M = {"nearby": 120, "day_trip": 3000}  # no two picks closer than this (also merges pieces of one place)
# Score weights. Appeal (per place type, in quest_templates.json) matters most.
W_APPEAL, W_SPECIAL, W_NAMED, W_NOTABLE = 2.0, 3.0, 1.0, {"nearby": 0.5, "day_trip": 3.0}
DISTANCE_PENALTY_PER_KM = {"nearby": 1.0, "day_trip": 0.02}  # walks should be short; drives can be long


def season_of(day):
    return {12: "winter", 1: "winter", 2: "winter", 3: "spring", 4: "spring", 5: "spring",
            6: "summer", 7: "summer", 8: "summer"}.get(day.month, "autumn")


def fits(template, season, age):
    return ("any" in template["seasons"] or season in template["seasons"]) and \
        template["ages"][0] <= age <= template["ages"][1]


def plain(text):
    """Lowercase without accents, so 'Lesna' matches 'Lešná'."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def is_excluded(excludes, type_name=None, template_id=None, place_name=""):
    """--exclude values match a place type, a task id, or part of a place name (ignoring case and accents)."""
    for e in excludes:
        e = plain(e)
        if e in (type_name, template_id) or (place_name and e in plain(place_name)):
            return True
    return False


def candidates(places, place_types, templates, season, age, rng, excludes=()):
    """Every (place, place type, template) combination that fits, with a score."""
    by_id = {t["id"]: t for t in templates}
    found = []
    for place in places:
        for type_name in place["types"]:
            if is_excluded(excludes, type_name=type_name, place_name=place["name"]):
                continue
            pt = place_types[type_name]
            tier = pt["tier"]
            options = [by_id[tid] for tid in place["task_ids"]
                       if type_name in by_id[tid]["places"] and fits(by_id[tid], season, age)
                       and not is_excluded(excludes, template_id=tid)]
            if not options:
                continue
            # A task written for this very place (name_contains) beats a generic one.
            special = [t for t in options if t.get("name_contains")]
            template = special[0] if special else options[0]
            score = (W_APPEAL * pt.get("appeal", 1)
                     + W_SPECIAL * bool(special)
                     + W_NAMED * bool(place["name"])
                     + W_NOTABLE[tier] * place["notable"]
                     - DISTANCE_PENALTY_PER_KM[tier] * place["distance_m"] / 1000
                     + rng.uniform(0, 0.8))  # zero unless --seed is given
            found.append({"place": place, "type": type_name, "tier": tier, "template": template, "score": score})
    return sorted(found, key=lambda c: c["score"], reverse=True)


def pick(cands, tier, count, chosen):
    """Greedy: best score first, one per place type, spaced out from everything already chosen."""
    used_types = {c["type"] for c in chosen}
    used_templates = {c["template"]["id"] for c in chosen}
    picked = []
    for c in cands:
        if len(picked) == count:
            break
        if c["tier"] != tier or c["type"] in used_types or c["template"]["id"] in used_templates:
            continue
        p = c["place"]
        if any(haversine_m(p["lat"], p["lng"], o["place"]["lat"], o["place"]["lng"]) < MIN_SPACING_M[tier]
               for o in chosen + picked):
            continue
        picked.append(c)
        used_types.add(c["type"])
        used_templates.add(c["template"]["id"])
    return picked


def pick_along_the_way(templates, season, age, count, rng, excludes=()):
    """Season-specific tasks first (they make the quest feel like this time of year), then 'any'."""
    options = [t for t in templates if not t["places"] and fits(t, season, age)
               and not is_excluded(excludes, template_id=t["id"])]
    rng.shuffle(options)
    options.sort(key=lambda t: "any" in t["seasons"])
    return options[:count]


def to_feature(c=None, template=None):
    if c is None:  # along-the-way task: no fixed place, so no geometry
        return {"type": "Feature", "id": template["id"], "geometry": None,
                "properties": {"title": template["text"], "type": template["type"],
                               "emoji": template["emoji"], "tier": "along_the_way"}}
    p, t = c["place"], c["template"]
    return {
        "type": "Feature",
        "id": f"{t['id']}-{slug(p['name']) or p['osm'].replace('/', '-')}",
        "geometry": {"type": "Point", "coordinates": [round(p["lng"], 6), round(p["lat"], 6)]},
        "properties": {"title": t["text"].replace("{name}", p["name"]), "type": t["type"], "emoji": t["emoji"],
                       "tier": c["tier"], "place_name": p["name"], "distance_km": round(p["distance_m"] / 1000, 1),
                       "osm": p["osm"]},
    }


def write_preview(path, centre, chosen, tiers):
    m = folium.Map(location=[centre["lat"], centre["lng"]], zoom_start=10, tiles="OpenStreetMap")
    for tier_name, colour in (("nearby", "#c1440e"), ("day_trip", "#1a4b7a")):
        folium.Circle([centre["lat"], centre["lng"]], radius=tiers[tier_name]["radius_m"], color=colour,
                      weight=1, fill=False, tooltip=tiers[tier_name]["label"]).add_to(m)
    for c in chosen:
        p = c["place"]
        colour = "#c1440e" if c["tier"] == "nearby" else "#1a4b7a"
        icon = folium.DivIcon(html=f'<div style="font-size:22px;background:white;border:2px solid {colour};'
                                   f'border-radius:50%;width:34px;height:34px;text-align:center;line-height:30px">'
                                   f'{c["template"]["emoji"]}</div>')
        title = c["template"]["text"].replace("{name}", p["name"])
        folium.Marker([p["lat"], p["lng"]], icon=icon,
                      popup=f"<b>{title}</b><br>{p['name'] or '(no name)'} · {p['distance_m'] / 1000:.1f} km").add_to(m)
    m.save(str(path))


def serve_and_open(path, port=8000):
    """Serve output/ on localhost so the browser sends a Referer that OSM's tile servers accept."""
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(path.parent))
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        url = f"http://localhost:{port}/{path.name}"
        print(f"\nShowing the preview at {url}  (press Ctrl+C here to stop)")
        webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("stopped")


def main():
    parser = argparse.ArgumentParser(description="Choose a quest from explored places.")
    parser.add_argument("place", nargs="?", default=DEFAULT_PLACE)
    parser.add_argument("--season", choices=["winter", "spring", "summer", "autumn"], default=season_of(date.today()))
    parser.add_argument("--age", type=int, default=DEFAULT_AGE)
    parser.add_argument("--nearby", type=int, default=5)
    parser.add_argument("--day-trips", type=int, default=3)
    parser.add_argument("--along", type=int, default=0, help="along-the-way tasks (off for now; try --along 2)")
    parser.add_argument("--seed", type=int, default=None, help="shuffle similar-scoring picks for an alternative quest")
    parser.add_argument("--open", action="store_true", help="show the map preview in the browser")
    parser.add_argument("--exclude", action="append", default=[], metavar="WHAT",
                        help="leave out a place type (zoo), task id (train-wave) or part of a place name (Lešná); repeatable")
    parser.add_argument("--include", action="append", default=[], metavar="TYPE",
                        help="always pick one place of this type, e.g. indoor_play; repeatable")
    args = parser.parse_args()

    places_file = OUTPUT_DIR / f"places_{slug(args.place)}.json"
    if not places_file.exists():
        sys.exit(f"No places for '{args.place}' yet. Run first:  python src/explore_places.py \"{args.place}\"")
    explored = json.loads(places_file.read_text(encoding="utf-8"))
    centre, places = explored["centre"], explored["places"]
    tiers, place_types, templates = load_templates()

    rng = random.Random(args.seed)
    if args.seed is None:
        rng.uniform = lambda a, b: 0.0  # deterministic: same inputs, same quest
    unknown = [e for e in args.exclude if not any(
        plain(e) in (n, t["id"]) for n in place_types for t in templates) and not any(
        plain(e) in plain(p["name"]) for p in places)]
    if unknown:
        print(f"note: --exclude {', '.join(unknown)} matched nothing (check the spelling)\n")
    bad = [t for t in args.include if t not in place_types]
    if bad:
        sys.exit(f"--include {', '.join(bad)}: unknown place type. Known: {', '.join(place_types)}")
    cands = candidates(places, place_types, templates, args.season, args.age, rng, args.exclude)
    chosen = []
    for type_name in args.include:  # wished-for types first, then the best of the rest
        chosen += pick([c for c in cands if c["type"] == type_name], place_types[type_name]["tier"], 1, chosen)
    for tier_name, count in (("nearby", args.nearby), ("day_trip", args.day_trips)):
        chosen += pick(cands, tier_name, count - sum(c["tier"] == tier_name for c in chosen), chosen)
    along = pick_along_the_way(templates, args.season, args.age, args.along, random.Random(args.seed or 0),
                               args.exclude)

    quest_name = f"{slug(args.place)}-{args.season}-{date.today().year}"
    features = [to_feature(c) for c in chosen] + [to_feature(template=t) for t in along]
    quest = {"type": "FeatureCollection",
             "properties": {"name": f"{args.place} · {args.season} {date.today().year}", "centre": centre,
                            "season": args.season, "age": args.age},
             "features": features}
    QUESTS_DIR.mkdir(exist_ok=True)
    quest_path = QUESTS_DIR / f"{quest_name}.geojson"
    quest_path.write_text(json.dumps(quest, ensure_ascii=False, indent=2), encoding="utf-8")
    preview_path = OUTPUT_DIR / f"quest_preview_{quest_name}.html"
    write_preview(preview_path, centre, chosen, tiers)

    print(f"Quest for {args.place}, {args.season}, age {args.age}:\n")
    for tier_name in ("nearby", "day_trip"):
        print(f"  {tiers[tier_name]['label']}")
        for c in (c for c in chosen if c["tier"] == tier_name):
            title = c["template"]["text"].replace("{name}", c["place"]["name"])
            where = c["place"]["name"] or place_types[c["type"]]["label"].lower()
            print(f"    {c['template']['emoji']}  {title}   [{where}, {c['place']['distance_m'] / 1000:.1f} km]")
    if along:
        print("  Along the way")
    for t in along:
        print(f"    {t['emoji']}  {t['text']}")
    print(f"\nwrote {quest_path}\nmap preview: {preview_path}")
    if args.open:
        serve_and_open(preview_path)
    else:
        print("(view it with --open; opening the file directly gets blocked map tiles)")


if __name__ == "__main__":
    main()
