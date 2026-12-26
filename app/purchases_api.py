"""Раздел «Закупки»: заказы поставщикам, их состояние, поставки и связанные заявки на оплату.

Раздел не двигает деньги. Заявку создают, согласуют и оплачивают только в разделе «Заявки», а заказ
показывает её текущее состояние. Заказ не меняет бюджет, резерв, прогноз, календарь и Cash Flow.
"""
import datetime as dt
import json
import re
from collections import defaultdict
from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field
from sqlalchemy import func, select
from .cash_funding import batch_request_ids
from .db import Account, Audit, CashFunding, Counterparty, Ledger, PaymentRequest, now, unit
from .requests_api import can_view_request, names_of
from .section_access import can_edit_section, can_view_section
from .security import perms_of, session_user
from .services import amount, get, log, money, today
from .stock_core import (MAX_LINES, MIN_REASON, PAGE, Id, Input, Page, Search, Token, about, check_version, day_text, document_date, folded, found,
                         line_total, load, next_number, order_lines, page_of, pick_products, qty, quantity, received_by_line)
from .stock_models import PurchaseOrder, PurchaseOrderLine, PurchasePayment, StockDocument, StockProduct
from .stock_storage import stock_ready
from .treasury import number as request_number
from .treasury_models import PaymentSplit, RequestFxPlan

router = APIRouter(dependencies=[Depends(stock_ready)])
VIEW, EDIT = 'purchase_view', 'purchase_edit'
MAX_TOTAL = 9_999_999_999_999_999
# Заявка ещё не оплачена, но деньги по ней уже запрошены.
WAITING = ('draft', 'pending', 'returned', 'approved')
PAYABLE = ('confirmed', 'received', 'closed')


class OrderLineIn(Input):
    product_id: Id
    quantity: str = Field(max_length=20)
    price: str = Field(max_length=30)


class OrderIn(Input):
    supplier: str = Field(min_length=2, max_length=160)
    supplier_inn: str = Field(default='', max_length=20, pattern=r'^[0-9]*$')
    currency: Literal['UZS', 'USD', 'EUR']
    order_date: dt.date
    expected_date: Optional[dt.date] = None
    note: str = Field(default='', max_length=1000)
    lines: list[OrderLineIn] = Field(min_length=1, max_length=MAX_LINES)


class OrderCreate(OrderIn):
    token: Token


class OrderEdit(OrderIn):
    version: int = Field(ge=1)


class OrderAction(Input):
    # Подтвердить, вернуть в черновик, отменить, закрыть с недопоставкой, снова ждать товар.
    action: Literal['confirm', 'draft', 'cancel', 'close', 'resume']
    version: int = Field(ge=1)
    reason: str = Field(default='', max_length=400)


class PaymentLink(Input):
    # Номер заявки: «CF-00012» или «12».
    request: str = Field(min_length=1, max_length=20)


class PaymentUnlink(Input):
    reason: str = Field(default='', max_length=400)


# ---------------------------------------------------------------- доступ

def entered(s, request, right=VIEW):
    """Адрес закупок относится сразу к двум разделам, поэтому режим самих закупок проверяется здесь."""
    u, _ = session_user(s, request, right)
    if not can_view_section(u, 'purchases'):
        raise HTTPException(403, 'Раздел скрыт администратором.')
    if right == EDIT and not can_edit_section(u, 'purchases'):
        raise HTTPException(403, 'Для этого раздела доступен только просмотр.')
    return u


def sees_request(s, u, r):
    return can_view_section(u, 'requests') and can_view_request(s, u, r)


def may_unlink(s, u, r):
    """Убирает заявку из заказа тот, кто её видит; удалённую не видит никто, её убирает читающий весь реестр."""
    if r.status == 'deleted':
        return can_view_section(u, 'requests') and 'view' in perms_of(u)
    return sees_request(s, u, r)


# ---------------------------------------------------------------- суммы и оплата

def payable(order, lines, received):
    """К оплате по заказу. Закрытый с недопоставкой заказ оплачивают по принятому товару, отменённый не оплачивают."""
    if order.status == 'cancelled':
        return 0
    if order.status == 'closed':
        return sum(line_total(min(received[x.id], x.quantity), x.price) for x in lines)
    return order.total


def converted_sums(s, ids):
    """{id заявки: (сумма в сумах, сумма после перевода, валюта)} для заявок, которые бухгалтер перевёл в валюту.

    Правка статьи удаляет план перевода, хотя заявка остаётся валютной на ту же сумму. Тогда суммы
    берутся из журнала, как в treasury_plan._converted_needing_director."""
    if not ids:
        return {}
    result = {}
    for id, action, detail in s.execute(
            select(Audit.entity_id, Audit.action, Audit.detail)
            .where(Audit.entity == 'request', Audit.entity_id.in_([str(id) for id in ids]),
                   Audit.action.in_(('Заявка переведена в валюту', 'Заявка возвращена в сумы'))).order_by(Audit.id)):
        result.pop(int(id), None)
        if action == 'Заявка переведена в валюту':
            try:
                detail = json.loads(detail)
                result[int(id)] = amount(detail['from']['amount']), amount(detail['to']['amount']), detail['to']['currency']
            except (ValueError, KeyError, TypeError, HTTPException):
                continue
    for plan, currency in s.execute(select(RequestFxPlan, Account.currency).join(Account, Account.id == RequestFxPlan.to_account_id)
                                    .where(RequestFxPlan.request_id.in_(ids))):
        result[plan.request_id] = plan.uzs_amount, plan.currency_amount, currency
    return result


def payments_of(s, orders, lines, received):
    """{order_id: состояние оплаты} по текущим данным связанных заявок.

    Частичная оплата банка уменьшает заявку и выносит оплаченное в отдельные части, поэтому сумма
    заявки складывается из неё самой и её оплаченных частей. Заявка в сумах, которую бухгалтер перевёл
    в валюту, оплачивает заказ в сумах на прежнюю сумму. Другие валюты с суммой заказа не складываются.
    """
    links = defaultdict(list)
    for link in s.scalars(select(PurchasePayment).where(PurchasePayment.order_id.in_([o.id for o in orders])).order_by(PurchasePayment.id)):
        links[link.order_id].append(link.request_id)
    ids = {id for items in links.values() for id in items}
    requests, parts, kept, topups = {}, {}, set(), set()
    if ids:
        # Часть оплаты другой заявки может получить номер закрытой: такая часть к заказу не относится.
        requests = {r.id: (r, currency) for r, currency in s.execute(
            select(PaymentRequest, Account.currency).join(Account, Account.id == PaymentRequest.account_id)
            .where(PaymentRequest.id.in_(ids), PaymentRequest.id.not_in(select(PaymentSplit.child_request_id))))}
        parts = {id: int(n) for id, n in s.execute(
            select(PaymentSplit.parent_request_id, func.sum(PaymentSplit.amount))
            .join(PaymentRequest, PaymentRequest.id == PaymentSplit.child_request_id)
            .where(PaymentSplit.parent_request_id.in_(ids), PaymentRequest.status == 'paid').group_by(PaymentSplit.parent_request_id))}
        # Удаление заявки не отменяет платёж: проведённая операция остаётся в журнале.
        reversed_ids = select(Ledger.reversal_of).where(Ledger.reversal_of.is_not(None))
        kept = set(s.scalars(select(Ledger.request_id).where(Ledger.request_id.in_(ids), Ledger.id.not_in(reversed_ids))))
        # Связанную заявку автор мог потом сделать пополнением кассы: поставщику по ней не платят.
        topups = set(s.scalars(batch_request_ids().where(CashFunding.request_id.in_(ids))))
    converted = converted_sums(s, [id for id, (_, currency) in requests.items() if currency != 'UZS'])
    result = {}
    for order in orders:
        due, asked, paid, foreign, rows = payable(order, lines[order.id], received), 0, 0, defaultdict(int), []
        for id in links[order.id]:
            if id not in requests:
                continue
            (r, currency), topup = requests[id], id in topups
            part = parts.get(id, 0)
            settled = not topup and (r.status == 'paid' or r.status == 'deleted' and id in kept)
            waiting = not topup and r.status in WAITING
            full, done = part + (r.amount if settled or waiting else 0), part + (r.amount if settled else 0)
            sums, was, into = converted.get(id, (0, 0, ''))
            if currency == order.currency:
                asked, paid = asked + full, paid + done
            elif full and order.currency == 'UZS' and into == currency and was == part + r.amount:
                asked, paid = asked + sums * full // was, paid + sums * done // was
            elif full:
                foreign[currency] += full
            # Частично оплаченную заявку уже не закрыть без оплаты: для заказа это предоплата, а не ожидающая заявка.
            rows.append({'request': r, 'currency': currency, 'amount': full, 'paid': done, 'live': bool(full), 'waiting': waiting and not part, 'topup': topup})
        state = 'paid' if paid and paid >= due else 'part' if paid else 'asked' if asked or foreign else 'none'
        result[order.id] = {'state': state, 'payable': due, 'asked': asked, 'paid': paid, 'left': max(due - asked, 0),
                            'over': max(asked - due, 0), 'foreign': foreign, 'rows': rows, 'removed': len(links[order.id]) - len(rows)}
    return result


def payment_json(pay):
    return {'state': pay['state'], **{key: money(pay[key]) for key in ('payable', 'asked', 'paid', 'left', 'over')},
            'foreign': [{'currency': currency, 'amount': money(n)} for currency, n in sorted(pay['foreign'].items())]}


# ---------------------------------------------------------------- списки и карточка

def order_json(order):
    return {'id': order.id, 'number': order.number, 'version': order.version, 'supplier': order.supplier,
            'supplier_inn': order.supplier_inn, 'currency': order.currency, 'total': money(order.total),
            'order_date': str(order.order_date), 'expected_date': str(order.expected_date) if order.expected_date else None,
            'overdue': bool(order.status == 'confirmed' and order.expected_date and order.expected_date < today()), 'status': order.status}


SHOW = {'open': ('draft', 'confirmed'), 'done': ('received', 'closed'), 'cancelled': ('cancelled',),
        'all': ('draft', 'confirmed', 'received', 'closed', 'cancelled')}


@router.get('/api/purchases/orders')
def order_list(request: Request, show: Literal['open', 'done', 'cancelled', 'all'] = 'open', q: str = Search, page: int = Page):
    with unit() as s:
        entered(s, request)
        rows = s.execute(select(PurchaseOrder.id, PurchaseOrder.number, PurchaseOrder.supplier, PurchaseOrder.supplier_inn,
                                PurchaseOrder.status).order_by(PurchaseOrder.id.desc())).all()
        counts = {key: sum(1 for row in rows if row.status in statuses) for key, statuses in SHOW.items()}
        ids = [row.id for row in rows if row.status in SHOW[show] and found(q, row.number, row.supplier, row.supplier_inn)]
        page, count = page_of(len(ids), page)
        orders = list(s.scalars(select(PurchaseOrder).where(PurchaseOrder.id.in_(ids[(page - 1) * PAGE:page * PAGE]))
                                .order_by(PurchaseOrder.id.desc())))
        shown = [o.id for o in orders]
        lines, received = order_lines(s, shown), received_by_line(s, shown)
        payments = payments_of(s, orders, lines, received)
        return {'items': [{**order_json(o), 'positions': len(lines[o.id]),
                           'done': sum(1 for x in lines[o.id] if received[x.id] >= x.quantity),
                           'arrived': any(received[x.id] for x in lines[o.id]), 'payment': payment_json(payments[o.id])} for o in orders],
                'counts': counts, 'total': len(ids), 'page': page, 'pages': count}


def _actions(order, has_receipts, arrived, live, waiting):
    """Действия, которые сервер примет от сотрудника с правом изменения."""
    if order.status == 'draft':
        return ([] if live else ['edit']) + ['confirm'] + ([] if waiting else ['cancel'])
    if order.status == 'confirmed':
        if arrived:
            return ['close']
        return ([] if has_receipts or live else ['draft']) + ([] if waiting else ['cancel'])
    return {'closed': ['resume'], 'cancelled': [] if has_receipts or live else ['draft']}.get(order.status, [])


@router.get('/api/purchases/orders/{id}')
def order_card(id: Id, request: Request):
    with unit() as s:
        u = entered(s, request)
        return _card(s, u, get(s, PurchaseOrder, id))


def _card(s, u, order):
    lines, received = order_lines(s, [order.id]), received_by_line(s, [order.id])
    pay = payments_of(s, [order], lines, received)[order.id]
    rows = lines[order.id]
    products = load(s, StockProduct, {x.product_id for x in rows})
    documents = list(s.scalars(select(StockDocument).where(StockDocument.order_id == order.id).order_by(StockDocument.id)))
    undone = {d.reversal_of: d.number for d in documents if d.reversal_of}
    arrived, live = any(received[x.id] for x in rows), any(x['live'] for x in pay['rows'])
    waiting = next((request_number(x['request'].id) for x in pay['rows'] if x['waiting']), None)
    edit = EDIT in perms_of(u)
    # Заявку создают на незапрошенный остаток; если часть запрошена в другой валюте, он неизвестен.
    can_request = (edit and 'request' in perms_of(u) and can_edit_section(u, 'requests') and order.status in PAYABLE
                   and pay['left'] > 0 and not pay['foreign'])
    return {**order_json(order), 'note': order.note, 'reasons': json.loads(order.reasons),
            'author': names_of(s, {order.created_by}).get(order.created_by, ''),
            'lines': [{'id': x.id, 'product_id': x.product_id, 'sku': products[x.product_id].sku, 'name': products[x.product_id].name,
                       'manufacturer': products[x.product_id].manufacturer, 'unit': products[x.product_id].unit, 'quantity': qty(x.quantity), 'price': money(x.price),
                       'amount': money(line_total(x.quantity, x.price)), 'received': qty(received[x.id]),
                       'left': qty(max(x.quantity - received[x.id], 0))} for x in rows],
            'receipts': [{'id': d.id, 'number': d.number, 'date': str(d.date), 'reference': d.reference,
                          'reference_date': str(d.reference_date) if d.reference_date else None, 'reversed_by': undone.get(d.id)}
                         for d in documents if d.kind == 'receipt'],
            'payment': {**payment_json(pay), 'removed': pay['removed'], 'items': [
                request_json(x, order, sees_request(s, u, x['request']), edit and may_unlink(s, u, x['request'])) for x in pay['rows']]},
            'payment_draft': payment_draft(order, pay) if can_request else None,
            'can_link': edit and order.status in PAYABLE,
            'actions': _actions(order, bool(documents), arrived, live, waiting) if edit else [],
            # Почему заказ пока нельзя изменить или отменить.
            'waiting_request': waiting if edit and order.status in ('draft', 'confirmed') and not arrived else None}


def request_json(row, order, visible, removable):
    """Заявка в карточке заказа. Кому открыт только заказ, видит номер, состояние и сумму оплаты."""
    r = row['request']
    return {'id': r.id, 'number': request_number(r.id), 'status': r.status, 'currency': row['currency'], 'amount': money(row['amount']),
            'paid': money(row['paid']), 'topup': row['topup'], 'can_open': visible, 'can_remove': removable, 'date': str(r.due_date) if visible else None,
            # Получатель показывается, только если в заявке он не совпадает с поставщиком заказа.
            'other_party': r.counterparty if visible and not same_party(r, order) else ''}


def same_party(r, order):
    if r.counterparty_inn and order.supplier_inn:
        return r.counterparty_inn == order.supplier_inn
    return folded(r.counterparty) == folded(order.supplier)


def payment_draft(order, pay):
    """Поля новой заявки: остальное сотрудник заполняет в её форме."""
    return {'currency': order.currency, 'amount': money(pay['left']), 'counterparty': order.supplier, 'counterparty_inn': order.supplier_inn,
            'purpose': f'Оплата по заказу поставщику № {order.number} от {day_text(order.order_date)}'}


# ---------------------------------------------------------------- черновик и состояния

def _not_archived(product):
    if product.archived:
        raise HTTPException(409, f'Товар «{product.name}» в архиве. Сначала верните его из архива.')


def _lines(s, data):
    """Проверенные строки заказа, его сумма и товары. Один товар дважды — только с разной ценой."""
    products = load(s, StockProduct, {x.product_id for x in data.lines})
    rows, seen, total = [], set(), 0
    for line in data.lines:
        product = products[line.product_id]
        _not_archived(product)
        with about(product):
            n = quantity(line.quantity, product.unit)
            price = amount(re.sub(r'[\s\u00a0\u202f]', '', line.price).replace(',', '.'), True)
        if (product.id, price) in seen:
            raise HTTPException(422, f'Товар «{product.name}» с одной и той же ценой указан дважды: объедините строки.')
        seen.add((product.id, price))
        total += line_total(n, price)
        rows.append({'product_id': product.id, 'quantity': n, 'price': price})
    if not total:
        raise HTTPException(422, 'Сумма заказа должна быть больше нуля.')
    if total > MAX_TOTAL:
        raise HTTPException(422, 'Слишком большая сумма заказа. Проверьте количество и цену.')
    return rows, total, products


def _fill(s, order, data):
    document_date(data.order_date)
    if data.expected_date and not data.order_date <= data.expected_date <= today() + dt.timedelta(days=1100):
        raise HTTPException(422, 'Дата поставки должна быть не раньше даты заказа и не позже чем через три года.')
    # Товары остаются в памяти до записи строк: иначе проверка компании читает каждый из базы отдельно.
    rows, order.total, _products = _lines(s, data)
    for key in ('supplier', 'supplier_inn', 'currency', 'order_date', 'expected_date', 'note'):
        setattr(order, key, getattr(data, key))
    order.updated_at = now()
    s.add(order)
    s.flush()
    s.add_all([PurchaseOrderLine(order_id=order.id, position=position, **row) for position, row in enumerate(rows, 1)])
    s.flush()


def _log(s, u, action, order, **more):
    """Журнал действий читают и те, кому закупки не открыты: в нём нет поставщика, цен и номера заявки."""
    log(s, u, action, 'purchase_order', order.id, json.dumps({'number': order.number, 'status': order.status, **more}, ensure_ascii=False))


@router.post('/api/purchases/orders')
def create_order(data: OrderCreate, request: Request):
    with unit(True) as s:
        u = entered(s, request, EDIT)
        same = s.scalar(select(PurchaseOrder).where(PurchaseOrder.token == data.token))
        if same is not None:
            raise HTTPException(409, f'Этот заказ уже сохранён под № {same.number}. Обновите список.')
        order = PurchaseOrder(number=next_number(s, PurchaseOrder), status='draft', token=data.token, created_by=u.id)
        _fill(s, order, data)
        _log(s, u, 'Создан заказ поставщику', order)
        return _card(s, u, order)


@router.put('/api/purchases/orders/{id}')
def edit_order(id: Id, data: OrderEdit, request: Request):
    with unit(True) as s:
        u = entered(s, request, EDIT)
        order = get(s, PurchaseOrder, id)
        check_version(order, data.version)
        if order.status != 'draft':
            raise HTTPException(409, 'Изменить можно только черновик. Подтверждённый заказ сначала верните в черновик.')
        lines = order_lines(s, [order.id])
        # Связанная заявка могла снова стать обычной, пока заказ был черновиком: её сумма относится к прежнему составу.
        _no_requests(s, order, lines, received_by_line(s, [order.id]), 'live')
        old = lines[order.id]
        _products = load(s, StockProduct, {line.product_id for line in old})
        for line in old:
            s.delete(line)
        s.flush()
        _fill(s, order, data)
        _log(s, u, 'Изменён заказ поставщику', order)
        return _card(s, u, order)


def _no_requests(s, order, lines, received, kind):
    found_ids = [x['request'].id for x in payments_of(s, [order], lines, received)[order.id]['rows'] if x[kind]]
    if found_ids:
        raise HTTPException(409, f'По заказу есть заявка на оплату {request_number(found_ids[0])}. Сначала закройте её без оплаты или уберите из заказа.')


ACTIONS = {'confirm': ('confirmed', 'Подтверждён заказ поставщику'), 'draft': ('draft', 'Заказ поставщику возвращён в черновик'),
           'cancel': ('cancelled', 'Отменён заказ поставщику'), 'close': ('closed', 'Заказ поставщику закрыт с недопоставкой'),
           'resume': ('confirmed', 'Заказ поставщику снова ожидает товар')}
FROM = {'confirm': ('draft',), 'draft': ('confirmed', 'cancelled'), 'cancel': ('draft', 'confirmed'), 'close': ('confirmed',),
        'resume': ('closed',)}


@router.post('/api/purchases/orders/{id}/status')
def change_status(id: Id, data: OrderAction, request: Request):
    with unit(True) as s:
        u = entered(s, request, EDIT)
        order = get(s, PurchaseOrder, id)
        check_version(order, data.version)
        if order.status not in FROM[data.action]:
            raise HTTPException(409, 'Состояние заказа уже другое. Обновите страницу.')
        lines, received = order_lines(s, [order.id]), received_by_line(s, [order.id])
        arrived = any(received[x.id] for x in lines[order.id])
        if data.action in ('draft', 'cancel'):
            if arrived:
                raise HTTPException(409, 'По заказу уже принят товар. Закройте заказ с недопоставкой или сначала отмените приход.')
            if data.action == 'draft' and s.scalar(select(StockDocument.id).where(StockDocument.order_id == order.id).limit(1)):
                raise HTTPException(409, 'По заказу уже был приход, поэтому изменить его нельзя. Отмените заказ и создайте новый.')
            # Оплаченная вперёд заявка не мешает отменить заказ: связь остаётся, и видно, сколько вернуть.
            _no_requests(s, order, lines, received, 'live' if data.action == 'draft' else 'waiting')
        if data.action in ('confirm', 'resume'):
            # Товар могли убрать в архив, пока заказ был отменён или закрыт: склад такой приход не примет.
            for product in load(s, StockProduct, {x.product_id for x in lines[order.id]}).values():
                _not_archived(product)
        if data.action == 'close' and not arrived:
            raise HTTPException(409, 'По заказу ещё ничего не принято. Такой заказ отменяют.')
        needs_reason = data.action in ('close', 'resume') or data.action == 'cancel' and order.status == 'confirmed'
        if needs_reason and len(data.reason) < MIN_REASON:
            raise HTTPException(422, 'Напишите причину не короче 10 символов.')
        order.status, title = ACTIONS[data.action]
        if data.reason:
            order.reasons = json.dumps([*json.loads(order.reasons), {'action': data.action, 'date': str(today()), 'reason': data.reason}], ensure_ascii=False)
        order.updated_at = now()
        s.flush()
        _log(s, u, title, order)
        return _card(s, u, order)


# ---------------------------------------------------------------- связь с заявкой на оплату

BATCH = 'Это пополнение кассы для нескольких заявок. Укажите заявку, по которой платят поставщику.'


def order_to_pay(s, u, id, data):
    """Заказ для новой заявки data. Сумма заявки не больше остатка, который по заказу ещё не запрошен."""
    if EDIT not in perms_of(u) or not can_edit_section(u, 'purchases', 'requests'):
        raise HTTPException(403, 'Для этого раздела доступен только просмотр.')
    order = get(s, PurchaseOrder, id)
    if order.status not in PAYABLE:
        raise HTTPException(409, 'Заявку на оплату создают по подтверждённому заказу.')
    if data.currency != order.currency:
        raise HTTPException(422, f'Заказ в валюте {order.currency}: выберите счёт в этой валюте.')
    if data.cash_funding and data.cash_funding.mode == 'batch':
        raise HTTPException(422, BATCH)
    pay = payments_of(s, [order], order_lines(s, [order.id]), received_by_line(s, [order.id]))[order.id]
    if pay['foreign']:
        raise HTTPException(409, 'Часть оплаты по заказу запрошена в другой валюте. Создайте заявку в разделе «Заявки» и свяжите её с заказом по номеру.')
    if amount(data.amount) > pay['left']:
        raise HTTPException(409, f'По заказу осталось запросить {money(pay["left"])} {order.currency}. Уменьшите сумму или проверьте прежние заявки заказа.')
    return order


def attach_request(s, u, order, request_id):
    s.add(PurchasePayment(order_id=order.id, request_id=request_id, created_by=u.id))
    s.flush()
    _log(s, u, 'К заказу поставщику добавлена заявка на оплату', order)


@router.post('/api/purchases/orders/{id}/payments')
def link_payment(id: Id, data: PaymentLink, request: Request):
    """Записывает только связь: сумма, состояние и оплата заявки остаются в разделе «Заявки»."""
    match = re.fullmatch(r'(?:CF-)?([0-9]{1,9})', data.request.upper())
    if not match:
        raise HTTPException(422, 'Укажите номер заявки, например CF-00012.')
    with unit(True) as s:
        u = entered(s, request, EDIT)
        order = get(s, PurchaseOrder, id)
        if order.status not in PAYABLE:
            raise HTTPException(409, 'Заявку на оплату связывают с подтверждённым заказом.')
        r = s.scalar(select(PaymentRequest).where(PaymentRequest.id == int(match[1])))
        if r is None or not sees_request(s, u, r):
            raise HTTPException(404, 'Заявка с таким номером не найдена в этой компании.')
        old = s.scalar(select(PurchasePayment).where(PurchasePayment.request_id == r.id))
        if old is not None and old.order_id == order.id:
            return _card(s, u, order)
        if old is not None:
            raise HTTPException(409, f'Заявка {request_number(r.id)} уже относится к заказу № {get(s, PurchaseOrder, old.order_id).number}.')
        if r.status not in (*WAITING, 'paid'):
            raise HTTPException(409, f'Заявка {request_number(r.id)} отклонена или закрыта. Создайте новую.')
        if r.id in set(s.scalars(batch_request_ids().where(CashFunding.request_id == r.id))):
            raise HTTPException(409, BATCH)
        parent = s.scalar(select(PaymentSplit.parent_request_id).where(PaymentSplit.child_request_id == r.id))
        if parent is not None:
            raise HTTPException(409, f'Это оплаченная часть заявки {request_number(parent)}. Укажите её номер.')
        attach_request(s, u, order, r.id)
        return _card(s, u, order)


@router.delete('/api/purchases/orders/{id}/payments/{request_id}')
def unlink_payment(id: Id, request_id: Id, data: PaymentUnlink, request: Request):
    """Без оплаченной заявки сумму заказа можно запросить ещё раз, поэтому для неё нужна причина."""
    with unit(True) as s:
        u = entered(s, request, EDIT)
        order = get(s, PurchaseOrder, id)
        link = s.scalar(select(PurchasePayment).where(PurchasePayment.order_id == order.id, PurchasePayment.request_id == request_id))
        if link is None:
            raise HTTPException(404, 'Этой заявки в заказе уже нет. Обновите страницу.')
        r = s.scalar(select(PaymentRequest).where(PaymentRequest.id == request_id))
        if r is not None and not may_unlink(s, u, r):
            raise HTTPException(403, 'Эта заявка вам не видна. Убрать её из заказа может сотрудник, которому открыт реестр заявок.')
        pay = payments_of(s, [order], order_lines(s, [order.id]), received_by_line(s, [order.id]))[order.id]
        if any(x['paid'] for x in pay['rows'] if x['request'].id == request_id) and len(data.reason) < MIN_REASON:
            raise HTTPException(422, 'По заявке уже прошла оплата. Напишите не короче 10 символов, почему она не относится к заказу.')
        s.delete(link)
        s.flush()
        _log(s, u, 'Из заказа поставщику убрана заявка на оплату', order, **({'reason': data.reason} if data.reason else {}))
        return _card(s, u, order)


# ---------------------------------------------------------------- подсказки в форме заказа

@router.get('/api/purchases/products')
def order_products(request: Request, q: str = Search):
    with unit() as s:
        entered(s, request, EDIT)
        return pick_products(s, q)


@router.get('/api/purchases/suppliers')
def suppliers(request: Request, q: str = Search):
    """Поставщики прежних заказов, а кому открыт справочник или создание заявок — и контрагенты компании."""
    with unit() as s:
        u = entered(s, request, EDIT)
        items, queries = {}, [select(PurchaseOrder.supplier, PurchaseOrder.supplier_inn).order_by(PurchaseOrder.id.desc())]
        if can_view_section(u, 'counterparties') or can_edit_section(u, 'requests') and 'request' in perms_of(u):
            queries.append(select(Counterparty.name, Counterparty.inn).order_by(Counterparty.name, Counterparty.id))
        for query in queries:
            for name, inn in s.execute(query):
                if found(q, name, inn):
                    items.setdefault((folded(name), inn), {'name': name, 'inn': inn})
        return {'items': list(items.values())[:20]}
