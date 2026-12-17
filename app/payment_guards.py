"""Защита «Факта оплаты» от второго расхода (2.40.0).

Если списание банка по этой заявке уже учтено подтверждённой выпиской как «Не распределено» (например, платёж
прошёл через новый банк, а заявка висела на старом), ручной «Факт оплаты» записал бы расход второй раз. Такое
списание привязывают к заявке («Заявки, уже оплаченные банком» в выписке), а не оплачивают заявку заново.

Защита учитывает и списания «На разбор» до утверждения заявки или без ИНН. Номер документа уточняет только
предупреждение. Ни пустой номер, ни отсутствие точного совпадения не разрешают записать второй расход.
"""
from fastapi import HTTPException
from sqlalchemy import or_, select

from .bank_statement_models import BankStatementBatch, BankStatementLine
from .db import Account, Category, Ledger
from .services import deleted_ledger_ids, get, local_date


def posted_statement_debit(s, req, *, user=None, reference='', fact_date=None):
    """Однозначное списание для предупреждения или None. При неоднозначности тоже блокируем расход."""
    if req.status != 'approved' or not req.approved_at:
        return None
    account = get(s, Account, req.account_id)
    if account.kind != 'bank':
        return None
    # 2.44.0: «похожее» списание — в том же смысле, в каком выписка проводит его «На разбор»: тот же получатель
    # (платёж через казначейство называет его в назначении), заявка или строка без ИНН, либо номер этой заявки
    # в назначении. Проверка получателя — в Python, отбор по сумме — в запросе.
    from .bank_statement_line_group import pays_inn
    from .bank_statement_request_number import request_numbers
    rows = s.execute(select(Ledger, Account.name, BankStatementLine).join(BankStatementLine, BankStatementLine.ledger_id == Ledger.id)
                     .join(BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id)
                     .join(Account, Account.id == Ledger.account_id)
                     .join(Category, Category.id == Ledger.category_id)
                     .where(BankStatementBatch.status == 'committed', BankStatementLine.status == 'auto_outgoing_posted',
                            BankStatementLine.direction == 'out',
                            Account.company_id == account.company_id, Account.kind == 'bank',
                            Account.currency == account.currency, Ledger.kind == 'out', Ledger.amount == req.amount,
                            Ledger.request_id.is_(None), Ledger.receipt_id.is_(None), Ledger.reversal_of.is_(None),
                            or_(Category.activity == 'unclassified', Ledger.category_id == req.category_id))
                     .order_by(Ledger.date, Ledger.id)).all()
    if not rows:
        return None
    gone = deleted_ledger_ids(s)
    ids = [row[0].id for row in rows]
    reversed_ids = set(s.scalars(select(Ledger.reversal_of).where(Ledger.reversal_of.in_(ids))))
    # Статью заявки списанию поставил человек вручную («Распределено банковское списание») — это его решение,
    # что это отдельный расход; статья из правила такого решения не означает.
    from .db import Audit
    allocated = set(s.scalars(select(Audit.entity_id).where(Audit.entity == 'ledger', Audit.entity_id.in_([str(i) for i in ids]),
                                                            Audit.action == 'Распределено банковское списание')))
    unclassified = {cid for cid in s.scalars(select(Category.id).where(Category.activity == 'unclassified'))}
    approved = local_date(req.approved_at)
    candidates = {}
    for entry, name, line in rows:
        if entry.id in gone or entry.id in reversed_ids:
            continue
        numbers = request_numbers(line.purpose, s)
        if entry.category_id in unclassified:
            # Ещё «На разбор»: может быть оплатой этой заявки и тогда, когда банк списал раньше утверждения.
            if numbers and req.id not in numbers:
                continue
            if not (req.id in numbers or not req.counterparty_inn or not (line.correspondent_inn or '').strip()
                    or pays_inn(line, req.counterparty_inn)):
                continue
        else:
            # Статья заявки по правилу: только тот же получатель и дата не раньше утверждения.
            if (str(entry.id) in allocated or not pays_inn(line, req.counterparty_inn) or entry.date < approved
                    or (numbers and req.id not in numbers)):
                continue
        candidates[line.id] = entry, name
    if not candidates:
        return None
    if reference and user is not None and fact_date is not None:
        # Тот же документ, что в подсказке формы: её счёт, период, видимость и защита от повторов.
        # Только строка, уже прошедшая все проверки выше, может попасть в текст отказа.
        from .bank_period_comparison import payment_document_rows
        documents = payment_document_rows(s, user, account, req, reference, fact_date)
        if len(documents) == 1 and documents[0]['line_id'] in candidates:
            return candidates[documents[0]['line_id']]
    if len(candidates) > 1:
        raise HTTPException(409, 'В выписках есть несколько списаний на сумму заявки. '
                                 'Сверьте номер платёжки, дату и получателя. Повторный расход заблокирован.')
    entry, name = next(iter(candidates.values()))
    if reference:
        # Введён другой номер, либо документ не подтверждён в доступных выписках этого счёта.
        when = ' раньше утверждения заявки' if entry.date < approved else ''
        raise HTTPException(409, f'Похожее списание уже учтено выпиской{when}. '
                                 'Связь с указанной платёжкой не подтверждена. Сверьте счёт, дату и получателя.')
    return entry, name


def refuse_posted_statement_debit(s, req, *, user=None, reference='', fact_date=None):
    reference = reference.strip()
    found = posted_statement_debit(s, req, user=user, reference=reference, fact_date=fact_date)
    if found is None:
        return
    entry, name = found
    label = f'Платёжка № {reference}. ' if reference else ''
    detail = f'операция № {entry.id} от {entry.date:%d.%m.%Y} на счёте «{name}».'
    if entry.date < local_date(req.approved_at):
        advice = ('Сверьте получателя в «Списаниях без статьи». Для сопоставления выберите «Вернуть на проверку».'
                  if req.counterparty_inn else
                  'В заявке нет ИНН. Сверьте получателя по документам. Повторный расход заблокирован.')
        raise HTTPException(409, f'{label}Банк списал эту сумму раньше утверждения заявки — {detail} {advice}')
    raise HTTPException(409, f'{label}Это списание уже учтено выпиской — {detail} '
                             'Сверьте получателя в разделе «Заявки, уже оплаченные банком».')


# ---------------------------------------------------------------- 2.44.0: ручная операция против строки «На разбор»

TWIN_OUT_REFUSAL = ('Списание на эту сумму за этот день уже учтено выпиской «На разбор» (операция № {id} на счёте «{name}»). '
                    'Если это оно — сначала верните строку на проверку («Списания без статьи» → «Вернуть на проверку»), затем '
                    'запишите операцию и свяжите строку с ней. Если это другая операция — сначала укажите той строке статью.')
TWIN_IN_REFUSAL = ('Поступление на эту сумму за этот день уже учтено выпиской «На разбор» (операция № {id} на счёте «{name}»). '
                   'Если это оно — сначала верните строку на проверку («Поступления без статьи» → «Вернуть на проверку»), затем '
                   'запишите операцию и свяжите строку с ней. Если это другое поступление — сначала укажите той строке статью.')
PLAN_REFUSAL = ('Это поступление уже учтено выпиской «На разбор»: операция № {id} от {date} на счёте «{name}». Чтобы не записать '
                'его второй раз, верните строку на проверку («Поступления без статьи» → «Вернуть на проверку»), затем отметьте '
                'план полученным датой и номером документа банка: повторная проверка свяжет строку с этой операцией. Если это '
                'другое поступление, сначала укажите той строке статью.')


def _untouched(s, account, side, amount, day=None):
    """Нетронутые автоматические записи «Не распределено» строк подтверждённых выписок этого счёта на эту сумму."""
    from .bank_statement_suspense import SUSPENSE_STATUSES, suspense_entry
    query = select(BankStatementLine).join(BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
        BankStatementBatch.status == 'committed', BankStatementLine.account_id == account.id,
        BankStatementLine.direction == side, BankStatementLine.status == SUSPENSE_STATUSES[side],
        BankStatementLine.amount == amount, BankStatementLine.ledger_id.is_not(None))
    if day is not None:
        query = query.where(BankStatementLine.date == day)
    for line in s.scalars(query.order_by(BankStatementLine.date, BankStatementLine.id)):
        entry = suspense_entry(s, line)
        if entry is not None:
            yield line, entry


def refuse_statement_twin(s, account, side, amount, day):
    """Ручная операция на ту же сумму и день, что и движение банка, уже учтённое выпиской «На разбор», записала бы
    деньги второй раз незаметно (обе выписки сверены): сначала разбирают строку. side: 'out' или 'in'."""
    if account.kind != 'bank':
        return
    for line, entry in _untouched(s, account, side, amount, day):
        raise HTTPException(409, (TWIN_OUT_REFUSAL if side == 'out' else TWIN_IN_REFUSAL).format(id=entry.id, name=account.name))


def refuse_posted_statement_credit(s, receipt):
    """Ручной факт плана поступления не проводится, пока похожее поступление выписки лежит «На разбор» на его счёте:
    та же сумма и тот же плательщик (или у плана либо у строки нет ИНН)."""
    account = get(s, Account, receipt.account_id)
    if account.kind != 'bank':
        return
    for line, entry in _untouched(s, account, 'in', receipt.amount):
        if not receipt.inn or not (line.correspondent_inn or '').strip() or receipt.inn == line.correspondent_inn:
            raise HTTPException(409, PLAN_REFUSAL.format(id=entry.id, date=entry.date.strftime('%d.%m.%Y'), name=account.name))

