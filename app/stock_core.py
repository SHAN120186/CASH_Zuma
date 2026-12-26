"""Правила склада: количество, остатки по сериям и проведение документов.

Проведение вызывается только внутри unit(True): записи выполняются по одной, поэтому остаток не
меняется между проверкой и сохранением. Все остатки считаются по журналу движений.
"""
import json
import re
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Optional
from fastapi import HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from .db import now
from .services import log, today
from .stock_models import PurchaseOrder, PurchaseOrderLine, StockDocument, StockLot, StockMovement, StockProduct

UNITS = ('уп', 'шт', 'тыс. шт', 'фл', 'амп', 'кор', 'кг', 'г', 'т', 'л', 'мл', 'м', 'м²')
Unit = Literal[UNITS]
WHOLE_UNITS = frozenset({'уп', 'шт', 'фл', 'амп', 'кор'})
MAX_QUANTITY = 999_999_999_999
MAX_LINES = 200
MIN_REASON = 10
MAX_SERIES = 60
PAGE = 50
EARLIEST = date(2000, 1, 1)
Token = Annotated[str, Field(pattern=r'^[A-Za-z0-9-]{16,64}$')]
LATIN = str.maketrans('АВЕЁКМНОРСТУХ', 'ABEEKMHOPCTYX')
# «05.2027», «31.05.2027», «05/27» или цифры подряд: 052027, 31052027.
EXPIRY = re.compile(r'(?:([0-9]{1,2})[\s.,/-]+)?([0-9]{1,2})[\s.,/-]+([0-9]{4}|[0-9]{2})|([0-9]{2})?([0-9]{2})([0-9]{4})')
# Нулевой символ из сканера PostgreSQL не хранит: отказ понятнее ошибки базы.
Search = Query(default='', max_length=120, pattern=r'^[^\x00]*$')
Page = Query(default=1, ge=1, le=100_000)
# Номер больше integer вернул бы ошибку базы вместо «Запись не найдена».
Id = Annotated[int, Field(gt=0, le=2_147_483_647)]


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    @model_validator(mode='before')
    @classmethod
    def _no_nul(cls, data):
        if isinstance(data, dict) and any(isinstance(x, str) and '\x00' in x for x in data.values()):
            raise ValueError('Text contains a NUL character')
        return data


@dataclass
class Change:
    """Изменение остатка одной серии внутри документа."""
    product: StockProduct
    lot: StockLot
    quantity: int
    order_line_id: Optional[int] = None
    counted: Optional[int] = None


# ---------------------------------------------------------------- количество, текст, списки

def quantity(value, unit, zero=False):
    """Целые тысячные доли. Упаковки, штуки, флаконы, ампулы и коробки не делятся."""
    text = re.sub(r'[\s\u00a0\u202f]', '', str(value))
    if not re.fullmatch(r'[0-9]{1,9}(?:[.,][0-9]{1,3})?', text):
        raise HTTPException(422, 'Укажите количество числом: не больше 999 999 999 и не больше трёх знаков после запятой.')
    n = int(Decimal(text.replace(',', '.')) * 1000)
    if not n and not zero:
        raise HTTPException(422, 'Количество должно быть больше нуля.')
    if unit in WHOLE_UNITS and n % 1000:
        raise HTTPException(422, f'Количество в единицах «{unit}» указывают целым числом.')
    return n


@contextmanager
def about(product):
    """Отказ по строке документа называет товар: в длинном документе ошибку иначе не найти."""
    try:
        yield
    except HTTPException as exc:
        raise HTTPException(exc.status_code, f'Товар «{product.name}». {exc.detail}') from None


def qty(n):
    return format(Decimal(n) / 1000, 'f')


def line_total(n, price):
    """Сумма строки с округлением до сотой доли валюты."""
    return (n * price + 500) // 1000


def day_text(day):
    return day.strftime('%d.%m.%Y')


def folded(text):
    return ' '.join(str('' if text is None else text).casefold().replace('ё', 'е').split())


def found(q, *fields, series=()):
    """Каждое слово запроса есть в полях или в номере серии. Кириллица ищется одинаково в SQLite и PostgreSQL."""
    words = folded(q).split()
    if not words:
        return True
    text = ' '.join(folded(x) for x in fields)
    return all(word in text or any(series_key(word) in x for x in series) for word in words)


def page_of(total, page):
    """(страница, всего страниц). Список мог стать короче, пока его листали."""
    count = max(1, -(-total // PAGE))
    return min(page, count), count


def load(s, cls, ids):
    """Записи одним запросом. Чужой или несуществующий номер — 404, как у services.get."""
    ids = set(ids)
    rows = {x.id: x for x in s.scalars(select(cls).where(cls.id.in_(ids)))} if ids else {}
    if len(rows) != len(ids):
        raise HTTPException(404, 'Запись не найдена.')
    return rows


def series_key(text):
    """Одна запись серии: русские С, А, В и похожие буквы не создают вторую такую же серию."""
    return ' '.join(str(text or '').split()).upper().translate(LATIN)


def lot_name(product, lot):
    return f'«{product.name}», серия {lot.series}' if lot.series else f'«{product.name}»'


def document_date(day):
    if day > today():
        raise HTTPException(422, 'Дата документа не может быть позже сегодняшней.')
    if day < EARLIEST:
        raise HTTPException(422, 'Проверьте год в дате документа.')
    return day


def check_version(item, version):
    if item.version != version:
        raise HTTPException(409, 'Данные уже изменены. Обновите страницу, а если открыта форма, откройте её заново.')


# ---------------------------------------------------------------- остатки

def lot_balances(s, *where):
    """{lot_id: остаток}. Серии с нулевым остатком не возвращаются."""
    total = func.sum(StockMovement.quantity)
    rows = s.execute(select(StockMovement.lot_id, total).where(*where).group_by(StockMovement.lot_id).having(total != 0))
    return {lot_id: int(n) for lot_id, n in rows}


def product_balances(s, ids):
    rows = s.execute(select(StockMovement.product_id, func.sum(StockMovement.quantity))
                     .where(StockMovement.product_id.in_(ids)).group_by(StockMovement.product_id)) if ids else ()
    return defaultdict(int, {product_id: int(n) for product_id, n in rows})


def reversed_ids():
    return select(StockDocument.reversal_of).where(StockDocument.reversal_of.is_not(None))


def _counts_of(lots):
    """Действующие пересчёты этих серий."""
    return (select(StockMovement.lot_id, StockDocument.number, StockDocument.date)
            .join(StockDocument, StockDocument.id == StockMovement.document_id)
            .where(StockMovement.lot_id.in_(lots), StockDocument.kind == 'count', StockDocument.id.not_in(reversed_ids()))
            .order_by(StockDocument.id.desc()).limit(1))


def check_counted_later(s, source, changes):
    """Пересчёт уже исправил остаток по факту: отмена более раннего документа исправила бы его второй раз."""
    lots = {item.lot.id: item for item in changes}
    row = s.execute(_counts_of(lots).where(StockDocument.id > source.id)).first()
    if row:
        item = lots[row[0]]
        raise HTTPException(409, f'Товар {lot_name(item.product, item.lot)} пересчитали после этого документа, '
                                 f'и остаток уже исправлен по факту. Сначала отмените пересчёт № {row[1]}.')


def _check_after_counts(s, day, changes):
    """Пересчёт учёл всё, что лежало на складе: документ нельзя провести более ранней датой."""
    lots = {item.lot.id: item for item in changes}
    row = s.execute(_counts_of(lots).where(StockDocument.date > day)).first()
    if row:
        item = lots[row[0]]
        raise HTTPException(409, f'По товару {lot_name(item.product, item.lot)} был пересчёт {day_text(row[2])}. '
                                 'Укажите дату не раньше пересчёта или сначала отмените его.')


def _check_balances(s, day, changes):
    """Остаток серии не бывает отрицательным ни в день документа, ни в один из следующих дней."""
    totals, items = defaultdict(int), {}
    for item in changes:
        totals[item.lot.id] += item.quantity
        items[item.lot.id] = item
    history = defaultdict(list)
    for lot_id, moved_on, n in s.execute(
            select(StockMovement.lot_id, StockDocument.date, func.sum(StockMovement.quantity))
            .join(StockDocument, StockDocument.id == StockMovement.document_id)
            .where(StockMovement.lot_id.in_(totals)).group_by(StockMovement.lot_id, StockDocument.date)
            .order_by(StockMovement.lot_id, StockDocument.date)):
        history[lot_id].append((moved_on, int(n)))
    for lot_id, delta in totals.items():
        balance = available = sum(n for moved_on, n in history[lot_id] if moved_on <= day)
        for moved_on, n in history[lot_id]:
            if moved_on > day:
                balance += n
                available = min(available, balance)
        product, name = items[lot_id].product, lot_name(items[lot_id].product, items[lot_id].lot)
        if balance + delta < 0:
            raise HTTPException(409, f'Не хватает товара {name}: на складе {qty(balance)} {product.unit}.')
        if delta < 0 and available + delta < 0:
            raise HTTPException(409, f'На дату {day_text(day)} доступно меньше товара {name}: {qty(max(available, 0))} {product.unit}. '
                                     'Укажите более позднюю дату или меньшее количество.')
        if balance + delta > MAX_QUANTITY:
            raise HTTPException(409, f'Слишком большой остаток товара {name}. Проверьте количество.')


# ---------------------------------------------------------------- серии и сроки годности

def usable_until(lot):
    """Последний день отпуска. Единственное место, где записано правило для срока «месяц и год».

    «Годен до 05.2027» считается до 1 мая, поэтому последний день — 30 апреля. В других странах так
    пишут срок до конца месяца; здесь выбран более ранний день, чтобы не отпустить просроченное.
    """
    return lot.expires_on - timedelta(days=1) if lot.expires_on and lot.expiry_month else lot.expires_on


def expiry_text(lot):
    if lot.expires_on is None:
        return 'без срока'
    return lot.expires_on.strftime('%m.%Y') if lot.expiry_month else day_text(lot.expires_on)


def parse_expiry(text, product):
    """Срок как на упаковке. Возвращает (дата, указан только месяц)."""
    if not text:
        raise HTTPException(422, f'Укажите срок годности товара «{product.name}».')
    match = EXPIRY.fullmatch(text)
    try:
        if not match:
            raise ValueError
        day, month, year = match.group(1, 2, 3) if match[2] else match.group(4, 5, 6)
        value = date(int(year) + (2000 if len(year) == 2 else 0), int(month), int(day or 1))
    except ValueError:
        raise HTTPException(422, f'Срок годности товара «{product.name}» введите как на упаковке: 05.2027 или 31.05.2027.') from None
    if not EARLIEST <= value <= date(today().year + 20, 12, 31):
        raise HTTPException(422, f'Проверьте год в сроке годности товара «{product.name}».')
    return value, not day


def series_and_expiry(product, series, expires):
    """Проверенные серия и срок по виду учёта товара: (серия, дата, только месяц)."""
    if product.tracking == 'none':
        if series or expires:
            raise HTTPException(422, f'Товар «{product.name}» учитывается без серий: оставьте серию и срок пустыми.')
        return '', None, False
    series = series_key(series)
    if not series:
        raise HTTPException(422, f'Укажите серию товара «{product.name}».')
    if len(series) > MAX_SERIES:
        raise HTTPException(422, f'Слишком длинный номер серии товара «{product.name}».')
    if product.tracking == 'expiry':
        return (series, *parse_expiry(expires, product))
    if expires:
        raise HTTPException(422, f'У товара «{product.name}» нет срока годности: оставьте это поле пустым.')
    return series, None, False


def known_lots(s, product_ids):
    return {(x.product_id, x.series): x for x in s.scalars(select(StockLot).where(StockLot.product_id.in_(product_ids)))}


def lot_for(s, lots, product, series, expires, status):
    """Прежняя серия с тем же сроком или новая в состоянии status; lots — серии товаров документа (known_lots)."""
    series, expires_on, month = series_and_expiry(product, series, expires)
    lot = lots.get((product.id, series))
    if lot is None:
        lot = lots[(product.id, series)] = StockLot(product_id=product.id, series=series, expires_on=expires_on, expiry_month=month,
                                                    status=status if series else 'released')
        s.add(lot)
    elif (lot.expires_on, lot.expiry_month) != (expires_on, month):
        raise HTTPException(409, f'Серия {lot.series} товара «{product.name}» уже учтена: {expiry_text(lot)}. '
                                 'Проверьте срок на упаковке или исправьте серию в карточке товара.')
    elif status == 'quarantine' and lot.status == 'released' and series:
        raise HTTPException(409, f'Серия {lot.series} товара «{product.name}» уже разрешена к отпуску. '
                                 'Примите её без карантина или сначала измените состояние серии в карточке товара.')
    return lot


def check_issue(s, day, rows, note):
    """Отгрузка и производство: только разрешённая и не просроченная серия, сначала — с ближайшим сроком."""
    for lot, product, _ in rows:
        until = usable_until(lot)
        if lot.status != 'released':
            state = 'в карантине' if lot.status == 'quarantine' else 'заблокирована'
            raise HTTPException(409, f'Серия {lot.series} товара «{product.name}» {state}: отпускать её нельзя.')
        if product.tracking == 'expiry' and until is None:
            raise HTTPException(409, f'У серии {lot.series} товара «{product.name}» не указан срок годности. Сначала исправьте серию в карточке товара.')
        if until and until < day:
            raise HTTPException(409, f'Срок годности серии {lot.series} товара «{product.name}» истёк: отпускать её нельзя. Спишите её с причиной «Истёк срок годности».')
    dated = {product.id for _, product, _ in rows if product.tracking == 'expiry'}
    if not dated or len(note) >= MIN_REASON:
        return
    # Серия с более ранним сроком должна была лежать на складе и в день документа, и сейчас.
    here = StockMovement.product_id.in_(dated)
    then = lot_balances(s, here, StockMovement.document_id.in_(select(StockDocument.id).where(StockDocument.date <= day)))
    left = {id: min(n, then.get(id, 0)) for id, n in lot_balances(s, here).items()}
    for lot, _, n in rows:
        left[lot.id] = left.get(lot.id, 0) - n
    earlier = sorted(((usable_until(x), x.product_id, x) for x in s.scalars(select(StockLot).where(StockLot.product_id.in_(dated)))
                      if left.get(x.id, 0) > 0 and x.status == 'released' and x.expires_on and usable_until(x) >= day), key=lambda x: x[:2])
    for lot, product, _ in rows:
        first = next((x for until, product_id, x in earlier if product_id == product.id and lot.expires_on and until < usable_until(lot)), None)
        if first is not None:
            raise HTTPException(409, f'У товара «{product.name}» есть серия {first.series} с более ранним сроком: {expiry_text(first)}. '
                                     'Отпустите сначала её или напишите в примечании, почему выбрана другая.')


# ---------------------------------------------------------------- проведение

def next_number(s, cls):
    """Номер по порядку внутри компании. Записи выполняются по одной, повтор исключён."""
    return (s.scalar(select(func.max(cls.number)).where(cls.company_id == s.info['company_id'])) or 0) + 1


def once(s, token):
    """Повторное нажатие или потерянный ответ не проводит документ второй раз.

    Проверяется до остальных правил: после первой отправки остаток, заказ и накладная уже другие, и
    сотрудник увидел бы чужую причину отказа вместо номера своего документа."""
    same = s.scalar(select(StockDocument).where(StockDocument.token == token))
    if same is not None:
        raise HTTPException(409, f'Этот документ уже проведён под № {same.number}. Обновите список.')


def post(s, user, action, *, kind, day, token, changes, **fields):
    """Проверяет документ целиком и только потом записывает его и движения."""
    for item in changes:
        if item.product.archived:
            raise HTTPException(409, f'Товар «{item.product.name}» в архиве. Сначала верните его из архива.')
        if bool(item.lot.series) != (item.product.tracking != 'none'):
            raise HTTPException(409, f'Учёт по сериям у товара «{item.product.name}» изменился. Проведите нужный документ заново.')
    s.flush()
    _check_after_counts(s, day, changes)
    _check_balances(s, day, changes)
    document = StockDocument(number=next_number(s, StockDocument), kind=kind, date=day, token=token, created_by=user.id, **fields)
    s.add(document)
    s.flush()
    s.add_all([StockMovement(document_id=document.id, product_id=item.product.id, lot_id=item.lot.id,
                             order_line_id=item.order_line_id, quantity=item.quantity, counted=item.counted) for item in changes])
    s.flush()
    # Журнал действий читают и те, кому склад не открыт: в нём нет поставщика, цен и количества.
    log(s, user, action, 'stock_document', document.id,
        json.dumps({'number': document.number, 'date': str(day), 'positions': len(changes)}, ensure_ascii=False))
    return document


# ---------------------------------------------------------------- заказы поставщикам

def order_lines(s, order_ids):
    lines = defaultdict(list)
    if order_ids:
        for line in s.scalars(select(PurchaseOrderLine).where(PurchaseOrderLine.order_id.in_(order_ids))
                              .order_by(PurchaseOrderLine.order_id, PurchaseOrderLine.position)):
            lines[line.order_id].append(line)
    return lines


def received_by_line(s, order_ids):
    """Принято по строкам заказов за вычетом отменённых приходов: {order_line_id: количество}."""
    rows = s.execute(select(StockMovement.order_line_id, func.sum(StockMovement.quantity))
                     .join(PurchaseOrderLine, PurchaseOrderLine.id == StockMovement.order_line_id)
                     .where(PurchaseOrderLine.order_id.in_(order_ids)).group_by(StockMovement.order_line_id)) if order_ids else ()
    return defaultdict(int, {line_id: int(n) for line_id, n in rows})


def awaited(s):
    """Сколько каждого товара ещё ждут по подтверждённым заказам: {product_id: количество}."""
    ids = list(s.scalars(select(PurchaseOrder.id).where(PurchaseOrder.status == 'confirmed')))
    received, result = received_by_line(s, ids), defaultdict(int)
    for lines in order_lines(s, ids).values():
        for line in lines:
            result[line.product_id] += max(line.quantity - received[line.id], 0)
    return result


def sync_order(s, order):
    """После прихода или его отмены: заказ получен полностью или снова ждёт товар."""
    received = received_by_line(s, [order.id])
    full = all(received[line.id] >= line.quantity for line in order_lines(s, [order.id])[order.id])
    if order.status == 'confirmed' and full:
        order.status = 'received'
    elif order.status == 'received' and not full:
        order.status = 'confirmed'
    order.updated_at = now()


def open_order_of(s, product_id):
    """Черновик или подтверждённый заказ с этим товаром."""
    return s.scalar(select(PurchaseOrder).join(PurchaseOrderLine, PurchaseOrderLine.order_id == PurchaseOrder.id)
                    .where(PurchaseOrderLine.product_id == product_id, PurchaseOrder.status.in_(('draft', 'confirmed')))
                    .order_by(PurchaseOrder.id).limit(1))


# ---------------------------------------------------------------- выбор товара в формах

def pick_products(s, q, limit=30):
    """Действующие товары для поля поиска. Остаток показан справочно, цен здесь нет."""
    rows = [p for p in s.scalars(select(StockProduct).where(StockProduct.archived.is_(False))) if found(q, p.sku, p.name, p.manufacturer)]
    rows.sort(key=lambda p: (folded(p.name), p.id))
    chosen = rows[:limit]
    balances = product_balances(s, [p.id for p in chosen])
    return {'items': [{'id': p.id, 'sku': p.sku, 'name': p.name, 'unit': p.unit, 'tracking': p.tracking, 'manufacturer': p.manufacturer,
                       'quantity': qty(balances[p.id])} for p in chosen], 'total': len(rows)}
