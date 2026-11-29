"""Корпоративные карты и валютные заявки (2.38.0: упрощение по решению владельца).

Команды фиксируют уже выполненные банковские факты и никогда не отправляют поручений в банк.
Каждая запись идёт внутри unit(write=True): состояние документа и операции журнала меняются
атомарно, версии документов защищают от повторного проведения.

Корпоративная карта — счёт вида ``card``. Заявка с каналом «Корпоративная карта» хранит процент
и статью комиссии; остатки карты в заявке не показываются. Оплату отмечает расчётный бухгалтер
в карточке заявки: «Оплата корп. картой» по статье заявки и, если указана, «Комиссия за оплату
корп. картой». Как любой счёт, карта не уходит в минус. Ошибочную оплату целиком отменяет
финансовый директор, директор или администратор.

Валютная заявка — банковская заявка в USD/EUR. Валюту под неё покупают через прикреплённую
сумовую заявку (обычная банковская заявка в сумах с обычным согласованием). «Провести конвертацию»
по согласованной сумовой заявке: сумы уходят с её счёта служебной статьёй конвертации (сумовая
заявка закрывается), необязательная комиссия банка — отдельным расходом, на валютный счёт приходит
валюта по курсу. Валютную заявку оплачивают поставщику обычным «Факт оплаты».

Документы версии 2.37 (блочный счёт, частичная оплата, реестр контроля карт) больше не создаются.
Сохранённые прежде документы и их операции остаются в базе и защищены от отдельного исправления.
"""
import datetime as dt
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from types import SimpleNamespace
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, union_all

from .db import Account, Category, Ledger, PaymentRequest, Setting, now, unit
from .security import act_with_right, perms_of, role_perms, session_user
from .section_access import can_edit_section
from .services import (account_balance, all_participants, amount, budget_state, check_payer, get, local_date, log, money,
                       reversal_reference, require_unused_conversion_document, route_complete, today, validate_running_balance)
from .treasury_models import CardPayment, CurrencyConversion, FxFunding, PaymentSplit

router = APIRouter()

SYSTEM_ACTIVITIES = ('unclassified', 'conversion')
CONVERSION_ACTIVITY = 'conversion'
CONVERSION_CATEGORIES = {
    'out': ('Конвертация валюты: продажа сумов', 'outcome'),
    'in': ('Конвертация валюты: покупка валюты', 'income'),
}
# Статусы, в которых валютную или сумовую заявку ещё можно связать.
OPEN_STATES = ('draft', 'pending', 'approved', 'returned')


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


# ---------------------------------------------------------------- расчёты


def is_card(account):
    return account is not None and account.kind == 'card'


def is_fx(account):
    return account is not None and account.kind == 'bank' and account.currency != 'UZS'


def is_uzs_bank(account):
    return account is not None and account.kind == 'bank' and account.currency == 'UZS'


def percent_value(value):
    try:
        percent = Decimal(str(value if value not in (None, '') else '0').replace(',', '.'))
        if not percent.is_finite() or not 0 <= percent < 100 or percent != percent.quantize(Decimal('.01')):
            raise ValueError()
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(422, 'Комиссия должна быть от 0 до 99,99%, не более двух знаков после запятой.')
    return percent


def fee_of(base, percent):
    """Комиссия в сотых долях: округление половины вверх один раз, без float."""
    return int((Decimal(base) * percent / 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def rate_value(value):
    try:
        rate = Decimal(str(value).replace(' ', '').replace(' ', '').replace(' ', '').replace(',', '.'))
        if not rate.is_finite() or rate <= 0 or rate > Decimal('10000000') or rate != rate.quantize(Decimal('.0001')):
            raise ValueError()
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(422, 'Курс конвертации — положительное число сумов за единицу валюты, не более четырёх знаков после запятой.')
    return rate


def rate_text(rate):
    text = format(rate.quantize(Decimal('.0001')), 'f').rstrip('0').rstrip('.')
    whole, _, fraction = text.partition('.')
    return whole + '.' + fraction.ljust(2, '0')


def currency_for(uzs_minor, rate):
    """Валюта (в центах) за сумы (в тийинах) по курсу «сумов за единицу валюты»."""
    return int((Decimal(uzs_minor) / rate).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def effective_rate(uzs_minor, currency_minor):
    return rate_text((Decimal(uzs_minor) / Decimal(currency_minor)).quantize(Decimal('.0001'), rounding=ROUND_HALF_UP))


def number(request_id):
    return f'CF-{request_id:05d}'


# ---------------------------------------------------------------- справочники


def active_outcome_category(s, category_id, message='Для комиссии выберите действующую расходную статью своей компании.'):
    from .category_catalog import catalog
    category = s.get(Category, category_id) if category_id else None
    active = {c.id for c, _ in catalog(s)}
    if (category is None or category.type != 'outcome' or category.activity in SYSTEM_ACTIVITIES
            or category.id not in active):
        raise HTTPException(422, message)
    return category


def fee_categories(s):
    """Расходные статьи компании для комиссии: сначала похожие на «комиссию»."""
    from .category_catalog import catalog
    rows = [c for c, _ in catalog(s) if c.type == 'outcome' and c.activity not in SYSTEM_ACTIVITIES]
    rows.sort(key=lambda c: (0 if 'комисс' in c.name.lower() else 1, c.name))
    return [{'id': c.id, 'name': c.name} for c in rows]


def conversion_category(s, kind):
    """Служебная статья конвертации компании; создаётся только внутри проведения."""
    cid = s.info.get('company_id')
    if cid is None:
        raise HTTPException(409, 'Сначала выберите компанию.')
    key = f'company:{cid}:treasury_conversion_{kind}'
    name, category_type = CONVERSION_CATEGORIES[kind]
    setting = s.get(Setting, key)
    if setting is not None:
        try:
            category = s.get(Category, int(setting.value))
        except (TypeError, ValueError):
            category = None
        if (category is None or category.company_id != cid or category.type != category_type
                or category.activity != CONVERSION_ACTIVITY):
            raise HTTPException(409, 'Служебная статья конвертации требует проверки администратора.')
        return category.id
    names = set(s.scalars(select(Category.name).where(Category.company_id == cid)))
    unique, n = name, 2
    while unique in names:
        unique, n = f'{name} ({n})', n + 1
    category = Category(company_id=cid, name=unique, type=category_type, activity=CONVERSION_ACTIVITY, cost_group='other')
    s.add(category)
    s.flush()
    s.add(Setting(key=key, value=str(category.id)))
    s.flush()
    return category.id


# ---------------------------------------------------------------- связи с журналом и общие проверки


def treasury_ledger_ids(s):
    """Операции документов карт и конвертаций (и прежних, и новых): одна выборка, без загрузки объектов."""
    columns = [CardPayment.payment_ledger_id, CardPayment.fee_ledger_id, CurrencyConversion.block_ledger_id,
               CurrencyConversion.sell_ledger_id, CurrencyConversion.buy_ledger_id, CurrencyConversion.fee_ledger_id,
               CurrencyConversion.return_ledger_id, FxFunding.sell_ledger_id, FxFunding.fee_ledger_id, FxFunding.buy_ledger_id]
    query = union_all(*[select(column.label('ledger_id')).where(column.is_not(None)) for column in columns])
    return {row[0] for row in s.execute(query)}


def card_for(s, request_id):
    return s.scalar(select(CardPayment).where(CardPayment.request_id == request_id))


def funding_of(s, uzs_request_id):
    """Связь сумовой заявки с валютной (если сумовая заявка прикреплена)."""
    return s.scalar(select(FxFunding).where(FxFunding.uzs_request_id == uzs_request_id))


def fundings_of(s, fx_request_id):
    return list(s.scalars(select(FxFunding).where(FxFunding.fx_request_id == fx_request_id).order_by(FxFunding.id)))


def conversion_leftover(conversion, block_entry=None):
    """Сумы прежней (2.37) конвертации, оставшиеся на блочном счёте."""
    if conversion.state not in ('blocked', 'credited'):
        return 0
    blocked = block_entry.amount if block_entry is not None else conversion.block_amount
    return blocked - (conversion.sold_uzs or 0) - (conversion.actual_fee or 0) - (conversion.returned_uzs or 0)


def removal_blockers(s, r):
    """Проверки перед полным удалением неоплаченной заявки (request_retention)."""
    blockers = []
    card = s.scalar(select(CardPayment).where(CardPayment.request_id == r.id).execution_options(company_unscoped=True))
    if card is not None and (card.state != 'planned' or card.payment_ledger_id or card.fee_ledger_id):
        blockers.append('По заявке проведена оплата корпоративной картой. Операции и комиссия должны сохраняться.')
    moving = s.scalar(select(CurrencyConversion.id).where(CurrencyConversion.request_id == r.id,
                      (CurrencyConversion.state.not_in(('planned', 'cancelled'))) | CurrencyConversion.block_ledger_id.is_not(None))
                      .limit(1).execution_options(company_unscoped=True))
    if moving is not None:
        blockers.append('По заявке учтена конвертация: перевод на блочный счёт и зачисление валюты должны сохраняться. '
                        'Снять такую заявку может финансовый директор или директор действием «Удалить»: история и операции сохранятся.')
    split = s.scalar(select(PaymentSplit.id).where((PaymentSplit.parent_request_id == r.id) | (PaymentSplit.child_request_id == r.id))
                     .limit(1).execution_options(company_unscoped=True))
    if split is not None:
        blockers.append('Заявка связана с частичной оплатой поставщику. Оплаченные части должны сохраняться.')
    converted = s.scalar(select(FxFunding.id).where((FxFunding.uzs_request_id == r.id) | (FxFunding.fx_request_id == r.id),
                                                    FxFunding.state == 'converted').limit(1).execution_options(company_unscoped=True))
    if converted is not None:
        blockers.append('По заявке проведена конвертация. Операции конвертации должны сохраняться.')
    return blockers


def delete_plans(s, request_id):
    """Удаляет несостоявшиеся документы вместе с неоплаченной заявкой: план карты и непроведённые связи."""
    for row in s.scalars(select(CardPayment).where(CardPayment.request_id == request_id)):
        s.delete(row)
    for row in s.scalars(select(CurrencyConversion).where(CurrencyConversion.request_id == request_id,
                                                          CurrencyConversion.block_ledger_id.is_(None))):
        s.delete(row)
    for row in s.scalars(select(FxFunding).where((FxFunding.uzs_request_id == request_id) | (FxFunding.fx_request_id == request_id),
                                                 FxFunding.state == 'attached')):
        s.delete(row)


def closing_documents_allowed(s, user, payment):
    """Право приложить чек к оплаченной картой заявке, без побочных эффектов.

    После оплаты картой прикладывают чеки (только добавление): автор заявки, финансовый руководитель
    и расчётный бухгалтер. Возвращает право, которое даёт доступ, или None."""
    if payment.status != 'paid':
        return None
    account = s.get(Account, payment.account_id)
    if not is_card(account):
        return None
    plan = card_for(s, payment.id)
    if plan is None or plan.state != 'paid':
        return None
    permissions = perms_of(user)
    if payment.creator_id == user.id and 'request' in permissions:
        return 'request'
    if 'request_edit' in permissions:
        return 'request_edit'
    if {'request_check', 'pay_bank'} & permissions and can_edit_section(user, 'requests', 'ledger'):
        return 'request_check' if 'request_check' in permissions else 'pay_bank'
    return None


def closing_documents_access(s, user, payment):
    """Вызывается из erp.request_document_access перед обычными правилами изменения документов."""
    right = closing_documents_allowed(s, user, payment)
    if right is None:
        return False
    act_with_right(user, right)
    return True


def require_block_settled(s, r):
    """Сумы прежней конвертации (2.37) не лежат на блочном счёте: перед возвратом на доработку, удалением и закрытием."""
    for conversion in s.scalars(select(CurrencyConversion).where(CurrencyConversion.request_id == r.id,
                                                                 CurrencyConversion.state.in_(('blocked', 'credited')))):
        if conversion_leftover(conversion) > 0:
            raise HTTPException(409, 'Сумы по заявке находятся на блочном счёте. Сначала учтите зачисление валюты или верните сумы на расчётный счёт.')


def require_settled_conversions(s, r):
    """Проверки перед удалением или закрытием заявки (вызывается из main.py).

    Нельзя убрать заявку, пока по ней действует оплата корпоративной картой или проведённая конвертация
    (их сначала отменяют в карточке), и если это часть прежней частичной оплаты."""
    require_block_settled(s, r)
    plan = card_for(s, r.id)
    if plan is not None and plan.state == 'paid':
        raise HTTPException(409, 'Оплату корпоративной картой сначала отменяют в карточке заявки, затем заявку можно удалить.')
    funding = funding_of(s, r.id)
    if funding is not None and funding.state == 'converted':
        raise HTTPException(409, 'По сумовой заявке проведена конвертация. Сначала отмените конвертацию в карточке заявки.')
    if s.scalar(select(PaymentSplit.id).where(PaymentSplit.child_request_id == r.id).limit(1)) is not None:
        raise HTTPException(409, 'Это часть оплаты валютной заявки: её не удаляют и не меняют отдельно.')


def split_parent_participants(s, req, include_check):
    """Участники исходной заявки для части прежней частичной оплаты (вызывается из services.check_payer)."""
    parent_id = s.scalar(select(PaymentSplit.parent_request_id).where(PaymentSplit.child_request_id == req.id))
    parent = s.get(PaymentRequest, parent_id) if parent_id is not None else None
    return all_participants(s, parent, include_check=include_check) if parent is not None else set()


def can_see_accounts(user):
    """Курсы, суммы в сумах и номера документов конвертации видят финансовое руководство и бухгалтерия
    по своей роли (security.role_perms), а не автор заявки и не сотрудник с разовым разрешением раздела."""
    return bool({'view', 'pay_bank', 'request_check', 'request_edit'} & role_perms(user))


# Записи истории заявки с курсами, суммами в сумах, счетами и номерами банковских документов конвертации.
CONVERSION_HISTORY = ('Запланирована конвертация', 'Отменена запланированная конвертация', 'Сумы переведены на блочный счёт',
                      'Зачислена валюта по конвертации', 'Неиспользованные сумы возвращены с блочного счёта',
                      'Проведена конвертация', 'Получена валюта по конвертации', 'Отменена конвертация')


def history_detail(user, action, detail):
    """История заявки для автора без доступа к счетам: этапы конвертации видны, их подробности — нет."""
    return '' if action in CONVERSION_HISTORY and not can_see_accounts(user) else detail


# ---------------------------------------------------------------- план оплаты картой


class CardPlanIn(Input):
    fee_percent: str = Field(default='0', max_length=20)
    fee_category_id: Optional[int] = Field(default=None, ge=1)


def save_card_plan(s, user, request, data, *, provided=True):
    """Вызывается при создании и правке заявки: процент и статья комиссии корпоративной карты."""
    account = get(s, Account, request.account_id)
    current = card_for(s, request.id)
    if not is_card(account):
        if current is not None:
            if current.state != 'planned':
                raise HTTPException(409, 'По заявке уже проведена оплата корпоративной картой. Канал оплаты больше не меняется.')
            s.delete(current)
        if provided and data is not None:
            raise HTTPException(422, 'Комиссию корпоративной карты указывают только для канала «Корпоративная карта».')
        return None
    if current is not None and current.state != 'planned':
        raise HTTPException(409, 'Оплата корпоративной картой уже проведена. Параметры заявки больше не меняются.')
    if data is None:
        data = CardPlanIn(fee_percent=current.fee_percent, fee_category_id=current.fee_category_id) if current else CardPlanIn()
    percent = percent_value(data.fee_percent)
    fee = fee_of(request.amount, percent)
    category = None
    if fee > 0 and data.fee_category_id is None:
        raise HTTPException(422, 'Выберите статью комиссии за оплату корпоративной картой.')
    if data.fee_category_id is not None:
        category = active_outcome_category(s, data.fee_category_id)
    if current is None:
        current = CardPayment(company_id=account.company_id, request_id=request.id, card_account_id=account.id,
                              created_by=user.id)
        s.add(current)
    current.card_account_id = account.id
    current.fee_percent = format(percent, '.2f')
    current.fee_amount = fee
    current.fee_category_id = category.id if category else None
    current.saved_at = now()
    s.flush()
    log(s, user, 'Настроена оплата корпоративной картой', 'request', request.id, json.dumps({
        'card_account_id': account.id, 'fee_percent': current.fee_percent, 'fee_amount': money(fee),
        'fee_category_id': current.fee_category_id}, ensure_ascii=False))
    return current


def after_request_saved(s, user, request, data, *, provided=True):
    """Общий вызов из POST/PUT заявки: план карты и согласованность связей с конвертацией."""
    save_card_plan(s, user, request, data, provided=provided)
    link = s.scalar(select(PaymentSplit).where(PaymentSplit.child_request_id == request.id))
    if link is not None:
        raise HTTPException(409, 'Это часть оплаты валютной заявки: её не удаляют и не меняют отдельно.')
    child = s.scalar(select(PaymentRequest).join(PaymentSplit, PaymentSplit.child_request_id == PaymentRequest.id)
                     .where(PaymentSplit.parent_request_id == request.id).limit(1))
    if child is not None and child.account_id != request.account_id:
        raise HTTPException(409, 'По заявке уже есть частичная оплата: счёт и валюту заявки менять нельзя.')
    for conversion in s.scalars(select(CurrencyConversion).where(CurrencyConversion.request_id == request.id,
                                                                 CurrencyConversion.state != 'cancelled')):
        if conversion.target_account_id != request.account_id:
            raise HTTPException(409, 'По заявке есть конвертация на другой валютный счёт. Сначала отмените её, затем меняйте счёт заявки.')
    account = get(s, Account, request.account_id)
    funding = funding_of(s, request.id)
    if funding is not None and not is_uzs_bank(account):
        raise HTTPException(409, 'Это сумовая заявка на конвертацию: её счёт должен быть сумовым банковским. '
                                 'Сначала открепите её от валютной заявки.')
    fundings = fundings_of(s, request.id)
    if fundings and not is_fx(account):
        raise HTTPException(409, 'К валютной заявке прикреплены сумовые заявки на конвертацию: счёт должен оставаться валютным. '
                                 'Сначала открепите их.')
    if any(f.state == 'converted' and f.currency_account_id != request.account_id for f in fundings):
        raise HTTPException(409, 'По заявке уже получена валюта на другой счёт: счёт заявки менять нельзя.')


# ---------------------------------------------------------------- оплата картой


class CardPayIn(Input):
    version: int = Field(ge=1)
    request_version: int = Field(ge=1)
    date: dt.date
    reference: str = Field(default='', max_length=120)
    fee_amount: str = Field(default='', max_length=40)
    fee_category_id: Optional[int] = Field(default=None, ge=1)
    note: str = Field(default='', max_length=1000)


class CardCancelIn(Input):
    version: int = Field(ge=1)
    reason: str = Field(min_length=10, max_length=1000)


def _visible(s, user, request_id):
    from .requests_api import visible
    return visible(s, user, request_id)


def _require_money_section(user):
    if not can_edit_section(user, 'requests', 'ledger'):
        raise HTTPException(403, 'Для этого раздела доступен только просмотр.')


def _free_reference(s, account_id, reference):
    """Номер документа после отменённой операции: сторнированная проводка сохраняет прежний номер,
    поэтому повторная оплата тем же чеком получает суффикс в журнале, а в документе остаётся исходный номер."""
    taken = s.scalar(select(Ledger.id).where(Ledger.account_id == account_id, Ledger.reference == reference))
    if taken is None or s.scalar(select(Ledger.id).where(Ledger.reversal_of == taken)) is None:
        return reference
    n = 2
    while s.scalar(select(Ledger.id).where(Ledger.account_id == account_id, Ledger.reference == f'{reference}/{n}')) is not None:
        n += 1
    return f'{reference}/{n}'[:160]


def _optional_fee(value):
    """Комиссия необязательна: пустое поле — без комиссии."""
    return amount(value, allow_zero=True) if str(value or '').strip() else 0


def _shortage(account, day, balance, total, main, fee):
    return HTTPException(409,
        f'Недостаточно средств на корпоративной карте «{account.name}» на {day}: остаток {money(balance)} {account.currency}, '
        f'требуется {money(total)} {account.currency} (сумма оплаты {money(main)} + комиссия {money(fee)}). '
        'Оплата не проведена: пополните карту и повторите.')


def _reverse_legs(s, user, leg_ids, reason, label):
    """Сторно операций документа исходной датой; ссылка операции на заявку освобождается."""
    for leg in leg_ids:
        if leg is None:
            continue
        original = get(s, Ledger, leg)
        if original.reversal_of or s.scalar(select(Ledger.id).where(Ledger.reversal_of == leg)):
            raise HTTPException(409, 'Операция уже сторнирована.')
        s.add(Ledger(account_id=original.account_id, kind='in' if original.kind == 'out' else 'out', amount=original.amount,
                     date=original.date, category_id=original.category_id,
                     reference=reversal_reference(s, original.account_id, original.id), reversal_of=original.id,
                     counterparty=original.counterparty, note=reason, creator_id=user.id))
        original.request_id = None
        s.flush()
        log(s, user, label, 'ledger', original.id, reason)


@router.post('/api/treasury/requests/{id}/card-pay')
def card_pay(id: int, data: CardPayIn, request: Request):
    from .services import post_ledger
    with unit(True) as s:
        user, _ = session_user(s, request)
        req = _visible(s, user, id)
        account = get(s, Account, req.account_id)
        if not is_card(account):
            raise HTTPException(409, 'Заявка оплачивается не корпоративной картой.')
        plan = card_for(s, req.id)
        if plan is None:
            raise HTTPException(409, 'В заявке нет параметров оплаты картой. Откройте заявку и сохраните её заново.')
        _require_money_section(user)
        if req.status != 'approved' or not route_complete(req):
            raise HTTPException(409, 'Сначала заявка должна пройти все этапы согласования.')
        if plan.state != 'planned':
            raise HTTPException(409, 'Оплата картой уже проведена. Обновите карточку, не повторяйте платёж.')
        if plan.version != data.version or req.version != data.request_version:
            raise HTTPException(409, 'Заявка или параметры карты изменились. Обновите карточку.')
        # Как в банковском канале: проверка реквизитов совместима с оплатой (CASHFLOW_RULES_RU.md),
        # авторство, правки и согласования запрещают.
        check_payer(s, user, req)
        if account.archived:
            raise HTTPException(409, 'Корпоративная карта в архиве. Сначала восстановите её.')
        fee = _optional_fee(data.fee_amount)
        fee_category = None
        if fee:
            fee_category = active_outcome_category(s, data.fee_category_id or plan.fee_category_id,
                                                   'Для комиссии выберите действующую расходную статью своей компании.')
        if data.date > today():
            raise HTTPException(422, 'Будущий платёж — это заявка, а не факт оплаты.')
        earliest = max(local_date(req.approved_at or req.created_at), account.opening_date)
        if data.date < earliest:
            raise HTTPException(422, f'Дата оплаты не может быть раньше утверждения заявки и начала учёта карты ({earliest}).')
        total = req.amount + fee
        for day in sorted({data.date, today()}):
            balance = account_balance(s, account, day)
            if balance < total:
                raise _shortage(account, day, balance, total, req.amount, fee)
        if fee:
            # При общей статье оплата и комиссия проверяются вместе в месяце оплаты.
            same = fee_category.id == req.category_id
            state = budget_state(s, fee_category.id, str(data.date)[:7], account.currency, fee + (req.amount if same else 0), req.id)
            if state['over'] and state['mode'] == 'hard':
                raise HTTPException(409, 'Жёсткий лимит статьи комиссии превышен. Сначала пересмотрите бюджет комиссии.')
        reference = data.reference.strip()
        if reference and s.scalar(select(CardPayment.id).where(
                CardPayment.card_account_id == account.id, CardPayment.paid_reference == reference,
                CardPayment.state == 'paid').limit(1)) is not None:
            raise HTTPException(409, 'На этой карте уже учтена оплата с таким номером чека.')
        # Номер чека необязателен: без него операция получает служебный номер карты и заявки.
        ledger_reference = _free_reference(s, account.id, reference or f'CARD-{number(req.id)}')
        payment = post_ledger(s, user, SimpleNamespace(
            account_id=account.id, to_account_id=None, category_id=req.category_id, kind='out', amount=money(req.amount),
            date=data.date, counterparty=req.counterparty, reference=ledger_reference,
            note=data.note.strip() or f'Оплата корп. картой по {number(req.id)}', request_id=req.id,
            request_version=req.version, receipt_id=None))
        fee_entry = None
        if fee:
            fee_entry = Ledger(account_id=account.id, category_id=fee_category.id, kind='out', amount=fee, date=data.date,
                               counterparty='Комиссия банка', reference=_free_reference(s, account.id, (ledger_reference + '-FEE')[:160]),
                               note=f'Комиссия за оплату корп. картой по {number(req.id)}', creator_id=user.id)
            s.add(fee_entry)
            s.flush()
        validate_running_balance(s, account)
        plan.state = 'paid'
        plan.paid_date = data.date
        plan.paid_reference = reference
        plan.actual_fee = fee
        if fee_category is not None:
            plan.fee_category_id = fee_category.id
        plan.payment_ledger_id = payment.id
        plan.fee_ledger_id = fee_entry.id if fee_entry else None
        s.flush()
        log(s, user, 'Оплата корпоративной картой', 'request', req.id, json.dumps({
            'card_payment_id': plan.id, 'date': str(data.date), 'reference': reference, 'amount': money(req.amount),
            'fee': money(fee), 'total': money(total), 'payment_ledger_id': payment.id, 'fee_ledger_id': plan.fee_ledger_id,
            'note': data.note}, ensure_ascii=False))
        return treasury_view(s, user, req)


@router.post('/api/treasury/requests/{id}/card-cancel')
def card_cancel(id: int, data: CardCancelIn, request: Request):
    """Исправление ошибочно учтённой оплаты картой: обе операции сторнируются исходной датой."""
    with unit(True) as s:
        user, _ = session_user(s, request)
        req = _visible(s, user, id)
        plan = card_for(s, req.id)
        if plan is None or plan.state != 'paid':
            raise HTTPException(409, 'По заявке нет проведённой оплаты картой.')
        if 'request_delete' not in perms_of(user) or not can_edit_section(user, 'requests', 'ledger'):
            raise HTTPException(403, 'Ошибочную оплату картой отменяет финансовый директор, директор или администратор.')
        act_with_right(user, 'request_delete')
        if plan.version != data.version:
            raise HTTPException(409, 'Параметры оплаты картой изменились. Обновите карточку.')
        account = get(s, Account, plan.card_account_id)
        if account.archived:
            raise HTTPException(409, 'Корпоративная карта в архиве. Сначала восстановите её, затем отменяйте оплату.')
        _reverse_legs(s, user, (plan.payment_ledger_id, plan.fee_ledger_id), data.reason, 'Сторно операции оплаты картой')
        if req.status == 'paid':
            req.status = 'approved'
        plan.state = 'planned'
        plan.paid_date = None
        plan.paid_reference = ''
        plan.actual_fee = plan.balance_before = plan.balance_after = None
        plan.payment_ledger_id = plan.fee_ledger_id = None
        s.flush()
        validate_running_balance(s, account)
        log(s, user, 'Отменена оплата корпоративной картой', 'request', req.id, json.dumps({'reason': data.reason}, ensure_ascii=False))
        return treasury_view(s, user, req)


# ---------------------------------------------------------------- валютная заявка и сумовая заявка на конвертацию


class AttachIn(Input):
    uzs_request_id: int = Field(ge=1)


class FundingVersionIn(Input):
    version: int = Field(ge=1)


class ConvertIn(Input):
    version: int = Field(ge=1)
    date: dt.date
    rate: str = Field(default='', max_length=40)
    currency_amount: str = Field(default='', max_length=40)
    fee_amount: str = Field(default='', max_length=40)
    fee_category_id: Optional[int] = Field(default=None, ge=1)
    reference: str = Field(default='', max_length=120)
    note: str = Field(default='', max_length=1000)


class ConversionCancelIn(Input):
    version: int = Field(ge=1)
    reason: str = Field(min_length=10, max_length=1000)


def can_link(s, user, fx_req):
    """Прикрепляет и открепляет сумовые заявки автор валютной заявки, финансовое руководство и расчётный бухгалтер."""
    permissions = perms_of(user)
    if not can_edit_section(user, 'requests'):
        return False
    return bool({'request_edit', 'pay_bank'} & permissions) or (fx_req.creator_id == user.id and 'request' in permissions)


def _link_right(user, fx_req):
    permissions = perms_of(user)
    for right in ('request_edit', 'pay_bank'):
        if right in permissions:
            return right
    return 'request'


def can_cancel_conversion(user):
    return 'request_delete' in perms_of(user) and can_edit_section(user, 'requests', 'ledger')


def _attachable_query(fx_account):
    linked = select(FxFunding.uzs_request_id)
    parts = select(PaymentSplit.child_request_id)
    cards = select(CardPayment.request_id)
    return (select(PaymentRequest).join(Account, Account.id == PaymentRequest.account_id)
            .where(Account.kind == 'bank', Account.currency == 'UZS', Account.company_id == fx_account.company_id,
                   Account.archived.is_(False), PaymentRequest.status.in_(OPEN_STATES),
                   PaymentRequest.id.not_in(linked), PaymentRequest.id.not_in(parts), PaymentRequest.id.not_in(cards))
            .order_by(PaymentRequest.id.desc()))


def _attachable(s, user, fx_req, fx_account, limit=50):
    from .cash_funding import funding_for
    from .requests_api import can_view_request
    rows = []
    for r in s.scalars(_attachable_query(fx_account).limit(200)):
        if funding_for(s, r.id) is not None or not can_view_request(s, user, r):
            continue
        rows.append(r)
        if len(rows) >= limit:
            break
    return rows


def funding_json(s, user, funding, uzs_req, fx_req, uzs_account):
    from .requests_api import can_view_request, request_actions
    converted = funding.state == 'converted'
    detailed = can_see_accounts(user)
    actions = request_actions(s, user, uzs_req) if uzs_req is not None else []
    return {
        'id': funding.id, 'version': funding.version, 'state': funding.state,
        'uzs_request_id': funding.uzs_request_id, 'uzs_number': number(funding.uzs_request_id),
        'uzs_status': uzs_req.status if uzs_req else '', 'uzs_amount': money(uzs_req.amount) if uzs_req else None,
        'uzs_account': uzs_account.name if uzs_account else '', 'uzs_counterparty': uzs_req.counterparty if uzs_req else '',
        'fx_request_id': funding.fx_request_id, 'fx_number': number(funding.fx_request_id),
        'can_open_uzs': bool(uzs_req and can_view_request(s, user, uzs_req)),
        'can_open_fx': bool(fx_req and can_view_request(s, user, fx_req)),
        'date': str(funding.converted_date) if converted and funding.converted_date else None,
        'rate': funding.rate if converted and detailed else None,
        'currency_amount': money(funding.currency_amount) if converted else None,
        'fee_amount': money(funding.fee_amount or 0) if converted and detailed else None,
        'reference': funding.reference if converted and detailed else '',
        'can_convert': not converted and 'convert' in actions,
        'can_detach': not converted and fx_req is not None and can_link(s, user, fx_req),
        'can_cancel': converted and can_cancel_conversion(user),
    }


def fx_json(s, user, req, account):
    fundings = fundings_of(s, req.id)
    ids = [f.uzs_request_id for f in fundings]
    uzs = {r.id: r for r in s.scalars(select(PaymentRequest).where(PaymentRequest.id.in_(ids)))} if ids else {}
    accounts = {a.id: a for a in s.scalars(select(Account).where(Account.id.in_({r.account_id for r in uzs.values()})))} if uzs else {}
    bought = sum(f.currency_amount or 0 for f in fundings if f.state == 'converted')
    # Валюта, купленная по документам прежней версии (2.37), тоже учитывается в «Куплено».
    bought += sum(c.credited_amount or 0 for c in s.scalars(select(CurrencyConversion).where(
        CurrencyConversion.request_id == req.id, CurrencyConversion.state == 'credited')))
    items = []
    for f in fundings:
        uzs_req = uzs.get(f.uzs_request_id)
        items.append(funding_json(s, user, f, uzs_req, req, accounts.get(uzs_req.account_id) if uzs_req else None))
    return {
        'request_id': req.id, 'number': number(req.id), 'currency': account.currency, 'account': account.name,
        'amount': money(req.amount), 'bought': money(bought), 'missing': money(max(req.amount - bought, 0)),
        'fundings': items, 'can_attach': req.status in OPEN_STATES and can_link(s, user, req),
        'fee_categories': fee_categories(s) if any(i['can_convert'] for i in items) else [],
    }


def funding_view(s, user, req, account, funding):
    """Карточка сумовой заявки, прикреплённой к валютной: ссылка на валютную заявку и конвертация."""
    fx_req = s.get(PaymentRequest, funding.fx_request_id)
    fx_account = s.get(Account, fx_req.account_id) if fx_req else None
    item = funding_json(s, user, funding, req, fx_req, account)
    return {
        'funding': item, 'fx_request_id': funding.fx_request_id, 'fx_number': number(funding.fx_request_id),
        'fx_amount': money(fx_req.amount) if fx_req else None, 'fx_currency': fx_account.currency if fx_account else '',
        'fx_counterparty': fx_req.counterparty if fx_req else '', 'uzs_amount': money(req.amount), 'uzs_account': account.name,
        'fee_categories': fee_categories(s) if item['can_convert'] else [],
    }


def _actions(s, user, req):
    from .requests_api import request_actions
    return request_actions(s, user, req)


def card_json(s, user, req, account):
    plan = card_for(s, req.id)
    actions = _actions(s, user, req)
    planned_fee = plan.fee_amount if plan else 0
    fee = plan.actual_fee if plan and plan.actual_fee is not None else planned_fee
    category = s.get(Category, plan.fee_category_id) if plan and plan.fee_category_id else None
    can_pay = ('card_pay' in actions and plan is not None and plan.state == 'planned'
               and can_edit_section(user, 'requests', 'ledger'))
    return {
        'id': plan.id if plan else None, 'version': plan.version if plan else None, 'state': plan.state if plan else 'planned',
        'account_id': account.id, 'account': account.name, 'currency': account.currency,
        'fee_percent': plan.fee_percent if plan else '0.00', 'fee_amount': money(planned_fee),
        'fee_category_id': plan.fee_category_id if plan else None, 'fee_category': category.name if category else '',
        'actual_fee': money(plan.actual_fee) if plan and plan.actual_fee is not None else None,
        'amount': money(req.amount), 'total': money(req.amount + fee),
        'paid_date': str(plan.paid_date) if plan and plan.paid_date else None, 'paid_reference': plan.paid_reference if plan else '',
        'payment_ledger_id': plan.payment_ledger_id if plan else None, 'fee_ledger_id': plan.fee_ledger_id if plan else None,
        'fee_categories': fee_categories(s) if can_pay else [],
        'can_pay': can_pay,
        'can_cancel': bool(plan and plan.state == 'paid' and 'request_delete' in perms_of(user)
                           and can_edit_section(user, 'requests', 'ledger') and not account.archived),
    }


def treasury_view(s, user, req):
    account = get(s, Account, req.account_id)
    result = {'request_id': req.id, 'number': number(req.id), 'status': req.status, 'version': req.version, 'kind': None}
    if is_card(account):
        result.update(kind='card', card=card_json(s, user, req, account))
    elif is_fx(account):
        result.update(kind='fx', fx=fx_json(s, user, req, account))
    else:
        funding = funding_of(s, req.id)
        if funding is not None:
            result.update(kind='funding', funding=funding_view(s, user, req, account, funding))
    return result


@router.get('/api/treasury/requests/{id}')
def read_treasury(id: int, request: Request):
    with unit() as s:
        user, _ = session_user(s, request)
        return treasury_view(s, user, _visible(s, user, id))


@router.get('/api/treasury/requests/{id}/attachable')
def attachable(id: int, request: Request):
    """Сумовые заявки, которые можно прикрепить к валютной заявке: банковские в сумах, не оплаченные и свободные."""
    with unit() as s:
        user, _ = session_user(s, request)
        fx_req = _visible(s, user, id)
        account = get(s, Account, fx_req.account_id)
        if not is_fx(account):
            raise HTTPException(422, 'Сумовую заявку прикрепляют к валютной заявке.')
        if not can_link(s, user, fx_req):
            raise HTTPException(403, 'Прикрепляет сумовую заявку автор валютной заявки, финансовый руководитель или расчётный бухгалтер.')
        rows = _attachable(s, user, fx_req, account)
        return {'items': [{'id': r.id, 'number': number(r.id), 'amount': money(r.amount), 'status': r.status,
                           'counterparty': r.counterparty, 'purpose': r.purpose[:200], 'due_date': str(r.due_date)} for r in rows]}


@router.post('/api/treasury/requests/{id}/fundings')
def attach(id: int, data: AttachIn, request: Request):
    with unit(True) as s:
        user, _ = session_user(s, request)
        fx_req = _visible(s, user, id)
        account = get(s, Account, fx_req.account_id)
        if not is_fx(account):
            raise HTTPException(422, 'Сумовую заявку прикрепляют к валютной заявке.')
        if fx_req.status not in OPEN_STATES:
            raise HTTPException(409, 'Прикрепить сумовую заявку можно к неоплаченной валютной заявке.')
        if not can_link(s, user, fx_req):
            raise HTTPException(403, 'Прикрепляет сумовую заявку автор валютной заявки, финансовый руководитель или расчётный бухгалтер.')
        act_with_right(user, _link_right(user, fx_req))
        uzs_req = _visible(s, user, data.uzs_request_id)
        if uzs_req.id not in {r.id for r in _attachable(s, user, fx_req, account, limit=10_000)}:
            raise HTTPException(409, 'Эту заявку нельзя прикрепить: нужна неоплаченная банковская заявка в сумах той же компании, '
                                     'не прикреплённая к другой валютной заявке.')
        funding = FxFunding(company_id=account.company_id, fx_request_id=fx_req.id, uzs_request_id=uzs_req.id,
                            state='attached', created_by=user.id)
        s.add(funding)
        s.flush()
        detail = json.dumps({'funding_id': funding.id, 'fx_request_id': fx_req.id, 'uzs_request_id': uzs_req.id,
                             'uzs_amount': money(uzs_req.amount)}, ensure_ascii=False)
        log(s, user, 'Прикреплена сумовая заявка на конвертацию', 'request', fx_req.id, detail)
        log(s, user, 'Прикреплена к валютной заявке', 'request', uzs_req.id, detail)
        return treasury_view(s, user, fx_req)


def _funding_context(s, user, funding_id, version):
    funding = get(s, FxFunding, funding_id)
    if funding.version != version:
        raise HTTPException(409, 'Конвертация уже изменена. Обновите карточку заявки.')
    fx_req = get(s, PaymentRequest, funding.fx_request_id)
    uzs_req = get(s, PaymentRequest, funding.uzs_request_id)
    return funding, fx_req, uzs_req


@router.post('/api/treasury/fundings/{funding_id}/detach')
def detach(funding_id: int, data: FundingVersionIn, request: Request):
    with unit(True) as s:
        user, _ = session_user(s, request)
        funding, fx_req, uzs_req = _funding_context(s, user, funding_id, data.version)
        _visible(s, user, fx_req.id)
        if funding.state != 'attached':
            raise HTTPException(409, 'По заявке уже проведена конвертация. Сначала отмените её.')
        if not can_link(s, user, fx_req):
            raise HTTPException(403, 'Открепляет сумовую заявку автор валютной заявки, финансовый руководитель или расчётный бухгалтер.')
        act_with_right(user, _link_right(user, fx_req))
        detail = json.dumps({'funding_id': funding.id, 'fx_request_id': fx_req.id, 'uzs_request_id': uzs_req.id}, ensure_ascii=False)
        s.delete(funding)
        s.flush()
        log(s, user, 'Откреплена сумовая заявка на конвертацию', 'request', fx_req.id, detail)
        log(s, user, 'Откреплена от валютной заявки', 'request', uzs_req.id, detail)
        return treasury_view(s, user, fx_req)


@router.post('/api/treasury/fundings/{funding_id}/convert')
def convert(funding_id: int, data: ConvertIn, request: Request):
    """«Провести конвертацию»: сумовая заявка закрывается, на валютный счёт приходит валюта."""
    from .services import post_ledger
    with unit(True) as s:
        user, _ = session_user(s, request)
        funding, fx_req, uzs_req = _funding_context(s, user, funding_id, data.version)
        _visible(s, user, uzs_req.id)
        if funding.state != 'attached':
            raise HTTPException(409, 'Конвертация уже проведена. Обновите карточку, не повторяйте её.')
        _require_money_section(user)
        if uzs_req.status != 'approved' or not route_complete(uzs_req):
            raise HTTPException(409, 'Сначала сумовая заявка должна пройти все этапы согласования.')
        uzs_account = get(s, Account, uzs_req.account_id)
        fx_account = get(s, Account, fx_req.account_id)
        if not is_uzs_bank(uzs_account) or not is_fx(fx_account) or uzs_account.company_id != fx_account.company_id:
            raise HTTPException(409, 'Счета заявок не подходят для конвертации: нужна сумовая банковская и валютная банковская заявка одной компании.')
        if fx_req.status in ('deleted', 'rejected', 'cancelled'):
            raise HTTPException(409, 'Валютная заявка снята. Открепите сумовую заявку.')
        if uzs_account.archived or fx_account.archived:
            raise HTTPException(409, 'Счёт заявки в архиве. Сначала восстановите его.')
        # Конвертацию проводит плательщик сумовой заявки: те же права и запреты, что у обычной оплаты.
        check_payer(s, user, uzs_req)
        if data.date > today():
            raise HTTPException(422, 'Конвертацию отмечают фактической датой банка, без будущей даты.')
        if data.date < fx_account.opening_date:
            raise HTTPException(422, f'Дата раньше начала учёта валютного счёта ({fx_account.opening_date}).')
        uzs_minor = uzs_req.amount
        rate = rate_value(data.rate) if data.rate.strip() else None
        currency_minor = amount(data.currency_amount) if data.currency_amount.strip() else None
        if rate is None and currency_minor is None:
            raise HTTPException(422, 'Укажите курс конвертации или сколько валюты пришло.')
        if currency_minor is None:
            currency_minor = currency_for(uzs_minor, rate)
            if currency_minor <= 0:
                raise HTTPException(422, 'По этому курсу валюты получается ноль. Проверьте курс.')
        rate_shown = rate_text(rate) if rate is not None else effective_rate(uzs_minor, currency_minor)
        fee = _optional_fee(data.fee_amount)
        fee_category = None
        if fee:
            fee_category = active_outcome_category(s, data.fee_category_id, 'Для комиссии банка выберите расходную статью.')
            state = budget_state(s, fee_category.id, str(data.date)[:7], uzs_account.currency, fee)
            if state['over'] and state['mode'] == 'hard':
                raise HTTPException(409, 'Жёсткий лимит статьи комиссии превышен. Сначала пересмотрите бюджет.')
        reference = data.reference.strip()
        if reference:
            require_unused_conversion_document(s, [uzs_account.id, fx_account.id], reference, data.date)
            if s.scalar(select(Ledger.id).where(Ledger.account_id.in_([uzs_account.id, fx_account.id]),
                                                Ledger.reference == reference, Ledger.date == data.date).limit(1)) is not None:
                raise HTTPException(409, 'Этот банковский документ уже учтён. Повторный денежный факт заблокирован.')
        if fee:
            for day in sorted({data.date, today()}):
                balance = account_balance(s, uzs_account, day)
                if balance < uzs_minor + fee:
                    raise HTTPException(409,
                        f'Недостаточно средств на счёте «{uzs_account.name}» на {day}: {money(balance)} UZS, '
                        f'требуется {money(uzs_minor + fee)} UZS (конвертация {money(uzs_minor)} + комиссия {money(fee)}).')
        base = f'CONV-{funding.id}'
        label = (f'Конвертация UZS → {fx_account.currency} по {number(uzs_req.id)} для {number(fx_req.id)}, курс {rate_shown}'
                 + (f'; документ банка {reference}' if reference else '') + (f'. {data.note.strip()}' if data.note.strip() else ''))
        # Сумовая заявка закрывается обычной оплатой (маршрут, дата, деньги на счёте и журнал проверяет post_ledger),
        # а операция переносится на служебную статью конвертации: это обмен между своими счетами, не расход.
        sell = post_ledger(s, user, SimpleNamespace(
            account_id=uzs_account.id, to_account_id=None, category_id=uzs_req.category_id, kind='out', amount=money(uzs_minor),
            date=data.date, counterparty=uzs_req.counterparty, reference=_free_reference(s, uzs_account.id, f'{base}-UZS'),
            note=label, request_id=uzs_req.id, request_version=uzs_req.version, receipt_id=None), conversion=True)
        sell.category_id = conversion_category(s, 'out')
        fee_entry = None
        if fee:
            fee_entry = Ledger(account_id=uzs_account.id, category_id=fee_category.id, kind='out', amount=fee, date=data.date,
                               counterparty='Комиссия банка за конвертацию', reference=_free_reference(s, uzs_account.id, f'{base}-FEE'),
                               note=f'Комиссия за конвертацию по {number(uzs_req.id)}', creator_id=user.id)
            s.add(fee_entry)
        buy = Ledger(account_id=fx_account.id, category_id=conversion_category(s, 'in'), kind='in', amount=currency_minor,
                     date=data.date, counterparty='Конвертация валюты', note=label, creator_id=user.id,
                     reference=_free_reference(s, fx_account.id, f'{base}-{fx_account.currency}'))
        s.add(buy)
        s.flush()
        validate_running_balance(s, uzs_account)
        validate_running_balance(s, fx_account)
        funding.state = 'converted'
        funding.uzs_account_id = uzs_account.id
        funding.currency_account_id = fx_account.id
        funding.converted_date = data.date
        funding.rate = rate_shown
        funding.uzs_amount = uzs_minor
        funding.fee_amount = fee
        funding.fee_category_id = fee_category.id if fee_category else None
        funding.currency_amount = currency_minor
        funding.reference = reference
        funding.note = data.note.strip()
        funding.sell_ledger_id = sell.id
        funding.fee_ledger_id = fee_entry.id if fee_entry else None
        funding.buy_ledger_id = buy.id
        funding.converted_by = user.id
        funding.converted_at = now()
        s.flush()
        detail = json.dumps({'funding_id': funding.id, 'date': str(data.date), 'rate': rate_shown, 'uzs': money(uzs_minor),
                             'fee': money(fee), 'currency_amount': money(currency_minor), 'currency': fx_account.currency,
                             'reference': reference, 'sell_ledger_id': sell.id, 'buy_ledger_id': buy.id,
                             'fee_ledger_id': funding.fee_ledger_id}, ensure_ascii=False)
        log(s, user, 'Проведена конвертация', 'request', uzs_req.id, detail)
        log(s, user, 'Получена валюта по конвертации', 'request', fx_req.id, detail)
        return treasury_view(s, user, fx_req)


@router.post('/api/treasury/fundings/{funding_id}/cancel')
def cancel_conversion(funding_id: int, data: ConversionCancelIn, request: Request):
    """Исправление ошибочно проведённой конвертации: операции сторнируются исходной датой,
    сумовая заявка снова ждёт конвертации. Если валюту уже потратили, отмена не проходит."""
    with unit(True) as s:
        user, _ = session_user(s, request)
        funding, fx_req, uzs_req = _funding_context(s, user, funding_id, data.version)
        _visible(s, user, uzs_req.id)
        if funding.state != 'converted':
            raise HTTPException(409, 'По этой заявке нет проведённой конвертации.')
        if not can_cancel_conversion(user):
            raise HTTPException(403, 'Ошибочную конвертацию отменяет финансовый директор, директор или администратор.')
        act_with_right(user, 'request_delete')
        uzs_account = get(s, Account, funding.uzs_account_id)
        fx_account = get(s, Account, funding.currency_account_id)
        if uzs_account.archived or fx_account.archived:
            raise HTTPException(409, 'Счёт конвертации в архиве. Сначала восстановите его, затем отменяйте конвертацию.')
        _reverse_legs(s, user, (funding.buy_ledger_id, funding.sell_ledger_id, funding.fee_ledger_id), data.reason,
                      'Сторно операции конвертации')
        validate_running_balance(s, fx_account)
        validate_running_balance(s, uzs_account)
        if uzs_req.status == 'paid':
            uzs_req.status = 'approved'
        detail = json.dumps({'funding_id': funding.id, 'reason': data.reason, 'rate': funding.rate,
                             'currency_amount': money(funding.currency_amount or 0)}, ensure_ascii=False)
        funding.state = 'attached'
        funding.converted_date = funding.rate = funding.uzs_amount = funding.fee_amount = None
        funding.fee_category_id = funding.currency_amount = None
        funding.reference = funding.note = ''
        funding.sell_ledger_id = funding.fee_ledger_id = funding.buy_ledger_id = None
        funding.converted_by = funding.converted_at = None
        s.flush()
        log(s, user, 'Отменена конвертация', 'request', uzs_req.id, detail)
        log(s, user, 'Отменена конвертация', 'request', fx_req.id, detail)
        return treasury_view(s, user, fx_req)
