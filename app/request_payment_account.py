"""«Сменить банк оплаты» у утверждённой неоплаченной заявки (2.40.0, решения владельца D1 и D2).

Компания перешла в новый банк, а утверждённые заявки остались на старом счёте: его карточка уже скрыта.
Банк оплаты меняется без повторного согласования, только в узких границах:

* со старого банковского счёта (карточка скрыта) на действующий банковский счёт той же компании и валюты;
* сумма, получатель, ИНН, статья, дата, маршрут и согласования не меняются — меняется только счёт заявки;
* денег и операций по заявке ещё нет: ни оплаты, ни строки выписки, ни снятия наличных, ни перевода
  в валюту, ни конвертации, ни частичной оплаты;
* защита от двойного расхода: на новом счёте ещё нет учтённого выпиской списания этой суммы тому же
  получателю, а в выписке старого банка нет такого же списания на проверке.

Менять банк могут финансовый директор и директор (и их ВрИО), а также расчётный бухгалтер. Смена банка —
не правка заявки: сменивший не становится редактором и сохраняет право согласовать или оплатить заявку.
Резерв утверждённой заявки переходит на новый счёт вместе с ней (funds_state считает его по счёту заявки).
"""
import hmac
import json
import re
from hashlib import sha256

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .bank_statement_line_group import pays_inn
from .bank_statement_models import BankStatementBatch, BankStatementLine
from .company_scope import setting_key
from .db import Account, CashFunding, Ledger, PaymentRequest, Setting, unit
from .section_access import can_edit_section
from .security import act_with_right, jwt_key, perms_of, session_user
from .services import (PAYMENT_ACCOUNT_ACTION, check_request_version, deleted_ledger_ids, funds_state, get, local_date,
                       log, money, route_complete, today)

router = APIRouter()
HIDDEN_CARD_KEY = 'hidden_account_card_'
BULK_ACTION = 'Заявки перенесены на другой банк'
REQUEST_NUMBER = re.compile(r'(?<![A-Za-z0-9])CF-0*([1-9][0-9]*)(?![A-Za-z0-9])', re.I)


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class PaymentAccountIn(Input):
    version: int = Field(ge=1)
    account_id: int = Field(ge=1)
    reason: str = Field(min_length=10, max_length=1000)


class MoveIn(Input):
    from_account_id: int = Field(ge=1)
    to_account_id: int = Field(ge=1)


class MoveCommit(MoveIn):
    token: str = Field(pattern=r'^[0-9a-f]{64}$')
    reason: str = Field(min_length=10, max_length=1000)


# ---------------------------------------------------------------- скрытая карточка счёта

def hidden_card_ids(s, accounts):
    """Банковские счета со скрытой карточкой: одним запросом на набор счетов."""
    keys = {setting_key(s, f'{HIDDEN_CARD_KEY}{a.id}'): a.id for a in accounts if a is not None and a.kind == 'bank'}
    if not keys:
        return set()
    return {keys[key] for key in s.scalars(select(Setting.key).where(Setting.key.in_(keys), Setting.value == '1'))}


def card_hidden(s, account):
    return account is not None and account.id in hidden_card_ids(s, [account])


def request_account_hidden(s, r, account=None, batch=None):
    """Признак «старый банк» для карточки и списка заявок. В списке берётся из общего запроса (без N+1)."""
    if batch is not None and 'hidden_accounts' in batch:
        return r.account_id in batch['hidden_accounts']
    account = account if account is not None else s.get(Account, r.account_id)
    return bool(account is not None and account.kind == 'bank' and card_hidden(s, account))


# ---------------------------------------------------------------- права

def change_right(user):
    """Финансовый директор и директор (и их ВрИО) или расчётный бухгалтер (решение владельца D2)."""
    perms = perms_of(user)
    if {'approve', 'request_edit'} <= perms:
        return 'request_edit'
    if 'pay_bank' in perms:
        return 'pay_bank'
    return None


def can_offer(s, user, r, account, funding, batch=None):
    """Действие change_bank в карточке и списке: без запросов к базе сверх общего batch."""
    if r.status != 'approved' or account is None or account.kind != 'bank' or account.archived or funding is not None:
        return False
    if change_right(user) is None or not can_edit_section(user, 'requests', 'ledger') or not route_complete(r):
        return False
    return request_account_hidden(s, r, account, batch)


def _require_right(user, message=None, section_message=None):
    """Те же права у «Перенести операции на другой банк» (2.41.0) — со своими текстами отказа."""
    right = change_right(user)
    if right is None:
        raise HTTPException(403, message or 'Сменить банк оплаты могут финансовый директор, директор или расчётный бухгалтер.')
    if not can_edit_section(user, 'requests', 'ledger'):
        raise HTTPException(403, section_message or 'Для смены банка нужен доступ к разделам «Заявки» и «Операции» с правом изменения.')
    act_with_right(user, right)
    return right


# ---------------------------------------------------------------- проверки

def account_problems(s, source, target):
    """Границы решения D1: только старый банк → действующий банк той же компании и валюты."""
    hidden = hidden_card_ids(s, [source, target])
    if source.kind != 'bank':
        return ['Сменить банк можно только у заявки с банковского счёта.']
    if source.id not in hidden:
        return ['Банк меняется только со старого счёта: сначала скройте карточку старого банка.']
    if target.id == source.id:
        return ['Выберите другой банковский счёт.']
    if target.kind != 'bank':
        return ['Новый счёт должен быть банковским.']
    if target.company_id != source.company_id:
        return ['Новый счёт принадлежит другой компании.']
    if target.currency != source.currency:
        return ['Валюта нового счёта другая.']
    if target.archived:
        return ['Новый счёт в архиве.']
    if target.id in hidden:
        return ['Карточка нового счёта скрыта: выберите действующий банк.']
    return []


def _name(value):
    return ' '.join((value or '').casefold().split())


def _same_payee(r, line):
    """Тот же получатель (сумму сверяет вызывающий код): ИНН, единственный номер этой заявки в назначении
    или, если у заявки нет ИНН, то же название."""
    if pays_inn(line, r.counterparty_inn):
        return True
    if {int(n) for n in REQUEST_NUMBER.findall(line.purpose or '')} == {r.id}:
        return True
    return not r.counterparty_inn and bool(_name(r.counterparty)) and _name(line.correspondent_name) == _name(r.counterparty)


def linkable_debit(r, line, entry):
    """Учтённое выпиской списание, которое можно привязать к заявке («Заявки, уже оплаченные банком»):
    статья «Не распределено» или статья заявки, тот же получатель, номер CF не указывает на другую заявку."""
    numbers = {int(n) for n in REQUEST_NUMBER.findall(line.purpose or '')}
    return (entry.category_id == r.category_id or getattr(entry, '_unclassified', False)) and (not numbers or numbers == {r.id})


def request_problems(s, requests, source, target, hints=None):
    """Причины отказа по каждой заявке. Запросы — на весь набор, а не на каждую заявку.

    hints, если передан, получает подсказки по заявкам, которые переносятся: на новом счёте уже учтено их
    списание — после переноса его привязывают к заявке, второй «Факт оплаты» не проводится."""
    from .treasury_models import CurrencyConversion, FxConversion, PaymentSplit, RequestFxPlan
    ids = [r.id for r in requests]
    problems = {r.id: [] for r in requests}
    if not ids:
        return problems

    def linked(column, query):
        return set(s.scalars(query.where(column.in_(ids))))

    paid = linked(Ledger.request_id, select(Ledger.request_id))
    lines = linked(BankStatementLine.request_id, select(BankStatementLine.request_id).join(
        BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status.in_(('preview', 'committed'))))
    funded = linked(CashFunding.request_id, select(CashFunding.request_id))
    plans = linked(RequestFxPlan.request_id, select(RequestFxPlan.request_id))
    bought = linked(FxConversion.request_id, select(FxConversion.request_id).where(FxConversion.state == 'done'))
    converting = linked(CurrencyConversion.request_id, select(CurrencyConversion.request_id).where(
        CurrencyConversion.state != 'cancelled'))
    splits = (linked(PaymentSplit.parent_request_id, select(PaymentSplit.parent_request_id))
              | linked(PaymentSplit.child_request_id, select(PaymentSplit.child_request_id)))
    amounts = {r.amount for r in requests}
    # Учтённые выпиской списания нового счёта без заявки (в том числе «Не распределено»).
    deleted = deleted_ledger_ids(s)
    reversed_ids = select(Ledger.reversal_of).where(Ledger.reversal_of.is_not(None))
    # Учтённые выписками списания без заявки на старом и на новом счёте. На старом — заявку не переносят, а
    # привязывают к нему; на новом — переносят и затем привязывают (без второго расхода).
    from .db import Category
    posted = []
    for line, entry, activity in s.execute(
            select(BankStatementLine, Ledger, Category.activity).join(BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id)
            .join(Ledger, Ledger.id == BankStatementLine.ledger_id).join(Category, Category.id == Ledger.category_id).where(
                BankStatementBatch.status == 'committed', BankStatementLine.account_id.in_((source.id, target.id)),
                BankStatementLine.direction == 'out', BankStatementLine.request_id.is_(None),
                BankStatementLine.amount.in_(amounts), Ledger.account_id == BankStatementLine.account_id, Ledger.kind == 'out',
                Ledger.request_id.is_(None), Ledger.reversal_of.is_(None), Ledger.id.not_in(reversed_ids))):
        if entry.id not in deleted:
            entry._unclassified = activity == 'unclassified'
            posted.append((line, entry))
    # Строки выписок старого банка на проверке: их сопоставляют с заявкой на старом счёте.
    waiting = list(s.scalars(select(BankStatementLine).join(
        BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status == 'committed', BankStatementLine.account_id == source.id,
            BankStatementLine.direction == 'out', BankStatementLine.status == 'review',
            BankStatementLine.request_id.is_(None), BankStatementLine.ledger_id.is_(None),
            BankStatementLine.amount.in_(amounts))))
    for r in requests:
        reasons = problems[r.id]
        if r.status != 'approved' or not route_complete(r):
            reasons.append('Банк меняют только у утверждённой неоплаченной заявки.')
        if r.account_id != source.id:
            reasons.append('Заявка уже на другом счёте.')
        if target.opening_date > r.due_date:
            reasons.append('Плановая дата заявки раньше начала учёта нового счёта.')
        if r.id in paid:
            reasons.append('По заявке уже есть операция в учёте.')
        if r.id in lines:
            reasons.append('Заявка связана со строкой банковской выписки.')
        if r.id in funded:
            reasons.append('Заявка с получением наличных: банк не меняется.')
        if r.id in plans:
            reasons.append('Заявка переведена из сумов в валюту: банк не меняется.')
        if r.id in bought or r.id in converting:
            reasons.append('По заявке есть конвертация валюты: банк не меняется.')
        if r.id in splits:
            reasons.append('Заявка связана с частичной оплатой: банк не меняется.')
        since = local_date(r.approved_at) if r.approved_at else None
        for line, entry in posted:
            if not (line.amount == r.amount and _same_payee(r, line) and linkable_debit(r, line, entry)):
                continue
            early = since is not None and line.date < since
            # 2.44.0: списание, которое банк провёл раньше утверждения, теперь тоже учтено выпиской («На разбор»).
            # На старом банке оно держит заявку так же, как раньше её держала строка на проверке.
            if early and not (entry.account_id == source.id and entry._unclassified):
                continue
            if entry.account_id == source.id:
                reasons.append(
                    f'Банк списал эту сумму со старого банка раньше утверждения заявки (операция #{entry.id}, «На разбор»): '
                    'верните строку на проверку и сопоставьте её с заявкой на старом банке, а не меняйте банк. '
                    'Если это другой расход — сначала укажите ему статью.' if early else
                    f'Списание по заявке уже учтено выпиской старого банка (операция #{entry.id}): привяжите '
                    'его к заявке в этой выписке («Заявки, уже оплаченные банком»), а не меняйте банк.')
                break
            if hints is not None:
                hints.setdefault(r.id, []).append(entry.id)
        for line in waiting:
            if line.amount == r.amount and _same_payee(r, line):
                reasons.append('В выписке старого банка такое списание ждёт проверки: сопоставьте строку старого банка.')
                break
    return problems


# ---------------------------------------------------------------- деньги нового счёта

def _funds_json(state):
    return {'as_of': state['as_of'], 'actual': money(state['actual']), 'reserved': money(state['reserved']),
            'bank_pending_debits': money(state['bank_pending_debits']), 'available': money(state['available']),
            'short': state['available'] < 0}


def _as_of(requests, target):
    """Резерв считается на самый поздний срок переносимых заявок, но не раньше сегодняшнего дня."""
    return max([today(), target.opening_date, *(r.due_date for r in requests)])


def _account_json(a):
    return {'id': a.id, 'name': a.name, 'currency': a.currency, 'company_id': a.company_id}


# ---------------------------------------------------------------- одна заявка

@router.post('/api/requests/{id}/payment-account')
def change_payment_account(id: int, data: PaymentAccountIn, request: Request):
    with unit(True) as s:
        user, _ = session_user(s, request)
        _require_right(user)
        from .requests_api import can_view_request, request_view
        r = get(s, PaymentRequest, id)
        if not can_view_request(s, user, r):
            raise HTTPException(404, 'Запись не найдена.')
        check_request_version(r, data.version)
        source = get(s, Account, r.account_id)
        target = get(s, Account, data.account_id)
        hints = {}
        problems = account_problems(s, source, target) or request_problems(s, [r], source, target, hints)[r.id]
        if problems:
            raise HTTPException(409, ' '.join(problems))
        as_of = _as_of([r], target)
        before = funds_state(s, target, as_of)
        version = r.version
        # Меняется только счёт заявки: согласования, маршрут и последний редактор остаются (решение D1).
        r.account_id = target.id
        s.flush()
        after = funds_state(s, target, as_of)
        log(s, user, PAYMENT_ACCOUNT_ACTION, 'request', r.id, json.dumps({
            'from': _account_json(source), 'to': _account_json(target), 'currency': target.currency,
            'amount': money(r.amount), 'reason': data.reason, 'version': version, 'new_version': r.version},
            ensure_ascii=False))
        return {'request': request_view(s, user, r), 'account': _account_json(target),
                'funds': {'before': _funds_json(before), 'after': _funds_json(after)},
                # Списание нового банка уже учтено выпиской: его привязывают к заявке, а не оплачивают ещё раз.
                'link_ledger_ids': hints.get(r.id, [])}


# ---------------------------------------------------------------- перенос всех заявок старого банка

def _accounts(s, data):
    source = get(s, Account, data.from_account_id)
    target = get(s, Account, data.to_account_id)
    problems = account_problems(s, source, target)
    if problems:
        raise HTTPException(409, ' '.join(problems))
    return source, target


def _review(s, user, source, target):
    from .requests_api import can_view_request
    rows = [r for r in s.scalars(select(PaymentRequest).where(
        PaymentRequest.account_id == source.id, PaymentRequest.status == 'approved').order_by(
            PaymentRequest.due_date, PaymentRequest.id)) if can_view_request(s, user, r)]
    hints = {}
    problems = request_problems(s, rows, source, target, hints)
    eligible, blocked = [], []
    for r in rows:
        item = {'id': r.id, 'number': f'CF-{r.id:05d}', 'version': r.version, 'counterparty': r.counterparty,
                'counterparty_inn': r.counterparty_inn, 'amount': money(r.amount), 'date': str(r.due_date)}
        if problems[r.id]:
            blocked.append({**item, 'reasons': problems[r.id]})
        else:
            eligible.append({**item, 'link_ledger_ids': hints.get(r.id, [])})
    chosen = [r for r in rows if not problems[r.id]]
    total = sum(r.amount for r in chosen)
    as_of = _as_of(chosen, target)
    before = funds_state(s, target, as_of)
    after = dict(before, reserved=before['reserved'] + total, available=before['available'] - total)
    snapshot = {'user': user.id, 'company': s.info.get('company_id'), 'from': source.id, 'to': target.id,
                'currency': target.currency, 'requests': sorted([r.id, r.version] for r in chosen),
                'policy': 'approved_unpaid_from_hidden_bank_to_active_bank_same_company_currency'}
    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    token = hmac.new(jwt_key().encode(), encoded, sha256).hexdigest()
    return {'from_account': _account_json(source), 'to_account': _account_json(target), 'currency': target.currency,
            'eligible': eligible, 'blocked': blocked, 'total': money(total), 'token': token,
            'funds': {'before': _funds_json(before), 'after': _funds_json(after)}}, chosen


def _review_statements(s, account):
    """Подтверждённые выписки нового счёта, где остались строки на проверке: их стоит проверить после переноса."""
    counts = {}
    for batch_id in s.scalars(select(BankStatementLine.batch_id).join(
            BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
                BankStatementBatch.status == 'committed', BankStatementLine.account_id == account.id,
                BankStatementLine.status == 'review')):
        counts[batch_id] = counts.get(batch_id, 0) + 1
    return [{'batch_id': batch_id, 'lines': lines} for batch_id, lines in sorted(counts.items())]


def move_approved(s, user, rows, source, target, reason, extra=None):
    """Перенос утверждённых заявок на новый счёт: меняется только счёт, каждая — в журнал «Сменён банк оплаты».
    Используется массовым переносом заявок и «Перенести операции на другой банк» (2.41.0)."""
    versions = {r.id: r.version for r in rows}
    for r in rows:
        r.account_id = target.id
    s.flush()
    for r in rows:
        log(s, user, PAYMENT_ACCOUNT_ACTION, 'request', r.id, json.dumps({
            'from': _account_json(source), 'to': _account_json(target), 'currency': target.currency,
            'amount': money(r.amount), 'reason': reason, 'version': versions[r.id], 'new_version': r.version,
            'bulk': True, **(extra or {})}, ensure_ascii=False))
    return versions


@router.post('/api/requests/payment-account/preview')
def preview_move(data: MoveIn, request: Request):
    with unit() as s:
        user, _ = session_user(s, request)
        _require_right(user)
        source, target = _accounts(s, data)
        review, _ = _review(s, user, source, target)
        return review


@router.post('/api/requests/payment-account/commit')
def commit_move(data: MoveCommit, request: Request):
    with unit(True) as s:
        user, _ = session_user(s, request)
        _require_right(user)
        source, target = _accounts(s, data)
        review, chosen = _review(s, user, source, target)
        if not hmac.compare_digest(data.token, review['token']):
            raise HTTPException(409, 'Заявки или счета изменились. Проверьте перенос заново.')
        if not chosen:
            raise HTTPException(409, 'Нет заявок, которые можно перенести на этот банк.')
        as_of = _as_of(chosen, target)
        versions = move_approved(s, user, chosen, source, target, data.reason)
        log(s, user, BULK_ACTION, 'account', source.id, json.dumps({
            'from': _account_json(source), 'to': _account_json(target), 'currency': target.currency,
            'requests': sorted(versions), 'total': review['total'], 'reason': data.reason}, ensure_ascii=False))
        after = funds_state(s, target, as_of)
        return {'moved': len(chosen), 'ids': sorted(versions), 'to_account': _account_json(target),
                'funds': {'before': review['funds']['before'], 'after': _funds_json(after)},
                'review_statements': _review_statements(s, target)}
