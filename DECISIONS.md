# Decisions

Every real choice in this project, with the *why*. Newest decisions go at the bottom with the next
number. When a later decision changes an earlier one, the earlier one gets a "→ changed by" note instead
of being deleted, so the history stays readable.

`CLAUDE.md` (section 8) keeps a one-line index of these; this file holds the full story.

**Architecture diagram** (all layers of the app, from D16-D18):
https://claude.ai/artifact/1nQmauRYYxwMJbF2nLcVsS. Whenever a decision changes the stack, a
service or a phase, update the diagram in the same session (and its "Updated" date).

| # | Date | Decision | Status |
|---|---|---|---|
| D1 | 2026 | End product = physical book + digital photo-map | active |
| D2 | 2026 | Native camera, not in-browser capture | active |
| D3 | 2026 | Link photos to tasks by location + time | → changed by D8 |
| D4 | 2026 | One shared task file as the spine | active (quests now also come from the app) |
| D5 | 2026 | Build Phase 2 (book generator) first | done |
| D6 | 2026 | Separate data from rendering | active |
| D7 | 2026 | Generous geofence radius (~25–30 m) | active |
| D8 | Jul 2026 | Photos linked to tasks explicitly in the field app | active |
| D9 | Sep/Dec 2026 | Possible product, no A-vs-B decision yet | → decided by D15 |
| D10 | Dec 2026 | Print with Peecho: A4 upright hardcover, 200 gsm gloss | active for Póvoa; → D18 for the app |
| D11 | Dec 2026 | reportlab assembles the PDF; matplotlib only draws the map | active |
| D12 | Dec 2026 | OpenStreetMap tiles, not CARTO | active |
| D13 | Dec 2026 | Quest maker as a POC for our own family first | → widened by D15 |
| D14 | Dec 2026 | Curated, kid-scored place catalogue per city is the core | active |
| D15 | 30 Dec 2026 | Commit to the full app, families first (A) | active |
| D16 | 30 Dec 2026 | Stack: SvelteKit + Supabase + Python worker | active |
| D17 | 30 Dec 2026 | Budget up to 50 USD/month; AI curation behind guardrails | active |
| D18 | 30 Dec 2026 | Print partner behind an adapter; Prodigi first | active |
| D19 | 31 Dec 2026 | The new app lives in `app/` in this repo | active |

---

## The Póvoa project (D1–D14)

**D1 — End product = physical book + digital photo-map.** Wanted something tangible to give the boys,
not just a digital file; the photo-map also directly supports the geolocation learning goal.

**D2 — Native camera, not in-browser capture.** Photos taken through a web page usually lose their GPS
data; the photo-map needs that GPS, so shoot with the normal phone camera.

**D3 — Link photos to tasks by location + time, not by capturing in-app.** More robust over a relaxed
3-week trip (full-quality photos, auto-backup, GPS intact), and the matching is itself a useful
spatial-join exercise. *→ Changed by D8: the app now records which photos belong to which task.*

**D4 — One shared `tasks.geojson` as the spine.** Defined once; the field app reads it for pins, the
generator reads it for matching. *Today quests also come from the app (`quests/*.geojson` or the phone),
and the trip file carries the quest to the book builder.*

**D5 — Build Phase 2 first.** Testable locally before the holiday; plays to existing Python/data strengths.

**D6 — Separate data from rendering.** Once the geotagged, task-linked dataset is clean, it pours into
both an interactive map and a print PDF — no need to choose the output format early.

**D7 — Generous geofence radius (~25–30 m) in the field app.** GPS wobbles near seafront buildings and
over open beach; a tight radius would feel broken.

**D8 — Photos are linked to tasks explicitly in the field app (Jul 2026).** The app's "attach photo"
records filenames per task, so the generator doesn't need spatial matching. iOS reports these names as
`.jpeg` even when the files are `.HEIC`, so matching is by basename.

**D9 — Possible product, but no A-vs-B decision yet (Sep/Dec 2026).** After designing an album by hand
took 4+ hours, the idea grew into a product: (A) families generate a quest for any destination, or
(B) hotels/tourism boards offer a quest that ends in a keepsake. Both share one engine (tasks → photos →
automatic book), so build the engine and decide later from real reactions. Work in small, fun sessions;
the first goal is simply the Póvoa book printed. *→ Decided by D15: families first.*

**D10 — Print with Peecho: A4 upright hardcover, 200 gsm gloss (Dec 2026).** Accepts one print-ready PDF,
no account or minimum order. Spec drives the book: front cover = first page, back cover = last page, even
page count, 10 mm safety margin, RGB, 300 DPI, fonts embedded, no bleed. Quoted 509 Kč incl. VAT +
shipping for 32 pages; final book is 26. Cewe: no public API. *For the app, see D18.*

**D11 — reportlab assembles the PDF; matplotlib only draws the map (Dec 2026).** matplotlib's PDF backend
stored photos as raw pixels (211 MB); reportlab keeps JPEG compression (~42 MB).

**D12 — OpenStreetMap tiles, not CARTO (Dec 2026).** CARTO's free basemaps now need an API key. OSM needs a
descriptive User-Agent and caching (tile usage policy) and an attribution line.

**D13 — Build the quest maker as a POC for our own family first (Dec 2026).** Task content is written for
T & E (ages 2–4) and tested on real walks in Valmez. The structure stays general: every task template
carries an age range, so other ages are just more templates later. Designing for "all families" now would
be guesswork and invites overthinking. Trigger for the bigger picture: once the Valmez quest works, try it
with 1–2 friend families with other ages. *→ Widened by D15: we build the full app and test as we go.*

**D14 — A curated, kid-scored place catalogue per city is the core; OSM fills the gaps (Dec 2026).**
OSM-only quests felt random (most "statues" are memorials, kids' cafés aren't tagged). A hand-researched
Olomouc catalogue (family blogs, tourism pages, listings) gave a quest I'd actually play with the boys,
including places new to me. Brno (28 Dec) confirmed it carries over to a second city. Cost is per city, not
per family: research once, reuse for everyone. Open worry: what curation costs at scale (see D17).

---

## The full app (D15–)

### D15 — Commit to the full app, families first (A) (30 Dec 2026)

Testing in new places or with friends takes long because everyone is busy, and the open-ended "test it
and move on" mode left the project in limbo. Decision: build the real thing — a polished installable app,
photo upload, a book made and ordered from the app — and test as we go.

Families plan their own quest (the planner: place, dates, stay, kids' ages, interests, transport).
Hotels and tourism boards (B) can come later on the same engine, e.g. a partner link that opens a
ready-made quest.

### D16 — Stack: SvelteKit front end (PWA) + Supabase + a Python worker (30 Dec 2026)

**What these are, in one line each:**
- **SvelteKit** — a toolkit for building web apps from small components (a task card, the map, the
  planner) instead of one big HTML file. The app stays a website, but installable on the phone like an
  app (a "PWA").
- **Supabase** — a ready-made backend: user accounts, file storage for photos, and a real Postgres
  database you talk to in SQL. You don't run a server yourself.
- **Python worker** — the existing book builder (`src/build_book.py`) running on a small server: it picks
  up "build this book" jobs, makes the PDF and puts it back into storage.

**Front end: options compared**

| | SvelteKit ✅ | React (Next.js) | Plain HTML/JS (today) |
|---|---|---|---|
| Learning curve | Gentle: components look like HTML + CSS + a little JS | Steeper: hooks, state, server components | None |
| Code size | Small | More boilerplate | Grows into one huge file (1,600 lines already) |
| Polished UI | Good; fewer ready-made UI kits | Best: huge choice of UI kits | Hard: everything by hand |
| Community / tutorials / hiring | Smaller | Biggest | — |
| Phone app (PWA) | Good | Good | Possible, manual |
| Later in the App Store | Possible (Capacitor wrapper) | Possible (Capacitor, or React Native rewrite) | Possible (Capacitor) |

Why SvelteKit: the smallest step up from what exists, easy to read and learn, very fast on phones.
The trade-off we accept: a smaller ecosystem than React, and Svelte 5 changed its syntax, so some
older tutorials are outdated.

**Backend: options compared**

| | Supabase ✅ | Firebase (Google) | Own Python server |
|---|---|---|---|
| Database | Postgres (real SQL) + PostGIS for geo queries | NoSQL documents (Firestore) | Whatever we set up |
| Accounts, photo storage | Built in | Built in | Build and secure ourselves |
| Fits the SQL / geodata learning goal | Very well (PostGIS = spatial SQL) | Poorly | Well, but lots of plumbing |
| Lock-in | Low: open source, can self-host, plain Postgres | High | None |
| Free tier limits | Small storage (≈1 GB); free projects pause after a week unused | Generous reads; photo storage now needs the pay-as-you-go plan | Hosting costs from day one |
| Effort to a working app | Low | Low | High |

Why Supabase: SQL and PostGIS match the learning goal, it's quick to get running, and the data stays in
standard Postgres, so we could move away later. The trade-offs we accept: security rules ("row-level
security") must be written carefully, photo storage outgrows the free tier (Pro is about 25 USD/month,
within the D17 budget), and the Python worker needs its own small host.

**What it would cost to change our minds:** the quest logic (`quest-maker.js`) and the book builder are
independent of both choices; switching front end later means redoing screens, switching backend means
moving data out of Postgres. Neither is a dead end.

### D17 — Budget up to 50 USD/month while building; AI curation behind guardrails (30 Dec 2026)

Curation is paid per city, never per user. A city without a catalogue gets the free OSM quest at once and
joins a queue; the queue runs once a day; at first the owner approves each city with one click.

Hard caps at three levels: the Anthropic account's monthly spend limit (enforced by the API), a daily limit
on new cities in the app, and a per-user limit (e.g. 2 new cities a month). If the budget runs out, quests
fall back to OSM, which is free.

Rough estimate 1–3 USD per city (search ≈ 10 USD per 1,000 searches + tokens); a cheaper model can do the
structuring step and batch mode halves the price. First task: one measured curation run with a 5 USD cap
to replace the estimate with a real number.

### D18 — Print partner behind an adapter; Prodigi first (30 Dec 2026)

Prodigi bought Peecho (closed late 2023, announced April 2024) and keeps the Peecho brand running.
Prodigi's REST API (v5) has quotes, a sandbox (test orders) and hardcover books. Alternatives: Peecho's own
Print API, Gelato, Lulu, Cloudprinter.

The app talks to one small "printer" module, so the partner can change without touching the rest.
Before phase 3: check Prodigi's A4 hardcover spec and price against our Peecho book (509 Kč / 32 pages),
and ask Peecho whether its API stays.

### D19 — The new app lives in `app/` in this repo (31 Dec 2026)

The SvelteKit app goes in an `app/` folder of this repository, not a new repo. Why: it shares the quest
logic (`quest-maker.js`), `quest_templates.json` and the catalogues with the Python tools without copying,
and one history keeps the project easy to pick up again. The old field app (`index.html`) keeps working
until the new one replaces it.

---

## Open decisions (to make when we get there)

- **Payment:** (Phase 3) My preference (31 Dec 2026): **no payment system of our own.** Note: with a print
  API (Prodigi, Peecho Print API) the partner bills *our* account per order, so someone must collect from
  the family first. Options in order of preference:
  1. The partner's own consumer checkout, with our PDF prefilled (Peecho has offered a publisher checkout:
     ask whether it still exists after the Prodigi takeover) -> family pays the printer directly.
  2. Hand-off: the app makes the PDF and sends the family to Peecho's own order page (as I did for Póvoa).
     Nothing to build, less smooth, no margin.
  3. Only later, if we want our own price or margin: a hosted payment page (Stripe Checkout / Payment
     Links). Not our own payment system, but we become the seller (VAT, refunds, support).
- **Price per book** and whether we add a margin. (Phase 3)
- **Photos and privacy (GDPR):** how long uploaded photos are kept (e.g. deleted 30 days after printing),
  EU-only storage, a short privacy note. (Phase 2)
- **Photo upload from iPhones:** check whether Safari's photo picker strips the location from photos;
  the book can fall back to the quest's places for pins (D8 links photos to tasks anyway). (Phase 2)
- **Where the Python worker runs** (e.g. Railway, Fly.io, Render, Google Cloud Run). (Phase 2)
- **App name, look and layout.** (Phase 0 mockup, decide next session.) Mockup:
  https://claude.ai/artifact/PA54Ed2TvrhM9AToaJQDiZ. Leaning (31 Dec 2026), to test on the phone first:
  - Name: "Pocket Adventures" as the working name.
  - Look: version E, "sunny pop on a clean map": coral buttons, butter-yellow highlights, dark indigo
    text, rounded heading font (Fredoka), dark outlines with offset shadows; finished tasks lime green.
    All colours and fonts in one theme file, so the look stays cheap to change later.
  - Layout: map-first quest screen (map fills the screen, tasks in a pull-up sheet, "Next up" = nearest
    open task). Why: it should feel like opening a maps app and playing a scavenger hunt. The adventure
    trail and day-by-day planning were left out: assigning tasks to days is too much for parents with
    small kids; doing any task whenever you are near it is the point.
  - Smaller choices already agreed: weather = one banner only when rain is coming ("swap to indoor
    tasks?"); 👍 / 👎 per task (feeds the catalogue); a note per task becomes the photo caption in the
    book; "our book so far" = live preview of the book; book editing starts as a list, flip-through
    pages later; addresses are not remembered for now.
  - Still open: tab bar (Map · Adventures · Book) or one main screen.
- **Hotels / tourism boards (B):** when, and in what form. (After the friends beta)
