// Подписи, числа и даты разделов «Склад» и «Закупки». Количество и цены не переводятся в дробные
// числа: сервер присылает их строками, а суммы считаются целыми.
import {N_, formatDate} from '../i18n/index.js';
import {toCents} from '../overview/format.js';

export const UNITS = [N_('уп'), N_('шт'), N_('тыс. шт'), N_('фл'), N_('амп'), N_('кор'), N_('кг'), N_('г'), N_('т'), N_('л'), N_('мл'), N_('м'), N_('м²')];
export const TRACKING = {expiry: N_('Серии и сроки годности'), lot: N_('Партии без срока годности'), none: N_('Только количество')};
export const KINDS = {receipt: N_('Приход товара'), issue: N_('Расход товара'), count: N_('Пересчёт товара'), reversal: N_('Отмена документа')};
// Те же значения и тот же порядок, что Cause в app/stock_api.py.
export const CAUSES = {
  shipment: N_('Отгрузка покупателю'), production: N_('Передача в производство'), return: N_('Возврат поставщику'),
  expired: N_('Истёк срок годности'), damage: N_('Порча или бой'), shortage: N_('Недостача'), other: N_('Другая причина'),
};
export const LOT_STATUS = {released: N_('Разрешена'), quarantine: N_('Карантин'), blocked: N_('Заблокирована')};
export const ORDER_STATUS = {
  draft: N_('Черновик'), confirmed: N_('Ждём товар'), received: N_('Получен'), closed: N_('Закрыт с недопоставкой'), cancelled: N_('Отменён'),
};
export const PAYMENT_STATE = {none: N_('Не запрошена'), asked: N_('Запрошена'), part: N_('Оплачена частично'), paid: N_('Оплачен')};
export const PILL = {draft: 'gray', confirmed: 'plan', received: 'good', closed: 'warn', cancelled: 'gray', none: 'gray', asked: 'plan', part: 'warn', paid: 'good'};

export const MIN_REASON = 10;

// «1500.5» → «1 500,5».
export function qtyText(value) {
  const [, sign, whole, part] = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(value ?? '')) || [];
  if (!whole) return '—';
  return (sign ? '−' : '') + whole.replace(/\B(?=(\d{3})+(?!\d))/g, '\u00a0') + (part ? ',' + part : '');
}

// Введённое количество → целые тысячные доли или null, как quantity() в app/stock_core.py.
export function thousandths(value) {
  const [, whole, part = ''] = /^(\d{1,9})(?:[.,](\d{1,3}))?$/.exec(String(value ?? '').replace(/[\s\u00a0\u202f]/g, '')) || [];
  return whole ? Number(whole) * 1000 + Number(part.padEnd(3, '0')) : null;
}
export const fromThousandths = n => (n < 0 ? '-' : '') + String(Math.floor(Math.abs(n) / 1000))
  + (n % 1000 ? '.' + String(Math.abs(n) % 1000).padStart(3, '0').replace(/0+$/, '') : '');

// Сумма строки заказа в сотых долях валюты, как line_total() на сервере; null — пока не заполнено.
export function lineCents(quantity, price) {
  const n = thousandths(quantity), cents = toCents(String(price ?? '').replace(/[\s\u00a0\u202f]/g, ''));
  return n === null || cents === null ? null : Number((BigInt(n) * BigInt(cents) + 500n) / 1000n);
}

export const dateText = iso => iso ? iso.slice(0, 10).split('-').reverse().join('.') : '—';
export const timeText = iso => formatDate(iso, {day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Tashkent'});

// Последний день отпуска по сроку, введённому как на упаковке; null — срок не распознан.
// То же правило проверяет сервер: parse_expiry() и usable_until() в app/stock_core.py.
export function lastDay(text) {
  const value = String(text ?? '').trim();
  const match = /^(?:(\d{1,2})[\s.,/-]+)?(\d{1,2})[\s.,/-]+(\d{4}|\d{2})$/.exec(value) || /^(\d{2})?(\d{2})(\d{4})$/.exec(value);
  if (!match) return null;
  const day = match[1] === undefined ? 0 : Number(match[1]), month = Number(match[2]), year = Number(match[3]) + (match[3].length === 2 ? 2000 : 0);
  const known = new Date(Date.UTC(year, month - 1, day || 1));
  if (month < 1 || month > 12 || match[1] !== undefined && (day < 1 || known.getUTCMonth() !== month - 1)) return null;
  // «05.2027» — отпуск до 1 мая, то есть по последний день апреля.
  return new Date(Date.UTC(year, month - 1, day)).toISOString().slice(0, 10);
}

export const newToken = () => globalThis.crypto.randomUUID();
