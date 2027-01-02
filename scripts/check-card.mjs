// What the card writes into the page from the mower, its planner and its own pictures, tried in a real browser:
// node scripts/check-card.mjs (needs Chrome or Chromium, CHROME=<path> for another one)
import {execFile} from 'node:child_process';
import {existsSync, readFileSync} from 'node:fs';
import {createServer} from 'node:http';
import {dirname, join} from 'node:path';
import {fileURLToPath} from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const card = readFileSync(join(root, 'custom_components/mowbite/frontend/mowbite-card.js'), 'utf8');

// runs in the page, with the card's own functions
const checks = `
const results = [];
const check = (name, ok, detail = '') => results.push({name, ok: !!ok, detail: String(detail)});
const HIT = 'window.hit = (window.hit ?? 0) + 1';
const evil = \`0)"><img src=x onerror="\${HIT}"><g x="\`;

// svg from the mower's pictures, put into the page the way the card does
const host = document.body.appendChild(document.createElementNS(svgNS, 'svg'));
const put = (text) => {
  const clean = cleanSvgText(text);
  host.innerHTML = clean;
  return clean;
};
const foreign = () => [...host.querySelectorAll('*')].filter((el) => el.namespaceURI !== svgNS).map((el) => el.localName);
// links that leave the picture: anything but #id in href or xlink:href, also set by animation
const outside = () =>
  [...host.querySelectorAll('*')].flatMap((el) =>
    [...el.attributes]
      .filter((a) => /^(xlink:)?href$/i.test(a.name) || (/^(to|from|values|by)$/i.test(a.name) && /href/i.test(el.getAttribute('attributeName') ?? '')))
      .filter((a) => !a.value.trim().startsWith('#'))
      .map((a) => el.localName + ' ' + a.name + '=' + a.value),
  );
for (const [name, text] of [
  ['comment in desc', \`<desc><!--><img src="x" onerror="\${HIT}"/>--></desc>\`],
  ['comment in title', \`<title><!--><img src="x" onerror="\${HIT}"/>--></title>\`],
  ['comment in g', \`<g><!--><img src="x" onerror="\${HIT}"/>--></g>\`],
  ['text in desc', \`<desc>&lt;img src="x" onerror="\${HIT}"&gt;</desc>\`],
  ['cdata', \`<text><![CDATA[<img src="x" onerror="\${HIT}">]]></text>\`],
  ['cdata in desc', \`<desc><![CDATA[<img src="x" onerror="\${HIT}">]]></desc>\`],
  ['processing instruction', \`<?xml-stylesheet href="javascript:\${HIT}"?><path d="M0 0"/>\`],
  ['html by prefix', \`<h:img xmlns:h="http://www.w3.org/1999/xhtml" src="x" onerror="\${HIT}"/>\`],
  ['svg by prefix', \`<s:script xmlns:s="\${svgNS}">\${HIT}</s:script><s:path xmlns:s="\${svgNS}" onclick="\${HIT}" d="M0 0"/>\`],
  ['script', \`<script>\${HIT}</script>\`],
  ['foreignObject', \`<foreignObject><img xmlns="http://www.w3.org/1999/xhtml" src="x" onerror="\${HIT}"/></foreignObject>\`],
  ['handler', \`<path d="M0 0" onload="\${HIT}" onclick="\${HIT}"/>\`],
  ['link', \`<use href="javascript:\${HIT}"/><use xlink:href="data:image/svg+xml,x"/>\`],
  ['animated link', \`<use><animate attributeName="href" to="javascript:\${HIT}"/></use>\`],
  ['data link', \`<use xlink:href="data:image/svg+xml,&lt;svg xmlns='http://www.w3.org/2000/svg'&gt;&lt;image href='x' onerror='\${HIT}'/&gt;&lt;/svg&gt;#a"/>\`],
  ['web link', \`<use href="http://example.invalid/a.svg#a"/><image href="https://example.invalid/x.png"/>\`],
  ['anchor', \`<a href="javascript:\${HIT}"><path d="M0 0"/></a>\`],
  ['style', \`<style>@import url(http://example.invalid/x.css); path { fill: url(http://example.invalid/x#y) }</style>\`],
  ['set link', \`<use><set attributeName="xlink:href" to="data:x"/><animate attributeName="href" values="#a;javascript:\${HIT}"/></use>\`],
  ['split scheme', \`<use href="java&#10;script:\${HIT}"/>\`],
]) {
  const clean = put(text);
  const left = [...foreign(), ...outside()];
  check('svg: ' + name, !left.length && !/<!|<\\?|onerror|onload|onclick|javascript:|script|<style|url\\(http/i.test(clean), clean + ' ' + left);
}
const kept = put('<g transform="rotate(5)"><path d="M0 0L1 1" fill="#fff"/><text x="1">A &amp; B</text><animateTransform attributeName="transform" type="rotate" from="0" to="9" dur="1s"/><!-- note --></g>');
check('svg: what draws stays', host.querySelector('g > path') && host.querySelector('text')?.textContent === 'A & B' && host.querySelector('animateTransform') && !kept.includes('note'), kept);

// the bundled pictures' output is cleaned like the mower's own: a value they took over from the map can't add a handler
const bundled = new BundledArt();
bundled.ops = Promise.resolve({
  mower: () => ({fit: 1, side: false, upright: false, svg: \`<g transform="rotate(0)"><animate onbegin="\${HIT}"/></g><path d="M0 0" onload="\${HIT}"/>\`}),
  areas: () => ({defs: \`<pattern id="p" patternTransform="rotate(0"><image href="x" onerror="\${HIT}"/></pattern>\`, things: {}, over: {}, fills: {a: 'x" onload="y'}, edges: {}}),
});
const bundledMower = await bundled.call('mower', 'k', {});
const bundledAreas = await bundled.call('areas', {});
check('bundled pictures: cleaned', !/onbegin|onload|onerror/.test(bundledMower.svg + bundledAreas.defs) && !bundledAreas.fills.a, bundledMower.svg + ' ' + bundledAreas.defs + ' ' + JSON.stringify(bundledAreas.fills));

// what comes next to the svg
const mower = cleanArt('mower', {key: evil, fit: evil, side: evil, upright: 1, svg: '<path d="M0 0"/>'});
check('art: mower', mower.fit === null && mower.side === false && mower.upright === false && !JSON.stringify(mower).includes('onerror'), JSON.stringify(mower));
const real = cleanArt('mower', {fit: 0.72, side: true, upright: false, svg: '<path d="M0 0"/>'});
check('art: a real mower', real.fit === 0.72 && real.side === true && real.svg.includes('<path'), JSON.stringify(real));
const dock = cleanArt('dock', {key: evil, real: {length: evil, pins: 0.09}, svg: '<circle r="1"/>'});
check('art: dock', dock.real === null && !JSON.stringify(dock).includes('onerror'), JSON.stringify(dock));
check('art: a real dock', cleanArt('dock', {real: {length: 0.62, width: 0.46, pins: 0.09}, svg: ''}).real?.length === 0.62);
const backsIn = cleanArt('dock', {real: {length: 0.5, behind: 0.046, pins: evil}, svg: ''}).real;
check('art: a dock the mower backs into', backsIn?.behind === 0.046 && !('pins' in backsIn) && cleanArt('dock', {real: {length: 0.5, behind: evil}, svg: ''}).real === null, JSON.stringify(backsIn));
const {sign} = cleanArt('mower', {svg: '', sign: \`<g onclick="\${HIT}"><circle r="1"><animate attributeName="r" values="1;2" dur="1s"/></circle></g>\`});
check('art: the charging sign', /<animate /.test(sign) && !/onclick/.test(sign), sign);
// what 1.5.0-preview.36 writes for a group without a name keeps what's in it, cleaned
const unnamed = cleanSvgText(\`<undefined><g onclick="\${HIT}"><undefined><path d="M0 0"/><img src="x"/></undefined></g></undefined>\`);
check('art: an unnamed group', unnamed === '<g><path d="M0 0"/></g>', unnamed);
const body = cleanArt('body', {width: 0.4, front: 0.4, rear: 0.2, blade: evil, bladeAhead: evil, outline: [[evil, 0], [1, 1], [0, 1]]});
check('art: body', body && body.blade === 0 && body.bladeAhead === 0 && !body.outline, JSON.stringify(body));
check('art: no body', cleanArt('body', {width: evil, front: 1, rear: 1}) === null && cleanArt('body', evil) === null);
check('art: no object', cleanArt('mower', evil) === null);
const life = cleanArt('life', {lawn: \`<desc><!--><img src="x" onerror="\${HIT}"/>--></desc><path d="M0 0"/>\`, covers: [{cx: evil, cy: 1, r: 1}]});
check('art: life', !/img|<!/.test(life.lawn) && life.covers.length === 0, JSON.stringify(life));

// the map's layers that take the mower's and the planner's numbers
const section = document.body.appendChild(document.createElement('div'));
section.style.cssText = 'width:400px;height:300px';
const map = new MowbiteMap(section);
map.view = {x: -10, y: -10, w: 20, h: 20};
const drawn = (layer) => [...layer.children].map((el) => el.localName + ':' + (el.getAttribute('points') ?? el.getAttribute('transform') ?? el.getAttribute('cx')));
const html = () => section.querySelectorAll('img, foreignObject, script').length;

map.setLeftovers([[[0, 0], [1, 1]], [[evil, 0], [2, 2], [3, 3]], evil, [evil], null]);
check('leftovers', map.leftoverLayer.children.length === 5 && drawn(map.leftoverLayer)[0] === 'polyline:0,0 1,-1' && drawn(map.leftoverLayer)[1] === 'polyline:2,-2 3,-3' && !html(), drawn(map.leftoverLayer));
map.setLeftovers(evil);
check('leftovers: no list', map.leftoverLayer.children.length === 0);

map.setTight([[1, 2, 0.03], [evil, 2, 0.03], [1, evil], evil, null]);
check('tight places', map.tightLayer.children.length === 1 && map.tightLayer.firstElementChild.getAttribute('cy') === '-2' && !html(), drawn(map.tightLayer));
map.setTight(evil);
check('tight places: no list', map.tightLayer.children.length === 0);

const docks = (stations) => {
  map.setMap({areas: [], docking_stations: stations});
  return drawn(map.docks);
};
let stations = docks([
  {position: {x: 1, y: 2}, heading: 0},
  {position: {x: evil, y: 2}, heading: 0},
  {position: {x: 1, y: 2}, heading: evil},
  {position: evil},
  evil,
  null,
]);
check('docks', stations.length === 1 && stations[0].startsWith('g:translate(1 -2)') && !html(), stations);
map.dockIcon = {asked: '', svg: '<circle r="1"/>', real: {length: 0.62, pins: 0.09}};
stations = docks([{position: {x: 1, y: 2}, heading: 0}, {position: {x: evil, y: 2}, heading: 0}]);
check('docks: a real station', stations.length === 1 && stations[0].includes('rotate(0)') && map.docks.querySelector('circle') && !html(), stations);
map.dockIcon = {asked: '', svg: '<circle r="1"/>', real: {length: evil, pins: 0.09}};
stations = docks([{position: {x: 1, y: 2}, heading: 0}]);
check('docks: sizes that are no numbers', stations.length === 1 && !stations[0].includes('rotate') && !html(), stations);
map.dockIcon = {real: {length: 0.5, behind: 0.1}, svg: '<circle r="1"/>'};
stations = docks([{position: {x: 1, y: 2}, heading: Math.PI / 2}]);
check('docks: one the mower backs into', /translate\\(1(\\.0+\\d*)? -2\\.1\\) rotate\\(-90\\)/.test(stations[0]), stations);
docks(evil);
check('docks: no list', map.docks.children.length === 0);

// the icons move only while there's something to see
const asked = [];
const until = async (is) => {
  for (let n = 0; n < 100 && !is(); n++) await new Promise((resolve) => setTimeout(resolve, 10));
};
map.box = {width: 400, height: 300};
map.setArt({
  id: 'test',
  call: async (op, ...args) => {
    asked.push([op, ...args]);
    if (op === 'mower') return cleanArt(op, {side: true, upright: true, svg: '<path class="art" d="M0 0"/>', sign: args[1].charging ? '<circle class="sign" r="1"/>' : ''});
    if (op === 'dock') return cleanArt(op, {svg: '<circle class="dockArt" r="1"/>'});
    return null;
  },
});
const doing = (more) => map.setDoing({live: true, speed: 0, charging: false, awaited: false, ...more});
docks([{position: {x: 1, y: 2}, heading: 0}]);
map.setPose({x: 1, y: 2, heading: Math.PI}, false);
await until(() => map.pose);
doing({charging: true});
await until(() => map.sign.querySelector('.sign'));
const turnOf = () => map.mower.querySelector('.turn').style.transform;
check('icons: the charging sign beside a figure that looks away from it', map.sign.querySelector('.sign') && turnOf() === 'scaleX(1)', turnOf());
check('icons: on the charger they move a moment', !map.mowerSvg.animationsPaused() && map.restTimer);
map.restIcons();
check('icons: then they rest', map.mowerSvg.animationsPaused() && map.mowerSvg.getCurrentTime() === REST_AFTER, map.mowerSvg.getCurrentTime());
doing({speed: 0.32});
check('icons: driving they move', !map.mowerSvg.animationsPaused() && map.speed === 0.3 && !map.sign.firstChild, map.speed);
await until(() => map.mower.querySelector('.art'));
const walking = map.mower.firstElementChild;
doing({speed: 0.36});
check('icons: about the same speed is the same drawing', map.speed === 0.3 && map.mower.firstElementChild === walking);
doing({speed: 0.6});
check('icons: the one there stays until the next came', map.speed === 0.6 && map.mower.firstElementChild === walking);
doing({speed: 0.6, live: false});
check('icons: without news from the mower they rest', map.mowerSvg.animationsPaused() && map.speed === 0);
doing({speed: 0.3, awaited: true});
await until(() => map.dockSvg.querySelector('.dock'));
const dockThere = map.dockSvg.querySelector('.dock');
map.setView({x: -5, y: -5, w: 10, h: 10});
check('icons: zooming keeps the dock and only places it anew', map.dockSvg.querySelector('.dock') === dockThere && /scale/.test(dockThere.getAttribute('transform')));
check('icons: the dock moves in a layer of its own', map.dockSvg.querySelector('.dock') && map.dockSvg.style.display === '' && asked.some(([op, , o]) => op === 'dock' && o?.awaited === true));
map.setLight(true);
await until(() => !map.dockSvg.querySelector('.dock'));
check('icons: on a light card all stand still', map.mowerSvg.animationsPaused() && !map.dockSvg.querySelector('.dock') && map.dockSvg.style.display === 'none' && map.docks.children.length === 1);
map.setLight(false);
check('icons: and move again without', !map.mowerSvg.animationsPaused());
map.seen = false;
map.onStill();
await until(() => !map.dockSvg.querySelector('.dock'));
check('icons: scrolled out of sight they rest, the dock too', map.mowerSvg.animationsPaused() && !map.dockSvg.querySelector('.dock'));
map.seen = true;
map.onStill();
check('icons: and move again in sight', !map.mowerSvg.animationsPaused());
map.box = {width: 0, height: 0};
map.onStill();
await until(() => !map.dockSvg.querySelector('.dock'));
check('icons: of a map not shown they rest, the dock too', map.mowerSvg.animationsPaused() && !map.dockSvg.querySelector('.dock'));
map.setDoing({live: false, speed: 0, charging: false, awaited: false});
map.setArt(null);

// a mower icon whose fit is no number
map.mowerIcons.set('', {meta: {fit: evil, side: evil, upright: false}, drawings: new Map()});
map.pose = {x: 0, y: 0, heading: 0};
map.drawMower();
check('mower icon', map.mower.querySelector('.mower') && !html(), map.mower.innerHTML);

// the mower switch: the card's mowers by their names, the status entities of its own mower become the picked one's
const entry = (entity_id, device_id, translation_key) => [entity_id, {entity_id, device_id, platform: 'mowbite', translation_key}];
const ids = ['lawn_mower.a', 'lawn_mower.b', 'sensor.a_volts', 'sensor.b_volts', 'sensor.a_only', 'sensor.else'];
// what the cards send to the integration, nothing answers here
const sent = [];
const hass = {
  callWS: (msg) => (sent.push(msg), new Promise(() => {})),
  states: Object.fromEntries(ids.map((id) => [id, {entity_id: id, state: '1', attributes: {friendly_name: id === 'lawn_mower.b' ? evil : id}}])),
  entities: Object.fromEntries([
    entry('lawn_mower.a', 'A'),
    entry('lawn_mower.b', 'B'),
    entry('sensor.a_volts', 'A', 'battery_voltage'),
    entry('sensor.b_volts', 'B', 'battery_voltage'),
    entry('sensor.a_only', 'A', 'rain'),
    entry('sensor.else', 'X', 'battery_voltage'),
  ]),
};
const cardConfig = {entity: 'lawn_mower.a', mowers: ['lawn_mower.b', 'lawn_mower.gone'], entities: ['sensor.a_volts', {entity: 'sensor.a_only', name: 'only'}, 'sensor.else']};
const shown = (card) => [card._config.entity, card._statusItems().map((item) => item.entity).join()].join(' ');
localStorage.removeItem(PICKED_KEY + 'lawn_mower.a');
defineCard();
const card = document.createElement('mowbite-card');
card.hass = hass;
card.setConfig(cardConfig);
let pick = card.shadowRoot.querySelector('.mowerSwitch');
check('mower switch', !pick.hidden && pick.value === 'lawn_mower.a' && [...pick.options].map((o) => o.value).join() === 'lawn_mower.a,lawn_mower.b', pick.outerHTML);
check('mower switch: a name is text', pick.options[1].text === evil && !card.shadowRoot.querySelector('img[src=x]'), pick.innerHTML);
check('mower switch: its own mower', shown(card) === 'lawn_mower.a sensor.a_volts,sensor.a_only,sensor.else', shown(card));
card._toggleSkip('skip_area');
const waiting = card._skip?.name;
pick.value = 'lawn_mower.b';
pick.dispatchEvent(new Event('change'));
pick = card.shadowRoot.querySelector('.mowerSwitch');
check('mower switch: picked', pick.value === 'lawn_mower.b' && shown(card) === 'lawn_mower.b sensor.b_volts,sensor.else', shown(card));
check('mower switch: a waiting skip stays with the mower before', waiting === 'skip_area' && card._skip === null && card._skipTimer === null, waiting + ' ' + JSON.stringify(card._skip));
check('mower switch: nothing goes out', !sent.some((m) => m.type === 'mowbite/action'), JSON.stringify(sent));
const again = document.createElement('mowbite-card');
again.hass = hass;
again.setConfig(cardConfig);
check('mower switch: kept in this browser', again._config.entity === 'lawn_mower.b', again._config.entity);
again.setConfig({entity: 'lawn_mower.a'});
check('mower switch: only among the card\\'s mowers', again._config.entity === 'lawn_mower.a' && again.shadowRoot.querySelector('.mowerSwitch').hidden, again._config.entity);
localStorage.removeItem(PICKED_KEY + 'lawn_mower.a');

// a card in the page: its subscriptions while Home Assistant's connection goes and comes back
const link = {
  subs: [],
  listeners: {},
  // held back: the answer comes only with the sub's own answer()
  hold: false,
  subscribeMessage(callback, msg, options) {
    const sub = {callback, msg, options, open: true, left: 0};
    this.subs.push(sub);
    const unsub = () => {
      sub.open = false;
      sub.left++;
      return Promise.resolve();
    };
    return this.hold ? new Promise((resolve) => (sub.answer = () => resolve(unsub))) : Promise.resolve(unsub);
  },
  addEventListener(type, fn) {
    (this.listeners[type] ??= new Set()).add(fn);
  },
  removeEventListener(type, fn) {
    this.listeners[type]?.delete(fn);
  },
  fire(type) {
    for (const fn of this.listeners[type] ?? []) fn(this);
  },
};
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const offered = Object.fromEntries(Object.values(ACTION_IDS).map((id) => [id, true]));
const told = (current, more = {}) => ({available: true, connected: true, reset_emergency: true, actions: offered, state: {current_state: current, emergency: 0, ...more}});
const actions = () => sent.filter((m) => m.type === 'mowbite/action').map((m) => m.action).join();
const live = document.createElement('mowbite-card');
live.hass = {...hass, connection: link};
live.setConfig({entity: 'lawn_mower.a', mowers: ['lawn_mower.b']});
document.body.appendChild(live);
await tick();
const first = link.subs[0];
first?.callback(told('MOWING'));
const pauseOff = () => live.shadowRoot.querySelector('[data-button="pause"]').disabled;
check('connection: subscribed', first?.msg.entity_id === 'lawn_mower.a' && !pauseOff(), JSON.stringify(first?.msg));
link.fire('disconnected');
check('connection gone: what it shows is old', pauseOff(), live.shadowRoot.querySelector('.sub').textContent);
link.fire('ready');
await tick();
const second = link.subs[1];
check('connection back: subscribed anew, once', link.subs.length === 2 && second?.msg.entity_id === 'lawn_mower.a' && second.options?.resubscribe === false, link.subs.length);
check('connection back: nothing is let go by its old number', first.left === 0, first.left);
first.callback(told('IDLE'));
check('connection back: the old subscription isn\\'t shown', live._data.state.current_state === 'MOWING', live._data.state.current_state);
second.callback(told('MOWING'));
check('connection back: live again', !pauseOff());

// pause turns into continue: a second tap right after that is still meant for the pause
sent.length = 0;
live._press('pause');
second.callback(told('PAUSED'));
live._press('pause');
live._pauseChangedAt -= BUTTON_SETTLE;
live._press('pause');
check('pause: a tap right after the change doesn\\'t continue', actions() === 'pause,continue', actions());
// the other way round a tap still meant for continue only holds the mower
second.callback(told('MOWING'));
sent.length = 0;
live._press('pause');
check('pause: goes out right after continue', actions() === 'pause', actions());

// held by an obstacle the mower offers both and mows on by itself: pause stays and holds it, also right after the change
const pauseLabel = () => live.shadowRoot.querySelector('[data-button="pause"]').textContent.trim();
const says = () => ['.headline h2', '.sub'].map((at) => live.shadowRoot.querySelector(at).textContent).join(' | ');
sent.length = 0;
second.callback(told('PAUSED', {pause_reason: 'OBSTACLE', pause_kind: 'PERSON'}));
live._press('pause');
check('obstacle: pause holds it', actions() === 'pause' && pauseLabel() === 'Pause' && !pauseOff(), [pauseLabel(), actions()].join(' | '));
check('obstacle: says that it mows on by itself, the blade running', /obstacle/.test(says()) && /automatically resume mowing with the blade running once the path stays clear or it finds a way around/.test(says()), says());
check('obstacle: in German too', /laufendem Messer.*oder er am Hindernis vorbeikommt/.test(DE[live.shadowRoot.querySelector('.sub').textContent]) && 'Stopped at an obstacle' in DE);
second.callback(told('PAUSED', {pause_reason: 'OBSTACLE', emergency: 1}));
check('obstacle: the emergency stop says more', /Emergency/.test(says()) && !/automatically/.test(says()), says());
second.callback(told('MOWING', {pause_reason: 'OBSTACLE'}));
check('obstacle: only while paused', !/obstacle|automatically/.test(says()), says());
second.callback(told('PAUSED', {pause_reason: 'MANUAL'}));
live._press('pause');
check('obstacle: held by hand it\\'s continue, not for the same tap', actions() === 'pause' && pauseLabel() === 'Continue' && /Paused/.test(says()), [pauseLabel(), actions(), says()].join(' | '));
second.callback(told('MOWING'));

// sent home meanwhile, a tap stops it all the same
sent.length = 0;
second.callback(told('DOCKING'));
live._press('pause');
check('stop: goes out right after it heads home', actions() === 'pause', actions());
second.callback(told('MOWING'));
second.callback(told('UNDOCKING'));
live._pauseChangedAt -= BUTTON_SETTLE;
second.callback(told('DOCKING'));
sent.length = 0;
live._press('pause');
check('stop: goes out from leaving the dock to heading home', actions() === 'pause', actions());

// leaving the dock or driving for something else the pause button stops it, going home isn't offered there
const pauseSays = () => live.shadowRoot.querySelector('[data-button="pause"]').textContent.trim();
const quiet = (current, more) => ({...told(current, more), actions: {}});
for (const [current, doing] of [['UNDOCKING', ''], ['DOCKING', ''], ['IDLE', 'ALIGNING'], ['IDLE', 'DANCING']]) {
  second.callback(quiet(current, {current_sub_state: doing, is_charging: 1}));
  live._pauseChangedAt = 0;
  sent.length = 0;
  live._press('pause');
  const head = live.shadowRoot.querySelector('.headline h2').textContent;
  check('stop: ' + current + ' ' + doing, !pauseOff() && /stop/i.test(pauseSays()) && actions() === 'pause' && !/dock$/.test(doing && head), [pauseSays(), head, actions()].join(' | '));
}
second.callback(quiet('IDLE', {is_charging: 1}));
check('stop: nothing to stop in the dock', pauseOff() && /pause/i.test(pauseSays()), pauseSays());

// resetting the emergency stop: asked twice, the question open for a while only
second.callback(told('IDLE', {emergency: 1}));
sent.length = 0;
live._press('ask_reset_emergency');
live._press('reset_emergency');
check('emergency reset: the tap that asked isn\\'t the answer', live._confirmStop && actions() === '', actions());
live._confirmStopAt -= CONFIRM_OPEN + 1;
live._press('reset_emergency');
check('emergency reset: a question open too long', !live._confirmStop && actions() === '', actions());
live._press('ask_reset_emergency');
live._confirmStopAt -= BUTTON_SETTLE;
live._press('reset_emergency');
check('emergency reset: asked and answered', actions() === 'reset_emergency', actions());

// a map the card can't draw: the headline and the buttons go on
const headline = () => live.shadowRoot.querySelector('.headline h2').textContent;
const stopped = headline();
live._map = new Proxy({}, {get: () => () => { throw new Error('odd map'); }});
let threw = '';
try {
  second.callback({...told('MOWING'), map: {docking_stations: [{}]}});
} catch (err) {
  threw = err.message;
}
const mowingHead = headline();
second.callback(told('MOWING', {emergency: 1}));
check('map that fails: the headline still follows', !threw && mowingHead !== stopped && headline() !== mowingHead, [threw, stopped, mowingHead, headline()].join(' | '));
live._map = null;
live._mapData = null;

// leftovers mowed: once the mower drives the result is gone, back in the dock it can look again
live._leftovers = {found: {areas: []}, started: true};
second.callback(told('IDLE'));
const leftoversKept = !!live._leftovers.started;
second.callback(told('MOWING'));
second.callback(told('IDLE'));
check('leftovers: gone once it drove', leftoversKept && !live._leftovers.found && !live._leftovers.started, JSON.stringify(live._leftovers));

// the dashboard's requests stay with the mower it was made for, also one that goes out after another mower was picked
const stub = () => new Proxy(() => new Promise(() => {}), {get: (_, key) => (key === 'then' ? undefined : stub())});
let appTransport = null;
const stubApp = new Proxy({}, {get: (_, key) => (key === 'setTransport' ? (t) => (appTransport = t) : key === 'then' ? undefined : stub())});
const madeFor = new Dashboard(live, stubApp);
madeFor.stop();
live._config = {...live._config, entity: 'lawn_mower.b'};
sent.length = 0;
void appTransport.rpc('planner.leftovers', {});
void appTransport.get('/cgi-bin/schedule');
live._config = {...live._config, entity: 'lawn_mower.a'};
check('dashboard: asks its own mower', sent.length === 2 && sent.every((m) => m.entity_id === 'lawn_mower.a'), JSON.stringify(sent));

// nothing heard from the mower: pause and home go out all the same, start doesn't. without Home Assistant none of them
const disabled = (name) => live.shadowRoot.querySelector(\`[data-button="\${name}"]\`).disabled;
second.callback({...told('PAUSED'), available: false});
check('quiet mower: pause and home work', !disabled('pause') && !disabled('home') && disabled('start') && pauseSays() === 'Pause', pauseSays());
sent.length = 0;
live._press('pause');
check('quiet mower: the pause goes out', actions() === 'pause', actions());
live._linkLost = true;
live._update();
check('without Home Assistant nothing does', disabled('pause') && disabled('home'));
second.callback(told('IDLE'));

// a start on its way can be stopped before the mower is seen leaving
live._startedAt = -Infinity;
second.callback({...told('IDLE'), actions: {[ACTION_IDS.start]: true}});
const pauseBefore = disabled('pause');
live._press('start');
live._update();
check('start: pause works right after it', pauseBefore && !disabled('pause') && disabled('home'));
live._startedAt = -Infinity;
live._update();
check('start: not for long', disabled('pause'));

// leftovers just found: the second tap on the button before doesn't mow them
second.callback(told('IDLE'));
sent.length = 0;
live._leftovers = {found: {areas: [], passes: 1}, at: performance.now()};
live._press('mow_leftovers');
const tooSoon = sent.length;
live._leftovers.at -= BUTTON_SETTLE;
live._press('mow_leftovers');
check('leftovers: no second tap mows them', tooSoon === 0 && actions() === 'mow_leftovers', actions());
live._startPending = false;
live._leftovers = {};
// nor does one drop the job
sent.length = 0;
live._press('ask_reset_job');
live._press('reset_job');
const droppedSoon = actions();
live._confirmResetAt -= BUTTON_SETTLE;
live._press('reset_job');
check('reset job: asked and answered by one double tap', droppedSoon === '' && actions() === 'reset_job', actions());

// a stop that failed stays on the card until the mower is seen to have stopped
const reasonShown = () => (live.shadowRoot.querySelector('.reason').hidden ? '' : live.shadowRoot.querySelector('.reason').textContent);
const quietHass = live._hass;
live._hass = {...quietHass, callWS: () => Promise.reject({code: 'not_stopped'})};
second.callback(told('MOWING'));
await live._action('pause');
second.callback(told('MOWING'));
const failedShown = reasonShown();
second.callback(told('PAUSED'));
check('stop failed: shown until it stopped', /doesn't show that it stopped/.test(failedShown) && reasonShown() === '', failedShown);
check('stop failed: a connection that broke off has words', /broke off/.test(live._actionError(3)) && /broke off/.test(live._actionError({error: {code: 3}})) && live._actionError({message: 'x'}) === 'x');
live._hass = quietHass;

// taken out and put back while its subscription is still unanswered: the new one is shown, the other let go
live.remove();
link.hold = true;
document.body.appendChild(live);
const pending = link.subs.at(-1);
live.remove();
document.body.appendChild(live);
const renewed = link.subs.at(-1);
pending.answer();
renewed.answer();
await tick();
renewed.callback(told('DOCKING'));
check('subscription: given up unanswered, asked anew', pending !== renewed && !pending.open && renewed.open && live._data.state.current_state === 'DOCKING', live._data.state.current_state);
link.hold = false;
// back in the page without Home Assistant: what was shown is old
live.remove();
link.connected = false;
document.body.appendChild(live);
check('back without a connection: old', live._linkLost && disabled('pause') && disabled('start'));
link.connected = true;
link.fire('ready');
await tick();
link.subs.at(-1).callback(told('MOWING'));
check('back with it: live', !live._linkLost && !disabled('pause'));

// another mower picked while the one before still looks for its leftovers: its answer isn't the new one's
let foundFor = null;
const asker = {_app: {leftovers: {askLeftovers: () => new Promise((resolve) => (foundFor = resolve))}}, _leftovers: {}, _leftoverJob() {}, _update() {}};
const looking = Object.getPrototypeOf(live)._checkLeftovers.call(asker);
asker._leftovers = {};
foundFor({areas: [], passes: 1});
await looking;
check('leftovers: an answer for the mower before is dropped', !asker._leftovers.found);

// another mower picked: the one before isn't shown anymore, also not what it still sends
const before = link.subs.at(-1);
const pickLive = live.shadowRoot.querySelector('.mowerSwitch');
pickLive.value = 'lawn_mower.b';
pickLive.dispatchEvent(new Event('change'));
await tick();
before.callback(told('MOWING'));
const forB = link.subs.at(-1);
check('mower switch: the mower before isn\\'t shown', !before.open && forB.msg.entity_id === 'lawn_mower.b' && live._data === null, JSON.stringify(live._data));
live.remove();
check('connection: let go with the card', !link.listeners.ready?.size && !link.listeners.disconnected?.size && live._confirmStopTimer === null);
localStorage.removeItem(PICKED_KEY + 'lawn_mower.a');

// handlers run when the browser gets to them
await new Promise((resolve) => setTimeout(resolve, 300));
check('nothing ran', window.hit === undefined, window.hit);
// the season and the weather on the lawn stay out, also with a mower's older pictures
const lifeOf = (garden) => Dashboard.prototype.life.call({jobsAt: Date.now()}, {mapStyle: 'garden', garden, weather: true}, {lat: 52, lon: 10}, false);
check('garden: no season and no weather', JSON.stringify(lifeOf({season: true, sun: true}).garden) === '{"sun":true}' && !('weather' in lifeOf({season: true})), JSON.stringify(lifeOf({season: true, sun: true})));

document.title = 'done';
document.body.textContent = JSON.stringify(results);
`;

const page = '<!doctype html><meta charset="utf-8"><title>running</title><body><script type="module" src="/card.js"></script>';
const server = createServer((request, response) => {
  if (request.url === '/') {
    response.writeHead(200, {'content-type': 'text/html'}).end(page);
  } else if (request.url === '/card.js') {
    response.writeHead(200, {'content-type': 'text/javascript'}).end(`${card}\n${checks}`);
  } else {
    response.writeHead(404).end();
  }
});
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));

const chrome =
  process.env.CHROME ??
  ['google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser']
    .map((name) => ['/usr/bin', '/usr/local/bin', '/snap/bin'].map((dir) => join(dir, name)).find(existsSync))
    .find(Boolean);
if (!chrome) {
  console.error('no Chrome found, set CHROME');
  process.exit(2);
}
// not the blocking kind: the page is served from here while the browser runs
const run = await new Promise((resolve) =>
  execFile(
    chrome,
    ['--headless=new', '--enable-logging=stderr', '--no-sandbox', '--disable-gpu', '--virtual-time-budget=10000', '--dump-dom', `http://127.0.0.1:${server.address().port}/`],
    {encoding: 'utf8', timeout: 60000},
    (error, stdout, stderr) => resolve({error, stdout, stderr}),
  ),
);
server.close();

const found = /<body>(\[.*\])<\/body>/s.exec(run.stdout ?? '');
if (!found) {
  console.error('the page did not finish', run.error ?? '', run.stderr, run.stdout);
  process.exit(1);
}
const unescape = (text) => text.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&amp;/g, '&');
const results = JSON.parse(unescape(found[1]));
for (const {name, ok, detail} of results) console.log(`${ok ? 'ok  ' : 'FAIL'} ${name}${ok ? '' : `: ${detail}`}`);
process.exit(results.every((r) => r.ok) ? 0 : 1);
