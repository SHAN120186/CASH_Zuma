import {test} from 'node:test';
import assert from 'node:assert/strict';
import {compileComponent, mount, settle, find} from './helpers/mountVue.js';
import {PurchasesPage, StockPage, button, click, enter, field, plain, submit} from './helpers/stockPages.js';

// «Склад» и «Закупки» внутри приложения: меню, права, уход из незаконченной формы и заявка из заказа.
const source = path => new URL('../src/' + path, import.meta.url);
const moneyInput = await compileComponent(source('MoneyInput.vue'));
const editor = await compileComponent(source('requests/RequestEditor.vue'), {'../MoneyInput.vue': moneyInput});
const App = await compileComponent(source('App.vue'), {'./stock/StockPage.vue': StockPage, './purchases/PurchasesPage.vue': PurchasesPage, './requests/RequestEditor.vue': editor, './MoneyInput.vue': moneyInput});
const today = '2026-10-10';
const company = {id: 2, code: 'ZUMA', name: 'Synthetic company'};
const rights = ['view', 'ledger', 'request', 'request_edit', 'export', 'download', 'users', 'audit', 'stock_view', 'stock_edit', 'purchase_view', 'purchase_edit'];
const admin = {id: 1, username: 'synthetic', name: 'Synthetic', role: 'admin', holding_role: 'admin', permissions: rights, sections: null};
const accounts = [{id: 4, kind: 'bank', currency: 'UZS', name: 'Synthetic UZS bank'}, {id: 5, kind: 'bank', currency: 'USD', name: 'Synthetic USD bank'}];
const boot = user => ({accounts, categories: [{id: 10, type: 'outcome', name: 'Synthetic supplies'}], counterparties: [], roles: {}, companies: [company], today, user, csrf: 'synthetic',
  due_minimums: {normal: '2026-10-20', urgent: '2026-10-12', critical: today}});
const goods = {id: 7, sku: '00007', name: 'Synthetic syrup', manufacturer: '', unit: 'фл', minimum: '0', tracking: 'expiry', archived: false, note: '', version: 1, quantity: '5', usable: '5', expired: '0', soon: '0', held: '0', awaited: '0',
  is_expired: false, is_soon: false, is_held: false, is_low: false, nearest: '2027-05-31', lots: []};
const draft = {currency: 'USD', amount: '500.00', counterparty: 'Synthetic supplier', counterparty_inn: '', purpose: 'Synthetic order payment'};
const head = {id: 5, number: 3, version: 1, supplier: 'Synthetic supplier', supplier_inn: '', currency: 'USD', total: '500.00', order_date: today, expected_date: null, overdue: false, status: 'confirmed',
  payment: {state: 'none', payable: '500.00', asked: '0.00', paid: '0.00', left: '500.00', over: '0.00', foreign: [], removed: 0, items: []}};
const answers = {
  '/api/stock/products': {items: [goods], total: 1, page: 1, pages: 1, counts: {active: 1, low: 0, soon: 0, expired: 0, held: 0, archived: 0}, days: 90, today},
  '/api/stock/orders': {items: []},
  '/api/stock/operations': {items: [], total: 0, page: 1, pages: 1},
  '/api/purchases/orders': {items: [{...head, positions: 1, done: 0, arrived: false}], counts: {open: 1, done: 0, cancelled: 0, all: 1}, total: 1, page: 1, pages: 1},
  '/api/purchases/orders/5': {...head, note: '', reasons: [], author: 'Synthetic', lines: [], receipts: [], payment_draft: draft, can_link: true, actions: []},
};

async function open(t, user = admin, handle = null) {
  const calls = [], questions = [], keep = ['window', 'location', 'document', 'fetch', 'Document', 'ShadowRoot', 'setTimeout'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]);
  let hash = '#home', leave = true, view = null, onHash = null;
  // Сообщение на экране гаснет через 5,5 секунды: тесты этого не ждут.
  const timer = globalThis.setTimeout;
  globalThis.setTimeout = (...args) => {const id = timer(...args); id.unref?.(); return id;};
  globalThis.window = {addEventListener(type, callback) {if (type === 'hashchange') onHash = callback;}, removeEventListener() {}, localStorage: {getItem: () => null, setItem() {}}, matchMedia: () => ({matches: false}),
    confirm(question) {questions.push(question); return leave;}};
  globalThis.location = {get hash() {return hash;}, set hash(value) {hash = '#' + String(value).replace(/^#/, '');}, origin: 'https://isolated.test'};
  globalThis.document = {hidden: true, activeElement: null, addEventListener() {}, removeEventListener() {}, querySelector: () => null, querySelectorAll: () => [], body: {append() {}}};
  t.after(() => {
    view?.unmount();
    for (const [key, descriptor] of keep) if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key];
  });
  const ok = data => ({ok: true, status: 200, json: async () => structuredClone(data)});
  globalThis.fetch = async (url, options = {}) => {
    const path = url.split('?')[0], method = options.method || 'GET';
    if (path === '/api/me') return {ok: false, status: 401, json: async () => ({detail: 'Synthetic start'})};
    calls.push({method, url, path, company: options.headers?.['X-Company-ID'], body: typeof options.body === 'string' ? JSON.parse(options.body) : null});
    const own = await handle?.(method, path, calls.at(-1));
    return own || ok(path === '/api/bootstrap' ? boot(user) : answers[path] ?? []);
  };
  view = mount(App);
  await settle();
  Object.assign(view.state, {user, csrf: 'synthetic', boot: boot(user), companyId: 2, companyReady: true});
  await settle();
  calls.length = 0;
  return {root: view.container, state: view.state, calls, questions, stay: () => {leave = false;}, goAway: () => {leave = true;},
    back: async name => {hash = '#' + name; onHash(); for (let i = 0; i < 4; i++) await settle();}, hash: () => hash};
}
const wait = async () => {for (let i = 0; i < 6; i++) await settle();};
async function saveDraft(root) {
  await find(root, x => x.props?.class === 'modal rq-editor').props.onSubmit({preventDefault() {}, submitter: {dataset: {send: '0'}}});
  await wait();
}
const menu = state => state.navSections.find(group => group.label === 'Склад и закупки')?.items.map(item => item[0]);
const opened = calls => calls.filter(x => x.path.startsWith('/api/stock') || x.path.startsWith('/api/purchases')).map(x => x.path);

test('the menu shows each section only with its right and with the section open for the person', async t => {
  const {state} = await open(t);
  const see = user => {state.user = {...admin, holding_role: null, ...user}; return menu(state);};
  assert.deepEqual(see({}), ['stock', 'purchases']);
  assert.equal(see({role: 'director', permissions: ['view', 'approve', 'export', 'download']}), undefined);
  assert.equal(see({role: 'founder', permissions: ['view', 'export', 'audit']}), undefined);
  assert.deepEqual(see({role: 'employee', permissions: ['request', 'stock_view', 'stock_edit'], sections: {requests: 'edit', stock: 'edit'}}), ['stock']);
  assert.equal(see({permissions: rights, sections: {home: 'view', stock: 'hidden'}}), undefined);
  await state.go('stock');
  assert.equal(state.page, 'home', 'an address without the right does not open');
});

test('the section reads its own company, is refreshed by the top button and only shows goods without the right to change', async t => {
  const {root, state, calls} = await open(t);
  await click(root, find(root, x => x.tag === 'button' && plain(x) === 'Склад'));
  await wait();
  assert.equal(state.page, 'stock');
  assert.equal(state.showCurrency, false, 'goods have no currency');
  assert.deepEqual(opened(calls), ['/api/stock/products']);
  assert.equal(calls.find(x => x.path === '/api/stock/products').company, '2');
  await click(root, find(root, x => x.tag === 'button' && x.props['aria-label'] === 'Обновить данные'));
  await wait();
  assert.deepEqual(opened(calls), ['/api/stock/products', '/api/stock/products']);
  assert.ok(button(root, 'Приход товара'));
  state.user = {...admin, sections: Object.fromEntries(state.allNav.map(x => [x[0], 'view']))};
  await wait();
  assert.match(plain(root), /Synthetic syrup/);
  assert.equal(button(root, 'Приход товара'), undefined, 'a section opened only for looking');
});

test('an unfinished receipt is not lost by a tap on another section, the phone «Back» or a company change', async t => {
  const {root, state, questions, stay, goAway, back, hash} = await open(t);
  await state.go('stock');
  await wait();
  await click(root, 'Приход товара');
  assert.equal(state.reportEditing, true);
  stay();
  await state.go('purchases');
  assert.equal(state.page, 'stock');
  await back('home');
  assert.deepEqual([state.page, hash()], ['stock', '#stock']);
  assert.ok(field(root, 'Откуда товар'), 'the form is still open');
  assert.deepEqual(questions, Array(2).fill('Форма не сохранена. Уйти и потерять введённое?'));
  state.chooseCompany();
  await settle();
  assert.equal(state.companyId, 2);
  assert.match(state.notice, /Закройте текущую форму/);
  goAway();
  await state.go('stock');
  await wait();
  assert.equal(state.reportEditing, false);
  assert.match(plain(root), /Synthetic syrup/, 'the same menu item returns to the list');
  await state.go('purchases');
  assert.deepEqual([state.page, questions.length], ['purchases', 3], 'nothing is asked without an open form');
});

test('a document typed when the hourly sign-in ended comes back to the same person', async t => {
  let ended = false, refuse = true;
  const {root, state, calls} = await open(t, admin, (method, path) => {
    if (ended) return {ok: false, status: 401, json: async () => ({detail: 'Сессия завершена. Войдите снова.'})};
    if (path === '/api/stock/options') return {ok: true, status: 200, json: async () => ({items: [goods], total: 1})};
    if (method === 'POST') return refuse ? {ok: false, status: 409, json: async () => ({detail: 'Synthetic refusal'})} : {ok: true, status: 200, json: async () => ({id: 31, number: 4})};
  });
  const signIn = async user => {
    ended = false;
    Object.assign(state, {user, csrf: 'synthetic', boot: boot(user), companyId: 2, companyReady: true});
    await wait();
  };
  await click(root, 'Склад');
  await wait();
  await click(root, 'Приход товара');
  await enter(field(root, 'Откуда товар'), 'none');
  await enter(field(root, 'Основание прихода'), 'Начальные остатки');
  const search = () => find(root, x => x.tag === 'input' && x.props['aria-label'] === 'Добавить товар в документ');
  await search().props.onFocus();
  await wait();
  await click(root, find(root, x => x.tag === 'button' && plain(x).startsWith('Synthetic syrup')));
  await enter(field(root, 'Количество'), '700');
  await enter(field(root, 'Серия'), 'A1');
  await enter(field(root, 'Срок на упаковке'), '05.2028');
  const post = async () => {await submit(root); await wait(); return calls.filter(x => x.method === 'POST').at(-1).body;};
  const before = await post();
  assert.match(plain(root), /Synthetic refusal/);
  ended = true;
  await search().props.onFocus(); // любое обращение к серверу, а не только отправка документа
  await wait();
  assert.equal(state.user, null);
  await signIn({...admin, id: 9});
  assert.equal(find(root, x => x.tag === 'form' && x.props.class === 'card-b'), undefined, 'another person does not get it');
  ended = true;
  await click(root, 'Документы');
  await wait();
  await signIn(admin);
  assert.match(plain(root), /Сессия завершилась, но введённое сохранено/);
  assert.equal(state.reportEditing, true, 'the returned form is guarded like any unfinished one');
  assert.deepEqual(await post(), before, 'the same rows and the same key');
  refuse = false;
  await post();
  assert.match(plain(root), /Приход № 4 проведён/);
  ended = true;
  await click(root, 'Товары');
  await wait();
  await signIn(admin);
  assert.equal(find(root, x => x.tag === 'form' && x.props.class === 'card-b'), undefined, 'a posted document does not come back');
});

test('the journal names stock documents, orders and products by their own numbers, not by the record id', async t => {
  const audit = await compileComponent(new URL('../src/AuditHistory.vue', import.meta.url));
  const row = (id, entity, detail) => ({id, user: 'Synthetic keeper', action: 'Synthetic action ' + id, entity, entity_id: '83', date: '10.10.2026', detail});
  const items = [row(1, 'stock_document', '{"number": 24, "positions": 1}'), row(2, 'purchase_order', '{"number": 13, "status": "draft"}'), row(3, 'stock_product', '{"sku": "00007", "before": {}}'), row(4, 'request', '')];
  const view = mount(audit, {api: async () => ({items, total: 4, users: [], actions: []}), refresh: 0});
  t.after(view.unmount);
  await view.state.load();
  await settle();
  const page = plain(view.container);
  for (const words of ['Складской документ № 24', 'Заказ поставщику № 13', 'Товар 00007', 'Заявка 83']) assert.ok(page.includes(words), words);
});

test('a request made from an order takes its fields and is saved together with the link', async t => {
  const saved = {id: 77, number: 'CF-00077', status: 'draft', version: 1};
  const {root, state, calls} = await open(t, admin, (method, path) => method === 'POST' ? {ok: true, status: 200, json: async () => saved} : null);
  await state.go('purchases');
  await wait();
  await click(root, 'Открыть');
  await wait();
  await click(root, 'Создать заявку на оплату');
  await wait();
  await saveDraft(root);
  const post = calls.find(x => x.method === 'POST');
  assert.equal(post.path, '/api/purchases/orders/5/request');
  const {amount, currency, account_id, counterparty, purpose, company_id, channel} = post.body;
  assert.deepEqual({amount, currency, account_id, counterparty, purpose, company_id, channel},
    {amount: '500.00', currency: 'USD', account_id: 5, counterparty: 'Synthetic supplier', purpose: 'Synthetic order payment', company_id: 2, channel: 'bank'});
  assert.equal(state.editor, null);
  assert.equal(state.page, 'purchases');
  assert.equal(calls.at(-1).path, '/api/purchases/orders/5', 'the order card is read again with the new request');
});

test('an ordinary new request still goes to its own address', async t => {
  const {root, state, calls} = await open(t, admin, (method, path) => method === 'POST' ? {ok: true, status: 200, json: async () => ({id: 78, number: 'CF-00078', status: 'draft', version: 1})} : null);
  state.requestForm();
  await wait();
  await enter(field(root, 'Контрагент'), 'Synthetic party');
  await saveDraft(root);
  const post = calls.find(x => x.method === 'POST');
  assert.deepEqual([post.path, post.body.counterparty, post.body.currency, post.body.amount], ['/api/requests', 'Synthetic party', 'UZS', '']);
});
