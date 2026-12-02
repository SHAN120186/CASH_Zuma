"""Reconsider exact approved-request payments in an already confirmed statement.

This module never grants write or payment rights. Preview is read-only. The
caller must check the preview token and call the processor inside the shared
write transaction and the *whole-statement* reconciliation savepoint.
"""
from collections import Counter
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import select

from .bank_statement_line_group import payee_inns, pays_inn
from .bank_statement_models import BankStatementBatch, BankStatementLine
from .bank_statement_request_number import (REQUEST_ID, PREDATES_APPROVAL, named_before_approval,
    number_matches, request_numbers)
from .db import Ledger, PaymentRequest
from .requests_api import can_view_request
from .section_access import can_edit_section
from .security import perms_of
from .services import effective_cashflows, get, local_date, money, post_ledger


def classify_reprocess_payments(s, batch, lines, account, user, context=None):
    """Find only uniquely matched still-approved requests; never mutate ORM rows.

    ``context`` (2.41.0, company-wide preview) holds the same reads prefetched
    per account: ``requests`` {account_id: all its requests}, ``lines``
    {account_id: lines of its committed statements} and ``debits``
    {account_id: {(date, amount)} of active out/transfer rows on the days of
    the statements being classified}. Its requests are looked up by amount and
    INN, which every pair requires anyway. The rules are the same without it.
    """
    if (batch.status != 'committed' or not batch.source_ready or batch.account_id != account.id
            or batch.company_id != account.company_id or account.archived or account.kind != 'bank'
            or account.currency != batch.currency or 'pay_bank' not in perms_of(user)
            or not can_edit_section(user, 'requests', 'ledger')):
        return {}
    sections = getattr(user, '_sections', None)
    if sections is not None and sections.get('requests') == 'hidden':
        return {}
    if context is None:
        requests = list(s.scalars(select(PaymentRequest).where(PaymentRequest.account_id == account.id)))
        days = {line.date for line in lines if line.direction == 'out'}
        debits = [(entry.date, entry.amount) for entry in s.scalars(effective_cashflows(s).where(
            Ledger.account_id == account.id, Ledger.kind.in_(('out', 'transfer')), Ledger.date.in_(days)))] if days else []
        previous = list(s.scalars(select(BankStatementLine).join(BankStatementBatch,
            BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status == 'committed', BankStatementLine.account_id == account.id,
            BankStatementLine.batch_id != batch.id)))
    else:
        requests = context['requests'].get(account.id, [])
        debits = context['debits'].get(account.id, set())
        previous = [other for other in context['lines'].get(account.id, []) if other.batch_id != batch.id]
    # Every pair (and every debit named before approval) needs the request's amount and payee INN: look them up
    # by that key instead of comparing every line with every request of the account.
    index = {}
    for req in requests:
        index.setdefault((req.amount, req.counterparty_inn), []).append(req)
    old_request_ids = {other.request_id for other in previous if other.request_id is not None}
    old_request_ids.update(line.request_id for line in lines if line.request_id is not None)
    all_lines = list(lines) + previous

    def pool(line):
        # 2.44.0: a payment through the treasury is addressed to the payee named in its purpose.
        return [req for inn in sorted(payee_inns(line)) for req in index.get((line.amount, inn), ())]
    # All statuses, including hidden and already associated records, count
    # towards ambiguity, just as on the first statement import. The CF key
    # (2.40.0) adds approved requests named alone in the purpose, paid by the
    # bank not earlier than approval; a debit naming one before its approval
    # is never a candidate but still makes another line for it ambiguous.
    pairs = {line.id: [req for req in pool(line) if line.direction == 'out'
             and pays_inn(line, req.counterparty_inn) and req.amount == line.amount
             and (req.due_date == line.date or number_matches(line, req))] for line in all_lines}
    reverse = Counter(req.id for values in pairs.values() for req in values)
    reverse.update(req.id for line in all_lines for req in pool(line) if named_before_approval(line, req))
    by_id = {req.id: req for req in requests}
    fingerprints = Counter(line.fingerprint for line in all_lines)
    result = {}
    for line in lines:
        if (line.batch_id != batch.id or line.company_id != batch.company_id or
                line.account_id != account.id or line.direction != 'out' or
                line.status not in ('review', 'reviewed') or line.classification not in ('', 'unresolved') or
                line.uncertain or not line.include_in_daily or line.request_id is not None or line.ledger_id is not None or
                fingerprints[line.fingerprint] != 1 or (line.date, line.amount) in debits):
            continue
        choices = pairs[line.id]
        if len(choices) != 1 or reverse[choices[0].id] != 1:
            numbers = request_numbers(line.purpose)
            named = by_id.get(next(iter(numbers))) if len(numbers) == 1 else None
            if (not choices and named is not None and named_before_approval(line, named)
                    and can_view_request(s, user, named)):
                result[line.id] = {'status': 'review', 'reason': PREDATES_APPROVAL}
            continue
        req = choices[0]
        bank_ids = {int(value) for value in REQUEST_ID.findall(line.purpose or '')}
        if (len(bank_ids) > 1 or bank_ids and req.id not in bank_ids or req.status != 'approved' or
                req.id in old_request_ids or not can_view_request(s, user, req)):
            continue
        # 2.44.0: the bank paid before the approval — never a payment the program makes by itself (the payment
        # would be refused); the debit is posted «На разбор» and a person matches it with the evidence.
        if line.date < local_date(req.approved_at or req.created_at):
            result[line.id] = {'status': 'review', 'reason': PREDATES_APPROVAL}
            continue
        result[line.id] = {'status': 'auto_pay_candidate', 'reason': '',
                           'request_id': req.id, 'request_version': req.version}
    # 2.41.3: a debit already recorded by hand on another bank card of the company is not paid a second time.
    # The pairing with manual rows is one to one among all open debits of the statement.
    paying = [line for line in lines if result.get(line.id, {}).get('status') == 'auto_pay_candidate']
    if paying:
        if context is not None and 'elsewhere' in context:
            found = {line.id: context['elsewhere'][line.id] for line in paying if line.id in context['elsewhere']}
        else:
            from .bank_statement_other_card import manual_elsewhere
            debits = [line for line in lines if line.direction == 'out' and line.ledger_id is None
                      and line.request_id is None and line.status in ('review', 'reviewed')]
            found = manual_elsewhere(s, account, debits, user, owner_inn=batch.owner_inn)
            found = {line.id: found[line.id] for line in paying if line.id in found}
        for line_id, item in found.items():
            result[line_id] = {'status': 'review', 'reason': item['reason'], 'other_card': True,
                               'other_card_reason': item['stored']}
    return result


def process_reprocess_payments(s, batch, lines, account, user, approved):
    """Post only candidates shown in the signed preview; caller owns savepoint."""
    count = 0
    for line in sorted(lines, key=lambda row: (row.date, row.line, row.id)):
        shown = approved.get(line.id, {})
        if shown.get('status') != 'auto_pay_candidate':
            continue
        fresh = classify_reprocess_payments(s, batch, lines, account, user).get(line.id)
        if not fresh or any(fresh.get(key) != shown.get(key)
                            for key in ('status', 'request_id', 'request_version')):
            raise HTTPException(409, 'Заявка или выписка изменились. Проверьте их заново.')
        req = get(s, PaymentRequest, fresh['request_id'])
        op = SimpleNamespace(account_id=account.id, to_account_id=None, category_id=req.category_id,
            kind='out', amount=money(line.amount), date=line.date, counterparty=req.counterparty,
            reference='BANK-' + line.fingerprint, note='Банковская выписка, документ ' + line.document_number,
            request_id=req.id, request_version=fresh['request_version'], receipt_id=None)
        entry = post_ledger(s, user, op, bank_statement_fact=True)
        line.request_id = req.id; line.ledger_id = entry.id; line.status = 'auto_paid'; line.reason = ''
        s.flush()
        count += 1
    return count
