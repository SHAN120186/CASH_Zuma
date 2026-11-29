"""Защита «Факта оплаты» от второго расхода (2.40.0).

Если списание банка по этой заявке уже учтено подтверждённой выпиской как «Не распределено» (например, платёж
прошёл через новый банк, а заявка висела на старом), ручной «Факт оплаты» записал бы расход второй раз. Такое
списание привязывают к заявке («Заявки, уже оплаченные банком» в выписке), а не оплачивают заявку заново.

Похожим считается действующее списание без заявки на любом банковском счёте той же компании и валюты: та же сумма,
ИНН получателя в строке выписки равен ИНН заявки, дата не раньше утверждения, статья «Не распределено». Если это
другой расход, бухгалтер сначала ставит ему статью — тогда защита его больше не учитывает.
"""
from fastapi import HTTPException
from sqlalchemy import select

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
                            Ledger.date >= local_date(req.approved_at), Category.activity == 'unclassified')
                     .order_by(Ledger.date, Ledger.id)).all()
    if not rows:
        return None
    gone = deleted_ledger_ids(s)
    reversed_ids = set(s.scalars(select(Ledger.reversal_of).where(Ledger.reversal_of.in_([row[0].id for row in rows]))))
    for entry, name in rows:
        if entry.id not in gone and entry.id not in reversed_ids:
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
