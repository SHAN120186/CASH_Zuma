import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {compileComponent, mount, settle, find, text} from './helpers/mountVue.js';
import {lang, setLang} from '../src/i18n/index.js';

const release = JSON.parse(fs.readFileSync(new URL('../../release.json', import.meta.url), 'utf8'));
const appComponent = await compileComponent(new URL('../src/App.vue', import.meta.url));
const json = body => ({ok: true, status: 200, json: async () => body});
const notes = {version: release.version, date: release.date, changes: ['Синтетическое изменение 1', 'Синтетическое изменение 2'], changes_uz: ['Sintetik oʻzgarish 1']};

// The App on its login screen, with only the release endpoints answered.
async function fixture(t, handler, {hidden = false} = {}) {
  const keys = ['window', 'location', 'document', 'fetch'], originals = keys.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]);
  const calls = [];
  globalThis.window = {addEventListener() {}, removeEventListener() {}, localStorage: {getItem: () => null}, matchMedia: () => ({matches: false})};
  globalThis.location = {hash: '#home', origin: 'https://isolated.test', reload() {}};
  globalThis.document = {hidden, activeElement: null, addEventListener() {}, removeEventListener() {}, querySelector: () => ({scrollIntoView() {}})};
  globalThis.fetch = async (url, options) => {
    if (url === '/api/me') return {ok: false, status: 401, json: async () => ({detail: 'Synthetic unauthenticated startup'})};
    calls.push({url, options});
    return handler(url, options);
  };
  const view = mount(appComponent); await settle();
  t.after(() => {view.unmount(); for (const [key, descriptor] of originals) if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key];});
  return {view, calls, urls: () => calls.map(call => call.url)};
}
const dialog = view => find(view.container, node => node.props?.role === 'dialog');
const notice = view => find(view.container, node => String(node.props?.class || '').includes('release-notice'));

test('the release check reads the small /build.json, not the release notes', async t => {
  const {view, calls, urls} = await fixture(t, url => {
    assert.equal(url, '/build.json');
    return json({version: release.version, commit: 'synthetic-commit'});
  });
  assert.deepEqual(urls(), ['/build.json']);
  assert.equal(calls[0].options.cache, 'no-store');
  assert.equal(notice(view), undefined, 'the same version shows no notice');
});

test('a different server version shows the update notice with that version', async t => {
  const {view, urls} = await fixture(t, () => json({version: '99.0.0', commit: 'synthetic-commit'}));
  assert.deepEqual(urls(), ['/build.json']);
  assert.match(text(notice(view)), /Доступна версия 99\.0\.0\. Сохраните текущие изменения перед обновлением\./);
});

test('the check repeats every minute and skips hidden tabs and failed or odd answers', async t => {
  t.mock.timers.enable({apis: ['setInterval']});
  let answer = json({version: release.version});
  const {view, urls} = await fixture(t, () => answer);
  assert.deepEqual(urls(), ['/build.json']);
  answer = json({version: '99.0.0'});
  t.mock.timers.tick(59999); await settle();
  assert.equal(urls().length, 1);
  t.mock.timers.tick(1); await settle();
  assert.deepEqual(urls(), ['/build.json', '/build.json']);
  assert.match(text(notice(view)), /99\.0\.0/);
  answer = {ok: false, status: 503, json: async () => ({version: release.version})};
  t.mock.timers.tick(60000); await settle();
  assert.match(text(notice(view)), /99\.0\.0/, 'a failed check keeps the current state');
  answer = json({commit: 'no version'});
  t.mock.timers.tick(60000); await settle();
  assert.match(text(notice(view)), /99\.0\.0/);
  answer = json({version: release.version});
  globalThis.document.hidden = true;
  t.mock.timers.tick(60000); await settle();
  assert.equal(urls().length, 4, 'a hidden tab does not poll');
  globalThis.document.hidden = false;
  t.mock.timers.tick(60000); await settle();
  assert.equal(urls().length, 5);
  assert.equal(notice(view), undefined, 'the notice disappears when the versions match again');
  assert.ok(urls().every(url => url === '/build.json'), 'the release notes are never polled');
});

test('the "Что нового" dialog loads the release notes only when it is opened', async t => {
  let notesResponse;
  const {view, urls} = await fixture(t, url => (url === '/build.json' ? json({version: release.version}) : notesResponse));
  assert.deepEqual(urls(), ['/build.json']);
  let resolveNotes;
  notesResponse = new Promise(resolve => {resolveNotes = resolve;});
  view.state.showRelease = true; await settle();
  assert.deepEqual(urls(), ['/build.json', '/version.json']);
  const loading = text(dialog(view));
  assert.ok(loading.includes(`Что нового · ${release.version}`), 'the bundle version is shown at once');
  assert.ok(loading.includes(release.date));
  assert.match(loading, /Загружаем список изменений…/);
  resolveNotes(json(notes)); await settle();
  const loaded = text(dialog(view));
  assert.ok(loaded.includes('Синтетическое изменение 1') && loaded.includes('Синтетическое изменение 2'));
  assert.doesNotMatch(loaded, /Загружаем/);
  view.state.showRelease = false; await settle();
  view.state.showRelease = true; await settle();
  assert.equal(urls().filter(url => url === '/version.json').length, 1, 'the notes are read once per page');
  const previous = lang.value; setLang('uz'); t.after(() => setLang(previous)); await settle();
  assert.match(text(dialog(view)), /Sintetik oʻzgarish 1/);
  assert.doesNotMatch(text(dialog(view)), /Синтетическое/);
});

test('the dialog explains a failed release notes download and retries on the next opening', async t => {
  let notesResponse = {ok: false, status: 502, json: async () => ({})};
  const {view, urls} = await fixture(t, url => (url === '/build.json' ? json({version: release.version}) : notesResponse), {hidden: true});
  assert.deepEqual(urls(), [], 'a hidden tab does not check at start');
  view.state.showRelease = true; await settle();
  assert.deepEqual(urls(), ['/version.json']);
  const failed = find(dialog(view), node => node.props?.role === 'alert');
  assert.equal(text(failed), 'Не удалось загрузить список изменений. Закройте окно и откройте его снова.');
  assert.ok(text(dialog(view)).includes(`Что нового · ${release.version}`));
  notesResponse = json(notes);
  view.state.showRelease = false; await settle();
  view.state.showRelease = true; await settle();
  assert.equal(urls().length, 2);
  assert.ok(text(dialog(view)).includes('Синтетическое изменение 1'));
  assert.equal(find(dialog(view), node => node.props?.role === 'alert'), undefined);
});

test('the release notes of a newer deployed version are labelled with that version', async t => {
  const {view} = await fixture(t, url => (url === '/build.json' ? json({version: '99.0.0'}) : json({...notes, version: '99.0.0', date: '2099-01-02'})));
  view.state.showRelease = true; await settle();
  const shown = text(dialog(view));
  assert.ok(shown.includes('Что нового · 99.0.0') && shown.includes('2099-01-02'));
});

test('the account and help buttons show the bundled version without loading notes', async () => {
  const source = fs.readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8');
  assert.match(source, /import \{version as releaseVersion,date as releaseDate\} from '\.\.\/\.\.\/release\.json';/);
  assert.doesNotMatch(source, /import release from/);
  assert.equal(source.match(/tx\('Версия \{version\} · Что нового',\{version:releaseVersion\}\)/g).length, 2);
});
