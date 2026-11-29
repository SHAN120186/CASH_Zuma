// Корпоративная карта и валютная заявка: оплата картой с комиссией и конвертация сумов в валюту.
// Денежные расчёты — в сотых долях BigInt, без float, с округлением половины вверх один раз;
// сервер повторяет их и решает окончательно (app/treasury.py).
import {N_} from '../i18n/index.js';
import {ungroupAmount, groupAmount} from '../amountInput.js';

// Значение в сотых долях (scale=2) или в десятитысячных (scale=4, курс).
export function scaled(value, scale = 2) {
  const raw = ungroupAmount(value);
  const pattern = scale === 4 ? /^\d{1,15}(?:\.\d{1,4})?$/ : /^\d{1,15}(?:\.\d{1,2})?$/;
  if (!pattern.test(raw)) return null;
  const [whole, fraction = ''] = raw.split('.');
  return BigInt(whole) * 10n ** BigInt(scale) + BigInt(fraction.padEnd(scale, '0') || '0');
}
export const units = value => scaled(value, 2);
export const decimal = value => {
  const sign = value < 0n ? '-' : '', abs = value < 0n ? -value : value;
  return `${sign}${abs / 100n}.${String(abs % 100n).padStart(2, '0')}`;
};
const roundDiv = (value, divisor) => (value + divisor / 2n) / divisor;

// Комиссия от суммы: процент с двумя знаками (1,25% = 125 сотых процента).
export function feeOf(base, percent) {
  return roundDiv(base * percent, 10000n);
}

export function cardAmounts(amount, feePercent) {
  const value = units(amount), percent = units(feePercent === '' || feePercent == null ? '0' : feePercent);
  if (value == null || value <= 0n) return {error: N_('Укажите положительную сумму оплаты с точностью до двух знаков.')};
  if (percent == null || percent >= 10000n) return {error: N_('Комиссия должна быть от 0 до 99,99%.')};
  const fee = feeOf(value, percent);
  return {amount: decimal(value), fee_amount: decimal(fee), total: decimal(value + fee)};
}

// Конвертация: сколько валюты (центы) придёт за сумы (тийины) по курсу «сумов за единицу», округление половины вверх.
// «12,800»: запятая как разделитель тысяч. Прочитать его как 12,8 — значит купить в тысячу раз больше валюты (как на сервере).
export const ambiguousRate = rate => /^\d{1,3}(?:,\d{3})+$/.test(String(rate ?? '').replace(/[\s\u00a0\u202f]/g, ''));

export function conversionPreview(uzsAmount, rate) {
  if (ambiguousRate(rate)) return {error: N_('Курс с запятой перед тремя цифрами неоднозначен. Напишите его как 12 800 или 12800,50.')};
  const uzs = units(uzsAmount), price = scaled(rate, 4);
  if (uzs == null || uzs <= 0n) return {error: N_('Укажите сумму в сумах.')};
  if (price == null || price <= 0n) return {error: N_('Укажите курс: сумов за единицу валюты, до четырёх знаков после запятой.')};
  const currency = roundDiv(uzs * 10000n, price);
  if (currency <= 0n) return {error: N_('По этому курсу валюты получается ноль. Проверьте курс.')};
  return {currency: decimal(currency)};
}

export const isCardAccount = account => account?.kind === 'card';
export const isFxRequest = request => !!request && (request.channel || request.account_kind) === 'bank' && request.currency && request.currency !== 'UZS';
// 'uzs' — сумовая заявка на проверке, которую этот бухгалтер может перевести в валюту (2.39.0, действие currency_plan).
export const treasuryKind = request => (request?.channel || request?.account_kind) === 'card' ? 'card' : isFxRequest(request) ? 'fx'
  : (request?.actions || []).includes('currency_plan') ? 'uzs' : null;
// Сумов за доллар или евро не бывает меньше 100 (как проверяет сервер): «12.800» вместо 12 800 — ошибка ввода.
export const rateTooLow = rate => { const price = scaled(rate, 4); return price != null && price > 0n && price < 1000000n; };

export function cardAccounts(accounts, companyId) {
  return (accounts || []).filter(account => account.kind === 'card' && !account.archived
    && (account.company_id == null || Number(account.company_id) === Number(companyId)));
}

// Сумма для сервера: «10 500,50» → «10500.50». Нераспознанное значение уходит как есть: сервер ответит понятной ошибкой.
export const plainAmount = value => {const n = units(value); return n == null ? value : decimal(n);};
// Сумма для показа с пробелами между разрядами: сумы без «.00», валюта с копейками.
export const shown = (value, currency) => {
  const plain = String(plainAmount(value ?? '') ?? '');
  return groupAmount(currency === 'UZS' ? plain.replace(/\.00$/, '') : plain);
};
export const positive = value => {const n = units(value); return n != null && n > 0n;};
export const negative = value => {const raw = String(value ?? '').trim(); return raw.startsWith('-') && units(raw.slice(1)) > 0n;};
// Дата документа: 2026-11-28 → 28.11.2026.
export const dateRu = value => /^\d{4}-\d{2}-\d{2}/.test(String(value || '')) ? String(value).slice(0, 10).split('-').reverse().join('.') : (value || '');
