import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mount, settle, find, all} from './helpers/mountVue.js';
import {PurchasesPage, button, click, deferred, enter, enterMoney, field, plain, refusal, server, submit} from './helpers/stockPages.js';

// Раздел «Закупки». Поставщики, цены и номера заявок придуманы.
const today = '2026-10-10';
const goods = {id: 7, sku: '00007', name: 'Synthetic syrup', unit: 'фл', tracking: 'expiry', manufacturer: 'Synthetic plant', quantity: '20'};
const payment = extra => ({state: 'none', payable: '1500.00', asked: '0.00', paid: '0.00', left: '1500.00', over: '0.00', foreign: [], removed: 0, items: [], ...extra});
const head = extra => ({id: 5, number: 3, version: 1, supplier: 'Synthetic supplier', supplier_inn: '300000001', currency: 'UZS', total: '1500.00', order_date: today, expected_date: null, overdue: false, status: 'draft', ...extra});
const card = extra => ({...head(), note: '', reasons: [], author: 'Synthetic buyer', receipts: [], payment: payment(), payment_draft: null, can_link: false, actions: ['edit', 'confirm', 'cancel'],
  lines: [{id: 51, product_id: 7, sku: '00007', name: 'Synthetic syrup', manufacturer: 'Synthetic plant', unit: 'фл', quantity: '10', price: '150.00', amount: '1500.00', received: '0', left: '10'}], ...extra});
const list = (...items) => ({items: items.map(x => ({...x, positions: 1, done: 0, arrived: false, payment: payment()})), counts: {open: 1, done: 0, cancelled: 0, all: 1}, total: items.length, page: 1, pages: 1});
const base = {'GET /api/purchases/orders': list(head()), 'GET /api/purchases/orders/5': card(), 'GET /api/purchases/products': {items: [goods], total: 1}, 'GET /api/purchases/suppliers': {items: []}};

async function open(t, answers = {}, props = {}) {
  const net = server({...base, ...answers}), events = [];
  const view = mount(PurchasesPage, {api: net.api, today, refresh: 0, canEdit: true, canOpenRequest: true, onEditing: value => events.push(['editing', value]),
    'onOpen-request': item => events.push(['open', item.id]), 'onCreate-request': order => events.push(['create', order.payment_draft]), ...props});
  t.after(view.unmount);
  await settle();
  return {...net, root: view.container, page: () => plain(view.container), events};
}
async function addGoods(root) {
  await find(root, x => x.tag === 'input' && x.props['aria-label'] === 'Добавить товар в документ').props.onFocus();
  await settle();
  await click(root, find(root, x => x.tag === 'button' && plain(x).startsWith('Synthetic syrup')));
}

test('an order is saved with exact prices, and a changed supplier name drops the picked INN', async t => {
  t.mock.timers.enable({apis: ['setTimeout']});
  const {root, page, calls, last} = await open(t, {'GET /api/purchases/suppliers': {items: [{name: 'Synthetic supplier', inn: '300000001'}, {name: 'Synthetic abroad', inn: ''}]}, 'POST /api/purchases/orders': card()});
  await click(root, 'Новый заказ');
  assert.equal(button(root, 'Сохранить черновик').props.disabled, true, 'an order without goods is not saved');
  const hints = async () => {t.mock.timers.tick(300); await settle();};
  await enter(field(root, 'Поставщик'), 'Synth');
  await hints();
  await click(root, 'Synthetic supplier · 300000001');
  await enter(field(root, 'Поставщик'), 'Synthetic other');
  await hints();
  await click(root, 'Synthetic abroad');
  await enter(field(root, 'ИНН (необязательно)'), '400000002');
  await addGoods(root);
  await addGoods(root);
  const rows = all(root, x => x.tag === 'section' && x.props['aria-label'] === 'Synthetic syrup');
  await enter(field(rows[0], 'Количество'), '2 000');
  await enterMoney(field(rows[0], 'Цена с НДС за единицу'), '8450.5');
  assert.match(page(), /Итого: —/, 'no total while a line is unfinished');
  await enter(field(rows[1], 'Количество'), '100');
  await enterMoney(field(rows[1], 'Цена с НДС за единицу'), '0');
  assert.match(plain(rows[0]), /Сумма ?16 901 000/);
  assert.match(page(), /Итого: 16 901 000 UZS/);
  await submit(root);
  const {token, ...sent} = last('POST /api/purchases/orders').body;
  assert.deepEqual(sent, {supplier: 'Synthetic abroad', supplier_inn: '400000002', currency: 'UZS', order_date: today, expected_date: null, note: '', lines: [
    {product_id: 7, quantity: '2 000', price: '8450.5'}, {product_id: 7, quantity: '100', price: '0'}]});
  assert.match(page(), /Черновик заказа № 3 сохранён\..*Подтвердить заказ/);
  assert.deepEqual(calls.filter(x => x.key === 'GET /api/purchases/suppliers').map(x => x.query.q), ['Synth', 'Synthetic other']);
});

test('the INN of a picked supplier never stays with another name', async t => {
  t.mock.timers.enable({apis: ['setTimeout']});
  const {root, last} = await open(t, {'GET /api/purchases/suppliers': {items: [{name: 'Synthetic supplier', inn: '300000001'}]}, 'POST /api/purchases/orders': card()});
  await click(root, 'Новый заказ');
  await enter(field(root, 'Поставщик'), 'Synthetic');
  t.mock.timers.tick(300);
  await settle();
  await click(root, 'Synthetic supplier · 300000001');
  await enter(field(root, 'Поставщик'), 'Synthetic supplier two');
  await addGoods(root);
  await submit(root);
  assert.deepEqual([last('POST /api/purchases/orders').body.supplier, last('POST /api/purchases/orders').body.supplier_inn], ['Synthetic supplier two', '']);
});

test('a lost answer keeps the form and its key, so the order is not saved twice', async t => {
  let answer = new TypeError('Failed to fetch');
  const {root, page, calls, events} = await open(t, {'POST /api/purchases/orders': () => answer});
  await click(root, 'Новый заказ');
  await enter(field(root, 'Поставщик'), 'Synthetic supplier');
  await addGoods(root);
  await submit(root);
  assert.match(page(), /Сервер не ответил\. Проверьте соединение/);
  answer = refusal(409, 'Этот заказ уже сохранён под № 8. Обновите список.');
  await submit(root);
  const sent = calls.filter(x => x.key === 'POST /api/purchases/orders').map(x => x.body);
  assert.equal(sent.length, 2);
  assert.deepEqual(sent[0], sent[1]);
  assert.match(page(), /Заказ № 8 уже был сохранён при первой отправке/);
  assert.deepEqual(events, [['editing', true], ['editing', false]]);
});

test('the advice to confirm a draft disappears once it is confirmed', async t => {
  const {root, page} = await open(t, {'POST /api/purchases/orders': card(), 'POST /api/purchases/orders/5/status': card({status: 'confirmed', actions: ['draft', 'cancel'], version: 2})});
  await click(root, 'Новый заказ');
  await enter(field(root, 'Поставщик'), 'Synthetic supplier');
  await addGoods(root);
  await submit(root);
  assert.match(page(), /Черновик заказа № \d+ сохранён\. Подтвердите его/);
  await click(root, 'Подтвердить заказ');
  assert.match(page(), /Заказ подтверждён/);
  assert.doesNotMatch(page(), /Подтвердите его/);
});

test('an edited draft goes back with its version and lines', async t => {
  const {root, last} = await open(t, {'PUT /api/purchases/orders/5': card({version: 2})});
  await click(root, 'Открыть');
  await click(root, 'Изменить');
  await enter(field(root, 'Когда ждём поставку (необязательно)'), '2026-11-01');
  await submit(root);
  assert.deepEqual(last('PUT /api/purchases/orders/5').body, {supplier: 'Synthetic supplier', supplier_inn: '300000001', currency: 'UZS', order_date: today, expected_date: '2026-11-01', note: '', version: 1,
    lines: [{product_id: 7, quantity: '10', price: '150.00'}]});
});

test('an edited order with another supplier never keeps the INN of the previous one', async t => {
  const {root, last} = await open(t, {'PUT /api/purchases/orders/5': card({version: 2})});
  await click(root, 'Открыть');
  await click(root, 'Изменить');
  await enter(field(root, 'Поставщик'), 'Synthetic other');
  assert.equal(field(root, 'ИНН (необязательно)').value, '');
  await submit(root);
  assert.deepEqual([last('PUT /api/purchases/orders/5').body.supplier, last('PUT /api/purchases/orders/5').body.supplier_inn], ['Synthetic other', '']);
});

test('the card offers only the actions sent by the server and asks a reason where it is required', async t => {
  let state = card({status: 'confirmed', actions: ['close'], version: 4});
  const {root, page, last, events, answers} = await open(t, {'GET /api/purchases/orders/5': () => state, 'POST /api/purchases/orders/5/status': refusal(422, 'Напишите причину не короче 10 символов.')});
  await click(root, 'Открыть');
  for (const label of ['Изменить', 'Подтвердить заказ', 'Отменить заказ', 'Вернуть в черновик', 'Снова ждать товар', 'Создать заявку на оплату', 'Связать готовую заявку']) assert.equal(button(root, label), undefined, label);
  await click(root, 'Закрыть с недопоставкой');
  assert.equal(last('POST /api/purchases/orders/5/status'), undefined, 'nothing is sent before the reason');
  await enter(field(root, 'Причина'), 'Synthetic reason');
  await submit(root);
  assert.deepEqual(last('POST /api/purchases/orders/5/status').body, {action: 'close', reason: 'Synthetic reason', version: 4});
  assert.match(page(), /Напишите причину не короче 10 символов\./);
  assert.ok(field(root, 'Причина'), 'the reason stays after a refusal');
  state = answers['POST /api/purchases/orders/5/status'] = card({status: 'closed', actions: ['resume'], version: 5, reasons: [{action: 'close', date: today, reason: 'Synthetic reason'}]});
  await submit(root);
  assert.match(page(), /Заказ закрыт\. К оплате остаётся только принятый товар\..*Закрыт с недопоставкой ?· 10\.10\.2026 · Synthetic reason/);
  assert.deepEqual(events, [['editing', true], ['editing', false]]);
  await click(root, '← Назад');
  state = card();
  await click(root, 'Открыть');
  answers['POST /api/purchases/orders/5/status'] = card({status: 'confirmed', actions: ['draft', 'cancel'], version: 2});
  await click(root, 'Подтвердить заказ');
  assert.deepEqual(last('POST /api/purchases/orders/5/status').body, {action: 'confirm', reason: '', version: 1});
  assert.match(page(), /Приход по этому заказу проводят в разделе «Склад»\./);
});

test('payment follows the linked requests and a new request starts from the unpaid part', async t => {
  const draft = {currency: 'UZS', amount: '500.00', counterparty: 'Synthetic supplier', counterparty_inn: '300000001', purpose: 'Synthetic purpose'};
  const item = {id: 12, number: 'CF-00012', status: 'approved', currency: 'UZS', amount: '1000.00', paid: '0.00', can_open: true, can_remove: true, date: '2026-10-15', other_party: 'Synthetic other party'};
  const paid = card({status: 'confirmed', actions: [], can_link: true, payment_draft: draft, payment: payment({state: 'asked', asked: '1000.00', left: '500.00', foreign: [{currency: 'USD', amount: '7.50'}], removed: 2,
    items: [item, {...item, id: 13, number: 'CF-00013', status: 'pending', can_open: false, date: null, other_party: ''}, {...item, id: 14, number: 'CF-00014', can_open: false, can_remove: false, topup: true, amount: '0.00'}]})});
  const {root, page, last, events} = await open(t, {'GET /api/purchases/orders/5': paid, 'POST /api/purchases/orders/5/payments': refusal(404, 'Заявка с таким номером не найдена в этой компании.'), 'DELETE /api/purchases/orders/5/payments/13': {...paid, payment: payment()}});
  await click(root, 'Открыть');
  assert.match(page(), /Запрошено заявками ?1 000 UZS/);
  assert.match(page(), /Запрошено в другой валюте: 7,50 USD\. С суммой заказа не складывается\./);
  assert.doesNotMatch(page(), /Ещё не запрошено/, 'the rest is unknown while another currency is asked');
  assert.match(page(), /CF-00014 ?.*Стала пополнением кассы и в сумму заказа не входит/);
  assert.equal(find(root, x => x.tag === 'button' && x.props['aria-label'] === 'Убрать заявку CF-00014 из заказа'), undefined, 'the server decides who may remove a request');
  assert.match(page(), /оплатить 15\.10\.2026 ?Получатель другой: Synthetic other party/);
  assert.match(page(), /Закрыто без оплаты и удалено заявок: 2\./);
  assert.equal(all(root, x => x.tag === 'button' && plain(x) === 'Открыть заявку').length, 1, 'a request the person may not see has no link');
  await click(root, 'Открыть заявку');
  await click(root, 'Создать заявку на оплату');
  assert.deepEqual(events, [['open', 12], ['create', draft]]);
  await click(root, 'Связать готовую заявку');
  await enter(field(root, 'Номер заявки'), 'cf-99');
  await submit(root);
  assert.deepEqual(last('POST /api/purchases/orders/5/payments').body, {request: 'cf-99'});
  assert.match(page(), /Заявка с таким номером не найдена/);
  await click(root, find(root, x => x.tag === 'button' && x.props['aria-label'] === 'Убрать заявку CF-00013 из заказа'));
  assert.match(page(), /Заявка CF-00013 убрана из заказа\. Сама заявка не изменилась\./);
});

test('a request that already moved money leaves the order only with a reason', async t => {
  const paid = {id: 12, number: 'CF-00012', status: 'paid', currency: 'UZS', amount: '1500.00', paid: '1500.00', can_open: true, can_remove: true, date: today, other_party: ''};
  const {root, page, last, events} = await open(t, {'GET /api/purchases/orders/5': card({status: 'confirmed', actions: [], can_link: true, payment: payment({state: 'paid', items: [paid]})}), 'DELETE /api/purchases/orders/5/payments/12': card({status: 'confirmed'})});
  await click(root, 'Открыть');
  await click(root, 'Убрать из заказа');
  assert.equal(last('DELETE /api/purchases/orders/5/payments/12'), undefined);
  assert.match(page(), /сумму заказа можно будет запросить ещё раз/);
  assert.equal(document.activeElement, field(root, 'Причина'));
  await enter(field(root, 'Причина'), 'Synthetic reason');
  await submit(root);
  assert.deepEqual(last('DELETE /api/purchases/orders/5/payments/12').body, {reason: 'Synthetic reason'});
  assert.match(page(), /Заявка CF-00012 убрана из заказа/);
  assert.deepEqual(events, [['editing', true], ['editing', false]]);
});

test('the card explains what stops a cancellation and what is left after it', async t => {
  const item = {id: 12, number: 'CF-00012', status: 'pending', currency: 'UZS', amount: '1500.00', paid: '0.00', can_open: true, can_remove: true, date: today, other_party: ''};
  let state = card({status: 'confirmed', actions: [], waiting_request: 'CF-00012', payment: payment({state: 'asked', asked: '1500.00', left: '0.00', items: [item]})});
  const {root, page} = await open(t, {'GET /api/purchases/orders/5': () => state});
  await click(root, 'Открыть');
  assert.match(page(), /Чтобы изменить или отменить заказ, сначала закройте заявку CF-00012 без оплаты/);
  await click(root, '← Назад');
  state = card({status: 'cancelled', actions: [], reasons: [{action: 'cancel', date: today, reason: 'Synthetic reason'}], payment: payment({state: 'paid', payable: '0.00', asked: '1500.00', paid: '1500.00', left: '0.00', over: '1500.00', items: [{...item, status: 'deleted', paid: '1500.00'}]})});
  await click(root, 'Открыть');
  assert.match(page(), /Отменён ?· 10\.10\.2026 · Synthetic reason/);
  assert.match(page(), /Заказ отменён, а поставщику уже оплачено 1 500 UZS\./);
  assert.doesNotMatch(page(), /Запрошено больше суммы заказа/);
  await click(root, 'Убрать из заказа');
  assert.match(page(), /Заявка удалена, поэтому вернуть её в заказ не получится\./);
  assert.doesNotMatch(page(), /ещё не оплачено/);
  // Банк оплатил только часть: остаток заявки платить уже не нужно.
  await click(root, 'Назад');
  await click(root, '← Назад');
  state = card({status: 'cancelled', actions: [], payment: payment({state: 'part', payable: '0.00', asked: '1500.00', paid: '400.00', left: '0.00', over: '1500.00', items: [{...item, status: 'approved', paid: '400.00'}]})});
  await click(root, 'Открыть');
  assert.match(page(), /поставщику уже оплачено 400 UZS\..*по его заявкам ещё не оплачено 1 100 UZS\./);
});

test('an overrun is shown, and a request is offered only when the server allows it', async t => {
  const {root, page} = await open(t, {'GET /api/purchases/orders/5': card({status: 'confirmed', actions: [], can_link: true, payment: payment({state: 'asked', asked: '1600.00', left: '0.00', over: '100.00'})})});
  await click(root, 'Открыть');
  assert.match(page(), /Запрошено больше суммы заказа на 100 UZS\. Проверьте заявки\./);
  assert.ok(button(root, 'Связать готовую заявку'));
  assert.equal(button(root, 'Создать заявку на оплату'), undefined);
});

test('a failed list of orders leaves no old rows', async t => {
  const {root, page, answers} = await open(t);
  assert.match(page(), /Synthetic supplier/);
  answers['GET /api/purchases/orders'] = new TypeError('Failed to fetch');
  await click(root, 'Все · 1');
  assert.doesNotMatch(page(), /Synthetic supplier/);
});

test('without the right to change, orders are only read', async t => {
  const {root, page} = await open(t, {'GET /api/purchases/orders/5': card({actions: [], payment: payment({items: [{id: 12, number: 'CF-00012', status: 'paid', currency: 'UZS', amount: '1500.00', paid: '1500.00', can_open: true, date: today, other_party: ''}]})})}, {canEdit: false, canOpenRequest: false});
  assert.equal(button(root, 'Новый заказ'), undefined);
  await click(root, 'Открыть');
  assert.match(page(), /CF-00012/);
  assert.deepEqual(all(root, x => x.tag === 'button').map(plain), ['← Назад']);
});

test('a late list never replaces a newer filter', async t => {
  const slow = deferred();
  const {root, page} = await open(t, {'GET /api/purchases/orders': ({query}) => query.show === 'done' ? slow.promise : list(head({supplier: query.show === 'all' ? 'Newer supplier' : 'Synthetic supplier'}))});
  button(root, 'Завершённые · 0').props.onClick();
  await click(root, 'Все · 1');
  slow.resolve(list(head({supplier: 'Late supplier'})));
  await settle();
  assert.match(page(), /Newer supplier/);
  assert.doesNotMatch(page(), /Late supplier/);
});
