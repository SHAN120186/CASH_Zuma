// The owner's report of 23.12.2026: the bot counted 38 requests at the ZUMA director while the director's
// first screen said there was nothing to decide. The page asked for one currency, the bot counts all of them.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {compileComponent, mount, settle, text, all, find} from './helpers/mountVue.js';
import {canDecide} from '../src/requests/workflow.js';

const overview = await compileComponent(new URL('../src/overview/OverviewPage.vue', import.meta.url));
const today = '2026-12-24';
const request = (id, currency, extra = {}) => ({id, number: `SYN-${id}`, status: 'pending', date: '2026-12-28', currency,
  amount: '15.00', counterparty: `Synthetic recipient ${id}`, purpose: 'Synthetic purpose', priority: 'normal',
  approval_stage: 'director', actions: ['approve', 'return', 'close'], ...extra});
const director = {role: 'director', company_role: 'director', holding_role: null};

function mountFor(rows, {currency = 'UZS', rights = ['view', 'approve', 'requests-view', 'export'], requestsOnly = false, go = []} = {}) {
  const calls = [];
  const api = async url => {
    const parsed = new URL(url, 'https://synthetic.test'), q = parsed.searchParams;
    calls.push(parsed);
    if (parsed.pathname === '/api/requests') {
      const items = rows.filter(r => r.status === q.get('state') && (!q.get('currency') || r.currency === q.get('currency')));
      const page = Number(q.get('page')), size = Number(q.get('page_size'));
      return {items: structuredClone(items.slice((page - 1) * size, page * size)), total: items.length};
    }
    if (parsed.pathname === '/api/accounts') return [];
    if (parsed.pathname === '/api/ledger') return {items: [], total: 0};
    if (parsed.pathname === '/api/budgets') return [];
    if (parsed.pathname === '/api/dashboard') return {pending_count: 0, pending_amount: '0.00', reserve: '0.00', forecast: []};
    return {};
  };
  const view = mount(overview, {api, companyId: 3, company: {id: 3, code: 'ZUMA', name: 'ZUMA'}, currency, today,
    showRequestPanels: true, requestsOnly, has: right => rights.includes(right), canDecide, canOpenRequests: true,
    onGo: (...args) => go.push(args)});
  return {view, calls, go};
}
const block = view => find(view.container, node => node.tag === 'section' && node.props.id === 'ov-decisions');
const buttons = node => all(node, x => x.tag === 'button');

test('the director opens the site in UZS and sees every waiting request, whatever its currency', async t => {
  const rows = [...Array.from({length: 30}, (_, i) => request(100 + i, 'USD')), ...Array.from({length: 8}, (_, i) => request(200 + i, 'EUR'))];
  const {view, calls, go} = mountFor(rows);
  t.after(view.unmount); await settle(); await settle();
  assert.equal(view.state.decisions.length, 38);
  const chip = view.state.chips.find(x => x.target === 'ov-decisions');
  assert.equal(`${chip.text} ${chip.words}`, '38 заявок ждут вашего решения');
  const shown = text(block(view));
  assert.doesNotMatch(shown, /не требуется/);
  assert.match(shown, /Synthetic recipient 100/);
  assert.match(shown, /15,00 USD/);
  assert.equal((shown.match(/Synthetic recipient/g) || []).length, 6);
  const more = buttons(block(view)).find(x => text(x) === 'Показать ещё 32');
  await more.props.onClick(); await settle();
  assert.equal((text(block(view)).match(/Synthetic recipient/g) || []).length, 38, 'the whole queue opens in place');
  await buttons(block(view)).find(x => text(x) === 'Свернуть').props.onClick(); await settle();
  assert.equal((text(block(view)).match(/Synthetic recipient/g) || []).length, 6);
  assert.match(shown, /По валютам:\s*USD — 30\s*EUR — 8/);
  const pending = calls.filter(u => u.pathname === '/api/requests' && u.searchParams.get('state') === 'pending');
  assert.equal(pending.length, 1, 'one read for all currencies, not one per currency');
  assert.equal(pending[0].searchParams.has('currency'), false);
  // The list in «Заявки» is filtered by one currency: the buttons open the one with the requests.
  for (const label of ['Все заявки', 'USD — 30', 'EUR — 8']) {
    await buttons(block(view)).find(x => text(x).startsWith(label)).props.onClick();
  }
  assert.deepEqual(go, [['requests', {status: 'pending', currency: 'USD'}], ['requests', {status: 'pending', currency: 'USD'}],
    ['requests', {status: 'pending', currency: 'EUR'}]]);
});

test('with requests only in the selected currency nothing is added to the block', async t => {
  const {view, go} = mountFor([request(1, 'UZS'), request(2, 'UZS')]);
  t.after(view.unmount); await settle(); await settle();
  assert.equal(view.state.decisions.length, 2);
  assert.doesNotMatch(text(block(view)), /По валютам/);
  await buttons(block(view)).find(x => text(x).startsWith('Все заявки')).props.onClick();
  assert.deepEqual(go, [['requests', {status: 'pending', currency: 'UZS'}]]);
});

test('a request the server does not let this person decide is not counted as theirs', async t => {
  const {view} = mountFor([request(1, 'USD', {actions: ['return', 'close']}), request(2, 'USD', {approval_stage: 'check', actions: ['return', 'close']})]);
  t.after(view.unmount); await settle(); await settle();
  assert.equal(view.state.decisions.length, 0);
  assert.match(text(block(view)), /Решений от вас сейчас не требуется\./);
});

test('who only reads the requests keeps the list of the selected currency', async t => {
  const {view, calls} = mountFor([request(1, 'USD', {actions: []}), request(2, 'UZS', {actions: []})], {rights: ['view', 'requests-view']});
  t.after(view.unmount); await settle(); await settle();
  assert.equal(block(view), undefined);
  assert.equal(calls.find(u => u.searchParams.get('state') === 'pending').searchParams.get('currency'), 'UZS');
  assert.deepEqual(view.state.pendingPreview.map(r => r.id), [2]);
});

test('the accountant sees checks and payments of every currency, as the bot counts them', async t => {
  const rows = [request(1, 'USD', {approval_stage: 'check', actions: ['check', 'return']}),
    request(2, 'USD', {status: 'approved', date: '2026-12-20', account: 'Dollar bank', approval_stage: null, actions: ['pay']}),
    request(3, 'EUR', {status: 'approved', date: '2026-12-24', account: 'Euro bank', approval_stage: null, actions: ['pay']}),
    request(4, 'EUR', {status: 'approved', date: '2026-12-29', account: 'Euro bank', approval_stage: null, amount: '77.00', actions: []})];
  const {view, calls, go} = mountFor(rows, {rights: ['request_check', 'pay_bank', 'pay_cash', 'requests-view'], requestsOnly: true});
  t.after(view.unmount); await settle(); await settle();
  assert.ok(calls.every(u => !u.searchParams.has('currency')));
  assert.deepEqual(view.state.decisions.map(r => r.id), [1]);
  assert.deepEqual(view.state.payments.map(r => r.id), [2, 3]);
  assert.deepEqual(view.state.upcoming.map(r => [r.id, r.currency]), [[4, 'EUR']]);
  const payments = find(view.container, node => node.tag === 'section' && node.props.id === 'ov-payments');
  assert.match(text(payments), /По валютам:\s*USD — 1\s*EUR — 1/);
  assert.match(text(payments), /77\S* EUR/);
  await buttons(payments).find(x => text(x).startsWith('К оплате')).props.onClick();
  assert.equal(go.at(-1)[1].status, 'approved');
  assert.ok(['USD', 'EUR'].includes(go.at(-1)[1].currency));
});
