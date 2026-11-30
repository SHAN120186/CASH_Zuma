"""2.41.3: a bank line that repeats an operation recorded by hand on another bank card of the company.

Owner decision 30.11.2026 (case of a bank account that moved to a new card): in the month after the cutoff people
recorded payments, incomes and own transfers by hand on the old card, dated by the person. The bank statement of
that month is committed on the new card first. Its lines must not create a second expense or income: the move of the
operations (2.41.0, «Перенести операции на другой банк») links them to the moved rows afterwards.

A line stays on review when an active ledger row of another bank card of the same company and currency, not linked to
any line of a committed statement, has the same amount and lies within ±10 days of the line:

* debit — an 'out' row (the same payee INN when the line has one and the row's request has one);
* credit — an 'in' row;
* own transfer (the line's correspondent is the company itself) — a 'transfer' row leaving (debit) or reaching
  (credit) the other card.

The extension of the 2.40 G1 guard (a request on another bank) to every manual row. Nothing is written here; the
request number is named only to an employee who sees the request. Without such rows nothing changes.
"""
from datetime import timedelta

from sqlalchemy import or_, select

from .bank_statement_models import BankStatementBatch, BankStatementLine
from .db import Account, Ledger, PaymentRequest

WINDOW = 10
CHUNK = 500
OUT = 'Это списание уже внесено вручную на «{card}» {date}{request}: строка оставлена на проверке, чтобы не учесть его дважды.'
IN = 'Это поступление уже внесено вручную на «{card}» {date}: строка оставлена на проверке, чтобы не учесть его дважды.'
TRANSFER = 'Этот перевод уже внесён вручную на «{card}» {date}: строка оставлена на проверке, чтобы не учесть его дважды.'


def _chunks(values):
    values = sorted(set(values))
    for start in range(0, len(values), CHUNK):
        yield values[start:start + CHUNK]


def _can_read_requests(user):
    sections = getattr(user, '_sections', None)
    return sections is None or sections.get('requests') != 'hidden'


def linked_ledger_sides(s, ids):
    """{(ledger id, direction)} that a line of a committed statement accounts for, cash withdrawal groups included."""
    from .bank_statement_cash_funding import MATCHED, binding
    result = set()
    for part in _chunks(ids):
        for line in s.scalars(select(BankStatementLine).join(
                BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
                BankStatementBatch.status == 'committed', BankStatementLine.ledger_id.in_(part))):
            result.add((line.ledger_id, line.direction))
            for key in (binding(line) or {}).get('ledger_ids', []):
                result.add((key, line.direction))
    # A gross withdrawal line names its fee leg only in its binding.
    for line in s.scalars(select(BankStatementLine).join(
            BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status == 'committed', BankStatementLine.status == MATCHED)):
        for key in (binding(line) or {}).get('ledger_ids', []):
            result.add((key, line.direction))
    return result


def own_numbers(s, company_id):
    """Bank account numbers of the company's committed statements."""
    return set(s.scalars(select(BankStatementBatch.account_number).where(
        BankStatementBatch.company_id == company_id, BankStatementBatch.status == 'committed')))


def manual_elsewhere(s, account, lines, user, *, owner_inn='', numbers=None):
    """{line id: {'reason', 'ledger_id', 'account_id'}} for the lines that repeat a manual row of another bank card.

    `lines` are bank lines of `account`; only their direction, amount, date and correspondent are read."""
    from .requests_api import can_view_request
    from .services import deleted_ledger_ids, effective_cashflows
    lines = [line for line in lines if line.direction in ('in', 'out') and line.amount and line.amount > 0]
    if not lines:
        return {}
    others = {item.id: item for item in s.scalars(select(Account).where(
        Account.company_id == account.company_id, Account.kind == 'bank', Account.currency == account.currency,
        Account.id != account.id))}
    if not others:
        return {}
    low = min(line.date for line in lines) - timedelta(days=WINDOW)
    high = max(line.date for line in lines) + timedelta(days=WINDOW)
    entries = []
    for part in _chunks(line.amount for line in lines):
        entries.extend(s.scalars(effective_cashflows(s).where(
            Ledger.amount.in_(part), Ledger.date >= low, Ledger.date <= high, Ledger.kind.in_(('in', 'out', 'transfer')),
            or_(Ledger.account_id.in_(list(others)), Ledger.to_account_id.in_(list(others))))))
    if not entries:
        return {}
    deleted = deleted_ledger_ids(s)
    entries = [entry for entry in entries if entry.id not in deleted and account.id not in (entry.account_id, entry.to_account_id)]
    if not entries:
        return {}
    linked = linked_ledger_sides(s, [entry.id for entry in entries])
    requests = {}
    for part in _chunks(entry.request_id for entry in entries if entry.request_id):
        requests.update({req.id: req for req in s.scalars(select(PaymentRequest).where(PaymentRequest.id.in_(part)))})
    numbers = own_numbers(s, account.company_id) if numbers is None else numbers
    by_amount = {}
    for entry in sorted(entries, key=lambda item: (item.date, item.id)):
        by_amount.setdefault(entry.amount, []).append(entry)
    readable = _can_read_requests(user)

    def own(line):
        return bool((owner_inn and line.correspondent_inn == owner_inn)
                    or (line.correspondent_account and line.correspondent_account in numbers))

    def kind_of(line, entry):
        if line.direction == 'out':
            if entry.account_id not in others or (entry.id, 'out') in linked:
                return None
            if entry.kind == 'out':
                req = requests.get(entry.request_id)
                if line.correspondent_inn and req is not None and req.counterparty_inn \
                        and req.counterparty_inn != line.correspondent_inn:
                    return None
                return 'out'
            return 'transfer' if entry.kind == 'transfer' and own(line) else None
        if entry.kind == 'in':
            return 'in' if entry.account_id in others and (entry.id, 'in') not in linked else None
        return ('transfer' if entry.kind == 'transfer' and entry.to_account_id in others
                and (entry.id, 'in') not in linked and own(line) else None)

    result = {}
    for line in lines:
        found = []
        for entry in by_amount.get(line.amount, []):
            if abs((entry.date - line.date).days) > WINDOW:
                continue
            kind = kind_of(line, entry)
            if kind:
                found.append((abs((entry.date - line.date).days), entry.id, entry, kind))
        if not found:
            continue
        _, _, entry, kind = min(found, key=lambda item: item[:2])
        card = others[entry.account_id if entry.account_id in others else entry.to_account_id]
        day = f'{entry.date:%d.%m.%Y}'
        if kind == 'out':
            req = requests.get(entry.request_id)
            label = f' по заявке CF-{req.id:05d}' if req is not None and readable and can_view_request(s, user, req) else ''
            reason = OUT.format(card=card.name, date=day, request=label)
        elif kind == 'in':
            reason = IN.format(card=card.name, date=day)
        else:
            reason = TRANSFER.format(card=card.name, date=day)
        result[line.id] = {'reason': reason, 'ledger_id': entry.id, 'account_id': card.id}
    return result
