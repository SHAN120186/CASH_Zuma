"""2.46.0: «Заменить выписку» — a new bank file that repeats a confirmed statement and adds later days.

The bank gives the accountant one file for the whole month: 01.11–02.12 repeats every line of the confirmed
statement 01.11–26.11 and adds the days from 27.11. Confirming it as a second statement would turn every repeated
line into a possible duplicate. Instead the confirmed statement is extended IN PLACE: its lines, their links to
operations, requests and line groups and all the work done on them stay untouched (same ids); only the lines of
the new days are added to it, and its period, closing and totals become those of the new file. The draft is then
closed. No operation is created, changed or reversed here: the new lines are posted afterwards by the usual
«Повторная проверка» of the statement, with every usual check.

Refused unless the new file really is the old one plus later movements: same card, account number and currency,
the same start date and opening balance, the file's totals verified, every old line present (fingerprint and
occurrence), the days before the old last day identical one by one. The old last day may hold more lines in the new
file (the old file was taken while that day went on). Any other change of a past day by the bank stops the action.
"""
import hmac
import json
from collections import Counter
from hashlib import sha256

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .bank_statement_models import BankStatementBatch, BankStatementLine
from .db import Account, unit
from .security import jwt_key, session_user
from .services import get, log, money

router = APIRouter()
ACTION = 'Выписка продлена новым файлом банка'


class ExtendConfirm(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: str = Field(pattern=r'^[0-9a-f]{64}$')
    confirm: bool


def _lines(s, batch_id):
    return list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch_id)
                          .order_by(BankStatementLine.line, BankStatementLine.id)))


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
    if (target.account_number, target.currency) != (draft.account_number, draft.currency):
        raise HTTPException(409, f'Новый файл относится к другому банковскому счёту, чем выписка № {target.id}.')
    if target.period_from != draft.period_from or target.opening != draft.opening:
        raise HTTPException(409, f'Новый файл должен начинаться с того же дня и того же остатка, что и выписка № {target.id} '
                                 f'({target.period_from:%d.%m.%Y}, {money(target.opening)}).')
    if draft.period_to < target.period_to:
        raise HTTPException(409, f'Новый файл короче выписки № {target.id}: заменить ею выписку нельзя.')
    old = _lines(s, target.id)
    fresh = _lines(s, draft.id)
    key = lambda line: (line.fingerprint, line.occurrence)
    # Every line of the confirmed statement is in the new file. Days before its last day are identical; its last
    # day may have gone on after the old file was taken (later movements of that day), and the new days follow.
    before_last = Counter(key(line) for line in fresh if line.date < target.period_to)
    old_before_last = Counter(key(line) for line in old if line.date < target.period_to)
    lost = Counter(key(line) for line in old) - Counter(key(line) for line in fresh)
    if lost or before_last != old_before_last:
        extra = sum((before_last - old_before_last).values())
        raise HTTPException(409, f'Банк изменил строки прошлых дней выписки № {target.id}: в новом файле нет '
                                 f'{sum(lost.values())} и есть {extra} других строк за '
                                 f'{target.period_from:%d.%m.%Y}–{target.period_to:%d.%m.%Y}. '
                                 'Продлить выписку нельзя: проверьте файл с бухгалтером.')
    kept = Counter(key(line) for line in old)
    new = []
    for line in fresh:
        if kept[key(line)]:
            kept[key(line)] -= 1
        else:
            new.append(line)
    if not new:
        raise HTTPException(409, f'Новый файл не добавляет строк к выписке № {target.id}.')
    if any(line.ledger_id is not None or line.request_id is not None for line in new):
        raise HTTPException(409, 'В черновике есть строки, уже связанные с операциями. Обновите черновик и повторите.')
    later = s.scalar(select(BankStatementBatch.id).where(
        BankStatementBatch.status == 'committed', BankStatementBatch.account_id == account.id,
        BankStatementBatch.id != target.id, BankStatementBatch.period_from > target.period_to).limit(1))
    if later:
        raise HTTPException(409, f'После выписки № {target.id} уже подтверждена выписка № {later}. Продлить нельзя.')
    return account, target, old, new


def _view(target, draft, old, new):
    credit = sum(line.amount for line in new if line.direction == 'in')
    debit = sum(line.amount for line in new if line.direction == 'out')
    return {'draft_id': draft.id, 'target_id': target.id, 'target_filename': target.filename,
            'old_period': [str(target.period_from), str(target.period_to)],
            'new_period': [str(draft.period_from), str(draft.period_to)],
            'kept_lines': len(old), 'new_lines': len(new),
            'new_credit_total': money(credit), 'new_debit_total': money(debit),
            'old_closing': money(target.closing), 'new_closing': money(draft.closing)}


def _token(user, target, draft, old, new):
    content = {'user': user.id, 'target': target.id, 'draft': draft.id, 'sha': [target.sha256, draft.sha256],
               'period': [str(target.period_to), str(draft.period_to)],
               'old': sorted(line.id for line in old), 'new': sorted(line.id for line in new),
               'linked': sorted((line.id, line.ledger_id or 0, line.status) for line in old)}
    payload = json.dumps(content, sort_keys=True, separators=(',', ':')).encode()
    return hmac.new(jwt_key().encode(), b'extend:' + payload, sha256).hexdigest()


@router.post('/api/bank-statements/{id}/extend/preview')
def extend_preview(id: int, request: Request):
    with unit() as s:
        user, _ = session_user(s, request, ('pay_bank', 'import'))
        draft = get(s, BankStatementBatch, id)
        account, target, old, new = _plan(s, draft, user)
        return {**_view(target, draft, old, new), 'token': _token(user, target, draft, old, new)}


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
        if not hmac.compare_digest(data.token, _token(user, target, draft, old, new)):
            raise HTTPException(409, 'Выписка или черновик изменились. Проверьте продление заново.')
        before = {'period_to': str(target.period_to), 'closing': money(target.closing),
                  'credit_total': money(target.credit_total), 'debit_total': money(target.debit_total),
                  'filename': target.filename, 'sha256': target.sha256, 'lines': len(old)}
        # The new days join the confirmed statement; line numbers continue after its last line.
        start = max((line.line for line in old), default=0)
        for index, line in enumerate(new, 1):
            line.batch_id = target.id
            line.line = start + index
            line.status = 'review'; line.reason = ''; line.classification = ''
            line.review_note = ''; line.reviewed_by = None; line.reviewed_at = None
        target.period_to = draft.period_to
        target.closing = draft.closing
        target.credit_total = draft.credit_total
        target.debit_total = draft.debit_total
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
        detail = {'draft_id': draft.id, 'before': before, 'after': _view(target, draft, old, new)}
        log(s, user, ACTION, 'bank_statement', target.id, json.dumps(detail, ensure_ascii=False))
        log(s, user, 'Черновик выписки закрыт: его строки добавлены в подтверждённую выписку', 'bank_statement', draft.id,
            json.dumps({'target_id': target.id, 'moved_lines': len(new)}, ensure_ascii=False))
        return {'target_id': target.id, 'added_lines': len(new), 'period_to': str(target.period_to),
                'closing': money(target.closing)}
