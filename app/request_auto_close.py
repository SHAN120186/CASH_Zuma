"""2.47.0: a request is closed automatically when it is approved and the bank has already paid it.

Owner's decision of 04.12.2026: «расход — заявки пусть сами автоматом закроются». Since 2.44.0 a confirmed bank
statement posts every debit; one nobody could name goes «На разбор» (article «Не распределено»). A debit whose payee
has a request still on approval waits on review instead («Похожая заявка требует проверки перед списанием»). When
the last approval of a bank request is given and exactly one such debit is its payment, the request is closed at
once with the bank date:

* a «На разбор» debit is linked — the same link as «Заявки, уже оплаченные банком»: no new operation, no change of
  any balance; the debit gains the request and its article, the line becomes ``manual_paid``; «Отвязать» undoes it;
* a debit waiting on review only for this similar request is posted as the request's payment from the bank line
  (as «Найти заявку для сопоставления» does: a bank date before the approval passes the same strict check of an
  early debit), the line becomes ``auto_paid``, and the statement must still agree with the book.

Only a sure pair is linked; anything else stays for a person, as before:

* the debit is a «На разбор» row nobody touched (no article, request or receipt), or a line on review whose only
  doubt is the similar request; of a confirmed statement whose totals are verified; not a payment to the company
  itself (its INN or its own account); the bank paid after the request was created (an old debit never closes a
  new request: a regular payee is paid the same amount again and again);
* the payee INN is the request's (for an early debit only the direct INN counts). Without an INN only an
  existing unallocated debit with independent document evidence can be linked. The purpose names no other request;
* exactly one bank line of the card fits the request (open review lines count too), and no other request fits the
  line: approved, on approval or returned, or paid without a bank line proving that payment;
* nobody recorded the same amount on that day by hand (this card or another card of the company);
* the request has no payment, currency plan, conversion, split or cash withdrawal.

Debits on review for any other doubt (a repeat, a manual operation, a document) are never posted here.
The bank already moved the money, so linking records a bank fact, not a payment decision: the approver is not acting
as the payer (services.check_payer, only for this request and only inside this step). The budget check of the link
applies; a refusal leaves everything as it was (savepoint) and the request stays approved.
"""
import json

from fastapi import HTTPException
from sqlalchemy import select

from .bank_statement_models import BankStatementBatch, BankStatementLine
from .db import Account, Ledger, PaymentRequest
from .services import deleted_ledger_ids, effective_cashflows, local_date, log, money, route_complete

ACTION = 'Заявка закрыта автоматически: банк уже оплатил'
SKIPPED = 'Заявка не закрыта автоматически'
REASON = 'Заявка утверждена, а банк уже оплатил её: списание «На разбор» привязано автоматически.'
SIMILAR = 'Похожая заявка требует проверки перед списанием.'
WAITING = ('review', 'reviewed', 'ambiguous_duplicate')
PAID_PROOF = ('auto_paid', 'paid_match', 'manual_paid', 'manual_match', 'historical_request_paid')
RIVAL_STATUSES = ('pending', 'returned', 'approved')


def _lines(s, req, account):
    """Without an INN count every unlinked candidate of that amount before looking at documents."""
    from .bank_statement_line_group import pays_inn
    rows = s.execute(select(BankStatementLine, BankStatementBatch).join(
        BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status == 'committed', BankStatementLine.account_id == account.id,
            BankStatementLine.direction == 'out', BankStatementLine.amount == req.amount,
            BankStatementLine.request_id.is_(None), BankStatementLine.include_in_daily.is_(True),
            BankStatementLine.status.in_(WAITING + ('auto_outgoing_posted',))))
    return [(line, batch) for line, batch in rows if not req.counterparty_inn or pays_inn(line, req.counterparty_inn)]


def _own(s, batch, line, req):
    """A debit to the company itself (its INN or one of its statement accounts) is not a supplier payment."""
    if batch.owner_inn and batch.owner_inn in (line.correspondent_inn, req.counterparty_inn):
        return True
    return bool(line.correspondent_account and s.scalar(select(BankStatementBatch.id).where(
        BankStatementBatch.company_id == batch.company_id, BankStatementBatch.status.in_(('preview', 'committed')),
        BankStatementBatch.account_number == line.correspondent_account).limit(1)))


def _rivals(s, req, line):
    """Other requests the same debit could pay: open ones, and paid ones whose payment no bank line proves."""
    from .bank_statement_line_group import grouped_operations, pays_inn
    others = [other for other in s.scalars(select(PaymentRequest).where(
        PaymentRequest.id != req.id, PaymentRequest.account_id == req.account_id,
        PaymentRequest.amount == req.amount, PaymentRequest.status.in_(RIVAL_STATUSES + ('paid',))))
        if not req.counterparty_inn or pays_inn(line, other.counterparty_inn)]
    paid = [other.id for other in others if other.status == 'paid']
    proven = set()
    if paid:
        proven = set(s.scalars(select(BankStatementLine.request_id).join(
            BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
                BankStatementBatch.status == 'committed', BankStatementLine.request_id.in_(paid),
                BankStatementLine.status.in_(PAID_PROOF))))
        proven |= grouped_operations(s)[1]
    return [other for other in others if other.status != 'paid' or other.id not in proven]


def _manual_same_day(s, account, line, entry):
    """An operation recorded by hand with the same amount on that day, on this card or another bank card of the
    company in the same currency: the debit may be its bank side, a person decides."""
    cards = list(s.scalars(select(Account.id).where(Account.company_id == account.company_id,
                                                     Account.kind == 'bank', Account.currency == account.currency)))
    deleted = deleted_ledger_ids(s)
    for other in s.scalars(effective_cashflows(s).where(
            Ledger.account_id.in_(cards), Ledger.kind.in_(('out', 'transfer')), Ledger.amount == line.amount,
            Ledger.date == line.date, Ledger.id != (entry.id if entry is not None else 0))):
        if other.id not in deleted and not (other.reference or '').startswith('BANK-'):
            return True
    return False


def _pair(s, req, account):
    """Find a unique debit and keep its supporting document in the audit of the link."""
    from .bank_statement_request_number import request_numbers
    from .bank_statement_suspense import suspense_entry
    found = _lines(s, req, account)
    if len(found) != 1:
        return None
    line, batch = found[0]
    from .bank_statement_features import early_link_enabled
    # Earlier facts need document review; a same-day order is unknown.
    if early_link_enabled(account.company_id) and line.date <= local_date(req.approved_at):
        return None

    if line.uncertain or line.occurrence != 1 or line.date < local_date(req.created_at):
        return None
    if not (batch.source_ready and batch.balance_matches and batch.declared_totals_match is True
            and batch.opening + batch.credit_total - batch.debit_total == batch.closing):
        return None
    if line.status == 'auto_outgoing_posted':
        entry = suspense_entry(s, line)
        if entry is None:
            return None
    elif (line.status == 'review' and line.ledger_id is None and line.classification == ''
          and line.reason == SIMILAR):
        entry = None
    else:
        return None
    numbers = request_numbers(line.purpose)
    if numbers and numbers != {req.id}:
        return None
    early = line.date < local_date(req.approved_at)
    if req.counterparty_inn and early and line.correspondent_inn != req.counterparty_inn:
        return None
    if _own(s, batch, line, req) or _rivals(s, req, line) or _manual_same_day(s, account, line, entry):
        return None
    evidence = {}
    if not req.counterparty_inn:
        from .bank_statement_api import _fingerprint, _line_data
        from .bank_statement_suspense import release_blocks
        from .request_payment_evidence import document_evidence
        if (entry is None or not line.document_number or not batch.owner_inn
                or batch.company_id != account.company_id or line.company_id != account.company_id
                or batch.account_id != account.id or batch.currency != account.currency
                or not batch.period_from <= line.date <= batch.period_to
                or not account.opening_date <= line.date <= local_date(req.approved_at)
                or _fingerprint(batch.account_number, _line_data(line)) != line.fingerprint
                or release_blocks(s, [(line, entry)])):
            return None
        evidence = document_evidence(s, req, line, batch)
        if not evidence:
            return None
    return line, batch, entry, evidence


class _Unreconciled(Exception):
    pass


def _post(s, user, req, line, batch, account):
    """The payment of the request from its bank line (the line waited on review: nothing is posted for it yet)."""
    from types import SimpleNamespace
    from .bank_statement_approved_debit import check_early_debit
    from .bank_statement_close_paid import _closing_matches
    from .services import post_ledger
    early = line.date < local_date(req.approved_at)
    if early:
        check_early_debit(s, line, req, line.date)
    op = SimpleNamespace(account_id=account.id, to_account_id=None, category_id=req.category_id, kind='out',
                         amount=money(line.amount), date=line.date, counterparty=req.counterparty,
                         reference='BANK-' + line.fingerprint,
                         note='Банковская выписка, документ ' + (line.document_number or '') + ' (заявка закрыта при утверждении)',
                         request_id=req.id, request_version=req.version, receipt_id=None)
    entry = post_ledger(s, user, op, bank_statement_fact=True, recognized_debit=line if early else None)
    line.ledger_id = entry.id
    line.request_id = req.id
    line.status = 'auto_paid'
    line.reason = ''
    s.flush()
    lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch.id)
                           .order_by(BankStatementLine.line, BankStatementLine.id)))
    if not _closing_matches(s, batch, lines, account):
        raise _Unreconciled()
    return entry


def auto_close_by_statement(s, user, req):
    """Link `req` (just approved) to the bank debit that already paid it, when the pair is sure. Returns a short
    result dict or None. Never raises: a refusal is rolled back and the request stays approved."""
    if req.status != 'approved' or req.approved_at is None or not route_complete(req):
        return None
    account = s.get(Account, req.account_id)
    if account is None or account.kind != 'bank' or account.archived:
        return None
    from .bank_statement_request_links import _blocked_requests, _link_one, _number
    pair = _pair(s, req, account)
    if pair is None or _blocked_requests(s, [req.id]).get(req.id):
        return None
    line, batch, entry, evidence = pair
    s.info['bank_auto_close'] = req.id
    try:
        with s.begin_nested():
            if entry is not None:
                _link_one(s, user, {'request_id': req.id, 'ledger_id': entry.id, 'line_id': line.id,
                                    'request_version': req.version, 'number': _number(req.id)},
                          batch, account, REASON, {'auto_on_approval': True, **evidence})
            else:
                entry = _post(s, user, req, line, batch, account)
            log(s, user, ACTION, 'request', req.id, json.dumps({
                'line_id': line.id, 'batch_id': batch.id, 'ledger_id': entry.id, 'bank_date': str(line.date),
                'document': line.document_number, 'amount': money(line.amount), 'currency': account.currency, **evidence},
                ensure_ascii=False))
    except (HTTPException, _Unreconciled) as exc:
        detail = getattr(exc, 'detail', 'Выписка перестала бы сходиться с учётом.')
        log(s, user, SKIPPED, 'request', req.id,
            json.dumps({'line_id': line.id, 'reason': str(detail)[:300]}, ensure_ascii=False))
        return None
    finally:
        s.info.pop('bank_auto_close', None)
    if line.status == 'auto_paid':
        from .bank_statement_guard import refresh_batches
        # A new bank debit in the book changes this and every later statement opening of the card.
        refresh_batches(s, user, {account.id}, line.date)
    return {'line_id': line.id, 'ledger_id': entry.id, 'bank_date': str(line.date), 'batch_id': batch.id}
