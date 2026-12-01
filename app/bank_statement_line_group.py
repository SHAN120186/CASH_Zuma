"""2.42.0: one bank line for several operations, several bank lines for one operation, and treasury payees.

Owner decisions of 01.12.2026 (UZGERMED, November 2026 moved from the old card «Банк» to «SQL БАНК»):

* A request paid by the bank through the State Treasury single account (correspondent INN 201122919, account 23402…)
  shows the treasury, not the payee, as the correspondent. The payee is in the structured purpose
  ``CODE~treasury personal account~payee INN~text``. Such a line repeats a payment of the request when the payee INN
  there equals the request INN, or, when the purpose holds the placeholder INN 000000000, when the bank document number
  equals the operation's document number exactly. Nothing else about the matching changes.
* One bank payment may pay several requests (order 998 for two customs requests, order 1015 for three label
  requests), and one request may be paid by several bank payments (electricity by 93 000 000 and 2 500 000). A person
  confirms such a group in «Перенести операции на другой банк»; the lines then account for the group's operations
  together: the sum of the lines equals the sum of the operations, to the tiyin.

A group is server-authored metadata on each of its lines, like a cash withdrawal group: the line keeps its ordinary
linked status (``manual_match``, ``other_matched``, ``manual_transfer_match``, ``fee_matched``), points at one operation
of the group (``ledger_id``) and stores the whole group in ``review_note``. The group accounts for its lines only while
every line still carries the same group, every operation is active on the line's side of the card, nothing else claims
those operations, and the sums are equal; otherwise its lines are pending again (never posted twice: a pending line is
counted as not accounted, which a reconciliation shows). No table or column is added.
"""
import json
import re
from collections import defaultdict

from sqlalchemy import select

from .bank_statement_models import BankStatementBatch, BankStatementLine
from .db import Ledger

GROUP_KEY = 'bank_line_group'
MAX_ITEMS = 10
TREASURY_INN = '201122919'
PLACEHOLDER_INN = '000000000'
_TREASURY_PURPOSE = re.compile(r'^\s*(\d{5})~(\d{20,27})~(\d{9})~')
NOTE = 'Строки банка и операции связаны группой: сумма строк равна сумме операций (подтверждено при переносе операций).'


# ---------------------------------------------------------------- treasury payee

def treasury_payee(line):
    """The payee INN of a payment through the State Treasury single account, or None for any other line."""
    if (line.correspondent_inn or '').strip() != TREASURY_INN and not (line.correspondent_account or '').startswith('23402'):
        return None
    found = _TREASURY_PURPOSE.match(line.purpose or '')
    return found.group(3) if found else None


def treasury_repeats(line, inn, reference):
    """A treasury debit repeats a payment to `inn` recorded with document `reference` (owner decision 01.12.2026)."""
    payee = treasury_payee(line)
    if payee is None or not inn:
        return False
    if payee == inn:
        return True
    document = (line.document_number or '').strip()
    return payee == PLACEHOLDER_INN and bool(document) and (reference or '').strip() == document


# ---------------------------------------------------------------- group metadata

def _ids(value):
    return (isinstance(value, list) and 1 <= len(value) <= MAX_ITEMS and len(set(value)) == len(value)
            and all(type(key) is int and key > 0 for key in value))


def group_binding(line):
    """The group a linked line belongs to, read only from server-authored metadata, or None."""
    note = line.review_note or ''
    if line.ledger_id is None or GROUP_KEY not in note:
        return None
    try:
        value = json.loads(note)
    except ValueError:
        return None
    if (not isinstance(value, dict) or value.get(GROUP_KEY) != 1 or not _ids(value.get('ledger_ids'))
            or not _ids(value.get('line_ids')) or len(value['ledger_ids']) + len(value['line_ids']) < 3
            or not isinstance(value.get('amount'), int) or value['amount'] <= 0
            or line.id not in value['line_ids'] or line.ledger_id not in value['ledger_ids']):
        return None
    return value


def group_note(ledger_ids, line_ids, amount):
    return json.dumps({GROUP_KEY: 1, 'ledger_ids': sorted(ledger_ids), 'line_ids': sorted(line_ids), 'amount': amount},
                      sort_keys=True, separators=(',', ':'))


def _key(value):
    return tuple(value['ledger_ids']), tuple(value['line_ids']), value['amount']


def _same_side(entry, line, account):
    return ((entry.kind == line.direction and entry.account_id == account.id)
            or (entry.kind == 'transfer' and ((line.direction == 'out' and entry.account_id == account.id)
                                              or (line.direction == 'in' and entry.to_account_id == account.id))))


def accounted_group_line_ids(s, lines, account, *, entries=None, deleted=None):
    """Lines of valid groups among `lines` (all lines of a group must be among them).

    `entries` ({id: active effective_cashflows row}) and `deleted` may be prefetched by the caller; operations of a group
    missing from `entries` are read here."""
    from .services import deleted_ledger_ids, effective_cashflows
    lines = list(lines)
    groups = defaultdict(list)
    for line in lines:
        value = group_binding(line)
        if value is not None:
            groups[_key(value)].append(line)
    if not groups:
        return set()
    entries = dict(entries or {})
    wanted = {key for ledger_ids, _, _ in groups for key in ledger_ids} - set(entries)
    if wanted:
        entries.update({entry.id: entry for entry in s.scalars(effective_cashflows(s).where(Ledger.id.in_(sorted(wanted))))})
    if deleted is None:
        deleted = deleted_ledger_ids(s)
    # Every claim on an operation among these lines: a plain link or any group.
    claims = defaultdict(set)
    for line in lines:
        if line.ledger_id is not None:
            value = group_binding(line)
            for key in (value['ledger_ids'] if value is not None else [line.ledger_id]):
                claims[key, line.direction].add(_key(value) if value is not None else ('line', line.id))
    result = set()
    for key, members in groups.items():
        ledger_ids, line_ids, amount = key
        first = members[0]
        if (sorted(line.id for line in members) != list(line_ids)
                or any(line.batch_id != first.batch_id or line.direction != first.direction or line.uncertain
                       or line.account_id != account.id or line.company_id != account.company_id for line in members)
                or sum(line.amount for line in members) != amount):
            continue
        rows = [entries.get(ledger_id) for ledger_id in ledger_ids]
        if (any(row is None or row.id in deleted or not _same_side(row, first, account) for row in rows)
                or sum(row.amount for row in rows) != amount
                or any(claims[ledger_id, first.direction] != {key} for ledger_id in ledger_ids)):
            continue
        result.update(line.id for line in members)
    return result


def grouped_ledger_ids(s, ids=None):
    """{(ledger id, direction)} that a line group of a committed statement accounts for (for «linked elsewhere»)."""
    result = set()
    query = select(BankStatementLine).join(BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
        BankStatementBatch.status == 'committed', BankStatementLine.ledger_id.is_not(None),
        BankStatementLine.review_note.like(f'%"{GROUP_KEY}"%'))
    wanted = set(ids) if ids is not None else None
    for line in s.scalars(query):
        value = group_binding(line)
        if value is None:
            continue
        for key in value['ledger_ids']:
            if wanted is None or key in wanted:
                result.add((key, line.direction))
    return result
