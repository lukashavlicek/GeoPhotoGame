# Summer 2026 Memory Book — Project Anchor

> Single source of truth for this project. Saved as `CLAUDE.md` so Claude Code
> loads it automatically each session; a copy lives in the Claude Project
> knowledge so chat sessions share the same context. Record every real choice in
> **`DECISIONS.md`** (and its one-liner in section 8) — capture the *why*, not just the *what*.

---

## 1. What this is

A personal family project built around a 3-week summer holiday in **Póvoa de
Varzim**, near Porto, Portugal. We walk the town, beach and city park over the
three weeks, slowly completing small location-based tasks and photographing
each one. The result becomes a keepsake of the holiday.

It is also a deliberate **learning project**: the goal is to pick up real
geolocation / geodata skills (building on an existing SQL/data background) by
making something genuinely useful rather than doing abstract exercises.

**Players:** the parents run the game; the two ~2.5-year-old boys take part
naturally but don't operate phones or understand the "game" yet. The app is a
tool for the adults; the kids just have fun.

---

## 2. End product (locked)

A physical **"Summer 2026" memory book** the boys can flip through:

- Opens with the **photo-map** — a map of Póvoa with a pin for every task,
  showing where each photo was taken.
- Followed by **per-task pages** — each task with its photo(s) and a caption.

Plus a **digital twin**: an interactive, shareable photo-map (click a pin → see
the photo) generated from the same data.

Both outputs come from one clean dataset (see decision D6).

---

## 3. Architecture — two phases

The project splits into two halves that hand off through the photos:

**Phase 1 — Field app** (used on the phone during the holiday)
A web page showing a map of Póvoa with task pins, your live location, and a
checklist. You complete tasks in any order, shoot photos with the **native
camera**, and tick tasks off. Produces a small **completion log**.

**Phase 2 — Album generator** (Python, run before/after the trip)
Reads the geotagged photos, extracts their GPS, names the places, matches each
photo to a task, and renders both the interactive map and the print-ready book.

**Handoff:** the photos (carrying GPS + timestamp) + the completion log flow
from Phase 1 into Phase 2.

> Build order: **Phase 2 first** — it can be tested today with photos from home,
> and plays to existing Python/data strengths.

---

## 4. Data model (the spine)

One **shared task list** is the backbone — defined once, consumed by both phases.

**Task list — `tasks.geojson`** (single source of truth)
Each task is a GeoJSON Point feature:
- `id` — slug, e.g. `cafe-pastel`
- `title` — e.g. "Order pastéis de nata for everyone and take a photo"
- `type` — `go-to-place` | `find-and-count` | `spot-a-detail`
- `geometry` — Point `[lng, lat]`
- optional `notes` / `hint`

**Completion log** (written by the Phase 1 app)
- `task_id`
- `timestamp` (ISO)
- `location` (lat/lng at the moment of check-off) — optional, helps matching

**Photo record** (derived in Phase 2)
- `path` / filename
- `lat`, `lng` (from EXIF)
- `timestamp` (from EXIF)
- `place_name` (reverse-geocoded)
- `matched_task_id` (computed: nearest task, time as tie-breaker)

---

## 5. Roadmap (milestones)

**Phase 2 — album generator (start here)**
1. **Read photos + GPS.** Extract lat/lng + timestamp from photo EXIF → tidy
   table. *Testable today with local photos.*
2. **Map them.** Reverse-geocode to place names; plot photos as pins on an
   interactive Folium map with thumbnails in popups. *Testable today.*
3. **Group photos by task.** Assign each photo to its nearest task (spatial
   join; time as tie-breaker). *Can fake a few local "tasks" to test.*
4. **Build the printable book.** Static high-res map page + per-task photo pages
   → print-ready PDF.

**Phase 1 — field app (build as the trip approaches)**
5. **Static task map.** Web page showing Póvoa with task pins from `tasks.geojson`.
6. **"You are here" + nearby tasks.** Add browser Geolocation; highlight nearby tasks.
7. **Check off + record.** Tap a task → mark done → write the completion log.

**Assembly (during/after the holiday)**
8. **Play it.** Walk, shoot with native camera, tick off tasks over 3 weeks.
9. **Generate.** Photos + completion log → interactive map + printable book → print.

---

## 6. Tech stack

**Phase 2 (Python)**
- EXIF read: Pillow / piexif / exifread
- Spatial: GeoPandas + Shapely
- Reverse geocoding: geopy → Nominatim (OpenStreetMap)
- Interactive map: Folium
- Static/print map: matplotlib + contextily (basemap)
- Book/PDF layout: matplotlib PDF export (or reportlab if richer layout needed)

**Phase 1 (web)**
- Plain HTML/JS, Leaflet + OpenStreetMap tiles
- Browser Geolocation API
- `tasks.geojson` as the data file
- Hostable free on GitHub Pages

**Tooling**
- VS Code + Python extension
- `venv` + `pip` to start; fall back to `uv` or conda/miniforge if the geo
  stack (GDAL/GEOS) fights the install on Windows
- `git` + private GitHub repo from day one
- Claude Code Desktop for building

---

## 7. Geo concepts to learn (the thread)

- WGS84 latitude/longitude — what phones report; why you can't run Pythagoras on degrees
- EXIF GPS metadata — pulling location out of a photo
- Reverse geocoding — coordinates → place names
- Spatial join / nearest-neighbour — matching photos to tasks
- Haversine / great-circle distance — "which tasks are near me" in the field app
- GeoJSON — storing points
- Map tiles & Leaflet — how web maps draw the world
- Interactive vs static rendering; Web Mercator (EPSG:3857) basics
- GPS accuracy & generous trigger radius (field app)

---

## 8. Decisions log (the *why*)

**Full log: [`DECISIONS.md`](DECISIONS.md)** — the reasons, the options compared, and the open decisions.
When a real choice is made, add it there (next number) and add its one-liner here.

- D1 Book + digital photo-map · D2 Native camera · D3 Link by location + time (→ D8) · D4 One task file as the spine
- D5 Book generator first · D6 Data separate from rendering · D7 Generous geofence (~25–30 m)
- D8 Photos linked to tasks in the app (match by basename; iOS says .jpeg for .HEIC)
- D9 Product A vs B undecided (→ D15) · D10 Peecho A4 hardcover 200 gsm gloss (Póvoa; app → D18)
- D11 reportlab builds the PDF, matplotlib only the map · D12 OSM tiles, not CARTO
- D13 Quest maker POC for our family (→ widened by D15)
- D14 Curated kid-scored catalogue per city is the core; OSM fills the gaps
- D15 Commit to the full app, families first (A)
- D16 Stack: SvelteKit (PWA) + Supabase + the Python book builder as a worker
- D17 Budget ≤ 50 USD/month; AI curation per city behind a queue, approval and spend caps; OSM fallback
- D18 Print partner behind an adapter; Prodigi first (owns Peecho)
- D19 The new app lives in `app/` in this repo

## 9. Working style

- Concept before code — finalise the plan, then build.
- Iterative, small, testable steps over big-bang builds.
- Validate against real data / real sources where possible.
- Prefer practical, use-case-specific guidance over abstract frameworks.

---

## 10. Status

*Day-to-day progress lives in `CarryOnNotes.txt`; this is the summary.*

- **Done:** field app used on the real trip (3–17 Aug 2026); 29 photos + completion log
  imported; book generator builds a 26-page, Peecho-ready PDF (cover, map, photo pages, back
  cover) that passes `src/check_book.py`.
- **Current step:** Póvoa book ordered from Peecho (24 Dec 2026), waiting for delivery.
  Quest maker: `quest_templates.json` (place types + task templates) and
  `src/explore_places.py` (finds OSM places, nearby 2.5 km + day trips 30 km) and
  `src/make_quest.py` (picks a balanced quest -> `quests/*.geojson`). The field app plays a
  generated quest via `index.html?quest=<name>`; quests exist for Valmez and Olomouc. The app now makes quests itself (`quest-maker.js`: place or "use where I am", walk/day-trip sliders) and swaps, removes or adds your own tasks; phone-made quests stay in the phone's storage. It shows a 7-day forecast and offers a rainy-day version when rain is coming. Task quality: a curated, kid-scored place catalogue per city (`catalogues/olomouc.json` and `catalogues/brno.json`, researched by hand; `src/curate_places.py` can do it via the Claude API) gives a curated quest to compare with the OSM one. Judged much better (D14); the app now reads catalogues (`catalogues/index.json`): parent tips first, OSM fills the gaps. The New quest screen asks trip dates, stay length, kids' ages, interests and transport (car / train & bus / walks only); it remembers places you've been to and 👍 / 👎 per task (kept on the phone) and skips them in new quests. Tasks show where they happen (place + address). The loop is closed: the app's "Export for the book" saves a trip file (quest + completions); `src/build_book.py photos/<quest>` builds that trip's book (Póvoa still builds pixel-identical with no argument).
- **Fixed:** the field app now uses OpenStreetMap tiles (was CARTO, see D12).
- **Next: the full app (D15-D18).** Roadmap, each phase as small sessions ending in something visible:
  0. Decisions (done 30 Dec 2026) + look-and-feel mockup (made 31 Dec, look/layout to decide; see DECISIONS.md)
     + one measured curation run (5 USD cap) with search limits the app can show.
  1. New SvelteKit front end (installable PWA): polished planner, map and task list, reusing `quest-maker.js` logic.
  2. Supabase backend: accounts, photo upload from the phone (GPS intact), book built by the Python worker,
     preview and edit the book in the app.
  3. Ordering: print partner API in sandbox (Prodigi first), then payment.
  4. Curation pipeline: daily queue, owner approval, spend caps, OSM fallback.
  5. Friends beta: a link for 2-3 families to use on their next trip.
