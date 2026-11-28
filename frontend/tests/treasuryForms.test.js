import test from 'node:test';
import assert from 'node:assert/strict';
import {compileComponent, mount, settle, text} from './helpers/mountVue.js';

const cardPanel = await compileComponent(new URL('../src/requests/CardPaymentPanel.vue', import.meta.url));
const currencyPanel = await compileComponent(new URL('../src/requests/CurrencyChainPanel.vue', import.meta.url));
const treasuryPage = await compileComponent(new URL('../src/treasury/TreasuryPage.vue', import.meta.url));
const request = {id: 1, version: 1};
const money = value => String(value ?? '');

test('a card refresh preserves the typed fee until the underlying document changes', async t => {
  const card = {id: 2, version: 1, state: 'planned', can_pay: true, enough: true,
    currency: 'UZS', balance: '100.00', amount: '20.00', fee_amount: '1.00'};
  const api = async () => { throw Object.assign(new Error('Conflict'), {status: 409}); };
  const view = mount(cardPanel, {api, request, card, money});
  t.after(view.unmount);
  view.state.action = 'pay';
  view.state.pay.fee_amount = '1.47';
  await view.state.submitPayment();
  await settle();
  view.app._instance.props.card = {...card};
  await settle();
  assert.equal(view.state.pay.fee_amount, '1.47');
  assert.equal(view.state.action, 'pay');
  view.app._instance.props.card = {...card, can_pay: false};
  await settle();
  assert.equal(view.state.action, '');
  view.app._instance.props.card = {...card, version: 2, fee_amount: '2.00'};
  await settle();
  assert.equal(view.state.pay.fee_amount, '2.00');
});

test('card register appends the next page and resets the cursor when the filter changes', async t => {
  const urls = [];
  const api = async url => {
    urls.push(url);
    const query = new URL(url, 'http://localhost').searchParams;
    if (query.get('status') === 'verified') return {items: [], counts: {}, next_cursor: null};
    return query.has('cursor') ? {items: [{id: 1}], counts: {}, next_cursor: null}
      : {items: [{id: 2}], counts: {}, next_cursor: '2026-09-16:2'};
  };
  const view = mount(treasuryPage, {api, money});
  t.after(view.unmount);
  await settle();
  await view.state.loadRegister(view.state.register.next_cursor);
  assert.deepEqual(view.state.register.items.map(item => item.id), [2, 1]);
  assert.equal(new URL(urls.at(-1), 'http://localhost').searchParams.get('cursor'), '2026-09-16:2');
  assert.equal(view.state.register.next_cursor, null);
  view.state.status = 'verified';
  await settle();
  assert.deepEqual(view.state.register.items, []);
  assert.ok(!urls.at(-1).includes('cursor='));
});

test('the register closes an edit on refresh and cannot overwrite a newer bank check', async t => {
  const row = {id: 4, version: 1, can_control: true, control_status: 'to_check'};
  let current = row;
  const api = async () => ({items: [current], counts: {}});
  const view = mount(treasuryPage, {api, money});
  t.after(view.unmount);
  await settle();
  view.state.edit(row);
  assert.equal(view.state.form.version, 1);
  current = {...row, version: 2, statement_checked: true};
  await view.state.loadRegister();
  assert.equal(view.state.editing, null);
  view.state.edit(view.state.register.items[0]);
  assert.equal(view.state.form.version, 2);
  assert.equal(view.state.form.statement_checked, true);
});

test('FX forms explain invalid inputs and close when a refreshed action is unavailable', async t => {
  const conversion = {id: 8, version: 1, state: 'blocked', documents: {}, can_credit: true,
    block_amount: '1000', planned_amount: '1', planned_rate: '1000', fee_percent: '0'};
  const fx = {request_id: 1, currency: 'USD', account: {}, conversions: [conversion], parts: [],
    can_pay: true, payment_status: 'partial', outstanding: '12.00', parent_payable: '4.00', max_payment: '4.00'};
  const view = mount(currencyPanel, {api: async () => ({}), request, fx, money});
  t.after(view.unmount);
  view.state.startStep(conversion, 'credit');
  view.state.step.rate = 'abc';
  await settle();
  assert.match(text(view.container), /Укажите курс/);
  view.app._instance.props.fx = {...fx, conversions: [{...conversion, can_credit: false}]};
  await settle();
  assert.equal(view.state.open, '');
  view.state.startPayment();
  assert.equal(view.state.payment.amount, '4.00');
  view.state.payment.amount = 'wrong';
  await settle();
  assert.match(text(view.container), /Укажите положительную сумму оплаты/);
  view.app._instance.props.fx = {...fx, can_pay: false};
  await settle();
  assert.equal(view.state.open, '');
});
