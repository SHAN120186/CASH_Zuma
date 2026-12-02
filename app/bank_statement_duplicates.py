"""Manual, audited linking of a possible repeat to an earlier bank event.

No journal entry is created. Fingerprint alone is not sufficient: the user must
select an earlier confirmed row with an active matching ledger entry, preview
it and explicitly confirm with an explanation. Company scoping is mandatory.
"""
import hmac
import json
from hashlib import sha256

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .bank_statement_models import BankStatementBatch, BankStatementLine
from .db import Account, Ledger, now, unit
from .security import jwt_key, session_user
from .bank_statement_permissions import require_existing_bank_fact_link
from .services import deleted_ledger_ids, effective_cashflows, get, log, money
from .bank_statement_cash_funding import MATCHED as FUNDING_MATCHED, binding as funding_binding, accounted_funding_line_ids
from .bank_statement_line_group import accounted_group_line_ids, group_binding, repeat_binding, repeat_note

router = APIRouter()
LINKED = frozenset({'auto_paid', 'paid_match', 'manual_paid', 'manual_match',
                    'auto_income_posted', 'income_matched', 'auto_fee_posted', 'fee_matched',
                    'auto_interest_posted', 'interest_matched', 'other_matched', 'auto_outgoing_posted', 'manual_transfer_match',
                    'historical_transfer_posted', 'historical_request_paid', 'manual_distinct_income', FUNDING_MATCHED})


class DuplicateResolution(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    prior_line_id: int = Field(ge=1)
    token: str = Field(pattern=r'^[0-9a-f]{64}$')
    reason: str = Field(min_length=10, max_length=1000)
    confirm: bool


def _reviewer(s, request):
    """Link existing evidence; this grants no request payment or approval right."""
    user, _ = session_user(s, request)
    require_existing_bank_fact_link(user, 'Для разрешения повтора нужен доступ к изменению операций.')
    return user


def _target(s, line_id):
    line = get(s, BankStatementLine, line_id)
    batch = get(s, BankStatementBatch, line.batch_id)
    account = get(s, Account, line.account_id)
    if (batch.status != 'committed' or not batch.source_ready or line.status != 'ambiguous_duplicate'
            or not line.uncertain or line.ledger_id is not None or line.request_id is not None
            or line.company_id != batch.company_id or line.account_id != batch.account_id
            or account.id != batch.account_id or account.company_id != batch.company_id):
        raise HTTPException(409, 'Эта строка недоступна для разрешения повтора.')
    return line, batch, account


def _matches(s, target, batch, account):
    """Candidate is older, exact and backed by one active journal operation."""
    used_lines = list(s.scalars(select(BankStatementLine).where(
        BankStatementLine.batch_id == batch.id, BankStatementLine.id != target.id,
        BankStatementLine.ledger_id.is_not(None))))
    used = {line.ledger_id for line in used_lines}
    used.update(key for line in used_lines for key in (funding_binding(line) or {}).get('ledger_ids', []))
    used.update(key for line in used_lines for key in (group_binding(line) or {}).get('ledger_ids', []))
    # 2.42.0: repeats already resolved against grouped lines claim no operation of their own; each names its line.
    repeated = {repeat_binding(line)['prior_line_id'] for line in used_lines if repeat_binding(line) is not None}
    used_plain = {line.ledger_id for line in used_lines if repeat_binding(line) is None}
    used_plain.update(key for line in used_lines for key in (funding_binding(line) or {}).get('ledger_ids', []))
    used_plain.update(key for line in used_lines for key in (group_binding(line) or {}).get('ledger_ids', []))
    pairs = s.execute(select(BankStatementLine, BankStatementBatch).join(
        BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
        BankStatementBatch.status == 'committed', BankStatementBatch.source_ready.is_(True),
        BankStatementBatch.id != batch.id, BankStatementLine.account_id == account.id,
        BankStatementLine.fingerprint == target.fingerprint,
        BankStatementLine.status.in_(LINKED), BankStatementLine.ledger_id.is_not(None),
        BankStatementLine.include_in_daily.is_(True), BankStatementLine.uncertain.is_(False))
        .order_by(BankStatementBatch.committed_at, BankStatementLine.id))
    deleted = deleted_ledger_ids(s)
    for prior, prior_batch in pairs:
        if (prior.company_id != batch.company_id or prior_batch.company_id != batch.company_id
                or prior_batch.account_id != account.id or prior_batch.account_number != batch.account_number
                or prior_batch.currency != batch.currency
                or prior.ledger_id in (used_plain if group_binding(prior) is not None else used)
                or not prior_batch.committed_at or not batch.committed_at):
            continue
        if ((prior_batch.committed_at, prior_batch.id) >= (batch.committed_at, batch.id)):
            continue
        if any(getattr(prior, field) != getattr(target, field) for field in (
                'document_number', 'correspondent_mfo', 'correspondent_account',
                'correspondent_name', 'correspondent_inn', 'purpose')):
            continue
        entry = s.get(Ledger, prior.ledger_id)
        if not entry or entry.id in deleted:
            continue
        # 2.42.0: a line of a confirmed group accounts for its operations together with the other lines of its group;
        # its exact repeat in a later file is resolved against the line itself while the whole group holds.
        if group_binding(prior) is not None:
            group = group_binding(prior)
            if (set(group['ledger_ids']) & used_plain or prior.id in repeated
                    or prior.date != target.date or prior.amount != target.amount
                    or prior.direction != target.direction
                    or prior.id not in accounted_group_line_ids(s, [prior], account, deleted=deleted)):
                continue
            yield prior, prior_batch, entry
            continue
        if prior.status == FUNDING_MATCHED:
            group = funding_binding(prior)
            prior_lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == prior_batch.id)))
            if (not group or set(group['ledger_ids']) & used
                    or prior.id not in accounted_funding_line_ids(s, prior_lines, account)
                    or prior.date != target.date or prior.amount != target.amount
                    or prior.direction != target.direction):
                continue
            yield prior, prior_batch, entry
            continue
        active = s.scalar(effective_cashflows(s).where(Ledger.id == entry.id))
        transfer_statuses = {'manual_transfer_match', 'historical_transfer_posted'}
        side_matches = (entry.kind == 'transfer' and prior.status in transfer_statuses and (
            (target.direction == 'out' and entry.account_id == account.id) or
            (target.direction == 'in' and entry.to_account_id == account.id))) or (
            prior.status not in transfer_statuses and entry.kind == target.direction and entry.account_id == account.id)
        if (not active or not side_matches
                or entry.amount != target.amount or entry.date != target.date
                or prior.date != target.date or prior.amount != target.amount
                or prior.direction != target.direction):
            continue
        yield prior, prior_batch, entry


def _token(user, target, batch, prior, prior_batch, entry):
    """Bind preview to actual rows, ledger metadata, company and acting user."""
    def values(obj, keys):
        return {key: str(getattr(obj, key)) for key in keys}
    payload = {'user': user.id, 'company': batch.company_id,
        'target': values(target, ('id', 'batch_id', 'account_id', 'date', 'direction', 'amount',
                                  'document_number', 'correspondent_mfo', 'correspondent_account',
                                  'correspondent_name', 'correspondent_inn', 'purpose',
                                  'fingerprint', 'status', 'uncertain', 'include_in_daily', 'ledger_id',
                                  'request_id', 'classification', 'review_note')),
        'batch': values(batch, ('id', 'account_id', 'account_number', 'currency', 'status', 'committed_at')),
        'prior': values(prior, ('id', 'batch_id', 'account_id', 'date', 'direction', 'amount',
                                'document_number', 'correspondent_mfo', 'correspondent_account',
                                'correspondent_name', 'correspondent_inn', 'purpose', 'fingerprint',
                                'status', 'uncertain', 'include_in_daily', 'ledger_id', 'classification', 'review_note')),
        'prior_batch': values(prior_batch, ('id', 'account_id', 'account_number', 'currency', 'status', 'committed_at')),
        'ledger': values(entry, ('id', 'account_id', 'to_account_id', 'kind', 'amount', 'date', 'category_id', 'counterparty',
                                 'reference', 'note', 'request_id', 'receipt_id', 'reversal_of'))}
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    return hmac.new(jwt_key().encode(), encoded, sha256).hexdigest()


@router.get('/api/bank-statements/lines/{id}/duplicate-candidates')
def duplicate_candidates(id: int, request: Request):
    with unit() as s:
        user = _reviewer(s, request)
        target, batch, account = _target(s, id)
        items = []
        for prior, prior_batch, entry in _matches(s, target, batch, account):
            items.append({'line_id': prior.id, 'batch_id': prior_batch.id, 'date': str(prior.date),
                          'document_number': prior.document_number, 'account_name': account.name,
                          'amount': money(prior.amount), 'currency': account.currency, 'ledger_id': entry.id,
                          'token': _token(user, target, batch, prior, prior_batch, entry)})
        return {'items': items}


@router.post('/api/bank-statements/lines/{id}/duplicate-resolve')
def duplicate_resolve(id: int, data: DuplicateResolution, request: Request):
    if not data.confirm:
        raise HTTPException(422, 'Подтвердите связь повторной строки с операцией.')
    with unit(True) as s:
        user = _reviewer(s, request)
        target, batch, account = _target(s, id)
        matches = [item for item in _matches(s, target, batch, account) if item[0].id == data.prior_line_id]
        if len(matches) != 1:
            raise HTTPException(409, 'Предыдущая операция изменилась или уже связана с этой выпиской.')
        prior, prior_batch, entry = matches[0]
        if not hmac.compare_digest(data.token, _token(user, target, batch, prior, prior_batch, entry)):
            raise HTTPException(409, 'Данные изменились. Проверьте повтор заново.')
        if target.include_in_daily:
            # 2.45.0: the file holds this row more than once and the person picked the copy that carries the file's
            # extra movement. A resolved repeat must be a row the file did NOT add to the bank turnover: the two
            # identical rows change places, so one movement still waits whichever row was chosen.
            sibling = s.scalar(select(BankStatementLine).where(
                BankStatementLine.batch_id == batch.id, BankStatementLine.id != target.id,
                BankStatementLine.fingerprint == target.fingerprint, BankStatementLine.include_in_daily.is_(False),
                BankStatementLine.status == 'ambiguous_duplicate', BankStatementLine.ledger_id.is_(None))
                .order_by(BankStatementLine.id).limit(1))
            if sibling is not None:
                target.occurrence, sibling.occurrence = sibling.occurrence, target.occurrence
                sibling.include_in_daily = True
        target.ledger_id = entry.id
        target.status = 'duplicate'; target.uncertain = False; target.include_in_daily = False
        target.classification = prior.classification
        target.reason = ''; target.review_note = data.reason
        if prior.status == FUNDING_MATCHED:
            # Keep both validated bank legs for a gross withdrawal instead of
            # reducing the proof to its primary net transfer. No new Ledger.
            target.status = FUNDING_MATCHED
            target.review_note = prior.review_note
        if group_binding(prior) is not None:
            # 2.42.0: the repeat names the grouped line it repeats; it is accounted while that line's group holds.
            target.review_note = repeat_note(prior.id)
        target.reviewed_by = user.id; target.reviewed_at = now()
        # 2.45.0: a resolved repeat may be the last open line of its statement — recompute the marks it carries.
        from .bank_statement_guard import settle_marks
        s.flush()
        settle_marks(s, user, account.id, target.date)
        log(s, user, 'Разрешён повтор выписки', 'bank_statement_line', target.id,
            json.dumps({'source_line_id': prior.id, 'ledger_id': entry.id, 'reason': data.reason}, ensure_ascii=False))
        return {'status': target.status, 'line_id': target.id, 'ledger_id': entry.id}
