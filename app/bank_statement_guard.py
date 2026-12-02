"""Block manual request payments while a confirmed statement is unreconciled.

One durable marker per company/account/batch prevents resolving one statement
from accidentally releasing another. Callers must hold the shared write guard;
the account's regular journal correction routes remain untouched.
"""
import json

from fastapi import HTTPException
from sqlalchemy import select

from .db import Account, Ledger, Setting
from .bank_statement_models import BankStatementBatch, BankStatementLine

CREATED_BANK_STATUSES = frozenset({'auto_paid', 'manual_paid', 'auto_income_posted',
    'auto_fee_posted', 'auto_interest_posted', 'auto_outgoing_posted',
    'historical_transfer_posted', 'historical_request_paid', 'manual_distinct_income'})
REQUEST_PAID_BANK_STATUSES = frozenset({'auto_paid', 'paid_match', 'manual_paid',
    'manual_match', 'historical_request_paid'})


def _prefix(company_id, account_id):
    return f'bsu:{company_id}:{account_id}:'


def _key(batch):
    return f'{_prefix(batch.company_id, batch.account_id)}{batch.id}'


def set_statement_reconciliation(s, batch, fully_reconciled, user, *, earlier_only=False):
    """Set or clear only this committed statement's marker inside the write transaction.

    ``earlier_only`` (2.45.0, display only — no posting, hold or balance code reads it): the statement is posted
    completely and differs from the bank only by lines still waiting in EARLIER statements of the card."""
    from .services import get, log
    if type(fully_reconciled) is not bool or batch.status != 'committed' or not batch.source_ready:
        raise ValueError('A committed, source-ready statement and an explicit reconciliation result are required.')
    account = get(s, Account, batch.account_id)
    if account.company_id != batch.company_id or (
            s.info.get('company_id') is not None and s.info['company_id'] != batch.company_id):
        raise HTTPException(404, 'Счёт выписки не найден в выбранной компании.')
    key = _key(batch)
    marker = s.get(Setting, key)
    if fully_reconciled:
        if marker:
            s.delete(marker)
            log(s, user, 'Сверена банковская выписка', 'bank_statement', batch.id,
                json.dumps({'account_id': account.id}, ensure_ascii=False))
    else:
        value = json.dumps({'batch_id': batch.id, 'account_id': account.id,
            'company_id': batch.company_id, 'period_from': str(batch.period_from),
            'period_to': str(batch.period_to), **({'earlier_only': True} if earlier_only else {})},
            sort_keys=True, separators=(',', ':'))
        if marker is None:
            s.add(Setting(key=key, value=value))
            log(s, user, 'Банковская выписка требует сверки', 'bank_statement', batch.id,
                json.dumps({'account_id': account.id}, ensure_ascii=False))
        else:
            marker.value = value


def unreconciled_statements(s, account):
    """List markers for this account only, scoped by the current company."""
    if s.info.get('company_id') is not None and s.info['company_id'] != account.company_id:
        raise HTTPException(404, 'Счёт не найден в выбранной компании.')
    prefix = _prefix(account.company_id, account.id)
    return list(s.scalars(select(Setting).where(Setting.key.like(prefix + '%'))))


def unreconciled_account_counts(s):
    """One query for the selected company, rather than one per bank account."""
    company_id = s.info.get('company_id')
    if company_id is None:
        return {}
    prefix = f'bsu:{company_id}:'
    result = {}
    for key in s.scalars(select(Setting.key).where(Setting.key.like(prefix + '%'))):
        pieces = key[len(prefix):].split(':')
        if len(pieces) == 2 and all(piece.isdigit() for piece in pieces):
            account_id = int(pieces[0])
            result[account_id] = result.get(account_id, 0) + 1
    return result


def unreconciled_account_split(s):
    """({account_id: marked statements}, {account_id: of them posted completely and waiting only for lines of
    earlier statements}) for the selected company, from one query."""
    company_id = s.info.get('company_id')
    if company_id is None:
        return {}, {}
    prefix = f'bsu:{company_id}:'
    total, waiting = {}, {}
    for key, value in s.execute(select(Setting.key, Setting.value).where(Setting.key.like(prefix + '%'))):
        pieces = key[len(prefix):].split(':')
        if len(pieces) == 2 and all(piece.isdigit() for piece in pieces):
            account_id = int(pieces[0])
            total[account_id] = total.get(account_id, 0) + 1
            if '"earlier_only":true' in (value or ''):
                waiting[account_id] = waiting.get(account_id, 0) + 1
    return total, waiting


def earlier_only_batch_ids(s):
    """The marked statements of the selected company that only wait for lines of earlier statements."""
    company_id = s.info.get('company_id')
    if company_id is None:
        return set()
    prefix = f'bsu:{company_id}:'
    result = set()
    for key, value in s.execute(select(Setting.key, Setting.value).where(Setting.key.like(prefix + '%'))):
        pieces = key[len(prefix):].split(':')
        if len(pieces) == 2 and all(piece.isdigit() for piece in pieces) and '"earlier_only":true' in (value or ''):
            result.add(int(pieces[1]))
    return result


def unreconciled_batch_ids(s):
    """Keep fully reviewed batches reachable until their closing balance is confirmed."""
    company_id = s.info.get('company_id')
    if company_id is None:
        return set()
    prefix = f'bsu:{company_id}:'
    result = set()
    for key in s.scalars(select(Setting.key).where(Setting.key.like(prefix + '%'))):
        pieces = key[len(prefix):].split(':')
        if len(pieces) == 2 and all(piece.isdigit() for piece in pieces):
            result.add(int(pieces[1]))
    return result


def require_reconciled_for_manual_payment(s, account):
    """Only call for manual request payments; never for regular corrections."""
    if unreconciled_statements(s, account):
        raise HTTPException(409, 'Счёт ожидает сверки банковской выписки. '
                            'Сверьте выписку перед новой оплатой заявки.')


def refresh_reconciliation_after_reversal(s, user, entry):
    """A reversed bank fact is pending again, including its conservative debit hold.

    Called under the same write guard after flushing the inverse. Cover both
    transfer accounts and later statement openings, not just directly linked
    rows. Whole-statement deletion invokes this only after all inverses are
    flushed and its own batch is marked deleted, so only surviving batches refresh.
    """
    refresh_batches(s, user, {entry.account_id, entry.to_account_id} - {None}, entry.date)


def refresh_after_manual(s, user, accounts, day):
    """2.44.0: an operation recorded by hand inside (or before the end of) a confirmed statement period changes the
    book balance at its end; the marks of the bank account's statements ending on or after `day` are recomputed.
    Nothing is read when no such statement exists (the ordinary case: an operation dated today)."""
    ids = {account.id for account in accounts if account.kind == 'bank'}
    if not ids:
        return
    touched = set(s.scalars(select(BankStatementBatch.account_id).where(
        BankStatementBatch.status == 'committed', BankStatementBatch.source_ready.is_(True),
        BankStatementBatch.account_id.in_(ids), BankStatementBatch.period_to >= day)))
    if touched:
        s.flush()
        refresh_batches(s, user, touched, day)


def settle_marks(s, user, account_id, since):
    """2.44.0: after a line is accounted for again (a recheck, a match, a transfer link), recompute the marks «ожидает
    сверки» the statements of the account ending on or after `since` ALREADY carry: a return to review raised them on
    every later statement.

    2.45.0: a statement without a mark is recomputed too when its bank opening no longer equals the book — a line
    of an earlier statement was resolved or returned, and the lines waiting before this statement no longer net to
    zero. A statement whose opening equals the book is not touched: this never raises a mark there."""
    from sqlalchemy import func
    from .services import _account_flow, _account_rows, get
    marked = unreconciled_batch_ids(s)
    batches = list(s.scalars(select(BankStatementBatch).where(
        BankStatementBatch.status == 'committed', BankStatementBatch.source_ready.is_(True),
        BankStatementBatch.account_id == account_id, BankStatementBatch.period_to >= since)))
    wanted = {batch.id for batch in batches if batch.id in marked}
    unmarked = [batch for batch in batches if batch.id not in marked]
    if unmarked:
        account = get(s, Account, account_id)
        # The book at the start of each of these periods from one read of the card's daily turnover.
        last = max(batch.period_from for batch in unmarked)
        turnover = sorted((day, int(total or 0)) for day, total in s.execute(
            select(Ledger.date, func.sum(_account_flow(account))).where(Ledger.date < last, _account_rows(account))
            .group_by(Ledger.date)))
        for batch in unmarked:
            if batch.period_from < account.opening_date:
                continue
            book = account.opening + sum(total for day, total in turnover if day < batch.period_from)
            if book != batch.opening:
                wanted.add(batch.id)
    if wanted:
        refresh_batches(s, user, {account_id}, since, only=wanted)


def refresh_batches(s, user, account_ids, since, *, balances=None, only=None):
    """Recompute and store the marker of every committed, source-ready statement of these accounts ending on or
    after `since`. Returns {batch_id: summary}. Callers hold the shared write guard and have flushed their changes.
    `balances` optionally supplies the journal figures of _posting_summary from the same flushed state.

    2.45.0: the lines still waiting in earlier statements of a card are read once for the pass (a WaitingIndex), not
    once per statement: statements outside the pass that carry the mark and can hold an unaccounted line are read
    up front; every statement of the pass that keeps or gets the mark is added as the pass goes (in period order,
    so a statement always sees the earlier ones)."""
    from .bank_statement_api import _line_data, _posting_summary
    from .bank_statement_carry import WaitingIndex, marked_batch_ids, open_batch_ids
    from .services import get
    result = {}
    ids = set(account_ids) - {None}
    if not ids:
        return result
    batches = [batch for batch in s.scalars(select(BankStatementBatch).where(
        BankStatementBatch.status == 'committed', BankStatementBatch.source_ready.is_(True),
        BankStatementBatch.account_id.in_(ids), BankStatementBatch.period_to >= since)
        .order_by(BankStatementBatch.period_from, BankStatementBatch.id)) if only is None or batch.id in only]
    indexes = {}

    def index_of(account):
        if account.id not in indexes:
            index = indexes[account.id] = WaitingIndex()
            inside = {batch.id for batch in batches if batch.account_id == account.id}
            outside = open_batch_ids(s, marked_batch_ids(s, account) - inside)
            if outside:
                for other in s.scalars(select(BankStatementBatch).where(
                        BankStatementBatch.id.in_(sorted(outside)), BankStatementBatch.status == 'committed',
                        BankStatementBatch.source_ready.is_(True), BankStatementBatch.account_id == account.id,
                        BankStatementBatch.company_id == account.company_id).order_by(BankStatementBatch.id)):
                    rows = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == other.id)
                                          .order_by(BankStatementLine.id)))
                    index.add(account, rows, accounted_line_ids(s, rows, account))
        return indexes[account.id]

    for batch in batches:
        account = get(s, Account, batch.account_id)
        lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch.id)))
        accounted = accounted_line_ids(s, lines, account)
        index = None if balances else index_of(account)
        summary = _posting_summary(s, batch, lines, account, [_line_data(line) for line in lines], scope='result',
                                   balances=balances, accounted=accounted,
                                   waiting=None if index is None else index.before(batch, account))
        complete = bool(summary['partial_allowed'] and summary['pending']['count'] == 0
            and summary['ledger_closing'] == summary['bank_closing'])
        # 2.45.0: a statement posted completely over lines still waiting in earlier statements keeps the mark (its
        # book closing differs from the bank) and says so: there is nothing to do in this statement itself.
        earlier_only = bool(not complete and summary['partial_allowed'] and summary['pending']['count'] == 0
            and summary['ready']['count'] == 0 and summary['carried'] != '0.00')
        set_statement_reconciliation(s, batch, complete, user, earlier_only=earlier_only)
        if index is not None and not complete:
            index.add(account, lines, accounted)      # it carries the mark: what waits in it explains later ones
        result[batch.id] = summary
    return result


def matching_payment_date(line, entry):
    """An explicit link pins the accounting date the reviewer actually saw."""
    return (entry.date == line.date or
            (line.status == 'manual_match' and line.request_id == entry.request_id
             and line.request_id is not None and line.classification == f'paid:{entry.date}'))


def accounted_line_ids(s, lines, account, *, entries=None, deleted=None):
    """Bank rows backed by a unique, active ledger movement on the correct side.

    ``entries`` ({id: active effective_cashflows row}) and ``deleted`` (2.41.0)
    are the same reads prefetched once for many statements; the rules do not change.
    """
    from collections import Counter
    from .services import deleted_ledger_ids, effective_cashflows
    if entries is None:
        ids = {line.ledger_id for line in lines if line.ledger_id is not None}
        entries = {entry.id: entry for entry in s.scalars(effective_cashflows(s).where(
            Ledger.id.in_(ids)))} if ids else {}
    if deleted is None:
        deleted = deleted_ledger_ids(s)
    ties = Counter((line.ledger_id, line.direction) for line in lines if line.ledger_id is not None)
    from .bank_statement_cash_funding import MATCHED as FUNDING_MATCHED, accounted_funding_line_ids
    from .bank_statement_line_group import accounted_group_line_ids, group_binding, repeat_binding
    result = accounted_funding_line_ids(s, lines, account)
    # 2.42.0: one bank line for several operations or several lines for one operation, confirmed by a person.
    result |= accounted_group_line_ids(s, lines, account, entries=entries, deleted=deleted)
    for line in lines:
        # A gross bank debit can represent the net transfer plus its fee. The
        # compound validator proves both active legs instead of comparing the
        # gross source amount to just the transfer's net Ledger amount.
        if line.status == FUNDING_MATCHED or group_binding(line) is not None or repeat_binding(line) is not None:
            continue
        entry = entries.get(line.ledger_id)
        if (not entry or entry.id in deleted or line.account_id != account.id
                or line.company_id != account.company_id or not matching_payment_date(line, entry) or entry.amount != line.amount
                or ties[(entry.id, line.direction)] != 1):
            continue
        same_side = ((entry.kind == line.direction and entry.account_id == account.id)
            or (entry.kind == 'transfer' and ((line.direction == 'out' and entry.account_id == account.id)
                or (line.direction == 'in' and entry.to_account_id == account.id))))
        if same_side:
            result.add(line.id)
    return result


def read_pending_bank_debit_holds(s, accounts, upto=None, *, marker_counts=None):
    """Skip empty marker lookups in one read response, without caching money.

    Counts must come from this session's selected company, independently of any
    role-based presentation filtering. Marked accounts retain the full scalar
    reconciliation checks; payment/write callers continue using that helper.
    """
    accounts = list(accounts)
    company_id = s.info.get('company_id')
    if company_id is None:
        return {a.id: pending_bank_debit_hold(s, a, upto) for a in accounts}
    if any(a.company_id != company_id for a in accounts):
        raise HTTPException(404, 'Счёт не найден в выбранной компании.')
    if not accounts:
        return {}
    counts = unreconciled_account_counts(s) if marker_counts is None else marker_counts
    return {a.id: pending_bank_debit_hold(s, a, upto) if counts.get(a.id, 0) else 0
            for a in accounts}


def pending_bank_debit_hold(s, account, upto=None):
    """Minor-unit hold for unaccounted bank debits, never credit pending income.

    The raw ledger remains the financial record. Manual spending/availability
    callers subtract this hold; signed statement processors keep their ordinary
    raw balance checks because they are accounting for these same bank debits.
    Overlapping unresolved statements may conservatively reserve twice.
    """
    from .clock import today
    markers = unreconciled_statements(s, account)
    if not markers:
        return 0
    batch_ids = []
    for marker in markers:
        suffix = marker.key.rsplit(':', 1)[-1]
        if suffix.isdigit():
            batch_ids.append(int(suffix))
    if not batch_ids:
        return 0
    lines = list(s.scalars(select(BankStatementLine).join(BankStatementBatch,
        BankStatementBatch.id == BankStatementLine.batch_id).where(
        BankStatementBatch.id.in_(batch_ids), BankStatementBatch.status == 'committed',
        BankStatementBatch.account_id == account.id, BankStatementBatch.company_id == account.company_id,
        BankStatementLine.account_id == account.id, BankStatementLine.company_id == account.company_id,
        BankStatementLine.direction == 'out', BankStatementLine.date <= (upto or today()))))
    # Per statement (2.45.0: several statements of a card are marked at once while an earlier line waits): a debit
    # posted in one statement and its resolved repeat in another claim the same operation, and asked together
    # neither would count as accounted.
    from .services import deleted_ledger_ids, effective_cashflows
    by_batch = {}
    for line in lines:
        by_batch.setdefault(line.batch_id, []).append(line)
    # The operations and the deletion registry are read once for every statement (not once per statement).
    ids = {line.ledger_id for line in lines if line.ledger_id is not None}
    entries = {entry.id: entry for entry in s.scalars(effective_cashflows(s).where(Ledger.id.in_(ids)))} if ids else {}
    deleted = deleted_ledger_ids(s)
    accounted = set()
    for rows in by_batch.values():
        accounted |= accounted_line_ids(s, rows, account, entries=entries, deleted=deleted)
    return sum(line.amount for line in lines if line.id not in accounted)
