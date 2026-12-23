import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {SEASON, tashkentDay, seasonState, seasonTexts, season, festive, newYearHidden, refreshSeason, hideNewYear, showNewYear} from '../src/newyear/season.js';
import {signInScene, morningScene, cssImages, treeIcon} from '../src/newyear/art.js';
import {setLang, lang} from '../src/i18n/index.js';

const days = Array.from({length: 18}, (_, i) => new Date(Date.UTC(2026, 11, 22 + i)).toISOString().slice(0, 10)); // 22.12 ... 08.01

test('garland and toys stay until 1 January, calm winter until 6 January, usual look from 7 January', () => {
  assert.deepEqual(days.map(day => {const s = seasonState(day); return `${day.slice(5)} ${s.phase} ${s.toys ? s.lamps : '-'}`;}), [
    '12-22 off -', '12-23 before 1', '12-24 before 2', '12-25 before 3', '12-26 before 4', '12-27 before 5', '12-28 before 6', '12-29 before 7', '12-30 before 8',
    '12-31 eve 9', '01-01 holiday 10', '01-02 after -', '01-03 after -', '01-04 after -', '01-05 after -', '01-06 after -', '01-07 off -', '01-08 off -']);
  assert.equal(seasonState('2027-12-31').active, false, 'the look never returns by itself next year');
});

test('the day is counted in Tashkent, not in the time zone of the browser', () => {
  assert.equal(tashkentDay(new Date('2027-01-06T18:59:59Z')), '2027-01-06');
  assert.equal(tashkentDay(new Date('2027-01-06T19:00:00Z')), '2027-01-07');
  refreshSeason(null, new Date('2027-01-06T18:59:59Z')); assert.equal(festive.value, true);
  refreshSeason(null, new Date('2027-01-06T19:00:00Z')); assert.equal(festive.value, false, 'midnight switches the look without a reload');
});

test('days left are written with the right Russian ending and in Uzbek', async () => {
  const before = lang.value;
  try {
    await setLang('ru');
    assert.deepEqual(['23', '27', '28', '30'].map(d => seasonTexts(seasonState(`2026-12-${d}`)).badge),
      ['До Нового года 8 дней', 'До Нового года 4 дня', 'До Нового года 3 дня', 'До Нового года 1 день']);
    assert.equal(seasonTexts(seasonState('2026-12-31')).badge, 'Новый год — сегодня в полночь');
    assert.equal(seasonTexts(seasonState('2027-01-04')).badge, 'С Новым 2027 годом!');
    assert.equal(seasonTexts(seasonState('2027-01-07')), null);
    assert.equal(await setLang('uz'), 'uz');
    for (const day of days) {const texts = seasonTexts(seasonState(day)); if (texts) assert.doesNotMatch(JSON.stringify(texts), /[А-Яа-яЁё{}]\w/, day);}
  } finally {await setLang(before);}
});

test('one person hides the look in this browser, the server hides it for everyone', () => {
  const store = new Map(), before = globalThis.localStorage;
  Object.defineProperty(globalThis, 'localStorage', {configurable: true, value: {getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: k => store.delete(k)}});
  try {
    const now = new Date('2026-12-25T10:00:00Z');
    refreshSeason({version: 'x'}, now); assert.equal(festive.value, true);
    hideNewYear(); assert.equal(festive.value, false); assert.equal(newYearHidden.value, true); assert.equal(store.get('cash-zuma-new-year'), 'off');
    showNewYear(); assert.equal(festive.value, true); assert.equal(store.size, 0);
    refreshSeason({version: 'x', new_year: false}, now); assert.equal(festive.value, false); assert.equal(newYearHidden.value, false);
    refreshSeason({version: 'x'}, now); assert.equal(season.value.day, '2026-12-25'); assert.equal(festive.value, true);
  } finally {Object.defineProperty(globalThis, 'localStorage', {configurable: true, value: before});}
});

test('after 1 January the drawings have no lamps, lights, gifts, star or fireworks', () => {
  const moving = html => (html.match(/class="ny-ground ny-(?:l\d|fw)/g) || []).length;
  const eve = seasonState(SEASON.eve), calm = seasonState('2027-01-02');
  for (const narrow of [false, true]) {
    assert.equal(moving(signInScene(seasonState('2026-12-24'), {narrow})), 3, 'three layers of lights');
    assert.equal(moving(signInScene(eve, {narrow})), 6, 'and three fireworks on the eve');
    assert.equal(moving(signInScene(calm, {narrow})), 0);
  }
  assert.match(signInScene(eve, {label: 'LABEL'}), />LABEL</); assert.doesNotMatch(signInScene(calm, {label: 'LABEL'}), /LABEL/);
  assert.ok(morningScene(calm).length < morningScene(eve).length && cssImages(calm)['--ny-menu'].length < cssImages(eve)['--ny-menu'].length);
});

test('on a phone of any height the star and the garland stay inside the picture', () => {
  for (let visible = 104; visible <= 210; visible++) {
    const html = signInScene(seasonState('2027-01-01'), {narrow: true, visible}), hidden = 210 - visible;
    const star = Number(html.match(/<circle[^>]*cx="326\.0" cy="([\d.]+)" r="2\.7"/)[1]); // the light centre of the star
    assert.ok(star - 10 > hidden && star < 160, `star at ${star} with ${visible} visible`);
    const lamps = [...html.matchAll(/<g transform="translate\(([\d.]+) ([\d.]+)\)scale\(0\.5\)">/g)].map(m => Number(m[2]));
    assert.equal(lamps.length, 9); assert.ok(lamps.every(y => y > hidden && y < 175), `lamps ${lamps} with ${visible} visible`);
  }
});

test('the Moon wanes as the real one does over Tashkent', () => {
  // Illuminated part of the disc, percent, at 20:00 Tashkent (full Moon 24.12 06:29, last quarter 31.12 00:01).
  const real = {'2026-12-24': 99.4, '2026-12-28': 72.8, '2026-12-30': 51.9, '2026-12-31': 41.6, '2027-01-01': 31.9, '2027-01-06': 1.4};
  for (const [day, percent] of Object.entries(real)) {
    const [, r, side, edge, bulge] = signInScene(seasonState(day)).match(/<path d="M0 -([\d.]+)A[\d.]+ [\d.]+ 0 0 (\d) 0 [\d.]+A([\d.]+) [\d.]+ 0 0 (\d) 0 -/);
    const drawn = 50 * (1 + (side === bulge ? 1 : -1) * edge / r);
    assert.equal(side, '0', 'a waning Moon is lit on the left'); assert.ok(Math.abs(drawn - percent) < .5, `${day}: ${drawn.toFixed(1)} drawn, ${percent} real`);
  }
});

test('drawings are self-contained: valid numbers, unique ids, no outside addresses or scripts', () => {
  for (const day of ['2026-12-23', '2026-12-31', '2027-01-01', '2027-01-06']) {
    const state = seasonState(day), html = [signInScene(state, {label: '1'}), signInScene(state, {narrow: true}), morningScene(state), treeIcon].join('');
    assert.doesNotMatch(html, /NaN|undefined|<script|onload|javascript:/i, day);
    assert.doesNotMatch(html.replaceAll('http://www.w3.org/2000/svg', ''), /https?:|\/\//, day);
    const ids = [...html.matchAll(/ id="([^"]+)"/g)].map(m => m[1]); assert.equal(new Set(ids).size, ids.length, `repeated id on ${day}`);
    for (const [, id] of html.matchAll(/url\(#([^)]+)\)/g)) assert.ok(ids.includes(id), `missing ${id}`);
  }
});

test('the look is a separate chunk and leaves the usual sign-in page in place', () => {
  const app = fs.readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8');
  assert.match(app, /defineAsyncComponent\(\(\)=>import\('\.\/newyear\/NewYear\.vue'\)\)/);
  assert.equal((app.match(/<NewYear v-if="festive"/g) || []).length, 4);
  assert.match(app, /Решения — вовремя\./); assert.doesNotMatch(app, /newyear\/art\.js|newyear\.css/);
});

test('the lights and the snow come to rest: an open page costs nothing', () => {
  // Without a graphics card endless motion took half a core on the sign-in page and a quarter on every work screen.
  const css = fs.readFileSync(new URL('../src/newyear/newyear.css', import.meta.url), 'utf8');
  assert.ok(css.includes('animation:'));
  assert.doesNotMatch(css, /infinite/);
});
