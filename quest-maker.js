// Quest maker in the browser: the same logic as src/explore_places.py + src/make_quest.py,
// so the phone can make a quest for any place without the laptop.
//
//   place name or position -> Nominatim (OpenStreetMap search) -> centre
//   centre + radii         -> Overpass (OpenStreetMap data)    -> places by type
//   places + templates     -> score every (place, task) pair   -> greedy, spread-out pick
//
// Used by index.html (window.QuestMaker) and by node for testing (module.exports).
(function () {
  const NOMINATIM_URL = 'https://nominatim.openstreetmap.org/search';
  const OVERPASS_URL = 'https://overpass-api.de/api/interpreter';

  // Our own data files: always ask the server whether they changed (it answers '304 not modified' if not),
  // so a new catalogue shows up without clearing the browser's cache.
  const FRESH = { cache: 'no-cache' };

  const DEFAULT_AGE = 3;  // T & E, winter 2026/27 (D13: our family first)
  const MIN_SPACING_M = { nearby: 120, day_trip: 3000 };  // no two picks closer (also merges pieces of one place)
  const W_APPEAL = 2.0, W_SPECIAL = 3.0, W_NAMED = 1.0, W_NOTABLE = { nearby: 0.5, day_trip: 3.0 };
  const DISTANCE_PENALTY_PER_KM = { nearby: 1.0, day_trip: 0.02 };  // walks short, drives can be long

  function seasonOf(day) {
    const m = day.getMonth() + 1;
    if (m === 12 || m <= 2) return 'winter';
    if (m <= 5) return 'spring';
    if (m <= 8) return 'summer';
    return 'autumn';
  }

  // ── Trip dates: { from: '2027-03-03', to: '2027-03-09' } ──
  function dayOf(iso) { return new Date(iso + 'T12:00'); }
  function tripDays(dates) {   // every day of the trip, as ISO dates
    const days = [];
    for (let d = dayOf(dates.from); d <= dayOf(dates.to) && days.length < 60; d.setDate(d.getDate() + 1))
      days.push(d.toISOString().slice(0, 10));
    return days;
  }
  function validDates(dates) {
    return Boolean(dates && dates.from && dates.to && dates.from <= dates.to);
  }
  function tripMonths(dates) { return [...new Set(tripDays(dates).map(d => +d.slice(5, 7)))]; }
  function seasonOfTrip(dates) {   // the season of the trip's middle day
    const days = tripDays(dates);
    return seasonOf(dayOf(days[Math.floor((days.length - 1) / 2)]));
  }
  function stayOfTrip(dates) {
    const n = tripDays(dates).length;
    return n <= 1 ? 'day' : n <= 3 ? 'weekend' : n <= 9 ? 'week' : 'long';
  }

  function plain(text) {  // lowercase without accents, so 'Lesna' matches 'Lešná'
    return (text || '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  }

  function slug(text) {
    return plain(text).replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
  }

  // Great-circle distance in metres: degrees aren't metres, so no Pythagoras on lat/lng.
  function haversineM(lat1, lng1, lat2, lng2) {
    const r = 6371000, rad = Math.PI / 180;
    const dp = (lat2 - lat1) * rad, dl = (lng2 - lng1) * rad;
    const a = Math.sin(dp / 2) ** 2 + Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin(dl / 2) ** 2;
    return 2 * r * Math.asin(Math.sqrt(a));
  }

  async function geocode(name) {
    const url = `${NOMINATIM_URL}?format=json&limit=1&q=${encodeURIComponent(name)}`;
    const response = await fetch(url);
    if (!response.ok) throw new Error(`place search failed (${response.status})`);
    const results = await response.json();
    if (!results.length) throw new Error(`OpenStreetMap doesn't know a place called "${name}"`);
    return { lat: +results[0].lat, lng: +results[0].lon, display: results[0].display_name };
  }

  // Position -> a town name for the quest's title (Nominatim reverse search).
  async function placeName(lat, lng) {
    const response = await fetch(`https://nominatim.openstreetmap.org/reverse?format=json&zoom=14&lat=${lat}&lon=${lng}`);
    if (!response.ok) return 'Near me';
    const a = (await response.json()).address || {};
    return a.city || a.town || a.village || a.suburb || a.municipality || 'Near me';
  }

  function overpassFilter(tags) {  // {"water": "pond"} -> ["water"="pond"]; '*' = any value
    return Object.entries(tags).map(([k, v]) => (v === '*' ? `["${k}"]` : `["${k}"="${v}"]`)).join('');
  }

  // One query for every place type, each at its tier's radius. Day trips only look at named
  // places: unnamed farm ponds and hills are most of the matches and no one drives to them.
  function buildQuery(placeTypes, radii, lat, lng) {
    const lines = [];
    for (const pt of Object.values(placeTypes)) {
      const named = pt.tier === 'day_trip' ? '["name"]' : '';
      for (const f of pt.osm) lines.push(`  nwr${overpassFilter(f)}${named}(around:${radii[pt.tier]},${lat},${lng});`);
    }
    return `[out:json][timeout:120];\n(\n${lines.join('\n')}\n);\nout center tags;`;
  }

  function placeTypesOf(tags, placeTypes) {
    const matches = f => Object.entries(f).every(([k, v]) => k in tags && (v === '*' || tags[k] === v));
    return Object.keys(placeTypes).filter(name => placeTypes[name].osm.some(matches));
  }

  function tasksFor(place, templates) {  // templates this place could become
    return templates.filter(t =>
      t.places.some(p => place.types.includes(p)) &&
      !(t.text.includes('{name}') && !place.name) &&
      !(t.name_contains && !place.name.toLowerCase().includes(t.name_contains.toLowerCase())));
  }

  async function explore(centre, radii, placeTypes, templates) {
    const response = await fetch(OVERPASS_URL, {
      method: 'POST',
      body: new URLSearchParams({ data: buildQuery(placeTypes, radii, centre.lat, centre.lng) })
    });
    if (!response.ok) throw new Error(`OpenStreetMap is busy (${response.status}), try again in a minute`);
    const data = await response.json();
    const places = [], seen = new Set();
    for (const el of data.elements) {
      const key = `${el.type}/${el.id}`;
      if (seen.has(key)) continue;
      seen.add(key);
      const tags = el.tags || {};
      const lat = el.lat != null ? el.lat : el.center.lat;
      const lng = el.lon != null ? el.lon : el.center.lon;
      const distance = Math.round(haversineM(centre.lat, centre.lng, lat, lng));
      // 'around' also matches lines and areas that only partly reach in: keep the types whose
      // tier radius reaches the place's centre.
      const types = placeTypesOf(tags, placeTypes).filter(t => distance <= radii[placeTypes[t].tier]);
      if (!types.length) continue;
      const place = { osm: key, types, name: tags.name || '', lat, lng, distance_m: distance,
                      notable: 'wikidata' in tags || 'wikipedia' in tags };
      place.task_ids = tasksFor(place, templates).map(t => t.id);
      places.push(place);
    }
    return places;
  }

  // ── No car: day trips must be reachable by train or bus ──
  // A place counts as reachable within 1.5 km of a railway station or halt, or 600 m of a bus or tram stop.
  // Only a rough guess: it doesn't know how often anything runs.
  const RAIL_REACH_M = 1500, BUS_REACH_M = 600;
  async function transitStops(centre, radius) {
    const a = `(around:${radius},${centre.lat},${centre.lng})`;
    const query = `[out:json][timeout:90];(node["railway"~"^(station|halt)$"]${a};node["highway"="bus_stop"]${a};`
      + `node["railway"="tram_stop"]${a};node["amenity"="bus_station"]${a};);out;`;
    const response = await fetch(OVERPASS_URL, { method: 'POST', body: new URLSearchParams({ data: query }) });
    if (!response.ok) throw new Error(`OpenStreetMap is busy (${response.status}), try again in a minute`);
    return (await response.json()).elements.map(el => ({
      lat: el.lat, lng: el.lon, rail: /^(station|halt)$/.test((el.tags || {}).railway || '')
    }));
  }
  function reachable(place, stops) {
    return stops.some(st => haversineM(place.lat, place.lng, st.lat, st.lng) <= (st.rail ? RAIL_REACH_M : BUS_REACH_M));
  }

  // ── Places we've been to, and 👍 / 👎 (kept on the phone, see index.html) ──
  // history: [{ osm, name, lat, lng, been, vote: 'up' | 'down' }]
  const W_LIKED = 2.0;
  function samePlace(place, h) {
    return (h.osm && (place.osm === h.osm || place.sameAs === h.osm))
      || (place.name && h.name && plain(place.name) === plain(h.name)
          && haversineM(place.lat, place.lng, h.lat, h.lng) < 300);
  }

  // ── The family: kids' ages and what they love ──
  // A task must suit ALL the kids (old enough for the youngest, still fun for the oldest). Interests
  // don't exclude anything, they give matching places a boost so a vehicle fan gets more trains.
  const INTERESTS = ['animals', 'vehicles', 'water', 'climbing', 'nature', 'art', 'science', 'treats'];
  const INTEREST_ALIASES = { sport: 'climbing', music: 'art' };   // catalogue words -> the app's chips
  const W_INTEREST = 3.0, MAX_INTEREST_MATCHES = 2;
  // Length of stay -> number of tasks (Póvoa: 8 tasks over two weeks felt right).
  const STAY = {
    day:     { label: 'One day',   nearby: 3, dayTrips: 1 },
    weekend: { label: 'Weekend',   nearby: 4, dayTrips: 2 },
    week:    { label: 'A week',    nearby: 5, dayTrips: 3 },
    long:    { label: '2-3 weeks', nearby: 7, dayTrips: 5 }
  };

  // The family and the trip, from options or a stored quest (older quests only have `age`).
  // extras (not stored in the quest): history (places we've been, 👍 / 👎), stops (for no-car trips).
  function familyOf(props, extras = {}) {
    const ages = (props.ages && props.ages.length ? props.ages : [props.age || DEFAULT_AGE]).map(Number);
    return { ages: [Math.min(...ages), Math.max(...ages)], interests: props.interests || [],
             months: validDates(props.dates) ? tripMonths(props.dates) : null,
             newOnly: Boolean(props.new_only), history: extras.history || [],
             stops: props.transport === 'public' ? extras.stops || null : null };
  }

  function normInterests(list) { return [...new Set((list || []).map(i => INTEREST_ALIASES[i] || i))]; }

  function interestBonus(placeInterests, family) {
    const mine = new Set(normInterests(placeInterests));
    const matches = family.interests.filter(i => mine.has(i)).length;
    return W_INTEREST * Math.min(matches, MAX_INTEREST_MATCHES);
  }

  function fits(t, season, family, rainy) {
    return (t.seasons.includes('any') || t.seasons.includes(season))
      && t.ages[0] <= family.ages[0] && family.ages[1] <= t.ages[1]
      && (!rainy || t.rain_ok === true);  // rainy-day quests: only tasks that work indoors or under a roof
  }

  function candidates(places, placeTypes, templates, season, family, rainy) {
    const byId = Object.fromEntries(templates.map(t => [t.id, t]));
    const found = [];
    for (const place of places) {
      for (const typeName of place.types) {
        const pt = placeTypes[typeName], tier = pt.tier;
        const options = place.task_ids.map(id => byId[id])
          .filter(t => t.places.includes(typeName) && fits(t, season, family, rainy));
        if (!options.length) continue;
        const special = options.filter(t => t.name_contains);  // written for this very place
        const template = special.length ? special[0] : options[0];
        const score = W_APPEAL * (pt.appeal || 1) + W_SPECIAL * (special.length > 0) + W_NAMED * Boolean(place.name)
          + W_NOTABLE[tier] * place.notable - DISTANCE_PENALTY_PER_KM[tier] * place.distance_m / 1000
          + interestBonus(pt.interests, family);
        found.push({ place, type: typeName, tier, template, score, interests: normInterests(pt.interests) });
      }
    }
    return found.sort((a, b) => b.score - a.score);
  }

  // Minimum distance between a new pick in `tier` and an earlier pick `other`. Day trips normally keep
  // 3 km from everything, which keeps city-centre palaces out of the day trips. On a rainy day the
  // nearest roof is what you want, so day trips then only keep 3 km from other day trips.
  // Curated places are known to be distinct (not pieces of one OSM object), so on walks they only need
  // to keep off the very same spot: the turtle 100 m from the playroom on the main square is fine.
  function spacing(tier, otherTier, rainy, curatedPair) {
    if (curatedPair && tier === 'nearby' && otherTier === 'nearby') return 60;
    return rainy && otherTier !== tier ? MIN_SPACING_M.nearby : MIN_SPACING_M[tier];
  }

  // ── Curated catalogues (catalogues/<city>.json, see src/curate_places.py) ──
  // A catalogue lists kid-scored places researched from parent blogs, tourism pages etc. Its places
  // become candidates next to the OSM ones and are scored so a good curated place beats a generic one.
  const CATALOGUE_RANGE_M = 25000;     // use a catalogue whose centre is this close to the quest's centre
  const MIN_KID_SCORE = 0.3;           // below this a place is mostly for adults
  const W_CURATED_BASE = 4.0, W_KID_SCORE = 10.0;   // kid 0.95 -> 13.5, beating the best OSM pick (~10-13)
  // Catalogue categories that mean the same as an OSM place type share it, so a quest still gets
  // one playground, one zoo ... whichever source it came from.
  const CATEGORY_TYPES = {
    'playground': 'playground', 'zoo': 'zoo', 'pool': 'swimming_pool', 'indoor playroom': 'indoor_play',
    'museum': 'museum', 'castle': 'castle', 'cave': 'cave',
    'ice cream': 'ice_cream', 'park': 'park', 'fountain': 'fountain', 'statue': 'statue', 'bakery': 'bakery',
    'lookout tower': 'lookout_tower', 'observatory': 'observatory'
  };

  async function loadCatalogue(centre, base = './catalogues/') {
    try {
      const index = await (await fetch(base + 'index.json', FRESH)).json();
      const near = index.catalogues
        .map(c => ({ ...c, d: haversineM(centre.lat, centre.lng, c.lat, c.lng) }))
        .filter(c => c.d <= CATALOGUE_RANGE_M)
        .sort((a, b) => a.d - b.d)[0];
      if (!near) return null;
      const data = await (await fetch(base + near.file, FRESH)).json();
      return { file: near.file, city: data.city, places: data.places.filter(pl => pl.lat != null) };
    } catch (e) {
      return null;   // no catalogue (or offline): OSM alone still makes a quest
    }
  }

  function curatedCandidates(catalogue, centre, radii, season, family, rainy) {
    if (!catalogue) return [];
    const found = [];
    for (const cp of catalogue.places) {
      if (cp.kid_score < MIN_KID_SCORE || !cp.tasks || !cp.tasks.length) continue;
      if (!(cp.age_min <= family.ages[0] && family.ages[1] <= cp.age_max) || !cp.seasons.includes(season)
          || (rainy && !cp.rain_ok)) continue;
      // Open months (e.g. the traffic playground, April to October): open during at least one trip month.
      if (family.months && cp.months && cp.months.length && !family.months.some(m => cp.months.includes(m))) continue;
      const distance = Math.round(haversineM(centre.lat, centre.lng, cp.lat, cp.lng));
      const tier = distance <= radii.nearby ? 'nearby' : distance <= radii.day_trip ? 'day_trip' : null;
      if (!tier) continue;
      const category = plain(cp.category);
      // A place with several tasks offers the one that fits what the kids love (zoo: goats or the train).
      const task = cp.tasks.find(t => t.interest && family.interests.includes(INTEREST_ALIASES[t.interest] || t.interest))
        || cp.tasks[0];
      found.push({
        curated: true, entry: cp, tier, interests: normInterests(cp.interests),
        type: CATEGORY_TYPES[category] || `cat:${category}`,
        kind: cp.category.charAt(0).toUpperCase() + cp.category.slice(1),
        place: { osm: `cat:${slug(cp.name)}`, name: cp.name, lat: cp.lat, lng: cp.lng, distance_m: distance,
                 notable: false, sameAs: (cp.located_by || '').startsWith('osm:') ? cp.located_by.slice(4) : null },
        template: { id: `cat-${slug(cp.name)}-${cp.tasks.indexOf(task)}`, text: task.text, emoji: task.emoji, type: task.type, places: [] },
        score: W_CURATED_BASE + W_KID_SCORE * cp.kid_score - DISTANCE_PENALTY_PER_KM[tier] * distance / 1000
          + interestBonus(cp.interests, family)
      });
    }
    return found;
  }

  // OSM candidates + curated ones, best first. An OSM place that a catalogue entry describes (same OSM
  // object, or the same name within 300 m) is dropped: the curated version knows it better.
  function allCandidates(places, templatesData, catalogue, centre, radii, season, family, rainy) {
    const curated = curatedCandidates(catalogue, centre, radii, season, family, rainy);
    const osm = candidates(places, templatesData.place_types, templatesData.templates, season, family, rainy)
      .filter(c => !curated.some(k => k.place.sameAs === c.place.osm ||
        (c.place.name && plain(c.place.name) === plain(k.entry.map_name || k.entry.name) &&
         haversineM(c.place.lat, c.place.lng, k.place.lat, k.place.lng) < 300)));
    return applyPlan(curated.concat(osm), family).sort((a, b) => b.score - a.score);
  }

  // 👎 places never come back; places we've been to stay out if the parents want new places only,
  // otherwise 👍 ones get a boost. No car: day trips need a train or bus stop nearby.
  function applyPlan(cands, family) {
    return cands.filter(c => {
      const seen = family.history.filter(h => samePlace(c.place, h));
      if (seen.some(h => h.vote === 'down')) return false;
      if (family.newOnly && seen.some(h => h.been)) return false;
      if (seen.some(h => h.vote === 'up')) c.score += W_LIKED;
      if (family.stops && c.tier === 'day_trip' && !reachable(c.place, family.stops)) return false;
      return true;
    });
  }

  function pick(cands, tier, count, chosen, rainy) {  // best first, one per place type, spread out
    const usedTypes = new Set(chosen.map(c => c.type));
    const usedTemplates = new Set(chosen.map(c => c.template.id));
    const usedEmoji = new Set(chosen.map(c => c.template.emoji));   // no two "feed the goats" in one quest
    const picked = [];
    for (const c of cands) {
      if (picked.length === count) break;
      if (c.tier !== tier || usedTypes.has(c.type) || usedTemplates.has(c.template.id) || usedEmoji.has(c.template.emoji)) continue;
      const p = c.place;
      if ([...chosen, ...picked].some(o => haversineM(p.lat, p.lng, o.place.lat, o.place.lng)
        < spacing(tier, o.tier, rainy, Boolean(c.curated || o.curated)))) continue;
      picked.push(c);
      usedTypes.add(c.type);
      usedTemplates.add(c.template.id);
      usedEmoji.add(c.template.emoji);
    }
    return picked;
  }

  function toFeature(c) {
    const p = c.place, t = c.template;
    return {
      type: 'Feature',
      id: `${t.id}-${slug(p.name) || p.osm.replace('/', '-')}`,
      geometry: { type: 'Point', coordinates: [+p.lng.toFixed(6), +p.lat.toFixed(6)] },
      properties: Object.assign(
        { title: t.text.replace('{name}', p.name), type: t.type, emoji: t.emoji, tier: c.tier,
          place_name: p.name, distance_km: Math.round(p.distance_m / 100) / 10, osm: p.osm },
        c.curated ? { source: 'curated', why: c.entry.why_kids, kid_score: c.entry.kid_score, address: c.entry.town } : {})
    };
  }

  // ── Weather (Open-Meteo: free, no key) ──
  // WMO weather codes: 0 clear, 1-3 cloudy, 45/48 fog, 51-67 drizzle/rain, 71-77 snow, 80-82 showers,
  // 85/86 snow showers, 95-99 thunderstorm.
  async function forecast(lat, lng, days = 7) {   // Open-Meteo forecasts up to 16 days ahead
    const url = `https://api.open-meteo.com/v1/forecast?latitude=${lat}&longitude=${lng}&timezone=auto&forecast_days=${days}`
      + '&daily=weather_code,precipitation_probability_max,temperature_2m_max';
    const response = await fetch(url);
    if (!response.ok) throw new Error(`weather forecast failed (${response.status})`);
    const d = (await response.json()).daily;
    return d.time.map((date, i) => {
      const code = d.weather_code[i], chance = d.precipitation_probability_max[i];
      const snow = (code >= 71 && code <= 77) || code === 85 || code === 86;
      const rain = (code >= 51 && code <= 67) || (code >= 80 && code <= 82) || code >= 95;
      return { date, code, chance, tMax: Math.round(d.temperature_2m_max[i]),
               emoji: weatherEmoji(code), rainy: rain || (!snow && chance >= 70) };  // snow is fun, not "rainy"
    });
  }

  function weatherEmoji(code) {
    if (code === 0) return '☀️';
    if (code <= 2) return '🌤️';
    if (code === 3) return '☁️';
    if (code === 45 || code === 48) return '🌫️';
    if ((code >= 71 && code <= 77) || code === 85 || code === 86) return '❄️';
    if (code >= 95) return '⛈️';
    if (code >= 51) return '🌧️';
    return '⛅';
  }

  // Alternatives for one task of an existing quest, in two groups:
  //   same:  the next best places of the same kind (another bakery)
  //   other: the best named place of each kind the rest of the quest doesn't use yet
  // Always the same tier, never a place already in the quest, spaced out from the other tasks.
  // extras: { history, stops } as in familyOf
  function alternatives(templatesData, quest, featureId, places, catalogue, extras = {}, maxSame = 3, maxOther = 4) {
    const { place_types: placeTypes } = templatesData;
    const props = quest.properties;
    const cands = allCandidates(places, templatesData, catalogue, props.centre, questRadii(templatesData, quest),
                                props.season || seasonOf(new Date()), familyOf(props, extras), props.rainy);
    const current = quest.features.find(f => f.id === featureId);
    const tier = current.properties.tier;
    const others = quest.features.filter(f => f.id !== featureId && f.geometry);
    // Which kind of place and which template each task is: find the candidate it was made from.
    const madeFrom = f => cands.find(c => (c.place.osm === f.properties.osm && toFeature(c).id === f.id)
      // curated tasks from the Python curator have their own ids: match those by place name
      || (c.curated && f.properties.source === 'curated' && c.place.name === f.properties.place_name));
    const currentCand = madeFrom(current);
    const otherCands = others.map(madeFrom).filter(Boolean);
    const usedTypes = new Set(otherCands.map(c => c.type));
    const usedTemplates = new Set(otherCands.map(c => c.template.id));
    const usedPlaces = new Set(quest.features.map(f => f.properties.osm));
    const tooClose = c => others.some(f =>
      haversineM(c.place.lat, c.place.lng, f.geometry.coordinates[1], f.geometry.coordinates[0])
        < spacing(tier, f.properties.tier, props.rainy, Boolean(c.curated || f.properties.source === 'curated')));
    const ok = c => c.tier === tier && !usedPlaces.has(c.place.osm) && !usedTemplates.has(c.template.id) && !tooClose(c);
    const kindOf = c => c.curated ? c.kind : placeTypes[c.type].label;
    const option = c => ({ feature: toFeature(c), kind: kindOf(c) });

    const same = [], other = [], seenPlaces = new Set(), seenTypes = new Set();
    for (const c of cands) {
      if (!ok(c) || seenPlaces.has(c.place.osm)) continue;
      if (currentCand && c.type === currentCand.type) {
        if (same.length < maxSame) { same.push(option(c)); seenPlaces.add(c.place.osm); }
      } else if (c.place.name && !usedTypes.has(c.type) && !seenTypes.has(c.type) && other.length < maxOther) {
        other.push(option(c)); seenTypes.add(c.type); seenPlaces.add(c.place.osm);
      }
    }
    return { same, other, kind: currentCand ? kindOf(currentCand) : null };
  }

  // Radii of a quest: stored by the app; Python-made quests used the template file's tiers.
  function questRadii(templatesData, quest) {
    return quest.properties.radii_m ||
      Object.fromEntries(Object.entries(templatesData.tiers).map(([name, t]) => [name, t.radius_m]));
  }

  // The whole pipeline. options: { label, centre: {lat, lng} (or omit and give label to search),
  // nearbyKm, dayTripKm, stay ('day' | 'weekend' | 'week' | 'long'), nearby, dayTrips (override the stay),
  // ages ([3] or [3, 6]), interests (['vehicles', ...]), dates ({from, to}, optional), season (else from the
  // dates, else today), transport ('car' | 'public' | 'walk'), new_only, history, rainy, catalogueLoader,
  // onProgress(text) }
  async function makeQuest(templatesData, options) {
    const say = options.onProgress || (() => {});
    const { place_types: placeTypes, templates } = templatesData;
    const dates = validDates(options.dates) ? { from: options.dates.from, to: options.dates.to } : null;
    const season = options.season || (dates ? seasonOfTrip(dates) : seasonOf(new Date()));
    const transport = ['car', 'public', 'walk'].includes(options.transport) ? options.transport : 'car';
    const stay = STAY[options.stay] ? options.stay : dates ? stayOfTrip(dates) : 'week';
    let centre = options.centre;
    if (!centre) {
      say(`Looking up ${options.label} …`);
      centre = await geocode(options.label);
    }
    const radii = { nearby: Math.round(options.nearbyKm * 1000), day_trip: Math.round(options.dayTripKm * 1000) };
    say('Asking OpenStreetMap for places (this can take up to a minute) …');
    const places = await api.explore(centre, radii, placeTypes, templates);
    const catalogue = options.catalogueLoader ? await options.catalogueLoader(centre) : null;
    let stops = null;
    if (transport === 'public') {
      say('Looking for train and bus stops …');
      stops = await api.transitStops(centre, radii.day_trip);
    }
    const family = familyOf({ ...options, dates, transport }, { history: options.history, stops });
    say(`Found ${places.length} places${catalogue ? ` and ${catalogue.places.length} parent tips` : ''}, choosing the best …`);
    const rainy = Boolean(options.rainy);
    const cands = allCandidates(places, templatesData, catalogue, centre, radii, season, family, rainy);
    // Few walks work in the rain, so a rainy-day quest gets one more day trip.
    const limits = { nearby: options.nearby || STAY[stay].nearby,
                     day_trip: options.dayTrips || STAY[stay].dayTrips + (rainy ? 1 : 0) };
    if (transport === 'walk') {   // walks only: the day trips become more walks
      limits.nearby += limits.day_trip;
      limits.day_trip = 0;
    }
    let chosen = [];
    // Every interest the parents picked gets at least one task: its best match, walk or day trip.
    for (const interest of family.interests) {
      if (chosen.some(c => c.interests.includes(interest))) continue;
      const matching = cands.filter(c => c.interests.includes(interest));
      const options = ['nearby', 'day_trip']
        .filter(tier => chosen.filter(c => c.tier === tier).length < limits[tier])
        .flatMap(tier => pick(matching, tier, 1, chosen, rainy));
      options.sort((a, b) => b.score - a.score);  // the best match, walk or day trip
      if (options.length) chosen.push(options[0]);
    }
    // Then the best of everything fills the rest.
    for (const tier of ['nearby', 'day_trip']) {
      const room = limits[tier] - chosen.filter(c => c.tier === tier).length;
      if (room > 0) chosen = chosen.concat(pick(cands, tier, room, chosen, rainy));
    }
    const order = { nearby: 0, day_trip: 1 };
    chosen.sort((a, b) => order[a.tier] - order[b.tier] || b.score - a.score);
    if (!chosen.length) throw new Error('no places found there; try a bigger distance');
    const year = new Date().getFullYear();
    const when = dates ? dateRange(dates) : `${season} ${year}`;
    return {
      type: 'FeatureCollection',
      properties: { name: `${options.label} · ${when}${rainy ? ' ☔' : ''}`,
                    slug: `${slug(options.label)}-${dates ? dates.from : `${season}-${year}`}${rainy ? '-rainy' : ''}`,
                    centre: { label: options.label, lat: centre.lat, lng: centre.lng },
                    season, age: family.ages[0], ages: options.ages || [family.ages[0]], interests: family.interests,
                    stay, dates, transport, new_only: Boolean(options.new_only), rainy, radii_m: radii, made_in: 'app', made_at: new Date().toISOString(),
                    catalogue: catalogue ? catalogue.file : null },
      features: chosen.map(toFeature)
    };
  }

  function dateRange(dates) {   // '3-9 Mar 2027', '28 Feb-2 Mar 2027'
    const a = dayOf(dates.from), b = dayOf(dates.to);
    const dm = d => d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
    if (dates.from === dates.to) return `${dm(a)} ${a.getFullYear()}`;
    if (a.getMonth() === b.getMonth() && a.getFullYear() === b.getFullYear())
      return `${a.getDate()}-${dm(b)} ${b.getFullYear()}`;
    return `${dm(a)}-${dm(b)} ${b.getFullYear()}`;
  }

  const api = { INTERESTS, STAY, makeQuest, transitStops, tripDays, validDates, stayOfTrip, seasonOfTrip, dateRange, alternatives, questRadii, forecast, loadCatalogue, buildQuery, explore, candidates, pick, geocode, placeName, seasonOf, slug, plain, haversineM };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else window.QuestMaker = api;
})();
