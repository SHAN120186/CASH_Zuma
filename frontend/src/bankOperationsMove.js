// 2.41.0: «Перенести операции на другой банк». Сервер повторяет все проверки (app/bank_account_move.py);
// здесь тело запроса, условие кнопки и тексты блокеров и предупреждений. Каждый блокер приходит с кодом и
// параметрами: интерфейс берёт свой шаблон по коду (он переводится), а текст сервера — запасной вариант.
import {N_} from './i18n/index.js';
import {ungroupAmount} from './amountInput.js';
import {toCents, formatCents} from './overview/format.js';

export const TEMPLATES = {
  self_transfer: N_('Перевод между старым и новым банком (операция № {id} от {date}) стал бы переводом на тот же счёт. Удалите его (администратор) до переноса.'),
  reference_collision: N_('На новом банке уже есть операция с документом «{reference}» (операция № {id}). Похоже на повторную загрузку: проверьте выписки нового банка.'),
  draft_after_cutoff: N_('Черновик выписки № {id} за {start} — {end} заходит на дату переноса. Подтвердите или удалите черновик.'),
  straddle: N_('Выписка № {id} за {start} — {end} пересекает дату переноса {cutoff}. Её удаляет администратор; затем загрузите файлы до и после этой даты отдельно.'),
  deleted_straddle: N_('Удалённая выписка № {id} пересекает дату переноса и остаётся на старом банке.'),
  same_file: N_('Файл выписки № {id} уже загружен на новый банк (выписка № {other}).'),
  cross_link: N_('Строка {line} выписки № {batch} связана с операцией № {ledger} по другую сторону даты переноса. Сначала исправьте эту связь.'),
  document_split: N_('{document} № {id} связан с операциями по обе стороны даты переноса. Сначала завершите или отмените его.'),
  legacy_unfinished: N_('Прежняя конвертация № {id} не завершена. Завершите или отмените её до переноса.'),
  old_pending_debits: N_('В выписке старого банка № {batch} за {start} — {end} не учтено списание {amount} {currency} от {date}. Закройте его до переноса: «Закрыть оплаченные по выпискам», сопоставление или распределение.'),
  old_pending_request: N_('В выписке старого банка № {batch} за {start} — {end} не учтено списание {amount} {currency} от {date} по заявке {number}, которая уже на другом банке. Перенос операций его не закроет: финансовый директор возвращает заявку на старый банк и сопоставляет её там.'),
  old_pending_other_bank: N_('В выписке старого банка № {batch} за {start} — {end} не учтено списание {amount} {currency} от {date}, похожее на оплату заявки другого банка компании. Перенос операций его не закроет: финансовый директор возвращает заявку на старый банк и сопоставляет её там.'),
  pending_credits: N_('В выписках старого банка до {cutoff} не учтены поступления: {count} на {amount} {currency}. После их проведения повторите перенос.'),
  pending_credits_keep: N_('В выписках старого банка до {cutoff} не учтены поступления: {count} на {amount} {currency}. Без переноса остатка их деньги остаются на старом банке.'),
  negative_carry: N_('Остаток старого банка на конец {date} отрицательный: {amount} {currency}. Перенос невозможен.'),
  target_opening_date: N_('Учёт нового банка начат {opening}, а остаток переносится на {date}. Перенесите дату начала учёта «{target}» в «Банк и касса» (директор или финансовый директор).'),
  target_opening_keep: N_('Учёт нового банка начат {opening}, а операции переносятся с {date}. Перенесите дату начала учёта «{target}» в «Банк и касса» (директор или финансовый директор).'),
  // 2.41.2: без переноса остатка остаток старого банка остаётся на нём.
  balance_stays: N_('Остаток старого банка на конец {date} — {amount} {currency} — остаётся на «{account}»: перенос остатка не проводится, с даты переноса старый банк показывает этот же остаток.'),
  hidden_requests: N_('На старом банке есть утверждённые заявки, которые вам не видны: {count}. Перенос проводит сотрудник, который видит все заявки.'),
  open_requests: N_('На старом банке остались черновики, заявки на согласовании или на доработке: {count}. Их счёт не меняется.'),
  expected_receipts: N_('На старом банке ожидаются поступления: {count}. Их счёт не меняется.'),
  unfunded_fundings: N_('Получение наличных через старый банк ещё не проведено: {count}. Его счёт не меняется.'),
  fx_plans: N_('Заявки, переведённые в валюту со счёта старого банка: {count}. Их сумовой счёт не меняется.'),
  target_rows: N_('На новом банке уже есть операции с {date}: {count}. Проверьте, что они не повторяют операции старого банка.'),
  target_batches: N_('На новом банке уже есть подтверждённые выписки с {date}: {count}.'),
  negative_days: N_('Остаток «{account}» уже отрицательный на {date}: {amount} {currency}.'),
  carry_conflict: N_('Выписка старого банка № {id} заканчивается {date} — в день переноса остатка. Если продолжить, она перестанет сходиться с учётом (карточка скрыта, оплат с неё нет). Отметьте согласие или загрузите выписки так, чтобы первая выписка нового периода начиналась позже {cutoff}.'),
  request: N_('Заявка {number} не переносится: {reasons}'),
  series: N_('Проверка остатков по дням не сошлась на {date}. Перенос не проведён.'),
  running_balance: N_('После переноса остаток «{account}» на {date} станет отрицательным: {amount} {currency}.'),
  binding: N_('Выписки счёта {number} не могут быть на «{account}»: {detail}'),
  reconciliation: N_('После переноса выписка № {id} за {start} — {end} перестанет сходиться с учётом.'),
  statement_ambiguous: N_('Выписки нового банка показывают разные остатки на {date}: {values}.'),
  bank_check: N_('Остаток по учёту нового банка на конец {date} с учётом непроведённых строк выписок — {expected} {currency}, а по банку — {bank} {currency}. Разница {difference} {currency}.'),
  statement_check: N_('Остаток по выписке нового банка на конец {date} — {statement} {currency}, а введено {bank} {currency}.'),
  // 2.41.3: начальный остаток нового банка по выписке и связь перенесённых операций со строками выписок.
  opening_no_statement: N_('Начальный остаток «{account}» не к чему привести: на новом банке нет подтверждённой выписки, начинающейся {cutoff} или позже.'),
  opening_rows: N_('Начальный остаток «{account}» не меняется: на новом банке есть операции до {cutoff}: {count}.'),
  opening_statements: N_('Начальный остаток «{account}» не меняется: на новом банке есть подтверждённые выписки до {cutoff}: {count}, они перестали бы сходиться с учётом.'),
  opening_late: N_('Начальный остаток «{account}» не меняется: учёт нового банка начат {opening}, позже даты переноса {cutoff}.'),
  opening_ambiguous: N_('Выписки нового банка за {date} начинаются с разных остатков: начальный остаток «{account}» не к чему привести.'),
  link_month: N_('Операция № {id} от {date} повторяет строку {line} выписки № {batch} от {bank_date}, но дата банка в другом месяце: дату операции нужно исправить отдельно (администратор), затем проверьте перенос заново.'),
  // 2.42.0: связи, которые человек сверил сам (причина отказа приходит текстом сервера в {detail}).
  confirmed_link: N_('Подтверждённая связь {number}: {detail}'),
  confirmed_link_flag: N_('Подтверждённые связи проводятся только вместе с отметкой «Связать с выпиской нового банка».'),
  dry_run_database: N_('Пробный перенос остановлен базой данных: повтор номера документа или связи. Перенос невозможен, пока повтор не разобран.'),
};

const RULES = {
  keeps_october: N_('Дата — сам день переноса: выписки старого банка до этой даты продолжают сходиться с учётом.'),
  batch_starts_on_cutoff: N_('Дата — накануне дня переноса: первая переносимая выписка начинается с даты переноса, и её начальный остаток должен включать перенесённый остаток.'),
  repeat: N_('Повторный перенос: остаток, появившийся на старом банке после прошлого переноса, уходит той же датой.'),
  none: N_('Остатка на старом банке нет: операция переноса остатка не создаётся.'),
  stays: N_('Остаток не переносится: старый банк сохраняет остаток на конец дня перед датой переноса, новый банк получает только операции с этой даты.'),
};
// Названия документов в блокере document_split приходят с сервера по-русски.
const DOCUMENTS = [N_('Получение наличных'), N_('Конвертация'), N_('Прежняя конвертация'), N_('Документ операции')];

// 2.41.2: keep_balance — не переносить остаток старого банка (по выписке нового банка остаток на дату переноса другой).
// 2.41.3: link — связать с выпиской нового банка (null — ещё не выбрано: отметка по умолчанию приходит с проверкой),
// align — привести начальный остаток нового банка к выписке, drop — удалить черновики-копии выписки на старом банке.
export function moveBody(form) {
  return {from_account_id: form.from_account_id, to_account_id: form.to_account_id, cutoff: form.cutoff,
    check_date: form.check_date, bank_balance: ungroupAmount(form.bank_balance),
    accept_old_statement_breaks: form.accept === true, keep_balance: form.keep === true,
    link_statement: form.link === true, align_target_opening: form.align === true, delete_source_drafts: form.drop === true,
    // 2.42.0: связи, которые человек сверил сам (передаются, только когда они есть).
    ...(Array.isArray(form.links) && form.links.length ? {links: form.links} : {})};
}

// Отметки 2.41.3 показываются только тогда, когда проверка нашла, к чему их применить (или когда отметка уже стоит).
export function moveOptions(options, form = {}) {
  const link = options?.link_statement || {}, align = options?.align_target_opening || {}, drop = options?.delete_source_drafts || {};
  return {link: link.available === true || form.link === true, linkDefault: link.default === true,
    align: align.available === true || form.align === true, drop: drop.available === true || form.drop === true};
}

const BASIS = {cf_number: N_('по номеру CF'), document: N_('по номеру документа'), date: N_('по сумме и дате'),
  confirmed: N_('связь подтверждена человеком')};
const UNLINKED = {ambiguous: N_('нужно сопоставить вручную'), no_line: N_('нет строки в выписке'),
  month: N_('дата банка в другом месяце'), request: N_('заявка не оплачена или уже связана с выпиской')};
const KINDS = {in: N_('Поступление'), out: N_('Списание'), transfer: N_('Перевод')};
export function linkBasis(value, translate) {return BASIS[value] ? translate(BASIS[value]) : '';}
export function unlinkedReason(value, translate) {return UNLINKED[value] ? translate(UNLINKED[value]) : '';}
export function linkKind(value, translate) {return KINDS[value] ? translate(KINDS[value]) : '';}

// 2.41.1: суммы в параметрах сервера приходят как «1149090.00»; в карточке они показываются так же, как остальные
// суммы карточки (группы разрядов, минус «−», UZS без тийинов). Тексты сервера не меняются.
const MONEY_PARAM = /^-?\d+\.\d{2}$/;
export function moneyParam(value, currency) {
  return typeof value === 'string' && MONEY_PARAM.test(value) ? formatCents(toCents(value), currency) : value;
}

export function itemText(item, translate, currency = '') {
  if (!item) return '';
  const template = TEMPLATES[item.code] || item.template || item.text || '';
  const params = {...(item.params || {})};
  for (const key of Object.keys(params)) params[key] = moneyParam(params[key], params.currency || currency);
  if (item.code === 'request' && Array.isArray(item.reasons)) params.reasons = item.reasons.map(reason => translate(reason)).join(' ');
  if (item.code === 'binding' && params.detail) params.detail = translate(params.detail);
  if (item.code === 'document_split' && DOCUMENTS.includes(params.document)) params.document = translate(params.document);
  return Object.keys(params).length ? translate(template, params) : translate(template);
}

export function carryRule(rule, translate) {
  return RULES[rule] ? translate(RULES[rule]) : '';
}

export function canSubmitMove({busy, uncertain, review, reason, confirmed}) {
  return !busy && !uncertain && review?.can_commit === true && /^[0-9a-f]{64}$/.test(review.token || '')
    && String(reason || '').trim().length >= 10 && confirmed === true;
}
