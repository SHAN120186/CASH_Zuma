import {test} from 'node:test';
import assert from 'node:assert/strict';
import {compileComponent, mount, settle, find, all, text} from './helpers/mountVue.js';

// Each case gets its own copy of the i18n module: the test preload registers the
// dictionary in the shared copy, while the site loads it as a separate chunk.
let copies = 0;
const freshI18n = () => import(new URL(`../src/i18n/index.js?copy=${++copies}`, import.meta.url).href);

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => {resolve = ok; reject = fail;});
  return {promise, resolve, reject};
}
const staleChunk = () => Promise.reject(new TypeError('Synthetic stale chunk /static/erp/assets/uz-old.js returned 404'));

function withStorage(t, saved) {
  const writes = [], original = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', {configurable: true, writable: true,
    value: {getItem: key => (key === 'cash-zuma-language' ? saved : null), setItem: (key, value) => writes.push([key, value])}});
  t.after(() => {if (original) Object.defineProperty(globalThis, 'localStorage', original); else delete globalThis.localStorage;});
  return writes;
}

test('tx stays Russian until the Uzbek dictionary chunk is loaded, then switches', async () => {
  const i18n = await freshI18n();
  assert.equal(i18n.lang.value, 'ru');
  assert.equal(await i18n.languageReady, 'ru');
  i18n.setDictionaryLoader(() => import('../src/i18n/uz/index.js'));
  const switching = i18n.setLang('uz');
  assert.ok(switching instanceof Promise);
  assert.equal(i18n.lang.value, 'ru', 'no switch before the dictionary arrives');
  assert.equal(i18n.tx('Отчёты'), 'Отчёты');
  assert.equal(await switching, 'uz');
  assert.equal(i18n.lang.value, 'uz');
  assert.equal(i18n.tx('Отчёты'), 'Hisobotlar');
  assert.equal(i18n.intlLocale.value, 'uz-Latn-UZ');
  i18n.setLang('ru');
  assert.equal(i18n.lang.value, 'ru', 'Russian switches at once');
  i18n.setLang('uz');
  assert.equal(i18n.lang.value, 'uz', 'a loaded dictionary switches at once, as before');
});

test('the real dynamic import of the dictionary chunk works', async () => {
  const i18n = await freshI18n();
  assert.equal(await i18n.setLang('uz'), 'uz');
  assert.equal(i18n.tx('Отчёты'), 'Hisobotlar');
});

test('registering the dictionary is enough for tx without a load', async () => {
  const i18n = await freshI18n();
  i18n.setDictionaryLoader(() => {throw new Error('No load expected');});
  i18n.registerDictionary({entries: {'Отчёты': 'Hisobotlar'}});
  i18n.setLang('uz');
  assert.equal(i18n.lang.value, 'uz');
  assert.equal(i18n.tx('Отчёты'), 'Hisobotlar');
  assert.equal(i18n.tx('Нет в словаре'), 'Нет в словаре');
});

test('a saved Uzbek choice is applied before the first render by languageReady', async t => {
  const writes = withStorage(t, 'uz');
  const i18n = await freshI18n();
  assert.equal(i18n.lang.value, 'ru', 'Russian until the chunk arrives');
  assert.equal(await i18n.languageReady, 'uz');
  assert.equal(i18n.lang.value, 'uz');
  assert.equal(i18n.tx('Отчёты'), 'Hisobotlar');
  assert.deepEqual(writes, [], 'the start applies the saved choice and does not write it again');
});

test('Russian chosen after a failed Uzbek start is saved although it is already shown', async t => {
  const writes = withStorage(t, 'ru');
  const i18n = await freshI18n();
  i18n.setDictionaryLoader(staleChunk);
  assert.equal(await i18n.startLanguage('uz'), 'ru');
  assert.equal(await i18n.setLang('ru'), 'ru');
  assert.deepEqual(writes, [['cash-zuma-language', 'ru']], 'the next visit opens in Russian');
});

test('Russian chosen while the Uzbek start is still loading wins and is saved', async t => {
  const writes = withStorage(t, 'ru');
  const i18n = await freshI18n();
  const chunk = deferred();
  i18n.setDictionaryLoader(() => chunk.promise);
  const starting = i18n.startLanguage('uz');
  i18n.setLang('ru');
  chunk.resolve({entries: {'Отчёты': 'Hisobotlar'}, patterns: []});
  assert.equal(await starting, 'ru');
  assert.equal(i18n.lang.value, 'ru');
  assert.deepEqual(writes, [['cash-zuma-language', 'ru']], 'the late dictionary does not write uz back');
});

test('a failed dictionary chunk falls back to Russian, keeps the saved choice and can be retried', async t => {
  const writes = withStorage(t, 'ru');
  const i18n = await freshI18n();
  let attempts = 0;
  i18n.setDictionaryLoader(() => {attempts++; return staleChunk();});
  assert.equal(await i18n.startLanguage('uz'), 'ru');
  assert.equal(i18n.lang.value, 'ru');
  assert.equal(i18n.tx('Отчёты'), 'Отчёты');
  assert.deepEqual(writes, [], 'a failed load does not overwrite the saved language');
  assert.equal(await i18n.setLang('uz'), 'ru', 'a click on UZ resolves, never rejects');
  assert.equal(attempts, 2, 'a failure is not cached');
  i18n.setDictionaryLoader(async () => ({entries: {'Отчёты': 'Hisobotlar'}, patterns: []}));
  assert.equal(await i18n.setLang('uz'), 'uz');
  assert.equal(i18n.tx('Отчёты'), 'Hisobotlar');
  assert.deepEqual(writes, [['cash-zuma-language', 'uz']]);
});

test('a loader that throws synchronously also falls back to Russian', async () => {
  const i18n = await freshI18n();
  i18n.setDictionaryLoader(() => {throw new TypeError('Synthetic synchronous failure');});
  assert.equal(await i18n.startLanguage('uz'), 'ru');
  assert.equal(i18n.lang.value, 'ru');
});

test('the latest language choice wins while the dictionary is loading', async () => {
  const i18n = await freshI18n();
  const chunk = deferred();
  let attempts = 0;
  i18n.setDictionaryLoader(() => {attempts++; return chunk.promise;});
  const first = i18n.setLang('uz'), second = i18n.setLang('uz');
  i18n.setLang('ru');
  chunk.resolve({entries: {'Отчёты': 'Hisobotlar'}, patterns: []});
  assert.equal(await first, 'ru');
  assert.equal(await second, 'ru');
  assert.equal(i18n.lang.value, 'ru');
  assert.equal(attempts, 1, 'one download for overlapping clicks');
  i18n.setLang('uz');
  assert.equal(i18n.lang.value, 'uz', 'the downloaded dictionary is kept for the next click');
});

test('a saved Russian or unknown choice resolves at once without loading the chunk', async () => {
  const i18n = await freshI18n();
  i18n.setDictionaryLoader(() => {throw new Error('No load expected');});
  assert.equal(await i18n.startLanguage('ru'), 'ru');
  assert.equal(await i18n.startLanguage(null), 'ru');
  assert.equal(await i18n.setLang('de'), 'ru');
});

test('the language switch keeps Russian and explains a failed Uzbek chunk', async t => {
  const i18n = await freshI18n();
  let chunk = deferred();
  i18n.setDictionaryLoader(() => chunk.promise);
  const component = await compileComponent(new URL('../src/LanguageSwitch.vue', import.meta.url), {'./i18n/index.js': i18n});
  const view = mount(component, {compact: true});
  t.after(view.unmount);
  const uz = () => find(view.container, node => node.tag === 'button' && text(node) === 'UZ');
  const alert = () => find(view.container, node => node.props?.role === 'alert');
  uz().props.onClick();
  await settle();
  assert.equal(uz().props['aria-busy'], true, 'the click is acknowledged while the chunk loads');
  assert.equal(i18n.lang.value, 'ru');
  chunk.reject(new TypeError('Synthetic stale chunk /static/erp/assets/uz-old.js returned 404'));
  await settle();
  assert.equal(i18n.lang.value, 'ru');
  assert.match(text(alert()), /Узбекский язык не загрузился.*Oʻzbek tili yuklanmadi/);
  assert.equal(find(alert(), node => node.props?.lang === 'uz') !== undefined, true, 'the Uzbek line does not need the dictionary');
  assert.equal(uz().props['aria-busy'], false);
  chunk = deferred();
  uz().props.onClick();
  await settle();
  assert.equal(alert(), undefined, 'a new attempt clears the message');
  chunk.resolve({entries: {'Язык интерфейса': 'Interfeys tili'}, patterns: []});
  await settle();
  assert.equal(i18n.lang.value, 'uz');
  assert.equal(alert(), undefined);
  assert.equal(all(view.container, node => node.props?.['aria-pressed'] === true).map(text).join(), 'UZ');
  assert.equal(find(view.container, node => node.props?.role === 'group').props['aria-label'], 'Interfeys tili');
});
