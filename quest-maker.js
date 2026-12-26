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

  function fits(t, season, age, rainy) {
    return (t.seasons.includes('any') || t.seasons.includes(season)) && t.ages[0] <= age && age <= t.ages[1]
      && (!rainy || t.rain_ok === true);  // rainy-day quests: only tasks that work indoors or under a roof
  }

  function candidates(places, placeTypes, templates, season, age, rainy) {
    const byId = Object.fromEntries(templates.map(t => [t.id, t]));
    const found = [];
    for (const place of places) {
      for (const typeName of place.types) {
        const pt = placeTypes[typeName], tier = pt.tier;
        const options = place.task_ids.map(id => byId[id])
          .filter(t => t.places.includes(typeName) && fits(t, season, age, rainy));
        if (!options.length) continue;
        const special = options.filter(t => t.name_contains);  // written for this very place
        const template = special.length ? special[0] : options[0];
        const score = W_APPEAL * (pt.appeal || 1) + W_SPECIAL * (special.length > 0) + W_NAMED * Boolean(place.name)
          + W_NOTABLE[tier] * place.notable - DISTANCE_PENALTY_PER_KM[tier] * place.distance_m / 1000;
        found.push({ place, type: typeName, tier, template, score });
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
      const index = await (await fetch(base + 'index.json')).json();
      const near = index.catalogues
        .map(c => ({ ...c, d: haversineM(centre.lat, centre.lng, c.lat, c.lng) }))
        .filter(c => c.d <= CATALOGUE_RANGE_M)
        .sort((a, b) => a.d - b.d)[0];
      if (!near) return null;
      const data = await (await fetch(base + near.file)).json();
      return { file: near.file, city: data.city, places: data.places.filter(pl => pl.lat != null) };
    } catch (e) {
      return null;   // no catalogue (or offline): OSM alone still makes a quest
    }
  }

  function curatedCandidates(catalogue, centre, radii, season, age, rainy) {
    if (!catalogue) return [];
    const found = [];
    for (const cp of catalogue.places) {
      if (cp.kid_score < MIN_KID_SCORE || !cp.tasks || !cp.tasks.length) continue;
      if (!(cp.age_min <= age && age <= cp.age_max) || !cp.seasons.includes(season) || (rainy && !cp.rain_ok)) continue;
      const distance = Math.round(haversineM(centre.lat, centre.lng, cp.lat, cp.lng));
      const tier = distance <= radii.nearby ? 'nearby' : distance <= radii.day_trip ? 'day_trip' : null;
      if (!tier) continue;
      const category = plain(cp.category);
      const task = cp.tasks[0];
      found.push({
        curated: true, entry: cp, tier,
        type: CATEGORY_TYPES[category] || `cat:${category}`,
        kind: cp.category.charAt(0).toUpperCase() + cp.category.slice(1),
        place: { osm: `cat:${slug(cp.name)}`, name: cp.name, lat: cp.lat, lng: cp.lng, distance_m: distance,
                 notable: false, sameAs: (cp.located_by || '').startsWith('osm:') ? cp.located_by.slice(4) : null },
        template: { id: `cat-${slug(cp.name)}`, text: task.text, emoji: task.emoji, type: task.type, places: [] },
        score: W_CURATED_BASE + W_KID_SCORE * cp.kid_score - DISTANCE_PENALTY_PER_KM[tier] * distance / 1000
      });
    }
    return found;
  }

  // OSM candidates + curated ones, best first. An OSM place that a catalogue entry describes (same OSM
  // object, or the same name within 300 m) is dropped: the curated version knows it better.
  function allCandidates(places, templatesData, catalogue, centre, radii, season, age, rainy) {
    const curated = curatedCandidates(catalogue, centre, radii, season, age, rainy);
    const osm = candidates(places, templatesData.place_types, templatesData.templates, season, age, rainy)
      .filter(c => !curated.some(k => k.place.sameAs === c.place.osm ||
        (c.place.name && plain(c.place.name) === plain(k.entry.map_name || k.entry.name) &&
         haversineM(c.place.lat, c.place.lng, k.place.lat, k.place.lng) < 300)));
    return curated.concat(osm).sort((a, b) => b.score - a.score);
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
        c.curated ? { source: 'curated', why: c.entry.why_kids, kid_score: c.entry.kid_score } : {})
    };
  }

  // ── Weather (Open-Meteo: free, no key) ──
  // WMO weather codes: 0 clear, 1-3 cloudy, 45/48 fog, 51-67 drizzle/rain, 71-77 snow, 80-82 showers,
  // 85/86 snow showers, 95-99 thunderstorm.
  async function forecast(lat, lng) {
    const url = `https://api.open-meteo.com/v1/forecast?latitude=${lat}&longitude=${lng}&timezone=auto&forecast_days=7`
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
  function alternatives(templatesData, quest, featureId, places, catalogue, maxSame = 3, maxOther = 4) {
    const { place_types: placeTypes } = templatesData;
    const props = quest.properties;
    const cands = allCandidates(places, templatesData, catalogue, props.centre, questRadii(templatesData, quest),
                                props.season || seasonOf(new Date()), props.age || DEFAULT_AGE, props.rainy);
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
  // nearbyKm, dayTripKm, nearby, dayTrips, age, season, onProgress(text) }
  async function makeQuest(templatesData, options) {
    const say = options.onProgress || (() => {});
    const { place_types: placeTypes, templates } = templatesData;
    const season = options.season || seasonOf(new Date());
    const age = options.age || DEFAULT_AGE;
    let centre = options.centre;
    if (!centre) {
      say(`Looking up ${options.label} …`);
      centre = await geocode(options.label);
    }
    const radii = { nearby: Math.round(options.nearbyKm * 1000), day_trip: Math.round(options.dayTripKm * 1000) };
    say('Asking OpenStreetMap for places (this can take up to a minute) …');
    const places = await explore(centre, radii, placeTypes, templates);
    const catalogue = options.catalogueLoader ? await options.catalogueLoader(centre) : null;
    say(`Found ${places.length} places${catalogue ? ` and ${catalogue.places.length} parent tips` : ''}, choosing the best …`);
    const rainy = Boolean(options.rainy);
    const cands = allCandidates(places, templatesData, catalogue, centre, radii, season, age, rainy);
    let chosen = pick(cands, 'nearby', options.nearby || 5, [], rainy);
    // Few walks work in the rain, so a rainy-day quest gets one more day trip.
    chosen = chosen.concat(pick(cands, 'day_trip', options.dayTrips || (rainy ? 4 : 3), chosen, rainy));
    if (!chosen.length) throw new Error('no places found there; try a bigger distance');
    const year = new Date().getFullYear();
    return {
      type: 'FeatureCollection',
      properties: { name: `${options.label} · ${season} ${year}${rainy ? ' ☔' : ''}`,
                    slug: `${slug(options.label)}-${season}-${year}${rainy ? '-rainy' : ''}`,
                    centre: { label: options.label, lat: centre.lat, lng: centre.lng },
                    season, age, rainy, radii_m: radii, made_in: 'app', made_at: new Date().toISOString(),
                    catalogue: catalogue ? catalogue.file : null },
      features: chosen.map(toFeature)
    };
  }

  const api = { makeQuest, alternatives, questRadii, forecast, loadCatalogue, buildQuery, explore, candidates, pick, geocode, placeName, seasonOf, slug, plain, haversineM };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else window.QuestMaker = api;
})();
