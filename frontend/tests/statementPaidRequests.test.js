import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {compileComponent, mount, settle, text} from './helpers/mountVue.js';
import {sources} from '../src/i18n/uz/index.js';

// 2.41.0 «Закрыть оплаченные по выпискам». Banks, requests and amounts are synthetic.
const component = await compileComponent(new URL('../src/requests/StatementPaidRequests.vue', import.meta.url));
const PREVIEW = '/api/bank-statements/request-links/company/preview';
const COMMIT = '/api/bank-statements/request-links/company/commit';
const place = {account_id: 2, account_name: 'Synthetic new bank', currency: 'UZS'};
const link = {kind: 'link', batch_id: 7, ...place, line_id: 11, ledger_id: 21, request_id: 5, number: 'CF-00005', request_version: 4,
  date: '2026-11-20', document_number: 'SYN001', counterparty: 'Synthetic supplier', counterparty_inn: '300000005',
  request_counterparty: 'Supplier', amount: '75.00', basis: 'amount_inn', from_category_name: 'Не распределено',
  category_name: 'Synthetic article', status: 'ready', reason: ''};
const pay = {...link, kind: 'pay', batch_id: 8, line_id: 12, ledger_id: null, request_id: 6, number: 'CF-00006', basis: 'cf_number'};
const manual = {kind: 'link', batch_id: 9, ...place, line_id: 13, ledger_id: 23, date: '2026-11-21', document_number: 'SYN003',
  counterparty: 'Synthetic twin', counterparty_inn: '300000006', amount: '40.00', purpose: 'Synthetic purchase',
  reason: 'К списанию подходят несколько заявок.', reasons: ['К списанию подходят несколько заявок.'],
  candidates: [{request_id: 31, number: 'CF-00031', request_version: 2, counterparty: 'Twin one', amount: '40.00', due_date: '2026-11-21', reason: 'К списанию подходят несколько заявок.'},
               {request_id: 32, number: 'CF-00032', request_version: 3, counterparty: 'Twin two', amount: '40.00', due_date: '2026-11-22', reason: 'К списанию подходят несколько заявок.'}]};
const match = {kind: 'match', batch_id: 9, ...place, line_id: 14, ledger_id: null, date: '2026-11-22', document_number: 'SYN004',
  counterparty: 'Synthetic other', counterparty_inn: '300000007', amount: '35.00', purpose: 'Synthetic service',
  reason: 'Однозначной пары нет (другая дата без номера CF или несколько совпадений): сопоставьте строку вручную.', reasons: [],
  candidates: [{request_id: 41, number: 'CF-00041', request_version: 5, counterparty: 'Other', amount: '35.00', due_date: '2026-11-25'}]};
const stuck = {request_id: 51, number: 'CF-00051', request_version: 1, counterparty: 'Waiting supplier', amount: '90.00', currency: 'UZS',
  request_account_id: 2, request_account_name: 'Synthetic new bank', line_account_id: 1, line_account_name: 'Synthetic old bank',
  line_id: 61, batch_id: 3, ledger_id: 71, date: '2026-11-10', document_number: 'OLD001', kind: 'posted', lines: 1, action: 'move_operations'};
const snapshot = {ready: [link, pay], manual: [manual, match], blocked: [], stuck: [], skipped: [], linked: [],
  counts: {ready: 2, link: 1, pay: 1, manual: 2, blocked: 0, stuck: 0, skipped: 0, linked: 0, statements: 3},
  can_link: true, can_unlink: false, token: 'a'.repeat(64)};
const reason = 'Банк уже списал оплату по этим заявкам';
const commits = calls => calls.filter(([url]) => url === COMMIT);

async function opened(api, props = {}) {
  const view = mount(component, {api, companyId: 1, canView: true, ...props});
  await view.state.check(); await settle();
  return view;
}

test('a hidden block never reads or writes', async t => {
  const calls = [];
  const view = mount(component, {api: async url => { calls.push(url); return snapshot; }, companyId: 1, canView: false});
  t.after(view.unmount);
  await view.state.check(); await view.state.close();
  assert.deepEqual(calls, []); assert.equal(text(view.container), '');
});

test('one-click rows are pre-ticked; the commit needs a reason, a check and the token, and is sent once', async t => {
  const calls = []; let finish, changed = 0;
  const api = async (url, options) => { calls.push([url, options]); if (url === PREVIEW) return snapshot; return new Promise(resolve => { finish = resolve; }); };
  const view = await opened(api, {onChanged: () => changed++});
  t.after(view.unmount);
  assert.deepEqual(JSON.parse(calls[0][1].body), {});
  assert.deepEqual([view.state.links, view.state.pays], [[11], [12]]);
  const page = text(view.container);
  assert.match(page, /привязка без новой операции/); assert.match(page, /оплата по строке выписки \(первый расход\)/);
  assert.match(page, /Закрыть однозначные: 2/);
  await view.state.close();
  assert.equal(commits(calls).length, 0, 'a reason is required');
  view.state.reason = 'коротко'; view.state.confirmed = true; await view.state.close();
  assert.equal(commits(calls).length, 0, 'the reason is at least 10 characters');
  view.state.reason = reason; view.state.confirmed = false; await view.state.close();
  assert.equal(commits(calls).length, 0, 'the check box is required');
  view.state.toggle(view.state.ready[1], false);
  assert.equal(view.state.confirmed, false);
  view.state.confirmed = true;
  const pending = view.state.close(); await settle(); await view.state.close();
  assert.equal(commits(calls).length, 1, 'a double click sends one commit');
  assert.deepEqual(JSON.parse(commits(calls)[0][1].body),
    {token: snapshot.token, line_ids: [11], pay_line_ids: [], pairs: [], reason, confirm: true});
  finish({linked: 1, paid: 0, manual_linked: 0, failed: [{line_id: 15, request_id: 9, number: 'CF-00009', reason: 'Synthetic hard budget'}], items: []});
  await pending; await settle();
  assert.equal(changed, 1);
  assert.match(text(view.container), /Привязано заявок: 1\. Остатки не изменились\./);
  assert.match(text(view.container), /Не закрыта CF-00009: Synthetic hard budget/);
  assert.equal(calls.filter(([url]) => url === PREVIEW).length, 2, 'the company is checked again');
});

test('a manual choice is one radio per candidate and is sent as a pair; a review line uses /match', async t => {
  const calls = [];
  const api = async (url, options) => { calls.push([url, options]);
    if (url === PREVIEW) return snapshot;
    if (url === COMMIT) return {linked: 0, paid: 1, manual_linked: 1, failed: [], items: []};
    return {status: 'manual_paid', request_id: 41, ledger_id: 99, payment_date: '2026-11-22'}; };
  const view = await opened(api);
  t.after(view.unmount);
  view.state.toggle(view.state.ready[0], false);
  view.state.pick(view.state.manualLinks[0], 99);
  assert.deepEqual(view.state.pairs, [], 'only a listed candidate can be chosen');
  view.state.pick(view.state.manualLinks[0], 32); await settle();
  assert.match(text(view.container), /Закрыть однозначные: 1, выбранные вручную: 1/);
  view.state.reason = reason; view.state.confirmed = true; await view.state.close(); await settle();
  assert.deepEqual(JSON.parse(commits(calls)[0][1].body),
    {token: snapshot.token, line_ids: [], pay_line_ids: [12], pairs: [{line_id: 13, request_id: 32}], reason, confirm: true});
  assert.match(text(view.container), /Привязано заявок: 1\./); assert.match(text(view.container), /Оплачено по строкам выписки: 1\./);
  const row = view.state.manualMatches[0];
  view.state.choose(row, 41); view.state.write(row, 'коротко'); await view.state.match(row);
  assert.equal(calls.filter(([url]) => url.includes('/match')).length, 0, 'the note is at least 10 characters');
  view.state.write(row, 'Synthetic payment on another bank date'); await view.state.match(row); await settle();
  const sent = calls.find(([url]) => url.includes('/match'));
  assert.equal(sent[0], '/api/bank-statements/lines/14/match');
  assert.deepEqual(JSON.parse(sent[1].body), {request_id: 41, request_version: 5, confirm: true, note: 'Synthetic payment on another bank date'});
  assert.match(text(view.container), /Строка сопоставлена с заявкой CF-00041/);
});

test('a 409 drops the preview; a lost reply locks the commit until a fresh check', async t => {
  let reads = 0, sent = 0, failure = Object.assign(Error('Выписки или заявки изменились. Проверьте заново.'), {status: 409});
  const api = async url => { if (url === PREVIEW) { reads++; return snapshot; } sent++; throw failure; };
  const view = await opened(api);
  t.after(view.unmount);
  view.state.reason = reason; view.state.confirmed = true; await view.state.close();
  assert.equal(view.state.preview, null); assert.equal(view.state.uncertain, false);
  assert.match(text(view.container), /Выписки или заявки изменились/);
  await view.state.check(); failure = Error('network');
  view.state.reason = reason; view.state.confirmed = true; await view.state.close(); await view.state.close();
  assert.equal(sent, 2); assert.equal(view.state.uncertain, true);
  assert.match(text(view.container), /Ответ о закрытии не получен\. Проверьте выписки заново перед повтором/);
  await view.state.check();
  assert.equal(view.state.uncertain, false); assert.equal(reads, 3); assert.deepEqual(view.state.links, [11]);
});

test('a company switch discards a late preview', async t => {
  let finish;
  const view = mount(component, {api: () => new Promise(resolve => { finish = resolve; }), companyId: 1, canView: true});
  t.after(view.unmount);
  const pending = view.state.check(); await settle();
  view.app._instance.props.companyId = 2; await settle();
  finish(snapshot); await pending; await settle();
  assert.equal(view.state.preview, null); assert.equal(view.state.busy, false);
});

test('requests waiting for the operations move explain the next step; a reader sees no commit', async t => {
  const moves = [];
  const api = async () => ({...snapshot, ready: [], manual: [], stuck: [stuck], can_link: false, can_unlink: true});
  const view = await opened(api, {'onOpenOperationsMove': value => moves.push(value)});
  t.after(view.unmount);
  const page = text(view.container);
  assert.match(page, /Такая заявка закроется после «Перенести операции на другой банк»/);
  assert.match(page, /Списание учтено выпиской старого банка «Synthetic old bank»\. Перенесите операции на «Synthetic new bank»/);
  assert.match(page, /Закрывает заявки расчётный бухгалтер/);
  assert.doesNotMatch(page, /Закрыть однозначные/);
  view.state.openMove(stuck);
  assert.deepEqual(moves, [{from_account_id: 1, to_account_id: 2}]);
});

test('an empty company points to the operations move first', async t => {
  const view = await opened(async () => ({...snapshot, ready: [], manual: [], stuck: [stuck]}));
  t.after(view.unmount);
  assert.match(text(view.container), /Закрыть сейчас нечего: сначала перенесите операции старого банка/);
  const none = await opened(async () => ({...snapshot, ready: [], manual: [], stuck: []}));
  t.after(none.unmount);
  assert.match(text(none.container), /Оплаченных заявок для закрытия не найдено/);
});

test('the block sits on «Заявки» under the bank move of requests and has its own dictionary', () => {
  const app = readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8');
  const requests = app.slice(app.indexOf(`<template v-if="page==='requests'">`));
  const move = requests.indexOf('<PaymentAccountMove'), closePaid = requests.indexOf('<StatementPaidRequests');
  assert.ok(move > 0 && closePaid > move, 'StatementPaidRequests follows PaymentAccountMove');
  assert.ok(closePaid < requests.indexOf('</template>'), 'inside the «Заявки» page');
  assert.match(requests.slice(closePaid, requests.indexOf('/>', closePaid)), /@changed="bankStatementsChanged"/);
  assert.ok(sources.statement_paid_requests['Закрыть оплаченные по выпискам']);
});
