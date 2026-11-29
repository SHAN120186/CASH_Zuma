// 2.40.0: «Сменить банк оплаты». Сервер повторяет все проверки (app/request_payment_account.py);
// здесь только список счетов для выбора и текст предупреждения о деньгах нового счёта.
import {tx} from '../i18n/index.js';

// Новый банк: действующий банковский счёт той же компании и валюты, карточка не скрыта,
// учёт начат не позже плановой даты заявки. Архивные счета в bootstrap не приходят.
export function bankTargets(accounts, source, dueDate = '') {
  if (!source) return [];
  return (accounts || []).filter(a => a.kind === 'bank' && !a.archived && !a.hidden_from_list && a.id !== source.id
    && a.currency === source.currency && a.company_id === source.company_id
    && (!dueDate || !a.opening_date || a.opening_date <= dueDate));
}

// Старые банки: банковские счета со скрытой карточкой (с них переносят заявки).
export function hiddenBanks(accounts) {
  return (accounts || []).filter(a => a.kind === 'bank' && !a.archived && a.hidden_from_list);
}

// Счёт заявки в формате bootstrap: id, компания и валюта (имени счёта в списке может не быть).
export function requestSource(request) {
  return request ? {id: request.account_id, company_id: request.company_id, currency: request.currency} : null;
}

// Предупреждение без блокировки: резерв заявки переходит на новый счёт.
export function fundsWarning(funds, currency, money) {
  const after = funds?.after;
  if (!after?.short) return '';
  return tx('На новом счёте не хватает денег на {date}: доступно {amount} {currency}.',
    {date: after.as_of, amount: money(after.available), currency});
}
