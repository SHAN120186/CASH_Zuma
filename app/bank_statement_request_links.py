"""Link an already posted bank debit to its approved request; never a second expense.

The bank already executed the payment and a confirmed statement already posted it
as an independent debit (usually «Не распределено»), while the request stayed
approved. Linking moves no money: the existing Ledger row only gains the request
and the request's article; the request becomes paid; the statement row becomes
``manual_paid``. Preview is read-only and signed; commit re-reads everything under
the write guard, compares the token and processes each selected row in its own
savepoint, so one failing row (e.g. a hard budget) never blocks the others.
"""
import hmac
import json
from collections import Counter, defaultdict
from hashlib import sha256

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import String, cast, or_, select
from . import bank_statement_features as feature_flags

from .bank_statement_api import REQUEST_ID, _can_read_requests, _ledger_edit_token
from .bank_statement_guard import accounted_line_ids
from .bank_statement_line_group import payee_inns, pays_inn
from .bank_statement_models import BankStatementBatch, BankStatementLine
from .bank_statement_unallocated import category_id as unallocated_id
from .db import Account, Audit, CashFunding, Category, Ledger, PaymentRequest, now, unit
from .requests_api import can_view_request
from .section_access import can_edit_section
from .security import act_as, company_role, jwt_key, perms_of, session_user
from .clock import today
from .services import (check_payer, deleted_ledger_ids, effective_cashflows, enforce_payment_budget, funds_state,
    get, local_date, log, money, route_complete)
from .treasury_models import CardPayment, CurrencyConversion, FxConversion, PaymentSplit, RequestFxPlan

router = APIRouter()
LINK_ACTION = 'Списание выписки привязано к заявке'
UNLINK_ACTION = 'Списание выписки отвязано от заявки'
POLICY = 'existing_bank_debit_to_approved_request_no_new_ledger_v1'
EARLY = 'Банк списал деньги раньше утверждения заявки.'
# Lines whose bank debit is still open for review count towards ambiguity: if
# such a line could also be the payment of the request, linking is unsafe.
OPEN_STATUSES = ('review', 'reviewed', 'ambiguous_duplicate')
MANY_REQUESTS = 'К списанию подходят несколько заявок.'
MANY_DEBITS = 'К заявке подходят несколько списаний.'
NOT_MUTUAL = 'Совпадение не взаимно однозначное.'
# 2.41.0: these reasons come after every substantive check of a pair; only the
# choice between several valid candidates is missing (the payer check follows them).
AMBIGUOUS = frozenset({MANY_REQUESTS, MANY_DEBITS, NOT_MUTUAL})


class LinkConfirm(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    token: str = Field(pattern=r'^[0-9a-f]{64}$')
    line_ids: list[StrictInt] = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=10, max_length=1000)
    confirm: bool


class UnlinkInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    request_id: int = Field(ge=1)
    request_version: int = Field(ge=1)
    reason: str = Field(min_length=10, max_length=1000)
    confirm: bool


def can_link(user):
    return ('pay_bank' in perms_of(user) and _can_read_requests(user)
            and can_edit_section(user, 'requests', 'ledger'))


def can_unlink(user):
    """Finance director or director of the company, including an acting one (ВрИО)."""
    if user.role == 'admin' or 'write' not in perms_of(user) or not can_edit_section(user, 'requests', 'ledger'):
        return False
    acting = getattr(user, '_acting', {}) or {}
    return company_role(user) in ('finance', 'director') or bool({'finance', 'director'} & set(acting))


def _number(request_id):
    return f'CF-{request_id:05d}'


def _batch(s, batch_id):
    batch = s.get(BankStatementBatch, batch_id)
    if not batch or batch.company_id != s.info.get('company_id'):
        raise HTTPException(404, 'Выписка не найдена.')
    account = s.get(Account, batch.account_id)
    if (batch.status != 'committed' or not batch.source_ready or not batch.balance_matches
            or batch.declared_totals_match is not True or not account or account.archived
            or account.kind != 'bank' or account.company_id != batch.company_id
            or account.currency != batch.currency):
        raise HTTPException(409, 'Сначала подтвердите корректную банковскую выписку действующего счёта.')
    return batch, account


def _link_audits(s, line_ids):
    """Latest link/unlink event per line; only links made here can be undone here."""
    if not line_ids:
        return {}
    latest = {}
    for audit in s.scalars(select(Audit).where(Audit.entity == 'bank_statement_line',
            Audit.entity_id.in_([str(i) for i in line_ids]),
            Audit.action.in_((LINK_ACTION, UNLINK_ACTION))).order_by(Audit.id)):
        latest[int(audit.entity_id)] = audit
    result = {}
    for line_id, audit in latest.items():
        if audit.action != LINK_ACTION:
            continue
        try:
            detail = json.loads(audit.detail)
        except (TypeError, ValueError):
            continue
        if isinstance(detail, dict):
            result[line_id] = (audit, detail)
    return result


def _active_entries(s, ids):
    deleted = deleted_ledger_ids(s)
    return {entry.id: entry for entry in s.scalars(effective_cashflows(s).where(Ledger.id.in_(ids)))
            if entry.id not in deleted} if ids else {}


def _blocked_requests(s, ids, *, allow_parent_parts=False):
    """One read per kind of request link for the whole statement, not per request."""
    if not ids:
        return {}
    blocked = {}
    def mark(rows, reason):
        for rid in rows:
            if rid is not None:
                blocked.setdefault(rid, reason)
    mark(s.scalars(select(Ledger.request_id).where(Ledger.request_id.in_(ids))),
         'У заявки уже есть операция оплаты.')
    mark(s.scalars(select(BankStatementLine.request_id).join(BankStatementBatch,
            BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status.in_(('preview', 'committed')), BankStatementLine.request_id.in_(ids))),
         'Заявка уже связана со строкой выписки.')
    mark(s.scalars(select(CashFunding.request_id).where(CashFunding.request_id.in_(ids))),
         'Заявка оплачивается через снятие наличных.')
    fx = 'По заявке есть перевод в валюту, конвертация или частичная оплата.'
    mark(s.scalars(select(RequestFxPlan.request_id).where(RequestFxPlan.request_id.in_(ids))), fx)
    mark(s.scalars(select(FxConversion.request_id).where(FxConversion.request_id.in_(ids))), fx)
    mark(s.scalars(select(CurrencyConversion.request_id).where(CurrencyConversion.request_id.in_(ids),
                                                              CurrencyConversion.state != 'cancelled')), fx)
    mark(s.scalars(select(CardPayment.request_id).where(CardPayment.request_id.in_(ids))), fx)
    if not allow_parent_parts:
        mark(s.scalars(select(PaymentSplit.parent_request_id).where(PaymentSplit.parent_request_id.in_(ids))), fx)
    mark(s.scalars(select(PaymentSplit.child_request_id).where(PaymentSplit.child_request_id.in_(ids))), fx)
    return blocked


def _request_ids(line):
    return {int(value) for value in REQUEST_ID.findall(line.purpose or '')}


def _strict_counts(lines, requests):
    """How many strict pairs (amount, INN and any request number agree) each side has.

    These pairs decide one-to-one uniqueness. Requests are indexed by amount
    and INN, so a long statement history is read once, not once per request.
    """
    index = defaultdict(list)
    for req in requests:
        if req.counterparty_inn:
            index[(req.amount, req.counterparty_inn)].append(req)
    per_line, per_request = Counter(), Counter()
    for line in lines:
        numbers = None
        # 2.44.0: a payment through the treasury is addressed to the payee named in its purpose.
        for req in [req for inn in sorted(payee_inns(line)) for req in index.get((line.amount, inn), ())]:
            numbers = _request_ids(line) if numbers is None else numbers
            if not numbers or numbers == {req.id}:
                per_line[line.id] += 1
                per_request[req.id] += 1
    return per_line, per_request


def _candidates(s, user, batch, account, ctx=None, allow_early=False):
    """Pairs of posted debits of one statement with approved requests of its account.

    ``ctx`` (2.41.0, «Закрыть оплаченные по выпискам») carries the same reads
    prefetched once for the whole company: ``lines`` {batch_id: lines ordered
    by date, line, id}, ``accounted`` {batch_id: ids}, ``entries`` (active,
    not deleted), ``requests`` {account_id: approved requests by id},
    ``visible`` (request ids), ``others`` {account_id: lines}, ``blocked``,
    ``unknown``, ``names`` and ``payer`` {request_id: reason}. The rules and
    the reasons are the same with and without it.
    """
    if ctx is None:
        lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch.id)
            .order_by(BankStatementLine.date, BankStatementLine.line, BankStatementLine.id)))
    else:
        lines = ctx['lines'].get(batch.id, [])
    posted = [line for line in lines if line.status == 'auto_outgoing_posted' and line.direction == 'out'
              and line.request_id is None and line.ledger_id is not None]
    if not posted:
        return []
    if ctx is None:
        accounted = accounted_line_ids(s, lines, account)
        entries = _active_entries(s, {line.ledger_id for line in posted})
    else:
        accounted, entries = ctx['accounted'][batch.id], ctx['entries']
    offered = []
    for line in posted:
        entry = entries.get(line.ledger_id)
        # A reversed, deleted, changed or already linked entry is not offered at all.
        if (line.id not in accounted or line.uncertain or not line.include_in_daily or not entry
                or entry.request_id is not None or entry.receipt_id is not None or entry.kind != 'out'
                or entry.account_id != account.id or entry.amount != line.amount or entry.date != line.date
                or entry.reference != 'BANK-' + line.fingerprint):
            continue
        offered.append((line, entry))
    if not offered:
        return []
    if ctx is None:
        requests = [req for req in s.scalars(select(PaymentRequest).where(PaymentRequest.account_id == account.id,
            PaymentRequest.status == 'approved').order_by(PaymentRequest.id))]
        # Hidden requests still count towards ambiguity; they are just never shown.
        visible = {req.id for req in requests if can_view_request(s, user, req)}
    else:
        requests, visible = ctx['requests'].get(account.id, []), ctx['visible']
    pairs = []
    for line, entry in offered:
        numbers = _request_ids(line)
        for req in requests:
            if req.id in visible and ((req.amount == line.amount and pays_inn(line, req.counterparty_inn))
                                      or req.id in numbers):
                pairs.append((line, entry, req))
    if not pairs:
        return []
    per_line, _ = _strict_counts([line for line, _ in offered], requests)
    if ctx is None:
        others = list(s.scalars(select(BankStatementLine).join(BankStatementBatch,
            BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status == 'committed', BankStatementLine.account_id == account.id,
            BankStatementLine.direction == 'out', BankStatementLine.include_in_daily.is_(True),
            BankStatementLine.request_id.is_(None),
            or_(BankStatementLine.status == 'auto_outgoing_posted', BankStatementLine.status.in_(OPEN_STATUSES)))))
    else:
        others = ctx['others'].get(account.id, [])
    paired = {req.id: req for _, _, req in pairs}
    _, per_request = _strict_counts(others, paired.values())
    if ctx is None:
        blocked = _blocked_requests(s, list(paired))
        unknown = unallocated_id(s, 'out')
        names = {c.id: c.name for c in s.scalars(select(Category).where(
            Category.id.in_({entry.category_id for _, entry, _ in pairs} | {req.category_id for req in paired.values()})))}
        payer = {}
        for req in paired.values():
            try:
                check_payer(s, user, req)
            except HTTPException as exc:
                payer[req.id] = str(exc.detail)
    else:
        blocked, unknown, names, payer = ctx['blocked'], ctx['unknown'], ctx['names'], ctx['payer']
    rows = []
    guard_same_day = feature_flags.early_link_enabled(s.info.get('company_id'))
    for line, entry, req in pairs:
        numbers = _request_ids(line)
        reason = ''
        order_unknown = bool(guard_same_day and req.approved_at and entry.date == local_date(req.approved_at))
        if len(numbers) > 1:
            reason = 'В назначении указано несколько заявок.'
        elif numbers and req.id not in numbers:
            reason = 'Номер заявки в назначении не совпадает.'
        elif req.amount != line.amount:
            reason = 'Сумма заявки не совпадает со списанием.'
        elif not pays_inn(line, req.counterparty_inn):
            reason = 'ИНН получателя заявки не совпадает с выпиской.'
        elif entry.category_id not in {unknown, req.category_id}:
            reason = 'Правило уже назначило списанию другую статью. Привязка недоступна.'
        elif not route_complete(req):
            reason = 'Заявка не прошла все этапы согласования.'
        elif req.approved_at is None and allow_early:
            reason = 'Дата утверждения заявки неизвестна. Привязка недоступна.'
        elif not allow_early and (req.approved_at is None or entry.date < local_date(req.approved_at)):
            reason = EARLY
        elif req.id in blocked:
            reason = blocked[req.id]
        elif per_line[line.id] > 1:
            reason = MANY_REQUESTS
        elif per_request[req.id] > 1:
            reason = MANY_DEBITS
        elif req.id in payer:
            reason = payer[req.id]
        elif allow_early and entry.date < local_date(req.approved_at):
            reason = EARLY
        if not reason and order_unknown:
            reason = 'Дата оплаты и согласования совпадает; порядок в течение дня неизвестен.'
        rows.append({'line_id': line.id, 'ledger_id': entry.id, 'request_id': req.id, 'number': _number(req.id),
            'request_version': req.version, 'date': str(line.date), 'document_number': line.document_number,
            'counterparty': line.correspondent_name, 'counterparty_inn': line.correspondent_inn,
            'request_counterparty': req.counterparty, 'request_inn': req.counterparty_inn,
            'amount': money(line.amount), 'request_amount': money(req.amount), 'due_date': str(req.due_date),
            'approved_on': str(local_date(req.approved_at)) if req.approved_at else None,
            **({'_order_unknown': order_unknown} if guard_same_day else {}),
            **({'paid_before_approval': bool(req.approved_at and entry.date < local_date(req.approved_at))} if allow_early else {}),
            'from_category_id': entry.category_id, 'from_category_name': names.get(entry.category_id, ''),
            'category_id': req.category_id, 'category_name': names.get(req.category_id, ''),
            'status': 'blocked' if reason else 'ready', 'reason': reason,
            '_fingerprint': line.fingerprint, '_entry': _ledger_edit_token(entry)})
    ready = [row for row in rows if row['status'] == 'ready']
    lines_used = Counter(row['line_id'] for row in ready)
    requests_used = Counter(row['request_id'] for row in ready)
    for row in ready:
        if lines_used[row['line_id']] > 1 or requests_used[row['request_id']] > 1:
            row['status'] = 'blocked'; row['reason'] = NOT_MUTUAL
    return rows


def _linked(s, user, batch, account):
    lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch.id,
        BankStatementLine.status == 'manual_paid', BankStatementLine.request_id.is_not(None),
        BankStatementLine.ledger_id.is_not(None)).order_by(BankStatementLine.date, BankStatementLine.line,
        BankStatementLine.id)))
    audits = _link_audits(s, [line.id for line in lines])
    lines = [line for line in lines if line.id in audits]
    if not lines:
        return []
    entries = _active_entries(s, {line.ledger_id for line in lines})
    requests = {req.id: req for req in s.scalars(select(PaymentRequest).where(
        PaymentRequest.id.in_({line.request_id for line in lines})))}
    category_ids = {detail.get('before_category_id') for _, detail in audits.values()}
    names = {c.id: c.name for c in s.scalars(select(Category).where(Category.id.in_(category_ids - {None})))}
    allowed = can_unlink(user)
    rows = []
    for line in lines:
        audit, detail = audits[line.id]
        entry, req = entries.get(line.ledger_id), requests.get(line.request_id)
        if (not entry or not req or detail.get('request_id') != req.id or detail.get('ledger_id') != entry.id
                or entry.request_id != req.id or req.status != 'paid' or not can_view_request(s, user, req)):
            continue
        rows.append({'line_id': line.id, 'ledger_id': entry.id, 'request_id': req.id, 'number': _number(req.id),
            'request_version': req.version, 'date': str(line.date), 'document_number': line.document_number,
            'counterparty': line.correspondent_name, 'counterparty_inn': line.correspondent_inn,
            'request_counterparty': req.counterparty, 'amount': money(line.amount),
            'before_category_name': names.get(detail.get('before_category_id'), ''),
            'linked_at': str(audit.created_at), 'can_unlink': allowed})
    return rows


def _review(s, user, batch, account):
    rows = _candidates(s, user, batch, account) if can_link(user) else []
    snapshot = {'user': user.id, 'company': batch.company_id, 'batch': batch.id, 'source': batch.sha256,
        'account': account.id, 'currency': account.currency, 'unallocated': unallocated_id(s, 'out'),
        'policy': POLICY, 'rows': [{key: row[key] for key in ('line_id', 'ledger_id', 'request_id',
            'request_version', 'status', 'reason', 'from_category_id', 'category_id', '_fingerprint', '_entry')}
            for row in rows]}
    if feature_flags.early_link_enabled(s.info.get('company_id')):
        snapshot['same_day_guard'] = True
    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    token = hmac.new(jwt_key().encode(), encoded, sha256).hexdigest()
    public = [{key: value for key, value in row.items() if not key.startswith('_')} for row in rows]
    return {'batch_id': batch.id, 'currency': account.currency, 'token': token, 'rows': public,
        'ready_count': sum(row['status'] == 'ready' for row in rows),
        'blocked_count': sum(row['status'] != 'ready' for row in rows),
        'linked': _linked(s, user, batch, account), 'can_link': can_link(user), 'can_unlink': can_unlink(user)}


def _link_one(s, user, row, batch, account, reason, extra=None):
    """Link one shown pair; the caller owns the savepoint and the signed preview.

    ``extra`` (2.41.0) adds fields to the link audit, e.g. a company-wide or a
    manual choice; without it the audit is exactly the per-statement one.
    """
    req = get(s, PaymentRequest, row['request_id'])
    entry = get(s, Ledger, row['ledger_id'])
    line = get(s, BankStatementLine, row['line_id'])
    check_payer(s, user, req)
    before = entry.category_id
    # Moving the debit into the request's article spends its budget,
    # exactly as paying the request would. When a rule already put
    # it there, the article's spending does not change.
    budget = None
    if before != req.category_id:
        budget = enforce_payment_budget(s, req, account, entry.date)
    entry.request_id = req.id
    entry.category_id = req.category_id
    req.status = 'paid'
    line.request_id = req.id
    line.status = 'manual_paid'
    line.reason = ''
    s.flush()
    log(s, user, 'Оплата заявки', 'request', req.id,
        f'операция {entry.id}; {money(entry.amount)} {account.currency}; документ: {entry.reference}; '
        f'привязано учтённое списание выписки')
    log(s, user, LINK_ACTION, 'bank_statement_line', line.id, json.dumps({
        'batch_id': batch.id, 'request_id': req.id, 'ledger_id': entry.id,
        'before_category_id': before, 'category_id': entry.category_id,
        'request_version': row['request_version'], 'bank_date': str(entry.date),
        'amount': money(entry.amount), 'currency': account.currency,
        'budget_over': bool(budget and budget['over']), 'reason': reason, **(extra or {})}, ensure_ascii=False))
    return {'line_id': line.id, 'request_id': req.id, 'number': row['number']}


@router.get('/api/bank-statements/request-links/batches')
def request_link_batches(request: Request):
    """Confirmed statements with a posted debit an approved request may claim, or with a link made here."""
    with unit() as s:
        user, _ = session_user(s, request, ('pay_bank', 'write'))
        candidate = select(BankStatementLine.id).join(PaymentRequest, (PaymentRequest.account_id == BankStatementLine.account_id)
            & (PaymentRequest.amount == BankStatementLine.amount) & (PaymentRequest.status == 'approved')).where(
            BankStatementLine.batch_id == BankStatementBatch.id, BankStatementLine.status == 'auto_outgoing_posted',
            BankStatementLine.direction == 'out', BankStatementLine.request_id.is_(None),
            BankStatementLine.ledger_id.is_not(None)).exists()
        linked = select(BankStatementLine.id).join(Audit, (Audit.entity == 'bank_statement_line')
            & (Audit.entity_id == cast(BankStatementLine.id, String)) & (Audit.action == LINK_ACTION)).where(
            BankStatementLine.batch_id == BankStatementBatch.id, BankStatementLine.status == 'manual_paid').exists()
        query = select(BankStatementBatch, Account).join(Account, Account.id == BankStatementBatch.account_id).where(
            BankStatementBatch.status == 'committed', Account.kind == 'bank')
        query = query.where(or_(candidate, linked) if can_link(user) else linked)
        items = [{'id': batch.id, 'filename': batch.filename, 'account_id': account.id, 'account_name': account.name,
                  'currency': batch.currency, 'period_from': str(batch.period_from), 'period_to': str(batch.period_to)}
                 for batch, account in s.execute(query.order_by(BankStatementBatch.period_to.desc(),
                                                                BankStatementBatch.id.desc()).limit(100))]
        return {'items': items, 'can_link': can_link(user), 'can_unlink': can_unlink(user)}


@router.post('/api/bank-statements/{id}/request-links/preview')
def preview_request_links(id: int, request: Request):
    with unit() as s:
        user, _ = session_user(s, request, ('pay_bank', 'write'))
        batch, account = _batch(s, id)
        return _review(s, user, batch, account)


@router.post('/api/bank-statements/{id}/request-links/commit')
def commit_request_links(id: int, data: LinkConfirm, request: Request):
    if not data.confirm:
        raise HTTPException(422, 'Подтвердите привязку списаний к заявкам.')
    if len(set(data.line_ids)) != len(data.line_ids):
        raise HTTPException(422, 'В выборе повторяются строки.')
    with unit(True) as s:
        user, _ = session_user(s, request, 'pay_bank')
        if not can_link(user):
            raise HTTPException(403, 'Привязку проводит расчётный бухгалтер с доступом к заявкам и операциям.')
        batch, account = _batch(s, id)
        review = _review(s, user, batch, account)
        if not hmac.compare_digest(data.token, review['token']):
            raise HTTPException(409, 'Выписка или заявки изменились. Проверьте привязку заново.')
        ready = {row['line_id']: row for row in review['rows'] if row['status'] == 'ready'}
        if not set(data.line_ids) <= set(ready):
            raise HTTPException(409, 'Выбранная строка недоступна для привязки. Проверьте привязку заново.')
        linked, failed = [], []
        for row in sorted((ready[line_id] for line_id in data.line_ids), key=lambda r: (r['date'], r['line_id'])):
            try:
                with s.begin_nested():
                    linked.append(_link_one(s, user, row, batch, account, data.reason))
            except HTTPException as exc:
                failed.append({'line_id': row['line_id'], 'request_id': row['request_id'], 'number': row['number'],
                               'reason': str(exc.detail)})
        log(s, user, 'Привязаны списания выписки к заявкам', 'bank_statement', batch.id, json.dumps({
            'linked': [item['request_id'] for item in linked], 'failed': [item['request_id'] for item in failed],
            'reason': data.reason}, ensure_ascii=False))
        return {'batch_id': batch.id, 'linked': len(linked), 'items': linked, 'failed': failed}


@router.post('/api/bank-statements/lines/{id}/request-link/unlink')
def unlink_request(id: int, data: UnlinkInput, request: Request):
    """Undo a link made here; the bank debit stays, only its request and article return."""
    if not data.confirm:
        raise HTTPException(422, 'Подтвердите отвязку списания от заявки.')
    with unit(True) as s:
        user, _ = session_user(s, request, 'write')
        if not can_unlink(user):
            raise HTTPException(403, 'Отвязать списание от заявки может финансовый директор или директор.')
        own = company_role(user)
        if own in ('finance', 'director'):
            act_as(user, own)
        elif not act_as(user, 'finance'):
            act_as(user, 'director')
        line = get(s, BankStatementLine, id)
        batch = get(s, BankStatementBatch, line.batch_id)
        account = get(s, Account, line.account_id)
        if batch.status != 'committed' or account.archived or account.kind != 'bank':
            raise HTTPException(409, 'Выписка или счёт недоступны для изменения.')
        req = get(s, PaymentRequest, data.request_id)
        if not can_view_request(s, user, req):
            raise HTTPException(404, 'Заявка не найдена.')
        record = _link_audits(s, [line.id]).get(line.id)
        if not record:
            raise HTTPException(409, 'Эта оплата создана не привязкой списания. Исправьте её через сторно.')
        _, detail = record
        entry = s.scalar(effective_cashflows(s).where(Ledger.id == line.ledger_id))
        if (line.status != 'manual_paid' or line.request_id != req.id or not entry
                or entry.id in deleted_ledger_ids(s) or detail.get('request_id') != req.id
                or detail.get('ledger_id') != entry.id or entry.request_id != req.id
                or entry.category_id != req.category_id or entry.kind != 'out' or entry.account_id != account.id
                or entry.amount != line.amount or entry.date != line.date
                or entry.reference != 'BANK-' + line.fingerprint):
            raise HTTPException(409, 'Связь изменилась. Обновите данные.')
        if req.version != data.request_version or req.status != 'paid':
            raise HTTPException(409, 'Заявка изменилась. Обновите данные.')
        restored = get(s, Category, detail.get('before_category_id'))
        entry.request_id = None
        entry.category_id = restored.id
        req.status = 'approved'
        line.request_id = None
        line.status = 'auto_outgoing_posted'
        s.flush()
        log(s, user, 'Отмена оплаты заявки', 'request', req.id,
            f'Списание выписки отвязано, операция {entry.id} сохранена')
        log(s, user, UNLINK_ACTION, 'bank_statement_line', line.id, json.dumps({
            'batch_id': batch.id, 'request_id': req.id, 'ledger_id': entry.id,
            'category_id_before': detail.get('category_id'), 'restored_category_id': restored.id,
            'reason': data.reason}, ensure_ascii=False))
        # The request reserves money again, while the bank debit stays: show the
        # resulting availability to the director instead of hiding a shortfall.
        state = funds_state(s, account, max(today(), account.opening_date))
        return {'line_id': line.id, 'request_id': req.id, 'status': req.status, 'ledger_id': entry.id,
                'funds': {key: money(state[key]) for key in ('actual', 'reserved', 'available')}}
