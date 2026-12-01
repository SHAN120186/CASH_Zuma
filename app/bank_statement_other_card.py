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

Review of 2.41.3 (same release):

* A debit whose purpose names CF numbers repeats only a payment of one of those requests (the rule of the move's link
  step and of «Сопоставить»): a payment of another request elsewhere does not hold it.
* One manual row holds one line, not every line of its amount: rows and lines are paired one to one by the move's rule
  (each side the other's single best candidate: CF number, bank document number, the nearest day, repeatedly). A row
  without a single best line still holds every line left for it, so a repeat is never posted a second time; a line
  whose rows are all paired with other lines is not held.
* A person's explicit decision on the line (reviewed with a classification and a note, audited by the review) lifts
  the hold.
* The stored reason never names a request (only the live reason does, to an employee who sees it), and the card name
  is shortened so the stored text fits the 160 characters of the line's reason.
"""
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import or_, select

from .bank_statement_models import BankStatementBatch, BankStatementLine
from .db import Account, Ledger, PaymentRequest

WINDOW = 10
CHUNK = 500
# The card name in a reason: the stored reason (the longest template, 111 characters, plus the name) fits 160.
CARD = 40
OUT = 'Это списание уже внесено вручную на «{card}» {date}{request}: строка оставлена на проверке, чтобы не учесть его дважды.'
IN = 'Это поступление уже внесено вручную на «{card}» {date}: строка оставлена на проверке, чтобы не учесть его дважды.'
TRANSFER = 'Этот перевод уже внесён вручную на «{card}» {date}: строка оставлена на проверке, чтобы не учесть его дважды.'
PREFIXES = tuple(template.split('{card}')[0] for template in (OUT, IN, TRANSFER))
# After «Перенести операции на другой банк» the row a held line repeated is linked to another line of the statement.
RELEASED = ('Ручная операция, которую повторяла строка, связана при переносе с другой строкой выписки: проведите '
            'строку повторной проверкой выписки.')


def _chunks(values):
    values = sorted(set(values))
    for start in range(0, len(values), CHUNK):
        yield values[start:start + CHUNK]


def _can_read_requests(user):
    sections = getattr(user, '_sections', None)
    return sections is None or sections.get('requests') != 'hidden'


def card_label(name):
    """The card name in a reason, at most CARD characters."""
    name = ' '.join((name or '').split())
    return name if len(name) <= CARD else name[:CARD - 1].rstrip() + '…'


def is_hold_reason(text):
    """The stored reason of a line held by this guard."""
    return bool(text) and text.startswith(PREFIXES)


def decided(line):
    """A person's explicit decision on the line: reviewed with a classification and a note (the review is audited)."""
    return bool(getattr(line, 'status', '') == 'reviewed'
                and (getattr(line, 'classification', '') or '') not in ('', 'unresolved')
                and (getattr(line, 'review_note', '') or '').strip())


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
    # 2.42.0: a line group names every operation it accounts for only in its metadata.
    from .bank_statement_line_group import grouped_ledger_ids
    result |= grouped_ledger_ids(s, ids)
    return result


def own_numbers(s, company_id):
    """Bank account numbers of the company's committed statements."""
    return set(s.scalars(select(BankStatementBatch.account_number).where(
        BankStatementBatch.company_id == company_id, BankStatementBatch.status == 'committed')))


def batch_lines(s, batch, direction, statuses, known):
    """The other lines of the statement a classifier decides on when it is given only some of them (a confirmation
    posts the selected lines): the pairing must see the same open lines as the check it confirms."""
    return [line for line in s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch.id))
            if line.id not in known and line.direction == direction and line.status in statuses]


def _best(options, still):
    """The single best remaining candidate, or None when there is none or two are equally good."""
    remaining = {key: value for key, value in options.items() if key in still}
    if not remaining:
        return None
    top = min(remaining.values())
    winners = [key for key, value in remaining.items() if value == top]
    return winners[0] if len(winners) == 1 else None


def pair_one_to_one(options, back):
    """Pairs {line id: row id} where each side is the other's single best remaining candidate, repeatedly (the rule of
    the move's link step). `options` {line id: {row id: score}}, `back` the same keyed by row."""
    open_lines, open_rows, chosen = set(options), set(back), {}
    while True:
        found = []
        for line_id in sorted(open_lines):
            row_id = _best(options[line_id], open_rows)
            if row_id is not None and _best(back[row_id], open_lines) == line_id:
                found.append((line_id, row_id))
        if not found:
            return chosen
        for line_id, row_id in found:
            chosen[line_id] = row_id
            open_lines.discard(line_id)
            open_rows.discard(row_id)


def manual_elsewhere(s, account, lines, user, *, owner_inn='', numbers=None):
    """{line id: {'reason', 'stored', 'ledger_id', 'account_id'}} for the lines held because they repeat a manual row
    of another bank card. 'reason' names the request to an employee who sees it; 'stored' (what a line keeps) never does.

    `lines` are the open lines of `account` the caller decides on, all of them (the pairing is one to one among them);
    only their direction, amount, date, correspondent, purpose, document number and review are read."""
    from .bank_statement_line_group import treasury_repeats
    from .bank_statement_request_number import request_numbers
    from .requests_api import can_view_request
    from .services import deleted_ledger_ids, effective_cashflows
    lines = [line for line in lines if line.direction in ('in', 'out') and line.amount and line.amount > 0
             and not decided(line)]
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
    by_id = {entry.id: entry for entry in entries}
    readable = _can_read_requests(user)

    def own(line):
        return bool((owner_inn and line.correspondent_inn == owner_inn)
                    or (line.correspondent_account and line.correspondent_account in numbers))

    def kind_of(line, entry, named):
        if line.direction == 'out':
            if entry.account_id not in others or (entry.id, 'out') in linked:
                return None
            # A purpose naming CF numbers repeats only a payment of one of those requests.
            if named and entry.request_id not in named:
                return None
            if entry.kind == 'out':
                req = requests.get(entry.request_id)
                # 2.42.0: a payment through the State Treasury names the payee only in its purpose.
                if line.correspondent_inn and req is not None and req.counterparty_inn \
                        and req.counterparty_inn != line.correspondent_inn \
                        and not treasury_repeats(line, req.counterparty_inn, entry.reference):
                    return None
                return 'out'
            return 'transfer' if entry.kind == 'transfer' and own(line) else None
        if entry.kind == 'in':
            return 'in' if entry.account_id in others and (entry.id, 'in') not in linked else None
        return ('transfer' if entry.kind == 'transfer' and entry.to_account_id in others
                and (entry.id, 'in') not in linked and own(line) else None)

    # Candidates by direction and amount: a transfer between two other cards may repeat a debit and a credit.
    groups = defaultdict(lambda: (defaultdict(dict), defaultdict(dict)))
    kinds = {}
    for line in lines:
        named = request_numbers(line.purpose) if line.direction == 'out' else set()
        document = (line.document_number or '').strip()
        options, back = groups[line.direction, line.amount]
        for entry in by_amount.get(line.amount, []):
            gap = abs((entry.date - line.date).days)
            if gap > WINDOW:
                continue
            kind = kind_of(line, entry, named)
            if not kind:
                continue
            score = (0 if named and entry.request_id in named else 1,
                     0 if document and (entry.reference or '').strip() == document else 1, gap)
            options[line.id][entry.id] = back[entry.id][line.id] = score
            kinds[line.id, entry.id] = kind
    held = {}
    for options, back in groups.values():
        chosen = pair_one_to_one(options, back)
        held.update(chosen)
        paired = set(chosen.values())
        # A row without a single best line holds every line still open for it: a repeat is never posted twice.
        for line_id, scores in options.items():
            if line_id in chosen:
                continue
            waiting = {row_id: score for row_id, score in scores.items() if row_id not in paired}
            if waiting:
                held[line_id] = min(waiting, key=lambda row_id: (waiting[row_id], row_id))

    result = {}
    for line_id, entry_id in held.items():
        entry, kind = by_id[entry_id], kinds[line_id, entry_id]
        card = others[entry.account_id if entry.account_id in others else entry.to_account_id]
        name, day = card_label(card.name), f'{entry.date:%d.%m.%Y}'
        if kind == 'out':
            req = requests.get(entry.request_id)
            label = f' по заявке CF-{req.id:05d}' if req is not None and readable and can_view_request(s, user, req) else ''
            reason, stored = OUT.format(card=name, date=day, request=label), OUT.format(card=name, date=day, request='')
        elif kind == 'in':
            reason = stored = IN.format(card=name, date=day)
        else:
            reason = stored = TRANSFER.format(card=name, date=day)
        result[line_id] = {'reason': reason, 'stored': stored, 'ledger_id': entry.id, 'account_id': card.id}
    return result
