"""Документы 2.37: возврат сумов, оставшихся на блочном счёте по прежней конвертации (2.38.0).

С 2.38.0 этапы конвертации через блочный счёт больше не проводятся. Если по прежней конвертации сумы ещё лежат
на блочном счёте, заявку нельзя закрыть, удалить, вернуть на доработку или отклонить (treasury.require_block_settled).
Чтобы такая заявка не осталась в тупике, финансовый директор, директор или администратор возвращает остаток
на исходный сумовой счёт внутренней операцией с фактической датой банка. Валюту после этого при необходимости
покупают обычной «Конвертацией» в карточке заявки.
"""
import datetime as dt
import json

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field
from sqlalchemy import select

from .db import Account, Ledger, unit
from .security import act_with_right, session_user
from .services import get, log, money, today, validate_running_balance
from .treasury import (Input, _free_reference, _visible, can_cancel_conversion, can_see_accounts, conversion_leftover,
                       number, treasury_view)
from .treasury_models import CurrencyConversion

router = APIRouter()


def leftovers(s, request_id):
    """Прежние конвертации заявки, по которым на блочном счёте остались сумы: [(конвертация, остаток)]."""
    rows = s.scalars(select(CurrencyConversion).where(
        CurrencyConversion.request_id == request_id, CurrencyConversion.state.in_(('blocked', 'credited')),
        CurrencyConversion.return_ledger_id.is_(None)).order_by(CurrencyConversion.id))
    found = []
    for conversion in rows:
        block_entry = s.get(Ledger, conversion.block_ledger_id) if conversion.block_ledger_id else None
        left = conversion_leftover(conversion, block_entry)
        if left > 0:
            found.append((conversion, left))
    return found


def legacy_json(s, user, req):
    """Остаток на блочном счёте для карточки валютной заявки или None, если прежних остатков нет."""
    # Суммы в сумах по конвертации видят финансовое руководство и бухгалтерия (как и подробности конвертации).
    if not can_see_accounts(user):
        return None
    found = leftovers(s, req.id)
    if not found:
        return None
    return {'leftover': money(sum(left for _, left in found)), 'can_return': can_cancel_conversion(user)}


class LegacyReturnIn(Input):
    request_version: int = Field(ge=1)
    date: dt.date
    reason: str = Field(min_length=10, max_length=1000)


@router.post('/api/treasury/requests/{id}/legacy-return')
def legacy_return(id: int, data: LegacyReturnIn, request: Request):
    with unit(True) as s:
        user, _ = session_user(s, request)
        req = _visible(s, user, id)
        if not can_cancel_conversion(user):
            raise HTTPException(403, 'Сумы с блочного счёта возвращает финансовый директор, директор или администратор.')
        found = leftovers(s, req.id)
        if not found:
            raise HTTPException(409, 'На блочном счёте по этой заявке не осталось сумов. Обновите карточку.')
        if req.version != data.request_version:
            raise HTTPException(409, 'Заявка изменилась. Обновите карточку.')
        if data.date > today():
            raise HTTPException(422, 'Возврат вносят фактической датой банка, без будущей даты.')
        act_with_right(user, 'request_delete')
        reason = data.reason.strip()
        for conversion, left in found:
            source = get(s, Account, conversion.source_account_id)
            block = get(s, Account, conversion.block_account_id)
            if source.archived or block.archived:
                raise HTTPException(409, 'Сумовой или блочный счёт в архиве. Сначала восстановите его, затем возвращайте сумы.')
            earliest = max(day for day in (conversion.block_date, conversion.credit_date, source.opening_date) if day)
            if data.date < earliest:
                raise HTTPException(422, f'Дата возврата не может быть раньше перевода на блочный счёт и зачисления валюты ({earliest}).')
            entry = Ledger(account_id=block.id, to_account_id=source.id, kind='transfer', amount=left, date=data.date,
                           reference=_free_reference(s, block.id, f'FX-{conversion.id}-RETURN'),
                           counterparty='Возврат с блочного счёта',
                           note=f'Возврат неиспользованных сумов по {number(req.id)}. {reason}', creator_id=user.id)
            s.add(entry)
            s.flush()
            validate_running_balance(s, block)
            validate_running_balance(s, source)
            conversion.returned_uzs = (conversion.returned_uzs or 0) + left
            conversion.return_date = data.date
            conversion.return_ledger_id = entry.id
            if conversion.state == 'blocked':
                conversion.state = 'cancelled'
            s.flush()
            log(s, user, 'Неиспользованные сумы возвращены с блочного счёта', 'request', req.id, json.dumps({
                'conversion_id': conversion.id, 'state': conversion.state, 'date': str(data.date), 'amount': money(left),
                'return_ledger_id': entry.id, 'reason': reason}, ensure_ascii=False))
        return treasury_view(s, user, req)
