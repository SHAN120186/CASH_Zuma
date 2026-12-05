"""2.48.0: «Сменить банк» — the bank of a cash withdrawal not taken yet, without a new round of approval.

Owner's decision of 05.12.2026: an old bank card is being archived (its operations moved to the new bank from
01.11, its balance is 0), but cash requests on approval still name it as the bank the cash comes from. Editing the
request would clear every approval; the bank is where the money leaves from, not what was approved (the amount,
the cash desk, the fee and the article stay the same), so only the bank is changed here.

Allowed while no money has moved (the plan is ``unfunded``) and the request is not closed: to an active bank card of
the same company and currency, other than the current one; the plan's amounts are checked again with the usual rule.
The approval stays as it is; the change is journaled on the request with the reason. Changes it: the finance director,
the director or an administrator of the holding (the right to edit requests).
"""
import json

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .cash_funding import CashFundingIn, funding_for, validate_plan
from .db import Account, unit
from .requests_api import visible
from .security import act_with_right, perms_of, session_user
from .services import get, log, money

router = APIRouter()
ACTION = 'Сменён банк получения наличных'
OPEN = ('draft', 'pending', 'returned', 'approved')


class BankChange(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    version: int = Field(ge=1)
    bank_account_id: int = Field(ge=1)
    reason: str = Field(min_length=10, max_length=1000)


def can_change_bank(user, request, funding):
    return bool(funding is not None and funding.state == 'unfunded' and request.status in OPEN
                and 'request_edit' in perms_of(user))


@router.post('/api/requests/{id}/cash-funding/bank')
def change_bank(id: int, data: BankChange, request: Request):
    with unit(True) as s:
        user, _ = session_user(s, request, 'request_edit')
        req = visible(s, user, id)
        funding = funding_for(s, req.id)
        if funding is None:
            raise HTTPException(404, 'В заявке не выбраны наличные через банк.')
        if data.version != funding.version:
            raise HTTPException(409, 'Получение наличных уже изменено. Обновите заявку.')
        if funding.state != 'unfunded':
            raise HTTPException(409, 'Деньги по заявке уже сняты: банк больше не меняется.')
        if req.status not in OPEN:
            raise HTTPException(409, 'Заявка закрыта: банк не меняется.')
        if data.bank_account_id == funding.bank_account_id:
            raise HTTPException(422, 'Выберите другой банк.')
        cash = get(s, Account, funding.cash_account_id)
        old = get(s, Account, funding.bank_account_id)
        # The usual checks of a plan: an active bank of the same company and currency, the same amounts.
        bank, _, _, _, _, _ = validate_plan(s, cash, req.amount, CashFundingIn(
            bank_account_id=data.bank_account_id, gross_amount=money(funding.gross_amount),
            fee_percent=funding.fee_percent, fee_category_id=funding.fee_category_id, mode=funding.mode,
            source=funding.source, intermediary_name=funding.intermediary_name,
            intermediary_inn=funding.intermediary_inn))
        act_with_right(user, 'request_edit')
        funding.bank_account_id = bank.id
        s.flush()
        log(s, user, ACTION, 'request', req.id, json.dumps({
            'before': {'bank_account_id': old.id, 'bank_account': old.name},
            'after': {'bank_account_id': bank.id, 'bank_account': bank.name},
            'status': req.status, 'reason': data.reason}, ensure_ascii=False))
        return {'id': req.id, 'bank_account_id': bank.id, 'bank_account': bank.name, 'version': funding.version}
