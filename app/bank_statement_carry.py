"""2.45.0: lines still waiting in earlier confirmed statements explain the opening of the next statement.

The bank opening of a statement may differ from the book by movements the bank made BEFORE the period and the book
does not hold yet: lines of other confirmed statements of the same card that no active operation accounts for. The
statement is posted when the difference equals ALL of them to the tiyin — never a subset: equal amounts would let a
coincidence hide a second posting. Any other difference stops the statement exactly as before (the program never
adjusts a balance by itself).

Nothing is stored: every check recomputes the waiting lines from the statements and the journal.
"""
from collections import Counter, defaultdict
from contextlib import contextmanager

from sqlalchemy import select

from .bank_statement_models import BankStatementBatch, BankStatementLine


def _empty():
    return {'count': 0, 'credit_total': 0, 'debit_total': 0, 'net': 0, 'doubtful': 0}


class WaitingIndex:
    """Bank movements of confirmed statements the book does not hold yet, by card.

    Built from (card, lines of ONE statement, the ids accounted_line_ids returned for exactly those lines): the
    helper counts how many of the lines it is given claim one operation, so it is always asked per statement.
    A line counts when it belongs to its statement's daily turnover (``include_in_daily``); one copy per
    (fingerprint, occurrence), and a movement any copy of which is accounted is in the book.
    A possible repeat (``uncertain``) counts only when its own statement holds the same row more than once: the
    file's totals prove the bank moved the money each time (identical rows of one validated file, or a second
    movement next to the copy of an earlier statement). Any other possible repeat is ``doubtful`` — the same
    payment order with other details may be one movement shown twice — and never explains a difference.
    """

    def __init__(self):
        self.groups = defaultdict(dict)     # account_id -> {(fingerprint, occurrence): {'line', 'done'}}
        self.doubtful = defaultdict(list)   # account_id -> [date]

    def add(self, account, lines, accounted, *, excluded=()):
        groups = self.groups[account.id]
        repeats = Counter(line.fingerprint for line in lines)
        for line in lines:
            if line.account_id != account.id or line.company_id != account.company_id or not line.include_in_daily:
                continue
            done = line.id in accounted or line.id in excluded
            if line.uncertain and repeats[line.fingerprint] < 2:
                if not done:
                    self.doubtful[account.id].append(line.date)
                continue
            group = groups.setdefault((line.fingerprint, line.occurrence), {'line': line, 'done': False})
            group['done'] = group['done'] or done

    def open_prints(self, account):
        return {key[0] for key, group in self.groups[account.id].items() if not group['done']}

    def before(self, batch, account):
        """The movements dated from the card's opening date up to the day before the statement's period."""
        result = _empty()
        if account.id != batch.account_id or batch.period_from <= account.opening_date:
            return result
        for group in self.groups.get(account.id, {}).values():
            line = group['line']
            if group['done'] or line.batch_id == batch.id or not account.opening_date <= line.date < batch.period_from:
                continue
            result['count'] += 1
            result['credit_total' if line.direction == 'in' else 'debit_total'] += line.amount
        result['doubtful'] = sum(1 for day in self.doubtful.get(account.id, ())
                                 if account.opening_date <= day < batch.period_from)
        result['net'] = result['credit_total'] - result['debit_total']
        return result


@contextmanager
def waiting_memo(s):
    """Inside one evaluation or one posting of a statement the lines waiting in EARLIER statements cannot change
    (the statement's own postings are dated inside its period and touch no line of another statement): the waiting
    figures are read once per statement instead of once per opening check. The book opening is still read each
    time, so a change of the book is seen at once."""
    outer = s.info.get('_earlier_waiting')
    if outer is None:
        s.info['_earlier_waiting'] = {}
    try:
        yield
    finally:
        if outer is None:
            s.info.pop('_earlier_waiting', None)


def marked_batch_ids(s, account):
    """The statements of the card that carry the mark «ожидает сверки» (bank_statement_guard)."""
    from .db import Setting
    marked = set()
    for key in s.scalars(select(Setting.key).where(Setting.key.like(f'bsu:{account.company_id}:{account.id}:%'))):
        suffix = key.rsplit(':', 1)[-1]
        if suffix.isdigit():
            marked.add(int(suffix))
    return marked


def open_batch_ids(s, batch_ids, window=()):
    """Of these statements — the ones that can hold an unaccounted line (inside ``window``): a line no operation is
    linked to, or a line whose operation was reversed (a deleted operation is its original plus the reversal).

    A statement posted completely — every line linked to a live operation — holds nothing that waits and is not
    read at all: while one old line waits, every later statement of the card keeps the mark, and reading each of
    them on every check would grow with the square of their number. Leaving a statement out can only shrink the
    waiting set, i.e. refuse."""
    from sqlalchemy import exists, or_
    from sqlalchemy.orm import aliased
    from .db import Ledger
    if not batch_ids:
        return set()
    reversal = aliased(Ledger)
    return set(s.scalars(select(BankStatementLine.batch_id).where(
        BankStatementLine.batch_id.in_(sorted(batch_ids)), *window,
        or_(BankStatementLine.ledger_id.is_(None),
            exists().where(reversal.reversal_of == BankStatementLine.ledger_id))).distinct()))


def earlier_waiting(s, batch, account, *, exclude_line_ids=()):
    """Bank movements dated before this statement's period that the book does not hold yet: lines of OTHER
    confirmed, source-ready statements of this card (see WaitingIndex). Read-only.

    ``exclude_line_ids``: lines a caller is about to account for (a projected state).
    """
    from .bank_statement_guard import accounted_line_ids
    if account.id != batch.account_id or batch.period_from <= account.opening_date:
        return _empty()
    memo, key = s.info.get('_earlier_waiting'), (batch.id, account.id, tuple(sorted(exclude_line_ids)))
    if memo is not None and key in memo:
        return dict(memo[key])
    result = _read_earlier_waiting(s, batch, account, exclude_line_ids)
    if memo is not None:
        memo[key] = dict(result)
    return result


def _read_earlier_waiting(s, batch, account, exclude_line_ids):
    from .bank_statement_guard import accounted_line_ids
    earlier = set(s.scalars(select(BankStatementBatch.id).where(
        BankStatementBatch.status == 'committed', BankStatementBatch.source_ready.is_(True),
        BankStatementBatch.account_id == account.id, BankStatementBatch.company_id == account.company_id,
        BankStatementBatch.id != batch.id, BankStatementBatch.period_from < batch.period_from)))
    if not earlier:
        return _empty()
    # Only statements that carry the mark «ожидает сверки»: every path that leaves a line unaccounted marks its
    # statement, and the hold of pending bank debits covers exactly the marked ones — so no debit explains an
    # opening without being held. A missing mark can only shrink the set, i.e. refuse.
    window = (BankStatementLine.account_id == account.id, BankStatementLine.company_id == account.company_id,
              BankStatementLine.date >= account.opening_date, BankStatementLine.date < batch.period_from)
    candidates = open_batch_ids(s, marked_batch_ids(s, account) & earlier, window)
    index, checked, excluded = WaitingIndex(), set(), set(exclude_line_ids)
    while candidates - checked:
        todo = sorted(candidates - checked)
        checked.update(todo)
        by_batch = defaultdict(list)
        for line in s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id.in_(todo))
                              .order_by(BankStatementLine.batch_id, BankStatementLine.id)):
            by_batch[line.batch_id].append(line)
        for lines in by_batch.values():
            if any(account.opening_date <= line.date < batch.period_from for line in lines):
                index.add(account, lines, accounted_line_ids(s, lines, account), excluded=excluded)
        # Another copy of a waiting movement in a statement not looked at yet (an unmarked one) may be the
        # accounted one: «in the book if any copy is».
        prints, rest = index.open_prints(account), earlier - checked
        if prints and rest:
            candidates |= set(s.scalars(select(BankStatementLine.batch_id).where(
                BankStatementLine.batch_id.in_(sorted(rest)), BankStatementLine.fingerprint.in_(sorted(prints)),
                *window).distinct()))
    return index.before(batch, account)


def opening_carry(s, batch, account, *, book_opening=None, waiting=None, exclude_line_ids=()):
    """How the bank opening of the statement relates to the book at the start of its period.

    ``None`` — the difference is not explained: the statement stops.
    ``0``    — the opening equals the book (the rule before 2.45.0; lines waiting in earlier statements, if any, are
               already recorded by hand).
    other    — bank opening minus book: the signed net (credits minus debits) of ALL movements still waiting in
               earlier confirmed statements of the card, equal to the difference to the tiyin.

    ``waiting``: the figures of earlier_waiting / WaitingIndex.before already computed from the same state.
    """
    from .services import day_start_balance
    if account.id != batch.account_id or batch.period_from < account.opening_date:
        return None
    if book_opening is None:
        book_opening = day_start_balance(s, account, batch.period_from)
    gap = batch.opening - book_opening
    if gap == 0:
        return 0
    if waiting is None:
        waiting = earlier_waiting(s, batch, account, exclude_line_ids=exclude_line_ids)
    return gap if waiting['count'] and gap == waiting['net'] else None


def waiting_view(waiting):
    """The figures a person sees: how many earlier lines wait and for how much."""
    from .services import money
    return {'count': waiting['count'], 'credit_total': money(waiting['credit_total']),
            'debit_total': money(waiting['debit_total']), 'doubtful': waiting['doubtful']}
