"""Раздел «Склад»: товары, серии и сроки годности, приход, расход, пересчёт и отмена документа.

Цены и суммы здесь не показываются: их видит только раздел «Закупки».
"""
import datetime as dt
import json
from collections import defaultdict
from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field
from sqlalchemy import func, select
from .db import unit
from .requests_api import names_of
from .security import perms_of, session_user
from .services import get, log, today
from .stock_core import (MAX_LINES, MIN_REASON, PAGE, Change, Id, Input, Page, Search, Token, Unit, about, awaited, check_counted_later, check_issue,
                         check_version, document_date, expiry_text, folded, found, known_lots, load, lot_balances, lot_for, once,
                         open_order_of, order_lines, page_of, pick_products, post, product_balances, qty, quantity, received_by_line,
                         reversed_ids, series_and_expiry, series_key, sync_order, usable_until)
from .stock_models import PurchaseOrder, PurchaseOrderLine, StockDocument, StockLot, StockMovement, StockProduct
from .stock_storage import stock_ready

router = APIRouter(dependencies=[Depends(stock_ready)])
VIEW, EDIT = 'stock_view', 'stock_edit'
DAYS = (30, 90, 180)
# Отгрузка, производство, возврат поставщику, истёк срок, порча или бой, недостача, другая причина.
Cause = Literal['shipment', 'production', 'return', 'expired', 'damage', 'shortage', 'other']
Kind = Literal['receipt', 'issue', 'count', 'reversal']
Series = Field(default='', max_length=60)
# Срок годности как на упаковке: «05.2027» или «31.05.2027».
Expires = Field(default='', max_length=20)
Party = Field(default='', max_length=160)
Note = Field(default='', max_length=400)
Reason = Field(min_length=MIN_REASON, max_length=400)


class ProductIn(Input):
    sku: str = Field(default='', max_length=40)
    name: str = Field(min_length=2, max_length=200)
    manufacturer: str = Field(default='', max_length=160)
    unit: Unit
    minimum: str = Field(default='0', max_length=20)
    tracking: Literal['expiry', 'lot', 'none'] = 'expiry'
    note: str = Note


class ProductEdit(ProductIn):
    version: int = Field(ge=1)
    archived: bool = False


class ReceiptLine(Input):
    order_line_id: Optional[Id] = None
    product_id: Optional[Id] = None
    quantity: str = Field(max_length=20)
    series: str = Series
    expires: str = Expires


class ReceiptIn(Input):
    token: Token
    date: dt.date
    order_id: Optional[Id] = None
    order_version: Optional[int] = Field(default=None, ge=1)
    supplier: str = Party
    supplier_inn: str = Field(default='', max_length=20, pattern=r'^[0-9]*$')
    reference: str = Field(default='', max_length=60)
    reference_date: Optional[dt.date] = None
    note: str = Note
    # Новые серии этого прихода ждут проверки качества.
    quarantine: bool = False
    # Следующая часть поставки по накладной, которую уже начали принимать.
    repeat: bool = False
    lines: list[ReceiptLine] = Field(min_length=1, max_length=MAX_LINES)


class IssueLine(Input):
    lot_id: Id
    quantity: str = Field(max_length=20)


class IssueIn(Input):
    token: Token
    date: dt.date
    cause: Cause
    recipient: str = Party
    reference: str = Field(default='', max_length=60)
    note: str = Note
    lines: list[IssueLine] = Field(min_length=1, max_length=MAX_LINES)


class CountLine(Input):
    lot_id: Id
    expected: str = Field(max_length=20)
    actual: str = Field(max_length=20)


class CountIn(Input):
    token: Token
    note: str = Note
    lines: list[CountLine] = Field(min_length=1, max_length=MAX_LINES)


class ReverseIn(Input):
    token: Token
    reason: str = Reason


class LotEdit(Input):
    version: int = Field(ge=1)
    series: str = Series
    expires: str = Expires
    reason: str = Reason


class LotStatus(Input):
    version: int = Field(ge=1)
    status: Literal['released', 'quarantine', 'blocked']
    reason: str = Reason


# ---------------------------------------------------------------- товары

def product_json(p):
    return {'id': p.id, 'sku': p.sku, 'name': p.name, 'manufacturer': p.manufacturer, 'unit': p.unit, 'minimum': qty(p.minimum),
            'tracking': p.tracking, 'archived': p.archived, 'note': p.note, 'version': p.version}


def expiry_json(lot):
    """expires — как на упаковке, until — последний день отпуска."""
    return {'expires': expiry_text(lot) if lot.expires_on else '', 'until': str(usable_until(lot)) if lot.expires_on else None}


def lot_json(p, lot, n, day, limit):
    until = usable_until(lot)
    # missing: учёт товара сменили на сроки годности, а у прежней серии срок ещё не указан.
    age = ('missing' if p.tracking == 'expiry' else 'none') if until is None else 'expired' if until < day else 'soon' if until <= limit else 'ok'
    return {'id': lot.id, 'series': lot.series, **expiry_json(lot), 'days_left': (until - day).days if until else None, 'age': age,
            'status': lot.status, 'status_note': lot.status_note, 'quantity': qty(n), 'version': lot.version}


def with_stock(p, lots, day, limit, coming=0):
    """Товар с остатком. Просроченное, карантин и блокировка не считаются доступными и не скрывают нехватку."""
    lots = sorted(lots, key=lambda x: (usable_until(x[0]) or dt.date.max, x[0].id))
    rows, sums = [lot_json(p, lot, n, day, limit) for lot, n in lots], defaultdict(int)
    for row, (lot, n) in zip(rows, lots):
        sums['total'] += n
        sums['expired' if row['age'] == 'expired' else 'usable' if lot.status == 'released' and row['age'] != 'missing' else 'held'] += n
        sums['soon'] += n if row['age'] == 'soon' else 0
    return {**product_json(p), 'quantity': qty(sums['total']), **{key: qty(sums[key]) for key in ('usable', 'expired', 'soon', 'held')},
            'awaited': qty(coming), 'is_expired': sums['expired'] > 0, 'is_soon': sums['soon'] > 0, 'is_held': sums['held'] > 0,
            'is_low': p.minimum > 0 and sums['usable'] < p.minimum, 'nearest': rows[0]['until'] if rows else None, 'lots': rows}


def period(days):
    if days not in DAYS:
        raise HTTPException(422, 'Срок годности можно проверить на 30, 90 или 180 дней вперёд.')
    return today() + dt.timedelta(days=days)


SHOW = {'active': lambda x: not x['archived'], 'low': lambda x: not x['archived'] and x['is_low'],
        'soon': lambda x: x['is_soon'], 'expired': lambda x: x['is_expired'], 'held': lambda x: x['is_held'],
        'archived': lambda x: x['archived']}


@router.get('/api/stock/products')
def product_list(request: Request, q: str = Search, show: Literal['active', 'low', 'soon', 'expired', 'held', 'archived'] = 'active',
                 days: int = 90, page: int = Page):
    limit = period(days)
    with unit() as s:
        session_user(s, request, VIEW)
        day, balances, coming, lots, series = today(), lot_balances(s), awaited(s), defaultdict(list), defaultdict(list)
        for lot in s.scalars(select(StockLot)):
            # Отозванную серию ищут и после того, как её остаток закончился.
            series[lot.product_id].append(lot.series)
            if lot.id in balances:
                lots[lot.product_id].append((lot, balances[lot.id]))
        rows = [with_stock(p, lots[p.id], day, limit, coming[p.id]) for p in s.scalars(select(StockProduct))]
        counts = {key: sum(1 for x in rows if test(x)) for key, test in SHOW.items()}
        rows = [x for x in rows if SHOW[show](x) and found(q, x['sku'], x['name'], x['manufacturer'], series=series[x['id']])]
        # Просроченное и истекающее — по ближайшему сроку, остальное — по названию.
        rows.sort(key=lambda x: (x['nearest'] or '9999' if show in ('soon', 'expired') else '', folded(x['name']), x['id']))
        page, count = page_of(len(rows), page)
        return {'items': rows[(page - 1) * PAGE:page * PAGE], 'total': len(rows), 'page': page, 'pages': count,
                'counts': counts, 'days': days, 'today': str(day)}


@router.get('/api/stock/options')
def product_options(request: Request, q: str = Search):
    with unit() as s:
        session_user(s, request, VIEW)
        return pick_products(s, q)


def _same_name(s, data, exclude=None):
    same = next((p for p in s.scalars(select(StockProduct).where(StockProduct.archived.is_(False))) if p.id != exclude
                 and (folded(p.name), folded(p.manufacturer)) == (folded(data.name), folded(data.manufacturer))), None)
    if same is not None:
        raise HTTPException(409, f'Товар с таким названием и производителем уже есть, его код {same.sku}. Если это другой товар, добавьте в название форму выпуска или фасовку.')


def _sku(s, sku, exclude=None):
    """Код товара без учёта регистра. Пустой код присваивается по порядку."""
    used = {x: id for id, x in s.execute(select(StockProduct.id, StockProduct.sku))}
    sku = ' '.join(sku.split()).upper()
    if len(sku) > 40:
        raise HTTPException(422, 'Слишком длинный код товара.')
    if not sku:
        n = len(used) + 1
        while f'{n:05d}' in used:
            n += 1
        return f'{n:05d}'
    if used.get(sku, exclude) != exclude:
        raise HTTPException(409, f'Код {sku} уже есть у другого товара.')
    return sku


@router.post('/api/stock/products')
def create_product(data: ProductIn, request: Request):
    with unit(True) as s:
        u, _ = session_user(s, request, EDIT)
        _same_name(s, data)
        p = StockProduct(sku=_sku(s, data.sku), name=data.name, manufacturer=data.manufacturer, unit=data.unit,
                         minimum=quantity(data.minimum or '0', data.unit, True), tracking=data.tracking, archived=False, note=data.note, created_by=u.id)
        s.add(p)
        s.flush()
        log(s, u, 'Добавлен товар', 'stock_product', p.id, json.dumps({'sku': p.sku, 'name': p.name}, ensure_ascii=False))
        return product_json(p)


@router.put('/api/stock/products/{id}')
def edit_product(id: Id, data: ProductEdit, request: Request):
    with unit(True) as s:
        u, _ = session_user(s, request, EDIT)
        p = get(s, StockProduct, id)
        check_version(p, data.version)
        before = product_json(p)
        if data.unit != p.unit and (s.scalar(select(StockMovement.id).where(StockMovement.product_id == p.id).limit(1))
                                    or s.scalar(select(PurchaseOrderLine.id).where(PurchaseOrderLine.product_id == p.id).limit(1))):
            raise HTTPException(409, 'По товару уже есть документы: единицу измерения изменить нельзя. Заведите новый товар.')
        balance = product_balances(s, [p.id])[p.id]
        if data.tracking != p.tracking and balance:
            raise HTTPException(409, f'Вид учёта меняют только при нулевом остатке. Сейчас на складе {qty(balance)} {p.unit}.')
        if data.archived and not p.archived:
            if balance:
                raise HTTPException(409, f'Товар нельзя убрать в архив: на складе {qty(balance)} {p.unit}.')
            order = open_order_of(s, p.id)
            if order is not None:
                raise HTTPException(409, f'Товар нельзя убрать в архив: он есть в открытом заказе № {order.number}.')
        if not data.archived:
            _same_name(s, data, p.id)
        p.sku = _sku(s, data.sku or p.sku, p.id)
        p.minimum = quantity(data.minimum or '0', data.unit, True)
        for key in ('name', 'manufacturer', 'unit', 'note', 'tracking', 'archived'):
            setattr(p, key, getattr(data, key))
        s.flush()
        after = product_json(p)
        changed = [key for key in after if key != 'version' and after[key] != before[key]]
        if changed:
            action = 'Изменён товар' if 'archived' not in changed else 'Товар убран в архив' if p.archived else 'Товар возвращён из архива'
            log(s, u, action, 'stock_product', p.id, json.dumps({'sku': p.sku, 'before': {key: before[key] for key in changed},
                                                                 'after': {key: after[key] for key in changed}}, ensure_ascii=False))
        return after


@router.get('/api/stock/products/{id}')
def product_card(id: Id, request: Request, days: int = 90, lot_id: Optional[Id] = None, page: int = Page):
    """Карточка товара. lot_id оставляет в истории одну серию: откуда пришла и кому отпущена."""
    limit = period(days)
    with unit() as s:
        session_user(s, request, VIEW)
        p, day = get(s, StockProduct, id), today()
        balances = lot_balances(s, StockMovement.product_id == p.id)
        lots = list(s.scalars(select(StockLot).where(StockLot.product_id == p.id).order_by(StockLot.id.desc())))
        card = with_stock(p, [(lot, balances[lot.id]) for lot in lots if lot.id in balances], day, limit, awaited(s)[p.id])
        # Серии без остатка нужны пересчёту: товар прежней серии могли найти на полке. Заведённые при другом
        # виде учёта в документы уже не принимаются и видны только в истории.
        card['empty_lots'] = [lot_json(p, lot, 0, day, limit) for lot in lots if lot.id not in balances and bool(lot.series) == (p.tracking != 'none')]
        moves = [StockMovement.product_id == p.id] + ([StockMovement.lot_id == lot_id] if lot_id else [])
        total = s.scalar(select(func.count(StockMovement.id)).where(*moves)) or 0
        page, count = page_of(total, page)
        rows = s.execute(select(StockMovement, StockDocument, StockLot)
                         .join(StockDocument, StockDocument.id == StockMovement.document_id)
                         .join(StockLot, StockLot.id == StockMovement.lot_id).where(*moves)
                         .order_by(StockMovement.document_id.desc(), StockMovement.id).offset((page - 1) * PAGE).limit(PAGE)).all()
        heads = operation_heads(s, [d for _, d, _ in rows])
        card['history'] = {'items': [{**heads[d.id], 'movement_id': m.id, 'series': lot.series, 'quantity': qty(m.quantity),
                                      'counted': None if m.counted is None else qty(m.counted)} for m, d, lot in rows],
                           'total': total, 'page': page, 'pages': count}
        card['today'] = str(day)
        return card


def _series_of(s, id, version):
    lot = get(s, StockLot, id)
    check_version(lot, version)
    p = get(s, StockProduct, lot.product_id)
    if not lot.series or p.tracking == 'none':
        raise HTTPException(409, 'Этот товар учитывается без серий.')
    return lot, p


@router.post('/api/stock/lots/{id}/status')
def change_lot_status(id: Id, data: LotStatus, request: Request):
    """Карантин и отзыв серии: остаток не меняется, но отгрузить и передать в производство её нельзя."""
    with unit(True) as s:
        u, _ = session_user(s, request, EDIT)
        lot, p = _series_of(s, id, data.version)
        if lot.status == data.status:
            raise HTTPException(409, 'Состояние серии уже такое. Обновите страницу.')
        before, lot.status, lot.status_note = lot.status, data.status, data.reason
        s.flush()
        log(s, u, 'Изменено состояние серии товара', 'stock_product', p.id, json.dumps(
            {'sku': p.sku, 'series': lot.series, 'before': before, 'after': lot.status, 'reason': data.reason}, ensure_ascii=False))
        return {'id': lot.id, 'status': lot.status, 'version': lot.version}


@router.put('/api/stock/lots/{id}')
def edit_lot(id: Id, data: LotEdit, request: Request):
    """Исправляет опечатку в серии или сроке годности. Остаток и документы не меняются."""
    with unit(True) as s:
        u, _ = session_user(s, request, EDIT)
        lot, p = _series_of(s, id, data.version)
        series, expires_on, month = series_and_expiry(p, data.series, data.expires)
        if s.scalar(select(StockLot.id).where(StockLot.product_id == p.id, StockLot.series == series, StockLot.id != lot.id)):
            raise HTTPException(409, f'Серия {series} у товара «{p.name}» уже есть. Две серии нельзя объединить.')
        before = {'series': lot.series, 'expires': expiry_text(lot)}
        lot.series, lot.expires_on, lot.expiry_month = series, expires_on, month
        after = {'series': lot.series, 'expires': expiry_text(lot)}
        if before == after:
            raise HTTPException(422, 'Серия и срок годности не изменились.')
        s.flush()
        log(s, u, 'Исправлена серия товара', 'stock_product', p.id,
            json.dumps({'sku': p.sku, 'before': before, 'after': after, 'reason': data.reason}, ensure_ascii=False))
        return {'id': lot.id, **after, 'version': lot.version}


# ---------------------------------------------------------------- приход

def _receipt_product(line, wanted):
    """Номер товара строки: по заказу его определяет строка заказа, без заказа — выбор в форме."""
    if wanted is None:
        if line.product_id is None or line.order_line_id is not None:
            raise HTTPException(422, 'Выберите товар в каждой строке прихода.')
        return line.product_id
    row = wanted.get(line.order_line_id)
    if row is None or line.product_id not in (None, row.product_id):
        raise HTTPException(422, 'Строка прихода не относится к выбранному заказу.')
    return row.product_id


def _check_reference(s, data, supplier, inn):
    """Одну накладную не проводят дважды: следующую часть той же поставки отмечают явно.

    Номера накладных каждый год начинаются заново, поэтому разные даты — это разные накладные.
    """
    if not data.reference or data.repeat:
        return
    receipts = s.execute(select(StockDocument.number, StockDocument.party, StockDocument.party_inn, StockDocument.reference,
                                StockDocument.reference_date).where(StockDocument.kind == 'receipt', StockDocument.reference != '',
                                StockDocument.id.not_in(reversed_ids())).order_by(StockDocument.id.desc()))
    for number, old_supplier, old_inn, reference, old_date in receipts:
        same_supplier = old_inn == inn if inn and old_inn else folded(old_supplier) == folded(supplier)
        same_date = old_date == data.reference_date or not (old_date and data.reference_date)
        if same_supplier and same_date and folded(reference) == folded(data.reference):
            raise HTTPException(409, f'Накладная {data.reference} этого поставщика уже проведена приходом № {number}. '
                                     'Если это следующая часть той же поставки, отметьте это в форме.')


@router.post('/api/stock/receipts')
def create_receipt(data: ReceiptIn, request: Request):
    with unit(True) as s:
        u, _ = session_user(s, request, EDIT)
        once(s, data.token)
        day, order, wanted, left = document_date(data.date), None, None, {}
        if data.order_id is not None:
            order = get(s, PurchaseOrder, data.order_id)
            if order.status != 'confirmed':
                raise HTTPException(409, f'Заказ № {order.number} не ожидает поставки. Обновите список.')
            if data.order_version != order.version:
                raise HTTPException(409, f'Заказ № {order.number} изменился: возможно, товар уже принят. Нажмите «Обновить данные» (круглая стрелка вверху): введённое останется.')
            wanted = {line.id: line for line in order_lines(s, [order.id])[order.id]}
            received = received_by_line(s, [order.id])
            left = {id: max(line.quantity - received[id], 0) for id, line in wanted.items()}
            supplier, inn = order.supplier, order.supplier_inn
            if not data.reference or not data.reference_date:
                raise HTTPException(422, 'Укажите номер и дату накладной поставщика.')
        else:
            supplier, inn = data.supplier, data.supplier_inn
            if len(data.note) < MIN_REASON:
                raise HTTPException(422, 'Для прихода без заказа напишите основание не короче 10 символов, например «Начальные остатки».')
        if data.reference_date and data.reference_date > day:
            raise HTTPException(422, 'Дата накладной не может быть позже даты прихода.')
        if data.reference_date:
            document_date(data.reference_date)
        _check_reference(s, data, supplier, inn)
        product_ids = [_receipt_product(line, wanted) for line in data.lines]
        products, lots = load(s, StockProduct, product_ids), known_lots(s, set(product_ids))
        changes, seen, taken = [], set(), defaultdict(int)
        for line, product_id in zip(data.lines, product_ids):
            product = products[product_id]
            with about(product):
                n = quantity(line.quantity, product.unit)
            if order is not None:
                taken[line.order_line_id] += n
                if taken[line.order_line_id] > left[line.order_line_id]:
                    raise HTTPException(409, f'По заказу осталось принять {qty(left[line.order_line_id])} {product.unit} товара '
                                             f'«{product.name}», а в приходе указано больше. Лишнее проведите отдельным приходом без заказа.')
            lot = lot_for(s, lots, product, line.series, line.expires, 'quarantine' if data.quarantine else 'released')
            if order is not None and lot.expires_on and usable_until(lot) < day:
                raise HTTPException(422, f'Срок годности товара «{product.name}» уже истёк ({expiry_text(lot)}): принять его от поставщика нельзя.')
            if (product.id, lot.series, line.order_line_id) in seen:
                raise HTTPException(422, f'Товар «{product.name}» с одной и той же серией указан дважды: объедините строки.')
            seen.add((product.id, lot.series, line.order_line_id))
            changes.append(Change(product, lot, n, order_line_id=line.order_line_id))
        document = post(s, u, 'Проведён приход товара', kind='receipt', day=day, token=data.token, changes=changes,
                        order_id=order.id if order else None, party=supplier, party_inn=inn, reference=data.reference,
                        reference_date=data.reference_date, note=data.note)
        if order is not None:
            sync_order(s, order)
            s.flush()
        return {'id': document.id, 'number': document.number, 'order_status': order.status if order else None}


@router.get('/api/stock/orders')
def awaited_orders(request: Request):
    """Заказы, по которым ждут товар. Без цен: приёмку может вести сотрудник склада."""
    with unit() as s:
        session_user(s, request, VIEW)
        orders = list(s.scalars(select(PurchaseOrder).where(PurchaseOrder.status == 'confirmed')))
        orders.sort(key=lambda o: (o.expected_date or dt.date.max, o.id))
        ids = [o.id for o in orders]
        lines, received, day = order_lines(s, ids), received_by_line(s, ids), today()
        return {'items': [{'id': o.id, 'number': o.number, 'supplier': o.supplier, 'order_date': str(o.order_date),
                           'expected_date': str(o.expected_date) if o.expected_date else None,
                           'overdue': bool(o.expected_date and o.expected_date < day), 'positions': len(lines[o.id]),
                           'done': sum(1 for x in lines[o.id] if received[x.id] >= x.quantity)} for o in orders]}


@router.get('/api/stock/orders/{id}')
def awaited_order(id: Id, request: Request):
    with unit() as s:
        session_user(s, request, VIEW)
        order = get(s, PurchaseOrder, id)
        if order.status != 'confirmed':
            raise HTTPException(409, f'Заказ № {order.number} не ожидает поставки. Обновите список.')
        lines, received = order_lines(s, [order.id])[order.id], received_by_line(s, [order.id])
        products = load(s, StockProduct, {x.product_id for x in lines})
        return {'id': order.id, 'number': order.number, 'version': order.version, 'supplier': order.supplier,
                'supplier_inn': order.supplier_inn, 'note': order.note, 'today': str(today()), 'lines': [
                    {'id': x.id, 'product_id': p.id, 'sku': p.sku, 'name': p.name, 'manufacturer': p.manufacturer, 'unit': p.unit, 'tracking': p.tracking,
                     'ordered': qty(x.quantity), 'received': qty(received[x.id]), 'left': qty(max(x.quantity - received[x.id], 0)),
                     # Цены на складе не показывают, но бесплатный товар учитывают отдельно от купленного.
                     'position': x.position, 'free': not x.price}
                    for x, p in ((x, products[x.product_id]) for x in lines)]}


# ---------------------------------------------------------------- расход, пересчёт, отмена

def _with_lots(s, lines):
    """Строки документа с серией и товаром. Каждая серия указывается один раз."""
    ids = [line.lot_id for line in lines]
    if len(ids) != len(set(ids)):
        raise HTTPException(422, 'Одна и та же серия указана дважды: объедините строки.')
    lots = load(s, StockLot, ids)
    products = load(s, StockProduct, {lot.product_id for lot in lots.values()})
    return [(line, lots[line.lot_id], products[lots[line.lot_id].product_id]) for line in lines]


@router.post('/api/stock/issues')
def create_issue(data: IssueIn, request: Request):
    with unit(True) as s:
        u, _ = session_user(s, request, EDIT)
        once(s, data.token)
        day = document_date(data.date)
        if data.cause in ('shipment', 'return') and len(data.recipient) < 2:
            # Без получателя отозванную серию потом не вернуть.
            raise HTTPException(422, 'Укажите, кому отпущен товар.')
        if data.cause == 'other' and len(data.note) < MIN_REASON:
            raise HTTPException(422, 'Напишите причину расхода не короче 10 символов.')
        rows = []
        for line, lot, product in _with_lots(s, data.lines):
            with about(product):
                rows.append((lot, product, quantity(line.quantity, product.unit)))
        if data.cause in ('shipment', 'production'):
            check_issue(s, day, rows, data.note)
        for lot, product, _ in rows:
            if data.cause == 'expired' and not (lot.expires_on and usable_until(lot) < day):
                raise HTTPException(422, f'Срок годности товара «{product.name}» не истёк ({expiry_text(lot)}). Выберите другую причину расхода.')
        document = post(s, u, 'Проведён расход товара', kind='issue', day=day, token=data.token,
                        changes=[Change(product, lot, -n) for lot, product, n in rows], cause=data.cause, party=data.recipient,
                        reference=data.reference, note=data.note)
        return {'id': document.id, 'number': document.number}


@router.post('/api/stock/counts')
def create_count(data: CountIn, request: Request):
    """Пересчёт: фактический остаток записывается сегодняшним днём, разница — движением."""
    with unit(True) as s:
        u, _ = session_user(s, request, EDIT)
        once(s, data.token)
        rows = _with_lots(s, data.lines)
        balances = lot_balances(s, StockMovement.lot_id.in_([lot.id for _, lot, _ in rows]))
        changes = []
        for line, lot, product in rows:
            current = balances.get(lot.id, 0)
            if quantity(line.expected, product.unit, True) != current:
                raise HTTPException(409, f'Остаток товара «{product.name}» изменился, пока шёл пересчёт. Нажмите «Обновить данные» (круглая стрелка вверху): введённое останется. Затем проверьте количество.')
            with about(product):
                actual = quantity(line.actual, product.unit, True)
            changes.append(Change(product, lot, actual - current, counted=actual))
        if any(x.quantity for x in changes) and len(data.note) < MIN_REASON:
            raise HTTPException(422, 'Остаток не совпал с учётом: напишите причину расхождения не короче 10 символов.')
        document = post(s, u, 'Проведён пересчёт товара', kind='count', day=today(), token=data.token, changes=changes, note=data.note)
        return {'id': document.id, 'number': document.number, 'changed': sum(1 for x in changes if x.quantity)}


@router.post('/api/stock/operations/{id}/reverse')
def reverse_operation(id: Id, data: ReverseIn, request: Request):
    """Отмена не стирает документ, а проводит обратные движения сегодняшним днём."""
    with unit(True) as s:
        u, _ = session_user(s, request, EDIT)
        once(s, data.token)
        source = get(s, StockDocument, id)
        if source.kind == 'reversal':
            raise HTTPException(409, 'Документ отмены нельзя отменить. Проведите нужный документ заново.')
        old = s.scalar(select(StockDocument).where(StockDocument.reversal_of == source.id))
        if old is not None:
            raise HTTPException(409, f'Документ № {source.number} уже отменён документом № {old.number}.')
        moves = list(s.scalars(select(StockMovement).where(StockMovement.document_id == source.id).order_by(StockMovement.id)))
        products, lots = load(s, StockProduct, {m.product_id for m in moves}), load(s, StockLot, {m.lot_id for m in moves})
        # Строки заказа остаются в памяти до записи: иначе проверка компании читает каждую из базы отдельно.
        order = get(s, PurchaseOrder, source.order_id) if source.order_id else None
        _lines = order_lines(s, [order.id]) if order else None
        changes = [Change(products[m.product_id], lots[m.lot_id], -m.quantity, order_line_id=m.order_line_id) for m in moves]
        check_counted_later(s, source, changes)
        document = post(s, u, 'Отменён складской документ', kind='reversal', day=today(), token=data.token, changes=changes,
                        order_id=source.order_id, reversal_of=source.id, party=source.party, party_inn=source.party_inn,
                        reference=source.reference, reference_date=source.reference_date, note=data.reason)
        if order is not None:
            sync_order(s, order)
            s.flush()
        return {'id': document.id, 'number': document.number}


# ---------------------------------------------------------------- журнал документов

def operation_heads(s, documents):
    """Шапки документов с автором, номером заказа и связью «отменён документом»."""
    ids = {d.id for d in documents}
    if not ids:
        return {}
    names = names_of(s, {d.created_by for d in documents})
    orders = dict(s.execute(select(PurchaseOrder.id, PurchaseOrder.number)
                            .where(PurchaseOrder.id.in_({d.order_id for d in documents if d.order_id}))).all())
    undone = dict(s.execute(select(StockDocument.reversal_of, StockDocument.number).where(StockDocument.reversal_of.in_(ids))).all())
    origins = dict(s.execute(select(StockDocument.id, StockDocument.number)
                             .where(StockDocument.id.in_({d.reversal_of for d in documents if d.reversal_of}))).all())
    return {d.id: {'id': d.id, 'number': d.number, 'kind': d.kind, 'date': str(d.date), 'created_at': d.created_at.isoformat() + 'Z',
                   'author': names.get(d.created_by, ''), 'party': d.party, 'reference': d.reference,
                   'reference_date': str(d.reference_date) if d.reference_date else None, 'cause': d.cause,
                   'note': d.note, 'order_number': orders.get(d.order_id), 'reversed_by': undone.get(d.id),
                   'reversal_of': origins.get(d.reversal_of)} for d in documents}


@router.get('/api/stock/operations')
def operation_list(request: Request, kind: Optional[Kind] = None, q: str = Search, page: int = Page):
    with unit() as s:
        session_user(s, request, VIEW)
        query = select(StockDocument.id, StockDocument.number, StockDocument.party, StockDocument.reference, StockDocument.note)
        if kind:
            query = query.where(StockDocument.kind == kind)
        with_series = set(s.scalars(select(StockMovement.document_id).join(StockLot, StockLot.id == StockMovement.lot_id)
                                    .where(StockLot.series.contains(series_key(q), autoescape=True)))) if q.strip() else set()
        ids = [row.id for row in s.execute(query.order_by(StockDocument.id.desc()))
               if row.id in with_series or found(q, row.number, row.party, row.reference, row.note)]
        page, count = page_of(len(ids), page)
        documents = list(s.scalars(select(StockDocument).where(StockDocument.id.in_(ids[(page - 1) * PAGE:page * PAGE]))
                                   .order_by(StockDocument.id.desc())))
        heads = operation_heads(s, documents)
        positions = dict(s.execute(select(StockMovement.document_id, func.count(StockMovement.id))
                                   .where(StockMovement.document_id.in_(heads)).group_by(StockMovement.document_id)).all())
        return {'items': [{**heads[d.id], 'positions': positions.get(d.id, 0)} for d in documents], 'total': len(ids), 'page': page,
                'pages': count}


@router.get('/api/stock/operations/{id}')
def operation_card(id: Id, request: Request):
    with unit() as s:
        u, _ = session_user(s, request, VIEW)
        document = get(s, StockDocument, id)
        head = operation_heads(s, [document])[document.id]
        rows = s.execute(select(StockMovement, StockProduct, StockLot).join(StockProduct, StockProduct.id == StockMovement.product_id)
                         .join(StockLot, StockLot.id == StockMovement.lot_id).where(StockMovement.document_id == document.id)
                         .order_by(StockMovement.id)).all()
        return {**head, 'can_reverse': document.kind != 'reversal' and head['reversed_by'] is None and EDIT in perms_of(u),
                'lines': [{'id': m.id, 'product_id': p.id, 'sku': p.sku, 'name': p.name, 'unit': p.unit, 'series': lot.series,
                           'expires': expiry_json(lot)['expires'], 'quantity': qty(m.quantity),
                           'counted': None if m.counted is None else qty(m.counted)} for m, p, lot in rows]}
