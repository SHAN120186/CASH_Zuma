import {test} from 'node:test';
import assert from 'node:assert/strict';
import {compileComponent, mount, settle, find, all, text} from './helpers/mountVue.js';
import {tashkentToday} from '../src/requests/cashFunding.js';
import {setLang, lang} from '../src/i18n/index.js';

// Настоящие компоненты карточки заявки: форма конвертации внутри валютной заявки и оплата корпоративной картой.
const moneyInput = await compileComponent(new URL('../src/MoneyInput.vue', import.meta.url));
const conversionForm = await compileComponent(new URL('../src/conversion/ConversionForm.vue', import.meta.url), {'../MoneyInput.vue': moneyInput});
const fxPanel = await compileComponent(new URL('../src/requests/FxRequestPanel.vue', import.meta.url), {'../conversion/ConversionForm.vue': conversionForm});
const cardPanel = await compileComponent(new URL('../src/requests/CardPaymentPanel.vue', import.meta.url), {'../MoneyInput.vue': moneyInput});
const planPanel = await compileComponent(new URL('../src/requests/CurrencyPlanPanel.vue', import.meta.url));
const treasuryPanel = await compileComponent(new URL('../src/requests/TreasuryPanel.vue', import.meta.url),
  {'./CardPaymentPanel.vue': cardPanel, './FxRequestPanel.vue': fxPanel, './CurrencyPlanPanel.vue': planPanel});

const money = value => String(value ?? '');
const accounts = [
  {id: 1, company_id: 3, kind: 'bank', currency: 'UZS', name: 'Synthetic UZS bank'},
  {id: 2, company_id: 3, kind: 'bank', currency: 'UZS', name: 'Archived UZS bank', archived: true},
  {id: 4, company_id: 3, kind: 'cash', currency: 'UZS', name: 'Synthetic cash'},
  {id: 5, company_id: 3, kind: 'bank', currency: 'USD', name: 'Synthetic USD bank'},
  {id: 6, company_id: 3, kind: 'card', currency: 'UZS', name: 'Synthetic card'},
];
const categories = [
  {id: 10, type: 'outcome', name: 'Synthetic supplies', activity: 'operating'},
  {id: 11, type: 'outcome', name: 'Комиссия банка (synthetic)', activity: 'operating'},
  {id: 12, type: 'income', name: 'Synthetic income', activity: 'operating'},
  {id: 13, type: 'outcome', name: 'Synthetic conversion', activity: 'conversion'},
  {id: 14, type: 'outcome', name: 'Synthetic unclassified', activity: 'unclassified'},
  {id: 15, type: 'outcome', name: 'Retired synthetic fee', activity: 'operating', retired: true},
];
// То, что FxRequestPanel передаёт форме: валютная заявка и её счёт.
const fxTarget = {id: 42, version: 9, number: 'CF-00042', account: 'Synthetic USD bank', currency: 'USD'};
const fxRequest = {id: 42, version: 9, status: 'approved', channel: 'bank', currency: 'USD', number: 'CF-00042'};
const cardRequest = {id: 42, version: 9, status: 'approved', channel: 'card', currency: 'UZS', number: 'CF-00042'};
const conversion = extra => ({id: 8, version: 1, date: '2026-11-27', state: 'done', from_account: 'Synthetic UZS bank', to_account: 'Synthetic USD bank',
  currency: 'USD', currency_amount: '5000.00', uzs_amount: '64000000.00', rate: '12800.00', fee_amount: '0.00', reference: 'SYN-FX-1',
  request_id: 42, number: 'CF-00042', ...extra});
const fx = extra => ({request_id: 42, number: 'CF-00042', currency: 'USD', account_id: 5, account: 'Synthetic USD bank', amount: '10000.00',
  bought: '5000.00', missing: '5000.00', conversions: [conversion()], can_convert: true, convert_after_approval: false, can_cancel: false, ...extra});
const card = extra => ({id: 3, version: 1, state: 'planned', account_id: 6, account: 'Synthetic card', currency: 'UZS', fee_percent: '1.00',
  fee_amount: '995.00', fee_category_id: 11, fee_category: 'Комиссия банка (synthetic)', actual_fee: null, amount: '99500.00', total: '100495.00',
  paid_date: null, paid_reference: '', payment_ledger_id: null, fee_ledger_id: null,
  fee_categories: [{id: 11, name: 'Комиссия банка (synthetic)'}, {id: 10, name: 'Synthetic supplies'}], can_pay: true, can_cancel: false, ...extra});
const view = (kind, extra) => ({request_id: 42, number: 'CF-00042', status: 'approved', version: 9, kind,
  ...(kind === 'card' ? {card: card()} : kind === 'fx' ? {fx: fx()} : {}), ...extra});

const button = (root, label) => find(root, node => node.tag === 'button' && text(node).trim() === label);
const buttons = root => all(root, node => node.tag === 'button').map(node => text(node).trim());
const labelled = (root, label) => find(root, node => node.tag === 'label' && text(node).startsWith(label));
const control = (root, label, tag = 'input') => {const box = labelled(root, label); return box && find(box, node => node.tag === tag);};
const pill = root => find(root, node => node.tag === 'span' && String(node.props.class).split(' ').includes('pill'));
const alert = root => find(root, node => node.tag && node.props.role === 'alert');
const submitButton = root => find(root, node => node.tag === 'button' && node.props.type === 'submit');
const submitForm = root => find(root, node => node.tag === 'form').props.onSubmit({preventDefault() {}});
// Ввод суммы идёт через обработчик input компонента MoneyInput, как в браузере.
function type(input, value) {input.value = value; input.selectionStart = value.length; input.props.onInput({target: input, inputType: 'insertText'});}
// v-model обычного поля: тот же обработчик, который вызывает событие input/change браузера.
const model = (node, value) => node.props['onUpdate:modelValue'](value);
const body = call => JSON.parse(call.options.body);
function component(mounted, type) {
  const visit = vnode => {
    if (!vnode || typeof vnode !== 'object') return null;
    if (vnode.component) return vnode.component.type === type ? vnode.component : visit(vnode.component.subTree);
    return Array.isArray(vnode.children) ? vnode.children.map(visit).find(Boolean) ?? null : null;
  };
  return visit(mounted.app._instance.subTree);
}
function mountForm(t, api, extra = {}) {const view = mount(conversionForm, {api, accounts, categories, request: fxTarget, ...extra}); t.after(view.unmount); return view;}
function mountFx(t, api, extra = {}) {const view = mount(fxPanel, {api, request: fxRequest, fx: fx(), money, accounts, categories, ...extra}); t.after(view.unmount); return view;}
function mountCard(t, api, extra = {}) {const view = mount(cardPanel, {api, request: cardRequest, card: card(), money, ...extra}); t.after(view.unmount); return view;}
function mountTreasury(t, api, extra = {}) {
  const view = mount(treasuryPanel, {api, request: fxRequest, money, accounts, categories, ...extra}); t.after(view.unmount); return view;
}

test('conversion posts ungrouped sums, the trimmed rate and the currency counted by the rate to the request', async t => {
  const calls = [], done = [], busy = [];
  const reply = view('fx');
  const form = mountForm(t, async (url, options) => { calls.push({url, options}); return reply; },
    {onDone: value => done.push(value), onBusy: value => busy.push(value)});
  await settle();
  // Валюта приходит на счёт заявки: выбора валютного счёта больше нет, списание — только с сумового банковского счёта.
  const selects = all(form.container, node => node.tag === 'select');
  assert.equal(selects.length, 1);
  assert.deepEqual(selects[0].options.map(text), ['Synthetic UZS bank']);
  assert.equal(form.state.form.from_account_id, 1);
  assert.doesNotMatch(text(form.container), /На валютный счёт/);
  assert.match(text(form.container), /Валюта придёт на счёт заявки CF-00042: «Synthetic USD bank»\./);
  assert.equal(form.state.form.date, tashkentToday());
  assert.equal(submitButton(form.container).props.disabled, true);

  type(control(form.container, 'Сумма, сум'), '128 000 000');
  await settle();
  assert.equal(form.state.form.uzs_amount, '128000000');
  assert.equal(submitButton(form.container).props.disabled, true, 'a rate or the credited currency is still required');
  model(control(form.container, 'Курс, сумов за 1 USD'), ' 12 800 ');
  await settle();
  assert.equal(form.state.form.currency_amount, '10000.00');
  assert.equal(control(form.container, 'Придёт, USD').props.value, '10 000.00');
  assert.match(text(form.container), /Считается по курсу; можно поправить\./);
  assert.match(text(form.container), /Со счёта «Synthetic UZS bank» уйдёт 128 000 000 сум → на счёт «Synthetic USD bank» придёт 10 000\.00 USD\./);
  assert.equal(submitButton(form.container).props.disabled, false);

  model(control(form.container, 'Дата'), '2026-11-27');
  model(control(form.container, 'Номер документа банка (необязательно)'), 'SYN-FX-1');
  const first = submitForm(form.container), second = form.state.submit();
  await Promise.all([first, second]);
  await settle();
  assert.equal(calls.length, 1, 'a double click sends one conversion');
  assert.equal(calls[0].url, '/api/treasury/requests/42/conversions');
  assert.equal(calls[0].options.method, 'POST');
  assert.deepEqual(body(calls[0]), {request_version: 9, date: '2026-11-27', from_account_id: 1, uzs_amount: '128000000.00', rate: '12 800',
    currency_amount: '10000.00', fee_amount: '', fee_category_id: null, reference: 'SYN-FX-1', note: ''});
  assert.deepEqual(done, [reply]);
  assert.deepEqual(busy, [true, false]);
});

test('a currency amount typed by hand survives a new rate; clearing it returns to the rate', async t => {
  const calls = [];
  const form = mountForm(t, async (url, options) => { calls.push({url, options}); return {}; });
  await settle();
  type(control(form.container, 'Сумма, сум'), '128000000');
  model(control(form.container, 'Курс, сумов за 1 USD'), '12800');
  await settle();
  assert.equal(form.state.form.currency_amount, '10000.00');
  // Банк мог зачислить чуть иначе: вписанная сумма не пересчитывается по курсу.
  type(control(form.container, 'Придёт, USD'), '9 990.50');
  await settle();
  assert.equal(form.state.form.currency_amount, '9990.50');
  assert.match(text(form.container), /Сумма вписана вручную\./);
  model(control(form.container, 'Курс, сумов за 1 USD'), '12 810');
  await settle();
  assert.equal(form.state.form.currency_amount, '9990.50');
  assert.match(text(form.container), /придёт 9 990\.50 USD\./);
  await form.state.submit();
  assert.deepEqual([body(calls[0]).rate, body(calls[0]).currency_amount], ['12 810', '9990.50']);
  type(control(form.container, 'Придёт, USD'), '');
  model(control(form.container, 'Курс, сумов за 1 USD'), '12800');
  await settle();
  assert.equal(form.state.form.currency_amount, '10000.00');
  assert.match(text(form.container), /Считается по курсу; можно поправить\./);
});

test('a hand-typed currency amount more than 2% away from the rate is held back with a warning', async t => {
  const calls = [];
  const form = mountForm(t, async (url, options) => { calls.push({url, options}); return {}; });
  await settle();
  type(control(form.container, 'Сумма, сум'), '12800000');
  model(control(form.container, 'Курс, сумов за 1 USD'), '12800');
  await settle();
  type(control(form.container, 'Придёт, USD'), '100 000');
  await settle();
  assert.match(text(form.container), /Сумма «Придёт» отличается от расчёта по курсу \(1 000\.00 USD\) больше чем на 2%\./);
  assert.equal(submitButton(form.container).props.disabled, true);
  type(control(form.container, 'Придёт, USD'), '990');
  await settle();
  assert.doesNotMatch(text(form.container), /больше чем на 2%/);
  assert.equal(submitButton(form.container).props.disabled, false);
  await form.state.submit();
  assert.equal(body(calls[0]).currency_amount, '990.00');
});

test('an ambiguous «12,800» rate and a purchase over twice the request are held back with warnings', async t => {
  const form = mountForm(t, async () => ({}), {request: {...fxTarget, amount: '5000.00', bought: '0.00'}});
  await settle();
  type(control(form.container, 'Сумма, сум'), '64000000');
  model(control(form.container, 'Курс, сумов за 1 USD'), '12,800');
  await settle();
  assert.match(text(form.container), /Курс с запятой перед тремя цифрами неоднозначен\./);
  assert.equal(submitButton(form.container).props.disabled, true);
  model(control(form.container, 'Курс, сумов за 1 USD'), '1 280');
  await settle();
  assert.match(text(form.container), /куплено бы больше двух сумм заявки/);
  assert.equal(submitButton(form.container).props.disabled, true);
  model(control(form.container, 'Курс, сумов за 1 USD'), '12 800');
  await settle();
  assert.doesNotMatch(text(form.container), /больше двух сумм|неоднозначен/);
  assert.equal(submitButton(form.container).props.disabled, false);
});

test('hidden bank cards are not offered as the sum account; a version conflict asks the card to reload', async t => {
  const hidden = [{id: 99, name: 'A old hidden bank', kind: 'bank', currency: 'UZS', archived: false, hidden_from_list: true}, ...accounts];
  const stale = [];
  const form = mountForm(t, async () => { const e = new Error('Заявка изменилась. Обновите карточку.'); e.status = 409; throw e; },
    {accounts: hidden, onStale: () => stale.push(true)});
  await settle();
  assert.equal(form.state.form.from_account_id, 1);
  assert.ok(!all(form.container, node => node.tag === 'option').some(node => text(node).includes('A old hidden bank')));
  type(control(form.container, 'Сумма, сум'), '12800000');
  model(control(form.container, 'Курс, сумов за 1 USD'), '12800');
  await settle();
  await form.state.submit();
  await settle();
  assert.equal(stale.length, 1);
  assert.match(text(form.container), /Заявка изменилась\. Обновите карточку\./);
});

test('the bank fee is optional; an entered fee shows its expense category and is sent with it', async t => {
  const calls = [];
  const form = mountForm(t, async (url, options) => { calls.push({url, options}); return {}; });
  await settle();
  type(control(form.container, 'Сумма, сум'), '128000000');
  model(control(form.container, 'Курс, сумов за 1 USD'), '12800');
  await settle();
  assert.equal(labelled(form.container, 'Статья комиссии'), undefined);
  await form.state.submit();
  assert.deepEqual([body(calls[0]).fee_amount, body(calls[0]).fee_category_id], ['', null]);

  type(control(form.container, 'Комиссия банка, сум (необязательно)'), '150 000');
  await settle();
  // Действующие расходные статьи компании, «комиссия» — первой; служебные, доходные и выведенные статьи не предлагаются.
  assert.deepEqual(control(form.container, 'Статья комиссии', 'select').options.map(text), ['Комиссия банка (synthetic)', 'Synthetic supplies']);
  assert.equal(form.state.form.fee_category_id, 11);
  assert.match(text(form.container), /уйдёт 128 000 000 сум и комиссия 150 000 сум → на счёт «Synthetic USD bank» придёт 10 000\.00 USD\./);
  model(control(form.container, 'Статья комиссии', 'select'), 10);
  await form.state.submit();
  assert.deepEqual([body(calls[1]).fee_amount, body(calls[1]).fee_category_id], ['150000.00', 10]);

  type(control(form.container, 'Комиссия банка, сум (необязательно)'), '0');
  await settle();
  assert.equal(labelled(form.container, 'Статья комиссии'), undefined);
  await form.state.submit();
  assert.deepEqual([body(calls[2]).fee_amount, body(calls[2]).fee_category_id], ['', null], 'a zero fee is no fee');
});

test('the conversion waits for a sum account, a positive amount and a rate or the credited currency', async t => {
  const calls = [];
  const api = async (url, options) => { calls.push({url, options}); return {}; };
  const noSource = mountForm(t, api, {accounts: accounts.filter(a => a.id !== 1)});
  await settle();
  assert.match(text(noSource.container), /Нет сумового банковского счёта\./);
  type(control(noSource.container, 'Сумма, сум'), '128000000');
  model(control(noSource.container, 'Курс, сумов за 1 USD'), '12800');
  await settle();
  assert.equal(submitButton(noSource.container).props.disabled, true);

  const form = mountForm(t, api);
  await settle();
  const amount = control(form.container, 'Сумма, сум'), rate = control(form.container, 'Курс, сумов за 1 USD');
  for (const [uzs, price] of [['', '12800'], ['0', '12800'], ['1000', ''], ['1000', 'abc'], ['1000', '12850.55555'], ['0.01', '12800']]) {
    type(amount, uzs); model(rate, price);
    await settle();
    assert.equal(submitButton(form.container).props.disabled, true, `${uzs} / ${price}`);
    assert.doesNotMatch(text(form.container), /уйдёт/, 'no summary for an incomplete conversion');
  }
  await form.state.submit();
  assert.equal(text(alert(form.container)), 'По этому курсу валюты получается ноль. Проверьте курс.');
  type(amount, '1000'); model(rate, 'abc');
  await settle();
  await form.state.submit();
  assert.equal(text(alert(form.container)), 'Укажите курс: сумов за единицу валюты, до четырёх знаков после запятой.');
  assert.equal(calls.length, 0);
  // Без курса сервер считает его сам по зачисленной валюте.
  model(rate, '');
  type(control(form.container, 'Придёт, USD'), '0.08');
  await settle();
  assert.equal(submitButton(form.container).props.disabled, false);
  await form.state.submit();
  assert.deepEqual([body(calls[0]).rate, body(calls[0]).currency_amount], ['', '0.08']);
});

test('an entered fee without an expense category keeps the conversion closed', async t => {
  const form = mountForm(t, async () => ({}), {categories: categories.filter(c => c.type !== 'outcome' || c.activity !== 'operating' || c.retired)});
  await settle();
  type(control(form.container, 'Сумма, сум'), '128000000');
  model(control(form.container, 'Курс, сумов за 1 USD'), '12800');
  await settle();
  assert.equal(submitButton(form.container).props.disabled, false);
  type(control(form.container, 'Комиссия банка, сум (необязательно)'), '150000');
  await settle();
  assert.deepEqual(control(form.container, 'Статья комиссии', 'select').options, []);
  assert.equal(submitButton(form.container).props.disabled, true);
});

test('a refused conversion shows the server message in the interface language and can be sent again', async t => {
  const previous = lang.value;
  t.after(() => setLang(previous));
  let attempts = 0;
  const done = [];
  const form = mountForm(t, async () => {
    attempts++;
    throw Object.assign(new Error('Этот банковский документ уже учтён. Повторный денежный факт заблокирован.'), {status: 409});
  }, {onDone: value => done.push(value)});
  await settle();
  type(control(form.container, 'Сумма, сум'), '128000000');
  model(control(form.container, 'Курс, сумов за 1 USD'), '12800');
  await settle();
  await form.state.submit();
  await settle();
  assert.equal(text(alert(form.container)), 'Этот банковский документ уже учтён. Повторный денежный факт заблокирован.');
  assert.equal(form.state.busy, false);
  assert.equal(submitButton(form.container).props.disabled, false);
  assert.deepEqual(done, []);
  setLang('uz');
  await settle();
  assert.equal(text(alert(form.container)), 'Bu bank hujjati allaqachon hisobga olingan. Pul harakati faktini takrorlash bloklangan.');
  await form.state.submit();
  assert.equal(attempts, 2);
});

test('currency request card shows what is needed, bought and missing with grouped numbers', async t => {
  const second = conversion({id: 9, date: '2026-11-28', uzs_amount: '25701111.00', rate: '12850.5555', currency_amount: '2000.00', fee_amount: '150000.00'});
  const panel = mountFx(t, async () => ({}), {fx: fx({bought: '7000.00', missing: '3000.00', conversions: [conversion(), second]})});
  await settle();
  assert.equal(text(pill(panel.container)), 'Не хватает 3 000.00 USD');
  assert.match(pill(panel.container).props.class, /\bwarn\b/);
  assert.match(text(panel.container), /Нужно по заявке\s*10 000\.00 USD/);
  assert.match(text(panel.container), /Куплено конвертацией\s*7 000\.00 USD/);
  const [first, next] = all(panel.container, node => node.tag === 'li');
  assert.equal(text(find(first, node => node.tag === 'span')), '27.11.2026 · 64 000 000 UZS → 5 000.00 USD');
  assert.equal(text(find(first, node => node.tag === 'small')), 'курс 12 800 · Synthetic UZS bank');
  assert.equal(text(find(next, node => node.tag === 'small')), 'курс 12 850.5555 · комиссия 150 000 UZS · Synthetic UZS bank');
  assert.deepEqual(buttons(panel.container), ['Конвертация'], 'cancellation is offered only with can_cancel');
  assert.doesNotMatch(String(button(panel.container, 'Конвертация').props.class ?? ''), /secondary/);

  panel.app._instance.props.fx = fx({bought: '10000.00', missing: '0.00', conversions: [conversion({currency_amount: '10000.00', uzs_amount: '128000000.00'})]});
  await settle();
  assert.equal(text(pill(panel.container)), 'Валюта куплена');
  assert.match(pill(panel.container).props.class, /\bgood\b/);
  // Докупить можно (например, комиссию банка получателя), но кнопка уже не главная.
  assert.match(String(button(panel.container, 'Конвертация').props.class), /secondary/);

  // Автор заявки без доступа к счетам видит дату и сумму валюты, но не курс, сумы и счёт списания.
  panel.app._instance.props.fx = fx({conversions: [conversion({uzs_amount: null, rate: null, fee_amount: null, reference: ''})]});
  await settle();
  assert.equal(text(find(panel.container, node => node.tag === 'li')), '27.11.2026 · 5 000.00 USD');
});

test('«Конвертация» is offered only by can_convert; before approval the card says when currency can be bought', async t => {
  const panel = mountFx(t, async () => ({}), {fx: fx({can_convert: false, conversions: [], bought: '0.00', missing: '10000.00'})});
  await settle();
  assert.equal(button(panel.container, 'Конвертация'), undefined);
  assert.doesNotMatch(text(panel.container), /после её утверждения/);
  assert.equal(all(panel.container, node => node.tag === 'li').length, 0);
  assert.equal(text(pill(panel.container)), 'Не хватает 10 000.00 USD');
  panel.app._instance.props.fx = fx({can_convert: false, convert_after_approval: true, conversions: [], bought: '0.00', missing: '10000.00'});
  await settle();
  assert.match(text(panel.container), /Купить валюту под заявку можно после её утверждения\./);
  assert.equal(button(panel.container, 'Конвертация'), undefined);
});

test('the conversion form inside the currency request uses the request account and version, then reports success', async t => {
  const calls = [], changed = [], busy = [];
  const reply = view('fx', {fx: fx({bought: '10000.00', missing: '0.00'})});
  let finish;
  const api = (url, options) => { calls.push({url, options}); return new Promise(resolve => { finish = () => resolve(reply); }); };
  const panel = mountFx(t, api, {onChanged: value => changed.push(value), onBusy: value => busy.push(value)});
  await settle();
  assert.equal(component(panel, conversionForm), null);
  button(panel.container, 'Конвертация').props.onClick();
  await settle();
  const form = component(panel, conversionForm);
  assert.ok(form, 'the form opens inside the request card');
  assert.deepEqual({...form.props.request}, {...fxTarget, amount: '10000.00', bought: '5000.00', plan: undefined});
  assert.match(text(panel.container), /Конвертация сумов в USD/);
  assert.equal(button(panel.container, 'Конвертация'), undefined, 'the button hides while the form is open');
  button(panel.container, 'Отмена').props.onClick();
  await settle();
  assert.equal(component(panel, conversionForm), null);

  button(panel.container, 'Конвертация').props.onClick();
  await settle();
  busy.length = 0;
  type(control(panel.container, 'Сумма, сум'), '64000000');
  model(control(panel.container, 'Курс, сумов за 1 USD'), '12800');
  await settle();
  const pending = submitForm(panel.container);
  await settle();
  assert.equal(panel.state.busy, true);
  assert.equal(button(panel.container, 'Проводим…').props.disabled, true);
  assert.equal(calls[0].url, '/api/treasury/requests/42/conversions');
  assert.deepEqual([body(calls[0]).request_version, body(calls[0]).uzs_amount, body(calls[0]).currency_amount], [9, '64000000.00', '5000.00']);
  finish();
  await pending;
  await settle();
  assert.equal(component(panel, conversionForm), null, 'the form closes after the conversion');
  assert.match(text(panel.container), /Конвертация проведена: валюта пришла на счёт заявки\. Теперь заявку можно оплатить кнопкой «Факт оплаты»\./);
  assert.deepEqual(changed, [reply]);
  assert.equal(busy[0], true);
  assert.equal(busy.at(-1), false);
  assert.equal(panel.state.busy, false);
});

test('the finance director cancels a wrong conversion with a reason in the request card', async t => {
  const calls = [], changed = [];
  const reply = view('fx', {fx: fx({bought: '0.00', missing: '10000.00', conversions: []})});
  const panel = mountFx(t, async (url, options) => { calls.push({url, options}); return reply; },
    {fx: fx({can_cancel: true}), onChanged: value => changed.push(value)});
  await settle();
  assert.deepEqual(buttons(panel.container), ['Отменить', 'Конвертация']);
  button(panel.container, 'Отменить').props.onClick();
  await settle();
  assert.match(text(panel.container), /Только для ошибки ввода: сумы, валюта и комиссия этой конвертации сторнируются исходной датой\./);
  assert.deepEqual(buttons(panel.container), ['Назад', 'Отменить конвертацию'], 'one action at a time');
  button(panel.container, 'Назад').props.onClick();
  await settle();
  assert.deepEqual(buttons(panel.container), ['Отменить', 'Конвертация']);

  button(panel.container, 'Отменить').props.onClick();
  await settle();
  const reason = control(panel.container, 'Причина отмены', 'textarea');
  assert.equal(reason.props.minlength, '10');
  model(reason, 'Ошибка в курсе банка');
  await submitForm(panel.container);
  await settle();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/treasury/requests/42/conversions/8/cancel');
  assert.equal(calls[0].options.method, 'POST');
  assert.deepEqual(body(calls[0]), {version: 1, reason: 'Ошибка в курсе банка'});
  assert.deepEqual(changed, [reply]);
  assert.match(text(panel.container), /Конвертация отменена: операции сторнированы исходной датой\./);
  assert.equal(panel.state.cancelling, null);
});

test('a conflicting cancellation reloads the card; a refresh without that conversion closes the stale form', async t => {
  const changed = [];
  const conflict = 'Конвертация уже отменена или относится к другой заявке. Обновите карточку.';
  const panel = mountFx(t, async () => { throw Object.assign(new Error(conflict), {status: 409}); },
    {fx: fx({can_cancel: true, conversions: [conversion(), conversion({id: 9})]}), onChanged: value => changed.push(value)});
  await settle();
  button(panel.container, 'Отменить').props.onClick();
  await settle();
  model(control(panel.container, 'Причина отмены', 'textarea'), 'Ошибка в курсе банка');
  await panel.state.cancel();
  await settle();
  assert.equal(text(alert(panel.container)), conflict);
  assert.deepEqual(changed, [undefined], 'the card reads the server state again');
  // Отменённой конвертации больше нет: форма её отмены закрывается, хотя другие конвертации ещё можно отменить.
  panel.app._instance.props.fx = fx({can_cancel: true, conversions: [conversion({id: 9})]});
  await settle();
  assert.equal(panel.state.cancelling, null);
  assert.deepEqual(buttons(panel.container), ['Отменить', 'Конвертация']);
  assert.match(text(panel.container), /Конвертация уже отменена/, 'the server message stays visible');
  // Конвертаций не осталось: права отмены нет, а валюту снова можно купить.
  button(panel.container, 'Отменить').props.onClick();
  await settle();
  panel.app._instance.props.fx = fx({can_cancel: false, conversions: [], bought: '0.00', missing: '10000.00'});
  await settle();
  assert.equal(panel.state.cancelling, null);
  assert.ok(button(panel.container, 'Конвертация'), 'currency can be bought again');
});

test('sums left on a 2.37 block account are shown; management returns them with a bank date and a reason', async t => {
  const calls = [], changed = [];
  const legacy = {leftover: '25600000.00', can_return: true};
  const reply = view('fx', {fx: fx({legacy: null})});
  const panel = mountFx(t, async (url, options) => { calls.push({url, options}); return reply; },
    {fx: fx({legacy}), onChanged: value => changed.push(value)});
  await settle();
  assert.match(text(panel.container), /По прежней конвертации \(версия 2\.37\) на блочном счёте остались 25 600 000 сум\./);
  button(panel.container, 'Вернуть сумы на расчётный счёт').props.onClick();
  await settle();
  assert.equal(control(panel.container, 'Дата возврата по банку').props.max, tashkentToday());
  model(control(panel.container, 'Причина (не менее 10 символов)', 'textarea'), 'Банк вернул сумы с блочного счёта');
  await submitForm(panel.container);
  await settle();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/treasury/requests/42/legacy-return');
  assert.deepEqual(body(calls[0]), {request_version: 9, date: tashkentToday(), reason: 'Банк вернул сумы с блочного счёта'});
  assert.equal(changed.at(-1), reply);
  assert.match(text(panel.container), /Сумы возвращены с блочного счёта на расчётный счёт\./);
});

test('without the right to return, the 2.37 block account leftover is only shown', async t => {
  const panel = mountFx(t, async () => { throw new Error('no call expected'); }, {fx: fx({legacy: {leftover: '600.00', can_return: false}})});
  await settle();
  assert.match(text(panel.container), /остались 600 сум/);
  assert.equal(button(panel.container, 'Вернуть сумы на расчётный счёт'), undefined);
});

test('the pill follows the request status; 2.37 currency is explained; a partial purchase asks for another conversion', async t => {
  const paid = mountFx(t, async () => ({}), {request: {...fxRequest, status: 'paid'}, fx: fx({bought: '0.00', missing: '0.00', conversions: [], can_convert: false})});
  await settle();
  assert.equal(text(pill(paid.container)), 'Заявка оплачена');
  const legacy = mountFx(t, async () => ({}), {fx: fx({bought: '1992.00', missing: '8008.00', legacy_bought: '1992.00', conversions: []})});
  await settle();
  assert.match(text(legacy.container), /Из них 1 992\.00 USD куплено конвертацией версии 2\.37/);
  const changed = [];
  const panel = mountFx(t, async () => ({}), {onChanged: value => changed.push(value)});
  await settle();
  button(panel.container, 'Конвертация').props.onClick();
  await settle();
  component(panel, conversionForm).vnode.props.onDone(view('fx', {fx: fx({missing: '4000.00'})}));
  await settle();
  assert.match(text(panel.container), /Валюты пока не хватает: проведите ещё одну конвертацию/);
});

test('a card request shows the amount and the planned fee but no card balances', async t => {
  // Поля остатков прежней версии в ответе не показываются, даже если они пришли.
  const panel = mountCard(t, async () => ({}), {card: card({balance: '777000.00', available: '555000.00', balance_before: '444000.00', balance_after: '333000.00'})});
  await settle();
  const page = text(panel.container);
  assert.match(page, /Карта\s*Synthetic card/);
  assert.match(page, /Сумма\s*99500\.00 UZS/);
  assert.match(page, /Комиссия по заявке\s*995\.00 UZS \(1\.00%\)/);
  assert.doesNotMatch(page, /Остат|Доступно|777000|555000|444000|333000/);
  assert.equal(text(pill(panel.container)), 'Ожидает оплаты');
  assert.match(pill(panel.container).props.class, /\bgray\b/);
  assert.deepEqual(buttons(panel.container), ['Оплачено картой'], 'cancellation is offered only with can_cancel');
  panel.app._instance.props.card = card({can_pay: false});
  await settle();
  assert.deepEqual(buttons(panel.container), [], 'only the accountant records the card payment');
});

test('the accountant records the card payment with the planned fee and an optional slip number', async t => {
  const calls = [], changed = [];
  const reply = view('card', {status: 'paid', card: card({state: 'paid', version: 2, can_pay: false})});
  const panel = mountCard(t, async (url, options) => { calls.push({url, options}); return reply; }, {onChanged: value => changed.push(value)});
  await settle();
  button(panel.container, 'Оплачено картой').props.onClick();
  await settle();
  // Комиссия предзаполнена из заявки, сумы — без «.00».
  assert.equal(panel.state.pay.fee_amount, '995');
  assert.equal(control(panel.container, 'Комиссия, UZS (необязательно)').props.value, '995');
  const slip = control(panel.container, 'Номер чека (необязательно)');
  assert.ok(slip && !Object.hasOwn(slip.props, 'required'), 'the slip number is optional');
  assert.ok(Object.hasOwn(control(panel.container, 'Дата оплаты').props, 'required'), 'the payment date is required');
  assert.equal(panel.state.pay.date, tashkentToday());
  assert.deepEqual(control(panel.container, 'Статья комиссии', 'select').options.map(text), ['Комиссия банка (synthetic)', 'Synthetic supplies']);
  assert.equal(panel.state.pay.fee_category_id, 11);
  assert.match(text(panel.container), /Оплачено картой: 100495\.00 UZS\./);
  assert.doesNotMatch(text(panel.container), /Остат/);
  model(control(panel.container, 'Дата оплаты'), '2026-11-28');
  await submitForm(panel.container);
  await settle();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/treasury/requests/42/card-pay');
  assert.equal(calls[0].options.method, 'POST');
  assert.deepEqual(body(calls[0]), {version: 1, request_version: 9, date: '2026-11-28', reference: '', fee_amount: '995.00', fee_category_id: 11, note: ''});
  assert.deepEqual(changed, [reply]);
  assert.equal(panel.state.action, '');
  assert.match(text(panel.container), /Оплата картой проведена\./);
});

test('a cleared fee is sent as no fee and needs no fee category', async t => {
  const calls = [];
  const panel = mountCard(t, async (url, options) => { calls.push({url, options}); return {}; },
    {card: card({amount: '125000000.00', fee_amount: '1250000.00', total: '126250000.00'})});
  await settle();
  button(panel.container, 'Оплачено картой').props.onClick();
  await settle();
  const fee = control(panel.container, 'Комиссия, UZS (необязательно)');
  assert.equal(fee.props.value, '1 250 000');
  type(fee, '');
  await settle();
  assert.equal(labelled(panel.container, 'Статья комиссии'), undefined);
  assert.match(text(panel.container), /Оплачено картой: 125000000\.00 UZS\./);
  model(control(panel.container, 'Номер чека (необязательно)'), 'SLIP-0042');
  model(control(panel.container, 'Дата оплаты'), '2026-11-28');
  await submitForm(panel.container);
  await settle();
  assert.deepEqual(body(calls[0]), {version: 1, request_version: 9, date: '2026-11-28', reference: 'SLIP-0042', fee_amount: '', fee_category_id: null, note: ''});

  // Заявка без комиссии: поле пустое, статья не отправляется.
  const plain = mountCard(t, async (url, options) => { calls.push({url, options}); return {}; },
    {card: card({fee_percent: '0.00', fee_amount: '0.00', fee_category_id: null, fee_category: ''})});
  await settle();
  assert.match(text(plain.container), /Комиссия по заявке\s*0\.00 UZS \(0\.00%\)/);
  button(plain.container, 'Оплачено картой').props.onClick();
  await settle();
  assert.equal(plain.state.pay.fee_amount, '');
  assert.equal(labelled(plain.container, 'Статья комиссии'), undefined);
  await submitForm(plain.container);
  await settle();
  assert.deepEqual([body(calls[1]).fee_amount, body(calls[1]).fee_category_id], ['', null]);
});

test('a card refresh keeps what the accountant typed and closes an action the server no longer allows', async t => {
  const changed = [];
  const shortage = 'Недостаточно средств на корпоративной карте «Synthetic card» на 2026-11-28: остаток 100000.00 UZS, требуется 100970.00 UZS (сумма оплаты 99500.00 + комиссия 1470.00). Оплата не проведена: пополните карту и повторите.';
  const panel = mountCard(t, async () => { throw Object.assign(new Error(shortage), {status: 409}); }, {onChanged: value => changed.push(value)});
  await settle();
  button(panel.container, 'Оплачено картой').props.onClick();
  await settle();
  type(control(panel.container, 'Комиссия, UZS (необязательно)'), '1 470');
  model(control(panel.container, 'Номер чека (необязательно)'), 'SLIP-77');
  await settle();
  await submitForm(panel.container);
  await settle();
  assert.equal(text(alert(panel.container)), shortage);
  assert.deepEqual(changed, [undefined], 'a conflict reads the card again');
  // Перечитанная карточка не изменилась: введённое сохраняется, после пополнения карты оплату отправляют повторно.
  panel.app._instance.props.card = card();
  await settle();
  assert.equal(panel.state.action, 'pay');
  assert.deepEqual([panel.state.pay.fee_amount, panel.state.pay.reference], ['1470', 'SLIP-77']);
  // Новая версия документа: форма заполняется заново из заявки.
  panel.app._instance.props.card = card({version: 2, fee_amount: '2000.00'});
  await settle();
  assert.deepEqual([panel.state.pay.fee_amount, panel.state.pay.reference], ['2000', '']);
  // Оплату уже провёл другой сотрудник: формы оплаты нет, руководству доступна отмена.
  panel.app._instance.props.card = card({version: 3, state: 'paid', can_pay: false, can_cancel: true, actual_fee: '995.00', paid_date: '2026-11-28'});
  await settle();
  assert.equal(panel.state.action, '');
  assert.deepEqual(buttons(panel.container), ['Отменить ошибочную оплату']);
});

test('a paid card shows the recorded payment; only can_cancel offers the correction and it sends the reason', async t => {
  const calls = [], changed = [];
  const paid = card({version: 2, state: 'paid', actual_fee: '995.00', total: '100495.00', paid_date: '2026-11-28', paid_reference: 'SLIP-7', can_pay: false});
  const reply = view('card', {card: card({version: 3})});
  const panel = mountCard(t, async (url, options) => { calls.push({url, options}); return reply; }, {card: paid, onChanged: value => changed.push(value)});
  await settle();
  const page = text(panel.container);
  assert.equal(text(pill(panel.container)), 'Оплачено картой');
  assert.match(pill(panel.container).props.class, /\bgood\b/);
  assert.match(page, /Комиссия\s*995\.00 UZS · Комиссия банка \(synthetic\)/);
  assert.match(page, /Оплачено корпоративной картой\s*100495\.00 UZS · 28\.11\.2026 · чек SLIP-7/);
  assert.match(page, /Чек можно приложить ниже, в «Прочие подтверждающие документы»\./);
  assert.deepEqual(buttons(panel.container), []);

  panel.app._instance.props.card = {...paid, can_cancel: true};
  await settle();
  button(panel.container, 'Отменить ошибочную оплату').props.onClick();
  await settle();
  assert.match(text(panel.container), /Только для ошибки ввода: оплата и комиссия сторнируются исходной датой, заявка снова ждёт оплаты\./);
  model(control(panel.container, 'Причина отмены', 'textarea'), 'Оплата отмечена не по той заявке');
  await submitForm(panel.container);
  await settle();
  assert.equal(calls[0].url, '/api/treasury/requests/42/card-cancel');
  assert.deepEqual(body(calls[0]), {version: 2, reason: 'Оплата отмечена не по той заявке'});
  assert.deepEqual(changed, [reply]);
  assert.match(text(panel.container), /Ошибочная оплата картой отменена: операции сторнированы исходной датой\./);
});

test('the request card reads its treasury view and shows the card or the currency panel by kind', async t => {
  for (const [reply, shown, hidden, title] of [[view('card'), cardPanel, fxPanel, 'Оплата корпоративной картой'],
    [view('fx'), fxPanel, cardPanel, 'Конвертация под заявку']]) {
    const calls = [], loaded = [];
    const panel = mountTreasury(t, async (url, options) => { calls.push([url, options]); return reply; },
      {request: reply.kind === 'card' ? cardRequest : fxRequest, onLoaded: value => loaded.push(value)});
    await settle();
    assert.deepEqual(calls, [['/api/treasury/requests/42', undefined]], 'a plain read of the request view');
    assert.ok(component(panel, shown));
    assert.equal(component(panel, hidden), null);
    assert.equal(find(panel.container, node => node.tag === 'section').props['aria-label'], title);
    assert.deepEqual(loaded, [reply]);
  }
  const plain = mountTreasury(t, async () => view(null));
  await settle();
  assert.equal(component(plain, cardPanel), null);
  assert.equal(component(plain, fxPanel), null);
  assert.equal(text(plain.container), '');
});

test('the treasury view shows its loading state and a read error', async t => {
  let fail;
  const panel = mountTreasury(t, () => new Promise((resolve, reject) => { fail = reject; }));
  await settle();
  assert.equal(text(find(panel.container, node => node.tag && node.props.role === 'status')), 'Загружаем…');
  fail(Object.assign(new Error('Заявка не найдена.'), {status: 404}));
  await settle();
  assert.equal(text(alert(panel.container)), 'Заявка не найдена.');
  assert.equal(find(panel.container, node => node.tag && node.props.role === 'status'), undefined);
});

test('a panel reply replaces the view; a reply without data or a new request version reads it again', async t => {
  const calls = [], changed = [];
  const panel = mountTreasury(t, async url => { calls.push(url); return view('fx'); }, {onChanged: value => changed.push(value)});
  await settle();
  const bought = view('fx', {fx: fx({bought: '10000.00', missing: '0.00'})});
  component(panel, fxPanel).emit('changed', bought);
  await settle();
  assert.equal(calls.length, 1, 'the reply of the action is the new view');
  assert.equal(text(pill(panel.container)), 'Валюта куплена');
  assert.deepEqual(changed, [bought]);
  component(panel, fxPanel).emit('changed');
  await settle();
  assert.equal(calls.length, 2, 'without data the view is read again');
  assert.equal(text(pill(panel.container)), 'Не хватает 5 000.00 USD');
  component(panel, fxPanel).emit('changed', {...bought, request_id: 43});
  await settle();
  assert.equal(calls.length, 3, 'a reply for another request is not shown here');
  panel.app._instance.props.request = {...fxRequest, version: 10};
  await settle();
  assert.equal(calls.length, 4);
});

test('a late treasury reply for an older request version does not replace the newer view', async t => {
  const pending = [];
  const panel = mountTreasury(t, () => new Promise(resolve => pending.push(resolve)));
  await settle();
  panel.app._instance.props.request = {...fxRequest, version: 10};
  await settle();
  assert.equal(pending.length, 2);
  pending[1](view('fx', {version: 10, fx: fx({bought: '10000.00', missing: '0.00'})}));
  await settle();
  pending[0](view('fx'));
  await settle();
  assert.equal(text(pill(panel.container)), 'Валюта куплена');
});

test('card and conversion panels speak Uzbek without leftover Russian labels', async t => {
  const previous = lang.value;
  t.after(() => setLang(previous));
  setLang('uz');
  const latin = [{id: 21, type: 'outcome', name: 'Bank fees (synthetic)', activity: 'operating'}];
  const fxCard = mountFx(t, async () => ({}), {categories: latin, fx: fx({can_cancel: true, convert_after_approval: true,
    conversions: [conversion(), conversion({id: 9, rate: '12850.5555', fee_amount: '150000.00'})]})});
  await settle();
  button(fxCard.container, 'Konvertatsiya').props.onClick();
  await settle();
  type(control(fxCard.container, 'Summa, soʻm'), '64000000');
  model(control(fxCard.container, 'Kurs, 1 USD uchun soʻm'), '12800');
  type(control(fxCard.container, 'Bank komissiyasi, soʻm (ixtiyoriy)'), '150000');
  await settle();
  assert.match(text(fxCard.container), /«Synthetic UZS bank» hisobidan 64 000 000 soʻm va 150 000 soʻm komissiya yechiladi → «Synthetic USD bank» hisobiga 5 000\.00 USD tushadi\./);
  const cardView = mountCard(t, async () => ({}), {card: card({fee_category: 'Bank fees (synthetic)', fee_categories: [{id: 21, name: 'Bank fees (synthetic)'}]})});
  const paidView = mountCard(t, async () => ({}), {card: card({state: 'paid', fee_category: 'Bank fees (synthetic)', actual_fee: '995.00',
    paid_date: '2026-11-28', paid_reference: 'SLIP-7', can_pay: false, can_cancel: true})});
  await settle();
  button(cardView.container, 'Karta bilan toʻlangan').props.onClick();
  await settle();
  for (const panel of [fxCard, cardView, paidView]) {
    const attributes = all(panel.container, node => node.tag && (node.props.placeholder || node.props['aria-label']))
      .flatMap(node => [node.props.placeholder, node.props['aria-label']].filter(Boolean));
    const shown = [text(panel.container), ...attributes].join('\n');
    assert.doesNotMatch(shown, /[А-Яа-яЁё]/, shown);
  }
});

// ---------------------------------------------------------------- 2.39.0: перевод сумовой заявки в валюту на проверке
const uzsRequest = {id: 43, version: 4, status: 'pending', channel: 'bank', currency: 'UZS', number: 'CF-00043', actions: ['check', 'currency_plan']};
const uzs = extra => ({request_id: 43, number: 'CF-00043', amount: '128000000.00', account: 'Synthetic UZS bank',
  accounts: [{id: 5, name: 'Synthetic USD bank', currency: 'USD'}, {id: 7, name: 'Synthetic EUR bank', currency: 'EUR'}], can_plan: true, ...extra});
const plan = extra => ({uzs_amount: '128000000.00', rate: '12800.00', from_account_id: 1, from_account: 'Synthetic UZS bank',
  currency_amount: '10000.00', by: 'Synthetic checker', at: '2026-11-29', current: true, can_revert: false, ...extra});
function mountPlan(t, api, extra = {}) {const view = mount(planPanel, {api, request: uzsRequest, uzs: uzs(), ...extra}); t.after(view.unmount); return view;}

test('treasury kind shows the currency step only to a checker allowed to convert a sum request', async () => {
  const {treasuryKind} = await import('../src/requests/treasury.js');
  assert.equal(treasuryKind(uzsRequest), 'uzs');
  assert.equal(treasuryKind({...uzsRequest, actions: ['check']}), null);
  assert.equal(treasuryKind({...uzsRequest, currency: 'USD'}), 'fx');
});

test('checker converts a sum request: bank rate, currency account, one request with the version', async t => {
  const calls = [], changed = [];
  const panel = mountPlan(t, async (url, options) => { calls.push({url, options}); return view('fx'); }, {onChanged: value => changed.push(value)});
  await settle();
  assert.match(text(panel.container), /Валюта оплаты/);
  assert.equal(all(panel.container, node => node.tag === 'form').length, 0);
  button(panel.container, 'Конвертировать').props.onClick();
  await settle();
  assert.equal(control(panel.container, 'Сумма заявки, сум').props.value, '128 000 000');
  assert.deepEqual(control(panel.container, 'Валютный счёт', 'select').options.map(text), ['Synthetic USD bank · USD', 'Synthetic EUR bank · EUR']);
  assert.equal(submitButton(panel.container).props.disabled, true, 'the bank rate is required');
  model(control(panel.container, 'Курс банка, сумов за 1 USD'), ' 12 800 ');
  await settle();
  assert.equal(control(panel.container, 'Сумма заявки, USD').props.value, '10 000.00');
  assert.match(text(panel.container), /Заявка станет валютной: 128 000 000 сум ÷ 12 800 = 10 000\.00 USD на счёт «Synthetic USD bank»\. Дальше её согласуют в USD\./);
  const first = submitForm(panel.container), second = panel.state.submit();
  await Promise.all([first, second]);
  await settle();
  assert.equal(calls.length, 1, 'a double click converts once');
  assert.equal(calls[0].url, '/api/treasury/requests/43/currency-plan');
  assert.deepEqual(body(calls[0]), {version: 4, to_account_id: 5, rate: '12 800'});
  assert.equal(changed.length, 1);
});

test('currency step refuses an ambiguous or too low rate and explains a missing currency account', async t => {
  const panel = mountPlan(t, async () => { throw new Error('no request expected'); });
  await settle();
  button(panel.container, 'Конвертировать').props.onClick();
  await settle();
  const rate = control(panel.container, 'Курс банка, сумов за 1 USD');
  model(rate, '12,800');
  await settle();
  assert.match(text(panel.container), /Курс с запятой перед тремя цифрами неоднозначен/);
  assert.equal(submitButton(panel.container).props.disabled, true);
  model(control(panel.container, 'Курс банка, сумов за 1 USD'), '12.800');
  await settle();
  assert.match(text(panel.container), /меньше 100 сумов он не бывает/);
  assert.equal(submitButton(panel.container).props.disabled, true);
  const empty = mountPlan(t, async () => ({}), {uzs: uzs({accounts: []})});
  await settle();
  assert.match(text(empty.container), /Нет валютного банковского счёта/);
  assert.ok(!button(empty.container, 'Конвертировать'));
});

test('a converted request shows sums, rate and source; the checker can return it to sums', async t => {
  const calls = [], changed = [];
  const panel = mountFx(t, async (url, options) => { calls.push({url, options}); return view('uzs', {uzs: uzs()}); }, {
    request: {...fxRequest, status: 'pending', version: 5}, onChanged: value => changed.push(value),
    fx: fx({amount: '10000.00', bought: '0.00', missing: '10000.00', conversions: [], can_convert: false, convert_after_approval: true, plan: plan({can_revert: true})})});
  await settle();
  assert.match(text(panel.container), /Переведена в валюту на проверке: 128 000 000 сум по курсу 12 800 · со счёта «Synthetic UZS bank» · Synthetic checker, 29\.11\.2026/);
  button(panel.container, 'Вернуть в сумы').props.onClick();
  await settle();
  assert.match(text(panel.container), /Заявка снова станет сумовой: 128 000 000 сум со счёта «Synthetic UZS bank»\./);
  const confirm = all(panel.container, node => node.tag === 'button' && text(node).trim() === 'Вернуть в сумы').at(-1);
  await confirm.props.onClick();
  await settle();
  assert.equal(calls[0].url, '/api/treasury/requests/42/currency-plan/cancel');
  assert.deepEqual(body(calls[0]), {version: 5});
  assert.equal(changed.length, 1);
  const reader = mountFx(t, async () => ({}), {fx: fx({plan: plan()})});
  await settle();
  assert.ok(!button(reader.container, 'Вернуть в сумы'));
});

test('first purchase after approval is filled from the check: sums, rate and the source account', async t => {
  const form = mountForm(t, async () => view('fx'), {request: {...fxTarget, amount: '10000.00', bought: '0.00', plan: plan()}});
  await settle();
  assert.equal(form.state.form.uzs_amount, '128000000.00');
  assert.equal(form.state.form.rate, '12800');
  assert.equal(form.state.form.from_account_id, 1);
  assert.equal(form.state.form.currency_amount, '10000.00');
  assert.match(text(form.container), /Сумы и курс подставлены из проверки заявки\. Сверьте их с банком\./);
  const later = mountForm(t, async () => view('fx'), {request: {...fxTarget, amount: '10000.00', bought: '4000.00', plan: plan()}});
  await settle();
  assert.equal(later.state.form.uzs_amount, '');
  assert.doesNotMatch(text(later.container), /подставлены из проверки/);
});
