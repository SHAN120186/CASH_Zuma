"""Перевод сумовой заявки в валюту на проверке расчётного бухгалтера (2.39.0, решение владельца).

Сотрудник пишет заявку в сумах. Расчётный бухгалтер на этапе «Проверка» нажимает «Конвертировать»,
сам вписывает курс банка и выбирает валютный банковский счёт. Заявка становится валютной: счёт заявки —
валютный, сумма — сумы ÷ курс (округление половины вверх до цента). Финансовый директор и директор
утверждают уже валютную сумму. Деньги при этом не двигаются: после утверждения валюту покупают
«Конвертацией» в карточке (форма заполнена сумами и курсом отсюда), поставщику платят «Факт оплаты».

Перевод — действие этапа проверки, а не правка заявки: бухгалтер не становится «последним редактором»
и сам проверяет заявку дальше, но согласовать её на следующих этапах уже не может (в том числе по ВрИО).
Маршрут согласования пересчитывается по политике статьи в новой валюте и только усиливается: если по сумме
в сумах нужен директор, он остаётся — и при повторной отправке после возврата, и при правке. «Вернуть в
сумы» на той же проверке восстанавливает счёт и сумму; прежний снимок маршрута — если маршрут с тех пор не
пересчитывали, иначе берётся снимок статьи в сумах, и он не слабее текущего.
"""
import json

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field
from sqlalchemy import select

from .db import Account, Category, now, unit
from .section_access import can_edit_section
from .security import act_as, has_role, perms_of, session_user
from .services import (approval_stage, category_policy, check_request_version, get, local_date, log, money,
                       requires_director, round_participants)
from .treasury import (Input, _visible, conversions_of, currency_for, is_fx, is_uzs_bank, number, rate_text, rate_value,
                       treasury_view)
from .treasury_models import RequestFxPlan

router = APIRouter()


class PlanIn(Input):
    version: int = Field(ge=1)
    to_account_id: int = Field(ge=1)
    rate: str = Field(max_length=40)


class PlanCancelIn(Input):
    version: int = Field(ge=1)


def plan_for(s, request_id):
    return s.scalar(select(RequestFxPlan).where(RequestFxPlan.request_id == request_id))


def is_current(plan, req):
    """План описывает заявку, пока её счёт и сумма — те, что получились при переводе."""
    return plan is not None and plan.to_account_id == req.account_id and plan.currency_amount == req.amount


def uzs_needs_director(s, req, plan):
    """Нужен ли директор по политике статьи для суммы заявки в сумах до перевода."""
    policy, threshold = category_policy(get(s, Category, req.category_id), 'UZS')
    return policy == 'always' or (policy == 'threshold' and plan.uzs_amount > threshold)


def _converted_needing_director(s, req):
    """Перевод снят правкой, но заявка осталась валютной: нужен ли был директор по сумме в сумах.

    Берётся последняя запись журнала о переводе или возврате в сумы; запись о переводе хранит
    uzs_director (с 2.40.0) или director_required (2.39.0)."""
    from .db import Audit
    account = get(s, Account, req.account_id)
    if account.currency == 'UZS':
        return False
    row = s.execute(select(Audit.action, Audit.detail).where(
        Audit.entity == 'request', Audit.entity_id == str(req.id),
        Audit.action.in_(('Заявка переведена в валюту', 'Заявка возвращена в сумы'))).order_by(Audit.id.desc()).limit(1)).first()
    if row is None or row[0] != 'Заявка переведена в валюту':
        return False
    try:
        detail = json.loads(row[1] or '{}')
    except ValueError:
        return True
    return bool(detail.get('uzs_director', detail.get('director_required', True)))


def keep_director(s, req):
    """Маршрут валютной заявки, переведённой из сумов, не теряет директора, нужного по сумме в сумах:
    вызывается после каждого пересчёта снимка (повторная отправка, правка), в том числе когда правка
    уже сняла перевод. Усиление записывает новый момент снимка: «Вернуть в сумы» тогда не восстановит
    более слабый прежний снимок."""
    if requires_director(req):
        return
    plan = plan_for(s, req.id)
    needed = uzs_needs_director(s, req, plan) if is_current(plan, req) else _converted_needing_director(s, req)
    if needed:
        req.route_policy, req.route_threshold, req.route_at = 'always', None, now()



def _funded(s, req):
    from .cash_funding import funding_for
    return funding_for(s, req.id) is not None


def at_check(req):
    return req.status == 'pending' and approval_stage(req) == 'check'


def may_plan(s, user, req):
    """Тот же круг, что и у действия «Проверено»: расчётный бухгалтер компании, не участник этой заявки,
    при открытом для изменения разделе «Заявки»."""
    return ('request_check' in perms_of(user) and has_role(user, 'accountant') and can_edit_section(user, 'requests')
            and user.id not in round_participants(s, req))


def currency_accounts(s, company_id):
    return [a for a in s.scalars(select(Account).where(Account.company_id == company_id, Account.kind == 'bank',
                                                       Account.currency != 'UZS', Account.archived.is_(False))
                                 .order_by(Account.currency, Account.name))]


def can_plan(s, user, req, account):
    return (at_check(req) and is_uzs_bank(account) and not account.archived and plan_for(s, req.id) is None
            and not _funded(s, req) and may_plan(s, user, req))


def uzs_json(s, user, req, account):
    """Сумовая заявка на проверке: что нужно для перевода в валюту."""
    active = currency_accounts(s, account.company_id)
    # Скрытые карточкой счета («Скрыть карточку») не предлагаются, как и в других денежных формах; без видимых — все.
    from .main import hidden_bank_cards
    hidden = hidden_bank_cards(s, active)
    visible = [a for a in active if a.id not in hidden] or active
    return {'request_id': req.id, 'number': number(req.id), 'amount': money(req.amount), 'account': account.name,
            'accounts': [{'id': a.id, 'name': a.name, 'currency': a.currency} for a in visible],
            'can_plan': can_plan(s, user, req, account)}


def plan_json(s, user, req):
    """Как заявку перевели в валюту: исходные сумы, курс и счёт; подсказка формы покупки валюты."""
    plan = plan_for(s, req.id)
    if plan is None:
        return None
    source = s.get(Account, plan.from_account_id)
    from .requests_api import names_of
    from .treasury import can_see_accounts
    author = names_of(s, [plan.created_by]).get(plan.created_by, '')
    current = is_current(plan, req)
    # Курс и сумовой счёт видят финансовое руководство и бухгалтерия (как подробности конвертации 2.38);
    # автор видит, что заявку перевели в валюту, и свою сумму в сумах.
    detailed = can_see_accounts(user)
    return {'uzs_amount': money(plan.uzs_amount), 'rate': plan.rate if detailed else None,
            'from_account_id': plan.from_account_id if detailed else None,
            'from_account': (source.name if source else '') if detailed else '', 'currency_amount': money(plan.currency_amount),
            'by': author, 'at': str(local_date(plan.created_at)) if plan.created_at else None, 'current': current,
            'can_revert': (current and at_check(req) and may_plan(s, user, req) and not conversions_of(s, req.id)
                           and _revert_target_ok(source, req))}


def _revert_target_ok(source, req):
    return source is not None and is_uzs_bank(source) and not source.archived and req.due_date >= source.opening_date


def _require_checker(s, user, req):
    if 'request_check' not in perms_of(user):
        raise HTTPException(403, 'Перевести заявку в валюту может расчётный бухгалтер на проверке заявки.')
    if not can_edit_section(user, 'requests'):
        raise HTTPException(403, 'Для этого раздела доступен только просмотр.')
    if not at_check(req):
        raise HTTPException(409, 'Перевести заявку в валюту можно на этапе проверки расчётного бухгалтера, до финансового директора.')
    if user.id in (req.creator_id, req.last_editor_id) or user.id in round_participants(s, req):
        raise HTTPException(403, 'Кто правил заявку или её файлы либо уже прошёл один из этапов, её не проверяет: нужен другой бухгалтер.')
    if not act_as(user, 'accountant'):
        raise HTTPException(403, 'Перевести заявку в валюту может расчётный бухгалтер компании.')


def _route_in(s, req, currency, old_required):
    """Снимок политики статьи в новой валюте; если до перевода нужен был директор, он остаётся."""
    category = get(s, Category, req.category_id)
    req.route_policy, req.route_threshold = category_policy(category, currency)
    req.route_at = now()
    if old_required and not requires_director(req):
        req.route_policy, req.route_threshold = 'always', None


@router.post('/api/treasury/requests/{id}/currency-plan')
def create_plan(id: int, data: PlanIn, request: Request):
    """«Конвертировать» на проверке: сумовая заявка становится валютной по курсу бухгалтера."""
    with unit(True) as s:
        user, _ = session_user(s, request)
        req = _visible(s, user, id)
        check_request_version(req, data.version)
        source = get(s, Account, req.account_id)
        if not is_uzs_bank(source):
            raise HTTPException(409, 'В валюту переводят сумовую банковскую заявку.')
        if plan_for(s, req.id) is not None:
            raise HTTPException(409, 'Заявка уже переведена в валюту.')
        _require_checker(s, user, req)
        if _funded(s, req):
            raise HTTPException(409, 'Заявка на наличные через банк не переводится в валюту.')
        target = get(s, Account, data.to_account_id)
        if not is_fx(target) or target.company_id != source.company_id:
            raise HTTPException(422, 'Выберите валютный банковский счёт этой компании.')
        if target.archived:
            raise HTTPException(409, 'Счёт в архиве. Сначала восстановите его.')
        if req.due_date < target.opening_date:
            raise HTTPException(422, 'Плановая дата заявки раньше начала учёта валютного счёта.')
        rate = rate_value(data.rate)
        converted = currency_for(req.amount, rate)
        if converted <= 0:
            raise HTTPException(422, 'Сумма в валюте получается нулевой. Проверьте курс.')
        old_required = requires_director(req)
        plan = RequestFxPlan(company_id=source.company_id, request_id=req.id, from_account_id=source.id, uzs_amount=req.amount,
                             rate=rate_text(rate), to_account_id=target.id, currency_amount=converted,
                             old_route_policy=req.route_policy, old_route_threshold=req.route_threshold,
                             old_route_at=req.route_at, category_id=req.category_id, created_by=user.id)
        req.account_id, req.amount = target.id, converted
        _route_in(s, req, target.currency, old_required)
        plan.converted_route_at = req.route_at
        s.add(plan)
        s.flush()
        log(s, user, 'Заявка переведена в валюту', 'request', req.id, json.dumps({
            'from': {'account': source.name, 'amount': money(plan.uzs_amount), 'currency': 'UZS'},
            'to': {'account': target.name, 'amount': money(converted), 'currency': target.currency},
            'rate': plan.rate, 'director_required': requires_director(req), 'uzs_director': old_required,
            'version': req.version}, ensure_ascii=False))
        return treasury_view(s, user, req)


@router.post('/api/treasury/requests/{id}/currency-plan/cancel')
def cancel_plan(id: int, data: PlanCancelIn, request: Request):
    """«Вернуть в сумы» на той же проверке: счёт, сумма и маршрут заявки — как до перевода."""
    with unit(True) as s:
        user, _ = session_user(s, request)
        req = _visible(s, user, id)
        check_request_version(req, data.version)
        plan = plan_for(s, req.id)
        if plan is None:
            raise HTTPException(409, 'Заявка не переводилась в валюту.')
        _require_checker(s, user, req)
        if plan.to_account_id != req.account_id or plan.currency_amount != req.amount:
            raise HTTPException(409, 'Заявку изменили после перевода в валюту. Обновите карточку.')
        if conversions_of(s, req.id):
            raise HTTPException(409, 'Под заявку уже куплена валюта.')
        source = get(s, Account, plan.from_account_id)
        target = get(s, Account, req.account_id)
        if not is_uzs_bank(source) or source.company_id != target.company_id:
            raise HTTPException(409, 'Прежний сумовой счёт заявки больше не подходит. Верните заявку автору, чтобы выбрать счёт.')
        if source.archived:
            raise HTTPException(409, 'Сумовой счёт заявки в архиве. Верните заявку автору, чтобы выбрать счёт.')
        if req.due_date < source.opening_date:
            raise HTTPException(409, 'Плановая дата заявки раньше начала учёта сумового счёта. Верните заявку автору, чтобы выбрать счёт.')
        was_required = requires_director(req)
        untouched = req.category_id == plan.category_id and req.route_at == plan.converted_route_at
        req.account_id, req.amount = source.id, plan.uzs_amount
        if untouched:
            # Маршрут не пересчитывали после перевода: прежний снимок восстанавливается точно.
            req.route_policy, req.route_threshold, req.route_at = plan.old_route_policy, plan.old_route_threshold, plan.old_route_at
        else:
            # Маршрут пересчитывали (повторная отправка после возврата): снимок статьи в сумах, не слабее текущего.
            req.route_policy, req.route_threshold = category_policy(get(s, Category, req.category_id), 'UZS')
            req.route_at = now()
            if was_required and not requires_director(req):
                req.route_policy, req.route_threshold = 'always', None
        s.delete(plan)
        s.flush()
        log(s, user, 'Заявка возвращена в сумы', 'request', req.id, json.dumps({
            'from': {'account': target.name, 'amount': money(plan.currency_amount), 'currency': target.currency},
            'to': {'account': source.name, 'amount': money(plan.uzs_amount), 'currency': 'UZS'},
            'rate': plan.rate, 'version': req.version}, ensure_ascii=False))
        return treasury_view(s, user, req)


def forget_stale_plan(s, request):
    """Правка заявки (сумма или счёт) делает план неверным: он удаляется вместе с подсказкой покупки."""
    plan = plan_for(s, request.id)
    if plan is not None and (not is_current(plan, request) or plan.category_id != request.category_id):
        s.delete(plan)


def delete_request_plan(s, request_id):
    for row in s.scalars(select(RequestFxPlan).where(RequestFxPlan.request_id == request_id)):
        s.delete(row)
