"""2.44.0: «На разбор» — a confirmed bank statement posts every movement, also the ones nobody can name yet.

Owner's task of 01.12.2026: after a statement is confirmed the book must show all income and all expense of the bank
and the book balance must equal the bank balance; an unclear line must not wait on review and block the next statement
(its opening balance would differ from the book).

A line the program cannot classify is posted like any other independent bank movement: one Ledger row in the company's
technical article «Не распределено» (``activity == 'unclassified'``), reference ``BANK-<fingerprint>``, status
``auto_income_posted`` / ``auto_outgoing_posted``. Nothing new is stored: the line keeps a short hint in ``reason``
(why a person should look at it), and every existing tool for an unallocated bank movement keeps working — an article
(«Поступления без статьи», «Списания без статьи», rules), an approved request («Заявки, уже оплаченные банком»,
«Закрыть оплаченные по выпискам») and the refusal of a second manual «Факт оплаты».

Only a doubt of double counting still keeps a line on review: a possible repeat of another statement, an operation
already recorded by hand (this card or another one), a document already in the journal with other details.

«Вернуть на проверку» is the way back for a movement that was recorded by hand after the statement (a transfer, a
conversion, a cash withdrawal, a payment): the automatic row is reversed, the line is on review again and the existing
tools link it to the real operation («Найти оформленный перевод», «Найти заявку для сопоставления», «Повторная
проверка»). A line returned to review and linked to nothing is posted «На разбор» again by the next recheck.
"""
import json
import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .bank_statement_models import BankStatementBatch, BankStatementLine
from .bank_statement_unallocated import category_id as unallocated_category_id
from .db import Account, Ledger, unit
from .section_access import can_edit_section
from .security import session_user
from .services import deleted_ledger_ids, effective_cashflows, get, log

router = APIRouter()

# Hints are stored in BankStatementLine.reason of a posted line and shown as is (Uzbek: frontend/src/i18n/uz/server.js).
OWN_OUT = 'На разбор: списание на свой счёт или свой ИНН. Укажите, что это: перевод, конвертация, зарплата.'
OWN_IN = 'На разбор: поступление со своего счёта или своего ИНН. Укажите, что это.'
FEE = 'На разбор: похоже на комиссию или проценты банка. Укажите статью.'
REQUEST = 'На разбор: похоже на оплату заявки. Привяжите списание к заявке или укажите статью.'
NO_INN = 'На разбор: в строке нет ИНН. Укажите статью.'
DOCUMENT = 'На разбор: номер документа повторяется или не заполнен. Укажите статью.'
HINTS = frozenset({OWN_OUT, OWN_IN, FEE, REQUEST, NO_INN, DOCUMENT})
# Doubts of double counting that only a line the program cannot name has: the same amount on a neighbouring day.
TWIN_OUT = 'Операция на ту же сумму записана вручную в соседние дни. Свяжите строку с ней, чтобы не учесть дважды.'
TWIN_IN = 'Поступление на ту же сумму записано вручную в соседние дни. Свяжите строку с ним, чтобы не учесть дважды.'
PLAN_NEAR = 'Есть план поступления с тем же ИНН и суммой: сверьте строку с планом.'
# A category rule never chooses the article of a line posted «На разбор» (2.34.21: rules do not unlock own transfers,
# possible fees, requests and plans). The line goes to «Не распределено»; a person or «Применить правила» names it.
NO_RULE_HINTS = HINTS
RETURNED = 'Возвращена на проверку: свяжите строку с записанной операцией или проведите выписку повторно.'
RELEASE_ACTION = 'Строка выписки возвращена на проверку'
SUSPENSE_STATUSES = {'in': 'auto_income_posted', 'out': 'auto_outgoing_posted'}
_RELEASED = re.compile(r'^BANK-[0-9a-f]{64}~R[0-9]+$')


def is_released_reference(reference):
    return bool(_RELEASED.match(reference or ''))


def released_ids(ledger):
    """Ledger ids of automatic rows cancelled by «Вернуть на проверку», with their reversals: they are no evidence
    that the bank movement is recorded, so the line may be linked or posted again."""
    released = {entry.id for entry in ledger if is_released_reference(entry.reference)}
    return released | {entry.id for entry in ledger if entry.reversal_of in released}


def suspense_entry(s, line):
    """The untouched automatic «Не распределено» row of a posted line, or None when the line is sorted already
    (an article, a request, a receipt, a correction) or was never posted «На разбор»."""
    if line.ledger_id is None or line.uncertain or SUSPENSE_STATUSES.get(line.direction) != line.status:
        return None
    category = unallocated_category_id(s, line.direction)
    entry = s.scalar(effective_cashflows(s).where(Ledger.id == line.ledger_id))
    if (category is None or entry is None or entry.id in deleted_ledger_ids(s) or entry.kind != line.direction
            or entry.account_id != line.account_id or entry.to_account_id is not None
            or entry.amount != line.amount or entry.date != line.date
            or entry.reference != 'BANK-' + line.fingerprint or entry.request_id is not None
            or entry.receipt_id is not None or entry.category_id != category):
        return None
    return entry


def suspense_totals(s, lines):
    """Count and totals of the lines among `lines` whose posted row is still in «Не распределено»."""
    result = {'count': 0, 'credit_total': 0, 'debit_total': 0}
    candidates = [line for line in lines if line.ledger_id is not None
                  and SUSPENSE_STATUSES.get(line.direction) == line.status]
    if not candidates:
        return result
    categories = {direction: unallocated_category_id(s, direction) for direction in ('in', 'out')}
    deleted = deleted_ledger_ids(s)
    entries = {entry.id: entry for entry in s.scalars(effective_cashflows(s).where(
        Ledger.id.in_([line.ledger_id for line in candidates])))}
    for line in candidates:
        entry = entries.get(line.ledger_id)
        if (entry is not None and entry.id not in deleted and categories[line.direction] is not None
                and entry.category_id == categories[line.direction] and entry.request_id is None
                and entry.receipt_id is None):
            result['count'] += 1
            result['credit_total' if line.direction == 'in' else 'debit_total'] += line.amount
    return result


REPEATED = ('У этой строки есть повтор в другой подтверждённой выписке, поэтому вернуть её на проверку нельзя. '
            'Если это оплата заявки — привяжите её («Заявки, уже оплаченные банком»); если привязка отклонена — '
            'укажите списанию статью заявки, а заявку удалите с причиной: расход уже учтён. Если это другой расход — '
            'укажите статью.')
ARCHIVED = 'Счёт в архиве. Сначала восстановите его.'


def release_blocks(s, pairs):
    """{line id: why the automatic row of the line cannot be returned to review} for [(line, entry)], read at once.

    A line with a repeat in another confirmed statement (the same bank record, the same document of the same day, or a
    resolved repeat pointing at the same row) would wait for ever after a return: the repeat could no longer be
    resolved and the line could no longer be posted."""
    pairs = [(line, entry) for line, entry in pairs if entry is not None]
    if not pairs:
        return {}
    accounts = {account.id: account for account in s.scalars(select(Account).where(
        Account.id.in_({line.account_id for line, _ in pairs})))}
    others = list(s.execute(select(BankStatementLine.id, BankStatementLine.batch_id, BankStatementLine.account_id,
        BankStatementLine.ledger_id, BankStatementLine.fingerprint, BankStatementLine.date,
        BankStatementLine.document_number).join(BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status == 'committed',
            BankStatementLine.account_id.in_({line.account_id for line, _ in pairs}),
            BankStatementLine.date.in_({line.date for line, _ in pairs}))))
    by_ledger, by_print, by_document = {}, {}, {}
    for other in others:
        if other.ledger_id is not None:
            by_ledger.setdefault(other.ledger_id, set()).add(other.id)
        by_print.setdefault((other.account_id, other.fingerprint), set()).add(other.id)
        if other.document_number:
            by_document.setdefault((other.account_id, other.date, other.document_number), set()).add((other.id, other.batch_id))
    result = {}
    for line, entry in pairs:
        if accounts[line.account_id].archived:
            result[line.id] = ARCHIVED
        elif (by_ledger.get(entry.id, set()) - {line.id} or by_print.get((line.account_id, line.fingerprint), set()) - {line.id}
              or any(batch_id != line.batch_id for _, batch_id in
                     by_document.get((line.account_id, line.date, line.document_number), ()))):
            result[line.id] = REPEATED
    return result


def suspense_line(s, entry):
    """The line of a confirmed statement whose untouched automatic «Не распределено» row `entry` is, or None.
    Read BEFORE the row is reversed. Raises 409 when the row is such a row but its line cannot be returned to review
    (a repeat in another statement): a storno or an edit in the journal would leave the line dead."""
    for line in s.scalars(select(BankStatementLine).join(BankStatementBatch,
            BankStatementBatch.id == BankStatementLine.batch_id).where(
                BankStatementBatch.status == 'committed', BankStatementLine.ledger_id == entry.id)):
        found = suspense_entry(s, line)
        if found is not None and found.id == entry.id:
            blocked = release_blocks(s, [(line, found)]).get(line.id)
            if blocked:
                raise HTTPException(409, blocked)
            return line
    return None


RELINK_ACTION = 'Строка выписки связана с исправленной операцией'


def relinked(s, user, line, old, replacement, inverse, reason):
    """The administrator corrected the automatic row of the line in the journal («Исправить»): when the corrected
    operation is still this bank movement (the same card side, amount and day) the line is linked to it — the way to
    say «this debit is a transfer to our own account»; otherwise the line goes back to review."""
    from .bank_statement_guard import refresh_batches
    same = replacement.amount == line.amount and replacement.date == line.date and (
        (line.direction == 'out' and replacement.account_id == line.account_id and replacement.kind in ('out', 'transfer'))
        or (line.direction == 'in' and ((replacement.kind == 'in' and replacement.account_id == line.account_id)
                                        or (replacement.kind == 'transfer' and replacement.to_account_id == line.account_id))))
    if not same:
        returned(s, user, line, old, inverse, reason)
        return
    old.reference = f'{old.reference}~R{old.id}'
    line.ledger_id = replacement.id
    line.status = 'manual_transfer_match' if replacement.kind == 'transfer' else 'other_matched'
    if replacement.kind == 'transfer':
        line.classification = 'internal_transfer'
    line.reason = ''
    s.flush()
    refresh_batches(s, user, {replacement.account_id, replacement.to_account_id, line.account_id} - {None}, line.date)
    log(s, user, RELINK_ACTION, 'bank_statement_line', line.id,
        json.dumps({'ledger_id': replacement.id, 'previous_ledger_id': old.id, 'kind': replacement.kind,
                    'reason': reason}, ensure_ascii=False))


def returned(s, user, line, entry, inverse, reason, action=RELEASE_ACTION):
    """The automatic row of the line is reversed (`inverse`): free its document number and put the line on review.
    Shared by «Вернуть на проверку» and by an ordinary «Сторно» or deletion of such a row in the journal."""
    from .bank_statement_guard import refresh_batches
    before = {'ledger_id': entry.id, 'reference': entry.reference, 'category_id': entry.category_id,
              'amount': entry.amount, 'date': str(entry.date), 'status': line.status, 'hint': line.reason}
    # The document number of the cancelled automatic row is free again: the real operation may carry it.
    entry.reference = f'{entry.reference}~R{entry.id}'
    line.status = 'review'
    line.ledger_id = None
    line.request_id = None
    line.classification = ''
    line.reason = RETURNED
    s.flush()
    refresh_batches(s, user, {line.account_id}, line.date)
    log(s, user, action, 'bank_statement_line', line.id,
        json.dumps({**before, 'reversal_id': inverse.id, 'reason': reason}, ensure_ascii=False))


class ReleaseInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    edit_token: str = Field(pattern=r'^[0-9a-f]{64}$')
    reason: str = Field(min_length=10, max_length=1000)
    confirm: bool


@router.post('/api/bank-statements/lines/{id}/suspense/release')
def release(id: int, data: ReleaseInput, request: Request):
    """Cancel the automatic «Не распределено» row of one line and put the line back on review. No bank payment."""
    if not data.confirm:
        raise HTTPException(422, 'Подтвердите возврат строки на проверку.')
    with unit(True) as s:
        user, _ = session_user(s, request, ('pay_bank', 'write'))
        if not can_edit_section(user, 'ledger'):
            raise HTTPException(403, 'Для возврата строки на проверку нужен доступ к изменению операций.')
        from .bank_statement_api import _ledger_edit_token
        from .main import reverse_ledger_entry
        line = get(s, BankStatementLine, id)
        batch = get(s, BankStatementBatch, line.batch_id)
        entry = suspense_entry(s, line) if batch.status == 'committed' else None
        if entry is None or _ledger_edit_token(entry) != data.edit_token:
            raise HTTPException(409, 'Строка уже разобрана или изменилась. Обновите список.')
        blocked = release_blocks(s, [(line, entry)]).get(line.id)
        if blocked:
            raise HTTPException(409, blocked)
        inverse = reverse_ledger_entry(s, user, entry, data.reason, skip_reservations=True)
        returned(s, user, line, entry, inverse, data.reason)
        return {'id': line.id, 'status': line.status, 'reversal_id': inverse.id}
