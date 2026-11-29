"""«Найти оплату в выписках» from a request card, 2.40.0. Read-only.

Lists debits of confirmed statements of the request's own bank account that
still wait for review and fit the request by amount and payee. Confirmation
goes through the existing statement-line match route, which repeats every
check of a bank payment (version, payer, approval date, budget and funds)
and never creates a second expense for a line that already has an operation.
"""
from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from .bank_statement_approved_debit import debit_predates_approval, payee_candidate
from .bank_statement_models import BankStatementBatch, BankStatementLine
from .bank_statement_request_number import request_numbers
from .db import Account, PaymentRequest, unit
from .requests_api import can_view_request
from .section_access import can_edit_section
from .security import session_user
from .services import get, local_date, money

router = APIRouter()
MAX_ITEMS = 50


def _number(value):
    return f'CF-{value:05d}' if value else 'CF-?'


@router.get('/api/requests/{id}/bank-matches')
def bank_matches(id: int, request: Request):
    with unit() as s:
        user, _ = session_user(s, request, 'pay_bank')
        sections = getattr(user, '_sections', None) or {}
        if sections.get('requests') == 'hidden' or not can_edit_section(user, 'requests', 'ledger'):
            raise HTTPException(403, 'Для сопоставления нужен доступ к заявкам и операциям.')
        req = get(s, PaymentRequest, id)
        if not can_view_request(s, user, req):
            raise HTTPException(404, 'Заявка не найдена.')
        account = get(s, Account, req.account_id)
        result = {'request_id': req.id, 'request_version': req.version, 'request_status': req.status,
                  'approved_on': str(local_date(req.approved_at)) if req.approved_at else None,
                  'currency': account.currency, 'items': []}
        if req.status != 'approved' or account.kind != 'bank':
            return result
        line = BankStatementLine
        # Exactly the lines the match route accepts: a confirmed statement,
        # status review, an outgoing certain movement and no operation yet.
        rows = s.scalars(select(line).join(BankStatementBatch, BankStatementBatch.id == line.batch_id).where(
            BankStatementBatch.status == 'committed', BankStatementBatch.account_id == account.id,
            line.account_id == account.id, line.status == 'review', line.direction == 'out',
            line.uncertain.is_(False), line.include_in_daily.is_(True), line.amount == req.amount,
            line.request_id.is_(None), line.ledger_id.is_(None))
            .order_by(line.date.desc(), line.id.desc()))
        for row in rows:
            if not payee_candidate(row, req, False):
                continue
            numbers = request_numbers(row.purpose)
            result['items'].append({
                'line_id': row.id, 'batch_id': row.batch_id, 'date': str(row.date),
                'document_number': row.document_number, 'correspondent_name': row.correspondent_name,
                'correspondent_inn': row.correspondent_inn, 'purpose': row.purpose,
                'amount': money(row.amount), 'reason': row.reason,
                'date_differs': row.date != req.due_date,
                'numbers': [_number(value) for value in sorted(numbers)],
                'number_matches': numbers == {req.id},
                'number_conflict': bool(numbers) and numbers != {req.id},
                'debit_predates_approval': bool(debit_predates_approval(row, req))})
            if len(result['items']) >= MAX_ITEMS:
                break
        return result
