"""2.48.0: «Сменить банк» — the bank of a cash withdrawal not taken yet, without a new round of approval.

Owner's decision of 05.12.2026: an old bank card is being archived (its operations moved to the new bank from
01.11, its balance is 0), but cash requests on approval still name it as the bank the cash comes from. Editing the
request would clear every approval; the bank is where the money leaves from, not what was approved (the amount,
the cash desk, the fee and the article stay the same), so only the bank is changed here.

The same narrow bounds as «Сменить банк оплаты» (2.40.0), for a cash plan:

* only from an old bank card (its card is hidden) to an active bank card of the same company and currency whose card
  is not hidden and whose operations were not moved to another bank (2.41.0); the plan's amounts are checked again
  with the usual rule;
* no money has moved (the plan is ``unfunded``); the request is on approval or approved (a draft or a returned
  request has no approval to keep and is corrected by the usual edit);
* no double withdrawal: a confirmed statement of the old bank shows no debit of the plan's gross or net amount from
  30 days before the request was created (a request is sometimes written after the bank paid) that is not tied to
  another request or withdrawal. Such a debit may already be this cash — it is sorted out on the old bank first (for an
  unrelated debit of the same amount the usual edit of the request remains);
* the finance director, the director (and their deputies) or the holding administrator: the right to edit requests
  of the role itself, not one added by a section setting.

The approval stays as it is; the request's revision changes (an open form or a decision made on the old bank is
refused and reloaded); the change is journaled on the request with the reason and does not restart the stage's
waiting time in the bot.
"""
import json
from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from .bank_statement_models import BankStatementBatch, BankStatementLine
from .cash_funding import CashFundingIn, funding_for, validate_plan
from .db import Account, unit
from .request_payment_account import card_hidden, hidden_card_ids
from .requests_api import visible
from .section_access import can_edit_section
from .security import act_with_right, role_perms, session_user
from .services import CASH_BANK_ACTION, get, local_date, log, money

router = APIRouter()
ACTION = CASH_BANK_ACTION
# A draft or a returned request has no approval to keep: it is corrected by the usual edit.
OPEN = ('pending', 'approved')
BOUND = 'cash_funding_matched'
# A request is sometimes written after the bank already paid: such a debit precedes it by days, not months.
BEFORE_REQUEST = timedelta(days=30)


class BankChange(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    version: int = Field(ge=1)
    bank_account_id: int = Field(ge=1)
    reason: str = Field(min_length=10, max_length=1000)


def allowed(user):
    """The finance director, the director (and their deputies) or the holding administrator."""
    return 'request_edit' in role_perms(user)


def can_change_bank(s, user, request, funding, batch=None):
    """The card action 'cash_bank': the endpoint may accept it (the old-bank debits are checked on saving)."""
    if not (funding is not None and funding.state == 'unfunded' and request.status in OPEN and allowed(user)
            and can_edit_section(user, 'requests')):
        return False
    if batch is None:
        return card_hidden(s, s.get(Account, funding.bank_account_id))
    hidden = batch.get('hidden_funding_banks')
    if hidden is None:
        # One query for the whole list: the banks of its cash plans (already loaded with the list).
        banks = [s.get(Account, item.bank_account_id) for item in (batch.get('fundings') or {}).values()]
        hidden = batch['hidden_funding_banks'] = hidden_card_ids(s, banks)
    return funding.bank_account_id in hidden


def old_bank_debits(s, request, funding, bank):
    """Debits of confirmed statements of the plan's bank that may already be this withdrawal: the plan's gross or net
    amount, dated not earlier than 30 days before the request's creation, not tied to a request or bound to another
    withdrawal."""
    return list(s.scalars(select(BankStatementLine).join(
        BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status == 'committed', BankStatementBatch.company_id == bank.company_id,
            BankStatementLine.account_id == bank.id, BankStatementLine.direction == 'out',
            BankStatementLine.request_id.is_(None), BankStatementLine.include_in_daily.is_(True),
            BankStatementLine.status != BOUND,
            BankStatementLine.date >= local_date(request.created_at) - BEFORE_REQUEST,
            BankStatementLine.amount.in_({funding.gross_amount, funding.net_amount}))
        .order_by(BankStatementLine.date, BankStatementLine.id)))


@router.post('/api/requests/{id}/cash-funding/bank')
def change_bank(id: int, data: BankChange, request: Request):
    with unit(True) as s:
        user, _ = session_user(s, request)
        if not allowed(user):
            raise HTTPException(403, 'Сменить банк получения наличных могут финансовый директор, директор '
                                     'или администратор холдинга.')
        if not can_edit_section(user, 'requests'):
            raise HTTPException(403, 'Для смены банка нужен доступ к разделу «Заявки» с правом изменения.')
        req = visible(s, user, id)
        funding = funding_for(s, req.id)
        if funding is None:
            raise HTTPException(404, 'В заявке не выбраны наличные через банк.')
        if data.version != funding.version:
            raise HTTPException(409, 'Получение наличных уже изменено. Обновите заявку.')
        if funding.state != 'unfunded':
            raise HTTPException(409, 'Деньги по заявке уже сняты: банк больше не меняется.')
        if req.status in ('draft', 'returned'):
            raise HTTPException(409, 'Банк меняется у заявки на согласовании или утверждённой. Черновик и возвращённую '
                                     'заявку исправьте обычной правкой.')
        if req.status not in OPEN:
            raise HTTPException(409, 'Заявка закрыта: банк не меняется.')
        old = get(s, Account, funding.bank_account_id)
        if not card_hidden(s, old):
            raise HTTPException(409, 'Банк меняется только со старого счёта: сначала скройте карточку старого банка.')
        if data.bank_account_id == old.id:
            raise HTTPException(422, 'Выберите другой банк.')
        cash = get(s, Account, funding.cash_account_id)
        # The usual checks of a plan: an active bank of the same company and currency, the same amounts.
        bank, _, _, _, _, _ = validate_plan(s, cash, req.amount, CashFundingIn(
            bank_account_id=data.bank_account_id, gross_amount=money(funding.gross_amount),
            fee_percent=funding.fee_percent, fee_category_id=funding.fee_category_id, mode=funding.mode,
            source=funding.source, intermediary_name=funding.intermediary_name,
            intermediary_inn=funding.intermediary_inn))
        if card_hidden(s, bank):
            raise HTTPException(409, 'Карточка нового банка скрыта: выберите действующий банк.')
        from .bank_statement_identity import move_record
        if move_record(s, bank.company_id, bank.id) is not None:
            raise HTTPException(409, f'Операции банка «{bank.name}» перенесены на другой счёт: выберите действующий банк.')
        debits = old_bank_debits(s, req, funding, old)
        if debits:
            line = debits[0]
            raise HTTPException(409, f'В выписке старого банка «{old.name}» есть списание {money(line.amount)} {old.currency} '
                                     f'от {line.date:%d.%m.%Y} (документ {line.document_number or "—"}): '
                                     'возможно, наличные по заявке уже сняты со старого банка. Банк не меняется: '
                                     'сначала разберите это списание в выписке старого банка.')
        act_with_right(user, 'request_edit')
        version = req.version
        funding.bank_account_id = bank.id
        # The request's revision changes too (as with every change of the plan): an open form or a decision made on
        # the old bank is refused and reloaded instead of silently writing the old bank back.
        flag_modified(req, 'decision_note')
        s.flush()
        log(s, user, ACTION, 'request', req.id, json.dumps({
            'before': {'bank_account_id': old.id, 'bank_account': old.name},
            'after': {'bank_account_id': bank.id, 'bank_account': bank.name},
            'status': req.status, 'reason': data.reason, 'version': version, 'new_version': req.version},
            ensure_ascii=False))
        return {'id': req.id, 'bank_account_id': bank.id, 'bank_account': bank.name, 'version': funding.version,
                'request_version': req.version}
