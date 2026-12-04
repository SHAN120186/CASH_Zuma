"""2.47.0: a request is closed automatically when it is approved and the bank has already paid it.

Owner's decision of 04.12.2026: «расход — заявки пусть сами автоматом закроются». When the last approval of a
bank request is given and a confirmed bank statement already shows its payment, the request becomes «оплачена»
at once, with the bank date — no accountant step:

* the debit waits on review → the payment is recorded from the bank line (date and document of the bank);
* the debit was posted «На разбор» (article «Не распределено», untouched) → that operation becomes the request's
  payment (no second expense).

Only an unambiguous pair is closed: exactly one such bank line for the request and exactly one open approved
request for that line (same card, same amount, same payee INN — the treasury purpose INN included); the line names
no other request; the request has no currency plan, conversion, split or cash withdrawal. Anything else stays as
before for a person. The bank already moved the money, so this records a bank fact, not a payment decision: the
approver is not acting as the payer, and the rule «the approver does not pay» is not touched for manual payments.
Budget, closed periods and the other checks of a statement payment apply as usual; a refusal leaves everything as
it was (savepoint).
"""
import json
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import select

from .bank_statement_models import BankStatementBatch, BankStatementLine
from .db import Account, Ledger, PaymentRequest
from .services import enforce_payment_budget, get, local_date, log, money, post_ledger

ACTION = 'Заявка закрыта автоматически: банк уже оплатил'
OPEN_STATUSES = ('review', 'reviewed')


def _candidates(s, req, account):
    from .bank_statement_line_group import pays_inn
    from .bank_statement_request_number import REQUEST_ID
    from .bank_statement_suspense import suspense_entry
    rows = s.execute(select(BankStatementLine, BankStatementBatch).join(
        BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status == 'committed', BankStatementBatch.source_ready.is_(True),
            BankStatementLine.account_id == account.id, BankStatementLine.company_id == account.company_id,
            BankStatementLine.direction == 'out', BankStatementLine.amount == req.amount,
            BankStatementLine.request_id.is_(None), BankStatementLine.include_in_daily.is_(True),
            BankStatementLine.uncertain.is_(False),
            BankStatementLine.status.in_(OPEN_STATUSES + ('auto_outgoing_posted',))))
    result = []
    for line, batch in rows:
        if not pays_inn(line, req.counterparty_inn):
            continue
        named = {int(value) for value in REQUEST_ID.findall(line.purpose or '')}
        if named and named != {req.id}:
            continue
        if line.status in OPEN_STATUSES:
            if line.ledger_id is None and line.classification in ('', 'unresolved'):
                result.append((line, batch, None))
        else:
            entry = suspense_entry(s, line)
            if entry is not None:
                result.append((line, batch, entry))
    return result


def _rivals(s, req, line):
    """Other open approved requests the same bank line could pay."""
    from .bank_statement_line_group import pays_inn
    others = s.scalars(select(PaymentRequest).where(
        PaymentRequest.id != req.id, PaymentRequest.account_id == req.account_id,
        PaymentRequest.amount == req.amount, PaymentRequest.status == 'approved'))
    return [other for other in others if other.counterparty_inn and pays_inn(line, other.counterparty_inn)]


def auto_close_by_statement(s, user, req):
    """Close `req` (just approved) from a confirmed bank statement when the pair is unambiguous. Returns a short
    result dict or None. Never raises: a refusal is rolled back and the request stays approved."""
    if req.status != 'approved' or not req.counterparty_inn:
        return None
    account = s.get(Account, req.account_id)
    if account is None or account.kind != 'bank' or account.archived:
        return None
    if s.scalar(select(Ledger.id).where(Ledger.request_id == req.id).limit(1)):
        return None
    from .bank_statement_request_links import _blocked_requests
    if _blocked_requests(s, [req.id]).get(req.id):
        return None
    found = _candidates(s, req, account)
    if len(found) != 1:
        return None
    line, batch, entry = found[0]
    if _rivals(s, req, line):
        return None
    try:
        with s.begin_nested():
            if entry is None:
                op = SimpleNamespace(account_id=account.id, to_account_id=None, category_id=req.category_id,
                    kind='out', amount=money(line.amount), date=line.date, counterparty=req.counterparty,
                    reference='BANK-' + line.fingerprint,
                    note='Банковская выписка, документ ' + line.document_number + ' (заявка закрыта при утверждении)',
                    request_id=req.id, request_version=req.version, receipt_id=None)
                early = line.date < local_date(req.approved_at)
                entry = post_ledger(s, user, op, bank_statement_fact=True, bank_auto_close=True,
                                    recognized_debit=line if early else None)
                line.ledger_id = entry.id
                line.status = 'auto_paid'
            else:
                if entry.category_id != req.category_id:
                    enforce_payment_budget(s, req, account, entry.date)
                entry.request_id = req.id
                entry.category_id = req.category_id
                req.status = 'paid'
                line.status = 'manual_paid'
            line.request_id = req.id
            line.reason = ''
            s.flush()
            from .bank_statement_guard import settle_marks
            settle_marks(s, user, account.id, line.date)
            detail = {'line_id': line.id, 'batch_id': batch.id, 'ledger_id': entry.id, 'bank_date': str(line.date),
                      'document': line.document_number, 'amount': money(line.amount), 'currency': account.currency}
            log(s, user, ACTION, 'request', req.id, json.dumps(detail, ensure_ascii=False))
            log(s, user, ACTION, 'bank_statement_line', line.id, json.dumps({**detail, 'request_id': req.id},
                                                                             ensure_ascii=False))
    except HTTPException as exc:
        log(s, user, 'Заявка не закрыта автоматически', 'request', req.id,
            json.dumps({'line_id': line.id, 'reason': str(exc.detail)[:300]}, ensure_ascii=False))
        return None
    return {'line_id': line.id, 'ledger_id': entry.id, 'bank_date': str(line.date), 'batch_id': batch.id}
