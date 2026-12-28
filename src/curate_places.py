"""AI curator experiment: a kid-friendly place catalogue for one city, researched on the web by Claude.

OpenStreetMap knows where things are, but not what is good for a 3-year-old (in Olomouc 217 of 299
"statues" are memorials, and 0 of 711 cafés are tagged with a kids' area). This script asks Claude
to do what a local parent would: read parent blogs, tip sites and local pages, then list the places
worth going to with toddlers, with a kid score, interests, and tasks written for each place.

Steps:
  1. Research (Claude + web search/fetch)  -> output/curated_<city>_notes.md   (plain notes with sources)
  2. Structure (Claude, validated JSON)    -> catalogues/<city>.json          (the catalogue)
  3. Locate each place: match the OSM places from explore_places.py, else Nominatim
  4. Pick a curated quest for comparison   -> quests/<city>-curated-<season>-<year>.geojson

Usage:
    python src/explore_places.py "Olomouc"          # once: OSM places, used to locate catalogue entries
    python src/curate_places.py "Olomouc"           # research + structure + quest   (costs money, ~1-3 USD)
    python src/curate_places.py "Olomouc" --reuse-notes   # skip research, re-structure saved notes (cheaper)
    python src/curate_places.py "Olomouc" --from-catalogue  # no AI at all: locate + quest from catalogues/<city>.json
                                                            # (e.g. a catalogue researched by hand or in a chat)

Credentials: an `ant auth login` profile or ANTHROPIC_API_KEY (Claude Console account, billed separately
from any claude.ai plan). Never commit a key.
"""

import argparse
import json
import sys
import time
from datetime import date
from pathlib import Path

import anthropic
import requests
from pydantic import BaseModel

from explore_places import HEADERS, haversine_m, slug
from make_quest import plain, season_of

ROOT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = ROOT_DIR / "output"
CATALOGUE_DIR = ROOT_DIR / "catalogues"
QUESTS_DIR = ROOT_DIR / "quests"

MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"  # if a request is declined, the API retries it on another model
DAY_TRIP_RADIUS_M = 30000
NEARBY_RADIUS_M = 2500

INTERESTS = ["animals", "vehicles", "water", "climbing", "nature", "art", "music", "science", "treats", "sport"]

RESEARCH_PROMPT = """You are helping parents of {age}-year-old toddlers plan a holiday in {city}. Find the places in
and around {city} (up to about 30 km) that are genuinely great for children aged 2 to 4: the places a well-informed
local parent would recommend to a friend.

Look especially for what maps don't show well:
- indoor playrooms (herny), kids' cafés and cafés with a play corner (kavárna s dětským koutkem)
- farms, petting zoos, animal parks, ponds with ducks
- playgrounds that are worth a trip (themed, big, special)
- museums or science centres with hands-on sections for small children
- trains, trams, boats, cable cars and other things toddlers love to ride or watch
- seasonal things (Christmas markets, skating, sledging hills, splash pads in summer)
- hidden gems mentioned by parents

Search in the local language as well as English (for a Czech city e.g. "{city} s dětmi", "herna pro děti {city}",
"kam s dětmi {city}", "výlet s malými dětmi"). Prefer parent blogs, family tip sites, the city's and tourism board's
family pages, and recent reviews. Skip places that are only interesting for adults (memorials, galleries without a
kids' programme, churches) unless they have something a toddler would love.

Write plain notes, aiming for 25 to 35 places. For each place give:
- name (as locals write it) and the town or street, so it can be found on a map
- what it is, and why a 2-4 year old would love it (be concrete)
- suitable ages, indoor or outdoor, rough cost (free / low / paid), how long a visit takes, best season
- one or two concrete things a toddler could do or spot there, written as a fun task (e.g. "Feed the goats at ...",
  "Find the bronze turtle and give it a pat")
- the URLs where you found it

Be honest: say when a place is closed in some seasons or when information looked outdated."""

STRUCTURE_PROMPT = """Below are research notes about kid-friendly places in {city}, written for parents of 2-4 year olds.
Turn them into a catalogue. Use only places from the notes; don't invent any.

For each place:
- kid_score: 0.0-1.0, how good it is for a 2-4 year old (1.0 = made for toddlers, 0.5 = fine with some effort,
  below 0.3 = mostly for adults)
- interests: pick from {interests}
- tasks: 1-2 fun, concrete tasks for a {age}-year-old at this very place, short (under 12 words), each with one emoji,
  a type (go-to-place, find-and-count or spot-a-detail) and the one interest it serves (from the list above)
- seasons: any of winter, spring, summer, autumn (all four if year-round)
- months: the months it is open (1-12) when it is only open part of the year, e.g. [4, 5, 6, 7, 8, 9, 10]; empty if all year
- sources: the URLs from the notes
- map_name: the name to look up on a map (the place itself, or e.g. the fountain a statue stands at)

NOTES:
{notes}"""


class Task(BaseModel):
    text: str
    emoji: str
    type: str  # go-to-place | find-and-count | spot-a-detail
    interest: str  # the interest this task serves, e.g. "vehicles" for "Ride the little zoo train"


class CataloguePlace(BaseModel):
    name: str
    map_name: str  # what to look up on the map, e.g. "Arionova kašna" for the bronze turtle
    town: str
    category: str  # e.g. indoor playroom, kids cafe, farm, zoo, playground, museum, ride
    description: str
    why_kids: str
    kid_score: float
    age_min: int
    age_max: int
    interests: list[str]
    indoor: bool
    rain_ok: bool
    cost: str  # free | low | paid
    visit_minutes: int
    seasons: list[str]
    months: list[int]  # open months 1-12, empty = all year (e.g. [4..10] for April-October)
    tasks: list[Task]
    sources: list[str]
    caveats: str


class Catalogue(BaseModel):
    places: list[CataloguePlace]


def text_of(message):
    return "\n".join(b.text for b in message.content if b.type == "text")


def check_stop(message, step):
    if message.stop_reason == "refusal":
        sys.exit(f"{step}: the request was declined ({message.stop_details}).")
    if message.stop_reason == "max_tokens":
        sys.exit(f"{step}: the answer was cut off (max_tokens). Try again or ask for fewer places.")


def research(client, city, age):
    """Claude searches the web and writes notes. Server-side tools can pause a long turn: send it back to continue."""
    messages = [{"role": "user", "content": RESEARCH_PROMPT.format(city=city, age=age)}]
    tools = [{"type": "web_search_20260318", "name": "web_search", "max_uses": 20},
             {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": 15}]
    searches = 0
    for _ in range(6):
        with client.beta.messages.stream(
            model=MODEL, max_tokens=64000, messages=messages, tools=tools,
            thinking={"type": "adaptive"}, output_config={"effort": "high"},
            betas=[FALLBACK_BETA], fallbacks="default",
        ) as stream:
            message = stream.get_final_message()
        searches += sum(1 for b in message.content if b.type == "server_tool_use")
        print(f"  ... {searches} searches/fetches so far ({message.stop_reason})")
        if message.stop_reason != "pause_turn":
            break
        messages.append({"role": "assistant", "content": message.content})
    check_stop(message, "research")
    return text_of(message), message.usage


def structure(client, city, age, notes):
    message = client.beta.messages.parse(
        model=MODEL, max_tokens=16000,
        messages=[{"role": "user", "content": STRUCTURE_PROMPT.format(
            city=city, age=age, interests=", ".join(INTERESTS), notes=notes)}],
        output_format=Catalogue, output_config={"effort": "medium"},
        betas=[FALLBACK_BETA], fallbacks="default",
    )
    check_stop(message, "structure")
    return message.parsed_output, message.usage


def locate(place, osm_places, centre, city):
    """Find coordinates: an OSM place with the same name nearby, else Nominatim by name, then by street address.
    Small venues (playrooms, cafés) are often missing from the OSM places we explored, but Nominatim knows
    many of them or at least their address. Results further than 60 km from the centre are ignored."""
    name = plain(place.get("map_name") or place["name"])
    matches = [p for p in osm_places if p["name"] and len(name) >= 4
               and (plain(p["name"]) == name or name in plain(p["name"]) or plain(p["name"]) in name)
               and len(plain(p["name"])) >= 4]
    if matches:
        best = min(matches, key=lambda p: p["distance_m"])
        return best["lat"], best["lng"], f"osm:{best['osm']}"
    lat, lng = centre["lat"], centre["lng"]
    by_name = [(f"{place.get('map_name') or place['name']}, {city}", "nominatim:name"),
               (place.get("map_name") or place["name"], "nominatim:name")]
    by_address = [(place["town"], "nominatim:address")]
    # A street address with a house number is the most precise; a bare name can match a namesake elsewhere.
    has_number = any(ch.isdigit() for ch in place["town"])
    queries = by_address + by_name if has_number else by_name + by_address
    for q, how in queries:
        time.sleep(1.1)  # Nominatim's usage policy: at most one request per second
        response = requests.get("https://nominatim.openstreetmap.org/search", headers=HEADERS, timeout=30, params={
            "q": q, "format": "json", "limit": 1, "viewbox": f"{lng - 0.6},{lat + 0.4},{lng + 0.6},{lat - 0.4}"})
        if response.ok and response.json():
            r = response.json()[0]
            if haversine_m(lat, lng, float(r["lat"]), float(r["lon"])) <= 60000:
                return float(r["lat"]), float(r["lon"]), how
    return None, None, "not found"


def curated_quest(city, places, centre, season, age, nearby=5, day_trips=3):
    """Best kid score first, at most one place per category, season and age must fit."""
    fitting = [p for p in places if p["lat"] is not None and p["age_min"] <= age <= p["age_max"]
               and season in p["seasons"] and p["tasks"]]
    fitting.sort(key=lambda p: p["kid_score"], reverse=True)
    chosen, used, used_emoji = [], set(), set()
    for tier, limit, count in (("nearby", NEARBY_RADIUS_M, nearby), ("day_trip", DAY_TRIP_RADIUS_M, day_trips)):
        taken = 0
        for p in fitting:
            in_tier = p["distance_m"] <= NEARBY_RADIUS_M if tier == "nearby" else NEARBY_RADIUS_M < p["distance_m"] <= limit
            if taken == count or not in_tier or plain(p["category"]) in used or p["tasks"][0]["emoji"] in used_emoji:
                continue
            # spread out: day trips keep 3 km from each other; nothing on the very same spot (60 m)
            if any(haversine_m(p["lat"], p["lng"], o["lat"], o["lng"]) < (3000 if tier == t == "day_trip" else 60)
                   for t, o in chosen):
                continue
            chosen.append((tier, p))
            used.add(plain(p["category"]))
            used_emoji.add(p["tasks"][0]["emoji"])
            taken += 1
    year = date.today().year
    features = [{
        "type": "Feature",
        "id": f"curated-{slug(p['name'])}",
        "geometry": {"type": "Point", "coordinates": [round(p["lng"], 6), round(p["lat"], 6)]},
        "properties": {"title": p["tasks"][0]["text"], "type": p["tasks"][0]["type"], "emoji": p["tasks"][0]["emoji"],
                       "tier": tier, "place_name": p["name"], "distance_km": round(p["distance_m"] / 1000, 1),
                       "source": "curated", "why": p["why_kids"], "kid_score": p["kid_score"]},
    } for tier, p in chosen]
    return {"type": "FeatureCollection",
            "properties": {"name": f"{city} · curated · {season} {year}", "centre": centre, "season": season,
                           "age": age, "made_in": "curate_places.py"},
            "features": features}


def update_index(catalogue_file, city, centre, places):
    """catalogues/index.json tells the field app which cities have a catalogue (and where they are)."""
    index_file = CATALOGUE_DIR / "index.json"
    index = json.loads(index_file.read_text(encoding="utf-8")) if index_file.exists() else {"catalogues": []}
    entry = {"file": catalogue_file.name, "city": city, "lat": round(centre["lat"], 5), "lng": round(centre["lng"], 5),
             "places": sum(1 for p in places if p["lat"] is not None), "updated": date.today().isoformat()}
    index["catalogues"] = [c for c in index["catalogues"] if c["file"] != entry["file"]] + [entry]
    index_file.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="AI-curated kid-friendly places for a city.")
    parser.add_argument("city")
    parser.add_argument("--age", type=int, default=3)
    parser.add_argument("--reuse-notes", action="store_true", help="skip the web research, use the saved notes")
    parser.add_argument("--from-catalogue", action="store_true",
                        help="no AI: locate the places in catalogues/<city>.json and make the quest")
    args = parser.parse_args()

    city_slug = slug(args.city)
    places_file = OUTPUT_DIR / f"places_{city_slug}.json"
    if not places_file.exists():
        sys.exit(f"Run first:  python src/explore_places.py \"{args.city}\"  (needed to locate places)")
    explored = json.loads(places_file.read_text(encoding="utf-8"))
    centre, osm_places = explored["centre"], explored["places"]

    catalogue_file = CATALOGUE_DIR / f"{city_slug}.json"
    if args.from_catalogue:
        existing = json.loads(catalogue_file.read_text(encoding="utf-8"))
        raw_places = existing["places"]
        meta = {k: v for k, v in existing.items() if k != "places"}
        print(f"Using {len(raw_places)} places from {catalogue_file} (no AI calls)")
    else:
        raw_places, meta = None, {}

    client = None if args.from_catalogue else anthropic.Anthropic()
    notes_file = OUTPUT_DIR / f"curated_{city_slug}_notes.md"
    if args.from_catalogue:
        pass
    elif args.reuse_notes:
        notes = notes_file.read_text(encoding="utf-8")
        print(f"Using saved notes: {notes_file}")
    else:
        print(f"1/4 Researching kid-friendly places in {args.city} on the web (a few minutes) ...")
        notes, usage = research(client, args.city, args.age)
        notes_file.write_text(notes, encoding="utf-8")
        print(f"    notes saved to {notes_file}  (tokens in/out: {usage.input_tokens}/{usage.output_tokens})")

    if not args.from_catalogue:
        print("2/4 Turning the notes into a catalogue ...")
        catalogue, usage = structure(client, args.city, args.age, notes)
        print(f"    {len(catalogue.places)} places  (tokens in/out: {usage.input_tokens}/{usage.output_tokens})")
        raw_places = [cp.model_dump() for cp in catalogue.places]
        meta = {"model": MODEL}

    print("3/4 Locating places on the map ...")
    places = []
    for p in raw_places:
        if str(p.get("located_by", "")).startswith("manual"):   # fixed by hand: keep it
            p = dict(p)
        else:
            p = {k: v for k, v in p.items() if k not in ("lat", "lng", "located_by", "distance_m")}
            p["lat"], p["lng"], p["located_by"] = locate(p, osm_places, centre, args.city)
        p["distance_m"] = round(haversine_m(centre["lat"], centre["lng"], p["lat"], p["lng"])) if p["lat"] else None
        places.append(p)
    places.sort(key=lambda p: p["kid_score"], reverse=True)
    CATALOGUE_DIR.mkdir(exist_ok=True)
    meta.update({"city": args.city, "centre": centre, "age": args.age, "located": date.today().isoformat()})
    catalogue_file.write_text(json.dumps({**meta, "places": places},
                                         ensure_ascii=False, indent=1), encoding="utf-8")

    update_index(catalogue_file, args.city, centre, places)

    print(f"\nCatalogue ({catalogue_file}):")
    for p in places:
        where = f"{p['distance_m'] / 1000:5.1f} km" if p["distance_m"] is not None else "   ? km"
        print(f"  {p['kid_score']:.2f}  {where}  {p['name']}  [{p['category']}]  {p['tasks'][0]['emoji'] if p['tasks'] else ''}"
              + ("" if p["lat"] else "   (not found on the map)"))

    print("\n4/4 Curated quest for comparison:")
    season = season_of(date.today())
    quest = curated_quest(args.city, places, centre, season, args.age)
    QUESTS_DIR.mkdir(exist_ok=True)
    quest_file = QUESTS_DIR / f"{city_slug}-curated-{season}-{date.today().year}.geojson"
    quest_file.write_text(json.dumps(quest, ensure_ascii=False, indent=2), encoding="utf-8")
    for f in quest["features"]:
        pr = f["properties"]
        print(f"  {pr['tier']:8} {pr['emoji']} {pr['title']}   [{pr['place_name']}, {pr['distance_km']} km]")
    print(f"\nwrote {quest_file}")


if __name__ == "__main__":
    main()
