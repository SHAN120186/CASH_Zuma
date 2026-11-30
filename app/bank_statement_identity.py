"""Account and currency checks shared by statement import and comparison.

2.41.0: «Перенести операции на другой банк» leaves a move record per old card
(`company:{cid}:bank_move_{source}`). Every bank number recorded there still
belongs to the old card's identity, also while its statements from the cutoff
sit on the new card: the pair exempts each other from «one number, one card»,
and the period decides the owner (before the cutoff the old card, from the
cutoff the new card). Cards without a move record keep the old rule unchanged.
"""
import json
import re
from collections import namedtuple
from datetime import date

from fastapi import HTTPException
from sqlalchemy import select

from .bank_statement_models import BankStatementBatch

MOVE_KEY = re.compile(r'company:([0-9]+):bank_move_([0-9]+)')
Move = namedtuple('Move', 'source_id target_id cutoff numbers')
BINDING_CONFLICT = 'Банковский счёт уже связан с другим счётом сайта. Проверьте соответствие.'


def move_key(company_id, source_id):
    return f'company:{company_id}:bank_move_{source_id}'


def _parse(key, value, company_id):
    match = MOVE_KEY.fullmatch(key or '')
    if not match or int(match.group(1)) != company_id:
        return None
    try:
        data = json.loads(value)
        source_id, target_id = data['source_id'], data['target_id']
        numbers = data.get('account_numbers') or []
        if (type(source_id) is not int or type(target_id) is not int or source_id != int(match.group(2))
                or source_id == target_id or not isinstance(numbers, list)
                or any(not isinstance(number, str) for number in numbers)):
            return None
        return Move(source_id, target_id, date.fromisoformat(data['cutoff']), frozenset(numbers))
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


def bank_moves(s, company_id):
    """Move records of one company: one LIKE query, parsed by an exact pattern."""
    from .db import Setting
    if company_id is None:
        return []
    prefix = f'company:{company_id}:bank_move_'
    moves = []
    for key, value in s.execute(select(Setting.key, Setting.value).where(Setting.key.like(prefix + '%'))):
        move = _parse(key, value, company_id)
        if move is not None:
            moves.append(move)
    return moves


def move_record(s, company_id, source_id):
    """The record of one old card, or None (primary-key read)."""
    from .db import Setting
    row = s.get(Setting, move_key(company_id, source_id))
    return _parse(row.key, row.value, company_id) if row is not None else None


def refuse_moved_source(s, account, day):
    """An old card whose operations moved takes no new operation dated on or after the cutoff."""
    if account is None or account.kind != 'bank':
        return
    move = move_record(s, account.company_id, account.id)
    if move is not None and day >= move.cutoff:
        from .db import Account
        target = s.get(Account, move.target_id)
        raise HTTPException(409, f'С {move.cutoff:%d.%m.%Y} операции этого счёта ведутся на «{target.name if target else ""}». '
                                 'Проведите операцию на новом банке.')


def _canonical(moves, account_id, number):
    """The card a statement row belongs to by identity: a recorded number on the new card is the old card's."""
    for move in moves:
        if account_id == move.target_id and number in move.numbers:
            return move.source_id
    return account_id


def dated_owner(moves, number, day):
    """The card that holds a recorded bank number on `day`, or None when no move records the number."""
    for move in moves:
        if number in move.numbers:
            return move.target_id if day >= move.cutoff else move.source_id
    return None


def dated_identity(moves, account_id, number, day):
    """The card identity behind «`number` held by `account_id` on `day`».

    The dated owner of a recorded number (the old card before the cutoff, the new card from it) is the old card's
    identity, so evidence on either side of the cutoff compares equal. Any other card, number or date, and every
    card without a move record, is the card itself (the old rule)."""
    for move in moves:
        if number in move.numbers:
            return move.source_id if account_id == dated_owner([move], number, day) else account_id
    return account_id


def number_owner(s, company_id, number, period_from, period_to):
    """The card that owns a recorded bank number in this period, or None when no move records the number."""
    for move in bank_moves(s, company_id):
        if number not in move.numbers:
            continue
        if period_from >= move.cutoff:
            return move.target_id
        if period_to < move.cutoff:
            return move.source_id
        raise HTTPException(409, f'Период выписки пересекает дату переноса операций {move.cutoff:%d.%m.%Y}. '
                                 'Загрузите выписки до и после этой даты отдельными файлами.')
    return None


def _check_period(s, moves, account, number, period):
    period_from, period_to = (value if isinstance(value, date) else date.fromisoformat(value) for value in period)
    from .db import Account
    for move in moves:
        if account.id == move.source_id and period_to >= move.cutoff:
            target = s.get(Account, move.target_id)
            raise HTTPException(409, f'С {move.cutoff:%d.%m.%Y} выписки этого счёта ведутся на «{target.name if target else ""}».')
        if account.id == move.target_id and number in move.numbers and period_from < move.cutoff:
            if period_to >= move.cutoff:
                raise HTTPException(409, f'Период выписки пересекает дату переноса операций {move.cutoff:%d.%m.%Y}. '
                                         'Загрузите выписки до и после этой даты отдельными файлами.')
            source = s.get(Account, move.source_id)
            raise HTTPException(409, f'Выписка до {move.cutoff:%d.%m.%Y} относится к старому банку «{source.name if source else ""}».')


def known_bindings(s, account, number, *, source_ready=False, moves=None):
    """Committed statements that decide whether `number` belongs to `account`, and whether any of them conflicts.

    Without a move record this is exactly the old rule: every statement of the card carries this number and every
    statement of this number sits on the card. A move record maps its numbers on the new card to the old card."""
    moves = bank_moves(s, account.company_id) if moves is None else moves
    owner = _canonical(moves, account.id, number)
    related = {account.id, owner}
    for move in moves:
        if account.id in (move.source_id, move.target_id):
            related.update((move.source_id, move.target_id))
    query = select(BankStatementBatch.account_id, BankStatementBatch.account_number, BankStatementBatch.owner_inn,
                   BankStatementBatch.currency).where(BankStatementBatch.status == 'committed',
        BankStatementBatch.account_id.in_(related) | (BankStatementBatch.account_number == number))
    if source_ready:
        query = query.where(BankStatementBatch.source_ready.is_(True))
    rows = [row for row in s.execute(query.distinct()).all()
            if row.account_number == number or _canonical(moves, row.account_id, row.account_number) == owner]
    conflict = any(_canonical(moves, row.account_id, row.account_number) != owner or row.account_number != number
                   for row in rows)
    return rows, conflict


def confirmed_bank_binding(s, account, number, owner_inn=None, period=None):
    moves = bank_moves(s, account.company_id)
    if period is not None and moves:
        _check_period(s, moves, account, number, period)
    known, conflict = known_bindings(s, account, number, moves=moves)
    if conflict:
        raise HTTPException(409, BINDING_CONFLICT)
    if owner_inn is not None and any(row.owner_inn != owner_inn for row in known):
        raise HTTPException(409, 'Реквизиты выписки расходятся с подтверждёнными реквизитами счёта.')
    return bool(known)


def check_statement_currency(account, source):
    # Uzbek corporate 202xx accounts carry a currency code in positions 6–8.
    # Only recognized codes in this account family supplement source metadata.
    number = source['account_number']
    encoded = None
    if re.fullmatch(r'202[0-9]{17}', number):
        encoded = {'000': 'UZS', '840': 'USD', '978': 'EUR'}.get(number[5:8])
    if any(value and value != account.currency for value in (source.get('currency'), encoded)):
        raise HTTPException(409, 'Валюта выписки расходится с валютой выбранного счёта.')
