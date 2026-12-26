import {test} from 'node:test';
import assert from 'node:assert/strict';
import {h, ref} from 'vue';
import {mount, settle, find, all} from './helpers/mountVue.js';
import {StockPage, button, click, deferred, enter, field, line, plain, refusal, server, submit} from './helpers/stockPages.js';
import {nextField} from '../src/stock/fields.js';
import {keepUnfinished, takeUnfinished, useUnfinished} from '../src/stock/unfinished.js';
import {fromThousandths, lastDay, lineCents, qtyText, thousandths} from '../src/stock/labels.js';

// Раздел «Склад». Товары, серии и получатели придуманы.
const today = '2026-10-10';
const lot = (id, series, quantity, extra) => ({id, series, quantity, expires: '31.05.2027', until: extra?.age === 'expired' ? '2026-10-01' : '2027-05-31', days_left: 233, age: 'ok', status: 'released', status_note: '', version: 1, ...extra});
const product = extra => ({id: 7, sku: '00007', name: 'Synthetic syrup', manufacturer: 'Synthetic plant', unit: 'фл', minimum: '0', tracking: 'expiry', archived: false, note: '', version: 3,
  quantity: '100', usable: '100', expired: '0', soon: '0', held: '0', awaited: '0', is_expired: false, is_soon: false, is_held: false, is_low: false, nearest: '2027-05-31', lots: [lot(1, 'A1', '100')], ...extra});
const counts = {active: 1, low: 0, soon: 0, expired: 1, held: 1, archived: 0};
const list = (...items) => ({items, total: items.length, page: 1, pages: 1, counts, days: 90, today});
const card = extra => ({...product(), empty_lots: [], today, history: {items: [], total: 0, page: 1, pages: 1}, ...extra});
const operation = extra => ({id: 31, number: 4, kind: 'receipt', date: today, created_at: today + 'T05:00:00Z', author: 'Synthetic keeper', party: 'Synthetic supplier', reference: 'H-1', reference_date: today, cause: '', note: '',
  order_number: null, reversed_by: null, reversal_of: null, ...extra});
const option = {id: 7, sku: '00007', name: 'Synthetic syrup', unit: 'фл', tracking: 'expiry', manufacturer: 'Synthetic plant', quantity: '100'};
const base = {'GET /api/stock/products': list(product()), 'GET /api/stock/products/7': card(), 'GET /api/stock/options': {items: [option], total: 1}, 'GET /api/stock/orders': {items: []},
  'GET /api/stock/operations': {items: [], total: 0, page: 1, pages: 1}};

async function open(t, answers = {}, props = {}) {
  const net = server({...base, ...answers}), editing = [];
  const view = mount(StockPage, {api: net.api, today, refresh: 0, canEdit: true, onEditing: value => editing.push(value), ...props});
  let mounted = true;
  const unmount = () => {if (mounted) view.unmount(); mounted = false;};
  t.after(unmount);
  await settle();
  return {...net, root: view.container, page: () => plain(view.container), editing, unmount};
}
// То же с кнопкой «Обновить данные» из шапки приложения.
async function openLive(t, answers) {
  const number = ref(0), net = server({...base, ...answers});
  const view = mount({render: () => h(StockPage, {api: net.api, today, refresh: number.value, canEdit: true})}, {});
  t.after(view.unmount);
  await settle();
  return {...net, root: view.container, page: () => plain(view.container), refresh: async () => {number.value++; await settle();}};
}
async function pick(root, name = 'Synthetic syrup') {
  await find(root, x => x.tag === 'input' && x.props['aria-label'] === 'Добавить товар в документ').props.onFocus();
  await settle();
  await click(root, find(root, x => x.tag === 'button' && plain(x).startsWith(name)));
}

test('quantities, sums and expiry dates are read by the same rules as on the server', () => {
  // Те же примеры, что в tests/test_stock.py: месяц без числа — отпуск по последний день предыдущего месяца.
  for (const text of ['05.2027', '5/2027', '05 2027', '052027', '05.27', '05,2027']) assert.equal(lastDay(text), '2027-04-30', text);
  for (const text of ['31.05.2027', '31-5-2027', '31052027', '31.05.27']) assert.equal(lastDay(text), '2027-05-31', text);
  for (const text of ['2027-05-31', '13.2027', '31.02.2027', '2027', '0527', 'май 2027', '00.2027', '00.05.2027', '']) assert.equal(lastDay(text), null, text);
  assert.equal(lastDay('01.2028'), '2027-12-31');
  assert.deepEqual(['1 500,5', '0.001', '999999999', '1.2345', '-1', '', 'x'].map(thousandths), [1500500, 1, 999999999000, null, null, null, null]);
  assert.deepEqual([1500500, 1, -250, 0, 3000].map(fromThousandths), ['1500.5', '0.001', '-0.25', '0', '3']);
  assert.deepEqual(['1234567.5', '-20', '0', null].map(qtyText), ['1\u00a0234\u00a0567,5', '−20', '0', '—']);
  assert.deepEqual([lineCents('2 000', '8 450.50'), lineCents('1,5', '0.01'), lineCents('0.001', '1'), lineCents('5', ''), lineCents('', '5')], [1690100000, 2, 0, null, null]);
  assert.equal(lineCents('999999999', '90000.00'), 8999999991000000);
});

test('the list keeps its filter, ignores a late answer and shows no writing buttons without the right', async t => {
  const slow = deferred();
  const {root, page, calls, last, editing} = await open(t, {
    'GET /api/stock/products': ({query}) => query.show === 'expired' ? slow.promise : list(product({name: query.show === 'held' ? 'Held goods' : 'Synthetic syrup'}))}, {canEdit: false});
  assert.deepEqual(calls[0], {key: 'GET /api/stock/products', query: {show: 'active', days: '90', q: '', page: '1'}, body: null});
  assert.match(page(), /Synthetic syrup/);
  button(root, 'Просрочено · 1').props.onClick();
  await click(root, 'Карантин и блокировка · 1');
  assert.match(page(), /Held goods/);
  slow.resolve(list(product({name: 'Late goods'})));
  await settle();
  assert.match(page(), /Held goods/);
  assert.doesNotMatch(page(), /Late goods/);
  await click(root, 'Открыть');
  assert.match(page(), /Серии на складе/);
  for (const label of ['Приход товара', 'Расход товара', 'Пересчёт товара', 'Новый товар', 'Изменить', 'Изменить состояние', 'Исправить серию']) assert.equal(button(root, label), undefined, label);
  await click(root, '← Назад');
  assert.equal(last('GET /api/stock/products').query.show, 'held');
  assert.equal(editing.includes(true), false);
});

test('when the list became shorter, the page shown by the server is remembered', async t => {
  const {root, page, calls} = await open(t, {'GET /api/stock/products': ({query}) => ({...list(product()), total: 120, page: Math.min(Number(query.page), 2), pages: Number(query.page) > 2 ? 2 : 3})});
  await click(root, 'Далее →');
  await click(root, 'Далее →');
  assert.match(page(), /Страница 2 из 2/);
  await click(root, '← Назад');
  assert.deepEqual(calls.filter(x => x.key === 'GET /api/stock/products').map(x => x.query.page), ['1', '2', '3', '1']);
  await click(root, 'Документы');
  await click(root, 'Товары');
  assert.equal(calls.at(-1).query.page, '1');
});

test('a failed list says so once and never leaves old rows on the screen', async t => {
  const {root, page, answers} = await open(t);
  answers['GET /api/stock/products'] = refusal(503, 'Склад и закупки временно недоступны. Попробуйте позже.');
  await click(root, 'Ниже минимума · 0');
  assert.equal(all(root, x => x.props?.role === 'alert').length, 1);
  assert.doesNotMatch(page(), /Synthetic syrup/);
  answers['GET /api/stock/products'] = new TypeError('Failed to fetch');
  await click(root, 'Все');
  assert.match(page(), /Сервер не ответил\. Проверьте соединение/);
  answers['GET /api/stock/operations'] = {items: [{...operation(), positions: 1}], total: 1, page: 1, pages: 1};
  await click(root, 'Документы');
  assert.match(page(), /Synthetic supplier/);
  answers['GET /api/stock/operations'] = new TypeError('Failed to fetch');
  await click(root, find(root, x => x.tag === 'button' && x.props['aria-pressed'] === false && plain(x) === 'Приход товара'));
  assert.doesNotMatch(page(), /Synthetic supplier/);
});

test('a receipt for an order sends only what arrived and survives refusals with the same key', async t => {
  const order = {id: 12, number: 5, version: 2, supplier: 'Synthetic supplier', supplier_inn: '', note: 'Synthetic delivery note', today, lines: [
    {id: 51, product_id: 7, sku: '00007', name: 'Synthetic syrup', manufacturer: '', unit: 'фл', tracking: 'expiry', ordered: '100', received: '0', left: '100'},
    {id: 52, product_id: 8, sku: '00008', name: 'Synthetic box', manufacturer: '', unit: 'шт', tracking: 'none', ordered: '10', received: '4', left: '6'},
    {id: 53, product_id: 9, sku: '00009', name: 'Synthetic foil', manufacturer: '', unit: 'кг', tracking: 'lot', ordered: '1', received: '1', left: '0'}]};
  let answer = refusal(409, 'Накладная H-9 этого поставщика уже проведена приходом № 3. Если это следующая часть той же поставки, отметьте это в форме.');
  const {root, page, calls, last, editing} = await open(t, {'GET /api/stock/orders': {items: [{id: 12, number: 5, supplier: 'Synthetic supplier', order_date: today, expected_date: '2026-10-12', overdue: false, positions: 3, done: 1}]},
    'GET /api/stock/orders/12': order, 'POST /api/stock/receipts': () => answer});
  await click(root, 'Приход товара');
  assert.deepEqual(editing, [true]);
  assert.match(page(), /Заказ № 5 · Synthetic supplier · ждём 12\.10\.2026/);
  await enter(field(root, 'Откуда товар'), 12);
  assert.match(page(), /Примечание к заказу: Synthetic delivery note/);
  assert.equal(line(root, 'Synthetic foil'), undefined, 'a fully received line is not offered');
  assert.equal(button(root, 'Провести приход').props.disabled, true);
  await enter(field(root, 'Номер накладной'), 'H-9');
  await enter(field(root, 'Дата накладной'), '2026-10-09');
  const syrup = line(root, 'Synthetic syrup');
  await enter(field(syrup, 'Количество'), '60');
  await enter(field(syrup, 'Серия'), 'A1');
  await enter(field(syrup, 'Срок на упаковке'), 'май');
  assert.match(plain(syrup), /Введите срок как на упаковке/);
  await enter(field(syrup, 'Срок на упаковке'), '05.2027');
  assert.match(plain(syrup), /Отпускать можно по 30\.04\.2027\./);
  await click(syrup, '+ Ещё одна серия');
  const second = all(syrup, x => x.props?.class === 'doc-row')[1];
  for (const [label, value] of [['Количество', '40'], ['Серия', 'A2'], ['Срок на упаковке', '30.06.2027']]) await enter(field(second, label), value);
  await submit(root);
  const sent = last('POST /api/stock/receipts').body;
  assert.deepEqual({...sent, token: ''}, {token: '', date: today, note: '', reference: 'H-9', reference_date: '2026-10-09', quarantine: false, repeat: false, order_id: 12, order_version: 2, lines: [
    {order_line_id: 51, quantity: '60', series: 'A1', expires: '05.2027'}, {order_line_id: 51, quantity: '40', series: 'A2', expires: '30.06.2027'}]});
  assert.match(sent.token, /^[A-Za-z0-9-]{16,64}$/);
  assert.match(page(), /Накладная H-9 этого поставщика уже проведена/);
  // Ответ потерян: форма остаётся, повтор уходит с тем же ключом, и сервер называет уже проведённый документ.
  await enter(field(root, 'Это следующая часть поставки'), true);
  answer = new TypeError('Failed to fetch');
  await submit(root);
  assert.match(page(), /Сервер не ответил\. Проверьте соединение и повторите/);
  answer = refusal(409, 'Этот документ уже проведён под № 14. Обновите список.');
  await submit(root);
  const posts = calls.filter(x => x.key === 'POST /api/stock/receipts').map(x => x.body);
  assert.deepEqual(posts.map(x => [x.token, x.repeat, x.lines]), [false, true, true].map(repeat => [sent.token, repeat, sent.lines]));
  assert.match(page(), /Документ № 14 уже был проведён при первой отправке/);
  assert.equal(last('GET /api/stock/operations').query.page, '1');
  assert.equal(editing.at(-1), false);
});

test('a receipt tells the free goods and the lines of one product at two prices apart', async t => {
  const row = {product_id: 7, sku: '00007', name: 'Synthetic syrup', manufacturer: '', unit: 'фл', tracking: 'none', ordered: '9', received: '0', left: '9', free: false};
  let lines = [{...row, id: 51, position: 1}, {...row, id: 52, position: 2, free: true}];
  const {root} = await open(t, {'GET /api/stock/orders': {items: [{id: 12, number: 5, supplier: 'Synthetic supplier'}, {id: 13, number: 6, supplier: 'Synthetic supplier'}]},
    'GET /api/stock/orders/12': () => ({id: 12, number: 5, version: 2, lines}), 'GET /api/stock/orders/13': () => ({id: 13, number: 6, version: 2, lines: [...lines, {...row, id: 53, position: 3}]})});
  const texts = () => all(root, x => x.tag === 'section' && x.props['aria-label'] === 'Synthetic syrup').map(plain);
  await click(root, 'Приход товара');
  await enter(field(root, 'Откуда товар'), 12);
  assert.deepEqual(texts().map(x => [/Бесплатный товар/.test(x), /Строка заказа/.test(x)]), [[false, false], [true, false]]);
  await enter(field(root, 'Откуда товар'), 13);
  assert.deepEqual(texts().map(x => (/Бесплатный товар|Строка заказа \d/.exec(x) || [''])[0]), ['Строка заказа 1', 'Бесплатный товар', 'Строка заказа 3']);
});

test('a series without its expiry date asks for it and is not offered for shipment', async t => {
  const bare = lot(1, 'A1', '100', {expires: '', until: null, days_left: null, age: 'missing'});
  let state = card({lots: [bare]});
  const {root, page, last} = await open(t, {'GET /api/stock/products/7': () => state, 'PUT /api/stock/lots/1': {id: 1, version: 2}});
  await click(root, 'Открыть');
  assert.match(page(), /A1.*Не указан срок годности/);
  await click(root, 'Расход товара');
  await enter(field(root, 'Причина расхода'), 'shipment');
  assert.match(plain(line(root, 'Synthetic syrup')), /Отпускать нельзя: Не указан срок годности/);
  // Учёт сменили на партии без срока: прежний срок серии больше не отправляется.
  state = card({tracking: 'lot', lots: [lot(1, 'A1', '100')]});
  await click(root, 'Отмена');
  await click(root, 'Исправить серию');
  await enter(field(root, 'Серия'), 'A11');
  await enter(field(root, 'Причина'), 'Synthetic typo');
  await submit(root);
  assert.deepEqual(last('PUT /api/stock/lots/1').body, {version: 1, series: 'A11', expires: '', reason: 'Synthetic typo'});
});

test('refreshing the page re-reads the order and keeps what is already typed', async t => {
  const row = {id: 51, product_id: 7, sku: '00007', name: 'Synthetic syrup', manufacturer: '', unit: 'фл', tracking: 'expiry', ordered: '100', received: '0', left: '100'};
  const answers = {'GET /api/stock/orders': {items: [{id: 12, number: 5, supplier: 'Synthetic supplier', order_date: today, expected_date: null, overdue: false, positions: 1, done: 0}]},
    'GET /api/stock/orders/12': {id: 12, number: 5, version: 2, supplier: 'Synthetic supplier', supplier_inn: '', note: '', today, lines: [row]}};
  const net = server({...base, ...answers, 'POST /api/stock/receipts': {id: 1, number: 1, order_status: 'received'}});
  const {defineComponent, h, ref} = await import('vue');
  const refresh = ref(0);
  const view = mount(defineComponent({render: () => h(StockPage, {api: net.api, today, refresh: refresh.value, canEdit: true})}), {});
  t.after(view.unmount);
  await settle();
  await click(view.container, 'Приход товара');
  await enter(field(view.container, 'Откуда товар'), 12);
  await enter(field(line(view.container, 'Synthetic syrup'), 'Количество'), '60');
  net.answers['GET /api/stock/orders/12'] = {...answers['GET /api/stock/orders/12'], version: 3, lines: [{...row, received: '20', left: '80'}]};
  refresh.value++;
  await settle();
  assert.match(plain(line(view.container, 'Synthetic syrup')), /Осталось принять ?80 фл/);
  await submit(view.container);
  const sent = net.last('POST /api/stock/receipts').body;
  assert.deepEqual([sent.order_version, sent.lines[0].quantity], [3, '60']);
  assert.match(plain(view.container), /Приход № 1 проведён\./);
});

test('Enter in a long form goes to the next field instead of posting an unfinished document', async t => {
  const {root, calls} = await open(t);
  for (const label of ['Приход товара', 'Расход товара', 'Пересчёт товара']) {
    await click(root, label);
    assert.equal(typeof find(root, x => x.tag === 'form').props.onKeydown, 'function', label);
    await click(root, 'Отмена');
  }
  const pressed = [], focused = [];
  const field = (tagName, name, disabled = false) => ({tagName, disabled, focus: () => focused.push(name)});
  const elements = [field('SELECT', 'source'), field('INPUT', 'quantity'), field('BUTTON', 'remove'), field('INPUT', 'closed', true), field('TEXTAREA', 'note'), field('BUTTON', 'post')];
  const press = (target, defaultPrevented = false) => nextField({target, defaultPrevented, currentTarget: {elements}, preventDefault: () => pressed.push(target.tagName)});
  for (const i of [0, 1, 4, 5]) press(elements[i]);
  press(elements[1], true); // поиск товара обработал Enter сам
  assert.deepEqual([pressed, focused], [['SELECT', 'INPUT'], ['quantity', 'note']]);
  assert.equal(calls.some(x => x.key.startsWith('POST')), false);
});

test('a form that closes after the next one has opened does not erase its record', async t => {
  const form = name => ({props: ['owner'], setup(props) {useUnfinished(props, name, {note: ref(name)}); return () => null;}});
  const first = form('first'), second = form('second'), shown = ref(first);
  const view = mount({setup: () => () => h(shown.value, {owner: 'synthetic'})});
  t.after(view.unmount);
  shown.value = second;
  await settle();
  keepUnfinished();
  assert.deepEqual(takeUnfinished('synthetic'), {name: 'second', restored: {note: 'second'}});
  assert.equal(takeUnfinished('synthetic'), undefined, 'it is given back once');
});

test('a late search answer does not reopen the list after a product is picked', async t => {
  const slow = deferred(), {root} = await open(t, {'GET /api/stock/options': ({query}) => query.q ? slow.promise : {items: [option], total: 1}});
  await click(root, 'Расход товара');
  const search = find(root, x => x.tag === 'input' && x.props['aria-label'] === 'Добавить товар в документ');
  await search.props.onFocus();
  await settle();
  search.props['onUpdate:modelValue']('Synth');
  search.props.onKeydown({key: 'Enter', preventDefault() {}});
  await click(root, find(root, x => x.tag === 'button' && plain(x).startsWith('Synthetic syrup')));
  slow.resolve({items: [option], total: 1});
  await settle();
  assert.ok(line(root, 'Synthetic syrup'));
  assert.equal(find(root, x => x.props?.class === 'picker-list'), undefined);
});

test('goods without an order need a basis and keep their own series rules', async t => {
  const box = {id: 8, sku: '00008', name: 'Synthetic box', unit: 'шт', tracking: 'none', manufacturer: '', quantity: '0'};
  const {root, last} = await open(t, {'GET /api/stock/options': {items: [option, box], total: 2}, 'POST /api/stock/receipts': {id: 9, number: 2, order_status: null}});
  await click(root, 'Приход товара');
  await enter(field(root, 'Откуда товар'), 'none');
  const basis = field(root, 'Основание прихода');
  assert.deepEqual([basis.props.required, basis.props.minlength], [true, 10]);
  await enter(basis, 'Начальные остатки');
  await enter(field(root, 'Новые серии поставить в карантин'), true);
  await pick(root);
  await pick(root, 'Synthetic box');
  assert.equal(field(line(root, 'Synthetic box'), 'Серия'), undefined);
  await enter(field(line(root, 'Synthetic box'), 'Количество'), '30');
  await enter(field(line(root, 'Synthetic syrup'), 'Количество'), '5');
  await enter(field(line(root, 'Synthetic syrup'), 'Серия'), 'B7');
  await enter(field(line(root, 'Synthetic syrup'), 'Срок на упаковке'), '05.2027');
  await submit(root);
  const {token, ...sent} = last('POST /api/stock/receipts').body;
  assert.deepEqual(sent, {date: today, supplier: '', supplier_inn: '', reference: '', reference_date: null, note: 'Начальные остатки', quarantine: true, repeat: false, lines: [
    {product_id: 7, quantity: '5', series: 'B7', expires: '05.2027'}, {product_id: 8, quantity: '30', series: '', expires: ''}]});
});

test('an issue takes the nearest expiry first and never offers a refused series for shipment', async t => {
  const lots = [lot(1, 'OLD', '80', {age: 'expired', until: '2026-10-01', expires: '01.10.2026'}), lot(2, 'HOLD', '500', {status: 'quarantine'}), lot(3, 'NEAR', '230', {age: 'soon'}), lot(4, 'FAR', '1198')];
  const {root, page, last} = await open(t, {'GET /api/stock/products/7': card({lots, quantity: '2008', usable: '1428'}), 'POST /api/stock/issues': {id: 40, number: 8}});
  await click(root, 'Расход товара');
  await enter(field(root, 'Причина расхода'), 'shipment');
  assert.equal(field(root, 'Кому отпущен товар').props.required, true);
  await enter(field(root, 'Кому отпущен товар'), 'Synthetic pharmacy');
  await pick(root);
  const goods = line(root, 'Synthetic syrup');
  assert.match(plain(goods), /Серия OLD.*Отпускать нельзя: Истёк срок годности.*Серия HOLD.*Отпускать нельзя: Карантин/);
  await enter(field(goods, 'Сколько всего'), '300');
  await submit(root);
  const {token, ...sent} = last('POST /api/stock/issues').body;
  assert.deepEqual(sent, {date: today, cause: 'shipment', recipient: 'Synthetic pharmacy', reference: '', note: '', lines: [{lot_id: 3, quantity: '230'}, {lot_id: 4, quantity: '70'}]});
  assert.match(page(), /Расход № 8 проведён\./);
  await click(root, 'Расход товара');
  await enter(field(root, 'Причина расхода'), 'shipment');
  await pick(root);
  await enter(field(line(root, 'Synthetic syrup'), 'Сколько всего'), '5000');
  assert.match(page(), /На складе меньше: распределено всё, что можно взять\./);
  // Списание просроченного: запретов отгрузки нет, а получатель не обязателен.
  await enter(field(root, 'Причина расхода'), 'expired');
  assert.ok(!field(root, 'Кому отпущен товар').props.required);
  assert.doesNotMatch(page(), /Отпускать нельзя/);
  await enter(field(line(root, 'Synthetic syrup'), 'Сколько всего'), '80');
  await submit(root);
  assert.deepEqual(last('POST /api/stock/issues').body.lines, [{lot_id: 1, quantity: '80'}]);
});

test('an issue names what each cause requires, holds one product once and re-reads its balance', async t => {
  let state = card({lots: [lot(1, 'A1', '40'), lot(2, 'A2', '40')]});
  const {defineComponent, h, ref} = await import('vue');
  const refresh = ref(0), net = server({...base, 'GET /api/stock/products/7': () => state});
  const view = mount(defineComponent({render: () => h(StockPage, {api: net.api, today, refresh: refresh.value, canEdit: true})}), {}), root = view.container;
  t.after(view.unmount);
  await settle();
  await click(root, 'Расход товара');
  const needs = [];
  for (const cause of ['shipment', 'return', 'damage', 'other']) {
    await enter(field(root, 'Причина расхода'), cause);
    needs.push([!!field(root, 'Кому отпущен товар').props.required, !!field(root, cause === 'other' ? 'Причина (не менее' : 'Примечание').props.required]);
  }
  assert.deepEqual(needs, [[true, false], [true, false], [false, false], [false, true]]);
  await pick(root);
  await assert.rejects(pick(root), /Disabled button/);
  assert.equal(all(root, x => x.tag === 'section' && x.props['aria-label'] === 'Synthetic syrup').length, 1);
  await enter(field(line(root, 'Synthetic syrup'), 'Сколько всего'), '60');
  state = card({lots: [lot(1, 'A1', '40'), lot(2, 'A2', '10')]});
  refresh.value++;
  await settle();
  assert.match(plain(root), /На складе меньше: распределено всё, что можно взять\./);
});

test('yesterday the series was still good, so yesterday\'s shipment can be entered', async t => {
  const {root, page, last} = await open(t, {'GET /api/stock/products/7': card({lots: [lot(1, 'K1', '80', {age: 'expired', until: '2026-10-09'}), lot(2, 'K2', '20')]}), 'POST /api/stock/issues': {id: 40, number: 8}});
  await click(root, 'Расход товара');
  await enter(field(root, 'Причина расхода'), 'shipment');
  await enter(field(root, 'Кому отпущен товар'), 'Synthetic pharmacy');
  await pick(root);
  await enter(field(line(root, 'Synthetic syrup'), 'Сколько всего'), '15');
  assert.match(page(), /Серия K1.*Отпускать нельзя: Истёк срок годности/);
  await enter(field(root, 'Дата расхода'), '2026-10-09');
  assert.doesNotMatch(page(), /Отпускать нельзя/);
  await submit(root);
  assert.deepEqual(last('POST /api/stock/issues').body.lines, [{lot_id: 1, quantity: '15'}]);
});

test('the total stays on the screen when a refresh leaves one series', async t => {
  let state = card({lots: [lot(1, 'A1', '5'), lot(2, 'A2', '5')]});
  const {root, page, last, refresh} = await openLive(t, {'GET /api/stock/products/7': () => state, 'POST /api/stock/issues': {id: 40, number: 8}});
  await click(root, 'Расход товара');
  await enter(field(root, 'Причина расхода'), 'damage');
  await pick(root);
  const goods = () => line(root, 'Synthetic syrup');
  await enter(field(goods(), 'Сколько всего'), '8');
  state = card({lots: [lot(1, 'A1', '5')]});
  await refresh();
  assert.ok(field(goods(), 'Сколько всего'));
  assert.match(page(), /На складе меньше: распределено всё, что можно взять\./);
  await submit(root);
  assert.equal(last('POST /api/stock/issues'), undefined);
  await enter(field(goods(), 'Сколько всего'), '5');
  await submit(root);
  assert.deepEqual(last('POST /api/stock/issues').body.lines, [{lot_id: 1, quantity: '5'}]);
});

test('lines typed for an order survive another order that did not load', async t => {
  const waiting = {id: 5, number: 3, version: 2, supplier: 'Synthetic supplier', note: '', lines: [{id: 31, position: 1, free: false, product_id: 7, name: 'Synthetic syrup', sku: '00001', manufacturer: '', unit: 'фл', tracking: 'expiry', quantity: '10', left: '10'}]};
  const short = n => ({id: n, number: n, supplier: 'Synthetic supplier', expected_date: null, overdue: false, positions: 1, done: 0});
  const {root, last} = await open(t, {'GET /api/stock/orders': {items: [short(5), short(6)]}, 'GET /api/stock/orders/5': waiting, 'GET /api/stock/orders/6': refusal(503, 'Synthetic refusal'),
    'POST /api/stock/receipts': {id: 1, number: 1, order_status: 'confirmed'}});
  await click(root, 'Приход товара');
  const source = () => field(root, 'Откуда товар');
  await enter(source(), 5);
  await enter(field(line(root, 'Synthetic syrup'), 'Количество'), '4');
  await enter(field(line(root, 'Synthetic syrup'), 'Серия'), 'B7');
  // Второй заказ не загрузился дважды: пустые строки не заменяют введённое.
  for (const id of [6, 6, 5]) await enter(source(), id);
  await submit(root);
  assert.deepEqual(last('POST /api/stock/receipts').body.lines, [{order_line_id: 31, quantity: '4', series: 'B7', expires: ''}]);
});

test('a count that came back after a new sign-in is compared with the current balance', async t => {
  const props = {owner: 'stock-1-1'}, path = 'GET /api/stock/products/7';
  const first = await open(t, {[path]: card({lots: [lot(1, 'A1', '5')]})}, props);
  await click(first.root, 'Пересчёт товара');
  await pick(first.root);
  await enter(field(line(first.root, 'Synthetic syrup'), 'На складе фактически'), '5');
  assert.match(first.page(), /Совпадает с учётом/);
  keepUnfinished();
  first.unmount();
  const {page} = await open(t, {[path]: card({lots: [lot(1, 'A1', '3')]})}, props);
  assert.match(page(), /по учёту 3 фл/);
  assert.match(page(), /Излишек 2/);
});

test('a quantity typed for a series is neither sent nor dropped silently after the cause forbids that series', async t => {
  const {root, page, last} = await open(t, {'GET /api/stock/products/7': card({lots: [lot(1, 'OLD', '80', {age: 'expired'}), lot(2, 'NEW', '20')]}), 'POST /api/stock/issues': {id: 40, number: 8}});
  await click(root, 'Расход товара');
  await enter(field(root, 'Причина расхода'), 'damage');
  await pick(root);
  const series = i => all(line(root, 'Synthetic syrup'), x => String(x.props?.class || '').startsWith('doc-row')).filter(x => plain(x).startsWith('Серия'))[i];
  await enter(field(series(0), 'Количество'), '3');
  await enter(field(series(1), 'Количество'), '1');
  assert.equal(field(root, 'Сколько всего').props.modelValue ?? field(root, 'Сколько всего').value, '4');
  await enter(field(root, 'Причина расхода'), 'production');
  await submit(root);
  assert.equal(last('POST /api/stock/issues'), undefined);
  assert.match(page(), /Проверьте количество: по каждому товару/);
  await enter(field(series(1), 'Количество'), '2');
  await submit(root);
  assert.deepEqual(last('POST /api/stock/issues').body.lines, [{lot_id: 2, quantity: '2'}]);
});

test('a total typed before the cause is spread again, and nothing on the screen is left out of the document', async t => {
  const {root, page, last, calls} = await open(t, {'GET /api/stock/products/7': card({lots: [lot(1, 'OLD', '80', {age: 'expired'}), lot(2, 'NEW', '200')]}), 'POST /api/stock/issues': {id: 40, number: 8}});
  const posts = () => calls.filter(x => x.key === 'POST /api/stock/issues').length;
  await click(root, 'Расход товара');
  await pick(root);
  await submit(root);
  assert.match(page(), /Проверьте количество/, 'a product without a quantity');
  await enter(field(root, 'Сколько всего'), '100');
  await enter(field(root, 'Причина расхода'), 'production');
  for (const total of ['5000', '10 шт']) {
    await enter(field(root, 'Сколько всего'), total);
    await submit(root);
    assert.equal(posts(), 0, total);
  }
  await enter(field(root, 'Причина расхода'), 'damage');
  await enter(field(root, 'Сколько всего'), '100');
  await enter(field(root, 'Причина расхода'), 'production');
  await submit(root);
  assert.deepEqual(last('POST /api/stock/issues').body.lines, [{lot_id: 2, quantity: '100'}]);
});

test('a refusal of the server is shown as it is, and a too long document is not sent', async t => {
  const lots = Array.from({length: 201}, (_, i) => lot(i + 1, 'S' + i, '1'));
  const {root, page, answers, last} = await open(t, {'GET /api/stock/products/7': card({lots}), 'POST /api/stock/issues': refusal(503, 'Склад и закупки временно недоступны. Попробуйте позже.')});
  await click(root, 'Расход товара');
  await enter(field(root, 'Причина расхода'), 'damage');
  await pick(root);
  await enter(field(root, 'Сколько всего'), '201');
  await submit(root);
  assert.match(page(), /В одном документе не больше 200 строк/);
  assert.equal(last('POST /api/stock/issues'), undefined);
  await enter(field(root, 'Сколько всего'), '200');
  await submit(root);
  assert.match(page(), /Склад и закупки временно недоступны/);
  answers['POST /api/stock/issues'] = refusal(502, 'Некорректный ответ сервера');
  await submit(root);
  assert.match(page(), /Сервер не ответил/);
});

test('a series typed without a quantity in a receipt from an order is not lost silently', async t => {
  const goods = {id: 1, product_id: 7, sku: '00007', name: 'Synthetic syrup', manufacturer: '', unit: 'фл', tracking: 'expiry', ordered: '5', received: '0', left: '5'};
  const {root, page, last} = await open(t, {'POST /api/stock/receipts': refusal(422, 'reason: String should have at least 10 characters'),
    'GET /api/stock/orders': {items: [{id: 5, number: 12, supplier: 'Synthetic supplier', expected_date: null}]}, 'GET /api/stock/orders/5': {id: 5, number: 12, version: 1, supplier: 'Synthetic supplier', supplier_inn: '', note: '', lines: [goods]}});
  await click(root, 'Приход товара');
  await enter(field(root, 'Откуда товар'), 5);
  assert.equal(field(root, 'Количество').props.required, false, 'a line that did not arrive stays empty');
  await enter(field(root, 'Серия'), 'B7');
  assert.equal(field(root, 'Количество').props.required, true);
  // Случайная смена основания ничего не стирает.
  await enter(field(root, 'Откуда товар'), 'none');
  await pick(root);
  assert.equal(document.activeElement, field(root, 'Количество'), 'the input goes on in the picked product');
  await enter(field(root, 'Количество'), '9');
  await enter(field(root, 'Откуда товар'), 5);
  await enter(field(root, 'Количество'), '5');
  await enter(field(root, 'Срок на упаковке'), '05.2027');
  await enter(field(root, 'Откуда товар'), 'none');
  await enter(field(root, 'Откуда товар'), 5);
  await submit(root);
  assert.deepEqual(last('POST /api/stock/receipts').body.lines, [{order_line_id: 1, quantity: '5', series: 'B7', expires: '05.2027'}]);
  assert.match(page(), /Проверьте поля формы/, 'an English refusal of a field check is not shown as it is');
});

test('an order chosen by mistake does not come back over another basis', async t => {
  const slow = deferred(), {root, page} = await open(t, {'GET /api/stock/orders': {items: [{id: 5, number: 12, supplier: 'Synthetic supplier', expected_date: null}]}, 'GET /api/stock/orders/5': () => slow.promise});
  await click(root, 'Приход товара');
  field(root, 'Откуда товар').props['onUpdate:modelValue'](5);
  field(root, 'Откуда товар').props.onChange();
  await enter(field(root, 'Откуда товар'), 'none');
  slow.resolve({id: 5, number: 12, version: 1, supplier: 'Synthetic supplier', supplier_inn: '', note: '', lines: [{id: 1, product_id: 7, sku: '00007', name: 'Synthetic syrup', manufacturer: '', unit: 'фл', tracking: 'expiry', ordered: '5', received: '0', left: '5'}]});
  await settle();
  assert.ok(field(root, 'Основание прихода'));
  assert.doesNotMatch(page(), /Осталось принять/);
});

test('a count sends the balance it was made against and asks a reason only for a difference', async t => {
  const {root, page, last} = await open(t, {'GET /api/stock/products/7': card({lots: [lot(1, 'A1', '100'), lot(2, 'A2', '40')], empty_lots: [lot(3, 'GONE', '0')]}), 'POST /api/stock/counts': {id: 41, number: 9, changed: 1}});
  await click(root, 'Открыть');
  await click(root, 'Пересчёт товара');
  const goods = () => line(root, 'Synthetic syrup'), row = series => find(goods(), x => x.props?.class === 'doc-row' && plain(x).startsWith('Серия ' + series));
  assert.equal(row('GONE'), undefined);
  await enter(field(row('A1'), 'На складе фактически'), '100');
  assert.match(plain(row('A1')), /Совпадает с учётом/);
  assert.equal(field(root, 'Примечание').props.required, false);
  await enter(field(root, 'Показать серии без остатка'), true);
  await enter(field(row('GONE'), 'На складе фактически'), '2');
  assert.match(plain(row('GONE')), /Излишек 2/);
  await enter(field(root, 'Показать серии без остатка'), false);
  assert.ok(row('GONE'), 'a counted series stays on the screen');
  const reason = field(root, 'Причина расхождения');
  assert.deepEqual([reason.props.required, reason.props.minlength], [true, 10]);
  await enter(reason, 'Synthetic reason');
  await submit(root);
  const {token, ...sent} = last('POST /api/stock/counts').body;
  assert.deepEqual(sent, {note: 'Synthetic reason', lines: [{lot_id: 1, expected: '100', actual: '100'}, {lot_id: 3, expected: '0', actual: '2'}]});
  assert.match(page(), /Пересчёт № 9 проведён\..*Серии на складе/, 'a form opened from the card returns to the card');
});

test('the state and a typo of a series are saved with the version and a reason', async t => {
  const {root, page, last, editing, answers, unmount} = await open(t, {'POST /api/stock/lots/1/status': refusal(409, 'Данные уже изменены. Обновите страницу, а если открыта форма, откройте её заново.'), 'PUT /api/stock/lots/1': {id: 1, series: 'A11', expires: '05.2027', version: 2}});
  await click(root, 'Открыть');
  await click(root, 'Изменить состояние');
  assert.deepEqual(editing, [true]);
  const opened = find(root, x => x.props?.class === 'detail-row');
  assert.match(plain(opened.parent.children[opened.parent.children.indexOf(opened) - 1]), /^A1/, 'the form opens right under its series');
  assert.equal(document.activeElement, field(root, 'Новое состояние'), 'and takes the input at once');
  assert.deepEqual(all(field(root, 'Новое состояние'), x => x.tag === 'option').map(x => x.props.value), ['quarantine', 'blocked']);
  await enter(field(root, 'Новое состояние'), 'blocked');
  await enter(field(root, 'Причина'), 'Synthetic recall letter');
  await submit(root);
  assert.deepEqual(last('POST /api/stock/lots/1/status').body, {version: 1, status: 'blocked', reason: 'Synthetic recall letter'});
  assert.match(page(), /Данные уже изменены/);
  assert.equal(field(root, 'Новое состояние').tag, 'select', 'the draft stays after a refusal');
  await click(root, 'Отмена');
  assert.doesNotMatch(page(), /Данные уже изменены/, 'an old refusal does not stay over another form');
  await click(root, 'Изменить состояние');
  await enter(field(root, 'Новое состояние'), 'blocked');
  await enter(field(root, 'Причина'), 'Synthetic recall letter');
  answers['POST /api/stock/lots/1/status'] = {id: 1, status: 'blocked', version: 2};
  await submit(root);
  assert.match(page(), /Состояние серии изменено\./);
  assert.equal(editing.at(-1), false);
  await click(root, 'Исправить серию');
  await enter(field(root, 'Серия'), 'A11');
  await enter(field(root, 'Срок на упаковке'), '05.2027');
  await enter(field(root, 'Причина'), 'Synthetic typo');
  unmount();
  assert.equal(editing.at(-1), false, 'leaving the section forgets the unfinished form');
});

test('a series without stock is hidden until asked for and can still be corrected', async t => {
  // Приход с ошибкой в сроке отменили: пока срок серии прежний, сервер не примет её повторно.
  const {root, page, last, answers} = await open(t, {'GET /api/stock/products/7': card({quantity: '0', usable: '0', lots: [], empty_lots: [lot(9, 'B2', '0', {expires: '05.2026', status: 'quarantine'})]}), 'PUT /api/stock/lots/9': {id: 9, series: 'B2', expires: '05.2028', version: 2}});
  await click(root, 'Открыть');
  assert.match(page(), /Серий с остатком нет\./);
  assert.equal(button(root, 'Исправить серию'), undefined);
  await enter(field(root, 'Показать серии без остатка'), true);
  await click(root, 'Исправить серию');
  assert.equal(field(root, 'Показать серии без остатка').props.disabled, true, 'an open form is not hidden together with its series');
  await enter(field(root, 'Срок на упаковке'), '05.2028');
  await enter(field(root, 'Причина'), 'Synthetic typo in the year');
  answers['GET /api/stock/products/7'] = card({quantity: '0', usable: '0', lots: [], empty_lots: [lot(9, 'B2', '0', {expires: '05.2028', version: 2})]});
  await submit(root);
  assert.deepEqual(last('PUT /api/stock/lots/9').body, {version: 1, series: 'B2', expires: '05.2028', reason: 'Synthetic typo in the year'});
  assert.match(page(), /Серия исправлена\..*05\.2028/);
  answers['GET /api/stock/products/7'] = card();
  await click(root, '← Назад');
  await click(root, 'Открыть');
  assert.equal(field(root, 'Показать серии без остатка'), undefined, 'nothing to show when every series has stock');
});

test('a posted document is only reversed, with a reason and one key', async t => {
  const document = {...operation(), can_reverse: true, lines: [{id: 1, product_id: 7, sku: '00007', name: 'Synthetic syrup', unit: 'фл', series: 'A1', expires: '05.2027', quantity: '60', counted: null}]};
  let answer = new TypeError('Failed to fetch');
  const {root, page, calls} = await open(t, {'GET /api/stock/operations': {items: [{...operation(), positions: 1}, {...operation({id: 32, number: 5, kind: 'issue', cause: 'shipment', party: 'Synthetic pharmacy'}), positions: 2}], total: 2, page: 1, pages: 1},
    'GET /api/stock/operations/31': document, 'POST /api/stock/operations/31/reverse': () => answer});
  await click(root, 'Документы');
  assert.match(page(), /Приход товара № 4.*Synthetic supplier.*Расход товара № 5.*Отгрузка покупателю ?Synthetic pharmacy/);
  await click(root, 'Открыть');
  assert.match(page(), /Synthetic keeper · 10\.10\.2026, 10:00/);
  await click(root, 'Отменить документ');
  await enter(field(root, 'Причина'), 'Synthetic mistake');
  await submit(root);
  assert.match(page(), /Сервер не ответил/);
  answer = {id: 33, number: 6};
  await submit(root);
  const sent = calls.filter(x => x.key.startsWith('POST')).map(x => x.body);
  assert.equal(sent.length, 2);
  assert.deepEqual(sent[0], sent[1]);
  assert.match(page(), /Документ отменён документом № 6\./);
});

test('a document is reversed only when the server allows it, and its reason counts as typing', async t => {
  let state = {...operation(), can_reverse: true, lines: []};
  const answers = {'GET /api/stock/operations': {items: [{...operation(), positions: 1}], total: 1, page: 1, pages: 1}, 'GET /api/stock/operations/31': () => state};
  const {root, editing} = await open(t, answers);
  await click(root, 'Документы');
  await click(root, 'Открыть');
  await click(root, 'Отменить документ');
  assert.equal(editing.at(-1), true);
  await click(root, '← Назад');
  assert.equal(editing.at(-1), false);
  state = {...state, can_reverse: false};
  await click(root, 'Открыть');
  assert.equal(button(root, 'Отменить документ'), undefined);
});

test('a new product opens its card and an edited one returns to it', async t => {
  const {root, page, last} = await open(t, {'POST /api/stock/products': product(), 'PUT /api/stock/products/7': product()});
  await click(root, 'Новый товар');
  assert.match(page(), /Для лекарств, субстанций и сырья/);
  await enter(field(root, 'Название'), 'Synthetic syrup');
  await enter(field(root, 'Единица измерения'), 'фл');
  await submit(root);
  assert.deepEqual(last('POST /api/stock/products').body, {name: 'Synthetic syrup', sku: '', manufacturer: '', unit: 'фл', minimum: '0', tracking: 'expiry', note: ''});
  assert.match(page(), /Товар добавлен\. Проведите приход.*Серии на складе/);
  await click(root, 'Изменить');
  await enter(field(root, 'В архиве'), true);
  await submit(root);
  assert.deepEqual([last('PUT /api/stock/products/7').body.version, last('PUT /api/stock/products/7').body.archived], [3, true]);
  assert.match(page(), /Товар сохранён\..*Серии на складе/);
});
