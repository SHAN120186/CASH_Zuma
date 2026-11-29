import {test} from 'node:test';
import assert from 'node:assert/strict';
import {scaled, units, decimal, feeOf, cardAmounts, conversionPreview, plainAmount, positive, negative, shown, dateRu,
        isCardAccount, isFxRequest, treasuryKind, cardAccounts} from '../src/requests/treasury.js';
import {CHANNELS, requiredDocs} from '../src/requests/workflow.js';
import {manualAccounts, accountKindLabel} from '../src/requests/cashFunding.js';
import {cardPlanBody, requestBody} from '../src/requests/saveFlow.js';
import {setLang, lang, tx} from '../src/i18n/index.js';

test('amounts are exact minor units: grouping spaces and a comma are accepted, extra decimals are not', () => {
  assert.equal(units('10 500,50'), 1050050n);
  assert.equal(units('128 000 000'), 12800000000n);
  assert.equal(units('0.5'), 50n);
  assert.equal(units('999999999999999.99'), 99999999999999999n);
  for (const value of ['', ' ', '-1', '1.001', '1.', '.5', '1e3', 'abc', '1234567890123456', null, undefined]) assert.equal(units(value), null, String(value));
  // Курс — до четырёх знаков после запятой.
  assert.equal(scaled('12 850,5555', 4), 128505555n);
  assert.equal(scaled('12800', 4), 128000000n);
  assert.equal(scaled('12850.55555', 4), null);
  assert.equal(scaled('12850.5555'), null, 'a sum keeps two decimals');
  assert.equal(decimal(1050050n), '10500.50');
  assert.equal(decimal(5n), '0.05');
  assert.equal(decimal(0n), '0.00');
  assert.equal(decimal(-150n), '-1.50');
});

test('amounts go to the server ungrouped; only a positive or negative amount counts as one', () => {
  assert.equal(plainAmount('10 500,5'), '10500.50');
  assert.equal(plainAmount('128 000 000'), '128000000.00');
  // Нераспознанное значение уходит как есть: сервер ответит понятной ошибкой.
  assert.equal(plainAmount('abc'), 'abc');
  assert.equal(plainAmount(''), '');
  assert.equal(positive('0.01'), true);
  assert.equal(positive('1 000'), true);
  for (const value of ['0.00', '0', '', '-5', 'abc', null]) assert.equal(positive(value), false, String(value));
  assert.equal(negative('-5'), true);
  assert.equal(negative(' -1,5 '), true);
  for (const value of ['-0', '5', '', null]) assert.equal(negative(value), false, String(value));
});

test('card fee is added once, rounding half up in minor units', () => {
  assert.equal(feeOf(100000000n, 100n), 1000000n);
  assert.equal(feeOf(9950000n, 125n), 124375n);
  assert.equal(feeOf(50n, 100n), 1n, '0,005 rounds up to 0,01');
  assert.equal(feeOf(49n, 100n), 0n);
  assert.deepEqual(cardAmounts('1000000', '1'), {amount: '1000000.00', fee_amount: '10000.00', total: '1010000.00'});
  assert.deepEqual(cardAmounts('99 500', '1'), {amount: '99500.00', fee_amount: '995.00', total: '100495.00'});
  assert.equal(cardAmounts('0.50', '1').fee_amount, '0.01');
  assert.equal(cardAmounts('0.49', '1').fee_amount, '0.00');
  assert.equal(cardAmounts('1000', '').fee_amount, '0.00');
  assert.equal(cardAmounts('1000', null).total, '1000.00');
  assert.equal(cardAmounts('1000', '100').error, 'Комиссия должна быть от 0 до 99,99%.');
  for (const amount of ['-5', '0', 'abc']) assert.equal(cardAmounts(amount, '1').error, 'Укажите положительную сумму оплаты с точностью до двух знаков.');
});

test('conversion preview counts the currency by a four-digit rate and rounds half up once, as the server does', () => {
  // Ожидаемые значения посчитаны app/treasury.currency_for (Decimal, ROUND_HALF_UP).
  const cases = [
    ['128 000 000', '12 800', '10000.00'],
    ['64 000 000', '12800.0000', '5000.00'],
    ['128 505 555', '12 850,5555', '10000.00'],
    ['100 000 000', '12 850,5555', '7781.76'],
    ['1 000 000', '12 799.9999', '78.13'],
    ['1000', '12850.5555', '0.08'],
    ['0.05', '2', '0.03'],
    ['0.03', '2', '0.02'],
    ['999 999 999 999 999.99', '0.0001', '9999999999999999900.00'],
  ];
  for (const [uzs, rate, currency] of cases) assert.deepEqual(conversionPreview(uzs, rate), {currency}, `${uzs} / ${rate}`);
  // Ровно половина цента округляется вверх, а не к чётному: 0,05 сум по курсу 2 = 2,5 цента → 3.
  assert.notEqual(conversionPreview('0.05', '2').currency, '0.02');
});

test('conversion preview explains an empty amount, a wrong rate and a zero result', () => {
  for (const uzs of ['', '0', '-100', '1.001', 'abc']) assert.equal(conversionPreview(uzs, '12800').error, 'Укажите сумму в сумах.', uzs);
  for (const rate of ['', '0', '0.00001', '12850.55555', '-12800', '12,800.50', 'abc']) {
    assert.equal(conversionPreview('1000', rate).error, 'Укажите курс: сумов за единицу валюты, до четырёх знаков после запятой.', rate);
  }
  assert.equal(conversionPreview('0.01', '12800').error, 'По этому курсу валюты получается ноль. Проверьте курс.');
});

test('amounts are shown with grouped thousands: sums without .00, currency with cents', () => {
  assert.equal(shown('64000000.00', 'UZS'), '64 000 000');
  assert.equal(shown('64000000', 'UZS'), '64 000 000');
  assert.equal(shown('64000000.50', 'UZS'), '64 000 000.50');
  assert.equal(shown('5000', 'USD'), '5 000.00');
  assert.equal(shown('5000.00', 'USD'), '5 000.00');
  assert.equal(shown('0.00', 'EUR'), '0.00');
  // Курс конвертации показывается в сумах: без «.00», а четыре знака сохраняются точно.
  assert.equal(shown('12800.00', 'UZS'), '12 800');
  assert.equal(shown('12850.5555', 'UZS'), '12 850.5555');
  assert.equal(shown('', 'UZS'), '');
  assert.equal(shown(null, 'USD'), '');
});

test('bank document dates are shown as day.month.year', () => {
  assert.equal(dateRu('2026-11-28'), '28.11.2026');
  assert.equal(dateRu('2026-11-28T09:15:00+05:00'), '28.11.2026');
  assert.equal(dateRu('28.11.2026'), '28.11.2026');
  assert.equal(dateRu(''), '');
  assert.equal(dateRu(null), '');
});

test('card channel needs only the indent; the card panel is for cards and the conversion panel for USD/EUR bank requests', () => {
  assert.equal(CHANNELS.card, 'Корпоративная карта');
  assert.deepEqual(requiredDocs('card'), ['internal']);
  assert.deepEqual(requiredDocs('bank'), ['internal', 'contract']);
  const accounts = [{id: 1, kind: 'bank'}, {id: 2, kind: 'card', company_id: 5}, {id: 3, kind: 'block'}, {id: 4, kind: 'transit'},
    {id: 5, kind: 'card', company_id: 6}, {id: 6, kind: 'card', company_id: 5, archived: true}, {id: 7, kind: 'card'}];
  assert.deepEqual(manualAccounts(accounts).map(a => a.id), [1, 2, 5, 6, 7]);
  assert.deepEqual(cardAccounts(accounts, 5).map(a => a.id), [2, 7]);
  assert.equal(isCardAccount({kind: 'card'}), true);
  assert.equal(isCardAccount({kind: 'bank'}), false);
  assert.equal(isCardAccount(null), false);
  assert.equal(isFxRequest({channel: 'bank', currency: 'USD'}), true);
  assert.equal(isFxRequest({account_kind: 'bank', currency: 'EUR'}), true);
  for (const request of [{channel: 'bank', currency: 'UZS'}, {channel: 'cash', currency: 'USD'}, {channel: 'card', currency: 'USD'}, {channel: 'bank'}, null]) {
    assert.ok(!isFxRequest(request), JSON.stringify(request));
  }
  assert.equal(treasuryKind({channel: 'card', currency: 'UZS'}), 'card');
  assert.equal(treasuryKind({account_kind: 'card', currency: 'USD'}), 'card');
  assert.equal(treasuryKind({channel: 'bank', currency: 'USD'}), 'fx');
  assert.equal(treasuryKind({channel: 'bank', currency: 'EUR'}), 'fx');
  assert.equal(treasuryKind({channel: 'bank', currency: 'UZS'}), null);
  assert.equal(treasuryKind({channel: 'cash', currency: 'USD'}), null);
  assert.equal(treasuryKind(null), null);
});

test('card plan is sent only when the form has it and normalizes the optional percent', () => {
  assert.deepEqual(cardPlanBody({fee_percent: '1,5', fee_category_id: '7'}), {fee_percent: '1.5', fee_category_id: 7});
  assert.deepEqual(cardPlanBody({fee_percent: '', fee_category_id: null}), {fee_percent: '0', fee_category_id: null});
  assert.deepEqual(cardPlanBody({fee_percent: ' 2 ', fee_category_id: ''}), {fee_percent: '2', fee_category_id: null});
  assert.equal(cardPlanBody(null), null);
  const base = {account_id: 2, channel: 'card', currency: 'UZS', category_id: 3, amount: '10', counterparty: 'Synthetic shop', purpose: 'Покупка картой',
    priority: 'normal', date: '2026-11-30'};
  assert.equal(Object.hasOwn(requestBody(base, 1), 'card'), false);
  assert.deepEqual(requestBody({...base, card: {fee_percent: '2', fee_category_id: 4}}, 1).card, {fee_percent: '2', fee_category_id: 4});
});

test('card and conversion labels and server messages are translated in Uzbek', () => {
  const previous = lang.value;
  try {
    setLang('uz');
    assert.equal(tx('Корпоративная карта'), 'Korporativ karta');
    assert.equal(accountKindLabel('block'), 'Konvertatsiya uchun blok hisob');
    assert.equal(tx('Конвертация'), 'Konvertatsiya');
    assert.equal(tx('Не хватает {value} {currency}', {value: '5 000.00', currency: 'USD'}), '5 000.00 USD yetishmaydi');
    assert.equal(tx('Оплачено картой: {total} {currency}.', {total: '100 495', currency: 'UZS'}), 'Karta bilan toʻlangan: 100 495 UZS.');
    for (const message of ['Укажите сумму в сумах.', 'По этому курсу валюты получается ноль. Проверьте курс.',
      'Валюту покупают под утверждённую заявку, прошедшую все этапы согласования.',
      'Конвертация уже отменена или относится к другой заявке. Обновите карточку.']) {
      assert.doesNotMatch(tx(message), /[А-Яа-яЁё]/, message);
    }
    assert.match(tx('Недостаточно средств на корпоративной карте «Synthetic card» на 2026-11-28: остаток 100000.00 UZS, требуется 100495.00 UZS (сумма оплаты 99500.00 + комиссия 995.00). Оплата не проведена: пополните карту и повторите.'),
      /^«Synthetic card» korporativ kartasida 2026-11-28 sanaga/);
  } finally { setLang(previous); }
});
