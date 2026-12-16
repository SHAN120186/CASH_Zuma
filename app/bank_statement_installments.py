"""Bank-confirmed instalments. A signed preview never reserves or pays a part.

As in treasury, a paid part has its own unique ledger link. The original
request keeps its approval, documents and the unpaid reserve. Its last payment
uses the original id. No change to the manual payment amount check.
"""
from collections import defaultdict
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import or_, select

from .bank_statement_request_number import request_numbers
from .db import Account, PaymentRequest
from .section_access import can_edit_section
from .security import perms_of
from .services import check_payer, get, local_date, log, money, post_ledger
from .treasury_models import PaymentSplit


# Scope parent and child independently. The company filter refers to the
# mapped table by name, so it needs its own SELECT for the parent request.
PARENT = select(PaymentRequest.id, PaymentRequest.registration_number).subquery('split_parent')


def part_query(ids):
    """Cancelled parts remain in the audit only."""
    return select(PaymentSplit, PARENT.c.registration_number).join(
            PARENT, PARENT.c.id == PaymentSplit.parent_request_id
    ).join(
            PaymentRequest, PaymentRequest.id == PaymentSplit.child_request_id
    ).join(Account, Account.id == PaymentRequest.account_id).where(
            Account.currency == 'UZS', PaymentRequest.status == 'paid',
            or_(PaymentSplit.parent_request_id.in_(ids), PaymentSplit.child_request_id.in_(ids)))


def add_part(parts, parent, child, amount, parent_number):
    parts[child] = {'parent': parent, 'number': parent_number}
    parts.setdefault(parent, {'paid': 0})['paid'] += amount


def request_parts(s, ids):
    parts = {}
    if ids:
        for part, number in s.execute(part_query(ids)):
            add_part(parts, part.parent_request_id, part.child_request_id, part.amount, number)
    return parts


def part_view(r, parts):
    info = parts.get(r.id)
    if not info:
        return None
    if 'parent' in info:
        return {'parent_number': info['number'] or f"CF-{info['parent']:05d}"}
    total = info['paid'] + r.amount
    remaining = 0 if r.status == 'paid' else r.amount
    return {'number': r.number, 'original': money(total),
            'paid': money(total - remaining), 'remaining': money(remaining)}


def plan_parts(s, batch, account, user, lines, previous, named):
    """Only explicit CF references, direct payee INN and independent bank requests.

    Each row must also pass the ordinary outgoing safety checks afterwards.
    Never infer a split from an amount, name or planned date alone.
    """
    if (not named or account.currency != 'UZS' or not batch.owner_inn or
            'pay_bank' not in perms_of(user) or not can_edit_section(user, 'requests', 'ledger')
            or (getattr(user, '_sections', None) or {}).get('requests') == 'hidden'):
        return {}
    from .bank_statement_request_links import _blocked_requests
    from .requests_api import can_view_request
    groups = defaultdict(list)
    for line in lines:
        if line.direction == 'out' and line.ledger_id is None:
            for rid in request_numbers(line.purpose, s):
                if rid in named:
                    groups[rid].append(line)
    # Two equal instalments are common. A previously paid child can make the
    # standard full-payment classifier ambiguous. It is safe to use the CF
    # only if that child is proven by a different bank document below.
    open_parts = request_parts(s, sorted(groups))
    candidates = {rid for rid, group in groups.items()
                  if any(0 < line.amount < named[rid].amount for line in group)
                  or open_parts.get(rid, {}).get('paid')}
    if not candidates:
        return {}
    blocked = _blocked_requests(s, sorted(candidates), allow_parent_parts=True)
    for line in previous + [item for item in lines if item.ledger_id]:
        if line.include_in_daily:
            for rid in request_numbers(line.purpose, s) & candidates:
                if not line.ledger_id or any(new.document_number == line.document_number for new in groups[rid]):
                    candidates.discard(rid)
    result = {}
    for rid in candidates - blocked.keys():
        req, group = named[rid], groups[rid]
        if (req.account_id != account.id or req.status != 'approved' or not req.approved_at
                or not req.counterparty_inn or req.counterparty_inn == batch.owner_inn
                or not can_view_request(s, user, req)
                or sum(line.amount for line in group) > req.amount):
            continue
        if any(line.status != 'review' or line.uncertain or not line.include_in_daily
               or line.classification or line.request_id or line.amount <= 0
               or not line.document_number.strip() or not line.correspondent_account
               or request_numbers(line.purpose, s) != {rid}
               or line.correspondent_inn != req.counterparty_inn
               or line.date < local_date(req.approved_at) for line in group):
            continue
        left = req.amount
        for line in sorted(group, key=lambda item: (item.date, item.line, item.id)):
            left -= line.amount
            result[line.id] = {'request_id': rid, 'request_version': req.version,
                               'installment': {'number': req.number, 'remaining': money(left),
                                               'count': len(group)}}
    return result


def guard_groups(rows):
    """Other-card, fee, fingerprint and manual holds must never split a group."""
    groups = defaultdict(list)
    for row in rows:
        if row.get('installment'):
            groups[row['request_id']].append(row)
    for rid, group in groups.items():
        if len(group) != group[0]['installment']['count'] or any(
                row.get('request_id') == rid and not row.get('installment') for row in rows):
            for row in group:
                row.pop('installment')
                row.pop('request_version', None)
                row.update(status='review', request_id=None, reason='Проверьте все части оплаты заявки.')


def post_part(s, account, user, line, shown):
    """Inside the existing serialized signed savepoint, after token revalidation."""
    parent = get(s, PaymentRequest, shown['request_id'])
    check_payer(s, user, parent)
    if (parent.status != 'approved' or parent.account_id != account.id or account.currency != 'UZS'
            or not 0 < line.amount <= parent.amount
            or money(parent.amount - line.amount) != shown['installment']['remaining']):
        raise HTTPException(409, 'Изменился остаток по заявке. Повторите проверку.')
    target = parent
    if line.amount < parent.amount:
        # Copy the approval snapshot. Both the original participants and the
        # inherited approval route are checked, including the normal budget gate.
        fields = {col.name: getattr(parent, col.name) for col in PaymentRequest.__table__.columns
                  if col.name not in ('id', 'version', 'amount', 'created_at', 'registration_number')}
        from .request_retention import next_request_id
        from .request_numbering import registration
        target = PaymentRequest(**fields, amount=line.amount, id=next_request_id(s), **registration(s, account.company_id))
        before = parent.amount
        parent.amount -= line.amount
        s.add(target)
        s.flush()
        last = s.scalar(select(PaymentSplit.sequence).where(
            PaymentSplit.parent_request_id == parent.id).order_by(PaymentSplit.sequence.desc()).limit(1))
        s.add(PaymentSplit(company_id=account.company_id, parent_request_id=parent.id,
                           child_request_id=target.id, sequence=(last or 0) + 1, amount=line.amount,
                           parent_amount_before=before, created_by=user.id))
        s.flush()
    op = SimpleNamespace(account_id=account.id, to_account_id=None, category_id=parent.category_id,
                         kind='out', amount=money(line.amount), date=line.date, counterparty=parent.counterparty,
                         reference='BANK-' + line.fingerprint, note=f'Оплата {parent.number}, документ {line.document_number}',
                         request_id=target.id, request_version=target.version, receipt_id=None)
    entry = post_ledger(s, user, op, bank_statement_fact=True)
    line.request_id, line.ledger_id, line.status, line.reason = target.id, entry.id, 'auto_paid', ''
    if target is not parent:
        log(s, user, 'Частичная оплата по выписке', 'request', parent.id,
            f'Операция {entry.id}, часть {target.number}, оплачено {money(line.amount)}, остаток {money(parent.amount)}')


def require_no_open_parts(s, req):
    if req.status == 'approved' and request_parts(s, [req.id]).get(req.id, {}).get('paid'):
        raise HTTPException(409, 'Заявка частично оплачена. Сначала проверьте связанные банковские платежи.')


def undo_part(s, user, child, entry):
    if get(s, Account, child.account_id).currency != 'UZS':
        return
    split = s.scalar(select(PaymentSplit).where(PaymentSplit.child_request_id == child.id))
    if not split:
        return
    parent = get(s, PaymentRequest, split.parent_request_id)
    if (parent.status != 'approved' or child.status != 'paid' or split.amount != entry.amount
            or parent.account_id != child.account_id or parent.category_id != child.category_id
            or parent.counterparty_inn != child.counterparty_inn or parent.approved_at != child.approved_at):
        raise HTTPException(409, 'Сначала проверьте исходную заявку и отмените её окончательную оплату.')
    parent.amount += split.amount
    child.status = 'deleted'
    log(s, user, 'Сторно частичной оплаты', 'request', parent.id,
        f'Операция {entry.id}, возвращено {money(split.amount)}, остаток {money(parent.amount)}')


def payment_result(s, lines):
    ids = {line.request_id for line in lines if line.status == 'auto_paid' and line.request_id}
    parts = request_parts(s, ids)
    children = {rid for rid in ids if 'parent' in parts.get(rid, {})}
    parents = {parts[rid]['parent'] for rid in children}
    if parents:
        # A second instalment may be in a later file. Include previous payments too.
        parts = request_parts(s, sorted(parents))
    partial = [part_view(r, parts) for r in s.scalars(select(PaymentRequest).where(
        PaymentRequest.id.in_(parents), PaymentRequest.status == 'approved').order_by(PaymentRequest.id))] if parents else []
    return {'auto_paid': len(ids - children), 'partial_payments': partial}
