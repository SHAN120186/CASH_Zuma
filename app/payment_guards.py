"""Защита «Факта оплаты» от второго расхода (2.40.0).

Если списание банка по этой заявке уже учтено подтверждённой выпиской как «Не распределено» (например, платёж
прошёл через новый банк, а заявка висела на старом), ручной «Факт оплаты» записал бы расход второй раз. Такое
списание привязывают к заявке («Заявки, уже оплаченные банком» в выписке), а не оплачивают заявку заново.

Похожим считается действующее списание без заявки на любом банковском счёте той же компании и валюты: та же сумма,
ИНН получателя в строке выписки равен ИНН заявки, дата не раньше утверждения, статья «Не распределено» или статья
заявки по правилу. Если это другой расход, бухгалтер сначала ставит ему другую статью — тогда защита его не учитывает.
"""
from fastapi import HTTPException
from sqlalchemy import or_, select

from .bank_statement_models import BankStatementBatch, BankStatementLine
from .db import Account, Category, Ledger
from .services import deleted_ledger_ids, get, local_date


def posted_statement_debit(s, req):
    """Первое такое списание или None."""
    if req.status != 'approved' or not req.counterparty_inn or not req.approved_at:
        return None
    account = get(s, Account, req.account_id)
    if account.kind != 'bank':
        return None
    rows = s.execute(select(Ledger, Account.name).join(BankStatementLine, BankStatementLine.ledger_id == Ledger.id)
                     .join(BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id)
                     .join(Account, Account.id == Ledger.account_id)
                     .join(Category, Category.id == Ledger.category_id)
                     .where(BankStatementBatch.status == 'committed', BankStatementLine.status == 'auto_outgoing_posted',
                            BankStatementLine.direction == 'out', BankStatementLine.correspondent_inn == req.counterparty_inn,
                            Account.company_id == account.company_id, Account.kind == 'bank',
                            Account.currency == account.currency, Ledger.kind == 'out', Ledger.amount == req.amount,
                            Ledger.request_id.is_(None), Ledger.receipt_id.is_(None), Ledger.reversal_of.is_(None),
                            Ledger.date >= local_date(req.approved_at),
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
    for entry, name in rows:
        if entry.id in gone or entry.id in reversed_ids:
            continue
        if entry.category_id not in unclassified and str(entry.id) in allocated:
            continue
        return entry, name
    return None


def refuse_posted_statement_debit(s, req):
    found = posted_statement_debit(s, req)
    if found is None:
        return
    entry, name = found
    raise HTTPException(409, f'Это списание уже учтено выпиской: операция № {entry.id} от {entry.date.strftime("%d.%m.%Y")} '
                             f'на счёте «{name}». Чтобы не записать расход второй раз, привяжите его к заявке: «Операции» → '
                             'выписка → «Заявки, уже оплаченные банком». Если это другой расход, сначала укажите ему статью.')
