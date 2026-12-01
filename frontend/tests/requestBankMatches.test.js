import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {compileComponent, mount, settle, all, text} from './helpers/mountVue.js';

const component = await compileComponent(new URL('../src/requests/RequestBankMatches.vue', import.meta.url));
const request = {id: 41, number: 'CF-00041', version: 6, date: '2026-09-18', status: 'approved', channel: 'bank'};
const line = (id, extra = {}) => ({line_id: id, batch_id: 3, date: '2026-09-16', document_number: 'SYN-' + id,
  correspondent_name: 'Synthetic supplier', correspondent_inn: '300000002', purpose: 'Synthetic purpose',
  amount: '600.00', reason: '', date_differs: true, numbers: [], number_matches: false, number_conflict: false,
  debit_predates_approval: false, ...extra});
const found = items => ({request_id: 41, request_version: 7, request_status: 'approved',
  approved_on: '2026-09-15', currency: 'UZS', items});
const buttons = (view, label) => all(view.container, n => n.tag === 'button' && text(n) === label);
const typeNote = async (view, value) => {
  const [area] = all(view.container, n => n.tag === 'textarea');
  area.props['onUpdate:modelValue'](value);
  await settle();
};

function fixture(t, api) {
  const confirmations = [], events = [];
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'window');
  globalThis.window = {confirm: question => {confirmations.push(question); return true;}};
  const view = mount(component, {api, request, money: value => value,
    onChanged: () => events.push('changed'), onBusy: value => events.push(['busy', value])});
  t.after(() => {
    view.unmount();
    if (previous) Object.defineProperty(globalThis, 'window', previous); else delete globalThis.window;
  });
  return {view, confirmations, events};
}

test('the search reads the request matches and one confirmed click matches once with the shown version', async t => {
  const calls = [];
  const api = async (url, options) => {
    calls.push({url, options});
    if (!options) return found([line(17, {numbers: ['CF-00041'], number_matches: true})]);
    const body = JSON.parse(options.body);
    assert.equal(options.method, 'POST');
    assert.equal(options.headers['Content-Type'], 'application/json');
    assert.deepEqual(body, {request_id: 41, request_version: 7, payment_date: '2026-09-16', confirm: true,
      note: 'Сверено с платёжкой банка'});
    return {status: 'manual_paid', request_id: 41, ledger_id: 9, payment_date: '2026-09-16'};
  };
  const {view, confirmations, events} = fixture(t, api);
  assert.equal(buttons(view, 'Сопоставить').length, 0);
  await buttons(view, 'Найти оплату в выписках')[0].props.onClick();
  await settle();
  assert.deepEqual(calls.map(c => c.url), ['/api/requests/41/bank-matches']);
  assert.match(text(view.container), /В назначении номер этой заявки\./);
  assert.match(text(view.container), /Дата банка отличается от плановой даты 18\.09\.2026\./);
  const [match] = buttons(view, 'Сопоставить');
  assert.equal(match.props.disabled, true);
  await typeNote(view, '  Сверено с платёжкой банка ');
  assert.equal(buttons(view, 'Сопоставить')[0].props.disabled, false);
  const click = buttons(view, 'Сопоставить')[0].props.onClick;
  await Promise.all([click(), click()]);
  await settle();
  assert.deepEqual(calls.map(c => c.url), ['/api/requests/41/bank-matches', '/api/bank-statements/lines/17/match']);
  assert.equal(confirmations.length, 1);
  assert.match(confirmations[0], /№ SYN-17 от 16\.09\.2026 с заявкой CF-00041/);
  assert.deepEqual(events, [['busy', true], 'changed', ['busy', false]]);
  assert.equal(buttons(view, 'Сопоставить').length, 0);
});

test('nothing found, another request number and a debit before approval are explained', async t => {
  let reply = found([]);
  const {view} = fixture(t, async () => reply);
  await buttons(view, 'Найти оплату в выписках')[0].props.onClick();
  await settle();
  assert.match(text(view.container), /В подтверждённых выписках этого счёта нет подходящих списаний\./);
  reply = found([line(5, {numbers: ['CF-00099'], number_conflict: true}), line(6, {debit_predates_approval: true})]);
  await buttons(view, 'Найти оплату в выписках')[0].props.onClick();
  await settle();
  assert.match(text(view.container), /Найдено списаний: 2\./);
  assert.match(text(view.container), /В назначении другой номер заявки: CF-00099\./);
  assert.match(text(view.container), /Банк списал раньше утверждения заявки \(15\.09\.2026\)\./);
  await typeNote(view, 'Сверено с платёжкой банка');
  assert.deepEqual(buttons(view, 'Сопоставить').map(b => b.props.disabled), [true, false]);
});

test('a stale card answer refreshes the card and does not keep the old version', async t => {
  const api = async (url, options) => {
    if (!options) return found([line(17)]);
    throw Object.assign(new Error('Заявка изменилась или её счёт, сумма либо ИНН не совпадают.'), {status: 409});
  };
  const {view, events} = fixture(t, api);
  await buttons(view, 'Найти оплату в выписках')[0].props.onClick();
  await settle();
  await typeNote(view, 'Сверено с платёжкой банка');
  await buttons(view, 'Сопоставить')[0].props.onClick();
  await settle();
  assert.match(text(view.container), /Заявка изменилась/);
  assert.equal(buttons(view, 'Сопоставить').length, 0);
  assert.ok(events.includes('changed'));
});

test('the request card shows the search only next to the bank payment action', () => {
  const source = fs.readFileSync(new URL('../src/requests/RequestCard.vue', import.meta.url), 'utf8');
  // 2.43.0: the search also stays while the payment is closed only by the approver's date ('pay_wait'):
  // a debit the bank already made is a fact and may be linked before that date.
  assert.match(source, /<RequestBankMatches v-if="\(can\('pay'\) \|\| can\('pay_wait'\)\) && r\.channel === 'bank'"[^>]*@changed="treasuryChanged"/);
});
