"""«Закрыть оплаченные по выпискам» (2.41.0): все подтверждённые выписки компании за один раз.

Банк уже списал деньги, а утверждённая заявка висит неоплаченной. Предпросмотр
обходит подтверждённые банковские выписки всей компании (без прежнего предела в
100 выписок) и делит пары на однозначные, спорные и недоступные:

* «привязка без новой операции» — списание уже учтено выпиской без заявки
  («Не распределено» или статья заявки). Правила те же, что у «Заявки, уже
  оплаченные банком» в одной выписке: новая операция не создаётся, остатки не меняются;
* «оплата по строке выписки» — строка на проверке без операции. Правило прежней
  повторной проверки: номер CF в назначении, сумма, ИНН и дата банка не раньше
  утверждения, либо сумма, ИНН и плановая дата. Это первый и единственный расход
  по заявке, а выписка должна сходиться с учётом;
* строже, чем в одной выписке: заявка с той же суммой и ИНН на другом банке
  компании той же валюты, списание, которое человек распределил как отдельный
  расход, и пара, не взаимно однозначная по всей компании, — только ручной выбор;
* «Ждут переноса операций»: списание учтено выпиской другого банка компании, а
  заявка — на банке оплаты. Такая заявка закроется после «Перенести операции на
  другой банк», если списание не раньше даты переноса. Списание старого банка до
  даты уже проведённого переноса перенос не закроет (``before_cutoff``): заявку
  возвращают на старый банк и сопоставляют там.

Предпросмотр только читает и подписан сервером. Подтверждает расчётный бухгалтер
с тем же правом, что у привязки в одной выписке. Под общей блокировкой записи
предпросмотр строится заново и сверяется с подписью; каждая строка проводится в
своей точке сохранения, оплаты ещё и в точке сохранения своей выписки, которая
откатывается целиком, если выписка перестаёт сходиться с учётом. Финансовый
директор и директор видят предпросмотр только для чтения и отвязывают ошибочную
привязку прежним действием.
"""
import hmac
import json
from collections import Counter, defaultdict
from hashlib import sha256

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictBool
from sqlalchemy import func, or_, select

from .bank_statement_request_links import EARLY
from .bank_account_move import _Journal, _flows
from .bank_statement_api import _line_data, _posting_summary, _statement, _validate_bank_binding
from .bank_statement_approved_debit import debit_predates_approval, payee_candidate
from .bank_statement_line_group import payee_inns, pays_inn
from .bank_statement_guard import accounted_line_ids, refresh_batches
from .bank_statement_identity import bank_moves
from .bank_statement_models import BankStatementBatch, BankStatementLine
from .bank_statement_reprocess_payments import classify_reprocess_payments, process_reprocess_payments
from .bank_statement_request_links import (AMBIGUOUS, LINK_ACTION, NOT_MUTUAL, OPEN_STATUSES, _active_entries,
    _blocked_requests, _candidates, _link_audits, _link_one, _number, can_link, can_unlink)
from .bank_statement_request_number import PREDATES_APPROVAL, request_numbers
from .bank_statement_unallocated import category_id as unallocated_id
from .db import Account, Audit, Category, Ledger, PaymentRequest, unit
from .request_payment_account import hidden_card_ids
from .requests_api import can_view_request
from .security import jwt_key, perms_of, session_user
from .services import (deleted_ledger_ids, effective_cashflows, local_date, log, money, participants,
    request_participant_history)

router = APIRouter()
POLICY = 'company_close_paid_v1'
COMPANY_ACTION = 'Закрыты оплаченные по выпискам'
LINK_BATCH_ACTION = 'Привязаны списания выписки к заявкам'
PAY_BATCH_ACTION = 'Закрыты заявки по строкам выписки'
ALLOCATION_ACTION = 'Распределено банковское списание'
OTHER_BANK = 'На другом банке компании есть заявка с той же суммой и ИНН.'
ALLOCATED = 'Списание распределено вручную как отдельный расход.'
# Only these leave a pair valid apart from the choice itself: a person may choose.
from . import bank_statement_features as feature_flags
ORDER_UNKNOWN = 'Дата оплаты и согласования совпадает; порядок в течение дня неизвестен.'
MANUAL_REASONS = AMBIGUOUS | {OTHER_BANK, ALLOCATED, EARLY}
NOT_RECONCILED = ('Выписка пока не сходится с учётом. Если раньше по этому счёту есть выписки с незакрытыми '
                  'списаниями, закройте их и проверьте заново, иначе сопоставьте строку вручную.')
NOT_AUTOMATIC = 'Однозначной пары нет (другая дата без номера CF или несколько совпадений): сопоставьте строку вручную.'
RECONCILE_FAILED = 'Движения сайта не согласуются с учтённой частью банковской выписки.'
CHANGED = 'Заявка или выписка изменились. Проверьте их заново.'
BEFORE_CUTOFF = ('Списание учтено выпиской старого банка до даты переноса — перенос операций его не закроет. '
                 'Финансовый директор возвращает заявку на старый банк и сопоставляет её там.')
# The texts of services.check_payer for a bank request: preview reads the journal once for every request.
PAYER_RIGHT = 'Оплату банковской заявки проводит расчётный бухгалтер.'
PAYER_PARTICIPANT = 'Автор, редакторы и согласующие заявки (в том числе в прежних кругах согласования) не проводят её оплату.'
SIGNED = ('kind', 'batch_id', 'line_id', 'ledger_id', 'request_id', 'request_version', 'status', 'reason',
          'from_category_id', 'category_id', '_fingerprint', '_entry', 'paid_before_approval', '_other_bank_ids', '_allocated')
CHUNK = 500
HISTORY_CHUNK = 300
LIMIT = 200


class Pair(BaseModel):
    model_config = ConfigDict(extra='forbid')
    line_id: StrictInt = Field(ge=1)
    request_id: StrictInt = Field(ge=1)
    documents_checked: StrictBool = False


class CloseConfirm(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    token: str = Field(pattern=r'^[0-9a-f]{64}$')
    line_ids: list[StrictInt] = Field(default_factory=list, max_length=500)
    pay_line_ids: list[StrictInt] = Field(default_factory=list, max_length=200)
    pairs: list[Pair] = Field(default_factory=list, max_length=100)
    reason: str = Field(min_length=10, max_length=1000)
    confirm: bool


class _Unreconciled(Exception):
    pass


# ---------------------------------------------------------------- small helpers

def _chunks(values, size=CHUNK):
    values = sorted(values)
    return [values[i:i + size] for i in range(0, len(values), size)]


def _is_posted(line):
    """A link candidate of the per-statement rule: a debit already posted without a request."""
    return (line.direction == 'out' and line.status == 'auto_outgoing_posted' and line.request_id is None
            and line.ledger_id is not None)


def _is_open(line):
    """A debit of the statement still waiting for review, without any operation."""
    return (line.direction == 'out' and line.status in ('review', 'reviewed') and line.request_id is None
            and line.ledger_id is None and not line.uncertain and line.include_in_daily)


def _place(batch, account):
    return {'batch_id': batch.id, 'account_id': account.id, 'account_name': account.name, 'currency': account.currency}


def _line_fields(line):
    return {'line_id': line.id, 'date': str(line.date), 'document_number': line.document_number,
            'counterparty': line.correspondent_name, 'counterparty_inn': line.correspondent_inn,
            'amount': money(line.amount)}


def _skip(batch, account, reason):
    return {**_place(batch, account), 'filename': batch.filename, 'period_from': str(batch.period_from),
            'period_to': str(batch.period_to), 'reason': reason}


def _candidate(req, names):
    return {'request_id': req.id, 'number': _number(req.id), 'request_version': req.version,
            'counterparty': req.counterparty, 'counterparty_inn': req.counterparty_inn, 'amount': money(req.amount),
            'due_date': str(req.due_date), 'category_name': names.get(req.category_id, ''),
            'approved_on': str(local_date(req.approved_at)) if req.approved_at else None}


def _blocked(row, reason):
    return {**{key: row.get(key) for key in ('kind', 'batch_id', 'account_id', 'account_name', 'currency', 'line_id',
                                             'request_id', 'number', 'date', 'document_number', 'counterparty',
                                             'counterparty_inn', 'amount')}, 'reason': reason}


def _public(row):
    return {key: value for key, value in row.items() if not key.startswith('_')}


def _batch_problem(batch, account):
    """The per-statement predicate (_batch) as a reason, so one statement never blocks the company."""
    if account.archived:
        return 'Счёт выписки в архиве.'
    if account.company_id != batch.company_id or account.currency != batch.currency:
        return 'Счёт или валюта выписки изменились. Проверьте выписку.'
    if not batch.source_ready or not batch.balance_matches or batch.declared_totals_match is not True:
        return 'Итоги выписки не сходятся с банком: закройте её строки в самой выписке.'
    return ''


# ---------------------------------------------------------------- reads, once for the company

def _candidate_batches(s):
    """Committed bank statements with a debit that an approved request of the same account may claim."""
    line, req = BankStatementLine, PaymentRequest
    same = (req.account_id == line.account_id) & (req.amount == line.amount) & (req.status == 'approved')
    posted = select(line.id).join(req, same).where(
        line.batch_id == BankStatementBatch.id, line.direction == 'out', line.status == 'auto_outgoing_posted',
        line.request_id.is_(None), line.ledger_id.is_not(None)).exists()
    review = select(line.id).join(req, same).where(
        line.batch_id == BankStatementBatch.id, line.direction == 'out', line.status.in_(('review', 'reviewed')),
        line.request_id.is_(None), line.ledger_id.is_(None), line.uncertain.is_(False),
        line.include_in_daily.is_(True)).exists()
    return list(s.execute(select(BankStatementBatch, Account).join(Account, Account.id == BankStatementBatch.account_id)
        .where(BankStatementBatch.status == 'committed', Account.kind == 'bank', or_(posted, review))
        .order_by(BankStatementBatch.period_from, BankStatementBatch.id)))


def _payer(s, user, requests):
    """services.check_payer for many bank requests from one journal read. Preview only:
    every commit row still runs check_payer itself."""
    if 'pay_bank' not in perms_of(user):
        return {req.id: PAYER_RIGHT for req in requests}
    by_id = {req.id: req for req in requests}
    result = {}
    for chunk in _chunks(by_id, HISTORY_CHUNK):
        history, _ = request_participant_history(s, chunk)
        for rid in chunk:
            # A bank request never counts its accountant check (include_check=False in check_payer).
            if user.id in participants(by_id[rid], False) | history[rid]['without_check']:
                result[rid] = PAYER_PARTICIPANT
    return result


def _context(s, user, eligible, approved, visible, names):
    """The reads of _candidates and of classify_reprocess_payments, done once for every statement."""
    lines = defaultdict(list)
    for chunk in _chunks(batch.id for batch, _ in eligible):
        for line in s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id.in_(chunk))
                              .order_by(BankStatementLine.date, BankStatementLine.line, BankStatementLine.id)):
            lines[line.batch_id].append(line)
    committed = defaultdict(list)
    for chunk in _chunks({account.id for _, account in eligible}):
        for line in s.scalars(select(BankStatementLine).join(BankStatementBatch,
                BankStatementBatch.id == BankStatementLine.batch_id).where(
                BankStatementBatch.status == 'committed', BankStatementLine.account_id.in_(chunk))):
            committed[line.account_id].append(line)
    deleted = deleted_ledger_ids(s)
    posted = [(batch, account) for batch, account in eligible if any(map(_is_posted, lines[batch.id]))]
    pay = [(batch, account) for batch, account in eligible if any(map(_is_open, lines[batch.id]))]
    # Link candidates and the posting summary of every statement with a review line read the same entries.
    summed = dict.fromkeys(posted + pay)
    entries = {}
    for chunk in _chunks({line.ledger_id for batch, _ in summed for line in lines[batch.id] if line.ledger_id is not None}):
        for entry in s.scalars(effective_cashflows(s).where(Ledger.id.in_(chunk))):
            if entry.id not in deleted:
                entries[entry.id] = entry
    accounted = {batch.id: accounted_line_ids(s, lines[batch.id], account, entries=entries, deleted=deleted)
                 for batch, account in summed}
    by_account = defaultdict(list)
    for req in approved:
        by_account[req.account_id].append(req)
    others = {account_id: [line for line in rows if line.direction == 'out' and line.include_in_daily
                           and line.request_id is None
                           and (line.status == 'auto_outgoing_posted' or line.status in OPEN_STATUSES)]
              for account_id, rows in committed.items()}
    blocked = {}
    for chunk in _chunks(req.id for req in approved):
        blocked.update(_blocked_requests(s, chunk))
    # The payer check is needed only for requests that may pair: the same amount, or named by its CF number.
    candidates = [line for batch, _ in eligible for line in lines[batch.id] if _is_posted(line) or _is_open(line)]
    amounts = {line.amount for line in candidates}
    named = {number for line in candidates for number in request_numbers(line.purpose)}
    touched = {account.id for _, account in eligible}
    relevant = [req for req in approved if req.account_id in touched and req.id in visible
                and (req.amount in amounts or req.id in named)]
    # The journal figures of every posting summary below from one ledger read (account_balance and
    # day_start_balance semantics), instead of two full ledger scans per statement.
    cards = {account.id: account for _, account in pay}
    # 2.45.0: the lines still waiting in earlier statements of a card may explain the opening of a later one —
    # from the same reads (every statement with an open or a posted debit), no query per statement.
    # Only marked statements hold waiting lines (the same population as the database path of earlier_waiting).
    from .bank_statement_carry import WaitingIndex
    from .bank_statement_guard import unreconciled_batch_ids
    waiting, marked = WaitingIndex(), unreconciled_batch_ids(s) if cards else set()
    for batch, account in summed:
        if batch.status == 'committed' and batch.source_ready and batch.id in marked:
            waiting.add(account, lines[batch.id], accounted[batch.id])
    # A line may wait in a statement that holds no debit a request could claim: read those statements too (the
    # marked ones that can hold an unaccounted line — usually one or two, never one per statement of the card).
    from .bank_statement_carry import open_batch_ids
    extra = open_batch_ids(s, marked - {batch.id for batch, _ in summed}) if cards else set()
    if extra:
        for other in s.scalars(select(BankStatementBatch).where(
                BankStatementBatch.id.in_(sorted(extra)), BankStatementBatch.status == 'committed',
                BankStatementBatch.source_ready.is_(True), BankStatementBatch.account_id.in_(sorted(cards)))
                .order_by(BankStatementBatch.id)):
            rows = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == other.id)
                                  .order_by(BankStatementLine.id)))
            waiting.add(cards[other.account_id], rows, accounted_line_ids(s, rows, cards[other.account_id]))
    ctx = {'lines': lines, 'accounted': accounted, 'entries': entries, 'requests': by_account, 'visible': visible,
           'others': others, 'blocked': blocked, 'unknown': unallocated_id(s, 'out'), 'names': names,
           'payer': _payer(s, user, relevant),
           'journal': _Journal(cards.values(), _flows(s, sorted(cards)), session=s, waiting=waiting) if cards else None}
    every = defaultdict(list)
    for chunk in _chunks({account.id for _, account in pay}):
        for req in s.scalars(select(PaymentRequest).where(PaymentRequest.account_id.in_(chunk))):
            every[req.account_id].append(req)
    days = defaultdict(set)
    for batch, account in pay:
        days[account.id] |= {line.date for line in lines[batch.id] if line.direction == 'out'}
    debits = defaultdict(set)
    for account_id, values in sorted(days.items()):
        for chunk in _chunks(values):
            for entry in s.scalars(effective_cashflows(s).where(Ledger.account_id == account_id,
                    Ledger.kind.in_(('out', 'transfer')), Ledger.date.in_(chunk))):
                debits[account_id].add((entry.date, entry.amount))
    # 2.41.3: open debits that repeat an operation recorded by hand on another bank card — one read per account.
    from .bank_statement_other_card import manual_elsewhere
    elsewhere, grouped = {}, defaultdict(list)
    for batch, account in pay:
        grouped[account.id].append((batch, account))
    for items in grouped.values():
        account = items[0][1]
        owner = next((batch.owner_inn for batch, _ in items if batch.owner_inn), '')
        elsewhere.update(manual_elsewhere(s, account, [line for batch, _ in items for line in lines[batch.id]
                                                       if _is_open(line)], user, owner_inn=owner))
    ctx['elsewhere'] = elsewhere
    return ctx, pay, {'requests': every, 'lines': committed, 'debits': debits, 'elsewhere': elsewhere}


# ---------------------------------------------------------------- rows of a payer

def _order_unknown(s, line, req):
    return bool(feature_flags.early_link_enabled(s.info.get('company_id')) and
                (not req.approved_at or line.date == local_date(req.approved_at)))


def _match_row(s, batch, account, line, reason, ctx):
    """A review line for the existing /match route (its candidates are what that route accepts)."""
    if line.status != 'review':
        return None
    numbers = request_numbers(line.purpose)
    found = [req for req in ctx['requests'].get(account.id, []) if req.id in ctx['visible']
             and req.amount == line.amount and payee_candidate(line, req, False)
             and (not numbers or numbers == {req.id}) and not debit_predates_approval(line, req)
             and not _order_unknown(s, line, req)
             and req.id not in ctx['blocked'] and req.id not in ctx['payer']]
    if not found:
        return None
    return {'kind': 'match', **_place(batch, account), **_line_fields(line), 'ledger_id': None,
            'purpose': line.purpose, 'reason': reason, 'reasons': [reason],
            'candidates': [_candidate(req, ctx['names']) for req in found]}


def _pay_rows(s, user, ctx, pay, pay_context, skipped, blocked, manual):
    """Review lines the prior reprocessing rule pays (first and only expense of the request)."""
    by_id = {req.id: req for rows in pay_context['requests'].values() for req in rows}
    rows, bindings = [], {}
    for batch, account in pay:
        source = _statement(batch)
        key = (account.id, batch.filename.lower().endswith('.xlsx'), source['account_number'], source['owner_inn'])
        if key not in bindings:
            try:
                _validate_bank_binding(s, account, batch.filename, source)
                bindings[key] = ''
            except HTTPException as exc:
                bindings[key] = str(exc.detail)
        if bindings[key]:
            skipped.append(_skip(batch, account, bindings[key]))
            continue
        lines = ctx['lines'][batch.id]
        summary = _posting_summary(s, batch, lines, account, [_line_data(line) for line in lines], scope='result',
                                   balances=ctx['journal'], accounted=ctx['accounted'][batch.id])
        decisions = classify_reprocess_payments(s, batch, lines, account, user, context=pay_context)
        choices = []
        for line in lines:
            if not _is_open(line):
                continue
            decision = decisions.get(line.id) or {}
            if decision.get('other_card'):
                # 2.41.3: the debit repeats an operation recorded by hand on another bank card of the company.
                blocked.append(_blocked({'kind': 'pay', **_place(batch, account), **_line_fields(line)}, decision['reason']))
                continue
            if decision.get('status') == 'auto_pay_candidate':
                req = by_id[decision['request_id']]
                # The planned-date key does not look at the approval; post_ledger refuses a bank date before it.
                early = line.date < local_date(req.approved_at or req.created_at)
                stop = (PREDATES_APPROVAL if early else '') or ctx['blocked'].get(req.id) or ctx['payer'].get(req.id) or '' or ('Неизвестен порядок списания и согласования' if _order_unknown(s, line, req) else '')
                if summary['partial_allowed'] or stop:
                    rows.append({'kind': 'pay', **_place(batch, account), **_line_fields(line), 'ledger_id': None,
                        'request_id': req.id, 'number': _number(req.id), 'request_version': decision['request_version'],
                        'request_counterparty': req.counterparty, 'due_date': str(req.due_date),
                        'approved_on': str(local_date(req.approved_at)) if req.approved_at else None,
                        'basis': 'cf_number' if request_numbers(line.purpose) == {req.id} else 'amount_inn_date',
                        'from_category_id': None, 'from_category_name': '', 'category_id': req.category_id,
                        'category_name': ctx['names'].get(req.category_id, ''),
                        'status': 'blocked' if stop else 'ready', 'reason': stop,
                        '_fingerprint': line.fingerprint, '_entry': None, '_line': line, '_batch': batch,
                        '_account': account})
                    continue
            if decision.get('reason') == PREDATES_APPROVAL:
                blocked.append(_blocked({'kind': 'pay', **_place(batch, account), **_line_fields(line)}, PREDATES_APPROVAL))
                continue
            row = _match_row(s, batch, account, line, NOT_AUTOMATIC if summary['partial_allowed'] else NOT_RECONCILED, ctx)
            if row:
                choices.append((line, row))
        # 2.41.3: nor is a person offered to pay it a second time.
        for line, row in choices:
            if line.id in ctx['elsewhere']:
                blocked.append(_blocked(row, ctx['elsewhere'][line.id]['reason']))
            else:
                manual.append(row)
    return rows


def _rows(s, user, eligible, approved, visible, accounts, categories, early_enabled):
    """Ready, manual and blocked rows for a payer; nothing is written."""
    manual_reasons = (MANUAL_REASONS | {ORDER_UNKNOWN}) if early_enabled else (MANUAL_REASONS - {EARLY})
    names = {c.id: c.name for c in categories}
    ctx, pay, pay_context = _context(s, user, eligible, approved, visible, names)
    approved_by_id = {req.id: req for req in approved}
    link_rows = []
    for batch, account in eligible:
        lines = {line.id: line for line in ctx['lines'][batch.id]}
        for row in _candidates(s, user, batch, account, ctx, allow_early=early_enabled):
            line = lines[row['line_id']]
            link_rows.append({**row, 'kind': 'link', **_place(batch, account),
                              'basis': 'cf_number' if request_numbers(line.purpose) == {row['request_id']} else 'amount_inn',
                              '_line': line, '_batch': batch, '_account': account})
    skipped, blocked, manual = [], [], []
    pay_rows = _pay_rows(s, user, ctx, pay, pay_context, skipped, blocked, manual)
    ready = [row for row in link_rows + pay_rows if row['status'] == 'ready']
    # Stricter than one statement: ambiguity counts every bank of the company in the same currency.
    elsewhere, twins = defaultdict(set), defaultdict(list)
    for req in approved:
        if req.counterparty_inn and req.account_id in accounts:
            key = (accounts[req.account_id].currency, req.amount, req.counterparty_inn)
            elsewhere[key].add(req.account_id)
            twins[key].append((req.account_id, req.id))
    allocated = set()
    for chunk in _chunks({str(row['ledger_id']) for row in (link_rows if early_enabled else ready) if row['kind'] == 'link'}):
        allocated |= set(s.scalars(select(Audit.entity_id).where(Audit.entity == 'ledger', Audit.entity_id.in_(chunk),
                                                                Audit.action == ALLOCATION_ACTION)))
    unclassified = {c.id for c in categories if c.activity == 'unclassified'}
    for row in ready:
        line = row['_line']
        # 2.44.0: a payment through the treasury is addressed to the payee named in its purpose.
        if any(elsewhere[(row['currency'], line.amount, inn)] - {row['account_id']} for inn in payee_inns(line)):
            row['status'], row['reason'] = 'blocked', OTHER_BANK
        elif row['kind'] == 'link' and row['from_category_id'] not in unclassified and str(row['ledger_id']) in allocated:
            # A person allocated this debit to the article as a separate expense (as in payment_guards).
            row['status'], row['reason'] = 'blocked', ALLOCATED
    # Preserve independent warnings and competing IDs for manual links.
    for row in (link_rows if early_enabled else []):
        if row['status'] == 'ready' or row['reason'] in manual_reasons:
            line = row['_line']
            row['_other_bank_ids'] = sorted({rid for inn in payee_inns(line)
                for account_id, rid in twins[(row['currency'], line.amount, inn)]
                if account_id != row['account_id']})
            row['_allocated'] = (row['from_category_id'] not in unclassified
                and str(row['ledger_id']) in allocated)
    ready = [row for row in ready if row['status'] == 'ready']
    # One-to-one across both kinds and every statement: a posted debit that is a valid link
    # candidate apart from the choice (it goes to the manual list) still claims its request, so
    # a review line of the same request is not paid in one click either.
    claims = ready + [row for row in link_rows if row['status'] != 'ready' and (row['reason'] in manual_reasons or row.get('_order_unknown'))
                      and row['request_id'] not in ctx['payer']]
    lines_used = Counter(row['line_id'] for row in claims)
    requests_used = Counter(row['request_id'] for row in claims)
    for row in ready:
        if lines_used[row['line_id']] > 1 or requests_used[row['request_id']] > 1:
            row['status'], row['reason'] = 'blocked', NOT_MUTUAL
    groups, competitors = {}, defaultdict(set)
    for row in link_rows:
        if row['status'] == 'ready':
            continue
        if row['reason'] in manual_reasons and row['request_id'] not in ctx['payer']:
            line = row['_line']
            group = groups.setdefault(row['line_id'], {'kind': 'link', **_place(row['_batch'], row['_account']),
                **_line_fields(line), 'ledger_id': row['ledger_id'], 'purpose': line.purpose, 'reason': row['reason'],
                'reasons': [], 'candidates': [], '_rows': {}, '_others': set()})
            if row['reason'] not in group['reasons']:
                group['reasons'].append(row['reason'])
            if row.get('_other_bank_ids') and OTHER_BANK not in group['reasons']:
                group['reasons'].append(OTHER_BANK)
            if row.get('_allocated') and ALLOCATED not in group['reasons']:
                group['reasons'].append(ALLOCATED)
            group['candidates'].append({**_candidate(approved_by_id[row['request_id']], names), **({'reason': row['reason'], 'paid_before_approval': row['paid_before_approval'], 'order_unknown': bool(row.get('_order_unknown'))} if early_enabled else {'reason': row['reason']})})
            group['_rows'][row['request_id']] = row
            if row['reason'] == OTHER_BANK or row.get('_other_bank_ids'):
                # The request of another bank that made the choice manual is an alternative for the journal.
                group['_others'].update(rid for inn in sorted(payee_inns(line))
                                        for account_id, rid in twins[(row['currency'], line.amount, inn)]
                                        if account_id != row['account_id'])
        else:
            if row['reason'] in manual_reasons or row.get('_order_unknown'):
                # A competitor of the same line that this payer may not pay: not offered, but still an alternative.
                competitors[row['line_id']].add(row['request_id'])
            # The payer check comes after the ambiguity reasons in _candidates; it still forbids a choice.
            blocked.append(_blocked(row, ctx['payer'].get(row['request_id'], row['reason']) if row['reason'] in manual_reasons
                                    else row['reason']))
    for line_id, group in groups.items():
        group['_others'] |= competitors[line_id]
    for row in pay_rows:
        if row['status'] == 'ready':
            continue
        match = (_match_row(s, row['_batch'], row['_account'], row['_line'], row['reason'], ctx)
                 if row['reason'] in manual_reasons else None)
        if match:
            manual.append(match)
        else:
            blocked.append(_blocked(row, row['reason']))
    manual = sorted(list(groups.values()) + manual, key=lambda row: (row['date'], row['line_id']))
    ready = sorted((row for row in link_rows + pay_rows if row['status'] == 'ready'),
                   key=lambda row: (row['date'], row['line_id']))
    return {'ready': ready, 'manual': manual, 'blocked': blocked, 'skipped': skipped,
            'signed': link_rows + pay_rows, 'unknown': ctx['unknown']}


# ---------------------------------------------------------------- stuck and linked lists

def _stuck(s, accounts, hidden, approved, visible, categories, exclude):
    """Approved requests whose bank debit is recorded by a statement of another bank of the company."""
    requests = [req for req in approved if req.id in visible and req.counterparty_inn and req.approved_at
                and req.id not in exclude and req.account_id in accounts]
    if not requests:
        return []
    by_id = {req.id: req for req in requests}
    index = defaultdict(list)
    for req in requests:
        index[(req.amount, req.counterparty_inn)].append(req)
    amounts = {req.amount for req in requests}
    line = BankStatementLine
    posted, review = [], []
    for chunk in _chunks(amounts):
        posted += list(s.execute(select(line, Ledger).join(BankStatementBatch, BankStatementBatch.id == line.batch_id)
            .join(Ledger, Ledger.id == line.ledger_id).where(
                BankStatementBatch.status == 'committed', line.status == 'auto_outgoing_posted', line.direction == 'out',
                line.request_id.is_(None), Ledger.kind == 'out', Ledger.request_id.is_(None),
                Ledger.receipt_id.is_(None), Ledger.reversal_of.is_(None), Ledger.amount.in_(chunk))
            .order_by(Ledger.date, Ledger.id)))
        review += list(s.scalars(select(line).join(BankStatementBatch, BankStatementBatch.id == line.batch_id).where(
            BankStatementBatch.status == 'committed', line.status.in_(('review', 'reviewed')), line.direction == 'out',
            line.request_id.is_(None), line.ledger_id.is_(None), line.amount.in_(chunk),
            func.lower(line.purpose).like('%cf-%')).order_by(line.date, line.id)))
    ids = [entry.id for _, entry in posted]
    gone = deleted_ledger_ids(s) if ids else set()
    reversed_ids, allocated = set(), set()
    for chunk in _chunks(ids):
        reversed_ids |= set(s.scalars(select(Ledger.reversal_of).where(Ledger.reversal_of.in_(chunk))))
        allocated |= set(s.scalars(select(Audit.entity_id).where(Audit.entity == 'ledger',
            Audit.entity_id.in_([str(i) for i in chunk]), Audit.action == ALLOCATION_ACTION)))
    unclassified = {c.id for c in categories if c.activity == 'unclassified'}
    # A debit of an old card dated before its move cutoff stays there: the move (or a repeat) never transfers it.
    cutoffs = {move.source_id: move.cutoff for move in bank_moves(s, s.info.get('company_id'))}
    found = {}

    def add(req, row, entry, kind):
        if req.id in found:
            found[req.id]['lines'] += 1
            return
        mine, theirs = accounts[req.account_id], accounts[row.account_id]
        if row.account_id in hidden and req.account_id not in hidden:
            cutoff = cutoffs.get(row.account_id)
            action = 'before_cutoff' if cutoff is not None and row.date < cutoff else 'move_operations'
        elif req.account_id in hidden and row.account_id not in hidden:
            action = 'change_bank'
        else:
            action = 'check'
        found[req.id] = {'request_id': req.id, 'number': _number(req.id), 'request_version': req.version,
            'counterparty': req.counterparty, 'counterparty_inn': req.counterparty_inn, 'amount': money(req.amount),
            'currency': mine.currency, 'due_date': str(req.due_date), 'request_account_id': mine.id,
            'request_account_name': mine.name, 'line_account_id': theirs.id, 'line_account_name': theirs.name,
            'line_id': row.id, 'batch_id': row.batch_id, 'ledger_id': entry.id if entry else None,
            'date': str(row.date), 'document_number': row.document_number, 'kind': kind, 'lines': 1, 'action': action,
            'hint': BEFORE_CUTOFF if action == 'before_cutoff' else ''}

    for row, entry in posted:
        theirs = accounts.get(entry.account_id)
        if (entry.id in gone or entry.id in reversed_ids or entry.account_id != row.account_id or theirs is None
                or theirs.kind != 'bank'):
            continue
        numbers = request_numbers(row.purpose)
        # 2.44.0: a payment through the treasury is addressed to the payee named in its purpose.
        for req in [req for inn in sorted(payee_inns(row)) for req in index.get((entry.amount, inn), ())]:
            if (req.account_id == entry.account_id or accounts[req.account_id].currency != theirs.currency
                    or entry.date < local_date(req.approved_at) or (numbers and numbers != {req.id})):
                continue
            # The same debits payment_guards treats as already recorded by a statement.
            if entry.category_id not in unclassified and (entry.category_id != req.category_id
                                                          or str(entry.id) in allocated):
                continue
            add(req, row, entry, 'posted')
    for row in review:
        numbers = request_numbers(row.purpose)
        req = by_id.get(next(iter(numbers))) if len(numbers) == 1 else None
        theirs = accounts.get(row.account_id)
        if (req is None or theirs is None or theirs.kind != 'bank' or req.account_id == row.account_id
                or accounts[req.account_id].currency != theirs.currency or req.amount != row.amount
                or not pays_inn(row, req.counterparty_inn) or row.date < local_date(req.approved_at)):
            continue
        add(req, row, None, 'review')
    return sorted(found.values(), key=lambda item: (item['date'], item['request_id']))[:LIMIT]


def _linked(s, user, accounts, names):
    """Links made here (company_wide), latest first; «Отвязать» uses the existing unlink route."""
    audits = list(s.scalars(select(Audit).where(Audit.entity == 'bank_statement_line', Audit.action == LINK_ACTION,
        Audit.detail.like('%"company_wide": true%')).order_by(Audit.id.desc()).limit(LIMIT)))
    latest = {line_id: record for line_id, record in _link_audits(
        s, {int(a.entity_id) for a in audits if a.entity_id.isdigit()}).items() if record[1].get('company_wide') is True}
    if not latest:
        return []
    lines = list(s.scalars(select(BankStatementLine).join(BankStatementBatch,
        BankStatementBatch.id == BankStatementLine.batch_id).where(BankStatementLine.id.in_(latest),
        BankStatementBatch.status == 'committed', BankStatementLine.status == 'manual_paid',
        BankStatementLine.request_id.is_not(None), BankStatementLine.ledger_id.is_not(None))))
    entries = _active_entries(s, {line.ledger_id for line in lines})
    requests = {req.id: req for req in s.scalars(select(PaymentRequest).where(
        PaymentRequest.id.in_({line.request_id for line in lines})))} if lines else {}
    allowed = can_unlink(user)
    rows = []
    for line in sorted(lines, key=lambda item: -latest[item.id][0].id):
        audit, detail = latest[line.id]
        entry, req, account = entries.get(line.ledger_id), requests.get(line.request_id), accounts.get(line.account_id)
        if (not entry or not req or not account or detail.get('request_id') != req.id
                or detail.get('ledger_id') != entry.id or entry.request_id != req.id or req.status != 'paid'
                or not can_view_request(s, user, req)):
            continue
        rows.append({'line_id': line.id, 'ledger_id': entry.id, 'request_id': req.id, 'number': _number(req.id),
            'request_version': req.version, 'batch_id': line.batch_id, 'account_name': account.name,
            'currency': account.currency, 'date': str(line.date), 'document_number': line.document_number,
            'counterparty': line.correspondent_name, 'counterparty_inn': line.correspondent_inn,
            'request_counterparty': req.counterparty, 'amount': money(line.amount),
            'before_category_name': names.get(detail.get('before_category_id'), ''),
            'manual': detail.get('manual') is True, 'linked_at': str(audit.created_at), 'can_unlink': allowed})
    return rows


# ---------------------------------------------------------------- the company preview

def _review(s, user):
    """The whole company in one read-only pass. Returns the reply and the signed rows for the commit."""
    company_id = s.info.get('company_id')
    early_enabled = feature_flags.early_link_enabled(company_id)
    linker = can_link(user)
    accounts = {account.id: account for account in s.scalars(select(Account))}
    categories = list(s.scalars(select(Category)))
    names = {c.id: c.name for c in categories}
    eligible, skipped = [], []
    for batch, account in _candidate_batches(s):
        problem = _batch_problem(batch, account)
        if problem:
            skipped.append(_skip(batch, account, problem))
        else:
            eligible.append((batch, account))
    approved = list(s.scalars(select(PaymentRequest).join(Account, Account.id == PaymentRequest.account_id).where(
        PaymentRequest.status == 'approved', Account.kind == 'bank').order_by(PaymentRequest.id)))
    visible = {req.id for req in approved if can_view_request(s, user, req)}
    rows = {'ready': [], 'manual': [], 'blocked': [], 'skipped': [], 'signed': [], 'unknown': None}
    if linker and eligible:
        rows = _rows(s, user, eligible, approved, visible, accounts, categories, early_enabled)
    skipped += rows['skipped']
    hidden = hidden_card_ids(s, accounts.values())
    stuck = _stuck(s, accounts, hidden, approved, visible, categories, {row['request_id'] for row in rows['ready']})
    linked = _linked(s, user, accounts, names)
    snapshot = {'user': user.id, 'company': s.info.get('company_id'), 'policy': POLICY, 'unallocated': rows['unknown'],
                'early_enabled': early_enabled,
        'batches': [[batch.id, batch.sha256, account.id] for batch, account in eligible],
        'skipped': sorted(item['batch_id'] for item in skipped),
        'rows': [{key: row.get(key) for key in (SIGNED + ('_order_unknown',) if early_enabled else SIGNED)} for row in rows['signed']],
        'manual': [[row['kind'], row['line_id'], [[c['request_id'], c['request_version']] for c in row['candidates']]]
                   for row in rows['manual']]}
    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    token = hmac.new(jwt_key().encode(), encoded, sha256).hexdigest()
    ready = [_public(row) for row in rows['ready']]
    manual = [_public(row) for row in rows['manual']]
    reply = {'ready': ready, 'manual': manual, 'blocked': rows['blocked'][:LIMIT], 'stuck': stuck,
             'skipped': skipped[:LIMIT], 'linked': linked,
             'counts': {'ready': len(ready), 'link': sum(row['kind'] == 'link' for row in ready),
                        'pay': sum(row['kind'] == 'pay' for row in ready), 'manual': len(manual),
                        'blocked': len(rows['blocked']), 'stuck': len(stuck), 'skipped': len(skipped),
                        'linked': len(linked), 'statements': len(eligible)},
             'can_link': linker, 'can_unlink': can_unlink(user), 'token': token}
    # The journal of a manual choice keeps every competing request and why the choice was not automatic.
    manual_pairs = {(row['line_id'], rid): {**candidate, '_alternatives': sorted((set(row['_rows']) | row['_others']) - {rid}),
                                            '_ambiguity': list(row['reasons'])}
                    for row in rows['manual'] if row['kind'] == 'link'
                    for rid, candidate in row['_rows'].items()}
    private = {'link': {row['line_id']: row for row in rows['ready'] if row['kind'] == 'link'},
               'pay': {row['line_id']: row for row in rows['ready'] if row['kind'] == 'pay'},
               'manual': manual_pairs}
    return reply, private


@router.post('/api/bank-statements/request-links/company/preview')
def preview_company(request: Request):
    with unit() as s:
        user, _ = session_user(s, request, ('pay_bank', 'write'))
        reply, _ = _review(s, user)
        return reply


# ---------------------------------------------------------------- the commit

def _closing_matches(s, batch, lines, account):
    """A debit paid by its statement keeps the equation true; otherwise the whole statement rolls back."""
    return _posting_summary(s, batch, lines, account, [_line_data(line) for line in lines], scope='result')['closing_matches']


def _short_book(s, batch, account, detail):
    """2.45.0: a payment refused for book money while a receipt of an earlier statement still waits names that
    cause (the bank has paid; «пополните счёт» would be wrong)."""
    from .bank_statement_api import SHORT_BOOK_REASON
    from .bank_statement_carry import opening_carry
    if str(detail).startswith('Недостаточно фактических средств') and (opening_carry(s, batch, account) or 0) > 0:
        return SHORT_BOOK_REASON
    return detail


def _failed(row, reason):
    return {'line_id': row['line_id'], 'request_id': row['request_id'], 'number': row['number'], 'reason': str(reason)}


@router.post('/api/bank-statements/request-links/company/commit')
def commit_company(data: CloseConfirm, request: Request):
    if not data.confirm:
        raise HTTPException(422, 'Подтвердите закрытие оплаченных заявок.')
    pair_lines = [pair.line_id for pair in data.pairs]
    chosen = data.line_ids + data.pay_line_ids + pair_lines
    if not chosen:
        raise HTTPException(422, 'Выберите строки для закрытия.')
    if len(set(chosen)) != len(chosen):
        raise HTTPException(422, 'В выборе повторяются строки.')
    if len({pair.request_id for pair in data.pairs}) != len(data.pairs):
        raise HTTPException(422, 'Одна заявка выбрана для нескольких строк.')
    with unit(True) as s:
        user, _ = session_user(s, request, 'pay_bank')
        if not can_link(user):
            raise HTTPException(403, 'Закрывает оплаченные заявки расчётный бухгалтер с доступом к заявкам и операциям.')
        reply, private = _review(s, user)
        if not hmac.compare_digest(data.token, reply['token']):
            raise HTTPException(409, 'Выписки или заявки изменились. Проверьте заново.')
        if not set(data.line_ids) <= set(private['link']) or not set(data.pay_line_ids) <= set(private['pay']):
            raise HTTPException(409, 'Выбранная строка недоступна для закрытия. Проверьте заново.')
        if any((pair.line_id, pair.request_id) not in private['manual'] for pair in data.pairs):
            raise HTTPException(409, 'Ручной выбор доступен только для спорной строки. Проверьте заново.')
        if any(any(private['manual'][(pair.line_id, pair.request_id)].get(key) for key in ('paid_before_approval', '_order_unknown')) and not pair.documents_checked for pair in data.pairs):
            raise HTTPException(422, 'Подтвердите сверку документов для выбранной пары.')
        links = ([dict(private['link'][line_id], _manual=False) for line_id in data.line_ids]
                 + [dict(private['manual'][(pair.line_id, pair.request_id)], _manual=True) for pair in data.pairs])
        pays = [private['pay'][line_id] for line_id in data.pay_line_ids]
        requests = [row['request_id'] for row in links + pays]
        if len(set(requests)) != len(requests):
            raise HTTPException(422, 'Одна заявка выбрана для нескольких строк.')
        items, failed = [], []
        by_batch = defaultdict(lambda: {'linked': [], 'failed': []})
        for row in sorted(links, key=lambda item: (item['date'], item['line_id'])):
            extra = {'company_wide': True, 'manual': row['_manual']}
            if row['_manual']:
                extra['alternatives'] = row['_alternatives']
                extra['ambiguity'] = row['_ambiguity']
                if row.get('paid_before_approval'):
                    extra.update({'paid_before_approval': True, 'documents_checked': True})
                if row.get('_order_unknown'):
                    extra.update({'order_unknown': True, 'paid_before_approval': bool(row.get('paid_before_approval')), 'documents_checked': True})
            try:
                with s.begin_nested():
                    done = _link_one(s, user, row, row['_batch'], row['_account'], data.reason, extra)
                items.append({**done, 'kind': 'link', 'manual': row['_manual']})
                by_batch[row['batch_id']]['linked'].append(row['request_id'])
            except HTTPException as exc:
                failed.append(_failed(row, exc.detail))
                by_batch[row['batch_id']]['failed'].append(row['request_id'])
        for batch_id, result in sorted(by_batch.items()):
            log(s, user, LINK_BATCH_ACTION, 'bank_statement', batch_id, json.dumps(
                {**result, 'reason': data.reason, 'company_wide': True}, ensure_ascii=False))
        groups = defaultdict(list)
        for row in pays:
            groups[row['batch_id']].append(row)
        since = {}
        for batch_id in sorted(groups, key=lambda key: (groups[key][0]['_batch'].period_from, key)):
            batch, account = groups[batch_id][0]['_batch'], groups[batch_id][0]['_account']
            lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch.id)
                                   .order_by(BankStatementLine.line, BankStatementLine.id)))
            done, lost = [], []
            try:
                with s.begin_nested():
                    for row in sorted(groups[batch_id], key=lambda item: (item['date'], item['line_id'])):
                        shown = {'status': 'auto_pay_candidate', 'request_id': row['request_id'],
                                 'request_version': row['request_version']}
                        try:
                            with s.begin_nested():
                                # Fresh classification and post_ledger: payer, budget, funds and duplicate checks.
                                if process_reprocess_payments(s, batch, lines, account, user, {row['line_id']: shown}) != 1:
                                    raise HTTPException(409, CHANGED)
                            done.append(row)
                        except HTTPException as exc:
                            lost.append(_failed(row, _short_book(s, batch, account, exc.detail)))
                    if done and not _closing_matches(s, batch, lines, account):
                        raise _Unreconciled()
            except _Unreconciled:
                lost += [_failed(row, RECONCILE_FAILED) for row in done]
                done = []
            failed += lost
            items += [{'line_id': row['line_id'], 'request_id': row['request_id'], 'number': row['number'],
                       'kind': 'pay', 'manual': False} for row in done]
            if done:
                first = min(row['_line'].date for row in done)
                since[account.id] = min(since.get(account.id, first), first)
            log(s, user, PAY_BATCH_ACTION, 'bank_statement', batch.id, json.dumps(
                {'paid': [row['request_id'] for row in done], 'failed': [item['request_id'] for item in lost],
                 'reason': data.reason, 'company_wide': True}, ensure_ascii=False))
        for account_id in sorted(since):
            # A new bank debit changes this and every later statement opening of the account.
            refresh_batches(s, user, {account_id}, since[account_id])
        linked = sum(item['kind'] == 'link' and not item['manual'] for item in items)
        manual_linked = sum(item['kind'] == 'link' and item['manual'] for item in items)
        paid = sum(item['kind'] == 'pay' for item in items)
        log(s, user, COMPANY_ACTION, 'bank_statement', 'company', json.dumps({
            'linked': [item['request_id'] for item in items if item['kind'] == 'link' and not item['manual']],
            'manual_linked': [item['request_id'] for item in items if item['kind'] == 'link' and item['manual']],
            'paid': [item['request_id'] for item in items if item['kind'] == 'pay'],
            'failed': [item['request_id'] for item in failed], 'reason': data.reason}, ensure_ascii=False))
        return {'linked': linked, 'paid': paid, 'manual_linked': manual_linked, 'failed': failed, 'items': items}
