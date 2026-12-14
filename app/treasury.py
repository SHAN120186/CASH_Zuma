"""Корпоративные карты и валютные заявки (2.38.0: упрощение по решению владельца).

Команды фиксируют уже выполненные банковские факты и никогда не отправляют поручений в банк.
Каждая запись идёт внутри unit(write=True): состояние документа и операции журнала меняются
атомарно, версии документов защищают от повторного проведения.

Корпоративная карта — счёт вида ``card``. Заявка с каналом «Корпоративная карта» хранит процент
и статью комиссии; остатки карты в заявке не показываются. Оплату отмечает расчётный бухгалтер
в карточке заявки: «Оплата корп. картой» по статье заявки и, если указана, «Комиссия за оплату
корп. картой». Как любой счёт, карта не уходит в минус. Ошибочную оплату целиком отменяет
финансовый директор, директор или администратор.

Валютная заявка — банковская заявка в USD/EUR. Валюту под неё покупают кнопкой «Конвертация»
в карточке утверждённой заявки (выбор владельца — вариант 2): сумы уходят с сумового банковского
счёта служебной статьёй конвертации, необязательная комиссия банка — отдельным расходом, на валютный
счёт заявки приходит валюта по курсу. Карточка показывает, сколько нужно, сколько куплено и сколько
не хватает. Поставщику заявку оплачивают обычным «Факт оплаты». Ошибочную конвертацию целиком отменяют
финансовый директор, директор или администратор (в карточке или «Сторно» в журнале).

Документы версии 2.37 (блочный счёт, частичная оплата, реестр контроля карт) больше не создаются.
Сохранённые прежде документы и их операции остаются в базе и защищены от отдельного исправления.
"""
import datetime as dt
import json
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from types import SimpleNamespace
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, union_all
from sqlalchemy.orm.attributes import flag_modified

from .bank_statement_identity import refuse_moved_source
from .db import Account, Category, Ledger, PaymentRequest, Setting, now, unit
from .security import act_with_right, perms_of, role_perms, session_user
from .section_access import can_edit_section
from .services import (account_balance, all_participants, amount, budget_state, check_payer, enforce_reserved_funds, get,
                       local_date, log, money, reversal_reference, require_unused_conversion_document, route_complete, today,
                       validate_running_balance)
from .treasury_models import CardPayment, CurrencyConversion, FxConversion, PaymentSplit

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


# «12,800» — запятая как разделитель тысяч (так пишут курс в английском формате): прочитать его как 12,8
# значит купить в тысячу раз больше валюты. Такой курс просят записать однозначно.
AMBIGUOUS_RATE = re.compile(r'^\d{1,3}(?:,\d{3})+$')
# Сумов за доллар или евро не бывает меньше 100: «12.800» (точка как разделитель тысяч) или «0,0001» — ошибка ввода.
MIN_RATE = Decimal('100')


def rate_value(value):
    compact = str(value).replace(' ', '').replace('\u00a0', '').replace('\u202f', '')
    if AMBIGUOUS_RATE.match(compact):
        raise HTTPException(422, 'Курс с запятой перед тремя цифрами неоднозначен. Напишите его как 12 800 или 12800,50.')
    try:
        rate = Decimal(str(value).replace(' ', '').replace(' ', '').replace(' ', '').replace(',', '.'))
        if not rate.is_finite() or rate <= 0 or rate > Decimal('10000000') or rate != rate.quantize(Decimal('.0001')):
            raise ValueError()
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(422, 'Курс конвертации — положительное число сумов за единицу валюты, не более четырёх знаков после запятой.')
    if rate < MIN_RATE:
        raise HTTPException(422, 'Курс — сколько сумов стоит 1 единица валюты; меньше 100 сумов он не бывает. Проверьте курс: «12.800» пишут как 12 800.')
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
               CurrencyConversion.return_ledger_id, FxConversion.sell_ledger_id, FxConversion.fee_ledger_id, FxConversion.buy_ledger_id]
    query = union_all(*[select(column.label('ledger_id')).where(column.is_not(None)) for column in columns])
    return {row[0] for row in s.execute(query)}


def card_for(s, request_id):
    return s.scalar(select(CardPayment).where(CardPayment.request_id == request_id))


def conversion_leg_ids(s):
    """Операции действующих конвертаций 2.38: их «Сторно» в журнале отменяет конвертацию целиком."""
    columns = [FxConversion.sell_ledger_id, FxConversion.fee_ledger_id, FxConversion.buy_ledger_id]
    query = union_all(*[select(column.label('ledger_id')).where(column.is_not(None), FxConversion.state == 'done') for column in columns])
    return {row[0] for row in s.execute(query)}


def conversions_of(s, request_id):
    return list(s.scalars(select(FxConversion).where(FxConversion.request_id == request_id, FxConversion.state == 'done')
                          .order_by(FxConversion.date, FxConversion.id)))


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
    return blockers


def delete_plans(s, request_id):
    """Удаляет несостоявшиеся документы вместе с неоплаченной заявкой: план карты и прежние непроведённые планы."""
    for row in s.scalars(select(CardPayment).where(CardPayment.request_id == request_id)):
        s.delete(row)
    for row in s.scalars(select(CurrencyConversion).where(CurrencyConversion.request_id == request_id,
                                                          CurrencyConversion.block_ledger_id.is_(None))):
        s.delete(row)
    # Конвертация — факт на счетах, она остаётся; у удалённой заявки снимается только ссылка.
    for row in s.scalars(select(FxConversion).where(FxConversion.request_id == request_id)):
        row.request_id = None
    from .treasury_plan import delete_request_plan
    delete_request_plan(s, request_id)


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


def require_not_payment_part(s, request):
    """Часть платежа защищена одинаково при правке, закрытии и удалении."""
    if s.scalar(select(PaymentSplit.id).where(PaymentSplit.child_request_id == request.id).limit(1)) is None:
        return
    if get(s, Account, request.account_id).currency == 'UZS':
        raise HTTPException(409, 'Это часть оплаты заявки: её не удаляют и не меняют отдельно.')
    raise HTTPException(409, 'Это часть оплаты валютной заявки: её не удаляют и не меняют отдельно.')


def require_settled_conversions(s, r):
    """Проверки перед удалением или закрытием заявки (вызывается из main.py).

    Нельзя убрать заявку, пока по ней действует оплата корпоративной картой (её сначала отменяют в карточке),
    и если это часть оплаты по выписке или прежней валютной заявки."""
    require_block_settled(s, r)
    from .bank_statement_installments import require_no_open_parts
    require_no_open_parts(s, r)
    plan = card_for(s, r.id)
    if plan is not None and plan.state == 'paid':
        raise HTTPException(409, 'Оплату корпоративной картой сначала отменяют в карточке заявки, затем заявку можно удалить.')
    require_not_payment_part(s, r)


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
                      'Проведена конвертация', 'Получена валюта по конвертации', 'Отменена конвертация',
                      'Заявка переведена в валюту', 'Заявка возвращена в сумы')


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
    from .treasury_plan import forget_stale_plan
    forget_stale_plan(s, request)
    require_not_payment_part(s, request)
    child = s.scalar(select(PaymentRequest).join(PaymentSplit, PaymentSplit.child_request_id == PaymentRequest.id)
                     .where(PaymentSplit.parent_request_id == request.id).limit(1))
    if child is not None and child.account_id != request.account_id:
        raise HTTPException(409, 'По заявке уже есть частичная оплата: счёт и валюту заявки менять нельзя.')
    for conversion in s.scalars(select(CurrencyConversion).where(CurrencyConversion.request_id == request.id,
                                                                 CurrencyConversion.state != 'cancelled')):
        if conversion.state == 'planned' and conversion.block_ledger_id is None:
            # План 2.37 не двигал деньги, а этапов блочного счёта больше нет: при смене счёта план снимается.
            if conversion.target_account_id != request.account_id:
                s.delete(conversion)
            continue
        if conversion.target_account_id != request.account_id:
            raise HTTPException(409, 'По заявке есть конвертация на другой валютный счёт. Сначала отмените её, затем меняйте счёт заявки.')
    if any(c.to_account_id != request.account_id for c in conversions_of(s, request.id)):
        raise HTTPException(409, 'Под заявку уже куплена валюта на её счёт: счёт заявки менять нельзя.')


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
        # Связанная с выпиской операция снова требует сверки этой выписки, как и при обычном «Сторно».
        from .bank_statement_guard import refresh_reconciliation_after_reversal
        refresh_reconciliation_after_reversal(s, user, original)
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
        # Сначала состояние оплаты: у оплаченной заявки статус уже 'paid', и иначе повтор получил бы
        # сообщение о согласовании вместо «оплата уже проведена».
        if plan.state != 'planned':
            raise HTTPException(409, 'Оплата картой уже проведена. Обновите карточку, не повторяйте платёж.')
        if req.status != 'approved' or not route_complete(req):
            raise HTTPException(409, 'Сначала заявка должна пройти все этапы согласования.')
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


# ---------------------------------------------------------------- конвертация: сумы → валюта одним шагом


class ConversionIn(Input):
    request_version: int = Field(ge=1)
    date: dt.date
    from_account_id: int = Field(ge=1)
    uzs_amount: str = Field(max_length=40)
    rate: str = Field(default='', max_length=40)
    currency_amount: str = Field(default='', max_length=40)
    fee_amount: str = Field(default='', max_length=40)
    fee_category_id: Optional[int] = Field(default=None, ge=1)
    reference: str = Field(default='', max_length=120)
    note: str = Field(default='', max_length=1000)


class ConversionCancelIn(Input):
    version: int = Field(ge=1)
    reason: str = Field(min_length=10, max_length=1000)


def can_convert(user):
    """Конвертацию вносит расчётный бухгалтер (pay_bank) или руководство — финансовый директор, директор,
    администратор (request_delete), при открытых для изменения разделах «Заявки» и «Операции», как и оплату картой.
    Право ведения операций (write) само по себе конвертацию не даёт: например, у оператора."""
    return bool({'pay_bank', 'request_delete'} & perms_of(user)) and can_edit_section(user, 'requests', 'ledger')


def can_cancel_conversion(user):
    """Ошибочную конвертацию отменяют те же, кто отменяет ошибочную оплату картой."""
    return 'request_delete' in perms_of(user) and can_edit_section(user, 'requests', 'ledger')


def convertible(req):
    """Валюту покупают под утверждённую заявку, прошедшую все этапы согласования."""
    return req.status == 'approved' and route_complete(req)


def conversion_json(conversion, accounts, detailed=True):
    source = accounts.get(conversion.from_account_id)
    target = accounts.get(conversion.to_account_id)
    return {'id': conversion.id, 'version': conversion.version, 'date': str(conversion.date), 'state': conversion.state,
            'from_account': source.name if source else '', 'to_account': target.name if target else '',
            'currency': target.currency if target else '', 'currency_amount': money(conversion.currency_amount),
            'uzs_amount': money(conversion.uzs_amount) if detailed else None, 'rate': conversion.rate if detailed else None,
            'fee_amount': money(conversion.fee_amount) if detailed else None, 'reference': conversion.reference if detailed else '',
            'request_id': conversion.request_id, 'number': number(conversion.request_id) if conversion.request_id else None}


def legacy_credited(s, req):
    """Валюта, зачисленная под заявку прежней (2.37) конвертацией и ещё не истраченная частями прежней частичной оплаты."""
    legacy = sum(c.credited_amount or 0 for c in s.scalars(select(CurrencyConversion).where(
        CurrencyConversion.request_id == req.id, CurrencyConversion.state == 'credited')))
    if legacy:
        paid_parts = s.scalar(select(func.coalesce(func.sum(PaymentRequest.amount), 0)).join(
            PaymentSplit, PaymentSplit.child_request_id == PaymentRequest.id).where(
            PaymentSplit.parent_request_id == req.id, PaymentRequest.status == 'paid')) or 0
        legacy = max(legacy - paid_parts, 0)
    return legacy


def fx_json(s, user, req, account):
    conversions = conversions_of(s, req.id)
    accounts = {a.id: a for a in s.scalars(select(Account).where(Account.id.in_(
        {c.from_account_id for c in conversions} | {c.to_account_id for c in conversions})))} if conversions else {}
    bought = sum(c.currency_amount for c in conversions)
    # Валюта, купленная документами прежней версии (2.37), тоже входит в «Куплено».
    legacy_bought = legacy_credited(s, req)
    bought += legacy_bought
    detailed = can_see_accounts(user)
    open_request = req.status in ('draft', 'pending', 'approved', 'returned')
    return {'request_id': req.id, 'number': number(req.id), 'currency': account.currency, 'account_id': account.id,
            'account': account.name, 'amount': money(req.amount), 'bought': money(bought),
            'legacy_bought': money(legacy_bought) if legacy_bought else None,
            'missing': money(max(req.amount - bought, 0)) if open_request else '0.00',
            'conversions': [conversion_json(c, accounts, detailed) for c in conversions],
            'can_convert': convertible(req) and not account.archived and can_convert(user),
            'convert_after_approval': req.status in ('draft', 'pending', 'returned') and can_convert(user),
            'can_cancel': bool(conversions) and can_cancel_conversion(user),
            # Сумы прежней (2.37) конвертации, оставшиеся на блочном счёте: их возвращает руководство.
            'legacy': _legacy_json(s, user, req),
            # 2.39.0: заявку перевёл в валюту бухгалтер на проверке — исходные сумы, курс и счёт.
            'plan': _plan_json(s, user, req)}


def _plan_json(s, user, req):
    from .treasury_plan import plan_json
    return plan_json(s, user, req)


def _legacy_json(s, user, req):
    from .treasury_legacy import legacy_json
    return legacy_json(s, user, req)


def _conversion_accounts(s, data, req):
    source = get(s, Account, data.from_account_id)
    target = get(s, Account, req.account_id)
    if not is_uzs_bank(source):
        raise HTTPException(422, 'Списывать сумы на конвертацию можно с сумового банковского счёта.')
    if not is_fx(target):
        raise HTTPException(409, 'Конвертация проводится только в валютной банковской заявке.')
    if source.company_id != target.company_id:
        raise HTTPException(422, 'Конвертация проводится между счетами одной компании.')
    if source.archived or target.archived:
        raise HTTPException(409, 'Счёт в архиве. Сначала восстановите его.')
    return source, target


@router.post('/api/treasury/requests/{id}/conversions')
def create_conversion(id: int, data: ConversionIn, request: Request):
    """«Конвертация» в карточке валютной заявки: сумы списываются с сумового счёта, валюта приходит
    на счёт заявки по курсу. Поставщику заявку потом оплачивают обычным «Факт оплаты»."""
    with unit(True) as s:
        user, _ = session_user(s, request)
        req = _visible(s, user, id)
        if not can_convert(user):
            raise HTTPException(403, 'Конвертацию проводит расчётный бухгалтер, финансовый директор или директор.')
        source, target = _conversion_accounts(s, data, req)
        if not convertible(req):
            raise HTTPException(409, 'Валюту покупают под утверждённую заявку, прошедшую все этапы согласования.')
        if req.version != data.request_version:
            raise HTTPException(409, 'Заявка изменилась. Обновите карточку.')
        act_with_right(user, 'pay_bank' if 'pay_bank' in perms_of(user) else 'request_delete')
        day = data.date
        if day > today():
            raise HTTPException(422, 'Конвертацию вносят фактической датой банка, без будущей даты.')
        if day < max(source.opening_date, target.opening_date):
            raise HTTPException(422, 'Дата раньше начала учёта одного из счетов.')
        # 2.41.0: an old card whose operations moved to another bank takes no conversion from the cutoff.
        refuse_moved_source(s, source, day)
        refuse_moved_source(s, target, day)
        uzs_minor = amount(data.uzs_amount)
        rate = rate_value(data.rate) if data.rate.strip() else None
        currency_minor = amount(data.currency_amount) if data.currency_amount.strip() else None
        if rate is None and currency_minor is None:
            raise HTTPException(422, 'Укажите курс или сколько валюты пришло.')
        if currency_minor is None:
            currency_minor = currency_for(uzs_minor, rate)
            if currency_minor <= 0:
                raise HTTPException(422, 'По этому курсу валюты получается ноль. Проверьте курс.')
        if rate is not None:
            by_rate = currency_for(uzs_minor, rate)
            # Опечатка в «Придёт» (лишний ноль) провела бы несуществующую валюту: расхождение с курсом больше 2% — отказ.
            if abs(currency_minor - by_rate) * 50 > by_rate:
                raise HTTPException(422, f'Зачисленная валюта отличается от суммы по курсу ({money(by_rate)}) больше чем на 2%. '
                                         'Проверьте курс и сумму «Придёт» или оставьте курс пустым, если банк зачислил другую сумму.')
        # Покупка больше двух сумм заявки — почти наверняка ошибка в курсе или сумме, а не реальная сделка.
        already = sum(c.currency_amount for c in conversions_of(s, req.id)) + legacy_credited(s, req)
        if already + currency_minor > 2 * req.amount:
            raise HTTPException(422, 'С этой конвертацией куплено бы больше двух сумм заявки. Проверьте курс и суммы.')
        # Курс сохраняется введённым, только если валюта посчитана по нему; вписанная вручную зачисленная сумма
        # даёт расчётный курс, чтобы курс и суммы в документе не противоречили друг другу.
        if rate is not None and currency_minor == currency_for(uzs_minor, rate):
            rate_shown = rate_text(rate)
        else:
            rate_shown = effective_rate(uzs_minor, currency_minor)
        fee = _optional_fee(data.fee_amount)
        fee_category = None
        if fee:
            fee_category = active_outcome_category(s, data.fee_category_id, 'Для комиссии банка выберите расходную статью.')
            state = budget_state(s, fee_category.id, str(day)[:7], source.currency, fee)
            if state['over'] and state['mode'] == 'hard':
                raise HTTPException(409, 'Жёсткий лимит статьи комиссии превышен. Сначала пересмотрите бюджет.')
        reference = data.reference.strip()
        if reference:
            require_unused_conversion_document(s, [source.id, target.id], reference, day)
            if s.scalar(select(Ledger.id).where(Ledger.account_id.in_([source.id, target.id]), Ledger.reference == reference,
                                                Ledger.date == day).limit(1)) is not None:
                raise HTTPException(409, 'Этот банковский документ уже учтён. Повторный денежный факт заблокирован.')
        # Конвертация не забирает сумы, зарезервированные утверждёнными сумовыми заявками.
        enforce_reserved_funds(s, source, day, uzs_minor + fee, include_bank_hold=False)
        conversion = FxConversion(company_id=source.company_id, request_id=req.id, date=day,
                                  from_account_id=source.id, to_account_id=target.id, uzs_amount=uzs_minor, rate=rate_shown,
                                  currency_amount=currency_minor, fee_amount=fee, fee_category_id=fee_category.id if fee_category else None,
                                  reference=reference, note=data.note.strip(), state='done', created_by=user.id)
        s.add(conversion)
        # Новая версия заявки: повторная отправка той же формы (потерянный ответ, двойной клик, вторая вкладка)
        # не проведёт вторую конвертацию.
        flag_modified(req, 'decision_note')
        s.flush()
        base = f'CONV-{conversion.id}'
        label = (f'Конвертация UZS → {target.currency} по курсу {rate_shown} под {number(req.id)}'
                 + (f'; документ банка {reference}' if reference else '') + (f'. {conversion.note}' if conversion.note else ''))
        # 2.44.0: суммы, уже учтённые выпиской «На разбор» за этот день, не записываются конвертацией второй раз.
        from .payment_guards import refuse_statement_twin
        refuse_statement_twin(s, source, 'out', uzs_minor, day)
        refuse_statement_twin(s, target, 'in', currency_minor, day)
        sell = Ledger(account_id=source.id, category_id=conversion_category(s, 'out'), kind='out', amount=uzs_minor, date=day,
                      counterparty='Конвертация валюты', reference=_free_reference(s, source.id, f'{base}-UZS'), note=label,
                      creator_id=user.id)
        buy = Ledger(account_id=target.id, category_id=conversion_category(s, 'in'), kind='in', amount=currency_minor, date=day,
                     counterparty='Конвертация валюты', reference=_free_reference(s, target.id, f'{base}-{target.currency}'),
                     note=label, creator_id=user.id)
        s.add_all([sell, buy])
        fee_entry = None
        if fee:
            fee_entry = Ledger(account_id=source.id, category_id=fee_category.id, kind='out', amount=fee, date=day,
                               counterparty='Комиссия банка за конвертацию', reference=_free_reference(s, source.id, f'{base}-FEE'),
                               note=f'Комиссия за конвертацию UZS → {target.currency}', creator_id=user.id)
            s.add(fee_entry)
        s.flush()
        validate_running_balance(s, source)
        validate_running_balance(s, target)
        conversion.sell_ledger_id = sell.id
        conversion.buy_ledger_id = buy.id
        conversion.fee_ledger_id = fee_entry.id if fee_entry else None
        s.flush()
        detail = json.dumps({'conversion_id': conversion.id, 'date': str(day), 'from_account_id': source.id,
                             'to_account_id': target.id, 'uzs': money(uzs_minor), 'rate': rate_shown, 'fee': money(fee),
                             'currency_amount': money(currency_minor), 'currency': target.currency, 'reference': reference},
                            ensure_ascii=False)
        log(s, user, 'Проведена конвертация', 'ledger', sell.id, detail)
        log(s, user, 'Получена валюта по конвертации', 'request', req.id, detail)
        return treasury_view(s, user, req)


@router.post('/api/treasury/requests/{id}/conversions/{conversion_id}/cancel')
def cancel_request_conversion(id: int, conversion_id: int, data: ConversionCancelIn, request: Request):
    """Отмена ошибочно внесённой конвертации из карточки заявки: все её операции сторнируются исходной датой."""
    with unit(True) as s:
        user, _ = session_user(s, request)
        req = _visible(s, user, id)
        conversion = s.get(FxConversion, conversion_id)
        if conversion is None or conversion.request_id != req.id or conversion.state != 'done':
            raise HTTPException(409, 'Конвертация уже отменена или относится к другой заявке. Обновите карточку.')
        if not can_cancel_conversion(user):
            raise HTTPException(403, 'Ошибочную конвертацию отменяет финансовый директор, директор или администратор.')
        act_with_right(user, 'request_delete')
        if conversion.version != data.version:
            raise HTTPException(409, 'Конвертация изменилась. Обновите карточку.')
        cancel_conversion(s, user, conversion, data.reason, conversion.sell_ledger_id)
        return treasury_view(s, user, req)


def conversion_by_ledger(s, ledger_id):
    """Действующая конвертация, к которой относится операция журнала."""
    return s.scalar(select(FxConversion).where(FxConversion.state == 'done', (FxConversion.sell_ledger_id == ledger_id)
                                               | (FxConversion.buy_ledger_id == ledger_id) | (FxConversion.fee_ledger_id == ledger_id)))


def cancel_conversion(s, user, conversion, reason, clicked):
    """«Сторно» любой операции конвертации в журнале отменяет конвертацию целиком (вызывается из main.reverse).
    Если валюту уже потратили, сторно не проходит: счёт ушёл бы в минус."""
    source = get(s, Account, conversion.from_account_id)
    target = get(s, Account, conversion.to_account_id)
    if source.archived or target.archived:
        raise HTTPException(409, 'Счёт конвертации в архиве. Сначала восстановите его.')
    _reverse_legs(s, user, (conversion.buy_ledger_id, conversion.sell_ledger_id, conversion.fee_ledger_id), reason,
                  'Сторно операции конвертации')
    validate_running_balance(s, target)
    validate_running_balance(s, source)
    # Даже при разрешённом овердрафте потраченную валюту отменой не «возвращают» в минус счёта.
    if target.allow_overdraft and account_balance(s, target, today()) < 0:
        raise HTTPException(409, f'Валюту этой конвертации уже потратили: счёт «{target.name}» ушёл бы в минус. Отмена не проведена.')
    # Резервы других утверждённых заявок здесь намеренно не проверяются: отмена возвращает счёт к состоянию до
    # конвертации, а другие валютные заявки обычно и так ждут свою валюту (CASHFLOW_RULES_RU.md).
    conversion.state = 'cancelled'
    conversion.cancel_reason = reason
    conversion.cancelled_by = user.id
    conversion.cancelled_at = now()
    s.flush()
    detail = json.dumps({'conversion_id': conversion.id, 'reason': reason}, ensure_ascii=False)
    log(s, user, 'Отменена конвертация', 'ledger', conversion.sell_ledger_id, detail)
    if conversion.request_id is not None:
        log(s, user, 'Отменена конвертация', 'request', conversion.request_id, detail)
    return s.scalar(select(Ledger).where(Ledger.reversal_of == clicked))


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
    elif is_uzs_bank(account):
        # 2.39.0: сумовую заявку на проверке бухгалтер переводит в валюту.
        from .treasury_plan import can_plan, uzs_json
        if can_plan(s, user, req, account):
            result.update(kind='uzs', uzs=uzs_json(s, user, req, account))
    return result


@router.get('/api/treasury/requests/{id}')
def read_treasury(id: int, request: Request):
    with unit() as s:
        user, _ = session_user(s, request)
        return treasury_view(s, user, _visible(s, user, id))
