// the MowBite card: the mower the way the MowBite app shows it, in the app's own look.
// it comes with the integration, which also feeds it (mowbite/subscribe) and takes its buttons (mowbite/action)

const ACTION_IDS = {
  start: 'mower_logic:idle/start_mowing',
  pause: 'mower_logic:mowing/pause',
  continue: 'mower_logic:mowing/continue',
  home: 'mower_logic:mowing/abort_mowing',
  skip_area: 'mower_logic:mowing/skip_area',
  reset_emergency: 'mower_logic/reset_emergency',
  reset_job: 'mower_logic:idle/reset_job',
  skip_path: 'mower_logic:mowing/skip_path',
};
// where the mower only stops and stays: the integration sends what stops it there for a pause
const STOPS = new Set(['UNDOCKING', 'DOCKING']);
// paused by an obstacle MowBite OS mows on by itself once it's gone, unless someone pauses it as well
const heldByObstacle = (state) => state?.current_state === 'PAUSED' && state.pause_reason === 'OBSTACLE';

// paused counts too, the mower is standing somewhere on the lawn then. recording drives with gps as well
const DRIVING = new Set(['MOWING', 'PAUSED', 'DOCKING', 'UNDOCKING', 'AREA_RECORDING']);
// skipping an area or a path drops what's left of it, so it goes out only after a few seconds and a second tap takes
// it back
const SKIP_DELAY = 4;
// a button that changed what it does takes taps again only after this long (ms): a second tap meant for the pause
// doesn't continue, and the tap that asked to reset the emergency stop isn't its answer too
const BUTTON_SETTLE = 1500;
// after a start the pause button works this long (ms) before the mower is seen leaving
const START_TAKES = 10000;
// a subscription that isn't answered this long (ms) is asked for again, and what's shown from a visit before counts as
// old when nothing new came this long after the card is back
const SUBSCRIBE_WAIT = 15000;
const BACK_WAIT = 1500;
// the question to reset the emergency stop closes by itself after this long (ms)
const CONFIRM_OPEN = 15000;

// every temperature of the mower in a fixed order, the blade side first, then the wheels, unknown ones after them
const TEMP_ORDER = [
  ['om_mow_motor_temp', 'Mow motor'],
  ['om_mow_esc_temp', 'Mow ESC'],
  ['om_left_esc_temp', 'Left ESC'],
  ['om_right_esc_temp', 'Right ESC'],
];


// the integration's values that only say something while the mower drives, or while it charges: left out of the
// status otherwise (0 rpm or no gps fix in the dock), by their translation key
const WHILE_DRIVING = new Set([
  'current_area',
  'area_progress',
  'area_time_left',
  'job_time_left',
  'mow_motor_current',
  'mow_motor_speed',
  'gps_quality',
  'position_accuracy',
  'gps_fix',
]);
const WHILE_CHARGING = new Set(['charge_current', 'charge_voltage']);

// the app's themes (its globals.css), auto follows Home Assistant's dark mode with dark or light
const THEMES = ['frost', 'dark', 'light', 'aurora', 'sunny', 'openmower'];

const GPS_QUALITY_LABEL = {none: 'no fix', fix: 'RTK fix', float: 'float', poor: 'too inaccurate'};

// the app's texts, English is the key
const DE = {
  'Emergency stop': 'Notaus',
  'Charged, in the dock': 'Geladen, im Dock',
  'Charging in the dock': 'Lädt im Dock',
  'Mowing {area}': 'Mäht {area}',
  Mowing: 'Mäht',
  'Heading home': 'Fährt nach Hause',
  Camera: 'Kamera',
  'Leaving the dock': 'Verlässt das Dock',
  Paused: 'Pausiert',
  'Stopped at an obstacle': 'Hält vor einem Hindernis',
  'It will automatically resume mowing with the blade running once the path stays clear or it finds a way around. Press "Pause" to keep it stopped.':
    'Er mäht mit laufendem Messer von selbst weiter, sobald der Weg kurz frei ist oder er am Hindernis vorbeikommt. Mit „Pause“ bleibt er stehen.',
  'Recording an area': 'Nimmt eine Fläche auf',
  'Waiting on the lawn': 'Wartet auf dem Rasen',
  charging: 'lädt',
  'since {time}': 'seit {time}',
  'Release the mower, then reset the emergency to drive again.':
    'Mäher freimachen und dann den Notaus zurücksetzen, um weiterzufahren.',
  'No data from the mower since {time}': 'Keine Daten vom Mäher seit {time}',
  'Connection lost, last data at {time}': 'Verbindung verloren, letzte Daten um {time}',
  'no fix': 'kein Fix',
  off: 'aus',
  'RTK fix': 'RTK-Fix',
  float: 'Float',
  'too inaccurate': 'zu ungenau',
  Speed: 'Tempo',
  Charging: 'Ladestrom',
  Battery: 'Akku',
  Rain: 'Regen',
  detected: 'erkannt',
  'Mow motor': 'Mähmotor',
  'Mow controller': 'Mähregler',
  'Left drive controller': 'Fahrregler links',
  'Right drive controller': 'Fahrregler rechts',
  Start: 'Start',
  Pause: 'Pause',
  Stop: 'Stopp',
  'Go home': 'Nach Hause',
  // soft hyphens: a narrow button breaks them where German does, not anywhere (not every browser hyphenates German)
  'Skip area': 'Über­springen',
  Continue: 'Weiter',
  'Undo ({n} s)': 'Rück­gängig ({n} s)',
  'Reset emergency': 'Notaus zurücksetzen',
  'Reset the emergency stop? Only with nobody at the mower, it may drive on.':
    'Notaus zurücksetzen? Nur wenn niemand am Mäher ist, er kann danach weiterfahren.',
  'Reset it': 'Zurücksetzen',
  'The emergency stop is on, reset it first.': 'Der Notaus ist aktiv, erst zurücksetzen.',
  "The mower doesn't take that right now.": 'Das nimmt der Mäher gerade nicht an.',
  'Not started, the mower was stopped meanwhile.': 'Nicht gestartet, der Mäher wurde inzwischen angehalten.',
  "The mower doesn't show that it stopped. Look after it.": 'Der Mäher zeigt nicht, dass er angehalten hat. Sieh nach ihm.',
  "The mower stopped, but OpenMower's own pause couldn't be set. It may set off again by itself. Look after it.":
    'Der Mäher hat angehalten, aber die Pause von OpenMower ließ sich nicht setzen. Er kann von selbst wieder losfahren. Sieh nach ihm.',
  'Not connected to the mower.': 'Keine Verbindung zum Mäher.',
  "The mower didn't confirm the command, and the connection was dropped. Check whether it has set off.":
    'Der Mäher hat den Befehl nicht bestätigt, die Verbindung wurde getrennt. Sieh nach, ob er losgefahren ist.',
  "The connection broke off. It isn't clear whether the mower got it. Look after it.":
    'Die Verbindung ist abgerissen. Ob der Mäher es bekommen hat, ist nicht klar. Sieh nach ihm.',
  'Resetting the emergency stop from here is switched off.': 'Das Zurücksetzen des Notaus von hier ist ausgeschaltet.',
  "MowBite OS on the mower and this integration don't fit each other, update the integration.":
    'MowBite OS auf dem Mäher und diese Integration passen nicht zusammen, bitte die Integration aktualisieren.',
  Driving: 'Fährt',
  'Calibration drive': 'Kalibrierfahrt',
  'Setup drive': 'Einrichtungsfahrt',
  'Finding its heading': 'Sucht die Ausrichtung',
  'The planner is working out the lanes': 'Der Planer berechnet die Bahnen',
  'waiting for the mower…': 'warte auf den Mäher…',
  'connecting…': 'verbinde…',
  'Drop the interrupted job': 'Unterbrochenen Job verwerfen',
  'Drop the interrupted job? The next start mows from the beginning.':
    'Unterbrochenen Job verwerfen? Beim nächsten Start mäht er von vorne.',
  'Drop it': 'Verwerfen',
  Cancel: 'Abbrechen',
  'Not a MowBite mower: {entity}': 'Kein MowBite-Mäher: {entity}',
  Mower: 'Mäher',
  Look: 'Aussehen',
  'Frosted glass': 'Milchglas',
  Dark: 'Dunkel',
  Light: 'Hell',
  'Like Home Assistant': 'Wie Home Assistant',
};

const ICONS = {
  play: '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>',
  pause:
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="5" width="4" height="14" rx="1.5"/><rect x="14" y="5" width="4" height="14" rx="1.5"/></svg>',
  home: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 11.5 12 4l8 7.5"/><path d="M6 10v9a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1v-9"/><path d="M10 20v-6h4v6"/></svg>',
  skip: '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><path d="M5 5v14l9-7z"/><rect x="16" y="5" width="3" height="14"/></svg>',
  warning:
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3 2 20h20L12 3z"/><line x1="12" y1="10" x2="12" y2="14"/><circle cx="12" cy="17.3" r="0.6" fill="currentColor" stroke="none"/></svg>',
};

function batteryColor(percent) {
  if (percent > 50) return 'success';
  if (percent > 20) return 'warning';
  return 'error';
}

// how good the gps position is, told by its estimated accuracy (m): a few cm is an rtk fix, up to the mower's limit
// (mower_logic/max_position_accuracy, 0.2 m by default) still usable, 999 and more is no fix at all
function gpsQuality(accuracy, limit = 0.2) {
  if (accuracy === undefined || accuracy === null || accuracy >= 999) return 'none';
  if (accuracy <= 0.05) return 'fix';
  return accuracy <= limit ? 'float' : 'poor';
}

const escape = (s) =>
  String(s).replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'})[c]);

// the card's own looks around the app's (DASHBOARD_CSS from mowbite-app.js: the themes' colors from the app's
// globals.css, its dashboard from page.module.css)
const STYLE = `
  :host {
    display: block;
  }

  /* no card of its own around it: the glass sits right on the dashboard's background */
  ha-card {
    background: none;
    border: none;
    box-shadow: none;
  }

  .mb {
    container: card / inline-size;
    color: var(--foreground);
    font-family: Arial, Helvetica, sans-serif;
    -webkit-font-smoothing: antialiased;
    user-select: none;
    -webkit-user-select: none;
  }

  .page {
    display: grid;
    gap: 16px;
  }

  /* the app's name, small and quiet in the glass's bottom edge */
  .status {
    position: relative;
  }

  .wordmark {
    position: absolute;
    right: 14px;
    bottom: 3px;
    font-size: 10px;
    letter-spacing: 0.3px;
    color: var(--text-secondary);
    opacity: 0.55;
    pointer-events: none;
  }

  .wordmark strong {
    font-weight: 700;
  }

  .message {
    font-size: 14px;
  }

  /* the app's mower switch: which of the card's mowers it shows */
  .mowerSwitch {
    grid-column: 1 / -1;
    justify-self: start;
    max-width: 100%;
    padding: 7px 10px;
    border-radius: 10px;
    border: 1px solid var(--card-border);
    background: var(--card);
    color: var(--foreground);
    font: inherit;
    font-size: 14px;
    font-weight: 600;
    cursor: pointer;
  }

  .mowerSwitch option {
    background: var(--background);
    color: var(--foreground);
  }

  /* a phone has less room than the app gets: a bit less padding so four buttons still fit */
  @container card (max-width: 420px) {
    .status,
    .today {
      padding: 14px;
    }
  }

  /* the backdrop blur needs a prefix in older webviews (the wall tablet's) */
  .status,
  .today {
    -webkit-backdrop-filter: var(--card-blur, none);
  }

  [hidden] {
    display: none !important;
  }

  /* no blur behind the glass: an old tablet draws that slowly, the glass is then only see-through */
  .mb.noblur {
    --card-blur: none;
  }
`;

// ---- the map, drawn the way the MowBite app draws it (MapView, mapIcons)

// the app's map colours, its settings change them
const MAP_COLORS = {
  // the app's colors and their defaults (src/lib/settings.ts COLORS)
  mower: '#ff1fa3',
  dock: '#2196f3',
  track: '#ff1fa3',
  transit: '#ff1fa3',
  mow: '#4caf50',
  unmowed: '#ffb300',
  nav: '#29b6f6',
  obstacle: '#ef5350',
  draft: '#888888',
  decor: '#a1887f',
  selected: '#ff1fa3',
  vertex: '#2196f3',
  stripes: '#ff1fa3',
  body: '#ff1fa3',
  swath: '#ffffff',
  edge: '#c5e1a5',
};

// ---- the app's pictures of the mowers, docks and the garden style: the ones that came with the integration
// (mowbite-art.js, built from MowBite by scripts/build-art.mjs), or the mower's own when its MowBite serves them, so the
// card looks like the MowBite the mower runs

// what the card draws with them, worked out where the pictures are. plain data in, plain data and svg text out, so the
// same runs on the mower's own pictures in their sandbox (this function's text goes in there)
function artOps(art) {
  // what the garden's life was last worked out with: the areas, looks and body as text and as they came, the jobs by
  // their id and the live track's pieces (see life)
  let kept = {};
  let jobs = new Map();
  let pieces = [];
  return {
    api: () => art.ART_API,
    mower(key, o) {
      const icon = art.mowerIcon(key);
      // beside a mower on the charger (ART_API 5)
      const sign = o.charging && art.chargingSign ? art.chargingSign(icon.upright) : '';
      return {key: icon.key, fit: icon.fit, side: icon.side, upright: icon.upright, svg: icon.draw(o), sign};
    },
    dock(key, o) {
      const icon = art.dockIcon(key);
      return {key: icon.key, real: icon.real, svg: icon.draw(o)};
    },
    body: (sizes, keepRectangle) => art.sizesBody(sizes, keepRectangle) ?? null,
    // the garden's life (ART_API 2): its layers as svg text in MowBite's order, null with none of it on. what's as it
    // was (the areas, their looks, the body, a job, a piece of the track) goes in as the objects from the last time (in
    // the mower's frame they come as copies), so the pictures find what they worked out for them
    life(input) {
      if (!art.gardenLife) return null;
      const same = {};
      for (const key of ['areas', 'looks', 'lookVariants', 'lookSizes', 'lookTurns', 'lookClosed', 'lookGrounds', 'body']) {
        const text = JSON.stringify(input[key] ?? null);
        if (kept[key]?.text !== text) kept[key] = {text, value: input[key]};
        same[key] = kept[key].value;
      }
      const jobKey = (j) => `${j.job_id}|${j.timestamp}|${j.segments?.length}`;
      jobs = new Map((input.jobs ?? []).map((j) => [jobKey(j), jobs.get(jobKey(j)) ?? j]));
      const end = (p) => p[p.length - 1];
      const samePiece = (a, b) => a && a.length === b.length && a[0].x === b[0].x && a[0].y === b[0].y && end(a).x === end(b).x && end(a).y === end(b).y;
      pieces = (input.track ?? []).map((p, i) => (p.length && samePiece(pieces[i], p) ? pieces[i] : p));
      return art.gardenLife({...input, ...same, jobs: [...jobs.values()], track: pieces});
    },
    // the garden style's textures, fills and things in the app's own units (its 400 wide square, fit: where the map
    // lies in it), and the real edges in metres
    areas({areas, looks, lookVariants, lookSizes, lookTurns, lookClosed, lookGrounds, body, garden, uid, fit}) {
      // ART_API 3: the whole garden as MapView draws it, placed, clipped and turned by the app itself, its edges in
      // the 400 square
      if (art.gardenAreas) {
        const g = art.gardenAreas({areas, looks, lookVariants, lookSizes, lookTurns, lookClosed, lookGrounds, body, uid, fit});
        const e = g.edges;
        return {
          grid: true,
          defs: garden ? g.defs : '',
          fills: garden ? g.fills : {},
          things: garden ? g.things : {},
          over: garden ? g.over : {},
          covers: garden ? (g.covers ?? []) : [],
          edges: e ? {line: e.line, outside: e.grassOutside, obstacles: e.grassObstacles} : null,
        };
      }
      const {minX, minY, m, padX, padY} = fit;
      const app = (p) => ({x: (p.x - minX) * m + padX, y: 400 - ((p.y - minY) * m + padY)});
      const ring = (o) => o.map((p, i) => `${i ? 'L' : 'M'}${p.x.toFixed(3)} ${(-p.y).toFixed(3)}`).join('') + 'Z';
      const out = {defs: '', fills: {}, things: {}, over: {}, covers: [], edges: null};
      if (garden) {
        const angles = [];
        const clips = [];
        for (const a of areas) {
          const type = a.properties?.type;
          // these pictures don't know pins, they'd draw one as big as its 10 cm square
          if (isPin(a)) continue;
          if (type === 'mow') {
            out.fills[a.id] = a.properties.mowable === false ? 'meadow' : `lawn${angles.length}`;
            angles.push(a.properties.angle ?? art.autoMowAngle(a.outline));
          } else if ((type === 'obstacle' || type === 'nav' || type === 'decor') && (a.outline ?? []).length > 2) {
            const look = art.areaLook(a, looks);
            out.fills[a.id] = art.groundOf(look);
            if (!art.isThing(look)) continue;
            // a thing inside the area's real edge, cut to it should it still stick out
            const inside = ((body && art.insideEdge(a.outline, body)) || a.outline).map(app);
            const {cx, cy, deg, w, h} = art.placeThing(look, inside);
            out.things[a.id] =
              `<g class="gardenThing${a.properties.active === false ? ' gardenOff' : ''}" clip-path="url(#${uid}clip${clips.length})">` +
              `<g transform="translate(${cx} ${cy}) rotate(${deg})">${art.drawThing(look, {x: -w / 2, y: -h / 2, w, h}) ?? ''}</g></g>`;
            clips.push(inside.map((p) => `${p.x},${p.y}`).join(' '));
          }
        }
        out.defs = art.gardenDefs(uid, m, angles, clips);
      }
      if (body) {
        const e = art.realEdges(areas, body);
        out.edges = {
          line: [...e.lawn, ...e.obstacles].map(ring).join(''),
          outside: e.grass.outside.map(ring).join(''),
          obstacles: e.grass.obstacles.map(ring).join(''),
        };
      }
      return out;
    },
  };
}

// a quick hash of a text (cyrb53), for telling inputs apart
function hashText(text) {
  let h1 = 0xdeadbeef;
  let h2 = 0x41c6ce57;
  for (let i = 0; i < text.length; i++) {
    const c = text.charCodeAt(i);
    h1 = Math.imul(h1 ^ c, 2654435761);
    h2 = Math.imul(h2 ^ c, 1597334677);
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
  return (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(36);
}

// The garden as the pictures worked it out, kept so it's there at once: a garden takes a weak tablet seconds, and a
// card works it out again every few minutes and on every page load though the map rarely changes. kept in memory
// for the page (two cards of a mower work it out once) and in the browser (IndexedDB) for the next load, the newest
// few only. the pictures are asked with GARDEN_UID for the ids of their gradients and clips, it becomes each map's own
const GARDEN_UID = 'mbGardenUid';
const GARDEN_KEEP = 4;
// how long the map waits for more changes before it works out the garden (ms)
const GARDEN_SETTLE = 300;
// the garden's life is kept in the browser at most this often (ms)
const LIFE_KEEP_EVERY = 60000;
const gardenMemo = new Map();
let gardenDb;

function swapUid(value, uid) {
  if (typeof value === 'string') return value.includes(GARDEN_UID) ? value.split(GARDEN_UID).join(uid) : value;
  if (Array.isArray(value)) return value.map((v) => swapUid(v, uid));
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, swapUid(v, uid)]));
  return value;
}

function gardenStore() {
  gardenDb ??= new Promise((resolve) => {
    try {
      const open = indexedDB.open('mowbite-card', 1);
      open.onupgradeneeded = () => open.result.createObjectStore('garden', {keyPath: 'key'});
      open.onsuccess = () => resolve(open.result);
      open.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
  return gardenDb;
}

async function gardenGet(key) {
  const db = await gardenStore();
  if (!db) return null;
  return new Promise((resolve) => {
    try {
      const get = db.transaction('garden').objectStore('garden').get(key);
      get.onsuccess = () => resolve(get.result?.value ?? null);
      get.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

async function gardenPut(key, value) {
  const db = await gardenStore();
  if (!db) return;
  try {
    const store = db.transaction('garden', 'readwrite').objectStore('garden');
    store.put({key, value, t: Date.now()});
    // only the newest few
    const all = store.getAll();
    all.onsuccess = () => {
      for (const old of all.result.sort((a, b) => b.t - a.t).slice(GARDEN_KEEP)) store.delete(old.key);
    };
  } catch {
    // full or not allowed: worked out again next time
  }
}

// what the browser kept of the pictures is cleaned again, a card from before may have kept it
const keptArt = (op, value) => (value ? cleanArt(op, value) : value);

// the garden's areas for these pictures and this input: from memory, from the browser, or worked out and kept
function gardenAreas(art, input) {
  const key = `areas:${art.id}:${hashText(JSON.stringify(input))}`;
  if (!gardenMemo.has(key)) {
    const work = gardenGet(key).then(async (kept) => {
      if (kept) return keptArt('areas', kept);
      const areas = await art.call('areas', input);
      void gardenPut(key, areas);
      return areas;
    });
    // a failed one is asked again
    work.catch(() => gardenMemo.delete(key));
    gardenMemo.set(key, work);
    if (gardenMemo.size > GARDEN_KEEP * 2) gardenMemo.delete(gardenMemo.keys().next().value);
  }
  return {key, areas: gardenMemo.get(key)};
}

// the pictures that came with the integration, loaded next to the card with the same version
class BundledArt {
  constructor() {
    // which pictures they are, for the garden's store: the integration's version
    this.id = `bundled:${new URL(import.meta.url).search}`;
    this.ops = import(new URL('mowbite-art.js' + new URL(import.meta.url).search, import.meta.url).href)
      .then((module) => artOps(module))
      .catch((err) => {
        console.warn('MowBite card: the map pictures are missing', err);
        return null;
      });
  }

  // cleaned like the mower's own: what they take over from the map or the app's settings goes into their svg
  async call(op, ...args) {
    const ops = await this.ops;
    if (!ops) throw new Error('no pictures');
    return cleanArt(op, await ops[op](...args));
  }
}
const bundledArt = new BundledArt();

// The mower's own pictures, from its MowBite (/mowbite-art.js, through the integration). Its code runs in a frame of
// its own with a unique origin (sandbox without allow-same-origin): it can't reach Home Assistant, the page or its
// login, it only answers with plain data and svg text, and that is cleaned before it goes into the card
class SandboxArt {
  constructor(code) {
    this.id = `own:${hashText(code)}`;
    this.pending = new Map();
    this.next = 1;
    this.frame = document.createElement('iframe');
    this.frame.setAttribute('sandbox', 'allow-scripts');
    this.frame.setAttribute('aria-hidden', 'true');
    this.frame.style.cssText = 'position:fixed;width:0;height:0;border:0;visibility:hidden;';
    this.frame.srcdoc = `<!doctype html><script type="module">
const artOps = ${artOps.toString()};
let ops = null;
addEventListener('message', async (event) => {
  const {id, code, op, args} = event.data ?? {};
  try {
    if (code !== undefined) {
      const url = URL.createObjectURL(new Blob([code], {type: 'text/javascript'}));
      ops = artOps(await import(url));
      parent.postMessage({id, ok: true, result: ops.api()}, '*');
    } else {
      parent.postMessage({id, ok: true, result: ops[op](...args)}, '*');
    }
  } catch (err) {
    parent.postMessage({id, ok: false, error: String(err?.message ?? err)}, '*');
  }
});
parent.postMessage({ready: true}, '*');
<\/script>`;
    this.onMessage = (event) => {
      if (event.source !== this.frame.contentWindow) return;
      const data = event.data ?? {};
      if (data.ready) return this.loaded?.();
      const waiting = this.pending.get(data.id);
      if (!waiting) return;
      this.pending.delete(data.id);
      if (data.ok) waiting.resolve(data.result);
      else waiting.reject(new Error(data.error));
    };
    window.addEventListener('message', this.onMessage);
    const loaded = new Promise((resolve) => (this.loaded = resolve));
    document.body.appendChild(this.frame);
    this.api = loaded.then(() => this.send({code}));
  }

  send(message) {
    const id = this.next++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, {resolve, reject});
      this.frame.contentWindow.postMessage({id, ...message}, '*');
      setTimeout(() => {
        if (this.pending.delete(id)) reject(new Error('the pictures did not answer'));
      }, 20000);
    });
  }

  async call(op, ...args) {
    await this.api;
    return cleanArt(op, await this.send({op, args}));
  }

  destroy() {
    window.removeEventListener('message', this.onMessage);
    this.frame.remove();
  }
}

// what can come back from the mower's pictures, with only the svg that draws: no scripts, no event handlers, no
// links or anything loaded from elsewhere
function cleanArt(op, result) {
  if (!result || typeof result !== 'object') return null;
  const out = JSON.parse(JSON.stringify(result));
  // next to the svg only numbers and yes or no: the card works out transforms with them
  if (op === 'mower')
    return {fit: finite(out.fit) ? out.fit : null, side: out.side === true, upright: out.upright === true, svg: cleanSvg(out.svg), sign: cleanSvg(out.sign)};
  if (op === 'dock') return {real: cleanStation(out.real), svg: cleanSvg(out.svg)};
  if (op === 'body') return bodyFrom(out);
  if (op === 'areas') {
    out.grid = out.grid === true;
    out.defs = cleanSvg(out.defs);
    for (const key of ['things', 'over']) for (const [id, svg] of Object.entries(out[key] ?? {})) out[key][id] = cleanSvg(svg);
    for (const [id, fill] of Object.entries(out.fills ?? {})) if (!/^[\w-]+$/.test(fill)) delete out.fills[id];
    for (const [key, d] of Object.entries(out.edges ?? {})) if (typeof d !== 'string' || !/^[MLHVZAC0-9.,eE\s-]*$/i.test(d)) out.edges[key] = '';
    out.covers = cleanCovers(out.covers);
  }
  if (op === 'life') {
    for (const key of ['defs', 'lawn', 'things', 'stones', 'sky', 'canopies']) out[key] = cleanSvg(out[key]);
    out.covers = cleanCovers(out.covers);
  }
  return out;
}

// a real station (m): how long it is, and its contacts from its front (pins) or its middle behind the point of a mower
// that backs in (behind, ART_API 5)
function cleanStation(real) {
  if (!finite(real?.length) || real.length <= 0) return null;
  if (finite(real.behind)) return {length: real.length, behind: real.behind};
  return finite(real.pins) ? {length: real.length, pins: real.pins} : null;
}

// where the garden's things over the mower hide it: circles {cx, cy, r}, or in a thing's own shape the turned corners
// of a rectangle (pts, the outdoor stairs or the mower's garage), numbers only
function cleanCovers(covers) {
  return (Array.isArray(covers) ? covers : [])
    .filter((c) => ['cx', 'cy', 'r'].every((k) => Number.isFinite(c?.[k])))
    .map((c) => {
      const pts = Array.isArray(c.pts) && c.pts.length >= 3 && c.pts.every((p) => Number.isFinite(p?.[0]) && Number.isFinite(p?.[1]));
      return {cx: c.cx, cy: c.cy, r: c.r, ...(pts ? {pts: c.pts.map((p) => [p[0], p[1]])} : {})};
    });
}

// title and desc stay out: read as html their content would be html, not svg
const SVG_ALLOWED = new Set(
  (
    'g path circle ellipse rect line polyline polygon defs linearGradient radialGradient stop pattern clipPath mask ' +
    'symbol use text tspan animate animateTransform filter feGaussianBlur feOffset ' +
    'feMerge feMergeNode feFlood feComposite feColorMatrix feBlend feMorphology feDropShadow feTurbulence ' +
    'feDisplacementMap marker'
  ).split(' '),
);
// what an animation may change, never a link, a handler or a style
const SVG_ANIMATED = new Set(
  (
    'transform opacity fill stroke d cx cy r rx ry x y width height points stroke-width stroke-opacity fill-opacity ' +
    'stroke-dashoffset offset stop-color stop-opacity'
  ).split(' '),
);

// the last svg texts cleaned: the garden's life comes again every few seconds while the mower drives with all but its
// cut lawn as it was, only what's new is parsed
const cleanedSvg = new Map();
const CLEANED_KEEP = 32;

function cleanSvg(text) {
  if (typeof text !== 'string' || !text) return '';
  let clean = cleanedSvg.get(text);
  if (clean === undefined) {
    clean = cleanSvgText(text);
    if (cleanedSvg.size >= CLEANED_KEEP) cleanedSvg.delete(cleanedSvg.keys().next().value);
  } else {
    cleanedSvg.delete(text);
  }
  cleanedSvg.set(text, clean);
  return clean;
}

function cleanSvgText(text) {
  const doc = new DOMParser().parseFromString(`<svg xmlns="${svgNS}" xmlns:xlink="http://www.w3.org/1999/xlink">${text}</svg>`, 'image/svg+xml');
  const root = doc.documentElement;
  if (root.nodeName !== 'svg' || doc.getElementsByTagName('parsererror').length) return '';
  for (const el of [...root.querySelectorAll('*')]) {
    // MowBite 1.5.0-preview.36 and 37 write a group without a name of its own as <undefined> (the crowns), what's in it
    // is looked at like the rest
    if (el.localName === 'undefined') {
      el.replaceWith(...el.childNodes);
      continue;
    }
    const animation = el.localName === 'animate' || el.localName === 'animateTransform';
    if (!SVG_ALLOWED.has(el.localName) || el.namespaceURI !== svgNS || el.prefix || (animation && !SVG_ANIMATED.has(el.getAttribute('attributeName')))) {
      el.remove();
      continue;
    }
    for (const attr of [...el.attributes]) {
      const name = attr.name.toLowerCase();
      const value = attr.value;
      // browsers drop whitespace and control characters inside a url scheme
      const flat = value.replace(/[\s\u0000-\u001f]/g, '');
      const local = /url\((?!['"]?#)/i.test(flat) || /javascript:|data:|expression\(|@import/i.test(flat);
      if (name.startsWith('on') || local || ((name === 'href' || name === 'xlink:href') && !value.startsWith('#'))) {
        el.removeAttribute(attr.name);
      }
    }
  }
  // comments, CDATA and processing instructions go: written out as they are, the page would read them as html
  const strip = (node) => {
    for (const child of [...node.childNodes]) {
      if (child.nodeType === Node.ELEMENT_NODE) strip(child);
      else if (child.nodeType !== Node.TEXT_NODE) child.remove();
    }
  };
  strip(root);
  return [...root.childNodes].map((n) => new XMLSerializer().serializeToString(n)).join('').replace(/ xmlns="[^"]*"/g, '');
}

// per mower: the pictures it draws with, the mower's own once its MowBite serves pictures this card knows (ART_API 1,
// 2 with the garden's life, 5 with icons that move), else the ones that came with the integration
const ART_APIS = [1, 2, 3, 4, 5];
// how long a card waits for the mower's own pictures before it draws with the integration's (ms)
const ART_WAIT = 8000;
const mowerArt = new Map();
function artFor(card) {
  const entity = card._config.entity;
  if (!mowerArt.has(entity)) {
    // none until the mower answered, so a garden isn't worked out once with the integration's pictures and then again
    // with the mower's. the integration's when it has none, or after ART_WAIT without an answer
    const choice = {art: null, listeners: new Set()};
    mowerArt.set(entity, choice);
    const use = (art) => {
      if (choice.art === art) return;
      choice.art = art;
      for (const listener of choice.listeners) listener(art);
    };
    const wait = setTimeout(() => choice.art || use(bundledArt), ART_WAIT);
    card._hass
      .callWS({type: 'mowbite/art', entity_id: entity})
      .then(async (answer) => {
        if (!answer?.code || !ART_APIS.includes(answer.api)) return null;
        const own = new SandboxArt(answer.code);
        const api = await own.api.catch(() => null);
        if (ART_APIS.includes(api)) return own;
        own.destroy();
        return null;
      })
      .catch(() => null)
      .then((own) => {
        clearTimeout(wait);
        use(own ?? choice.art ?? bundledArt);
      });
  }
  return mowerArt.get(entity);
}

// a picture set by itself in MowBite (a pin): a decoration of a 10 cm square along the map's axes, standing in its
// middle. an older OpenMower drops the pin field when it saves, the square still says it (MowBite's isPin)
const PIN_SIDE = 0.1;
function isPin(a) {
  const p = a?.properties ?? {};
  if (p.type !== 'decor') return false;
  if (p.pin === true) return true;
  const o = a.outline ?? [];
  if (o.length !== 4) return false;
  const xs = o.map((q) => q.x);
  const ys = o.map((q) => q.y);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const near = (u, v) => Math.abs(u - v) < 1e-3;
  return (
    near(x1 - x0, PIN_SIDE) &&
    near(y1 - y0, PIN_SIDE) &&
    o.every((q) => (near(q.x, x0) || near(q.x, x1)) && (near(q.y, y0) || near(q.y, y1)))
  );
}

// why the integration didn't send an action, by its code, in the card's words
const ACTION_ERRORS = {
  emergency_active: 'The emergency stop is on, reset it first.',
  action_unavailable: "The mower doesn't take that right now.",
  stopped_meanwhile: 'Not started, the mower was stopped meanwhile.',
  not_stopped: "The mower doesn't show that it stopped. Look after it.",
  not_held: "The mower stopped, but OpenMower's own pause couldn't be set. It may set off again by itself. Look after it.",
  not_connected: 'Not connected to the mower.',
  not_started: "The mower didn't confirm the command, and the connection was dropped. Check whether it has set off.",
  reset_disabled: 'Resetting the emergency stop from here is switched off.',
  api_mismatch: "MowBite OS on the mower and this integration don't fit each other, update the integration.",
};
// what MowBite OS drives for while its state is IDLE (robot_state's current_sub_state)
const IDLE_DRIVES = {DRIVING: 'Driving', CALIBRATING: 'Calibration drive', SETUP: 'Setup drive', ALIGNING: 'Finding its heading'};
// a state the card has no words for
const readable = (state) => String(state ?? '').toLowerCase().replace(/_/g, ' ');
// volts on the charging contacts above which the mower counts as in the dock, the mower's own rule (as lawn_mower.py)
const DOCK_VOLTS = 5;
// an icon moves a little even while the mower stands (it breathes, the sign on the charger pulses), but only for this
// long (s), at this moment of theirs none of them blinks (the app's MowerMarker)
const REST_AFTER = 11;
const LESS_MOTION = matchMedia('(prefers-reduced-motion: reduce)');
// the speed an icon shows (m/s): a step is kept until the mower is clearly at another one, so its icon isn't drawn
// again with every position (the app's iconArt)
const speedStep = (step, speed) => {
  if (speed <= 0.05) return 0;
  return step && Math.abs(speed - step) < 0.07 ? step : Math.round(speed * 10) / 10;
};
// half the mower's length, m, when the app draws it at its real size
const MOWER_SIZE = 0.4;
// icons that don't grow with the map are this many pixels, times the size set in the app
const ICON_PX = 8;

// until the app's pictures are there (or if they can't load): an arrowhead for the mower, a dot for the dock
const FALLBACK_MOWER = {fit: null, side: false, upright: false, draw: () => '<polygon points="1,0 -0.6,0.6 -0.6,-0.6" fill="var(--c-mower)" stroke="#fff" stroke-width="0.5"/>'};
const FALLBACK_DOCK = {real: null, draw: () => '<circle r="0.6" fill="var(--c-dock)" stroke="#fff" stroke-width="0.5"/>'};

const MAP_BUTTONS = {
  plus: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>',
  minus: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M5 12h14"/></svg>',
  locate:
    '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="1.6" fill="currentColor" stroke="none"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/></svg>',
  fit: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9V5a1 1 0 0 1 1-1h4M15 4h4a1 1 0 0 1 1 1v4M20 15v4a1 1 0 0 1-1 1h-4M9 20H5a1 1 0 0 1-1-1v-4"/></svg>',
};

// where a camera sits, in the order the app lists them; one without a place comes after
const CAMERA_ORDER = ['front', 'left', 'right', 'rear'];

const MAP_STYLE = `
  .map,
  .camera {
    border-radius: 18px;
    overflow: hidden;
    border: 1px solid var(--card-border);
    background: #0a0a0a;
  }

  .map {
    position: relative;
    aspect-ratio: 1;
    max-height: 560px;
    touch-action: none;
  }

  /* each layer, bigger than the map by OVERSCAN on each side, moved with a transform (see setView) */
  .map .svg {
    display: block;
    position: absolute;
    left: -50%;
    top: -50%;
    width: 200%;
    height: 200%;
    will-change: transform;
    cursor: grab;
  }

  .map .svg * {
    vector-effect: non-scaling-stroke;
  }

  .map svg.dragging {
    cursor: grabbing;
  }

  /* the layers over the ground (see MowbiteMap): dragging and zooming go to the ground under them */
  .map svg.layer {
    pointer-events: none;
  }

  .mowArea {
    fill: var(--c-mow);
    fill-opacity: 0.35;
    stroke: var(--c-mow);
    stroke-width: 1.5;
  }

  .navArea {
    fill: var(--c-nav);
    fill-opacity: 0.2;
    stroke: var(--c-nav);
    stroke-width: 1.5;
  }

  .obstacleArea {
    fill: var(--c-obstacle);
    fill-opacity: 0.25;
    stroke: var(--c-obstacle);
    stroke-width: 1;
  }

  /* only a picture (a bed round the lawn), the mower doesn't know it */
  .decorArea {
    fill: var(--c-decor);
    fill-opacity: 0.25;
    stroke: var(--c-decor);
    stroke-width: 1;
  }

  /* a Home Assistant entity in the status (entities:), a tap opens it */
  .facts > [data-entity] {
    cursor: pointer;
  }

  .inactive {
    fill-opacity: 0.08;
    stroke-dasharray: 4 3;
  }

  /* drivable but not mowed: its own color, the edge stays solid */
  .skipMowing {
    fill: var(--c-unmowed);
    fill-opacity: 0.15;
    stroke: var(--c-unmowed);
  }

  .track {
    fill: none;
    stroke: var(--c-track);
    stroke-opacity: 0.55;
    stroke-width: 1.5;
    stroke-linejoin: round;
    stroke-linecap: round;
  }

  .transit {
    fill: none;
    stroke: var(--c-transit);
    stroke-opacity: 0.6;
    stroke-width: 1.5;
    stroke-dasharray: 4 4;
  }

  /* what's still to mow of the area, like the app's plan to do */
  .planTodo,
  .planLane,
  .planOutline {
    fill: none;
    stroke: var(--foreground);
    stroke-opacity: 0.35;
    stroke-width: 1;
    stroke-dasharray: 3 3;
    stroke-linejoin: round;
    pointer-events: none;
  }

  .draftArea {
    fill: var(--c-draft);
    fill-opacity: 0.12;
    stroke: var(--c-draft);
    stroke-width: 1;
    stroke-dasharray: 2 3;
  }

  .dock,
  .mower,
  .gardenThing,
  .overLayer,
  .mowerUnder {
    pointer-events: none;
  }

  /* the mower's outline where a crown or a parasol hides it (the app's MapView) */
  .mowerUnderBody {
    fill: none;
    stroke: #fff;
    stroke-opacity: 0.9;
    stroke-width: 1.5;
  }

  .turn {
    transition: transform 0.35s ease-in-out;
  }

  /* lawn too, between the lines (the middle of the mower) and the real edges, as green as the mowing areas */
  .realGrass {
    pointer-events: none;
    fill: var(--c-mow);
    fill-opacity: 0.35;
    fill-rule: evenodd;
    stroke: none;
  }

  /* where the edges really are, the outlines being the middle of the mower */
  .realEdge {
    pointer-events: none;
    fill: none;
    stroke: var(--c-edge);
    stroke-opacity: 0.9;
    stroke-width: 1.25;
    stroke-dasharray: 5 3;
    stroke-linejoin: round;
  }

  /* the garden style (the app's gardenLook): paving around the lawn, half see-through so the page shows a little,
     the areas filled with their textures, an inactive one and its picture faded */
  .map.gardenMap {
    background: transparent;
  }

  .map svg.ground.garden {
    background: color-mix(in srgb, #8f8778 30%, transparent);
  }

  .garden .inactive,
  .gardenOff {
    opacity: 0.45;
  }

  .garden .realGrass {
    fill: #4e8d3e;
    fill-opacity: 1;
  }

  /* the garden on its way: only its outlines, faintly */
  .svg.quiet .areas polygon {
    fill: none;
    stroke: var(--foreground);
    stroke-opacity: 0.18;
    stroke-width: 1;
    stroke-dasharray: none;
  }

  /* the garden style's lines in the colors of a garden like in the app: the outlines soft and dark, the plan and the
     real edges like chalk, the track a fresh light green */
  .garden .mowArea {
    stroke: #24461c;
    stroke-opacity: 0.55;
    stroke-width: 1;
  }

  .garden .navArea,
  .garden .obstacleArea,
  .garden .decorArea {
    stroke: #4a3a28;
    stroke-opacity: 0.5;
    stroke-width: 1;
  }

  .garden .draftArea {
    stroke: #fff6e0;
    stroke-opacity: 0.75;
  }

  .garden .skipMowing {
    stroke: #eadfae;
    stroke-opacity: 0.85;
    stroke-width: 1.2;
    stroke-dasharray: 5 3;
  }

  .garden .realEdge {
    stroke: #f6eedb;
    stroke-opacity: 0.7;
    stroke-width: 1;
    stroke-dasharray: 4 3;
  }

  .garden .planTodo,
  .garden .planLane,
  .garden .planOutline {
    stroke: #fffaf0;
    stroke-opacity: 0.35;
  }

  .garden .track {
    stroke: #e9f6c9;
    stroke-opacity: 0.75;
  }

  .garden .swath path {
    stroke: #e9f6c9;
    stroke-opacity: 0.2;
  }

  .garden .swath path.swathEnd {
    fill: #e9f6c9;
    fill-opacity: 0.2;
  }

  /* a crown once more in the light's color, as in the app until mowbite-app.js is built from one that has it */
  .crownLight [fill]:not([fill='none']),
  .crownLight [style*='fill'] {
    fill: currentColor !important;
  }

  .crownLight [stroke]:not([stroke='none']) {
    stroke: currentColor !important;
  }

  .crownLight [data-halo] {
    display: none;
  }

  /* left uncut in the last job */
  .leftover {
    fill: none;
    stroke: var(--c-unmowed);
    stroke-opacity: 0.85;
    stroke-width: 3;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  .tightPlace {
    fill: var(--c-obstacle);
    fill-opacity: 0.8;
    stroke: #fff;
    stroke-width: 1;
  }

  /* the strip the blade cut, as wide as the blade on the map */
  .swath path {
    vector-effect: none;
    fill: none;
    stroke: var(--c-swath);
    stroke-opacity: 0.22;
    stroke-linecap: butt;
    stroke-linejoin: round;
  }

  .swath path.swathEnd {
    fill: var(--c-swath);
    fill-opacity: 0.22;
    stroke: none;
  }

  .mowerBody {
    fill: var(--c-body);
    fill-opacity: 0.12;
    stroke: var(--c-body);
    stroke-opacity: 0.85;
    stroke-width: 1.25;
    stroke-linejoin: round;
  }

  .mowerBlade {
    fill: none;
    stroke: var(--c-swath);
    stroke-opacity: 0.85;
    stroke-width: 1;
    stroke-dasharray: 3 2;
  }

  .mowerBlade.on {
    fill: var(--c-swath);
    fill-opacity: 0.2;
    stroke-dasharray: none;
  }

  .mowerAxle {
    fill: var(--c-body);
  }

  .zoomButtons {
    position: absolute;
    top: 10px;
    right: 10px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }

  .zoomButtons button {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 36px;
    height: 36px;
    padding: 0;
    border-radius: 10px;
    border: 1px solid var(--card-border);
    background: var(--card);
    color: var(--foreground);
    cursor: pointer;
    box-shadow: var(--btn-3d);
  }

  .zoomButtons button.on {
    color: var(--accent);
    border-color: color-mix(in srgb, var(--accent) 60%, transparent);
  }

  /* wide enough: the status and the map side by side, like the app on a big screen */
  @container card (min-width: 760px) {
    .page.withMap {
      grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
      align-items: start;
    }

    .page.withMap .message {
      grid-column: 1 / -1;
    }

    /* the status and the map side by side and as high as each other, today under both */
    .page.withMap .status {
      grid-column: 1;
      grid-row: 1;
    }

    /* the map takes the status' height (contain: size, its own doesn't count) */
    .page.withMap .map {
      grid-column: 2;
      grid-row: 1;
      align-self: stretch;
      aspect-ratio: auto;
      max-height: none;
      contain: size;
    }

    .page.withMap .today,
    .page.withMap .camera {
      grid-column: 1 / -1;
    }
  }

  /* the mower's camera while it mows, as big as its picture fits: the card's width, at most --camera-max high */
  .camera {
    --camera-max: 480px;
    justify-self: center;
    width: 100%;
    cursor: pointer;
  }

  .camera img {
    display: block;
    width: 100%;
    max-height: var(--camera-max);
    object-fit: contain;
  }
`;

// The mower's body and blade from its sizes, in metres: a rectangle around the point OpenMower follows (the middle
// between the rear drive wheels), front ahead of it, rear behind, width wide, and the blade bladeAhead ahead of it and
// bladeOffset to the left. Nothing without them
const MAX_BLADE = 0.4;
function bodyFrom(s, keepRectangle) {
  const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  const width = num(s?.width);
  const front = num(s?.front);
  const rear = num(s?.rear);
  if (width === null || front === null || rear === null || width <= 0 || front + rear <= 0) return null;
  const blade = num(s?.blade) ?? 0;
  return {
    width,
    front,
    rear,
    blade: blade > 0 && blade <= MAX_BLADE ? blade : 0,
    bladeAhead: num(s?.bladeAhead) ?? 0,
    bladeOffset: num(s?.bladeOffset) ?? 0,
    ...(outlineOf(s?.outline) ? {outline: outlineOf(s.outline)} : {}),
  };
}

// the body's real contour from above, [ahead, left] in m, as the app and the planner keep it
function outlineOf(v) {
  if (!Array.isArray(v) || v.length < 3) return undefined;
  return v.every((p) => Array.isArray(p) && p.length === 2 && p.every((n) => typeof n === 'number' && Number.isFinite(n)))
    ? v
    : undefined;
}

// the corners of the body and the blade's centre in the map, for the mower at x, y facing heading (rad, ccw)
function bodyShape(b, x, y, heading) {
  const c = Math.cos(heading);
  const s = Math.sin(heading);
  const at = (ahead, left) => ({x: x + c * ahead - s * left, y: y + s * ahead + c * left});
  return {
    // the contour's points, or the rectangle's corners
    corners: b.outline
      ? b.outline.map(([ahead, left]) => at(ahead, left))
      : [at(b.front, b.width / 2), at(-b.rear, b.width / 2), at(-b.rear, -b.width / 2), at(b.front, -b.width / 2)],
    blade: at(b.bladeAhead, b.bladeOffset),
    middle: at((b.front - b.rear) / 2, 0),
  };
}

// shorter steps of the track don't say which way the mower drove
const MIN_STEP = 0.05;
// the heading is taken over this much track, gps wobble on short steps would swing the blade about
const SMOOTH = 0.25;
// a step turning further than this is a turn on the spot: the blade swings round it, drawn in steps of 15°
const SPIN = Math.PI / 3;
const SWING_STEP = Math.PI / 12;
// a piece of the strip ends where the heading turned this far from where it began
const PIECE_TURN = Math.PI / 4;
const turned = (a, b) => Math.atan2(Math.sin(a - b), Math.cos(a - b));
const towards = (a, b) => Math.atan2(b.y - a.y, b.x - a.x);

// The strip the blade cut along a stretch of track driven with the blades on, worked out point by point as the track
// grows: the blade's centre, ahead of and beside the point the track follows, with the heading taken from the way it
// drove (it mows forwards). In pieces, one per lane and per bit of a turn, so drawn see-through the strip shows darker
// where lanes overlap. Each piece begins where the one before ended
class SwathScan {
  constructor(b) {
    this.b = b;
    // the finished pieces, they don't change any more, and the one still growing
    this.pieces = [];
    this.piece = [];
    this.start = 0;
    this.heading = null;
    // the track since the last turn on the spot
    this.run = [];
    this.from = null;
  }

  blade(p, h) {
    const b = this.b;
    return {
      x: p.x + Math.cos(h) * b.bladeAhead - Math.sin(h) * b.bladeOffset,
      y: p.y + Math.sin(h) * b.bladeAhead + Math.cos(h) * b.bladeOffset,
    };
  }

  add(p, h) {
    if (this.piece.length > 1 && Math.abs(turned(h, this.start)) > PIECE_TURN) {
      this.pieces.push(this.piece);
      this.piece = [this.piece[this.piece.length - 1]];
    }
    if (this.piece.length < 2) this.start = h;
    this.piece.push(p);
  }

  push(to) {
    const from = this.from;
    if (!from) {
      this.from = to;
      return;
    }
    if (Math.hypot(to.x - from.x, to.y - from.y) < MIN_STEP) return;
    const step = towards(from, to);
    if (this.heading === null) {
      this.add(this.blade(from, step), step);
      this.run = [from];
    } else if (Math.abs(turned(step, this.heading)) > SPIN) {
      const d = turned(step, this.heading);
      const steps = Math.ceil(Math.abs(d) / SWING_STEP);
      for (let n = 1; n <= steps; n++) {
        const h = this.heading + (d * n) / steps;
        this.add(this.blade(from, h), h);
      }
      this.run = [from];
    }
    const run = this.run;
    run.push(to);
    let back = run.length - 2;
    while (back > 0 && Math.hypot(to.x - run[back].x, to.y - run[back].y) < SMOOTH) back--;
    this.heading = towards(run[back], to);
    this.add(this.blade(to, this.heading), this.heading);
    this.from = to;
  }
}

// the half of the blade's circle beyond the end of a piece (at end, coming from from): where it started or stopped
// mowing the strip is round
function swathEnd(from, end, r) {
  const len = Math.hypot(end.x - from.x, end.y - from.y) || 1;
  const d = {x: (end.x - from.x) / len, y: (end.y - from.y) / len};
  return Array.from({length: 9}, (_, i) => {
    const a = -Math.PI / 2 + (Math.PI * i) / 8;
    return {x: end.x + r * (d.x * Math.cos(a) - d.y * Math.sin(a)), y: end.y + r * (d.x * Math.sin(a) + d.y * Math.cos(a))};
  });
}

// a track polyline takes this many points, then the next one goes on: a new point only redraws a short one
const TRACK_CHUNK = 200;
// points in a piece of the plan to do (setTodo) and of the track for the cut lawn (lifeInput)
const TODO_PIECE = 40;
const LIFE_PIECE = 400;
// further than this the mower doesn't glide, it's put there (m)
const JUMP = 5;
// following the mower the map shows this many metres around it, like the app's overview, until zoomed
const FOLLOW_SPAN = 6;
// the map is drawn this much bigger on each side than what's shown (half of the shown width): moving the view only
// slides the drawn picture (the graphics card does that, nothing is drawn anew), and only once it would run out the
// picture is drawn again around the new view. a garden's whole svg drawn anew for every frame of following stutters
const OVERSCAN = 0.5;
// drawn again once the view moved this much of the overscan
const OVERSCAN_USED = 0.8;

// Poses come about once a second. Easing towards each new one looks like stop and go, so like the app the mower is
// played back one update interval late, at constant speed between the last two
class EasedPose {
  constructor() {
    this.samples = [];
    this.interval = 200;
  }

  // a new pose, false when it's the one there already
  push(pose, now) {
    const list = this.samples;
    if (!pose) {
      const had = list.length > 0;
      list.length = 0;
      return had;
    }
    const last = list[list.length - 1];
    if (last && last.pose.x === pose.x && last.pose.y === pose.y && last.pose.heading === pose.heading) {
      last.pose = pose;
      return false;
    }
    if (last) {
      const dt = now - last.t;
      if (Math.hypot(pose.x - last.pose.x, pose.y - last.pose.y) > JUMP || dt > 3000) list.length = 0;
      else this.interval = this.interval * 0.8 + Math.min(1500, Math.max(50, dt)) * 0.2;
    }
    list.push({t: now, pose});
    if (list.length > 10) list.shift();
    return true;
  }

  // where the mower is drawn now, and whether it's still on its way to the newest pose
  at(now) {
    const list = this.samples;
    if (!list.length) return {pose: null, moving: false};
    const newest = list[list.length - 1];
    const at = now - this.interval;
    if (list.length < 2 || at >= newest.t) return {pose: newest.pose, moving: false};
    let i = list.length - 2;
    while (i > 0 && list[i].t > at) i--;
    const a = list[i];
    const b = list[i + 1];
    const f = Math.min(1, Math.max(0, (at - a.t) / (b.t - a.t || 1)));
    return {
      pose: {
        ...newest.pose,
        x: a.pose.x + (b.pose.x - a.pose.x) * f,
        y: a.pose.y + (b.pose.y - a.pose.y) * f,
        heading: a.pose.heading + turned(b.pose.heading, a.pose.heading) * f,
      },
      moving: true,
    };
  }
}

const svgPath = (pts, digits = 3) => pts.map((p, i) => `${i ? 'L' : 'M'}${p.x.toFixed(digits)} ${(-p.y).toFixed(digits)}`).join('');

const svgNS = 'http://www.w3.org/2000/svg';

// what the mower, its planner and its pictures send is drawn only where it is numbers
const finite = (...values) => values.every((v) => typeof v === 'number' && Number.isFinite(v));
const listOf = (v) => (Array.isArray(v) ? v : []);

// sets an element's svg only when it changed: what stays as it was isn't painted again
function setSvg(el, svg) {
  if (el.svgText === svg) return false;
  el.svgText = svg;
  el.innerHTML = svg;
  return true;
}

// like setSvg, keeping the children that stayed the same: of the cut lawn only the piece that grew is painted again
function morphSvg(el, svg) {
  if (el.svgText === svg) return;
  el.svgText = svg;
  const next = document.createElementNS(svgNS, 'g');
  next.innerHTML = svg;
  morphChildren(el, next);
}

function morphChildren(el, next) {
  const olds = [...el.childNodes];
  const news = [...next.childNodes];
  news.forEach((n, i) => {
    const o = olds[i];
    if (!o) return el.appendChild(n);
    if (o.nodeType === 1 && n.nodeType === 1) {
      if (o.outerHTML === n.outerHTML) return;
      const same = o.localName === n.localName && o.attributes.length === n.attributes.length && [...n.attributes].every((a) => o.getAttribute(a.name) === a.value);
      if (same && n.firstChild) return morphChildren(o, n);
    } else if (o.nodeType === n.nodeType && o.nodeValue === n.nodeValue) {
      return;
    }
    el.replaceChild(n, o);
  });
  for (const o of olds.slice(news.length)) o.remove();
}

class MowbiteMap {
  // the map's svg in a section with its zoom buttons. world coordinates in metres, y up: drawn with y flipped,
  // every line stays as wide on screen whatever the zoom (non-scaling strokes)
  constructor(section) {
    this.section = section;
    // in layers like the app's MapView, one svg each: what changes often (the mower every frame, the track and the plan
    // with every pose, the cut lawn every few seconds) is rastered again without the garden under or over it
    const layer = (name, groups) =>
      `<svg class="svg layer ${name}" xmlns="${svgNS}" preserveAspectRatio="xMidYMid meet">${groups.map((g) => `<g class="${g}"></g>`).join('')}</svg>`;
    section.innerHTML = `
      <svg class="svg ground" xmlns="${svgNS}" preserveAspectRatio="xMidYMid meet">
        <g class="areas"></g>
      </svg>
      ${layer('lawnLayer', ['lawn'])}
      ${layer('groundOver', ['areasOver', 'docks', 'edges', 'leftovers'])}
      ${layer('dockLayer', [])}
      ${layer('live', ['plan', 'swath', 'tracks', 'tight'])}
      ${layer('mowerLayer', ['mowerBodyLayer', 'mowerIcon', 'mowerTop', 'mowerSign'])}
      ${layer('crowns', ['overLayer'])}
      ${layer('under', ['underLayer'])}
      <div class="zoomButtons">
        <button data-zoom="in" title="+">${MAP_BUTTONS.plus}</button>
        <button data-zoom="out" title="-">${MAP_BUTTONS.minus}</button>
        <button data-zoom="follow" title="⌖">${MAP_BUTTONS.locate}</button>
        <button data-zoom="fit" title="⛶">${MAP_BUTTONS.fit}</button>
      </div>`;
    this.svg = section.querySelector('svg');
    this.svgs = [...section.querySelectorAll('svg.svg')];
    this.areas = section.querySelector('.areas');
    // the cut lawn, and what lies over it of the areas (the obstacles' lawn, the life's things, stones and sky)
    this.lawn = section.querySelector('.lawn');
    this.areasOver = section.querySelector('.areasOver');
    this.docks = section.querySelector('.docks');
    // a dock that moves is drawn in a layer of its own, else the garden under it would be rastered with every frame
    this.dockSvg = section.querySelector('svg.dockLayer');
    this.dockSvg.style.display = 'none';
    this.edges = section.querySelector('.edges');
    this.tracks = section.querySelector('.tracks');
    this.planLayer = section.querySelector('.plan');
    this.leftoverLayer = section.querySelector('.leftovers');
    this.tightLayer = section.querySelector('.tight');
    // the plan to do drawn in pieces (setTodo), by their keys
    this.todoPieces = new Map();
    this.swath = section.querySelector('.swath');
    this.bodyLayer = section.querySelector('.mowerBodyLayer');
    this.mower = section.querySelector('.mowerIcon');
    this.top = section.querySelector('.mowerTop');
    this.sign = section.querySelector('.mowerSign');
    this.mowerSvg = section.querySelector('svg.mowerLayer');
    // the garden's crowns and parasols over the mower, and its outline where they hide it (the app's covers)
    this.overLayer = section.querySelector('.overLayer');
    this.underLayer = section.querySelector('.underLayer');
    this.underSvg = section.querySelector('svg.under');
    this.covers = [];
    this.body = null;
    this.points = [];
    // the track in pieces for the cut lawn (lifeInput)
    this.lifePieces = [];
    // the stretch with the blades on the strip is still growing along: its scan and its growing piece and ends
    this.stretch = null;
    // an old tablet's light card glides at fewer frames
    this.light = false;
    // the mower glides between the poses that come in, drawn every frame while it moves, in follow mode with the map
    // gliding along under it
    this.eased = new EasedPose();
    this.frame = 0;
    this.drawnAt = 0;
    this.followSpan = FOLLOW_SPAN;
    // whether the view is already the window around the mower, or still the one from before following
    this.windowed = false;
    // the svg's size, measured when it changes rather than every frame
    this.box = null;
    this.map = null;
    this.icons = {};
    this.view = null; // {x, y, w, h} in svg units (x, -y)
    this.follow = false;
    this.pose = null;
    this.emergency = false;
    // which way a side view faces, how fast the mower drives (m/s, in steps for the icons that walk), whether it's on
    // the charger and whether it's on its way to the dock, their icons show it
    this.facing = 1;
    this.speed = 0;
    this.live = false;
    this.seen = true;
    this.charging = false;
    this.awaited = false;
    // what the icons' motion was last set for (moveIcons)
    this.motion = null;
    this.onStill = () => {
      this.drawDocks();
      this.drawMower();
    };
    LESS_MOTION.addEventListener('change', this.onStill);
    this.sight = new IntersectionObserver((entries) => {
      this.seen = entries[entries.length - 1].isIntersecting;
      this.onStill();
    });
    this.sight.observe(section);
    // the app's map style: plain or garden, the pictures picked per area, keep the rectangle over a model's outline
    this.look = {style: null, looks: {}};
    this.uid = 'mb' + Math.random().toString(36).slice(2, 8);
    this.runs = []; // {blades, points: "x,y x,y", el}
    this.pointers = new Map();
    section.querySelector('.zoomButtons').addEventListener('click', (ev) => {
      const button = ev.target.closest('button');
      if (!button) return;
      const what = button.dataset.zoom;
      if (what === 'in') this.zoom(1 / 1.5);
      if (what === 'out') this.zoom(1.5);
      if (what === 'fit') this.setFollow(false), this.fit();
      if (what === 'follow') this.setFollow(!this.follow);
    });
    this.svg.addEventListener('pointerdown', (ev) => this.down(ev));
    this.svg.addEventListener('pointermove', (ev) => this.move(ev));
    this.svg.addEventListener('pointerup', (ev) => this.up(ev));
    this.svg.addEventListener('pointercancel', (ev) => this.up(ev));
    // icons that keep their size on screen have to follow when the map gets bigger or smaller
    // the pictures it draws with (setArt), and what they drew: the mower's icons by what they show, the dock's
    this.art = null;
    this.mowerIcons = new Map();
    this.dockIcon = null;
    this.areasDrawn = 0;
    this.resize = new ResizeObserver(() => this.refresh());
    this.resize.observe(section);
    this.svg.addEventListener(
      'wheel',
      (ev) => {
        ev.preventDefault();
        this.zoom(ev.deltaY > 0 ? 1.2 : 1 / 1.2, this.toWorld(ev.clientX, ev.clientY));
      },
      {passive: false},
    );
  }

  refresh() {
    // the map's own size: the svg is bigger (OVERSCAN)
    const box = this.section.getBoundingClientRect();
    this.box = {width: box.width, height: box.height};
    if (this.view) this.setView(this.view, true);
    else this.fit();
    this.wake();
  }

  destroy() {
    this.destroyed = true;
    clearTimeout(this.gardenTimer);
    clearTimeout(this.restTimer);
    this.mowerSvg.pauseAnimations();
    LESS_MOTION.removeEventListener('change', this.onStill);
    this.sight.disconnect();
    this.resize.disconnect();
    cancelAnimationFrame(this.frame);
    this.frame = 0;
  }

  // pixels per metre at the current view, the svg is fitted (meet) into its box
  get k() {
    if (!this.view || !this.box?.width) return 40;
    return Math.min(this.box.width / this.view.w, this.box.height / this.view.h);
  }

  toWorld(clientX, clientY) {
    const box = this.section.getBoundingClientRect();
    const k = this.k;
    const cx = this.view.x + this.view.w / 2 + (clientX - box.left - box.width / 2) / k;
    const cy = this.view.y + this.view.h / 2 + (clientY - box.top - box.height / 2) / k;
    return {x: cx, y: cy};
  }

  setMap(map) {
    this.map = map;
    this.drawAreas();
    if (!this.view) this.fit();
    this.drawDocks();
  }

  // the app's map style and the pictures picked for the areas (its settings), drawn again when they change
  setLook(settings) {
    const look = {
      style: settings?.mapStyle ?? null,
      looks: settings?.looks ?? {},
      // how each picture is drawn, as picked under the map (ART_API 3)
      lookVariants: settings?.lookVariants ?? {},
      lookSizes: settings?.lookSizes ?? {},
      lookTurns: settings?.lookTurns ?? {},
      lookClosed: settings?.lookClosed ?? {},
      // the ground picked under a picture (soil, mulch, turf, gravel ...)
      lookGrounds: settings?.lookGrounds ?? {},
    };
    if (JSON.stringify(look) === JSON.stringify(this.look)) return;
    this.look = look;
    this.drawAreas();
  }

  // what its icon and the dock's show, nothing without news from it (live): how fast it drives, on the charger, on its
  // way to the dock
  setDoing({live, speed, charging, awaited}) {
    const doing = {live, speed: live ? speedStep(this.speed, speed) : 0, charging: live && charging, awaited};
    if (Object.entries(doing).every(([key, value]) => this[key] === value)) return;
    Object.assign(this, doing);
    this.drawMower();
    this.drawDocks();
  }

  // an old tablet's light card and who asked their device for less motion get icons that stand still
  get still() {
    return this.light || LESS_MOTION.matches;
  }

  // the icons move by svg animations, and the browser draws every frame for them, also of a map that isn't shown or
  // scrolled out of sight: only while there's something to see and the mower tells what it does
  get moves() {
    return this.live && this.seen && !!this.box?.width && !this.still;
  }

  // a mower at rest (it charges for hours) moves only a moment. drawn: something in its layer is new
  moveIcons(drawn) {
    const idle = !this.speed && !this.pose?.blades && !this.emergency;
    const motion = this.moves ? [idle, this.charging, this.icons.mower].join('|') : 'off';
    if (motion === this.motion) {
      // what's new at rest stands at the same moment
      if (drawn && this.mowerSvg.animationsPaused()) this.restIcons();
      return;
    }
    this.motion = motion;
    clearTimeout(this.restTimer);
    if (motion === 'off') return this.restIcons();
    this.mowerSvg.setCurrentTime(0);
    this.mowerSvg.unpauseAnimations();
    if (idle) this.restTimer = setTimeout(() => this.restIcons(), REST_AFTER * 1000);
  }

  restIcons() {
    this.mowerSvg.pauseAnimations();
    this.mowerSvg.setCurrentTime(REST_AFTER);
  }

  // what the garden's life goes by besides the map (the app's LifeInput): settings.garden, the place on earth, the
  // last jobs. drawn again when one of them changes, the time every 5 minutes like the app, the mower's light at night
  // and the live cuts while it drives every 10 s (30 s on a light card)
  setLife(life) {
    const now = Date.now();
    const key = JSON.stringify([life.garden, life.datum, life.jobsAt, Math.floor(now / 300000)]);
    const moving = this.lifeParts && (this.lifeParts.growth || this.lifeDark) && life.driving;
    this.life = life;
    if (key !== this.lifeKey || (moving && now - (this.lifeAt ?? 0) > (this.light ? 30000 : 10000))) {
      this.lifeKey = key;
      this.drawAreas();
    }
  }

  // the app's pictures (BundledArt or the mower's own SandboxArt), everything drawn with them again
  setArt(art) {
    if (art === this.art) return;
    this.art = art;
    this.mowerIcons = new Map();
    this.dockIcon = null;
    this.drawAreas();
    this.drawDocks();
    this.mower.dataset.key = '';
    this.drawMower();
  }

  // the areas as the app draws them: biggest first, plain in their colors or in the garden style as lawn in stripes
  // along its mowing direction, ways and obstacles as their pictures. with the mower's sizes the real edges too: the
  // outlines are the middle of the mower, its body reaches half its width further
  drawAreas() {
    const map = this.map;
    if (!map) {
      for (const el of [this.areas, this.lawn, this.areasOver, this.edges]) setSvg(el, '');
      return;
    }
    const size = (a) => Math.abs((a.outline ?? []).reduce((sum, p, i, o) => sum + p.x * o[(i + 1) % o.length].y - o[(i + 1) % o.length].x * p.y, 0));
    const areas = [...(map.areas ?? [])].sort((a, b) => size(b) - size(a));
    // the areas are drawn in the app's own units: its 400 wide square with the whole map fitted in 20 from the edge.
    // the garden's pictures and textures have sizes in those units, and their stripes start at its corner
    const all = (map.areas ?? []).flatMap((a) => a.outline ?? []);
    const xs = all.map((p) => p.x);
    const ys = all.map((p) => p.y);
    const [minX, maxX, minY, maxY] = all.length ? [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)] : [0, 1, 0, 1];
    const m = Math.min(360 / (maxX - minX || 1), 360 / (maxY - minY || 1));
    const padX = 20 + (360 - (maxX - minX) * m) / 2;
    const padY = 20 + (360 - (maxY - minY) * m) / 2;
    const app = (p) => `${((p.x - minX) * m + padX).toFixed(2)},${(400 - ((p.y - minY) * m + padY)).toFixed(2)}`;
    const toMap = `translate(${minX - padX / m} ${-minY - (400 - padY) / m}) scale(${1 / m})`;
    const garden = this.look.style === 'garden';
    const uid = this.uid;
    // quiet: the garden's still being worked out, only its outlines faintly, not the plain map that looks like another
    const draw = (art, quiet = false) => {
      this.svg.classList.toggle('quiet', quiet);
      const fills = art?.fills ?? {};
      const things = art?.things ?? {};
      // with the garden's life: its long grass on the active lawns, its things (with their shadows) instead of the
      // areas' own, its stones instead of the real edges' line
      const life = art?.life;
      const drawn = areas.map((area) => {
        const p = area.properties ?? {};
        const cls = [
          {nav: 'navArea', obstacle: 'obstacleArea', decor: 'decorArea', mow: 'mowArea'}[p.type] ?? 'draftArea',
          p.active === false ? 'inactive' : '',
          p.mowable === false ? 'skipMowing' : '',
        ]
          .filter(Boolean)
          .join(' ');
        const long = life?.long && p.type === 'mow' && p.active !== false && p.mowable !== false;
        const name = long ? 'long' : fills[area.id];
        const fill = garden && name ? ` style="fill:url(#${uid}${name});fill-opacity:1"` : '';
        // a pin is only its picture, its square would leave a speck
        let out = isPin(area) ? '' : `<polygon class="${cls}" points="${(area.outline ?? []).map(app).join(' ')}"${fill}/>`;
        if (garden && !life && things[area.id]) out += things[area.id];
        return out;
      });
      const edges = art?.edges;
      const isGarden = garden && !!art;
      // the garden's colors on every layer, its paving under the ground
      for (const svg of this.svgs) svg.classList.toggle('garden', isGarden);
      // the page shows a little through the garden's paving, like in the app
      this.section.classList.toggle('gardenMap', isGarden);
      // the real edges in metres (the card's own loop) or in the 400 square (the app's garden)
      const inGrid = (svg) => (art?.grid ? `<g transform="${toMap}">${svg}</g>` : svg);
      // each part only where it changed: the life comes again every few seconds while the mower drives, mostly with
      // only the cut lawn grown a little
      setSvg(
        this.areas,
        (edges?.outside ? inGrid(`<path class="realGrass" d="${edges.outside}"/>`) : '') +
          `<g transform="${toMap}">${garden ? (art?.defs ?? '') + (life?.defs ?? '') : ''}${drawn.join('')}</g>`,
      );
      morphSvg(this.lawn, life?.lawn ? `<g transform="${toMap}">${life.lawn}</g>` : '');
      setSvg(
        this.areasOver,
        (edges?.obstacles ? inGrid(`<path class="realGrass" d="${edges.obstacles}"/>`) : '') +
          (life ? `<g transform="${toMap}">${life.things}${life.stones}${life.sky}</g>` : ''),
      );
      setSvg(this.edges, edges?.line && !life?.stones ? inGrid(`<path class="realEdge" d="${edges.line}"/>`) : '');
      // crowns and parasols over the mower (the life's canopies with it on), and where they hide it in metres
      const over = life ? (life.canopies ?? '') : garden ? Object.values(art?.over ?? {}).join('') : '';
      setSvg(this.overLayer, over ? `<g transform="${toMap}">${over}</g>` : '');
      const covers = garden ? ((life ? life.covers : art?.covers) ?? []) : [];
      const inMap = (x, y) => ({x: minX + (x - padX) / m, y: -(minY + (400 - y - padY) / m)});
      this.covers = covers.map((c) => ({...inMap(c.cx, c.cy), r: c.r / m, pts: c.pts?.map(([x, y]) => inMap(x, y))}));
      setSvg(
        this.underLayer,
        this.covers.length
          ? `<defs><mask id="${uid}under" maskUnits="userSpaceOnUse" x="-10000" y="-10000" width="20000" height="20000">` +
            this.covers
              .map((c) =>
                c.pts
                  ? `<polygon points="${c.pts.map((p) => `${p.x},${p.y}`).join(' ')}" fill="#fff"/>`
                  : `<circle cx="${c.x}" cy="${c.y}" r="${c.r}" fill="#fff"/>`,
              )
              .join('') +
            `</mask></defs><g mask="url(#${uid}under)" class="mowerUnder"><polygon class="mowerUnderBody"/></g>`
          : '',
      );
      this.drawMower();
      const growth = !!life?.parts?.growth;
      if (growth !== !!this.lifeGrowth) {
        this.lifeGrowth = growth;
        this.drawSwath();
      }
    };
    // the plain areas right away (only faintly while a garden is on its way), the garden and the real edges once the
    // pictures worked them out
    const turn = ++this.areasDrawn;
    const waiting = garden && !this.gardenDrawn;
    if (!this.areas.firstChild || (waiting && !this.svg.classList.contains('quiet'))) draw(null, waiting);
    if (!this.art) return garden ? undefined : draw(null);
    if (!garden && !this.body) return draw(null);
    const fit = {minX, minY, m, padX, padY};
    const life = this.lifeInput(garden, fit);
    this.lifeAt = Date.now();
    const current = () => turn === this.areasDrawn && !this.destroyed;
    const show = (art, lifeArt) => {
      this.lifeParts = lifeArt?.parts ?? null;
      this.lifeDark = !!lifeArt?.sky;
      this.gardenDrawn = garden;
      draw(swapUid({...art, life: lifeArt}, uid));
    };
    const input = {...this.look, areas: map.areas ?? [], body: this.body, garden, uid: GARDEN_UID, fit};
    const pictures = this.art;
    // the map, the look, the pictures and the mower's body come one after the other when a card starts: worked out
    // once they're all there
    clearTimeout(this.gardenTimer);
    this.gardenTimer = setTimeout(() => this.workGarden(pictures, input, life, current, show, draw), GARDEN_SETTLE);
  }

  async workGarden(pictures, input, life, current, show, draw) {
    try {
      const {key, areas: worked} = gardenAreas(pictures, input);
      const art = await worked;
      if (!current()) return;
      if (!life) return show(art, null);
      // the garden's life changes with the day: the last one kept right away on a new page, worked
      // out anew after it
      if (!this.gardenDrawn) {
        const kept = keptArt('life', await gardenGet(`life:${key}`));
        if (kept && current()) show(art, kept);
      }
      const lifeArt = await pictures.call('life', {...life, uid: GARDEN_UID}).catch(() => null);
      if (!current()) return;
      // kept for the next page, while the mower drives once a minute
      if (lifeArt && Date.now() - (this.lifeKeptAt ?? 0) > LIFE_KEEP_EVERY) {
        this.lifeKeptAt = Date.now();
        void gardenPut(`life:${key}`, lifeArt);
      }
      show(art, lifeArt);
    } catch {
      if (current()) draw(null);
    }
  }

  // the garden's life's input, null when none of it is on (or the pictures don't know it, they answer null then)
  lifeInput(garden, fit) {
    const life = this.life;
    const parts = life?.garden;
    if (!garden || !parts || !Object.values(parts).some((on) => on === true)) return null;
    // the live track in pieces of {x, y, b} like the app's, only for the cuts. a full piece stays the same array, the
    // pictures keep what they worked out for it and only the growing one is worked out again
    const track = parts.growth ? this.lifePieces : [];
    if (parts.growth) {
      const count = Math.ceil(this.points.length / LIFE_PIECE);
      track.length = Math.min(track.length, count);
      for (let n = 0; n < count; n++) {
        if (track[n]?.length === LIFE_PIECE + 1) continue;
        track[n] = this.points.slice(n * LIFE_PIECE, (n + 1) * LIFE_PIECE + 1);
      }
    }
    return {
      areas: this.map.areas ?? [],
      garden: parts,
      looks: this.look.looks,
      lookVariants: this.look.lookVariants,
      lookSizes: this.look.lookSizes,
      lookTurns: this.look.lookTurns,
      lookClosed: this.look.lookClosed,
      lookGrounds: this.look.lookGrounds,
      body: this.body,
      fit,
      uid: this.uid,
      now: Date.now(),
      datum: life.datum ?? undefined,
      mower: this.pose ? {x: this.pose.x, y: this.pose.y} : undefined,
      jobs: parts.growth ? (life.jobs ?? []) : [],
      track,
    };
  }

  setIcons(icons) {
    this.icons = icons ?? {};
    this.drawDocks();
    this.drawMower();
  }

  // the track: runs of points with the blades on (solid) or off (dashed), new points appended to the last run
  setTrack(update) {
    if (!update) return;
    if (update.reset) {
      this.tracks.innerHTML = '';
      this.runs = [];
      this.points = [];
      this.lifePieces = [];
    }
    const added = this.points.length;
    for (const [x, y, blades] of update.points) this.points.push({x, y, b: !!blades});
    const touched = new Set();
    for (const [x, y, blades] of update.points) {
      let run = this.runs[this.runs.length - 1];
      const point = `${x},${-y}`;
      if (!run || run.blades !== !!blades || run.points.length >= TRACK_CHUNK) {
        const el = document.createElementNS(svgNS, 'polyline');
        el.setAttribute('class', blades ? 'track' : 'transit');
        // the new run starts where the last one ended, so the line doesn't break
        const start = run ? run.points[run.points.length - 1] : null;
        run = {blades: !!blades, points: start ? [start] : [], el};
        this.runs.push(run);
        this.tracks.appendChild(el);
      }
      run.points.push(point);
      touched.add(run);
    }
    for (const run of touched) run.el.setAttribute('points', run.points.join(' '));
    if (update.reset) this.drawSwath();
    else this.growSwath(added);
  }

  // what's still to do of the area being mowed, from the app's plan progress (a list of point lists). in pieces of
  // TODO_PIECE points counted from the end of each path (and the paths from the last, like the app): while the mower
  // drives only the piece it's on changes, one path of all of it was rastered again with every pose
  setTodo(todo) {
    const paths = (todo ?? []).filter((p) => p.length > 1);
    const pieces = new Map();
    paths.forEach((pts, i) => {
      for (let n = 0, end = pts.length; end > 1; n++, end -= TODO_PIECE) pieces.set(`${paths.length - i}:${n}`, [pts, Math.max(0, end - TODO_PIECE - 1), end]);
    });
    for (const [key, el] of this.todoPieces) {
      if (pieces.has(key)) continue;
      el.remove();
      this.todoPieces.delete(key);
    }
    for (const [key, [pts, from, to]] of pieces) {
      let el = this.todoPieces.get(key);
      if (!el) {
        el = document.createElementNS(svgNS, 'path');
        el.setAttribute('class', 'planTodo');
        this.planLayer.appendChild(el);
        this.todoPieces.set(key, el);
      }
      // the same ends and as many points: the piece as it was (it comes again with every update)
      const [a, b] = [pts[from], pts[to - 1]];
      const ends = `${to - from}|${a.x},${a.y}|${b.x},${b.y}`;
      if (el.dataset.ends === ends) continue;
      el.dataset.ends = ends;
      el.setAttribute('d', svgPath(pts.slice(from, to), 2));
    }
  }

  // what the last job left uncut, as the planner found it
  setLeftovers(paths) {
    this.leftoverLayer.textContent = '';
    for (const path of listOf(paths)) {
      const points = listOf(path).filter((p) => finite(p?.[0], p?.[1]));
      const el = document.createElementNS(svgNS, 'polyline');
      el.setAttribute('class', 'leftover');
      el.setAttribute('points', points.map(([x, y]) => `${x},${-y}`).join(' '));
      this.leftoverLayer.appendChild(el);
    }
  }

  // where the body came too close to an edge in the last job
  setTight(places) {
    this.tightLayer.textContent = '';
    for (const place of listOf(places)) {
      if (!finite(place?.[0], place?.[1])) continue;
      const el = document.createElementNS(svgNS, 'circle');
      el.setAttribute('class', 'tightPlace');
      el.setAttribute('cx', place[0]);
      el.setAttribute('cy', -place[1]);
      el.setAttribute('r', '0.06');
      this.tightLayer.appendChild(el);
    }
  }

  // the mower's sizes, from the app or the integration, null without them
  setBody(body) {
    if (JSON.stringify(body) === JSON.stringify(this.body)) return;
    this.body = body;
    this.drawAreas();
    this.drawSwath();
    this.drawDocks();
    this.drawMower();
  }

  setLight(light) {
    if (light === this.light) return;
    this.light = light;
    this.onStill();
  }

  // the strip anew, along the whole track
  drawSwath() {
    this.swath.innerHTML = '';
    this.stretch = null;
    if (this.body?.blade) this.swath.setAttribute('stroke-width', this.body.blade);
    this.growSwath(0);
  }

  // the strip along the track's points from start on. a finished piece is added once, only the growing piece and the
  // blade's round ends are drawn again
  growSwath(start) {
    const body = this.body;
    // the garden's growth draws the cut lawn itself, the app leaves the blade's strip out then
    if (!body?.blade || this.lifeGrowth) return;
    for (let i = start; i < this.points.length; i++) {
      const p = this.points[i];
      if (!p.b) {
        if (this.stretch) this.flushSwath();
        this.stretch = null;
        continue;
      }
      if (!this.stretch) {
        const open = document.createElementNS(svgNS, 'path');
        const ends = document.createElementNS(svgNS, 'path');
        ends.setAttribute('class', 'swathEnd');
        this.swath.append(open, ends);
        this.stretch = {scan: new SwathScan(body), done: 0, open, ends};
      }
      this.stretch.scan.push(p);
    }
    if (this.stretch) this.flushSwath();
  }

  flushSwath() {
    const stretch = this.stretch;
    const {scan, open, ends} = stretch;
    while (stretch.done < scan.pieces.length) {
      const el = document.createElementNS(svgNS, 'path');
      el.setAttribute('d', svgPath(scan.pieces[stretch.done++]));
      this.swath.insertBefore(el, open);
    }
    const growing = scan.piece.length > 1 ? scan.piece : null;
    if (growing) open.setAttribute('d', svgPath(growing));
    else open.removeAttribute('d');
    // where the blade started and where it is or stopped, the strip is round
    const first = scan.pieces[0] ?? growing;
    const last = growing ?? scan.pieces[scan.pieces.length - 1];
    if (first && last) {
      const r = this.body.blade / 2;
      ends.setAttribute(
        'd',
        `${svgPath(swathEnd(first[1], first[0], r))}Z${svgPath(swathEnd(last[last.length - 2], last[last.length - 1], r))}Z`,
      );
    } else {
      ends.removeAttribute('d');
    }
  }

  setPose(pose, emergency) {
    const moved = this.eased.push(pose, performance.now());
    if (moved || emergency !== this.emergency || (pose && !this.pose)) {
      this.emergency = emergency;
      this.wake();
    }
  }

  wake() {
    if (!this.frame) this.frame = requestAnimationFrame((now) => this.tick(now));
  }

  // one frame: the mower where it is on its way, and the view along with it in follow mode
  tick(now) {
    this.frame = 0;
    // a hidden map draws nothing, it catches up when it shows again
    if (!this.box?.width) return;
    const {pose, moving} = this.eased.at(now);
    // the mower is slow: drawn only once it moved a pixel on screen, most frames would draw it where it already is.
    // on an old tablet's light card at most 12 times a second
    const last = this.pose;
    let draw = true;
    if (moving && last && pose) {
      const k = this.k;
      const step = Math.max(Math.hypot(pose.x - last.x, pose.y - last.y) * k, Math.abs(turned(pose.heading, last.heading)) * 0.3 * k);
      draw = step >= 1 && (!this.light || now - this.drawnAt >= 80);
    }
    if (draw) {
      this.drawnAt = now;
      this.pose = pose;
      this.drawMower();
      if (this.follow && pose) this.followMower(this.light);
    }
    if (moving) this.wake();
  }

  setFollow(on) {
    this.follow = on;
    this.windowed = false;
    this.section.querySelector('[data-zoom="follow"]').classList.toggle('on', on);
    if (on && this.pose) this.followMower();
  }

  // like the app: the mower in the middle of a window a few metres wide, as big as it was zoomed to the last time.
  // lazy (an old tablet's light card): moving the view repaints the whole map, so it only moves, in one step, once
  // the mower is well off the middle, and puts it a little behind the middle so it has room ahead
  followMower(lazy = false) {
    if (!this.view) return;
    const v = this.view;
    const w = this.windowed ? v.w : this.followSpan;
    const h = this.windowed ? v.h : this.followSpan;
    const x = this.pose.x;
    const y = -this.pose.y;
    if (lazy && this.windowed) {
      const dx = x - (v.x + v.w / 2);
      const dy = y - (v.y + v.h / 2);
      if (Math.abs(dx) < w * 0.3 && Math.abs(dy) < h * 0.3) return;
      // ahead in the direction it drives (svg y points down)
      const ahead = Math.min(w, h) * 0.2;
      const hx = Math.cos(this.pose.heading) * ahead;
      const hy = -Math.sin(this.pose.heading) * ahead;
      this.setView({x: x + hx - w / 2, y: y + hy - h / 2, w, h});
      return;
    }
    this.windowed = true;
    this.setView({x: x - w / 2, y: y - h / 2, w, h});
  }

  fit() {
    const xs = [];
    const ys = [];
    for (const area of this.map?.areas ?? []) for (const c of area.outline ?? []) xs.push(c.x), ys.push(-c.y);
    for (const d of this.map?.docking_stations ?? []) xs.push(d.position.x), ys.push(-d.position.y);
    if (this.pose) xs.push(this.pose.x), ys.push(-this.pose.y);
    if (!xs.length) return;
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const minY = Math.min(...ys);
    const maxY = Math.max(...ys);
    const pad = Math.max(maxX - minX, maxY - minY, 2) * 0.06;
    this.setView({x: minX - pad, y: minY - pad, w: maxX - minX + 2 * pad, h: maxY - minY + 2 * pad});
  }

  center(x, y) {
    if (!this.view) return;
    this.setView({...this.view, x: x - this.view.w / 2, y: y - this.view.h / 2});
  }

  zoom(factor, at) {
    if (!this.view) return;
    const v = this.view;
    // following, it zooms around the mower, and the next time it follows it's that close again
    const following = this.follow && this.pose && this.windowed;
    if (following) at = {x: this.pose.x, y: -this.pose.y};
    const cx = at ? at.x : v.x + v.w / 2;
    const cy = at ? at.y : v.y + v.h / 2;
    const w = Math.min(Math.max(v.w * factor, 0.5), 2000);
    const h = (v.h * w) / v.w;
    this.setView({x: cx - ((cx - v.x) * w) / v.w, y: cy - ((cy - v.y) * h) / v.h, w, h});
    if (following) this.followSpan = Math.min(w, h);
  }

  // the view shown: the svg is drawn around it with OVERSCAN, a view that only moved slides the drawn svg along
  setView(view, resized = false) {
    const zoomed = resized || !this.view || view.w !== this.view.w || view.h !== this.view.h;
    this.view = view;
    const drawn = this.drawn;
    const dx = drawn ? drawn.x + drawn.w / 2 - (view.x + view.w / 2) : 0;
    const dy = drawn ? drawn.y + drawn.h / 2 - (view.y + view.h / 2) : 0;
    if (zoomed || !drawn || Math.abs(dx) > view.w * OVERSCAN * OVERSCAN_USED || Math.abs(dy) > view.h * OVERSCAN * OVERSCAN_USED) {
      const grow = 1 + 2 * OVERSCAN;
      this.drawn = {x: view.x - view.w * OVERSCAN, y: view.y - view.h * OVERSCAN, w: view.w * grow, h: view.h * grow};
      for (const svg of this.svgs) {
        svg.setAttribute('viewBox', `${this.drawn.x} ${this.drawn.y} ${this.drawn.w} ${this.drawn.h}`);
        svg.style.transform = '';
      }
    } else {
      const k = this.k;
      const slid = `translate(${(dx * k).toFixed(1)}px, ${(dy * k).toFixed(1)}px)`;
      for (const svg of this.svgs) svg.style.transform = slid;
    }
    // icons that keep their size on screen follow the zoom, moving the view leaves them as they are
    if (zoomed) {
      this.drawDocks();
      this.drawMower();
    }
  }

  drawDocks() {
    if (!this.view) return;
    const k = this.k;
    // it moves while the mower is on its way to it
    const awaited = this.awaited && this.moves;
    const key = `${this.icons.dock ?? ''}|${awaited}`;
    if (this.art && this.dockIcon?.asked !== key) {
      // the one drawn stays until the other came
      this.dockIcon = {...this.dockIcon, asked: key};
      this.art
        .call('dock', this.icons.dock ?? '', {awaited})
        .then((icon) => {
          if (this.dockIcon?.asked !== key) return;
          this.dockIcon = {asked: key, awaited, ...icon};
          this.drawDocks();
        })
        .catch(() => {});
    }
    const moves = !!this.dockIcon?.awaited;
    if (moves !== (this.docks.parentNode === this.dockSvg)) {
      if (moves) this.dockSvg.appendChild(this.docks);
      else this.edges.before(this.docks);
      this.dockSvg.style.display = moves ? '' : 'none';
    }
    const icon = this.dockIcon?.svg !== undefined ? this.dockIcon : FALLBACK_DOCK;
    const size = this.icons.dockSize ?? 1;
    const drawn = icon.svg ?? icon.draw();
    const real = cleanStation(icon.real);
    const places = [];
    for (const station of listOf(this.map?.docking_stations)) {
      const at = station?.position;
      const heading = station?.heading ?? 0;
      if (!finite(at?.x, at?.y, heading)) continue;
      let transform = `translate(${at.x} ${-at.y}) scale(${(ICON_PX * size) / k})`;
      if (real) {
        // a real station at its real size under the docked mower, its pins at the mower's front or behind a mower that
        // backs in (as big as the other icons at least). the station's heading is the way onto the contacts either way
        const {length} = real;
        const ahead = real.behind ?? (this.body?.front ?? 0.43) + real.pins - length / 2;
        const x = at.x + Math.cos(heading) * ahead;
        const y = at.y + Math.sin(heading) * ahead;
        const half = Math.max(length / 2, (ICON_PX * size) / k);
        transform = `translate(${x} ${-y}) rotate(${(-heading * 180) / Math.PI}) scale(${half})`;
      }
      places.push(transform);
    }
    // only their places change with the zoom
    setSvg(this.docks, places.map(() => `<g class="dock">${drawn}</g>`).join(''));
    places.forEach((transform, i) => this.docks.children[i].setAttribute('transform', transform));
  }

  drawMower() {
    const pose = this.pose;
    if (!pose || !this.view) {
      if (this.mower.firstChild) this.mower.innerHTML = '';
      this.mower.dataset.key = this.mower.dataset.icon = '';
      setSvg(this.sign, '');
      if (this.bodyLayer.firstChild) this.bodyLayer.innerHTML = '';
      this.underSvg.style.display = 'none';
      this.drawBlade(null);
      return;
    }
    const k = this.k;
    const body = this.body;
    // the icon's kind (fit, side, upright) is known once one of its drawings came
    const known = this.mowerIcons.get(this.icons.mower ?? '');
    const icon = known?.meta ?? FALLBACK_MOWER;
    const shape = body ? bodyShape(body, pose.x, pose.y, pose.heading) : null;
    // which way a side view faces: it only turns once the mower clearly heads the other way, so it doesn't flicker
    // while the mower drives up or down the map
    const across = Math.cos(pose.heading);
    if (across > 0.3) this.facing = 1;
    else if (across < -0.3) this.facing = -1;
    // svg y points down, so the map's ccw heading becomes a cw rotation
    const deg = (-pose.heading * 180) / Math.PI;

    // its outline where a crown or a parasol hides it, only while it's near one (within its length and a metre): the
    // layer isn't rastered again for every frame the mower drives elsewhere
    const under = this.underLayer.querySelector('.mowerUnderBody');
    const reach = (body ? Math.max(body.front + body.rear, body.width) : MOWER_SIZE) + 1;
    const near =
      !!(under && shape) &&
      this.covers.some((c) =>
        c.pts
          ? pose.x > Math.min(...c.pts.map((q) => q.x)) - reach &&
            pose.x < Math.max(...c.pts.map((q) => q.x)) + reach &&
            -pose.y > Math.min(...c.pts.map((q) => q.y)) - reach &&
            -pose.y < Math.max(...c.pts.map((q) => q.y)) + reach
          : Math.hypot(c.x - pose.x, c.y + pose.y) < c.r + reach,
      );
    if (this.underSvg.style.display !== (near ? '' : 'none')) this.underSvg.style.display = near ? '' : 'none';
    if (near) under.setAttribute('points', shape.corners.map((c) => `${c.x},${-c.y}`).join(' '));
    // the body as it really is, under the icon
    if (shape) {
      if (!this.bodyLayer.firstElementChild) this.bodyLayer.innerHTML = '<polygon class="mowerBody"/>';
      this.bodyLayer.firstElementChild.setAttribute('points', shape.corners.map((c) => `${c.x},${-c.y}`).join(' '));
    } else if (this.bodyLayer.firstChild) {
      this.bodyLayer.innerHTML = '';
    }

    // the same size on screen as the dock, or its real size (never smaller than a few pixels) in the middle of the body
    // with the sizes set. a real mower from above lies exactly on its body then
    const fit = finite(icon.fit) ? icon.fit : null;
    const real = this.icons.mowerRealSize ? shape : null;
    const onBody = !!(fit && real);
    const realSize = real ? (body.front + body.rear) / 2 : MOWER_SIZE;
    const base = this.icons.mowerRealSize ? Math.max(realSize, 7 / k) : ICON_PX / k;
    const size = base * (real ? 1 : (this.icons.mowerSize ?? 1));
    const at = real ? real.middle : pose;
    const {emergency, charging} = this;
    // one that stands still looks the same at any speed
    const speed = this.still && this.speed ? 0.3 : this.speed;
    // how long it is on screen: a small one is drawn simpler, in steps, so zooming doesn't draw it again all the time
    const px = Math.min(100, Math.floor((2 * size * k) / 20) * 20);
    const look = {speed, emergency, blades: !!pose.blades, charging, px};
    const drawing = this.mowerDrawing(look);
    const kind = `${this.icons.mower}|${onBody}`;
    const key = `${kind}|${JSON.stringify(look)}|${drawing ? 'art' : ''}`;
    // while a drawing is asked the one there stays
    const fresh = this.mower.dataset.key !== key && (drawing || this.mower.dataset.icon !== kind);
    if (fresh) {
      const drawn = drawing?.svg ?? FALLBACK_MOWER.draw();
      // a side view heading left would stand on its head, mirrored it keeps its feet on the ground, a figure only
      // looks left or right: turned by css, so it turns around instead of flipping over at once
      const inner = onBody ? drawn : fit ? `<g transform="scale(1 ${fit})">${drawn}</g>` : drawn;
      this.mower.innerHTML = `<g class="mower"><g class="turn">${inner}</g></g>`;
      this.mower.dataset.key = key;
      this.mower.dataset.icon = drawing ? kind : '';
    }
    // a figure on the charger looks away from the sign beside it
    const turn = onBody || !icon.side ? '' : icon.upright ? `scaleX(${charging ? 1 : this.facing})` : `scaleY(${this.facing})`;
    const turnEl = this.mower.firstElementChild.firstElementChild;
    if (turnEl.style.transform !== turn) turnEl.style.transform = turn;
    // a figure isn't turned with the heading at all, it stands upright at the mower
    const place = `translate(${at.x} ${-at.y})`;
    const turned = icon.upright && !onBody ? '' : ` rotate(${deg})`;
    const wide = onBody ? ` ${(size * body.width) / 2 / realSize}` : '';
    this.mower.firstElementChild.setAttribute('transform', `${place}${turned} scale(${size}${wide})`);
    this.drawBlade(shape, k);
    // beside a mower on the charger, never turned with it. the one there stays while a drawing is asked
    const sign = charging && !emergency ? drawing?.sign : '';
    const signed = sign !== undefined && setSvg(this.sign, sign && `<g class="mower">${sign}</g>`);
    this.sign.firstElementChild?.setAttribute('transform', `${place} scale(${size})`);
    this.moveIcons(fresh || signed);
  }

  // the mower's icon and the sign beside it as the pictures draw them for how it looks now, asked once and kept. null
  // while it's being asked, it's drawn again when it came
  mowerDrawing(o) {
    if (!this.art) return null;
    const look = JSON.stringify(o);
    const key = this.icons.mower ?? '';
    let icon = this.mowerIcons.get(key);
    if (!icon) this.mowerIcons.set(key, (icon = {meta: null, drawings: new Map()}));
    if (icon.drawings.has(look)) return icon.drawings.get(look);
    icon.drawings.set(look, null);
    this.art
      .call('mower', key, o)
      .then((drawn) => {
        icon.meta = {fit: finite(drawn.fit) ? drawn.fit : null, side: !!drawn.side, upright: !!drawn.upright};
        icon.drawings.set(look, {svg: drawn.svg, sign: drawn.sign});
        this.drawMower();
      })
      .catch(() => icon.drawings.delete(look));
    return null;
  }

  // over the icon: the blade where it sits under the mower, filled while it's on, and the point OpenMower follows
  drawBlade(shape, k) {
    const top = this.top;
    if (!shape) {
      if (top.firstChild) top.innerHTML = '';
      top.dataset.key = '';
      return;
    }
    const r = this.body.blade / 2;
    const key = `${r}`;
    if (top.dataset.key !== key) {
      top.dataset.key = key;
      top.innerHTML =
        (r > 0
          ? `<g class="mowerBladeAt"><circle class="mowerBlade" r="${r}"/></g>`
          : '') + '<circle class="mowerAxle"/>';
    }
    const at = top.firstElementChild.classList.contains('mowerBladeAt') ? top.firstElementChild : null;
    if (at) {
      at.setAttribute('transform', `translate(${shape.blade.x} ${-shape.blade.y})`);
      at.firstElementChild.classList.toggle('on', !!this.pose.blades);
    }
    const axle = top.lastElementChild;
    axle.setAttribute('cx', this.pose.x);
    axle.setAttribute('cy', -this.pose.y);
    axle.setAttribute('r', 1.5 / k);
  }

  // dragging moves the map, two fingers zoom it
  down(ev) {
    this.svg.setPointerCapture(ev.pointerId);
    this.pointers.set(ev.pointerId, {x: ev.clientX, y: ev.clientY});
    this.svg.classList.add('dragging');
  }

  move(ev) {
    const last = this.pointers.get(ev.pointerId);
    if (!last || !this.view) return;
    const now = {x: ev.clientX, y: ev.clientY};
    if (this.pointers.size === 1) {
      const k = this.k;
      this.setFollow(false);
      this.setView({...this.view, x: this.view.x - (now.x - last.x) / k, y: this.view.y - (now.y - last.y) / k});
    } else if (this.pointers.size === 2) {
      const other = [...this.pointers.entries()].find(([id]) => id !== ev.pointerId)?.[1];
      if (other) {
        const before = Math.hypot(last.x - other.x, last.y - other.y);
        const after = Math.hypot(now.x - other.x, now.y - other.y);
        if (before > 0 && after > 0) this.zoom(before / after, this.toWorld((now.x + other.x) / 2, (now.y + other.y) / 2));
      }
    }
    this.pointers.set(ev.pointerId, now);
  }

  up(ev) {
    this.pointers.delete(ev.pointerId);
    if (!this.pointers.size) this.svg.classList.remove('dragging');
  }
}

// the app's own logic for the dashboard (mowbite-app.js, built from MowBite by scripts/build-art.mjs): one copy per
// mower, it keeps what it asked (the day's events, the schedule) like the app does for the mower it shows
const appModules = new Map();
function loadApp(entity) {
  if (!appModules.has(entity)) {
    const search = new URL(import.meta.url).search;
    const url = new URL(`mowbite-app.js${search}${search ? '&' : '?'}mower=${encodeURIComponent(entity)}`, import.meta.url);
    appModules.set(
      entity,
      import(url.href).catch((err) => {
        console.warn('MowBite card: the dashboard logic is missing', err);
        appModules.delete(entity);
        return null;
      }),
    );
  }
  return appModules.get(entity);
}

// how many runs the dashboard can show (six finished and one under way), and how many earlier days are looked
// through for them (the app's useRecentRuns)
const LATEST = 7;
const LATEST_DAYS = 7;
// the start the schedule left out, closed on this device, by its time
const MISSED_SEEN_KEY = 'mowbite-scheduleMissedSeen';

// What the dashboard asks the mower and the app, the way the app's dashboard does: the day's runs (again every 30 s
// and right away when the state changes), why an emergency stop is on, the wifi, the schedule and its log,
// maintenance due, and how far the mower got with the area it mows
class Dashboard {
  constructor(card, app) {
    this.card = card;
    this.app = app;
    this.timers = [];
    this.recent = null;
    this.wifi = undefined;
    this.schedule = null;
    this.log = [];
    this.due = [];
    this.reasons = null;
    this.methods = null;
    this.state = undefined;
    this.emergency = false;
    this.plan = null;
    this.asking = null;
    this.leftoverRun = null;
    // its mower's, also for what the app's code still asks after another mower was picked
    const entity = card._config.entity;
    app.setTransport({rpc: (method, params, timeout) => card._rpc(method, params, timeout, entity), get: (path) => card._get(path, entity)});
    app.setLanguage(card._lang);
    const every = (f, ms) => {
      f();
      this.timers.push(setInterval(f, ms));
    };
    every(() => this.loadRuns(), 30000);
    every(() => this.loadWifi(), 30000);
    every(() => this.loadLog(), 60000);
    every(() => this.loadSchedule(), 10 * 60000);
    every(() => this.loadDue(), 10 * 60000);
    every(() => this.card._update(), 10000);
    void this.loadMethods();
  }

  stop() {
    this.stopped = true;
    for (const t of this.timers) clearInterval(t);
    clearInterval(this.reasonTimer);
  }

  changed() {
    if (!this.stopped) this.card._update();
  }

  // what the garden's life goes by (settings.garden on in the garden style): the last 5 jobs for the lawn's growth,
  // asked again after each job and every half hour
  life(settings, datum, driving) {
    if (settings?.mapStyle !== 'garden' || !settings.garden) return {garden: null};
    // a mower's pictures from before MowBite 1.5.0-preview.40 still draw the season and its weather on the lawn
    const {season: _, ...garden} = settings.garden;
    const now = Date.now();
    if (garden.growth && !this.jobsAsking && (!this.jobsAt || now - this.jobsAt > 30 * 60000 || (this.wasDriving && !driving))) {
      void this.loadJobs();
    }
    this.wasDriving = driving;
    return {garden, datum, jobs: this.jobs ?? [], jobsAt: this.jobsAt};
  }

  // the last five jobs' tracks like the app's (position.history.list, newest first, a resumed job only once)
  async loadJobs() {
    this.jobsAsking = true;
    try {
      const list = (await this.card._rpc('position.history.list', {})) ?? [];
      const jobs = [];
      for (const job of list.filter((j, i) => list.findIndex((k) => k.job_id === j.job_id) === i).slice(0, 5)) {
        const history = await this.card._rpc('position.history', {job_id: job.job_id}, 20000).catch(() => null);
        jobs.push({job_id: job.job_id, timestamp: job.timestamp, segments: history?.segments ?? []});
      }
      this.jobs = jobs;
    } catch {
      // an OpenMower without the position history: no growth from it
      this.jobs = [];
    }
    this.jobsAsking = false;
    this.jobsAt = Date.now();
    this.changed();
  }

  // the rpcs the mower has: the leftovers only with the MowBite Planner
  async loadMethods() {
    this.methods = await this.app.rpcMethods().catch(() => null);
    this.changed();
  }

  // the state changed: there's something new in the history, it's asked again right away (forgetToday)
  setState(state, emergency) {
    if (state !== this.state) {
      const first = this.state === undefined;
      this.state = state;
      if (!first) {
        this.app.history.forgetToday();
        void this.loadRuns();
      }
    }
    if (emergency !== this.emergency) {
      this.emergency = emergency;
      this.reasons = null;
      clearInterval(this.reasonTimer);
      if (emergency) {
        // why it's on, from the ros log: when it comes on and every half minute while it lasts
        const ask = () =>
          void this.app.roslog
            .rosLogAround(Date.now() / 1000, 12 * 3600, 60)
            .then((lines) => {
              if (this.emergency) this.reasons = this.app.roslog.emergencyReasons(lines);
              this.changed();
            })
            .catch(() => {});
        ask();
        this.reasonTimer = setInterval(ask, 30000);
      }
    }
  }

  async loadRuns() {
    const {history, events} = this.app;
    try {
      const files = await history.historyDays();
      const todayKey = history.fileDay(new Date());
      const today = (await history.eventsOfDay(files, todayKey)).events;
      const runs = events.groupRuns(today, true).flatMap((e) => (e.kind === 'run' ? [e.run] : []));
      const latest = [...runs].reverse();
      for (const d of history.localDays(files).filter((d) => d !== todayKey).slice(0, LATEST_DAYS)) {
        if (latest.length >= LATEST) break;
        const old = events.groupRuns((await history.eventsOfDay(files, d)).events, false);
        latest.push(...old.flatMap((e) => (e.kind === 'run' ? [e.run] : [])).reverse());
      }
      this.recent = {today, runs, latest: latest.slice(0, LATEST)};
    } catch {
      // no event history: the mower can't be reached, or its OpenMower doesn't keep one
    }
    this.changed();
  }

  async loadWifi() {
    const s = await this.app.system.loadSystem().catch(() => null);
    this.wifi = s && !s.remote ? s.wifiSignal : undefined;
    this.changed();
  }

  async loadSchedule() {
    this.schedule = await this.app.schedule.loadSchedule().catch(() => null);
    this.changed();
  }

  async loadLog() {
    this.log = (await this.app.schedule.loadScheduleLog().catch(() => null)) ?? [];
    this.changed();
  }

  async loadDue() {
    const {stats} = this.app;
    const s = await stats.loadStats().catch(() => null);
    this.due = s ? stats.dueParts(s).map((p) => ({key: p.key, used: stats.partUse(s, p).seconds / 3600, due: p.dueHours})) : [];
    this.changed();
  }

  // the start the schedule left out, until it's closed on this device
  get missed() {
    const missed = this.schedule?.enabled ? this.app.schedule.missedStart(this.log) : null;
    let seen = 0;
    try {
      seen = Number(localStorage.getItem(MISSED_SEEN_KEY)) || 0;
    } catch {}
    return missed && missed.t !== seen ? missed : null;
  }

  closeMissed(t) {
    try {
      localStorage.setItem(MISSED_SEEN_KEY, String(t));
    } catch {}
    this.changed();
  }

  planned(datum) {
    if (!this.schedule) return null;
    return this.app.schedule.nextStart(this.schedule, undefined, datum ? this.app.sun.sunTimes(datum.lat, datum.lon) : null);
  }

  // how far the mower got with the area it mows (the app's usePlanProgress): its plan, where robot_state says it is
  // in it, and the time left from how fast the plan got done while the blades ran in the area
  progress(state, map) {
    const {areaPlan, planProgress, leftovers} = this.app;
    const areaId =
      state?.current_state === 'MOWING' && map && (state.current_area ?? -1) >= 0
        ? (map.areas ?? []).filter((a) => a.properties?.type === 'mow')[state.current_area]?.id
        : undefined;
    if (!areaId) return null;
    const events = this.recent?.today;
    // when the mower started on the area: its latest AREA event. the MowBite Planner may have handed out the
    // leftovers of the last mow in place of the plan, the plan doesn't fit then
    const since = events?.filter((e) => e.type === 'AREA' && e.area_id === areaId).at(-1)?.t;
    const key = `${areaId} ${since}`;
    if (since && this.leftoverRun?.key !== key) {
      this.leftoverRun = {key, yes: false};
      const look = () =>
        void leftovers.leftoversHandedOut(areaId, since).then(
          (yes) => {
            if (this.leftoverRun?.key !== key) return;
            if (yes) {
              this.leftoverRun.yes = true;
              this.changed();
            } else if (Date.now() / 1000 - since < 120) setTimeout(look, 20000);
          },
          () => {},
        );
      look();
    }
    const leftoverRun = !!since && this.leftoverRun?.key === key && this.leftoverRun.yes;
    if (leftoverRun) return {done: [], todo: [], doneLength: 0, todoLength: 0, fraction: 0, areaId, secondsLeft: null, leftovers: true};
    if (this.plan?.areaId !== areaId && this.asking !== areaId) {
      this.asking = areaId;
      areaPlan
        .mowerPaths(areaId, map)
        .then((paths) => {
          this.plan = paths ? {areaId, paths} : null;
        })
        .catch(() => {
          this.plan = null;
        })
        .finally(() => {
          this.asking = null;
          this.changed();
        });
    }
    const path = state.current_path ?? -1;
    const progress = this.plan?.areaId === areaId && path >= 0 ? planProgress.splitPlan(this.plan.paths, path, state.current_path_index ?? 0) : null;
    if (!progress) return null;
    const seconds = events ? planProgress.bladeSeconds(events, areaId, Date.now() / 1000) : 0;
    const rate = seconds > 60 && progress.doneLength > 5 ? progress.doneLength / seconds : null;
    if (rate && seconds > 600) planProgress.saveRate(rate);
    const r = rate ?? planProgress.savedRate();
    return {...progress, areaId, secondsLeft: r ? progress.todoLength / r : null};
  }
}

// which of a card's mowers this browser looks at, kept under the card's own mower
const PICKED_KEY = 'mowbite-mower:';

class MowbiteCard extends HTMLElement {
  // the editor in Home Assistant's own form fields, with this mower's entities to tick for the status
  static async getConfigElement() {
    if (!customElements.get('ha-form')) {
      // Home Assistant loads its form fields with its own card editors: an entities card's brings them along
      const helpers = await window.loadCardHelpers?.();
      const card = await helpers?.createCardElement({type: 'entities', entities: []});
      await card?.constructor.getConfigElement?.();
    }
    return document.createElement('mowbite-card-editor');
  }

  static getStubConfig(hass) {
    const mower = Object.values(hass?.entities ?? {}).find(
      (e) => e.platform === 'mowbite' && e.entity_id.startsWith('lawn_mower.'),
    );
    return {entity: mower?.entity_id ?? '', theme: 'frost', map: 'integration', status: true, blur: true};
  }

  constructor() {
    super();
    this.attachShadow({mode: 'open'});
    this._data = null;
    this._error = null;
    this._unsub = null;
    this._retry = null;
    this._backTimer = null;
    this._skip = null;
    this._skipTimer = null;
    this._confirmReset = false;
    this._confirmStop = false;
    this._confirmStopAt = 0;
    this._confirmStopTimer = null;
    // whether the pause button continues, and since when. all of these by performance.now(), a tablet's clock can jump
    this._pauseSays = undefined;
    this._pauseChangedAt = -Infinity;
    this._confirmResetAt = -Infinity;
    // the last start sent from here, and whether its answer is still awaited
    this._startedAt = -Infinity;
    this._startPending = false;
    // why the last stop failed, shown until the mower is seen to have stopped
    this._stopFailed = null;
    // the subscription whose messages are shown, the connection to Home Assistant and whether it's gone
    this._sub = null;
    this._link = null;
    this._linkLost = false;
    this._onReady = () => {
      this._forget();
      clearTimeout(this._retry);
      this._subscribe();
    };
    this._onLinkLost = () => {
      this._linkLost = true;
      this._forget();
      this._update();
    };
    // the app's dashboard logic and what it asked, the leftovers card's state, the last runs unfolded
    this._app = null;
    this._dash = null;
    this._leftovers = {};
    this._moreRuns = false;
    this._pose = null;
    this._speed = 0;
    // the pictures it draws with (artFor), and the body worked out with them
    this._art = null;
    this._bodyAsked = null;
    this._built = false;
    this._mapData = null;
    this._settings = {};
    this._track = null;
    // the camera's picture: whether it's wanted, the retry after it broke off and its delay (ms)
    this._cameraWanted = false;
    this._cameraRetry = null;
    this._cameraDelay = 5000;
    this._onVisibility = () => this._showCamera();
    this._map = null;
  }

  // the card's mowers: its own first, then the others to switch to
  _mowers(config = this._given) {
    return [...new Set([config.entity, ...(Array.isArray(config.mowers) ? config.mowers : [])])].filter(Boolean);
  }

  // another of the card's mowers, shown from now on in this browser
  _pick(entity) {
    // without storage the pick holds until the page is loaded again
    this._pickedNow = entity;
    try {
      localStorage.setItem(PICKED_KEY + this._given.entity, entity);
    } catch {
      // kept in _pickedNow then
    }
    this.setConfig(this._given);
  }

  setConfig(config) {
    if (!config || !config.entity) throw new Error('entity: the MowBite lawn mower, e.g. lawn_mower.openmower');
    // _config.entity is the mower shown: the one picked in this browser among the card's mowers, else its own
    let picked = this._pickedNow;
    try {
      picked = localStorage.getItem(PICKED_KEY + config.entity) ?? picked;
    } catch {
      // the card's own mower then
    }
    const entity = this._mowers(config).includes(picked) ? picked : config.entity;
    const changed = this._config && this._config.entity !== entity;
    this._given = config;
    this._config = {theme: 'frost', map: 'integration', status: true, today: true, leftovers: true, blur: true, ...config, entity};
    if (changed) {
      this._unsubscribe();
      // nothing of the mower shown before goes on, a waiting skip or a question asked included
      this._stopSkip();
      this._confirmReset = false;
      this._askStop(false);
      this._pauseSays = undefined;
      this._startedAt = -Infinity;
      this._startPending = false;
      this._stopFailed = null;
      this._leftovers = {};
      this._pose = null;
      this._data = null;
      this._error = null;
      this._mapData = null;
      this._track = null;
    }
    this._built = false;
    this._items = null;
    if (changed) {
      this._stopDashboard();
      this._art?.listeners.delete(this._onArt);
      this._art = null;
    }
    this._render();
    this._subscribe();
    this._startDashboard();
  }

  set hass(hass) {
    const before = this._hass;
    const first = !before;
    this._hass = hass;
    if (this.isConnected) this._watchLink(hass.connection);
    // an entity shown in the status changed: drawn again
    const moved = !first && this._built && this._statusItems().some((item) => before.states[item.entity] !== hass.states[item.entity]);
    if (moved) this._update();
    if (this._app && this._langSet !== this._lang) {
      this._app.setLanguage(this._lang);
      this._langSet = this._lang;
    }
    this._applyLook();
    if (first) {
      // the waiting text was drawn before the language was known
      this._update();
      this._subscribe();
      this._startDashboard();
    }
  }

  // the app's own logic for the dashboard, its looks with it: drawn again once they're there
  _startDashboard() {
    this._useArt();
    if (this._dash || this._starting || !this._hass || !this._config || !this.isConnected) return;
    const entity = this._config.entity;
    this._starting = true;
    loadApp(entity).then((app) => {
      this._starting = false;
      if (app && entity !== this._config?.entity) return this._startDashboard();
      if (!app || this._dash || !this.isConnected) return;
      const restyle = !this._app;
      this._app = app;
      app.setLanguage(this._lang);
      this._dash = new Dashboard(this, app);
      if (restyle && this._built) this._render();
      else this._update();
    });
  }

  _stopDashboard() {
    this._dash?.stop();
    this._dash = null;
  }

  get hass() {
    return this._hass;
  }

  connectedCallback() {
    this._watchLink(this._hass?.connection);
    if (this._data) {
      clearTimeout(this._backTimer);
      this._backTimer = setTimeout(() => {
        this._linkLost = true;
        this._update();
      }, BACK_WAIT);
    }
    if (!this._built && this._config) this._render();
    this._subscribe();
    this._startDashboard();
    document.addEventListener('visibilitychange', this._onVisibility);
  }

  disconnectedCallback() {
    document.removeEventListener('visibilitychange', this._onVisibility);
    this._watchLink(null);
    clearTimeout(this._backTimer);
    this._askStop(false);
    this._showCamera(false);
    this._map?.destroy();
    this._map = null;
    this._built = false;
    this._unsubscribe();
    clearTimeout(this._retry);
    this._stopSkip();
    this._stopDashboard();
  }

  getCardSize() {
    return 5;
  }

  // one of the mower's own cameras that gives MJPEG, in the app's order: ahead, the sides, the rear, then the others
  _cameraEntity() {
    const hass = this._hass;
    // the registry changes rarely, its list is kept until it does
    if (this._cameraIds?.entities !== hass?.entities || this._cameraIds.mower !== this._config.entity) {
      const ids = mowerDeviceEntities(hass, this._config.entity)
        .filter((e) => e.platform === 'mowbite' && e.entity_id.startsWith('camera.') && !e.hidden)
        .map((e) => e.entity_id);
      this._cameraIds = {entities: hass?.entities, mower: this._config.entity, ids};
    }
    const rank = (s) => CAMERA_ORDER.indexOf(s.attributes.position) >>> 0;
    const name = (s) => s.attributes.friendly_name ?? s.entity_id;
    return (
      this._cameraIds.ids
        .map((id) => hass.states[id])
        .filter((s) => s?.attributes.access_token && s.attributes.protocols?.includes('mjpeg'))
        .sort((a, b) => rank(a) - rank(b) || name(a).localeCompare(name(b)))[0] ?? null
    );
  }

  // its live picture while wanted (the mower mows) and the page is in view, nothing otherwise: the mower has two
  // places for all its viewers
  _showCamera(wanted = this._cameraWanted) {
    this._cameraWanted = wanted;
    const section = this.shadowRoot?.querySelector('.camera');
    if (!section) return;
    const camera = wanted && !document.hidden ? this._cameraEntity() : null;
    const img = section.querySelector('img');
    section.hidden = !camera;
    if (!camera) {
      clearTimeout(this._cameraRetry);
      img.removeAttribute('src');
      delete section.dataset.entity;
      return;
    }
    const {width, height} = camera.attributes;
    const sized = width > 0 && height > 0;
    section.style.width = sized ? `min(100%, ${width}px, calc(var(--camera-max) * ${width} / ${height}))` : '';
    img.style.aspectRatio = sized ? `${width} / ${height}` : '';
    if (section.dataset.entity !== camera.entity_id) {
      section.dataset.entity = camera.entity_id;
      this._cameraDelay = 5000;
    } else if (img.hasAttribute('src')) {
      return;
    }
    clearTimeout(this._cameraRetry);
    img.src = `/api/camera_proxy_stream/${camera.entity_id}?token=${camera.attributes.access_token}`;
  }

  getGridOptions() {
    return {columns: 12, min_columns: 6, rows: 'auto'};
  }

  // ---- talking to the integration

  // Home Assistant's connection: while it's gone what's shown is old, once it's back the card subscribes anew. the
  // subscription it renews by itself fails while the integration is still starting, and nothing would come then
  _watchLink(link) {
    if (link === this._link) return;
    this._link?.removeEventListener?.('ready', this._onReady);
    this._link?.removeEventListener?.('disconnected', this._onLinkLost);
    this._link = link ?? null;
    // gone while the card wasn't in the page
    if (link?.connected === false) this._linkLost = true;
    link?.addEventListener?.('ready', this._onReady);
    link?.addEventListener?.('disconnected', this._onLinkLost);
  }

  async _subscribe() {
    if (this._sub || !this._hass || !this._config || !this.isConnected) return;
    const entity = this._config.entity;
    // only the card's own subscription is shown, not one of a mower picked before or one given up
    const sub = {};
    this._sub = sub;
    clearTimeout(this._retry);
    this._retry = setTimeout(() => {
      this._forget();
      this._subscribe();
    }, SUBSCRIBE_WAIT);
    let unsub;
    let error;
    try {
      unsub = await this._hass.connection.subscribeMessage(
        (data) => this._sub === sub && this._onData(data),
        {type: 'mowbite/subscribe', entity_id: entity},
        // the card subscribes anew by itself, renewed as well there'd be one more each time
        {resubscribe: false},
      );
    } catch (err) {
      error = err;
    }
    if (this._sub !== sub) {
      // given up meanwhile, whoever did that asked anew
      unsub?.().catch(() => {});
      return;
    }
    clearTimeout(this._retry);
    if (error) {
      this._sub = null;
      this._error = error?.code === 'not_found' ? this._t('Not a MowBite mower: {entity}', {entity}) : error?.message || String(error);
      this._update();
      // the integration may still be starting
      this._retry = setTimeout(() => this._subscribe(), 10000);
    } else {
      this._unsub = unsub;
      this._error = null;
    }
  }

  // the subscription went with its connection: its number may be another one's on the new connection
  _forget() {
    this._unsub = null;
    this._sub = null;
    clearTimeout(this._retry);
  }

  _unsubscribe() {
    const unsub = this._unsub;
    this._forget();
    if (unsub) unsub().catch(() => {});
  }

  _onData(data) {
    if (data.closed) {
      // the entry is reloading, the new one is there in a moment
      this._unsubscribe();
      clearTimeout(this._retry);
      this._retry = setTimeout(() => this._subscribe(), 2000);
      return;
    }
    this._linkLost = false;
    clearTimeout(this._backTimer);
    this._trackSpeed(data);
    this._data = data;
    if ('map' in data) {
      this._mapData = data.map;
      this._drawing(() => this._map?.setMap(data.map));
    }
    if ('settings' in data) {
      this._settings = data.settings ?? {};
      this._applyLook();
      this._drawing(() => {
        this._map?.setIcons(this._settings.icons);
        this._map?.setLook(this._look());
      });
    }
    this._drawing(() => this._updateBody());
    if ('planning' in data) {
      this._planning = data.planning;
      this._drawing(() => {
        this._map?.setLeftovers(data.planning.leftovers);
        this._map?.setTight(data.planning.tight);
      });
    }
    if (data.track) {
      // the whole track again after a reset, otherwise only the new points
      if (data.track.reset || !this._track) this._track = {reset: true, points: [...data.track.points]};
      else for (const point of data.track.points) this._track.points.push(point);
      this._drawing(() => this._map?.setTrack(data.track));
    }
    this._update();
  }

  // the map is drawn apart from the status: a drawing that fails on odd data leaves the headline and the buttons going
  _drawing(draw) {
    try {
      draw();
    } catch (err) {
      if (!this._drawFailed) console.warn('MowBite card: the map could not be drawn', err);
      this._drawFailed = true;
    }
  }

  // the app's settings with the card's own map style (map_style: plain or garden, else as set in the app)
  _look() {
    const style = this._config.map_style;
    return style === 'plain' || style === 'garden' ? {...this._settings, mapStyle: style} : this._settings;
  }

  // the app's sizes, the planner's (measured on the mower), the ones set in the integration
  _updateBody() {
    const data = this._data ?? {};
    // like the app: the planner's sizes (measured on the mower, with its outline) first, then the app's
    const planner = bodyFrom(data.planner_sizes);
    const sizes = planner ? null : this._settings?.mower ?? data.mower_sizes;
    this._body = planner ?? bodyFrom(sizes);
    this._map?.setBody(this._body);
    // sizes that are exactly a model's with a measured outline get that outline, as the app's pictures know them
    // (not the planner's, it has its own outline or none)
    const key = JSON.stringify([sizes, this._settings?.keepRectangle, !!this._art?.art]);
    if (!sizes || !this._art?.art || key === this._bodyAsked) return;
    this._bodyAsked = key;
    this._art.art
      .call('body', sizes, this._settings?.keepRectangle)
      .then((body) => {
        if (this._bodyAsked !== key || !body) return;
        this._body = body;
        this._map?.setBody(body);
      })
      .catch(() => {});
  }

  // the pictures this mower draws with: the integration's until the mower's own are there
  _useArt() {
    if (this._art || !this._hass || !this._config) return;
    this._art = artFor(this);
    this._onArt = (art) => {
      this._map?.setArt(art);
      this._bodyAsked = null;
      this._updateBody();
    };
    this._art.listeners.add(this._onArt);
    this._onArt(this._art.art);
  }

  // the mower's rpc and the app's endpoints for the app's dashboard logic, read only (the integration checks it)
  async _rpc(method, params, timeout, entity = this._config.entity) {
    try {
      const answer = await this._hass.callWS({type: 'mowbite/rpc', entity_id: entity, method, params: params ?? {}});
      return answer.result;
    } catch (err) {
      const code = String(err?.code ?? '');
      throw {code: code.startsWith('rpc_') ? Number(code.slice(4)) : code === 'timeout' ? 'timeout' : code, message: err?.message};
    }
  }

  async _get(path, entity = this._config.entity) {
    try {
      return await this._hass.callWS({type: 'mowbite/app', entity_id: entity, path});
    } catch {
      return {status: 502, body: ''};
    }
  }

  async _action(name) {
    const entity = this._config.entity;
    const same = () => entity === this._config?.entity;
    const starts = name === 'start' || name === 'continue';
    const stops = name === 'pause' || name === 'home';
    if (starts) this._startedAt = performance.now();
    if (starts || stops) this._stopFailed = null;
    try {
      await this._hass.callWS({type: 'mowbite/action', entity_id: entity, action: name});
    } catch (err) {
      const message = this._actionError(err);
      if (stops && same()) {
        // a message that's gone in a moment isn't enough for a mower that may still drive
        // held: it stands, but may set off again by itself
        this._stopFailed = {message, home: name === 'home', held: err?.code === 'not_held'};
        this._update();
      }
      // out of the page it wouldn't be heard
      (this.isConnected ? this : document.querySelector('home-assistant') ?? this).dispatchEvent(
        new CustomEvent('hass-notification', {detail: {message}, bubbles: true, composed: true}),
      );
    }
  }

  // why an action failed. Home Assistant's connection that broke off meanwhile gives a number, whether it got there is
  // open then
  _actionError(err) {
    const known = ACTION_ERRORS[err?.code];
    if (known) return this._t(known);
    const lost = typeof err === 'number' || typeof err?.error === 'number' || typeof err?.error?.code === 'number';
    return lost ? this._t("The connection broke off. It isn't clear whether the mower got it. Look after it.") : err?.message || String(err);
  }

  // no speed on the wire, so estimate m/s from pose updates (smoothed, gps jitter is noisy)
  _trackSpeed(data) {
    const pose = data.state?.pose;
    const t = data.state_time;
    if (!pose || !t) return;
    const last = this._pose;
    if (last && t > last.t) {
      const dt = t - last.t;
      if (dt > 0.05) {
        const instant = Math.hypot(pose.x - last.x, pose.y - last.y) / dt;
        const alpha = 1 - Math.pow(0.5, dt / 0.4);
        this._speed += (instant - this._speed) * alpha;
        this._pose = {x: pose.x, y: pose.y, t};
      }
    } else if (!last) {
      this._pose = {x: pose.x, y: pose.y, t};
    }
  }

  // ---- texts

  get _lang() {
    const lang = this._hass?.locale?.language || this._hass?.language || 'en';
    return lang.toLowerCase().startsWith('de') ? 'de' : 'en';
  }

  // the app's own words (its language files), the card's own for what only the card says
  _t(text, values) {
    const app = this._app?.tr(text);
    let s = app !== undefined && app !== text ? app : (this._lang === 'de' && DE[text]) || text;
    for (const [k, v] of Object.entries(values ?? {})) s = s.replace(`{${k}}`, v);
    return s;
  }

  _fmt(n, digits = 0) {
    if (this._app) return this._app.fmt(n, digits);
    return new Intl.NumberFormat(this._lang, {minimumFractionDigits: digits, maximumFractionDigits: digits}).format(n);
  }

  _clock(seconds, withSeconds = false) {
    if (this._app) return this._app.dates.clock(seconds, withSeconds);
    return new Date(seconds * 1000).toLocaleTimeString(this._lang, {
      hour: '2-digit',
      minute: '2-digit',
      ...(withSeconds ? {second: '2-digit'} : {}),
    });
  }

  // ---- drawing

  _applyLook() {
    const root = this.shadowRoot.querySelector('.mb');
    if (!root) return;
    let theme = this._config?.theme ?? 'frost';
    if (theme === 'auto') theme = this._hass?.themes?.darkMode ? 'dark' : 'light';
    const colors = {...MAP_COLORS, ...(this._settings?.colors ?? {})};
    // only when something changed: Home Assistant hands the card a new hass for every state in the house, many times
    // a second, and setting the same classes and colors again still makes the browser restyle all of the garden
    const key = JSON.stringify([this._lang, theme, this._config?.blur, this._config?.map_height, colors]);
    if (root === this._lookRoot && key === this._lookKey) return;
    this._lookRoot = root;
    this._lookKey = key;
    // for hyphenation of the button labels
    root.lang = this._lang;
    for (const t of THEMES) root.classList.toggle(t, t === theme);
    root.classList.toggle('noblur', this._config?.blur === false);
    const mapSection = this.shadowRoot.querySelector('.map');
    const height = Number(this._config?.map_height);
    if (mapSection) {
      mapSection.style.aspectRatio = height > 0 ? 'auto' : '';
      mapSection.style.height = height > 0 ? `${height}px` : '';
      mapSection.style.maxHeight = height > 0 ? 'none' : '';
    }
    for (const [name, value] of Object.entries(colors)) root.style.setProperty(`--c-${name}`, value);
  }

  _render() {
    // the old picture's stream ends before its element goes
    this._showCamera(false);
    this.shadowRoot.innerHTML = `
      <style>${STYLE}${this._app?.DASHBOARD_CSS ?? ''}${MAP_STYLE}</style>
      <ha-card>
        <div class="mb frost">
          <div class="page">
            <select class="mowerSwitch" hidden></select>
            <p class="message dim" hidden></p>
            <section class="status" hidden>
              <div class="statusTop">
                <div class="ring">
                  <svg viewBox="0 0 80 80"><circle cx="40" cy="40" r="34" class="ringBg"/><circle cx="40" cy="40" r="34" class="ringFill"/></svg>
                  <div><strong class="percent"></strong></div>
                </div>
                <div class="headline"><h2></h2><strong class="reason" hidden></strong><span class="sub dim"></span></div>
              </div>
              <div class="factBlock">
                <div class="facts info"></div>
                <div class="facts temps"></div>
              </div>
              <div class="controls">
                <button class="reset" data-button="ask_reset_emergency" hidden></button>
                <div class="resetJob resetStop" hidden>
                  <span></span>
                  <button class="reset" data-button="reset_emergency"></button>
                  <button data-button="cancel_reset_emergency"></button>
                </div>
                <button class="main" data-button="start"></button>
                <button data-button="pause"></button>
                <button data-button="home"></button>
                <button data-button="skip"></button>
                <button class="skipPathButton" data-button="skip_path" hidden></button>
                <button class="resetJobButton" data-button="ask_reset_job" hidden></button>
                <div class="resetJob" hidden>
                  <span></span>
                  <button class="reset" data-button="reset_job"></button>
                  <button data-button="cancel_reset_job"></button>
                </div>
                <div class="leftovers" hidden></div>
              </div>
              <div class="wordmark"><strong>mow</strong>bite</div>
            </section>
            <section class="map" hidden></section>
            <section class="camera" hidden><img alt="${this._t('Camera')}"></section>
            <section class="today" hidden>
              <div class="todayHead"><h2></h2></div>
              <div class="missed schedMissed" hidden>${ICONS.warning}<a><strong></strong><span></span></a><button data-button="close_missed">×</button></div>
              <div class="missed maintenance" hidden>${ICONS.warning}<a><strong></strong><span></span></a></div>
              <div class="todayNumbers" hidden>
                <div><strong class="mowed"></strong><span class="mowedLabel"></span></div>
                <div><strong class="runCount"></strong><span class="runLabel"></span></div>
                <div class="problemsBox"><strong class="problemCount"></strong><span class="problemLabel"></span></div>
              </div>
              <span class="nextRun" hidden></span>
              <span class="label runsLabel" hidden></span>
              <div class="runList" hidden></div>
            </section>
          </div>
        </div>
      </ha-card>`;
    this.shadowRoot.querySelector('.mowerSwitch').addEventListener('change', (ev) => this._pick(ev.target.value));
    this.shadowRoot.querySelector('.page').addEventListener('click', (ev) => {
      const button = ev.target.closest('button');
      if (button && !button.disabled && button.dataset.button) this._press(button.dataset.button);
      const fact = ev.target.closest('[data-entity]');
      if (fact) this.dispatchEvent(new CustomEvent('hass-more-info', {detail: {entityId: fact.dataset.entity}, bubbles: true, composed: true}));
    });
    // a stream that broke off is opened again a little later, each time later up to a minute, with the newest token
    const cameraImg = this.shadowRoot.querySelector('.camera img');
    cameraImg.addEventListener('error', () => {
      clearTimeout(this._cameraRetry);
      this._cameraRetry = setTimeout(() => {
        cameraImg.removeAttribute('src');
        this._showCamera();
      }, this._cameraDelay);
      this._cameraDelay = Math.min(this._cameraDelay * 2, 60000);
    });
    this._built = true;
    this._map?.destroy();
    this._map = new MowbiteMap(this.shadowRoot.querySelector('.map'));
    // a new map follows the mower too if it's already driving
    this._wasDriving = undefined;
    if (this._art) this._map.setArt(this._art.art);
    this._map.setIcons(this._settings?.icons);
    this._map.setLook(this._look());
    this._map.setBody(this._body ?? null);
    this._drawing(() => {
      if (this._mapData) this._map.setMap(this._mapData);
      if (this._track) this._map.setTrack(this._track);
      if (this._planning) {
        this._map.setLeftovers(this._planning.leftovers);
        this._map.setTight(this._planning.tight);
      }
    });
    this._applyLook();
    this._update();
  }

  // what the pause button does in the state the mower is in. held by an obstacle the mower offers continue too, the
  // button stays the pause then
  _pauseDoes() {
    const state = this._data?.state;
    const live = !!this._data?.available && !this._linkLost;
    if (live && state?.current_state === 'PAUSED' && this._has('continue') && !heldByObstacle(state)) return 'continue';
    return state?.current_state === 'DOCKING' ? 'stop' : 'pause';
  }

  _press(button) {
    switch (button) {
      case 'start':
        return this._action('start');
      case 'pause': {
        // a tap right after the button turned into continue is still meant for the pause. stopping always goes out, also
        // when the mower just headed home
        const does = this._pauseDoes();
        if (does === 'continue' && performance.now() - this._pauseChangedAt < BUTTON_SETTLE) return;
        return this._action(does === 'continue' ? 'continue' : 'pause');
      }
      case 'home':
        return this._action('home');
      case 'skip':
        return this._toggleSkip('skip_area');
      case 'skip_path':
        return this._toggleSkip('skip_path');
      case 'ask_reset_job':
        this._confirmReset = true;
        this._confirmResetAt = performance.now();
        return this._update();
      case 'cancel_reset_job':
        this._confirmReset = false;
        return this._update();
      case 'reset_job':
        if (!this._confirmReset || performance.now() - this._confirmResetAt < BUTTON_SETTLE) return;
        this._confirmReset = false;
        this._update();
        return this._action('reset_job');
      case 'ask_reset_emergency':
        this._askStop(true);
        return this._update();
      case 'cancel_reset_emergency':
        this._askStop(false);
        return this._update();
      case 'reset_emergency': {
        // only as an answer of its own to a question still open
        const asked = performance.now() - this._confirmStopAt;
        if (!this._confirmStop || asked < BUTTON_SETTLE) return;
        this._askStop(false);
        this._update();
        if (asked > CONFIRM_OPEN) return;
        return this._action('reset_emergency');
      }
      case 'check_leftovers':
        return this._checkLeftovers();
      case 'mow_leftovers':
        // it came up where the button to look for them was
        if (performance.now() - (this._leftovers.at ?? -Infinity) < BUTTON_SETTLE) return;
        return this._mowLeftovers();
      case 'close_leftovers':
        this._leftovers = {};
        return this._update();
      case 'close_missed':
        return this._dash?.closeMissed(this._dash.missed?.t);
      case 'more_runs':
        this._moreRuns = !this._moreRuns;
        return this._update();
    }
  }

  // the question to reset the emergency stop, open for a while only
  _askStop(open) {
    clearTimeout(this._confirmStopTimer);
    this._confirmStop = open;
    this._confirmStopAt = open ? performance.now() : 0;
    this._confirmStopTimer = open
      ? setTimeout(() => {
          this._askStop(false);
          this._update();
        }, CONFIRM_OPEN)
      : null;
  }

  // a tapped skip (area or path) goes out after a few seconds, a second tap takes it back
  _toggleSkip(name) {
    if (this._skip?.name === name) {
      this._stopSkip();
      return this._update();
    }
    this._stopSkip();
    this._skip = {name, left: SKIP_DELAY};
    this._skipTimer = setInterval(() => {
      if (this._skip.left > 1) {
        this._skip.left--;
        this._update();
        return;
      }
      this._stopSkip();
      this._update();
      this._action(name);
    }, 1000);
    this._update();
  }

  _stopSkip() {
    clearInterval(this._skipTimer);
    this._skipTimer = null;
    this._skip = null;
  }

  // what the last finished mow left unmowed, as the MowBite Planner finds it on its track (the app's LeftoversCard)
  async _checkLeftovers() {
    const app = this._app;
    if (!app) return;
    const asked = {busy: true};
    this._leftovers = asked;
    this._update();
    let answer;
    try {
      const found = await app.leftovers.askLeftovers({jobId: this._leftoverJob()});
      answer = found ? {found, at: performance.now()} : {};
    } catch (err) {
      answer = {error: this._leftoversError(err)};
    }
    // another mower was picked meanwhile
    if (this._leftovers !== asked) return;
    this._leftovers = answer;
    this._update();
  }

  async _mowLeftovers() {
    const asked = {...this._leftovers, busy: true};
    this._leftovers = asked;
    this._startPending = true;
    this._stopFailed = null;
    this._update();
    let answer;
    try {
      await this._hass.callWS({type: 'mowbite/action', entity_id: this._config.entity, action: 'mow_leftovers'});
      answer = {found: asked.found, started: true};
    } catch (err) {
      answer = {...asked, busy: false, error: err?.code === 'planner_failed' ? this._t("The planner didn't take it.") : this._actionError(err)};
    }
    if (this._leftovers !== asked) return;
    this._startPending = false;
    if (answer.started) this._startedAt = performance.now();
    this._leftovers = answer;
    this._update();
  }

  _leftoversError(err) {
    return err?.code !== 'timeout' && err?.message ? err.message : this._t('The mower did not answer.');
  }

  // the last finished mow, for what it left
  _leftoverJob() {
    return this._dash?.recent?.latest.find((r) => r.outcome === 'done' && r.areas.length > 0 && r.jobId)?.jobId;
  }

  _has(name) {
    return this._data?.actions?.[ACTION_IDS[name]] === true;
  }

  // charger: on the charging contacts whatever the state (mower_logic's is_charging, or the voltage on them)
  _headline(state, docked, charger, chargeState, area) {
    if (state.emergency) return {title: this._t('Emergency stop'), tone: 'error'};
    // left on in the dock it says so, it's why the map shows
    if (state.current_state === 'AREA_RECORDING')
      return {title: charger ? this._t('Recording mode, in the dock') : this._t('Recording an area'), tone: 'live'};
    // idle and driving all the same (to a place, a calibration, a step of the setup): not docked and not waiting
    const doing = state.current_state === 'IDLE' ? state.current_sub_state : null;
    if (doing) return {title: IDLE_DRIVES[doing] ? this._t(IDLE_DRIVES[doing]) : readable(doing), tone: 'live'};
    if (docked)
      return chargeState === 'Done'
        ? {title: this._t('Charged, in the dock'), tone: 'good'}
        : {title: this._t('Charging in the dock'), tone: 'good'};
    switch (state.current_state) {
      case 'MOWING':
        if (state.current_sub_state === 'PLANNING') return {title: this._t('The planner is working out the lanes'), tone: 'live'};
        return {title: area ? this._t('Mowing {area}', {area}) : this._t('Mowing'), tone: 'live'};
      case 'DOCKING':
        return {title: this._t('Heading home'), tone: 'live'};
      case 'UNDOCKING':
        return {title: this._t('Leaving the dock'), tone: 'live'};
      case 'PAUSED':
        return {title: this._t(heldByObstacle(state) ? 'Stopped at an obstacle' : 'Paused'), tone: 'warn'};
      case 'IDLE':
        return {title: this._t('Waiting on the lawn'), tone: 'warn'};
      default:
        return {title: readable(state.current_state), tone: 'neutral'};
    }
  }

  // every temperature with its limit: the one OpenMower gives the sensor, 70 °C without one
  _temperatures(infos, values) {
    const rank = (id) => {
      const i = TEMP_ORDER.findIndex(([k]) => k === id);
      return i < 0 ? TEMP_ORDER.length : i;
    };
    return Object.entries(infos)
      .filter(([id, info]) => info.value_description === 'TEMPERATURE' && Number.isFinite(Number(values[id])))
      .map(([id, info]) => {
        const value = Number(values[id]);
        const limit =
          info.max_value > 0 ? info.max_value : info.has_critical_high && info.upper_critical_value > 0 ? info.upper_critical_value : 70;
        const name = TEMP_ORDER.find(([k]) => k === id)?.[1];
        return {id, label: name ? this._t(name) : info.sensor_name || id, value: `${Math.round(value)} °C`, warn: value >= limit};
      })
      .sort((a, b) => rank(a.id) - rank(b.id) || a.label.localeCompare(b.label));
  }

  // the card's mowers to pick from by their names, there once it has more than one that Home Assistant knows. written
  // anew only when they changed: an open list would close
  _showMowers(select) {
    const mowers = this._mowers()
      .filter((id) => this._hass?.states[id])
      .map((id) => [id, this._hass.states[id].attributes.friendly_name ?? id]);
    select.hidden = mowers.length < 2;
    const key = JSON.stringify(mowers);
    if (select.dataset.key !== key) {
      select.dataset.key = key;
      select.replaceChildren(...mowers.map(([id, name]) => new Option(name, id)));
      select.setAttribute('aria-label', this._t('Mower'));
    }
    select.value = this._config.entity;
  }

  // the entities of the status as {entity, name?}. with another mower picked, those of the card's own mower become
  // that mower's of the same kind, one it doesn't have is left out. kept until the registry or the config changes
  _statusItems() {
    const hass = this._hass;
    if (this._items && this._items.entities === hass?.entities) return this._items.items;
    const mower = this._config.entity;
    const own = this._given.entity;
    const ownDevice = hass?.entities?.[own]?.device_id;
    let items = (this._config.entities ?? []).map((item) => (typeof item === 'string' ? {entity: item} : item)).filter((item) => item?.entity);
    if (mower !== own && ownDevice) {
      const theirs = mowerDeviceEntities(hass, mower);
      items = items.flatMap((item) => {
        const entry = hass.entities[item.entity];
        if (entry?.device_id !== ownDevice) return [item];
        const domain = `${item.entity.split('.')[0]}.`;
        const same = theirs.filter((e) => entry.translation_key && e.translation_key === entry.translation_key && e.entity_id.startsWith(domain));
        return same.length === 1 ? [{...item, entity: same[0].entity_id}] : [];
      });
    }
    this._items = {entities: hass?.entities, items};
    return items;
  }

  // Home Assistant entities the card shows in the status too (entities:), an entity id or {entity, name}, in Home
  // Assistant's own words and units, only while they have a value, the mower's ones that only say something while it
  // drives or charges only then. a tap opens it
  _entityFacts() {
    const state = this._data?.state ?? {};
    const driving = DRIVING.has(state.current_state ?? '');
    const charging = !!state.is_charging;
    const meaningful = (id) => {
      const entry = this._hass.entities?.[id];
      if (entry?.platform !== 'mowbite') return true;
      return !(WHILE_DRIVING.has(entry.translation_key) && !driving) && !(WHILE_CHARGING.has(entry.translation_key) && !charging);
    };
    return this._statusItems()
      .filter((item) => this._hass?.states[item.entity])
      .filter((item) => !['unknown', 'unavailable', ''].includes(this._hass.states[item.entity].state) && meaningful(item.entity))
      .map((item) => {
        const st = this._hass.states[item.entity];
        const unit = st.attributes.unit_of_measurement;
        const value = this._hass.formatEntityState?.(st) ?? `${st.state}${unit ? ` ${unit}` : ''}`;
        // the mower's own entities without the mower's name in front, it's on the card already
        const mower = this._hass.states[this._config.entity]?.attributes.friendly_name;
        const name = st.attributes.friendly_name ?? item.entity;
        const own = mower && name.startsWith(`${mower} `) ? name.slice(mower.length + 1) : name;
        return {label: item.name ?? own, value, entity: item.entity};
      });
  }

  // two to a row, the wide ones and one left without a partner over the whole row (the app's wholeRow). the first
  // part of a value stands out, what follows after " · " is plainer
  _facts(el, facts) {
    const whole = facts.map((f) => !!f.wide);
    let single = -1;
    facts.forEach((f, i) => {
      if (f.wide && single >= 0) whole[single] = true;
      single = f.wide || single >= 0 ? -1 : i;
    });
    if (single >= 0) whole[single] = true;
    const html = facts
      .map((f, i) => {
        const [main, ...rest] = String(f.value).split(' · ');
        const cls = [f.warn ? 'warn' : '', whole[i] ? 'whole' : ''].filter(Boolean).join(' ');
        const value = `<strong>${escape(main)}${rest.length ? `<small> · ${escape(rest.join(' · '))}</small>` : ''}</strong>`;
        const entity = f.entity ? ` data-entity="${escape(f.entity)}"` : '';
        return `<div${cls ? ` class="${cls}"` : ''}${entity}><span>${escape(f.label)}</span>${value}${f.extra ? `<span>${escape(f.extra)}</span>` : ''}</div>`;
      })
      .join('');
    el.hidden = !facts.length;
    // only when something changed, so nothing flickers twice a second
    if (el.dataset.html !== html) {
      el.innerHTML = html;
      el.dataset.html = html;
    }
  }

  _html(el, html) {
    if (el.dataset.html !== html) {
      el.innerHTML = html;
      el.dataset.html = html;
    }
  }

  _button(button, {icon, label, disabled}) {
    this._html(button, `${icon ? ICONS[icon] : ''}${escape(label)}`);
    button.disabled = disabled;
  }

  _update() {
    if (!this._built) return;
    const $ = (s) => this.shadowRoot.querySelector(s);
    const data = this._data;
    const state = data?.state;
    const message = $('.message');
    const status = $('.status');
    const dash = this._dash;
    const app = this._app;

    this._showMowers($('.mowerSwitch'));
    if (this._error || !state) {
      message.hidden = false;
      message.textContent = this._error ?? (data?.connected ? this._t('waiting for the mower…') : this._t('connecting…'));
      status.hidden = true;
      $('.map').hidden = true;
      $('.today').hidden = true;
      this._showCamera(false);
      return;
    }
    message.hidden = true;
    status.hidden = this._config.status === false;

    const sensors = data.sensors ?? {};
    const live = !!data.available && !this._linkLost;
    const current = state.current_state ?? '';
    const driving = DRIVING.has(current);
    // what the last mow left is gone once the mower drives: mowed now, or a new mow leaves its own
    if (driving && !this._leftovers?.busy && Object.keys(this._leftovers ?? {}).length) this._leftovers = {};
    const charger = !!state.is_charging || Number(sensors.om_v_charge) > DOCK_VOLTS;
    const docked = current === 'IDLE' && !state.current_sub_state && charger;
    // MowBite's own battery level while it has one (it stays put when the mower sets off), else OpenMower's
    const battery = data.battery_level ?? Math.round((state.battery_percentage ?? 0) * 100);
    const chargeState = sensors.om_charge_state;
    const charging = docked && chargeState !== 'Done';
    const emergency = !!state.emergency;
    dash?.setState(current, emergency);
    // the area being mowed: from the day's events like the app, else what the integration knows
    const events = dash?.recent?.today ?? [];
    const area = current === 'MOWING' ? (events.filter((e) => e.type === 'AREA').at(-1)?.area_name ?? data.area) : undefined;
    const head = this._headline(state, docked, charger, chargeState, area);

    status.className = `status ${live ? `tone-${head.tone}` : 'stale'}`;

    // the map like on the app's overview: while the mower drives, or always if set so. the card's own setting first,
    // then the integration's, then the app's
    let mode = !this._config.map || this._config.map === 'integration' ? (data.map_mode ?? 'app') : this._config.map;
    if (mode === 'app') mode = this._settings?.dashboard?.map ?? 'auto';
    const showMap = !!this._mapData && mode !== 'never' && (mode === 'always' || driving);
    const mapSection = $('.map');
    const appeared = showMap && mapSection.hidden;
    mapSection.hidden = !showMap;
    $('.page').classList.toggle('withMap', showMap && this._config.status !== false);
    let progress = null;
    this._drawing(() => {
      progress = dash?.progress(state, this._mapData) ?? null;
    });
    if (this._map) {
      // it follows the mower while it drives, like the app
      const follow = driving !== this._wasDriving;
      this._wasDriving = driving;
      this._drawing(() => {
        if (appeared) this._map.refresh();
        if (follow) this._map.setFollow(driving);
        this._map.setLight(this._config.blur === false);
        this._map.setDoing({live, speed: this._speed, charging: !!state.is_charging, awaited: current === 'DOCKING' && !emergency});
        const pose = data.position ?? state.pose;
        this._map.setPose(pose && finite(pose.x, pose.y) ? {...pose, heading: finite(pose.heading) ? pose.heading : 0} : null, emergency);
        this._map.setTodo(progress?.todo ?? null);
        if (dash) this._map.setLife({...dash.life(this._look(), data.datum, driving), driving});
      });
    }

    this._showCamera(live && current === 'MOWING' && this._config.camera !== false);

    // a waiting skip is dropped when there's nothing to skip anymore or the connection went
    if (this._skip && (!live || current !== 'MOWING' || !this._has(this._skip.name))) this._stopSkip();

    const ring = $('.ring');
    ring.className = `ring ring-${batteryColor(battery)}`;
    const c = 2 * Math.PI * 34;
    $('.ringFill').setAttribute('stroke-dasharray', `${(c * battery) / 100} ${c}`);
    $('.percent').textContent = `${battery}%`;
    $('.headline h2').textContent = head.title;

    // why the emergency stop is on, from the mower's log
    const reason = $('.reason');
    const why = emergency ? dash?.reasons : null;
    // a stop that failed is shown until the mower is seen to have stopped
    const failed = this._stopFailed;
    const rests = docked || (current === 'PAUSED' && !heldByObstacle(state)) || (failed?.home && current === 'DOCKING');
    if (failed && live && (emergency || rests || (!failed.held && current === 'IDLE' && !state.current_sub_state))) this._stopFailed = null;
    if (this._stopFailed) reason.textContent = this._stopFailed.message;
    reason.hidden = !why?.length && !this._stopFailed;
    if (why?.length && app) {
      const text = app.events.emergencyText(why);
      reason.textContent = text.charAt(0).toUpperCase() + text.slice(1);
    }

    const sub = $('.sub');
    if (live) {
      sub.className = 'sub dim';
      sub.textContent = emergency
        ? this._t('Release the mower, then reset the emergency to drive again.')
        : heldByObstacle(state)
          ? this._t('It will automatically resume mowing with the blade running once the path stays clear or it finds a way around. Press "Pause" to keep it stopped.')
          : data.since
            ? this._t('since {time}', {time: this._clock(data.since)})
            : '';
    } else {
      sub.className = 'sub offline';
      const time = data.state_time ? this._clock(data.state_time, true) : '–';
      sub.textContent = this._t(data.connected && !this._linkLost ? 'No data from the mower since {time}' : 'Connection lost, last data at {time}', {time});
    }

    const acc = state.pose?.pos_accuracy;
    const gps = gpsQuality(acc, data.max_position_accuracy ?? undefined);
    const num = (id) => (sensors[id] !== undefined && sensors[id] !== '' ? Number(sensors[id]) : undefined);
    const facts = [];
    // standing still the mower switches gps off, "off" there says nothing
    if (driving || gps !== 'none') {
      facts.push({
        key: 'gps',
        label: 'GPS',
        value: gps === 'none' ? this._t(driving ? 'no fix' : 'off') : `${this._fmt(acc * 100, 1)} cm · ${this._t(GPS_QUALITY_LABEL[gps])}`,
        // only an rtk fix is good while driving
        warn: driving && gps !== 'fix',
      });
    }
    if (driving) facts.push({key: 'speed', label: this._t('Speed'), value: `${this._fmt(this._speed, 2)} m/s`});
    if (progress?.leftovers) {
      facts.push({key: 'progress', label: this._t('Progress'), value: this._t('leftovers of the last mow'), wide: true});
    } else if (progress) {
      const left = progress.secondsLeft !== null ? ` · ${this._t('{time} left', {time: this._duration(progress.secondsLeft)})}` : '';
      facts.push({key: 'progress', label: this._t('Progress'), value: `${Math.round(progress.fraction * 100)} %${left}`, wide: true});
    }
    if (charging && num('om_charge_current') !== undefined)
      facts.push({key: 'charging', label: this._t('Charging'), value: `${this._fmt(num('om_charge_current'), 1)} A`});
    if (num('om_v_battery') !== undefined) facts.push({key: 'battery', label: this._t('Battery'), value: `${this._fmt(num('om_v_battery'), 1)} V`});
    if (state.rain_detected) facts.push({key: 'rain', label: this._t('Rain'), value: this._t('detected'), warn: true});
    // the app and the correction data for gps come over it
    if (dash?.wifi !== undefined && app) {
      const level = app.coverage.wifiLevel(dash.wifi);
      facts.push({key: 'wifi', label: this._t('Wi-Fi'), value: `${dash.wifi} dBm · ${this._t(app.status.WIFI_LEVEL_LABEL[level])}`, warn: level === 'bad'});
    }
    const hide = new Set(this._config.hide ?? []);
    this._facts($('.facts.info'), [...facts.filter((f) => !hide.has(f.key)), ...this._entityFacts()]);
    this._facts($('.facts.temps'), hide.has('temperatures') ? [] : this._temperatures(data.sensor_infos ?? {}, sensors));

    // the mower still offers start while the emergency stop is active, it has to be reset first
    const off = (name) => !live || !this._has(name) || emergency;
    const button = (name) => $(`[data-button="${name}"]`);
    // resetting the emergency stop from here is a choice (the integration's button for it switched on) and asked
    // twice: one tap on a wall tablet doesn't release a mower someone stands at
    const canReset = emergency && !!data.reset_emergency;
    if (!canReset && this._confirmStop) this._askStop(false);
    const reset = button('ask_reset_emergency');
    reset.hidden = !canReset || this._confirmStop;
    this._button(reset, {icon: 'warning', label: this._t('Reset emergency'), disabled: !live});
    const confirmStop = $('.resetStop');
    confirmStop.hidden = !canReset || !this._confirmStop;
    confirmStop.querySelector('span').textContent = this._t('Reset the emergency stop? Only with nobody at the mower, it may drive on.');
    this._button(button('reset_emergency'), {icon: 'warning', label: this._t('Reset it'), disabled: !live});
    button('cancel_reset_emergency').textContent = this._t('Cancel');
    this._button(button('start'), {icon: 'play', label: this._t('Start'), disabled: off('start')});
    const paused = this._pauseDoes() === 'continue';
    // stopping goes out whatever the action list says
    // it got to it
    if (live && current !== 'IDLE' && current !== 'PAUSED') this._startedAt = -Infinity;
    const starting = this._startPending || performance.now() - this._startedAt < START_TAKES;
    const mows = live && !emergency && (current === 'MOWING' || current === 'PAUSED');
    // nothing heard from the mower, but Home Assistant is there and tries: it may still drive
    const quiet = !live && !this._linkLost;
    // MowBite OS has nothing that ends a drive to a place
    const stops = STOPS.has(current) || (current === 'IDLE' && !!state.current_sub_state && state.current_sub_state !== 'DRIVING');
    const says = paused ? 'Continue' : stops ? 'Stop' : 'Pause';
    if (says !== this._pauseSays) {
      // the first state of a mower changes nothing a tap could have been meant for
      if (this._pauseSays !== undefined) this._pauseChangedAt = performance.now();
      this._pauseSays = says;
    }
    this._button(
      button('pause'),
      paused
        ? {icon: 'play', label: this._t(says), disabled: off('continue')}
        : {icon: 'pause', label: this._t(says), disabled: !quiet && (stops ? !live || emergency : off('pause') && !mows && !(live && !emergency && starting))},
    );
    this._button(button('home'), {icon: 'home', label: this._t('Go home'), disabled: !quiet && off('home') && !mows});
    const undo = (name) => (this._skip?.name === name ? this._t('Undo ({n} s)', {n: this._skip.left}) : null);
    this._button(button('skip'), {icon: 'skip', label: undo('skip_area') ?? this._t('Skip area'), disabled: off('skip_area')});
    const skipPath = button('skip_path');
    skipPath.hidden = !(live && current === 'MOWING' && this._has('skip_path') && !emergency);
    skipPath.title = this._t('The mower leaves the rest of the outline pass or lanes it is on and goes on with the next ones.');
    this._button(skipPath, {icon: 'skip', label: undo('skip_path') ?? this._t('Skip this path'), disabled: false});

    const canResetJob = live && this._has('reset_job') && !emergency;
    if (!canResetJob) this._confirmReset = false;
    button('ask_reset_job').hidden = !canResetJob || this._confirmReset;
    button('ask_reset_job').textContent = this._t('Drop the interrupted job');
    const confirm = $('.resetJob:not(.resetStop)');
    confirm.hidden = !canResetJob || !this._confirmReset;
    confirm.querySelector('span').textContent = this._t('Drop the interrupted job? The next start mows from the beginning.');
    button('reset_job').textContent = this._t('Drop it');
    button('cancel_reset_job').textContent = this._t('Cancel');

    this._updateLeftovers($('.leftovers'), live && this._has('start') && !emergency);
    this._updateToday($('.today'), data);
  }

  // idle in the dock: what the last mow left, and mowing just that (with the MowBite Planner)
  _updateLeftovers(el, shown) {
    const known = !!this._dash?.methods?.has('planner.leftovers');
    el.hidden = !shown || !known || this._config.leftovers === false;
    if (el.hidden) return;
    const live = !!this._data?.available && !this._linkLost;
    const state = this._leftovers ?? {};
    const found = state.found;
    const map = this._mapData;
    const name = (id) => map?.areas?.find((a) => a.id === id)?.properties?.name || this._t('unnamed');
    const m2 = (v) => this._fmt(v, v < 1 ? 2 : 1);
    const left = found?.areas.filter((a) => a.passes > 0) ?? [];
    let html = '';
    if (!found) {
      html += `<button class="leftoversButton" data-button="check_leftovers"${!live || state.busy ? ' disabled' : ''}>${escape(
        state.busy ? this._t('Looking at the track…') : this._t('Check the last mow for leftovers'),
      )}</button>`;
    } else {
      const notes = found.areas.filter((a) => a.passes === 0 && a.message);
      html += `<span>${escape(
        left.length === 0
          ? this._t('Nothing worth another pass is left from the last mow.')
          : this._t('{m2} m² left in {n} passes: {areas}.', {
              m2: m2(found.m2),
              n: found.passes,
              areas: left.map((a) => `${name(a.id)} (${m2(a.m2)} m²)`).join(', '),
            }),
      )}${notes.length ? `<small>${escape(notes.map((a) => `${name(a.id)}: ${a.message}`).join(' · '))}</small>` : ''}</span>`;
      if (left.length > 0 && !state.started)
        html += `<button class="leftoversButton" data-button="mow_leftovers"${!live || state.busy ? ' disabled' : ''}>${escape(
          state.busy ? this._t('Starting…') : this._t('Mow just the leftovers'),
        )}</button>`;
      if (state.started) html += `<small>${escape(this._t('Started. The mower drives only those passes and skips the areas with nothing left.'))}</small>`;
      else html += `<button class="leftoversButton" data-button="close_leftovers"${state.busy ? ' disabled' : ''}>${escape(this._t('Close'))}</button>`;
    }
    if (state.error) html += `<span class="error">${escape(state.error)}</span>`;
    this._html(el, html);
  }

  // today: the left out start, maintenance due, what was mowed, the next start and the last runs (the app's "Today")
  _updateToday(el, data) {
    const dash = this._dash;
    const app = this._app;
    const recent = dash?.recent;
    const missed = dash?.missed ?? null;
    const planned = dash?.planned(data.datum) ?? null;
    const due = dash?.due ?? [];
    el.hidden = this._config.today === false || !app || !(recent || planned || missed || due.length > 0);
    if (el.hidden) return;
    const $ = (s) => el.querySelector(s);
    const {dates, events, stats, schedule} = app;
    $('.todayHead h2').textContent = this._t('Today');

    const missedBox = $('.schedMissed');
    missedBox.hidden = !missed;
    if (missed) {
      const today = dates.dayKey(new Date(missed.t * 1000)) === dates.dayKey(new Date());
      missedBox.querySelector('strong').textContent = today
        ? this._t('Scheduled start at {time}', {time: dates.clock(missed.t)})
        : this._t('Scheduled start yesterday at {time}', {time: dates.clock(missed.t)});
      missedBox.querySelector('a span').textContent = this._t(schedule.scheduleLogText(missed), {detail: missed.detail ?? ''});
      missedBox.querySelector('button').title = this._t('Close');
    }
    const dueBox = $('.maintenance');
    dueBox.hidden = !due.length;
    if (due.length) {
      dueBox.querySelector('strong').textContent = this._t('Maintenance due');
      dueBox.querySelector('a span').textContent = due
        .map((d) => `${this._t(stats.PARTS[d.key].label)}: ${this._t('{used} of {due} h', {used: this._fmt(d.used, d.used < 10 ? 1 : 0), due: d.due})}`)
        .join(' · ');
    }

    const numbers = $('.todayNumbers');
    numbers.hidden = !recent;
    const runs = recent?.runs ?? [];
    if (recent) {
      const mowed = runs.reduce((s, r) => s + r.bladeSeconds, 0);
      const problems = runs.reduce((s, r) => s + r.problems, 0);
      $('.mowed').textContent = mowed ? dates.duration(mowed) : '0 min';
      $('.mowedLabel').textContent = this._t('mowed');
      $('.runCount').textContent = runs.length;
      $('.runLabel').textContent = runs.length === 1 ? this._t('run') : this._t('runs');
      $('.problemsBox').classList.toggle('bad', problems > 0);
      $('.problemCount').textContent = problems;
      $('.problemLabel').textContent = problems === 1 ? this._t('problem') : this._t('problems');
    }
    const next = $('.nextRun');
    next.hidden = !planned;
    if (planned) next.textContent = this._t('Next start: {when}', {when: `${dates.dayLabel(planned)}, ${dates.clock(planned.getTime() / 1000)}`});

    // the one under way is the status above
    const finished = (recent?.latest ?? []).filter((r) => r.outcome !== 'running');
    $('.runsLabel').hidden = !finished.length;
    $('.runsLabel').textContent = finished.length > 1 ? this._t('Last runs') : this._t('Last run');
    const list = $('.runList');
    list.hidden = !finished.length;
    const shown = finished.slice(0, this._moreRuns ? 6 : 3).map((run) => {
      const outcome = events.OUTCOMES[run.outcome];
      const day = new Date(run.start * 1000);
      const today = dates.dayKey(day) === dates.dayKey(new Date());
      const where =
        (run.areas.join(', ') || this._t('no area')) +
        (run.bladeSeconds > 0 ? ` · ${this._t('mowed {time}', {time: dates.duration(run.bladeSeconds)})}` : '');
      return (
        `<div class="lastRun run-${outcome.tone}"><div><strong>${escape(`${today ? '' : `${dates.dayLabel(day)}, `}${dates.clock(run.start)} – ${dates.clock(run.end)}`)}</strong>` +
        `<span class="dim">${escape(where)}</span></div><span class="badge">${escape(this._t(outcome.label))}</span></div>`
      );
    });
    if (finished.length > 3)
      shown.push(`<button class="moreRuns" data-button="more_runs">${escape(this._moreRuns ? this._t('Show less') : this._t('Show more'))}</button>`);
    this._html(list, shown.join(''));
  }

  _duration(seconds) {
    return this._app ? this._app.dates.duration(seconds) : `${Math.round(seconds / 60)} min`;
  }
}

// home assistant's frontend swaps window.customElements for a scoped registry while it starts. this file can come
// before that (the start page loads it early), and an element defined then is missing from the registry the dashboard
// asks: "configuration error". so the card waits for the frontend's own elements before it defines itself
// the editor's words in German, by their English
const EDITOR_DE = {
  Mower: 'Mäher',
  'Other mowers to switch to in the card': 'Weitere Mäher zum Umschalten in der Karte',
  Look: 'Aussehen',
  Map: 'Karte',
  "Map style (garden without the MowBite address: pictures by the areas' names)":
    'Kartenstil (Garten ohne MowBite-Adresse: Bilder nach den Namen der Flächen)',
  'Map height (empty: square like in the app)': 'Kartenhöhe (leer: quadratisch wie in der App)',
  'Status and buttons': 'Status und Buttons',
  'Today: what was mowed, the last runs, the next start': 'Heute: was gemäht wurde, die letzten Mähvorgänge, der nächste Start',
  'Check the last mow for leftovers': 'Letzten Mähvorgang auf Reste prüfen',
  'Blur behind the glass (slower on old tablets)': 'Unschärfe hinter dem Glas (langsamer auf alten Tablets)',
  "The camera's live picture while the mower mows (mowers with a camera)": 'Live-Bild der Kamera, solange der Mäher mäht (Mäher mit Kamera)',
  "The mower's values in the status": 'Werte des Mähers im Status',
  'Other values in the status': 'Weitere Werte im Status',
  'Leave out of the status': 'Im Status weglassen',
  'Frosted glass': 'Milchglas',
  Dark: 'Dunkel',
  Light: 'Hell',
  'Like Home Assistant': 'Wie Home Assistant',
  'As set in the integration': 'Wie in der Integration eingestellt',
  'As set in the MowBite app': 'Wie in der MowBite-App eingestellt',
  'While the mower drives': 'Wenn der Mäher fährt',
  Always: 'Immer',
  Never: 'Nie',
  Plain: 'Schlicht',
  Garden: 'Garten',
  Speed: 'Tempo',
  Progress: 'Fortschritt',
  Charging: 'Ladestrom',
  'Battery voltage': 'Akkuspannung',
  Rain: 'Regen',
  'Wi-Fi': 'WLAN',
  Temperatures: 'Temperaturen',
};

// what of the mower's own entities can stand in the status: values, not its buttons
// (a button shows when it was last pressed, a tap on it presses it in its dialog)
const EDITOR_DOMAINS = ['sensor', 'binary_sensor', 'switch', 'select', 'number', 'button'];

// the entities whose values come from the MowBite app (its address set in the integration), by their translation key
const APP_ENTITY_KEYS = new Set([
  'app_version',
  'cpu_temperature',
  'memory_free',
  'disk_free',
  'booted',
  'schedule',
  'schedule_started',
  'schedule_skipped',
  'blade_time_per_charge',
  'wifi_signal',
  'next_start',
  'blade_time_total',
  'mowing_distance_total',
  'distance_total',
  'runs_total',
  'blade_time_today',
  'runs_today',
  'blade_change_in',
  'cleaning_in',
  'blade_change_due',
  'cleaning_due',
  'blade_done',
  'cleaning_done',
  'skip_today',
  'end_pause',
  'schedule_enabled',
  'skip_rain',
  'skip_forecast',
  'blade_interval',
  'cleaning_interval',
  'min_battery',
]);

// not offered for the status: what's set rather than shown, and the yes/no for reminders (the hours left say it)
const EDITOR_LEAVE_OUT = new Set(['blade_interval', 'cleaning_interval', 'blade_change_due', 'cleaning_due']);

// the registry entries of the mower's device, the mower's own among them
function mowerDeviceEntities(hass, mowerId) {
  const device = hass?.entities?.[mowerId]?.device_id;
  return device ? Object.values(hass.entities).filter((e) => e.device_id === device) : [];
}

// the mower's entities as options {value, label}, named without the mower's name in front, the app's marked
function mowerEntityOptions(hass, mowerId, appMark = '(MowBite app)') {
  const entities = mowerDeviceEntities(hass, mowerId);
  if (!entities.length) return [];
  const mower = hass.states[mowerId]?.attributes.friendly_name;
  return entities
    .filter((e) => e.entity_id !== mowerId && hass.states[e.entity_id])
    .filter((e) => EDITOR_DOMAINS.includes(e.entity_id.split('.')[0]) && !EDITOR_LEAVE_OUT.has(e.translation_key))
    .map((e) => {
      // the entity's own name, without the mower's (or its full one cut short by it)
      const name = hass.states[e.entity_id].attributes.friendly_name ?? e.entity_id;
      const own = e.name || (mower && name.startsWith(`${mower} `) ? name.slice(mower.length + 1) : name);
      return {value: e.entity_id, label: APP_ENTITY_KEYS.has(e.translation_key) ? `${own} ${appMark}` : own};
    })
    .sort((a, b) => a.label.localeCompare(b.label));
}

class MowbiteCardEditor extends HTMLElement {
  setConfig(config) {
    this._config = config;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (this._form) this._form.hass = hass;
    else this._render();
  }

  _render() {
    if (!this._hass || !this._config) return;
    if (!this._form) {
      this._form = document.createElement('ha-form');
      this._form.addEventListener('value-changed', (ev) => this._changed(ev.detail.value));
      this.appendChild(this._form);
    }
    const de = (this._hass.locale?.language || this._hass.language || 'en').toLowerCase().startsWith('de');
    const t = (text) => (de && EDITOR_DE[text]) || text;
    const options = mowerEntityOptions(this._hass, this._config.entity, de ? '(MowBite-App)' : '(MowBite app)');
    const own = new Set(options.map((o) => o.value));
    const ids = (this._config.entities ?? []).map((item) => (typeof item === 'string' ? item : item?.entity)).filter(Boolean);
    const list = (values) => values.map(([value, label]) => ({value, label: t(label)}));
    const select = (values, multiple = false) => ({select: {mode: multiple ? 'list' : 'dropdown', multiple, options: list(values)}});
    this._form.hass = this._hass;
    this._form.schema = [
      {name: 'entity', required: true, selector: {entity: {domain: 'lawn_mower', integration: 'mowbite'}}},
      {name: 'mowers', selector: {entity: {multiple: true, domain: 'lawn_mower', integration: 'mowbite'}}},
      {
        name: 'theme',
        selector: select([
          ['frost', 'Frosted glass'],
          ['aurora', 'Aurora'],
          ['sunny', 'Sunny'],
          ['openmower', 'OpenMower'],
          ['dark', 'Dark'],
          ['light', 'Light'],
          ['auto', 'Like Home Assistant'],
        ]),
      },
      {
        name: 'map',
        selector: select([
          ['integration', 'As set in the integration'],
          ['app', 'As set in the MowBite app'],
          ['auto', 'While the mower drives'],
          ['always', 'Always'],
          ['never', 'Never'],
        ]),
      },
      {
        name: 'map_style',
        selector: select([
          ['app', 'As set in the MowBite app'],
          ['plain', 'Plain'],
          ['garden', 'Garden'],
        ]),
      },
      {name: 'map_height', selector: {number: {min: 150, max: 1000, step: 10, mode: 'box', unit_of_measurement: 'px'}}},
      {name: 'status', selector: {boolean: {}}},
      {name: 'today', selector: {boolean: {}}},
      {name: 'leftovers', selector: {boolean: {}}},
      {name: 'blur', selector: {boolean: {}}},
      {name: 'camera', selector: {boolean: {}}},
      ...(options.length
        ? [{name: 'mower_entities', selector: {select: {mode: 'list', multiple: true, options}}}]
        : []),
      {name: 'other_entities', selector: {entity: {multiple: true}}},
      {
        name: 'hide',
        selector: select(
          [
            ['gps', 'GPS'],
            ['speed', 'Speed'],
            ['progress', 'Progress'],
            ['charging', 'Charging'],
            ['battery', 'Battery voltage'],
            ['rain', 'Rain'],
            ['wifi', 'Wi-Fi'],
            ['temperatures', 'Temperatures'],
          ],
          true,
        ),
      },
    ];
    // the card's own defaults, so the switches show what the card does
    this._form.data = {
      theme: 'frost',
      map: 'integration',
      map_style: 'app',
      status: true,
      today: true,
      leftovers: true,
      blur: true,
      camera: true,
      ...this._config,
      mower_entities: ids.filter((id) => own.has(id)),
      other_entities: ids.filter((id) => !own.has(id)),
    };
    this._form.computeLabel = (schema) =>
      t(
        {
          entity: 'Mower',
          mowers: 'Other mowers to switch to in the card',
          theme: 'Look',
          map: 'Map',
          map_style: "Map style (garden without the MowBite address: pictures by the areas' names)",
          map_height: 'Map height (empty: square like in the app)',
          status: 'Status and buttons',
          today: 'Today: what was mowed, the last runs, the next start',
          leftovers: 'Check the last mow for leftovers',
          blur: 'Blur behind the glass (slower on old tablets)',
          camera: "The camera's live picture while the mower mows (mowers with a camera)",
          mower_entities: "The mower's values in the status",
          other_entities: 'Other values in the status',
          hide: 'Leave out of the status',
        }[schema.name],
      );
  }

  // the ticked ones of the mower first, then the others, with a name given in YAML kept
  _changed(value) {
    const given = new Map(
      (this._config.entities ?? []).filter((item) => typeof item === 'object' && item?.entity).map((item) => [item.entity, item]),
    );
    const {mower_entities: mine = [], other_entities: others = [], ...config} = value;
    const entities = [...mine, ...others.filter((id) => !mine.includes(id))].map((id) => given.get(id) ?? id);
    if (entities.length) config.entities = entities;
    else delete config.entities;
    if (!config.hide?.length) delete config.hide;
    if (!config.mowers?.length) delete config.mowers;
    this._config = config;
    this.dispatchEvent(new CustomEvent('config-changed', {detail: {config}, bubbles: true, composed: true}));
  }
}

function defineCard() {
  if (customElements.get('mowbite-card')) return;
  customElements.define('mowbite-card', MowbiteCard);
  if (!customElements.get('mowbite-card-editor')) customElements.define('mowbite-card-editor', MowbiteCardEditor);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: 'mowbite-card',
    name: 'MowBite',
    description: 'Your mower the way the MowBite app shows it',
    preview: true,
    documentationURL: 'https://github.com/mkaaaaaay/mowbite-ha',
  });
}

// asked again and again: window.customElements is looked up each time, so this sees the registry once it's swapped
const startedAt = Date.now();
(function waitForFrontend() {
  if (customElements.get('ha-card') || Date.now() - startedAt > 30000) defineCard();
  else setTimeout(waitForFrontend, 100);
})();
