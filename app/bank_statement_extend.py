"""2.46.0: «Заменить выписку» — a new bank file that repeats a confirmed statement and adds later days.

The bank gives the accountant one file for the whole month: 01.11–02.12 repeats every line of the confirmed
statement 01.11–26.11 and adds the days from 27.11. Confirming it as a second statement would turn every repeated
line into a possible duplicate. Instead the confirmed statement is extended IN PLACE: its lines, their links to
operations, requests and line groups and all the work done on them stay untouched (same ids); only the lines of
the new days are added to it, and its period, closing and totals become those of the new file. The draft is then
closed. No operation is created, changed or reversed here: the new lines are posted afterwards by the usual
«Повторная проверка» of the statement, with every usual check.

Refused unless the new file really is the old one plus later movements: same card, account number and currency,
the same opening at the shared start (a prefix in either file is verified and never imported twice), verified totals,
every old line in the intersection present (fingerprint and
occurrence), the days before the old last day identical one by one. The old last day may hold more lines in the new
file (the old file was taken while that day went on). Any other change of a past day by the bank stops the action.
"""
import hmac
import json
from collections import Counter
from datetime import timedelta
from hashlib import sha256

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from .bank_statement_models import BankStatementBatch, BankStatementLine
from .db import Account, Ledger, unit
from .security import jwt_key, session_user
from .services import _account_flow, _account_rows, account_balance, get, log, money

router = APIRouter()
ACTION = 'Выписка продлена новым файлом банка'


class ExtendConfirm(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: str = Field(pattern=r'^[0-9a-f]{64}$')
    confirm: bool


def _lines(s, batch_id):
    return list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch_id)
                          .order_by(BankStatementLine.line, BankStatementLine.id)))


def _turnover(rows):
    return (sum(line.amount for line in rows if line.direction == 'in'),
            sum(line.amount for line in rows if line.direction == 'out'))


def _verified_rows(batch, lines):
    # Verify the stored input again. A changed amount, date or reference must not
    # silently pass the overlap check under an old fingerprint.
    from .bank_statement_api import _fingerprint, _line_data
    credit, debit = _turnover(lines)
    return (batch.balance_matches and batch.declared_totals_match is True
            and (credit, debit) == (batch.credit_total, batch.debit_total)
            and batch.opening + credit - debit == batch.closing
            and all(line.company_id == batch.company_id and line.account_id == batch.account_id
                    and batch.period_from <= line.date <= batch.period_to
                    and line.direction in ('in', 'out') and line.amount > 0
                    and _fingerprint(batch.account_number, _line_data(line)) == line.fingerprint
                    for line in lines))


def _plan(s, draft, user):
    """The confirmed statement the draft extends, its lines and the draft's new lines — or HTTP 409 with the reason."""
    if draft.status != 'preview':
        raise HTTPException(409, 'Продлить можно только черновиком выписки.')
    if draft.created_by != user.id and user.role != 'admin':
        raise HTTPException(403, 'Продлить выписку может загрузивший файл сотрудник или администратор.')
    account = get(s, Account, draft.account_id)
    if account.archived or account.kind != 'bank' or account.currency != draft.currency:
        raise HTTPException(409, 'Счёт или валюта изменились. Проверьте настройки банковского счёта.')
    if not (draft.source_ready and draft.balance_matches and draft.declared_totals_match is True):
        raise HTTPException(409, 'Остатки или обороты нового файла не подтверждены. Исправьте файл до загрузки.')
    overlapping = list(s.scalars(select(BankStatementBatch).where(
        BankStatementBatch.status == 'committed', BankStatementBatch.account_id == account.id,
        BankStatementBatch.period_from <= draft.period_to, BankStatementBatch.period_to >= draft.period_from)
        .order_by(BankStatementBatch.period_from, BankStatementBatch.id)))
    if not overlapping:
        raise HTTPException(409, 'Подтверждённой выписки за эти дни нет: подтвердите файл обычным способом.')
    if len(overlapping) > 1:
        raise HTTPException(409, 'Новый файл пересекается с несколькими подтверждёнными выписками '
                                 f'({", ".join("№ " + str(item.id) for item in overlapping)}). Продлить можно только одну.')
    target = overlapping[0]
    if not target.source_ready:
        raise HTTPException(409, f'Итоги выписки № {target.id} не подтверждены: продлить её нельзя.')
    if (target.account_number, target.currency, target.owner_inn, target.company_id) != (
            draft.account_number, draft.currency, draft.owner_inn, draft.company_id):
        raise HTTPException(409, f'Новый файл относится к другому банковскому счёту, чем выписка № {target.id}.')
    if (target.period_from < draft.period_from and draft.period_from >= target.period_to) or (
            target.period_from == draft.period_from and target.opening != draft.opening):
        raise HTTPException(409, f'Новый файл должен начинаться с того же дня и того же остатка, что и выписка № {target.id} '
                                 f'({target.period_from:%d.%m.%Y}, {money(target.opening)}).')
    if draft.period_to < target.period_to:
        raise HTTPException(409, f'Новый файл короче выписки № {target.id}: заменить ею выписку нельзя.')
    old = _lines(s, target.id)
    fresh = _lines(s, draft.id)
    overlap = old
    if target.period_from < draft.period_from:
        # A rolling export starts inside the confirmed period. Require a
        # complete earlier day, a common movement, and an exact opening bridge.
        if not _verified_rows(target, old) or not _verified_rows(draft, fresh):
            raise HTTPException(409, 'Остатки или обороты нового файла не подтверждены. Исправьте файл до загрузки.')
        credit, debit = _turnover(
            [line for line in old if line.date < draft.period_from])
        overlap = [line for line in old if line.date >= draft.period_from]
        if not overlap or target.opening + credit - debit != draft.opening:
            raise HTTPException(409, 'Новый файл не подтверждает остаток на начало общего периода.')
    if draft.period_from < target.period_from:
        if not _verified_rows(target, old) or not _verified_rows(draft, fresh):
            raise HTTPException(409, 'Остатки или обороты нового файла не подтверждены. Исправьте файл до загрузки.')
        earlier = [line for line in fresh if line.date < target.period_from]
        credit, debit = _turnover(earlier)
        if draft.opening + credit - debit != target.opening:
            raise HTTPException(409, 'Остаток нового файла на начало проведённой выписки не совпадает с её начальным остатком.')
        if any(line.ledger_id is not None or line.request_id is not None for line in earlier):
            raise HTTPException(409, 'В черновике есть строки, уже связанные с операциями. Обновите черновик и повторите.')
        fresh = [line for line in fresh if line.date >= target.period_from]
    key = lambda line: (line.fingerprint, line.occurrence)
    # Every previously confirmed line in the overlap is in the new file. Days before its last day are identical; its last
    # day may have gone on after the old file was taken (later movements of that day), and the new days follow.
    before_last = Counter(key(line) for line in fresh if line.date < target.period_to)
    old_before_last = Counter(key(line) for line in overlap if line.date < target.period_to)
    lost = Counter(key(line) for line in overlap) - Counter(key(line) for line in fresh)
    if lost or before_last != old_before_last:
        extra = sum((before_last - old_before_last).values())
        raise HTTPException(409, f'Банк изменил строки прошлых дней выписки № {target.id}: в новом файле нет '
                                 f'{sum(lost.values())} и есть {extra} других строк за '
                                 f'{target.period_from:%d.%m.%Y}–{target.period_to:%d.%m.%Y}. '
                                 'Продлить выписку нельзя: проверьте файл с бухгалтером.')
    kept = Counter(key(line) for line in overlap)
    new = []
    for line in fresh:
        if kept[key(line)]:
            kept[key(line)] -= 1
        else:
            new.append(line)
    if not new:
        raise HTTPException(409, f'Новый файл не добавляет строк к выписке № {target.id}.')
    if draft.period_from != target.period_from:
        # An additional identical occurrence on the last day cannot be
        # distinguished from an accidental repeat of an already booked debit.
        previous = {line.fingerprint for line in old}
        if any(line.fingerprint in previous for line in new):
            raise HTTPException(409, 'В новом файле есть дополнительный повтор ранее учтённой строки. Требуется проверка.')
        credit, debit = _turnover(new)
        if target.closing + credit - debit != draft.closing:
            raise HTTPException(409, 'Остатки или обороты нового файла не подтверждены. Исправьте файл до загрузки.')
    if any(line.ledger_id is not None or (line.request_id is not None and line.status != 'auto_pay_candidate')
           for line in new):
        raise HTTPException(409, 'В черновике есть строки, уже связанные с операциями. Обновите черновик и повторите.')
    later = s.scalar(select(BankStatementBatch.id).where(
        BankStatementBatch.status == 'committed', BankStatementBatch.account_id == account.id,
        BankStatementBatch.id != target.id, BankStatementBatch.period_from > target.period_to).limit(1))
    if later:
        raise HTTPException(409, f'После выписки № {target.id} уже подтверждена выписка № {later}. Продлить нельзя.')
    return account, target, old, new


def _daily(s, account, target, draft, new):
    """The old close already includes its last day. Only add the incremental rows."""
    start, end = target.period_to, draft.period_to
    bank = target.closing
    book = account_balance(s, account, start)
    journal = dict(s.execute(select(Ledger.date, func.sum(_account_flow(account))).where(
        _account_rows(account), Ledger.date > start, Ledger.date <= end).group_by(Ledger.date)).all())
    incoming, outgoing, counts = Counter(), Counter(), Counter()
    for line in new:
        (incoming if line.direction == 'in' else outgoing)[line.date] += line.amount
        counts[line.date] += 1
    days = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        bank += incoming[day] - outgoing[day]
        book += int(journal.get(day, 0))
        days.append(dict(date=str(day), added=counts[day], bank=money(bank),
                         book=money(book), difference=money(bank - book)))
    return days


def _view(target, draft, old, new):
    credit = sum(line.amount for line in new if line.direction == 'in')
    debit = sum(line.amount for line in new if line.direction == 'out')
    return {'draft_id': draft.id, 'target_id': target.id, 'target_filename': target.filename,
            'old_period': [str(target.period_from), str(target.period_to)],
            'new_period': [str(target.period_from), str(draft.period_to)],
            'file_start': str(draft.period_from), 'opening': money(target.opening),
            'last_day_added': sum(line.date == target.period_to for line in new),
            'kept_lines': len(old), 'new_lines': len(new),
            'new_credit_total': money(credit), 'new_debit_total': money(debit),
            'old_closing': money(target.closing), 'new_closing': money(draft.closing)}


def _token(user, target, draft, old, new, days):
    content = {'user': user.id, 'target': target.id, 'draft': draft.id, 'sha': [target.sha256, draft.sha256],
               'period': [(str(b.period_from), str(b.period_to), b.opening, b.closing,
                           b.credit_total, b.debit_total) for b in (target, draft)],
               'days': days, 'old': sorted(line.id for line in old),
               'new': sorted((line.id, line.fingerprint, line.occurrence) for line in new),
               'linked': sorted((line.id, line.ledger_id or 0, line.status) for line in old)}
    payload = json.dumps(content, sort_keys=True, separators=(',', ':')).encode()
    return hmac.new(jwt_key().encode(), b'extend:' + payload, sha256).hexdigest()


@router.post('/api/bank-statements/{id}/extend/preview')
def extend_preview(id: int, request: Request):
    with unit() as s:
        user, _ = session_user(s, request, ('pay_bank', 'import'))
        draft = get(s, BankStatementBatch, id)
        account, target, old, new = _plan(s, draft, user)
        days = _daily(s, account, target, draft, new)
        return {**_view(target, draft, old, new), 'days': days,
                'token': _token(user, target, draft, old, new, days)}


@router.post('/api/bank-statements/{id}/extend/commit')
def extend_commit(id: int, data: ExtendConfirm, request: Request):
    if not data.confirm:
        raise HTTPException(422, 'Подтвердите продление выписки.')
    from .bank_statement_api import _classify, _previous_fingerprints
    from .bank_statement_guard import refresh_batches, set_statement_reconciliation
    with unit(True) as s:
        user, _ = session_user(s, request, ('pay_bank', 'import'))
        draft = get(s, BankStatementBatch, id)
        account, target, old, new = _plan(s, draft, user)
        days = _daily(s, account, target, draft, new)
        if not hmac.compare_digest(data.token, _token(user, target, draft, old, new, days)):
            raise HTTPException(409, 'Выписка или черновик изменились. Проверьте продление заново.')
        plan = _view(target, draft, old, new)
        before = {'period_to': str(target.period_to), 'closing': money(target.closing),
                  'credit_total': money(target.credit_total), 'debit_total': money(target.debit_total),
                  'filename': target.filename, 'sha256': target.sha256, 'lines': len(old)}
        # The new days join the confirmed statement; line numbers continue after its last line.
        start = max((line.line for line in old), default=0)
        for index, line in enumerate(new, 1):
            line.batch_id = target.id
            line.line = start + index
            line.request_id = None  # a draft suggestion is recomputed under the confirmed batch
            line.status = 'review'; line.reason = ''; line.classification = ''
            line.review_note = ''; line.reviewed_by = None; line.reviewed_at = None
        target.period_to = draft.period_to
        target.closing = draft.closing
        # File-level totals also include the prefix that does not belong to this batch.
        credit, debit = _turnover(new)
        target.credit_total += credit
        target.debit_total += debit
        target.declared_totals_match = draft.declared_totals_match
        target.balance_matches = draft.balance_matches
        target.filename = draft.filename
        target.sha256 = draft.sha256
        draft.status = 'deleted'
        s.flush()
        # The usual first look at the new lines (possible repeats inside the file, request candidates), as on upload.
        _classify(s, new, account, _previous_fingerprints(s, target), user)
        s.flush()
        set_statement_reconciliation(s, target, False, user)
        s.flush()
        refresh_batches(s, user, {account.id}, target.period_from)
        detail = {'draft_id': draft.id, 'before': before, 'after': plan}
        log(s, user, ACTION, 'bank_statement', target.id, json.dumps(detail, ensure_ascii=False))
        log(s, user, 'Черновик выписки закрыт: его строки добавлены в подтверждённую выписку', 'bank_statement', draft.id,
            json.dumps({'target_id': target.id, 'moved_lines': len(new)}, ensure_ascii=False))
        return {'target_id': target.id, 'added_lines': len(new), 'period_to': str(target.period_to),
                'closing': money(target.closing)}
