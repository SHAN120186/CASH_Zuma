import {test} from 'node:test';
import assert from 'node:assert/strict';
import {compileComponent, mount, settle, find, all, text} from './helpers/mountVue.js';
import {bankTargets, hiddenBanks, requestSource, fundsWarning} from '../src/requests/paymentAccount.js';
import {setLang, lang} from '../src/i18n/index.js';

// 2.40.0: «Сменить банк оплаты» в карточке заявки и перенос заявок старого банка. Счета вымышлены.
const dialog = await compileComponent(new URL('../src/requests/PaymentAccountDialog.vue', import.meta.url));
const move = await compileComponent(new URL('../src/requests/PaymentAccountMove.vue', import.meta.url));

const money = value => String(value ?? '');
const accounts = [
  {id: 1, company_id: 3, kind: 'bank', currency: 'UZS', name: 'Old synthetic bank', opening_date: '2026-01-01', hidden_from_list: true},
  {id: 2, company_id: 3, kind: 'bank', currency: 'UZS', name: 'New synthetic bank', opening_date: '2026-09-01', hidden_from_list: false},
  {id: 3, company_id: 3, kind: 'bank', currency: 'UZS', name: 'Second old bank', opening_date: '2026-01-01', hidden_from_list: true},
  {id: 4, company_id: 3, kind: 'bank', currency: 'USD', name: 'Synthetic USD bank', opening_date: '2026-01-01', hidden_from_list: false},
  {id: 5, company_id: 9, kind: 'bank', currency: 'UZS', name: 'Other company bank', opening_date: '2026-01-01', hidden_from_list: false},
  {id: 6, company_id: 3, kind: 'cash', currency: 'UZS', name: 'Synthetic cash', opening_date: '2026-01-01', hidden_from_list: false},
  {id: 7, company_id: 3, kind: 'bank', currency: 'UZS', name: 'Late synthetic bank', opening_date: '2026-12-01', hidden_from_list: false},
  {id: 8, company_id: 3, kind: 'card', currency: 'UZS', name: 'Synthetic card', opening_date: '2026-01-01', hidden_from_list: false},
];
const request = {id: 42, number: 'CF-00042', version: 7, status: 'approved', account_id: 1, company_id: 3, currency: 'UZS',
  date: '2026-11-30', amount: '600.00', actions: ['change_bank']};

const button = (root, label) => find(root, node => node.tag === 'button' && text(node).trim() === label);
const model = (node, value) => node.props['onUpdate:modelValue'](value);
const control = (root, label, tag) => {
  const box = find(root, node => node.tag === 'label' && text(node).trim().startsWith(label));
  return box && find(box, node => node.tag === tag);
};
const body = call => JSON.parse(call.options.body);

test('only active bank accounts of the same company and currency are offered, opened by the due date', () => {
  assert.deepEqual(bankTargets(accounts, requestSource(request), request.date).map(a => a.id), [2]);
  // Без срока (массовый перенос) сервер проверяет дату каждой заявки сам.
  assert.deepEqual(bankTargets(accounts, accounts[0]).map(a => a.id), [2, 7]);
  assert.deepEqual(bankTargets(accounts, null), []);
  assert.deepEqual(hiddenBanks(accounts).map(a => a.id), [1, 3]);
  assert.equal(fundsWarning({after: {short: false}}, 'UZS', money), '');
  assert.equal(fundsWarning({after: {short: true, as_of: '2026-11-30', available: '-100.00'}}, 'UZS', money),
    'На новом счёте не хватает денег на 2026-11-30: доступно -100.00 UZS.');
});

test('the request card dialog sends the version, the new bank and the reason once', async t => {
  const calls = [], done = [], busy = [];
  const reply = {request: {...request, account_id: 2}, account: {id: 2, name: 'New synthetic bank'},
    funds: {before: {short: false}, after: {short: false}}};
  const view = mount(dialog, {api: async (url, options) => { calls.push({url, options}); return reply; }, request, accounts,
    onDone: value => done.push(value), onBusy: value => busy.push(value)});
  t.after(view.unmount);
  await settle();
  const select = control(view.container, 'Новый банк', 'select');
  assert.deepEqual(select.options.map(o => text(o)), ['New synthetic bank · UZS']);
  assert.match(text(view.container), /Сумма, получатель, статья, дата и согласования не меняются\./);
  assert.match(text(view.container), /Резерв заявки перейдёт на новый счёт\./);

  model(control(view.container, 'Причина', 'textarea'), 'коротко');
  await view.state.submit();
  await settle();
  assert.equal(calls.length, 0);
  assert.match(text(find(view.container, node => node.props?.role === 'alert')), /не короче 10 символов/);

  model(control(view.container, 'Причина', 'textarea'), '  Старый банк закрыт, платим с нового  ');
  const first = view.state.submit(), second = view.state.submit();
  await Promise.all([first, second]);
  await settle();
  assert.equal(calls.length, 1, 'a double click changes the bank once');
  assert.equal(calls[0].url, '/api/requests/42/payment-account');
  assert.deepEqual(body(calls[0]), {version: 7, account_id: 2, reason: 'Старый банк закрыт, платим с нового'});
  assert.deepEqual(done, [reply]);
  assert.deepEqual(busy, [true, false]);
});

test('no matching bank leaves the dialog without a submit', async t => {
  const view = mount(dialog, {api: async () => assert.fail('no request'), request: {...request, currency: 'EUR'}, accounts});
  t.after(view.unmount);
  await settle();
  assert.match(text(view.container), /Нет действующего банковского счёта в EUR этой компании\./);
  assert.equal(find(view.container, node => node.tag === 'button' && node.props.type === 'submit').props.disabled, true);
});

test('bulk move previews, needs a reason and a tick, then commits the signed list', async t => {
  const previous = lang.value;
  setLang('ru');
  t.after(() => setLang(previous));
  const calls = [], changed = [];
  const review = {currency: 'UZS', token: 'a'.repeat(64), total: '1300.00',
    eligible: [{id: 42, number: 'CF-00042', version: 7, counterparty: 'Supplier LLC', counterparty_inn: '301234567', amount: '600.00', date: '2026-11-30'},
               {id: 43, number: 'CF-00043', version: 2, counterparty: 'Second LLC', counterparty_inn: '', amount: '700.00', date: '2026-12-02'}],
    blocked: [{id: 44, number: 'CF-00044', version: 1, counterparty: 'Third LLC', amount: '800.00', date: '2026-12-03',
               reasons: ['Заявка переведена из сумов в валюту: банк не меняется.']}],
    funds: {before: {reserved: '0.00', available: '5000.00', short: false}, after: {reserved: '1300.00', available: '3700.00', short: false}}};
  const api = async (url, options) => {
    calls.push({url, options});
    if (url.endsWith('/preview')) return review;
    return {moved: 2, ids: [42, 43], funds: review.funds, review_statements: [{batch_id: 5, lines: 3}]};
  };
  const hidden = mount(move, {api, accounts, rows: [{...request, actions: ['pay']}], money});
  t.after(hidden.unmount);
  await settle();
  assert.equal(button(hidden.container, 'Перенести заявки на другой банк'), undefined, 'no request offers the action');

  const view = mount(move, {api, accounts, rows: [request], money, onChanged: value => changed.push(value)});
  t.after(view.unmount);
  await settle();
  button(view.container, 'Перенести заявки на другой банк').props.onClick();
  await settle();
  assert.deepEqual(control(view.container, 'Старый банк', 'select').options.map(o => text(o)), ['Old synthetic bank · UZS', 'Second old bank · UZS']);
  assert.deepEqual(control(view.container, 'Новый банк', 'select').options.map(o => text(o)), ['New synthetic bank · UZS', 'Late synthetic bank · UZS']);
  assert.deepEqual([view.state.form.from_account_id, view.state.form.to_account_id], [1, 2]);

  button(view.container, 'Проверить заявки').props.onClick();
  await settle();
  assert.equal(calls[0].url, '/api/requests/payment-account/preview');
  assert.deepEqual(body(calls[0]), {from_account_id: 1, to_account_id: 2});
  const page = text(view.container);
  assert.match(page, /Перейдут на новый банк: 2/);
  assert.match(page, /CF-00042/);
  assert.match(page, /ИНН 301234567/);
  assert.match(page, /Останутся на старом банке: 1/);
  assert.match(page, /Заявка переведена из сумов в валюту: банк не меняется\./);
  assert.match(page, /Резерв на новом счёте: было 0\.00, станет 1300\.00 UZS\. Доступно после переноса: 3700\.00 UZS\./);

  const submit = button(view.container, 'Перенести заявок: 2');
  assert.equal(submit.props.disabled, true, 'the list must be confirmed first');
  model(control(view.container, 'Проверил список', 'input'), true);
  await settle();
  await view.state.commit();
  await settle();
  assert.equal(calls.length, 1, 'no commit without a reason');
  model(control(view.container, 'Причина', 'textarea'), 'Старый банк закрыт с 1 декабря');
  await settle();
  await view.state.commit();
  await settle();
  assert.equal(calls.length, 2);
  assert.equal(calls[1].url, '/api/requests/payment-account/commit');
  assert.deepEqual(body(calls[1]), {from_account_id: 1, to_account_id: 2, token: 'a'.repeat(64), reason: 'Старый банк закрыт с 1 декабря'});
  assert.equal(changed.length, 1);
  assert.match(text(view.container), /Перенесено заявок: 2\. В выписках нового банка ждут проверки строки: 3\./);
  assert.equal(all(view.container, node => node.tag === 'table').length, 0);
});

test('a changed list after preview asks to check again', async t => {
  const calls = [];
  const api = async (url, options) => {
    calls.push({url, options});
    if (url.endsWith('/preview')) return {currency: 'UZS', token: 'b'.repeat(64), eligible: [{id: 42, number: 'CF-00042', counterparty: 'Supplier LLC', amount: '600.00', date: '2026-11-30'}],
      blocked: [], funds: {before: {reserved: '0.00', available: '1.00'}, after: {reserved: '600.00', available: '-599.00', short: true, as_of: '2026-11-30'}}};
    throw Object.assign(new Error('Заявки или счета изменились. Проверьте перенос заново.'), {status: 409});
  };
  const view = mount(move, {api, accounts, rows: [request], money});
  t.after(view.unmount);
  await settle();
  view.state.start();
  await settle();
  await view.state.check();
  await settle();
  assert.match(text(view.container), /На новом счёте не хватает денег на 2026-11-30: доступно -599\.00 UZS\./);
  model(control(view.container, 'Проверил список', 'input'), true);
  model(control(view.container, 'Причина', 'textarea'), 'Старый банк закрыт с 1 декабря');
  await settle();
  await view.state.commit();
  await settle();
  assert.equal(calls.length, 2);
  assert.equal(view.state.review, null);
  assert.match(text(find(view.container, node => node.props?.role === 'alert')), /Проверьте перенос заново/);
});

test('the request card marks the old bank and opens the dialog only with the server action', async t => {
  const card = await compileComponent(new URL('../src/requests/RequestCard.vue', import.meta.url), {'./PaymentAccountDialog.vue': dialog});
  const saved = ['window', 'document'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]);
  globalThis.document = {activeElement: null, addEventListener() {}, removeEventListener() {}};
  const views = [];
  t.after(() => {
    // Сначала карточки снимают свои обработчики, затем возвращается прежний document.
    for (const view of views) view.unmount();
    for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key]; }
  });
  const row = actions => ({...request, counterparty: 'Supplier LLC', priority: 'urgent', channel: 'bank', account: 'Old synthetic bank',
    account_hidden: true, category: 'Synthetic expense', purpose: 'Synthetic purchase', actions, required_documents: [], documents_list: [],
    history: [], route: {}});
  const calls = [], events = [];
  let actions = [];
  const api = async (url, options = {}) => {
    calls.push({url, options});
    if (url === '/api/requests/42/payment-account') {
      actions = [];
      return {request: row([]), account: {id: 2, name: 'New synthetic bank'},
        funds: {before: {short: false}, after: {short: true, as_of: '2026-11-30', available: '-50.00'}}};
    }
    return {...row(actions), account_hidden: actions.length > 0};
  };
  actions = ['pay'];
  const plain = mount(card, {id: 42, api, companyUrl: url => url, money, accounts});
  views.push(plain);
  await settle();
  assert.equal(button(plain.container, 'Сменить банк оплаты'), undefined);

  actions = ['change_bank'];
  const view = mount(card, {id: 42, api, companyUrl: url => url, money, accounts, onChanged: () => events.push('changed')});
  views.push(view);
  await settle();
  assert.match(text(view.container), /Old synthetic bank.*Старый банк \(карточка скрыта\)/);
  button(view.container, 'Сменить банк оплаты').props.onClick();
  await settle();
  assert.deepEqual(control(view.container, 'Новый банк', 'select').options.map(o => text(o)), ['New synthetic bank · UZS']);
  model(control(view.container, 'Причина', 'textarea'), 'Старый банк закрыт, платим с нового');
  await settle();
  await find(view.container, node => node.tag === 'form' && node.props['aria-label'] === 'Сменить банк оплаты').props.onSubmit({preventDefault() {}});
  await settle();
  const writes = calls.filter(call => call.options.method);
  assert.equal(writes.length, 1);
  assert.deepEqual(body(writes[0]), {version: 7, account_id: 2, reason: 'Старый банк закрыт, платим с нового'});
  assert.deepEqual(events, ['changed']);
  const page = text(view.container);
  assert.match(page, /Банк оплаты изменён: «New synthetic bank»\. На новом счёте не хватает денег на 2026-11-30: доступно -50\.00 UZS\./);
  assert.doesNotMatch(page, /Старый банк \(карточка скрыта\)/);
  assert.equal(button(view.container, 'Сменить банк оплаты'), undefined);
});

test('a refusal closes the dialog, reloads the card and keeps the server reason', async t => {
  const card = await compileComponent(new URL('../src/requests/RequestCard.vue', import.meta.url), {'./PaymentAccountDialog.vue': dialog});
  const saved = ['window', 'document'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]);
  globalThis.document = {activeElement: null, addEventListener() {}, removeEventListener() {}};
  const views = [];
  t.after(() => {
    for (const view of views) view.unmount();
    for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key]; }
  });
  const reads = [];
  const api = async (url, options = {}) => {
    if (options.method) throw Object.assign(new Error('В выписке старого банка такое списание ждёт проверки: сопоставьте строку старого банка.'), {status: 409});
    reads.push(url);
    return {...request, counterparty: 'Supplier LLC', priority: 'urgent', channel: 'bank', account: 'Old synthetic bank', account_hidden: true,
      category: 'Synthetic expense', purpose: 'Synthetic purchase', required_documents: [], documents_list: [], history: [], route: {}};
  };
  const view = mount(card, {id: 42, api, companyUrl: url => url, money, accounts});
  views.push(view);
  await settle();
  button(view.container, 'Сменить банк оплаты').props.onClick();
  await settle();
  model(control(view.container, 'Причина', 'textarea'), 'Старый банк закрыт, платим с нового');
  await settle();
  await find(view.container, node => node.tag === 'form' && node.props['aria-label'] === 'Сменить банк оплаты').props.onSubmit({preventDefault() {}});
  await settle();
  assert.equal(reads.length, 2, 'the card is read again after the refusal');
  assert.equal(view.state.changingBank, false);
  assert.equal(view.state.busy, false);
  assert.match(text(find(view.container, node => node.props?.role === 'alert')), /сопоставьте строку старого банка\. Карточка обновлена\./);
});
