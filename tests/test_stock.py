"""Склад и закупки: серии, остатки, приёмка, оплата заказа и доступ. Данные только придуманные."""
import json
import threading
import unittest
import uuid
from datetime import date, timedelta
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
import tests.test_site as base
import tests.test_treasury_plan as fx
from app.company_scope import DIRECT
from app.db import Account, Audit, Base, Budget, CashPlan, Counterparty, Delegation, Ledger, PaymentRequest, Receipt, User, unit
from app.main import app
from app.section_access import defaults
from app.security import PERMS
from app.services import today
from app.stock_core import parse_expiry, series_key
from app.stock_models import StockDocument, StockMovement
from app.treasury_models import PaymentSplit, RequestFxPlan

SECTIONS = ('/api/stock/products', '/api/stock/options', '/api/stock/orders', '/api/stock/operations',
            '/api/purchases/orders', '/api/purchases/products', '/api/purchases/suppliers')


class Helpers(base.SiteTests):
    def call(self, method, path, data=None, status=200, by=None):
        client, headers = by or (self.client, self.h)
        r = client.request(method, path, json=data, headers=headers)
        self.assertEqual(r.status_code, status, f'{method} {path}: {r.text}')
        return r.json()

    def refused(self, status, words, method, path, data=None, by=None):
        detail = self.call(method, path, data, status, by)['detail']
        self.assertIn(words, detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False))

    def day(self, shift=0):
        return str(today() + timedelta(days=shift))

    def printed(self, shift=0):
        """Срок годности так, как он напечатан на упаковке."""
        return (today() + timedelta(days=shift)).strftime('%d.%m.%Y')

    def product(self, name='Тестовый сироп 100 мл', **data):
        return self.call('POST', '/api/stock/products', {'name': name, 'unit': 'фл', **data})

    def receipt(self, *lines, status=200, by=None, **data):
        body = {'token': str(uuid.uuid4()), 'date': self.day(), 'note': 'Начальные остатки', 'lines': [
            {'product_id': p['id'], 'quantity': n, 'series': series, 'expires': expires}
            for p, n, series, expires in lines], **data}
        return self.call('POST', '/api/stock/receipts', body, status, by)

    def card(self, product, **params):
        query = '&'.join(f'{k}={v}' for k, v in params.items())
        return self.call('GET', f"/api/stock/products/{product['id']}?{query}")

    def lot(self, product, series=''):
        card = self.card(product)
        return next(x for x in card['lots'] + card['empty_lots'] if x['series'] == series)

    def issue(self, *lines, cause='shipment', **data):
        return {'token': str(uuid.uuid4()), 'date': self.day(), 'cause': cause, 'recipient': 'ООО Тестовая аптека',
                'lines': [{'lot_id': lot['id'], 'quantity': n} for lot, n in lines], **data}

    def count(self, *lines, note=''):
        return {'token': str(uuid.uuid4()), 'note': note,
                'lines': [{'lot_id': lot['id'], 'expected': lot['quantity'], 'actual': n} for lot, n in lines]}

    def reverse(self, id, status=200, by=None):
        return self.call('POST', f'/api/stock/operations/{id}/reverse', {'token': str(uuid.uuid4()), 'reason': 'Проведено по ошибке'}, status, by)

    def order_body(self, *lines, **data):
        return {'supplier': 'ООО Тестовый поставщик', 'supplier_inn': '300000001', 'currency': 'UZS', 'order_date': self.day(),
                'lines': [{'product_id': p['id'], 'quantity': n, 'price': price} for p, n, price in lines], **data}

    def order(self, *lines, confirm=True, **data):
        order = self.call('POST', '/api/purchases/orders', {**self.order_body(*lines, **data), 'token': str(uuid.uuid4())})
        return self.act(order, 'confirm') if confirm else order

    def act(self, order, action, reason='', status=200):
        version = self.call('GET', f"/api/purchases/orders/{order['id']}")['version']
        return self.call('POST', f"/api/purchases/orders/{order['id']}/status", {'action': action, 'version': version, 'reason': reason}, status)

    def accept(self, order, *lines, status=200, by=None, **data):
        """Приход по заказу: строки (номер строки заказа, количество, серия, срок)."""
        waiting = self.call('GET', f"/api/stock/orders/{order['id']}", by=by)
        body = {'token': str(uuid.uuid4()), 'date': self.day(), 'order_id': order['id'], 'order_version': waiting['version'],
                'reference': 'Н-1', 'reference_date': self.day(), 'lines': [
                    {'order_line_id': waiting['lines'][i]['id'], 'quantity': n, 'series': series, 'expires': expires} for i, n, series, expires in lines], **data}
        return self.call('POST', '/api/stock/receipts', body, status, by)

    def link(self, order, number, status=200):
        return self.call('POST', f"/api/purchases/orders/{order['id']}/payments", {'request': str(number)}, status)


class StockTests(Helpers):
    def test_products_codes_names_units_and_archive(self):
        syrup = self.product()
        self.assertEqual((syrup['sku'], syrup['minimum'], syrup['tracking']), ('00001', '0', 'expiry'))
        self.assertEqual(self.product('Коробка гофрированная', sku=' box-1 ', unit='шт', tracking='none', minimum='10')['sku'], 'BOX-1')
        self.assertEqual(self.product('Тестовая мазь 30 г')['sku'], '00003')
        new = {'name': 'Новый товар', 'unit': 'фл'}
        self.refused(409, 'уже есть, его код 00001', 'POST', '/api/stock/products', {**new, 'name': 'ТЕСТОВЫЙ  сироп 100 МЛ'})
        self.refused(409, 'Код BOX-1 уже есть', 'POST', '/api/stock/products', {**new, 'sku': 'Box-1'})
        self.refused(422, 'целым числом', 'POST', '/api/stock/products', {**new, 'minimum': '1,5'})
        self.call('POST', '/api/stock/products', {**new, 'unit': 'ведро'}, 422)
        self.refused(409, 'уже изменены', 'PUT', f"/api/stock/products/{syrup['id']}", {**new, 'version': 7})
        self.receipt((syrup, '20', 'a-1', '31.01.2028'))
        path, body = f"/api/stock/products/{syrup['id']}", {'name': 'Тестовый сироп 100 мл', 'unit': 'фл', 'version': 1}
        self.refused(409, 'единицу измерения изменить нельзя', 'PUT', path, {**body, 'unit': 'шт'})
        self.refused(409, 'при нулевом остатке', 'PUT', path, {**body, 'tracking': 'none'})
        self.refused(409, 'на складе 20 фл', 'PUT', path, {**body, 'archived': True})
        self.call('POST', '/api/stock/issues', self.issue((self.lot(syrup, 'A-1'), '20')))
        order = self.order((syrup, '5', '100'), confirm=False)
        self.refused(409, f"в открытом заказе № {order['number']}", 'PUT', path, {**body, 'archived': True})
        self.act(order, 'cancel')
        self.assertTrue(self.call('PUT', path, {**body, 'archived': True})['archived'])
        self.refused(409, 'в архиве', 'POST', '/api/stock/receipts', {'token': 'x' * 20, 'date': self.day(), 'note': 'Начальные остатки', 'lines': [
            {'product_id': syrup['id'], 'quantity': '1', 'series': 'A-1', 'expires': '31.01.2028'}]})
        self.assertEqual([x['id'] for x in self.call('GET', '/api/stock/products?show=archived')['items']], [syrup['id']])
        self.assertNotIn(syrup['id'], [x['id'] for x in self.call('GET', '/api/stock/options')['items']])

    def test_receipt_without_order_keeps_series_and_expiry(self):
        syrup, box = self.product(), self.product('Коробка', unit='шт', tracking='none')
        self.refused(422, 'напишите основание', 'POST', '/api/stock/receipts', {'token': 'x' * 20, 'date': self.day(), 'lines': [
            {'product_id': box['id'], 'quantity': '1'}]})
        token = str(uuid.uuid4())
        self.assertEqual(self.receipt((syrup, '100', ' ab  12 ', '31.05.2027'), (box, '1 000', '', ''), token=token)['number'], 1)
        self.assertIn('под № 1', self.receipt((box, '5', '', ''), token=token, status=409)['detail'])
        self.assertEqual(self.receipt((syrup, '50', 'AB 12', '31.05.2027'))['number'], 2)
        card = self.card(syrup)
        self.assertEqual([(x['series'], x['expires'], x['until'], x['quantity']) for x in card['lots']], [('AB 12', '31.05.2027', '2027-05-31', '150')])
        self.assertEqual(self.card(box)['quantity'], '1000')
        for words, line in (('уже учтена: 31.05.2027', (syrup, '1', 'ab 12', '30.06.2027')), ('Укажите серию', (syrup, '1', '', '')),
                            ('без серий', (box, '1', 'X', '30.06.2027')), ('больше нуля', (box, '0', '', '')),
                            ('Проверьте год', (syrup, '1', 'Z', '30.06.2207')), ('не больше трёх знаков', (box, '1.0001', '', ''))):
            r = self.client.post('/api/stock/receipts', headers=self.h, json={'token': str(uuid.uuid4()), 'date': self.day(), 'note': 'Начальные остатки',
                'lines': [{'product_id': line[0]['id'], 'quantity': line[1], 'series': line[2], 'expires': line[3]}]})
            self.assertIn(r.status_code, (409, 422)); self.assertIn(words, r.json()['detail']); self.assertIn(line[0]['name'], r.json()['detail'])
        self.assertIn('указан дважды', self.receipt((syrup, '1', 'Q', '30.06.2027'), (syrup, '1', 'q', '30.06.2027'), status=422)['detail'])
        self.assertIn('не может быть позже', self.receipt((box, '1', '', ''), date=self.day(1), status=422)['detail'])
        # Отклонённый документ не оставляет ни движений, ни новой серии.
        self.assertEqual((self.card(syrup)['quantity'], len(self.card(syrup)['empty_lots'])), ('150', 0))

    def test_writeoff_never_makes_a_lot_negative_on_any_date(self):
        syrup = self.product()
        self.receipt((syrup, '100', 'A', '31.05.2027'), date=self.day(-5))
        self.receipt((syrup, '40', 'B', '31.08.2026'), date=self.day(-1))
        a, b = self.lot(syrup, 'A'), self.lot(syrup, 'B')
        path = '/api/stock/issues'
        self.refused(409, 'на складе 100 фл', 'POST', path, self.issue((a, '101')))
        self.refused(409, 'доступно меньше', 'POST', path, self.issue((b, '10'), cause='expired', date=self.day(-3)))
        self.call('POST', path, self.issue((a, '70')))
        self.refused(409, 'на складе 30 фл', 'POST', path, self.issue((a, '40'), date=self.day(-4)))
        self.refused(422, 'не истёк (31.05.2027)', 'POST', path, self.issue((a, '1'), cause='expired'))
        self.refused(422, 'причину расхода', 'POST', path, self.issue((a, '1'), cause='other', note='брак'))
        self.refused(422, 'указана дважды', 'POST', path, self.issue((a, '1'), (a, '2')))
        self.refused(422, 'кому отпущен', 'POST', path, self.issue((a, '1'), cause='return', recipient=''))
        self.call('POST', path, self.issue((b, '40'), cause='expired'))
        self.assertEqual([x['quantity'] for x in self.card(syrup)['lots']], ['30'])

    def test_a_past_date_cannot_take_goods_that_were_spent_later(self):
        syrup = self.product()
        self.receipt((syrup, '10', 'A', '31.05.2027'), date=self.day(-5))
        lot = self.lot(syrup, 'A')
        self.call('POST', '/api/stock/issues', self.issue((lot, '10'), date=self.day(-3)))
        self.receipt((syrup, '10', 'A', '31.05.2027'), date=self.day(-1))
        self.refused(409, 'доступно меньше', 'POST', '/api/stock/issues', self.issue((lot, '5'), date=self.day(-4)))
        self.call('POST', '/api/stock/issues', self.issue((lot, '5')))

    def test_edges_of_quantity_date_and_expiry(self):
        syrup, box = self.product(), self.product('Коробка', unit='шт', tracking='none')
        self.assertIn('Проверьте год в дате', self.receipt((box, '1', '', ''), date='1999-12-31', status=422)['detail'])
        self.receipt((box, '999999999', '', ''))
        self.assertIn('Слишком большой остаток', self.receipt((box, '1', '', ''), status=409)['detail'])
        # Последний день срока ещё годен.
        self.receipt((syrup, '5', 'A', self.printed()))
        self.call('POST', '/api/stock/issues', self.issue((self.lot(syrup, 'A'), '5')))

    def test_unit_and_tracking_stay_true_to_the_documents(self):
        syrup, box = self.product(), self.product('Коробка', unit='шт', tracking='none')
        self.receipt((syrup, '5', 'A', '31.05.2027'))
        spent = self.call('POST', '/api/stock/issues', self.issue((self.lot(syrup, 'A'), '5')))
        path, body = f"/api/stock/products/{syrup['id']}", {'name': syrup['name'], 'unit': 'фл', 'version': 1}
        self.assertEqual(self.call('PUT', path, {**body, 'tracking': 'none'})['tracking'], 'none')
        self.assertIn('Учёт по сериям', self.reverse(spent['id'], 409)['detail'])
        # Серию прежнего вида учёта документы не принимают, поэтому карточка и пересчёт её не предлагают.
        self.assertEqual(self.card(syrup)['empty_lots'], [])
        # Единицу товара из заказа не меняют и до первого прихода.
        self.order((box, '3', '10'), confirm=False)
        self.refused(409, 'единицу измерения изменить нельзя', 'PUT', f"/api/stock/products/{box['id']}", {'name': box['name'], 'unit': 'кор', 'tracking': 'none', 'version': 1})
        # Товар из архива не возвращается рядом с новым под тем же названием.
        self.call('PUT', path, {**body, 'tracking': 'none', 'version': 2, 'archived': True})
        self.product()
        self.refused(409, 'уже есть', 'PUT', path, {**body, 'tracking': 'none', 'version': 3})

    def test_count_records_the_difference_and_closes_earlier_dates(self):
        syrup = self.product()
        first = self.receipt((syrup, '100', 'A', '31.05.2027'), date=self.day(-5))
        path = '/api/stock/counts'
        lot = self.lot(syrup, 'A')
        self.refused(422, 'причину расхождения', 'POST', path, self.count((lot, '98')))
        stale = self.count((lot, '98'), note='Два флакона разбиты')
        self.receipt((syrup, '10', 'A', '31.05.2027'))
        self.refused(409, 'изменился, пока шёл пересчёт. Нажмите «Обновить данные»', 'POST', path, stale)
        done = self.call('POST', path, self.count((self.lot(syrup, 'A'), '108'), note='Два флакона разбиты'))
        self.assertEqual((done['changed'], self.card(syrup)['quantity']), (1, '108'))
        self.assertEqual(self.call('POST', path, self.count((self.lot(syrup, 'A'), '108')))['changed'], 0)
        self.assertIn('был пересчёт', self.receipt((syrup, '5', 'A', '31.05.2027'), date=self.day(-1), status=409)['detail'])
        # Пересчёт уже исправил остаток по факту: отмена прихода исправила бы его второй раз.
        self.assertIn('Сначала отмените пересчёт № 4', self.reverse(first['id'], 409)['detail'])
        self.assertIn('Сначала отмените пересчёт № 4', self.reverse(done['id'], 409)['detail'])
        operations = self.call('GET', '/api/stock/operations?kind=count')['items']
        for item in operations:self.reverse(item['id'])
        self.assertEqual(self.card(syrup)['quantity'], '110')
        self.reverse(first['id'])
        self.assertEqual(self.card(syrup)['quantity'], '10')
        history = self.card(syrup)['history']['items']
        self.assertEqual([(x['kind'], x['quantity']) for x in history],
                         [('reversal', '-100'), ('reversal', '2'), ('reversal', '0'), ('count', '0'), ('count', '-2'), ('receipt', '10'), ('receipt', '100')])

    def test_reversal_is_a_new_document_and_happens_once(self):
        syrup = self.product()
        done = self.receipt((syrup, '100', 'A', '31.05.2027'))
        spent = self.call('POST', '/api/stock/issues', self.issue((self.lot(syrup, 'A'), '30'), note='Отгрузка покупателю'))
        self.assertIn('на складе 70 фл', self.reverse(done['id'], 409)['detail'])
        back = self.reverse(spent['id'])
        self.assertIn('уже отменён документом № 3', self.reverse(spent['id'], 409)['detail'])
        self.assertIn('нельзя отменить', self.reverse(back['id'], 409)['detail'])
        card = self.call('GET', f"/api/stock/operations/{spent['id']}")
        self.assertEqual((card['reversed_by'], card['can_reverse'], card['lines'][0]['quantity']), (3, False, '-30'))
        found = self.call('GET', '/api/stock/operations?q=ПОКУПАТЕЛЮ')
        self.assertEqual([(x['number'], x['positions']) for x in found['items']], [(2, 1)])
        self.reverse(done['id'])
        self.assertEqual(self.card(syrup)['quantity'], '0')
        for cls in (StockDocument, StockMovement):
            with self.assertRaises(HTTPException) as caught, unit(True) as s:
                s.info['company_id'] = self.company
                row = s.scalar(select(cls).limit(1))
                row.created_by = row.quantity = 0
            self.assertEqual(caught.exception.status_code, 409)

    def test_expiry_and_shortage_lists(self):
        syrup, box, spare = self.product(minimum='50'), self.product('Коробка', unit='шт', tracking='none', minimum='10'), self.product('Мазь')
        self.receipt((syrup, '45', 'OLD', self.printed(-1)), (syrup, '10', 'TODAY', self.printed()), (syrup, '20', 'SOON', self.printed(80)),
                     (syrup, '19', 'FRESH', self.printed(400)), (box, '10', '', ''))
        view = self.call('GET', '/api/stock/products')
        self.assertEqual(view['counts'], {'active': 3, 'low': 1, 'soon': 1, 'expired': 1, 'held': 0, 'archived': 0})
        low = self.call('GET', '/api/stock/products?show=low')['items']
        # Просроченное лежит на складе, но нехватку не скрывает.
        self.assertEqual([(x['name'], x['quantity'], x['usable'], x['expired']) for x in low], [(syrup['name'], '94', '49', '45')])
        self.assertEqual([(x['series'], x['age'], x['days_left']) for x in low[0]['lots']],
                         [('OLD', 'expired', -1), ('TODAY', 'soon', 0), ('SOON', 'soon', 80), ('FRESH', 'ok', 400)])
        self.assertEqual(self.call('GET', '/api/stock/products?show=soon&days=30')['items'][0]['soon'], '10')
        self.refused(422, '30, 90 или 180', 'GET', '/api/stock/products?days=45')
        self.assertEqual([x['name'] for x in self.call('GET', '/api/stock/products?q=fresh сироп')['items']], [syrup['name']])
        self.order((syrup, '60', '100'), (spare, '5', '100'))
        self.assertEqual({x['name']: x['awaited'] for x in self.call('GET', '/api/stock/products')['items']},
                         {syrup['name']: '60', 'Коробка': '0', 'Мазь': '5'})

    def test_series_typo_is_corrected_with_a_reason(self):
        syrup = self.product()
        self.receipt((syrup, '10', 'A1', '31.05.2027'), (syrup, '10', 'B1', '31.05.2027'))
        lot = self.lot(syrup, 'A1')
        path, body = f"/api/stock/lots/{lot['id']}", {'version': 1, 'series': 'A-1', 'expires': '30.06.2027', 'reason': 'Опечатка при приёмке'}
        self.refused(409, 'уже есть', 'PUT', path, {**body, 'series': 'b1'})
        self.call('PUT', path, {**body, 'reason': 'опечатка'}, 422)
        self.assertEqual(self.call('PUT', path, body), {'id': lot['id'], 'series': 'A-1', 'expires': '30.06.2027', 'version': 2})
        self.refused(409, 'уже изменены', 'PUT', path, body)
        self.refused(422, 'не изменились', 'PUT', path, {**body, 'version': 2})
        with unit() as s:
            detail = json.loads(s.scalar(select(Audit.detail).where(Audit.action == 'Исправлена серия товара')))
        self.assertEqual((detail['before']['expires'], detail['after']['series'], detail['reason']), ('31.05.2027', 'A-1', 'Опечатка при приёмке'))

    def test_expiry_is_read_as_printed_and_a_month_ends_the_day_before(self):
        product = type('Product', (), {'name': 'Сироп'})
        month, exact = (date(2027, 5, 1), True), (date(2027, 5, 31), False)
        for text, expected in (('05.2027', month), ('5/2027', month), ('05 2027', month), ('052027', month), ('05.27', month), ('05,2027', month),
                               ('31.05.2027', exact), ('31-5-2027', exact), ('31052027', exact), ('31.05.27', exact)):
            self.assertEqual(parse_expiry(text, product), expected, text)
        for text in ('2027-05-31', '13.2027', '31.02.2027', '2027', '0527', 'май 2027', '00.2027', '05.2207', '05.1999', ''):
            with self.assertRaises(HTTPException, msg=text):parse_expiry(text, product)
        syrup = self.product()
        self.receipt((syrup, '10', 'M', '10.2026'), (syrup, '5', 'D', '01.10.2026'), (syrup, '7', 'NOW', '09.2026'))
        lots = {x['series']: x for x in self.card(syrup, days=30)['lots']}
        # «Годен до 10.2026» — отпускать можно по 30 сентября; срок «09.2026» закончился 31 августа.
        self.assertEqual([(lots[x]['expires'], lots[x]['until'], lots[x]['days_left'], lots[x]['age']) for x in ('M', 'D', 'NOW')],
                         [('10.2026', '2026-09-30', 14, 'soon'), ('01.10.2026', '2026-10-01', 15, 'soon'), ('09.2026', '2026-08-31', -16, 'expired')])
        self.assertIn('уже учтена: 10.2026', self.receipt((syrup, '1', 'M', '01.10.2026'), status=409)['detail'])
        order = self.order((syrup, '5', '10'))
        self.assertIn('уже истёк (09.2026)', self.accept(order, (0, '5', 'Z', '09.2026'), status=422)['detail'])

    def test_expired_held_and_later_series_are_not_shipped_by_mistake(self):
        syrup, path = self.product(), '/api/stock/issues'
        self.receipt((syrup, '10', 'OLD', self.printed(-1)), (syrup, '10', 'NEAR', self.printed(40)), (syrup, '10', 'FAR', self.printed(400)))
        old, near, far = (self.lot(syrup, x) for x in ('OLD', 'NEAR', 'FAR'))
        for cause in ('shipment', 'production'):
            self.refused(409, 'истёк: отпускать её нельзя', 'POST', path, self.issue((old, '1'), cause=cause))
            self.refused(409, 'серия NEAR с более ранним сроком', 'POST', path, self.issue((far, '1'), cause=cause, note='срочно'))
        self.refused(422, 'кому отпущен товар', 'POST', path, self.issue((near, '1'), recipient=''))
        # Весь ближайший срок уходит этим же документом: после него отпускают следующий.
        self.call('POST', path, self.issue((far, '1'), (near, '10')))
        self.call('POST', path, self.issue((self.lot(syrup, 'OLD'), '4'), cause='return', recipient='ООО Тестовый поставщик'))
        self.call('POST', path, self.issue((self.lot(syrup, 'OLD'), '6'), cause='expired', recipient=''))
        self.receipt((syrup, '10', 'NEAR', self.printed(40)))
        self.call('POST', path, self.issue((far, '1'), note='Покупателю нужен запас срока'))
        status = f"/api/stock/lots/{near['id']}/status"
        self.call('POST', status, {'version': 1, 'status': 'blocked', 'reason': 'отзыв'}, 422)
        self.assertEqual(self.call('POST', status, {'version': 1, 'status': 'blocked', 'reason': 'Отзыв серии производителем'})['version'], 2)
        self.refused(409, 'уже изменены', 'POST', status, {'version': 1, 'status': 'released', 'reason': 'Отзыв не подтвердился'})
        self.refused(409, 'уже такое', 'POST', status, {'version': 2, 'status': 'blocked', 'reason': 'Отзыв серии производителем'})
        self.refused(409, 'NEAR товара «Тестовый сироп 100 мл» заблокирована', 'POST', path, self.issue((near, '1')))
        # Заблокированная серия не мешает отпускать следующую и не считается доступной.
        self.call('POST', path, self.issue((far, '1')))
        card = self.card(syrup)
        self.assertEqual((card['quantity'], card['usable'], card['held'], card['lots'][0]['status_note']), ('17', '7', '10', 'Отзыв серии производителем'))
        self.assertEqual([x['id'] for x in self.call('GET', '/api/stock/products?show=held')['items']], [syrup['id']])
        self.call('POST', path, self.issue((near, '10'), cause='damage', recipient=''))

    def test_new_series_can_wait_for_quality_control(self):
        syrup, label = self.product(), self.product('Этикетка', unit='шт', tracking='lot')
        self.receipt((syrup, '10', 'Q1', '05.2027'), (label, '500', 'П-7', ''), quarantine=True)
        self.assertEqual([(x['status'], x['age'], x['expires']) for p in (syrup, label) for x in self.card(p)['lots']], [('quarantine', 'ok', '05.2027'), ('quarantine', 'none', '')])
        lot = self.lot(syrup, 'Q1')
        self.refused(409, 'в карантине', 'POST', '/api/stock/issues', self.issue((lot, '1')))
        self.call('POST', f"/api/stock/lots/{lot['id']}/status", {'version': 1, 'status': 'released', 'reason': 'Контроль качества пройден'})
        self.call('POST', '/api/stock/issues', self.issue((lot, '1')))
        with unit() as s:
            kept = json.loads(s.scalar(select(Audit.detail).where(Audit.action == 'Изменено состояние серии товара')))
        self.assertEqual((kept['series'], kept['before'], kept['after'], kept['reason']), ('Q1', 'quarantine', 'released', 'Контроль качества пройден'))
        self.assertIn('уже разрешена к отпуску', self.receipt((syrup, '5', 'Q1', '05.2027'), quarantine=True, status=409)['detail'])
        self.assertIn('нет срока годности', self.receipt((label, '1', 'П-8', '05.2027'), status=422)['detail'])
        self.assertIn('Укажите срок годности', self.receipt((syrup, '1', 'Q2', ''), status=422)['detail'])

    def test_recalled_series_is_found_after_it_is_gone(self):
        syrup = self.product()
        # «С» и «А» набраны по-русски: это та же самая серия.
        self.assertEqual((series_key('са 25'), series_key('ca 25'), series_key('б-са12'), series_key('ё1')), ('CA 25', 'CA 25', series_key('Б-CA12'), 'E1'))
        self.receipt((syrup, '10', 'СА2501', '05.2027'), (syrup, '3', 'X1', '05.2027'))
        self.receipt((syrup, '5', 'ca2501', '05.2027'))
        lot = self.lot(syrup, 'CA2501')
        self.assertEqual(lot['quantity'], '15')
        self.call('POST', '/api/stock/issues', self.issue((lot, '15'), reference='РН-12'))
        self.assertEqual([x['id'] for x in self.call('GET', '/api/stock/products?q=СА2501')['items']], [syrup['id']])
        found = self.call('GET', '/api/stock/operations?q=са2501')['items']
        self.assertEqual([(x['kind'], x['party'], x['reference']) for x in found], [('issue', 'ООО Тестовая аптека', 'РН-12'), ('receipt', '', ''), ('receipt', '', '')])
        history = self.card(syrup, lot_id=lot['id'])['history']
        self.assertEqual((history['total'], [x['quantity'] for x in history['items']]), (3, ['-15', '5', '10']))

    def test_a_series_without_its_expiry_date_is_not_available(self):
        syrup = self.product(tracking='lot')
        self.receipt((syrup, '10', 'A', ''))
        count = self.call('POST', '/api/stock/counts', self.count((self.lot(syrup, 'A'), '0'), note='Товар на складе не найден'))
        self.call('PUT', f"/api/stock/products/{syrup['id']}", {'name': syrup['name'], 'unit': 'фл', 'tracking': 'expiry', 'version': 1})
        self.reverse(count['id'])
        card, lot = self.card(syrup), self.lot(syrup, 'A')
        self.assertEqual((card['quantity'], card['usable'], card['held'], lot['age']), ('10', '0', '10', 'missing'))
        self.refused(409, 'не указан срок годности', 'POST', '/api/stock/issues', self.issue((lot, '1')))
        self.call('PUT', f"/api/stock/lots/{lot['id']}", {'version': lot['version'], 'series': 'A', 'expires': '05.2027', 'reason': 'Срок с упаковки'})
        self.assertEqual(self.card(syrup)['usable'], '10')
        self.call('POST', '/api/stock/issues', self.issue((lot, '1')))

    def test_an_earlier_expiry_counts_only_while_it_was_in_stock(self):
        syrup = self.product()
        self.receipt((syrup, '10', 'FAR', '31.12.2027'), date=self.day(-9))
        self.receipt((syrup, '5', 'NEAR', '31.05.2027'), date=self.day(-2))
        far, path = self.lot(syrup, 'FAR'), '/api/stock/issues'
        self.call('POST', path, self.issue((far, '1'), date=self.day(-5)))
        self.refused(409, 'более ранним сроком', 'POST', path, self.issue((far, '1'), date=self.day(-1)))
        self.call('POST', path, self.issue((self.lot(syrup, 'NEAR'), '5')))
        self.call('POST', path, self.issue((far, '1'), date=self.day(-1)))

    def test_text_the_database_cannot_store_is_refused(self):
        syrup = self.product()
        self.receipt((syrup, '1', 'A\x00', '05.2027'), status=422)
        self.receipt((syrup, '1', 'A', '05.2027'), note='Начальные\x00остатки', status=422)
        self.call('GET', '/api/stock/operations?q=%00', status=422)
        self.assertIn('длинный номер серии', self.receipt((syrup, '1', 'ß' * 60, '05.2027'), status=422)['detail'])
        self.refused(422, 'длинный код', 'POST', '/api/stock/products', {'name': 'Новый товар', 'unit': 'шт', 'sku': 'ß' * 40})

    def test_every_series_without_stock_stays_in_the_card(self):
        label = self.product('Этикетка', unit='шт', tracking='lot')
        self.receipt(*[(label, '1', f'L{n:03d}', '') for n in range(60)])
        self.call('POST', '/api/stock/issues', self.issue(*[(lot, '1') for lot in self.card(label)['lots']]))
        self.assertEqual(len(self.card(label)['empty_lots']), 60)

    def test_the_same_invoice_number_next_year_is_another_invoice(self):
        box = self.product('Коробка', unit='шт', tracking='none')
        data = {'supplier': 'ООО Тестовый поставщик', 'reference': '15', 'reference_date': '2026-01-20'}
        self.receipt((box, '1', '', ''), **data)
        self.assertIn('Накладная 15', self.receipt((box, '1', '', ''), status=409, **data)['detail'])
        self.assertIn('Накладная 15', self.receipt((box, '1', '', ''), status=409, **{**data, 'reference_date': None})['detail'])
        self.receipt((box, '1', '', ''), **{**data, 'reference_date': '2026-09-01'})
        self.assertIn('не может быть позже даты прихода', self.receipt((box, '1', '', ''), status=422, **{**data, 'reference_date': self.day(1)})['detail'])
        self.assertIn('Проверьте год', self.receipt((box, '1', '', ''), status=422, **{**data, 'reference_date': '1226-02-06'})['detail'])
        # Поставщика узнают по ИНН, а накладная отменённого прихода свободна.
        data = {'supplier': 'ООО Альфа', 'supplier_inn': '300000001', 'reference': '77', 'reference_date': '2026-09-01'}
        first = self.receipt((box, '1', '', ''), **data)
        self.assertIn('Накладная 77', self.receipt((box, '1', '', ''), status=409, **{**data, 'supplier': 'Альфа ООО'})['detail'])
        self.receipt((box, '1', '', ''), **{**data, 'supplier_inn': '300000002'})
        self.reverse(first['id'])
        self.receipt((box, '1', '', ''), **data)

    def test_a_repeat_after_a_lost_answer_names_the_saved_document(self):
        syrup, box = self.product(), self.product('Коробка', unit='шт', tracking='none')
        order = self.order((syrup, '10', '100'))
        waiting = self.call('GET', f"/api/stock/orders/{order['id']}")
        common = {'date': self.day(), 'reference': 'Н-7', 'reference_date': self.day()}
        sent = [('receipts', {**common, 'order_id': order['id'], 'order_version': waiting['version'], 'lines': [
                    {'order_line_id': waiting['lines'][0]['id'], 'quantity': '10', 'series': 'A-1', 'expires': '31.01.2028'}]}),
                ('receipts', {**common, 'supplier': 'ООО Другой поставщик', 'note': 'Начальные остатки', 'lines': [{'product_id': box['id'], 'quantity': '5'}]})]
        for number in range(1, 6):
            path, body = sent[-1] if number > 2 else sent[number - 1]
            body = {**body, 'token': str(uuid.uuid4())}
            self.assertEqual(self.call('POST', '/api/stock/' + path, body)['number'], number, path)
            self.refused(409, f'Этот документ уже проведён под № {number}.', 'POST', '/api/stock/' + path, body)
            if number == 2:sent.append(('issues', self.issue((self.lot(syrup, 'A-1'), '10'))))
            if number == 3:sent.append(('counts', self.count((self.lot(box), '4'), note='Одной коробки нет')))
            if number == 4:sent.append(('operations/3/reverse', {'reason': 'Проведено по ошибке'}))

    def test_a_page_beyond_the_list_shows_the_last_one(self):
        self.order((self.product(), '1', '5'))
        box = self.product('Коробка', unit='шт', tracking='none')
        self.receipt((box, '5', '', ''))
        for view in (*(self.call('GET', f'/api/{path}?page=3') for path in ('stock/products', 'stock/operations', 'purchases/orders')), self.card(box, page=3)['history']):
            self.assertEqual((view['page'], view['pages'], len(view['items']) > 0), (1, 1, True))

    def test_parallel_issues_cannot_spend_the_same_goods(self):
        syrup = self.product()
        self.receipt((syrup, '100', 'A', '31.05.2027'))
        bodies, codes = [self.issue((self.lot(syrup, 'A'), '60')) for _ in range(2)], []
        def send(body):
            with TestClient(app, cookies=self.client.cookies) as client:
                codes.append(client.post('/api/stock/issues', json=body, headers=self.h).status_code)
        workers = [threading.Thread(target=send, args=(body,)) for body in bodies]
        for worker in workers:worker.start()
        for worker in workers:worker.join(60)
        self.assertEqual((sorted(codes), self.card(syrup)['quantity']), ([200, 409], '40'))


class PurchaseTests(Helpers):
    def test_order_goes_from_draft_to_received_in_parts(self):
        syrup, box = self.product(), self.product('Коробка', unit='шт', tracking='none')
        draft = self.order((syrup, '100', '12 500,50'), (box, '3', '0'), confirm=False, expected_date=self.day(10))
        self.assertEqual((draft['number'], draft['total'], draft['actions']), (1, '1250050.00', ['edit', 'confirm', 'cancel']))
        path = f"/api/purchases/orders/{draft['id']}"
        self.call('GET', f"/api/stock/orders/{draft['id']}", status=409)
        awaited = lambda: [x['id'] for x in self.call('GET', '/api/stock/orders')['items']]
        self.assertEqual(awaited(), [], 'Черновик складу не показан.')
        edited = self.call('PUT', path, {**self.order_body((syrup, '100', '100'), (syrup, '10', '0'), (box, '3', '1.5')), 'version': draft['version']})
        self.assertEqual((edited['total'], [x['quantity'] for x in edited['lines']]), ('10004.50', ['100', '10', '3']))
        self.refused(409, 'уже изменены', 'PUT', path, {**self.order_body((box, '1', '1')), 'version': draft['version']})
        order = self.act(edited, 'confirm')
        self.assertEqual(awaited(), [order['id']])
        self.refused(409, 'только черновик', 'PUT', path, {**self.order_body((box, '1', '1')), 'version': order['version']})
        self.assertIn('осталось принять 100 фл', self.accept(order, (0, '60', 'A', '31.05.2027'), (0, '41', 'B', '30.06.2027'), status=409)['detail'])
        self.assertIn('истёк', self.accept(order, (0, '1', 'A', self.printed(-1)), status=422)['detail'])
        self.assertIn('номер и дату накладной', self.accept(order, (2, '1', '', ''), reference='', status=422)['detail'])
        first = self.accept(order, (0, '60', 'A', '31.05.2027'), (1, '10', 'A', '31.05.2027'))
        self.assertEqual(first['order_status'], 'confirmed')
        self.assertIn('уже проведена приходом № 1', self.accept(order, (0, '40', 'B', '30.06.2027'), reference='н-1', status=409)['detail'])
        rest = self.accept(order, (0, '40', 'B', '30.06.2027'), (2, '3', '', ''), repeat=True)
        self.assertEqual(rest['order_status'], 'received')
        self.assertEqual(awaited(), [], 'Полностью принятый заказ складу больше не показан.')
        card = self.call('GET', path)
        self.assertEqual((card['actions'], [x['left'] for x in card['lines']], [x['number'] for x in card['receipts']]), ([], ['0'] * 3, [1, 2]))
        self.reverse(rest['id'])
        card = self.call('GET', path)
        self.assertEqual((card['status'], card['actions'], card['receipts'][1]['reversed_by']), ('confirmed', ['close'], 3))
        self.refused(422, 'причину', 'POST', path + '/status', {'action': 'close', 'version': card['version']})
        closed = self.act(order, 'close', 'Поставщик прекратил выпуск')
        # Закрытый с недопоставкой заказ оплачивают по принятому товару: 60 × 100 и бонус.
        self.assertEqual((closed['status'], closed['payment']['payable'], [x['reason'] for x in closed['reasons']]), ('closed', '6000.00', ['Поставщик прекратил выпуск']))
        again = self.act(order, 'resume', 'Поставщик довёз остаток')
        # Прежняя причина не стирается следующим шагом.
        self.assertEqual((again['status'], again['reasons'][0], [x['action'] for x in again['reasons']]),
                         ('confirmed', {'action': 'close', 'date': self.day(), 'reason': 'Поставщик прекратил выпуск'}, ['close', 'resume']))

    def test_order_checks_and_status_rules(self):
        syrup = self.product()
        for words, lines, data in (('больше нуля', [(syrup, '1', '0')], {}), ('указан дважды', [(syrup, '1', '5'), (syrup, '2', '5.00')], {}),
                                   ('не может быть позже', [(syrup, '1', '5')], {'order_date': self.day(1)}),
                                   ('Дата поставки', [(syrup, '1', '5')], {'expected_date': self.day(-1)}),
                                   ('Слишком большая сумма', [(syrup, '999999999', '99999999999')], {}), ('Сумма должна быть', [(syrup, '1', '1.005')], {})):
            self.refused(422, words, 'POST', '/api/purchases/orders', {**self.order_body(*lines, **data), 'token': str(uuid.uuid4())})
        body = {**self.order_body((syrup, '10', '5')), 'token': str(uuid.uuid4())}
        self.call('POST', '/api/purchases/orders', body)
        self.refused(409, 'уже сохранён под № 1', 'POST', '/api/purchases/orders', body)
        order = self.order((syrup, '10', '5'))
        self.refused(409, 'Состояние заказа уже другое', 'POST', f"/api/purchases/orders/{order['id']}/status", {'action': 'confirm', 'version': order['version']})
        self.assertEqual(self.act(order, 'draft')['status'], 'draft')
        self.act(order, 'confirm')
        self.assertIn('ничего не принято', self.act(order, 'close', 'Поставщик отказался', 409)['detail'])
        done = self.accept(order, (0, '4', 'A', '31.05.2027'))
        self.assertIn('уже принят товар', self.act(order, 'cancel', 'Поставщик отказался', 409)['detail'])
        self.reverse(done['id'])
        self.assertIn('уже был приход', self.act(order, 'draft', status=409)['detail'])
        self.assertIn('причину', self.act(order, 'cancel', status=422)['detail'])
        self.assertEqual(self.act(order, 'cancel', 'Поставщик отказался')['actions'], [])
        self.assertIn('уже был приход', self.act(order, 'draft', status=409)['detail'])
        rid, draft = self.request('10', submit=False).json()['id'], self.order((syrup, '1', '10'), confirm=False)
        for closed in (order, draft):
            self.assertIn('связывают с подтверждённым заказом', self.link(closed, rid, 409)['detail'])
        self.refused(409, 'уже изменены', 'POST', f"/api/purchases/orders/{draft['id']}/status", {'action': 'confirm', 'version': 7})
        self.act(draft, 'cancel')
        view = self.call('GET', '/api/purchases/orders?show=all&q=ТЕСТОВЫЙ')
        self.assertEqual((view['counts'], [x['number'] for x in view['items']]), ({'open': 1, 'done': 0, 'cancelled': 2, 'all': 3}, [3, 2, 1]))
        self.assertEqual((view['items'][1]['payment']['payable'], view['items'][1]['payment']['left']), ('0.00', '0.00'))

    def test_a_receipt_fits_the_order_it_was_opened_for(self):
        syrup, box = self.product(), self.product('Коробка', unit='шт', tracking='none')
        order = self.order((syrup, '10', '100'), confirm=False)
        awaited = lambda: next(x['awaited'] for x in self.call('GET', '/api/stock/products')['items'] if x['id'] == syrup['id'])
        self.assertEqual(awaited(), '0')
        body = {'token': str(uuid.uuid4()), 'date': self.day(), 'order_id': order['id'], 'order_version': 1, 'reference': 'Н-1', 'reference_date': self.day(),
                'lines': [{'order_line_id': order['lines'][0]['id'], 'quantity': '4', 'series': 'A', 'expires': '31.05.2027'}]}
        self.refused(409, 'не ожидает поставки', 'POST', '/api/stock/receipts', body)
        order = self.act(order, 'confirm')
        self.assertEqual(awaited(), '10')
        self.refused(409, 'изменился', 'POST', '/api/stock/receipts', body)
        body['order_version'] = order['version']
        self.refused(422, 'не относится к выбранному заказу', 'POST', '/api/stock/receipts', {**body, 'lines': [{**body['lines'][0], 'product_id': box['id']}]})
        self.call('POST', '/api/stock/receipts', body)
        self.assertEqual(awaited(), '6')

    def test_payment_follows_the_linked_requests(self):
        syrup = self.product()
        order, other = self.order((syrup, '100', '10')), self.order((syrup, '1', '10'))
        self.assertEqual(order['payment_draft'], {'currency': 'UZS', 'amount': '1000.00', 'counterparty': 'ООО Тестовый поставщик',
                                                  'counterparty_inn': '300000001', 'purpose': 'Оплата по заказу поставщику № 1 от 16.09.2026'})
        rid = self.request('600', counterparty=order['payment_draft']['counterparty']).json()['id']
        card = self.link(order, f'cf-{rid:05d}')
        self.assertEqual((card['payment']['state'], card['payment']['asked'], card['payment']['left'], card['payment_draft']['amount']),
                         ('asked', '600.00', '400.00', '400.00'))
        self.assertEqual((card['payment']['items'][0]['other_party'], card['actions']), ('', []))
        self.assertEqual(len(self.link(order, rid)['payment']['items']), 1)
        self.assertIn('уже относится к заказу № 1', self.link(other, rid, 409)['detail'])
        self.assertIn('Сначала закройте её', self.act(order, 'cancel', 'Поставщик отказался', 409)['detail'])
        refused = self.request('5', submit=False).json()['id']
        with unit(True) as s:s.get(PaymentRequest, refused).status = 'rejected'
        self.assertIn('отклонена или закрыта', self.link(other, refused, 409)['detail'])
        self.assertIn('не найдена', self.link(order, 999999, 404)['detail'])
        self.assertIn('например CF-00012', self.link(order, 'двенадцать', 422)['detail'])
        # Банк оплатил часть: заявка уменьшилась, оплаченное вынесено в связанную часть.
        with unit(True) as s:
            parent = s.get(PaymentRequest, rid)
            child = PaymentRequest(**{c.name: getattr(parent, c.name) for c in PaymentRequest.__table__.columns if c.name not in ('id', 'amount', 'status', 'version')},
                                   amount=20000, status='paid')
            parent.amount = 40000
            s.add(child); s.flush()
            s.add(PaymentSplit(company_id=self.company, parent_request_id=rid, child_request_id=child.id, sequence=1, amount=20000,
                               parent_amount_before=60000, created_by=parent.creator_id))
            part = child.id
        pay = self.call('GET', f"/api/purchases/orders/{order['id']}")['payment']
        self.assertEqual((pay['state'], pay['asked'], pay['paid'], pay['items'][0]['amount']), ('part', '600.00', '200.00', '600.00'))
        self.assertIn(f'оплаченная часть заявки CF-{rid:05d}', self.link(other, part, 409)['detail'])
        # Отменённая банком часть снова ждёт оплаты и оплаченной не считается.
        with unit(True) as s:s.get(PaymentRequest, part).status = 'cancelled'
        self.assertEqual(self.payment(order)['paid'], '0.00')
        with unit(True) as s:s.get(PaymentRequest, part).status = 'paid'
        with unit(True) as s:s.get(PaymentRequest, rid).status = 'paid'
        second = self.request('500', counterparty='Другой получатель', submit=False).json()['id']
        pay = self.link(order, second)['payment']
        self.assertEqual((pay['paid'], pay['asked'], pay['over'], pay['left'], pay['items'][1]['other_party']), ('600.00', '1100.00', '100.00', '0.00', 'Другой получатель'))
        self.post(f'/api/requests/{second}/decision', {'action': 'close', 'note': 'Заявка создана по ошибке'})
        card = self.call('GET', f"/api/purchases/orders/{order['id']}")
        self.assertEqual((card['payment']['asked'], card['payment']['removed'], len(card['payment']['items'])), ('600.00', 1, 1))
        self.assertNotIn(f'{second:05d}', json.dumps(card))
        # Без оплаченной заявки сумму заказа можно запросить ещё раз, поэтому причину видно в журнале.
        path = f"/api/purchases/orders/{order['id']}/payments/{rid}"
        self.refused(422, 'уже прошла оплата', 'DELETE', path, {'reason': 'ошибка   '})
        self.assertEqual(self.call('DELETE', path, {'reason': 'Оплата относится к другому заказу'})['payment']['state'], 'none')
        self.call('DELETE', path, {}, 404)
        with unit() as s:
            self.assertEqual(json.loads(s.scalar(select(Audit.detail).order_by(Audit.id.desc()).where(Audit.entity == 'purchase_order').limit(1))),
                             {'number': 1, 'status': 'confirmed', 'reason': 'Оплата относится к другому заказу'})
        self.assertEqual(self.link(other, rid)['payment']['state'], 'paid')

    def test_deleted_paid_request_still_counts_and_currencies_never_mix(self):
        syrup = self.product()
        order = self.order((syrup, '100', '10'))
        rid = self.request('600').json()['id']
        self.assertEqual(self.approve(rid).status_code, 200)
        self.link(order, rid)
        self.assertEqual(self.ledger('600', 'out', 'PAY-1', request_id=rid).status_code, 200)
        self.assertEqual(self.post(f'/api/requests/{rid}/delete', {'version': self.version_of(rid), 'reason': 'Удаление для проверки'}).status_code, 200)
        pay = self.call('GET', f"/api/purchases/orders/{order['id']}")['payment']
        self.assertEqual((pay['state'], pay['paid'], pay['items'][0]['status'], pay['items'][0]['can_open']), ('part', '600.00', 'deleted', False))
        # Отмена платежа удалённой заявки возвращает сумму к незапрошенной.
        with unit() as s:entry = s.scalar(select(Ledger.id).where(Ledger.request_id == rid))
        r = self.post(f'/api/ledger/{entry}/reverse', {'reason': 'Платёж проведён по ошибке'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((self.payment(order)['state'], self.payment(order)['left']), ('none', '1000.00'))
        self.call('DELETE', f"/api/purchases/orders/{order['id']}/payments/{rid}", {})
        self.link(order, self.request('600', submit=False).json()['id'])
        usd = self.post('/api/accounts', {'name': 'USD bank', 'kind': 'bank', 'currency': 'USD', 'opening': '100.00', 'opening_date': self.day(-10)}).json()['id']
        foreign = self.request('5', account=usd, submit=False).json()['id']
        card = self.link(order, foreign)
        self.assertEqual((card['payment']['asked'], card['payment']['foreign'], card['payment_draft'], card['can_link']),
                         ('600.00', [{'currency': 'USD', 'amount': '5.00'}], None, True))
        self.assertIn('в другой валюте', self.ask(order, '100', 409)['detail'])

    def ask(self, order, n, status=200, by=None, account=None, **data):
        """Заявка из карточки заказа."""
        client, own = by or (self.client, self.h)
        r = client.post(f"/api/purchases/orders/{order['id']}/request", json={**self.request_body(n, account=account), **data}, headers=own)
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def payment(self, order):
        return self.call('GET', f"/api/purchases/orders/{order['id']}")['payment']

    def test_request_and_its_link_are_saved_together(self):
        syrup = self.product()
        order, draft = self.order((syrup, '100', '10')), self.order((syrup, '1', '10'), confirm=False)
        self.assertIn('подтверждённому заказу', self.ask(draft, '10', 409)['detail'])
        for status, words, data in ((409, 'осталось запросить 1000.00 UZS', {'n': '1000.01'}), (422, 'Заказ в валюте UZS', {'n': '5', 'currency': 'USD'}),
                                    (422, 'раньше', {'n': '5', 'date': '2020-01-01'}), (422, '', {'n': '5', 'purpose': 'x'})):
            self.assertIn(words, json.dumps(self.ask(order, status=status, **data), ensure_ascii=False))
        with unit() as s:self.assertEqual(s.scalar(select(func.count(PaymentRequest.id))), 0)
        first, second = self.ask(order, '400'), self.ask(order, '600')
        self.assertEqual((first['status'], first['number'][:3]), ('draft', 'CF-'))
        card = self.call('GET', f"/api/purchases/orders/{order['id']}")
        self.assertEqual((card['payment']['asked'], card['payment']['left'], card['payment_draft'], [x['id'] for x in card['payment']['items']]),
                         ('1000.00', '0.00', None, [first['id'], second['id']]))
        self.assertIn('осталось запросить 0.00 UZS', self.ask(order, '0.01', 409)['detail'])
        # Закрытая без оплаты заявка освобождает сумму заказа.
        self.post(f"/api/requests/{second['id']}/decision", {'action': 'close', 'note': 'Заявка создана по ошибке'})
        self.assertEqual((self.payment(order)['left'], self.payment(order)['removed']), ('600.00', 1))
        self.ask(order, '600')

    def test_simultaneous_requests_never_exceed_the_order(self):
        order, answers = self.order((self.product(), '100', '10')), []
        def send():answers.append(self.client.post(f"/api/purchases/orders/{order['id']}/request", json=body, headers=self.h).status_code)
        body = self.request_body('1000')
        threads = [threading.Thread(target=send) for _ in range(4)]
        for thread in threads:thread.start()
        for thread in threads:thread.join()
        with unit() as s:requests = s.scalar(select(func.count(PaymentRequest.id)))
        self.assertEqual((sorted(answers), requests), ([200, 409, 409, 409], 1))

    def test_request_converted_to_dollars_still_pays_an_order_in_sums(self):
        order = self.order((self.product(), '100', '10'))
        rid = self.ask(order, '1000')['id']
        usd = self.post('/api/accounts', {'name': 'USD bank', 'kind': 'bank', 'currency': 'USD', 'opening': '100.00', 'opening_date': self.day(-10)}).json()['id']
        # Как «Конвертировать» на проверке бухгалтера: заявка становится валютной, прежняя сумма хранится в плане.
        with unit(True) as s:
            s.info['company_id'] = self.company
            r = s.get(PaymentRequest, rid)
            s.add(RequestFxPlan(request_id=rid, from_account_id=r.account_id, uzs_amount=r.amount, rate='10', to_account_id=usd, currency_amount=10000, created_by=r.creator_id))
            r.account_id, r.amount = usd, 10000
        pay = self.payment(order)
        self.assertEqual((pay['state'], pay['asked'], pay['foreign'], pay['items'][0]['currency'], pay['items'][0]['amount']), ('asked', '1000.00', [], 'USD', '100.00'))
        with unit(True) as s:s.get(PaymentRequest, rid).status = 'paid'
        self.assertEqual((self.payment(order)['state'], self.payment(order)['paid']), ('paid', '1000.00'))
        # После правки суммы план уже не описывает заявку, и доллары с суммой заказа не складываются.
        with unit(True) as s:s.get(PaymentRequest, rid).amount = 9000
        self.assertEqual((self.payment(order)['state'], self.payment(order)['foreign']), ('asked', [{'currency': 'USD', 'amount': '90.00'}]))

    def test_cash_top_up_and_parts_of_other_requests_are_not_payments_for_an_order(self):
        order = self.order((self.product(), '100', '10'))
        cash = self.post('/api/accounts', {'name': 'Cash', 'kind': 'cash', 'currency': 'UZS', 'opening': '0', 'opening_date': self.day(-10)}).json()['id']
        funding = {'bank_account_id': self.acc, 'gross_amount': '1000', 'fee_percent': '0', 'fee_category_id': self.cat, 'mode': 'batch'}
        self.assertIn('пополнение кассы', self.ask(order, '1000', 422, account=cash, cash_funding=funding)['detail'])
        body = {**self.request_body('1000', account=cash), 'cash_funding': funding}
        batch = self.post('/api/requests', body)
        self.assertEqual(batch.status_code, 200, batch.text)
        self.assertIn('пополнение кассы', self.link(order, batch.json()['id'], 409)['detail'])
        # Связанную заявку автор сделал пополнением кассы: в сумму заказа она больше не входит.
        turned = self.ask(order, '1000', account=cash, cash_funding={**funding, 'mode': 'single'})['id']
        self.assertEqual(self.payment(order)['asked'], '1000.00')
        r = self.client.put(f'/api/requests/{turned}', json={**body, 'version': self.version_of(turned), 'reason': 'Пополнение для нескольких заявок', 'status': 'draft'}, headers=self.h)
        self.assertEqual(r.status_code, 200, r.text)
        card = self.call('GET', f"/api/purchases/orders/{order['id']}")
        self.assertEqual((card['payment']['asked'], card['payment']['items'][0]['topup'], card['actions']), ('0.00', True, ['draft', 'cancel']))
        self.call('DELETE', f"/api/purchases/orders/{order['id']}/payments/{turned}", {})
        # Закрытая заявка удаляется, и её номер в SQLite может получить оплаченная часть чужой заявки.
        # Пока пополнение не считается, заказ возвращают в черновик. Заявка снова обычная: её сумма относится к прежнему составу.
        again = self.ask(order, '1000', account=cash, cash_funding={**funding, 'mode': 'single'})['id']
        change = lambda mode: self.client.put(f'/api/requests/{again}', json={**body, 'cash_funding': {**funding, 'mode': mode}, 'version': self.version_of(again),
                                                                              'reason': 'Исправлено назначение', 'status': 'draft'}, headers=self.h)
        self.assertEqual(change('batch').status_code, 200)
        self.assertEqual(self.act(order, 'draft')['actions'], ['edit', 'confirm', 'cancel'])
        self.assertEqual(change('single').status_code, 200)
        card = self.call('GET', f"/api/purchases/orders/{order['id']}")
        self.assertEqual((card['actions'], card['waiting_request']), (['confirm'], f'CF-{again:05d}'))
        self.refused(409, 'есть заявка на оплату', 'PUT', f"/api/purchases/orders/{order['id']}", {**self.order_body((self.product('Другой товар'), '1', '1')), 'version': card['version']})
        self.assertIn('есть заявка на оплату', self.act(order, 'cancel', status=409)['detail'])
        self.act(order, 'confirm')
        self.call('DELETE', f"/api/purchases/orders/{order['id']}/payments/{again}", {})
        rid, other = self.ask(order, '5')['id'], self.request('600', submit=False).json()['id']
        self.post(f'/api/requests/{rid}/decision', {'action': 'close', 'note': 'Заявка создана по ошибке'})
        with unit(True) as s:
            parent = s.get(PaymentRequest, other)
            s.add(PaymentRequest(**{c.name: getattr(parent, c.name) for c in PaymentRequest.__table__.columns if c.name not in ('id', 'status', 'version')}, id=rid, status='paid'))
            s.flush()
            s.add(PaymentSplit(company_id=self.company, parent_request_id=other, child_request_id=rid, sequence=1, amount=100, parent_amount_before=60000, created_by=parent.creator_id))
        pay = self.payment(order)
        self.assertEqual((pay['state'], pay['paid'], pay['removed'], pay['items']), ('none', '0.00', 1, []))

    def test_a_prepaid_order_can_be_cancelled_and_still_shows_the_money(self):
        order = self.order((self.product(), '100', '10'))
        rid = self.ask(order, '1000')['id']
        card = self.call('GET', f"/api/purchases/orders/{order['id']}")
        self.assertEqual((card['actions'], card['waiting_request']), ([], f'CF-{rid:05d}'))
        with unit(True) as s:s.get(PaymentRequest, rid).status = 'paid'
        card = self.call('GET', f"/api/purchases/orders/{order['id']}")
        self.assertEqual((card['actions'], card['waiting_request']), (['cancel'], None))
        self.assertIn('Сначала закройте её', self.act(order, 'draft', status=409)['detail'])
        done = self.act(order, 'cancel', 'Поставщик не привёз товар')
        self.assertEqual((done['payment']['payable'], done['payment']['paid'], done['payment']['over'], done['actions'], done['can_link']),
                         ('0.00', '1000.00', '1000.00', [], False))

    def test_an_order_paid_in_part_by_the_bank_can_be_cancelled_too(self):
        order = self.order((self.product(), '100', '10'))
        rid = self.ask(order, '1000')['id']
        # Банк оплатил 200 из 1000: заявка уменьшилась и осталась утверждённой, закрыть её без оплаты уже нельзя.
        with unit(True) as s:
            parent = s.get(PaymentRequest, rid)
            parent.status, parent.amount = 'approved', 80000
            child = PaymentRequest(**{c.name: getattr(parent, c.name) for c in PaymentRequest.__table__.columns if c.name not in ('id', 'status', 'version', 'amount')}, status='paid', amount=20000)
            s.add(child)
            s.flush()
            s.add(PaymentSplit(company_id=self.company, parent_request_id=rid, child_request_id=child.id, sequence=1, amount=20000, parent_amount_before=100000, created_by=parent.creator_id))
        card = self.call('GET', f"/api/purchases/orders/{order['id']}")
        self.assertEqual((card['actions'], card['waiting_request'], card['payment']['state'], card['payment']['asked'], card['payment']['paid']), (['cancel'], None, 'part', '1000.00', '200.00'))
        done = self.act(order, 'cancel', 'Поставщик отказался от поставки')
        self.assertEqual((done['status'], done['payment']['asked'], done['payment']['paid'], [x['number'] for x in done['payment']['items']]), ('cancelled', '1000.00', '200.00', [f'CF-{rid:05d}']))

    def test_an_archived_product_does_not_come_back_with_an_old_order(self):
        syrup, box = self.product(), self.product('Коробка', unit='шт', tracking='none')
        archive = lambda p, version, archived=True: self.call('PUT', f"/api/stock/products/{p['id']}", {'name': p['name'], 'unit': p['unit'], 'tracking': p['tracking'], 'version': version, 'archived': archived})
        order = self.order((syrup, '100', '10'))
        self.act(order, 'cancel', 'Поставщик отказался от поставки')
        archive(syrup, 1)
        self.act(order, 'draft')
        self.assertIn('в архиве', self.act(order, 'confirm', status=409)['detail'])
        archive(syrup, 2, False)
        self.assertEqual(self.act(order, 'confirm')['status'], 'confirmed')
        # То же самое, когда заказ, закрытый с недопоставкой, снова ждёт товар.
        order = self.order((box, '10', '5'))
        self.accept(order, (0, '4', '', ''))
        self.act(order, 'close', 'Поставщик прекратил выпуск')
        self.call('POST', '/api/stock/issues', self.issue((self.lot(box), '4'), cause='production'))
        archive(box, 1)
        self.assertIn('в архиве', self.act(order, 'resume', 'Поставщик довёз остаток', status=409)['detail'])

    def test_the_warehouse_sees_which_line_is_free(self):
        syrup = self.product()
        order = self.order((syrup, '100', '10'), (syrup, '20', '0'))
        lines = self.call('GET', f"/api/stock/orders/{order['id']}")['lines']
        self.assertEqual([(x['position'], x['left'], x['free']) for x in lines], [(1, '100', False), (2, '20', True)])
        self.assertNotIn('price', json.dumps(lines))

    def test_orders_and_receipts_never_touch_money(self):
        def money():
            with unit() as s:
                return [(cls.__name__, s.scalar(select(func.count()).select_from(cls))) for cls in (Ledger, PaymentRequest, Receipt, Budget, CashPlan, Counterparty)] + [
                    s.scalar(select(func.sum(Account.opening)))]
        before, dashboard = money(), self.client.get('/api/dashboard', headers=self.h).json()
        syrup = self.product()
        order = self.order((syrup, '100', '10'))
        self.accept(order, (0, '30', 'A', '31.05.2027'))
        self.act(order, 'close', 'Поставщик отказался')
        self.assertEqual((money(), self.client.get('/api/dashboard', headers=self.h).json()), (before, dashboard))

    def test_supplier_hints_come_from_orders_and_directory(self):
        syrup = self.product()
        self.order((syrup, '1', '10'))
        with unit(True) as s:s.add_all([Counterparty(company_id=self.company, name='ООО Тестовый поставщик', inn='300000001'),
                                        Counterparty(company_id=self.company, name='Другая фирма', inn='300000002')])
        self.assertEqual(self.call('GET', '/api/purchases/suppliers?q=поставщик')['items'], [{'name': 'ООО Тестовый поставщик', 'inn': '300000001'}])
        self.assertEqual(self.call('GET', '/api/purchases/suppliers?q=300000002')['items'], [{'name': 'Другая фирма', 'inn': '300000002'}])


class ConvertedTests(Helpers, fx.CurrencyPlanTests):
    def test_an_edited_expense_article_keeps_the_sum_of_a_converted_request(self):
        self.fx_setup()
        order = self.order((self.product(), '100', '1280000'))
        body = {**self.request_body('128000000', account=self.uzs), 'currency': 'UZS'}
        rid = self.call('POST', f"/api/purchases/orders/{order['id']}/request", body)['id']
        self.submitted(rid, ('internal', 'contract'))
        self.planned(rid)
        pay = lambda: {key: value for key, value in self.call('GET', f"/api/purchases/orders/{order['id']}")['payment'].items() if key in ('state', 'asked', 'paid', 'left', 'foreign')}
        asked = {'state': 'asked', 'asked': '128000000.00', 'paid': '0.00', 'left': '0.00', 'foreign': []}
        self.assertEqual(pay(), asked)
        # Правка статьи удаляет план перевода, но заявка остаётся валютной на ту же сумму.
        r = self.client.put(f'/api/requests/{rid}', json={**self.request_body(self.row(rid)['amount'], account=self.usd, category=self.second_category(None, None)),
                                                         'version': self.version_of(rid), 'reason': 'Правка статьи заявки', 'status': 'pending'}, headers=self.h)
        self.assertEqual((r.status_code, self.plans()), (200, 0), r.text)
        self.assertEqual(pay(), asked)
        with unit(True) as s:s.get(PaymentRequest, rid).status = 'paid'
        self.assertEqual(pay(), {**asked, 'state': 'paid', 'paid': '128000000.00'})
        # Другая сумма в валюте прежним сумам уже не соответствует.
        with unit(True) as s:s.get(PaymentRequest, rid).amount += 100
        self.assertEqual((pay()['asked'], pay()['foreign'][0]['currency']), ('0.00', 'USD'))


class AccessTests(Helpers):
    def test_only_the_administrator_sees_both_sections_until_they_are_granted(self):
        me = self.call('GET', '/api/bootstrap')['user']
        self.assertEqual((me['sections']['stock'], me['sections']['purchases']), ('edit', 'edit'))
        with TestClient(app) as guest:
            self.assertEqual({guest.get(path).status_code for path in SECTIONS}, {401})
        for role in ('director', 'finance', 'accountant', 'procurement', 'material_accountant', 'auditor', 'employee'):
            worker = self.make_user(role, 'u_' + role)
            for path in SECTIONS:self.call('GET', path, status=403, by=worker)
            self.assertFalse([x for x in self.call('GET', '/api/bootstrap', by=worker)['user']['permissions'] if x.startswith(('stock', 'purchase'))])
            worker[0].close()

    def grant(self, name, sections, status=200):
        with unit() as s:uid = s.scalar(select(User.id).where(User.username == name))
        version = self.call('GET', f'/api/admin/users/{uid}/sections?company_id={self.company}')['version']
        self.call('PUT', f'/api/admin/users/{uid}/sections', {'company_id': self.company, 'version': version, 'sections': sections, 'reason': 'Решение владельца'}, status)
        return self.relogin(name) if status == 200 else None

    def test_both_sections_are_closed_by_default_for_every_role_but_the_administrator(self):
        for role, rights in PERMS.items():
            modes = defaults(rights)
            self.assertEqual((modes['stock'], modes['purchases']), ('edit', 'edit') if role == 'admin' else ('hidden', 'hidden'), role)

    def test_every_table_of_a_company_is_filtered_by_company(self):
        self.assertEqual({m.class_.__name__ for m in Base.registry.mappers if 'company_id' in m.local_table.c and m.class_ not in DIRECT},
                         {'BusinessTemplate', 'CompanyUser', 'TelegramGroupCode'})

    def test_founder_reads_a_section_only_after_it_is_opened(self):
        owner = self.make_user('founder', 'owner')
        self.call('GET', '/api/stock/products', status=403, by=owner)
        self.grant('owner', {'stock': 'edit'}, 422)
        opened = self.grant('owner', {'stock': 'view'})
        self.call('GET', '/api/stock/products', by=opened)
        self.call('POST', '/api/stock/products', {'name': 'Чужой товар', 'unit': 'шт'}, 403, opened)
        self.call('GET', '/api/purchases/orders', status=403, by=opened)
        r = opened[0].get('/api/stock/products', headers={**opened[1], 'X-Company-ID': str(self.company_ids()['ZUMA'])})
        self.assertEqual(r.status_code, 403)
        opened[0].close(); owner[0].close()

    def test_deputy_does_not_inherit_a_personal_grant(self):
        keeper, deputy = self.make_user('material_accountant', 'keeper'), self.make_user('employee', 'deputy')
        self.grant('keeper', {'stock': 'edit', 'purchases': 'edit'})
        with unit(True) as s:
            ids = dict(s.execute(select(User.username, User.id)).all())
            s.add(Delegation(company_id=self.company, user_id=ids['deputy'], replaced_user_id=ids['keeper'], role='material_accountant',
                             starts_on=today(), ends_on=today(), reason='Отпуск', created_by=ids['admin']))
        self.assertIn('ledger', self.call('GET', '/api/bootstrap', by=deputy)['user']['permissions'])
        for path in ('/api/stock/products', '/api/purchases/orders'):self.call('GET', path, status=403, by=deputy)
        keeper[0].close(); deputy[0].close()

    def test_order_card_follows_the_access_to_requests(self):
        order = self.order((self.product(), '1', '1000'))
        rid = self.request('600', counterparty='Другой получатель').json()['id']
        self.link(order, rid)
        path, asked = f"/api/purchases/orders/{order['id']}", {}
        for name, role, sections in (('hidden', 'auditor', {'purchases': 'view', 'requests': 'hidden'}), ('viewer', 'material_accountant', {'purchases': 'view', 'requests': 'view'}),
                                     ('buyer', 'procurement', {'purchases': 'edit'}), ('writer', 'procurement', {'purchases': 'edit', 'requests': 'view'})):
            person = self.make_user(role, name); person[0].close(); person = self.grant(name, sections)
            card = self.call('GET', path, by=person)
            item, opens = card['payment']['items'][0], person[0].get(f'/api/requests/{rid}', headers=person[1]).status_code == 200
            self.assertEqual((item['can_open'], item['amount'], item['other_party'], bool(item['date'])), (opens, '600.00', 'Другой получатель' if opens else '', opens), name)
            self.assertEqual(item['can_remove'], opens and name in ('buyer', 'writer'), name)
            # Подсказки нужны только форме заказа: просмотр не открывает справочник контрагентов.
            for hints in ('suppliers', 'products'):
                self.call('GET', '/api/purchases/' + hints, status=200 if name in ('buyer', 'writer') else 403, by=person)
            if name == 'buyer':
                # Невидимую заявку покупатель потом не связал бы снова.
                self.call('DELETE', f'{path}/payments/{rid}', {'reason': 'Оплата относится к другому заказу'}, 403, person)
            asked[name] = card['payment_draft'] is not None
            r = person[0].post(path + '/request', json=self.request_body('100'), headers=person[1])
            self.assertEqual(r.status_code, 200 if asked[name] else 403, r.text)
            person[0].close()
        self.assertEqual(asked, {'hidden': False, 'viewer': False, 'buyer': True, 'writer': False})
        # Адрес закупок относится и к «Заявкам»: право менять заявки не даёт менять заказы.
        with unit(True) as s:s.add(Counterparty(company_id=self.company, name='Секретный контрагент', inn='300000009'))
        for name, sections, seen in (('narrow', {'purchases': 'edit', 'counterparties': 'hidden', 'requests': 'hidden'}, []), ('wide', {'purchases': 'edit'}, ['Секретный контрагент'])):
            person = self.make_user('procurement', name); person[0].close(); person = self.grant(name, sections)
            self.assertEqual([x['name'] for x in self.call('GET', '/api/purchases/suppliers?q=секретный', by=person)['items']], seen)
            person[0].close()
        person = self.make_user('employee', 'reader'); person[0].close(); person = self.grant('reader', {'purchases': 'view', 'requests': 'edit'})
        self.call('POST', path + '/payments', {'request': str(rid)}, 403, person)
        self.call('POST', path + '/status', {'action': 'close', 'version': order['version'], 'reason': 'Поставщик отказался'}, 403, person)
        person[0].close()

    def test_granted_stock_keeper_works_without_prices_and_purchases(self):
        syrup = self.product()
        order = self.order((syrup, '10', '777'))
        keeper = self.make_user('material_accountant', 'keeper')
        viewer = self.grant('keeper', {'stock': 'view'})
        self.assertEqual(self.call('GET', '/api/stock/products', by=viewer)['total'], 1)
        self.call('POST', '/api/stock/products', {'name': 'Чужой товар', 'unit': 'шт'}, 403, viewer)
        self.call('GET', '/api/purchases/orders', status=403, by=viewer)
        editor = self.grant('keeper', {'stock': 'edit'})
        self.accept(order, (0, '10', 'A', '31.05.2027'), by=editor)
        seen = json.dumps([self.call('GET', path, by=editor) for path in ('/api/stock/products', '/api/stock/orders', '/api/stock/operations', f"/api/stock/products/{syrup['id']}")])
        for secret in ('777', 'price', 'total_amount', 'currency'):self.assertNotIn(secret, seen)
        viewer[0].close(); editor[0].close(); keeper[0].close()

    def test_viewing_never_allows_a_change(self):
        syrup = self.product()
        posted = self.receipt((syrup, '5', 'A', '05.2027'))
        order, lot, path = self.order((syrup, '1', '10')), self.lot(syrup, 'A'), f"/api/stock/products/{syrup['id']}"
        person = self.make_user('material_accountant', 'viewer'); person[0].close(); person = self.grant('viewer', {'stock': 'view', 'purchases': 'view', 'requests': 'edit'})
        goods, reason = {'name': 'Чужой товар', 'unit': 'фл'}, {'reason': 'Проверка прав доступа'}
        body, here = {**self.order_body((syrup, '1', '1')), 'token': str(uuid.uuid4())}, f"/api/purchases/orders/{order['id']}"
        for method, url, data in (('POST', '/api/stock/products', goods), ('PUT', path, {**goods, 'version': 1}),
                                  ('POST', f"/api/stock/lots/{lot['id']}/status", {'version': 1, 'status': 'blocked', **reason}),
                                  ('PUT', f"/api/stock/lots/{lot['id']}", {'version': 1, 'series': 'B', 'expires': '05.2027', **reason}),
                                  ('POST', '/api/stock/issues', self.issue((lot, '1'))), ('POST', '/api/stock/counts', self.count((lot, '5'))),
                                  ('POST', f"/api/stock/operations/{posted['id']}/reverse", {'token': str(uuid.uuid4()), **reason}),
                                  ('POST', '/api/purchases/orders', body), ('POST', here + '/status', {'action': 'draft', 'version': order['version']}),
                                  ('POST', here + '/payments', {'request': '1'}), ('DELETE', here + '/payments/1', reason), ('POST', here + '/request', self.request_body('1'))):
            self.call(method, url, data, 403, person)
        body.pop('token')
        self.call('PUT', here, {**body, 'version': order['version']}, 403, person)
        self.receipt((syrup, '1', 'A', '05.2027'), status=403, by=person)
        self.assertEqual([self.call('GET', f"/api/stock/operations/{posted['id']}", by=x)['can_reverse'] for x in (person, None)], [False, True])
        self.assertEqual((self.call('GET', here, by=person)['actions'], self.card(syrup)['quantity']), ([], '5'))
        person[0].close()

    def test_companies_do_not_share_goods_orders_or_numbers(self):
        ids = self.company_ids()
        there = (self.client, {**self.h, 'X-Company-ID': str(ids['ZUMA'])})
        here = self.product()
        order = self.order((here, '1', '10'))
        self.receipt((here, '5', 'A', '31.05.2027'))
        lot = self.lot(here, 'A')
        self.assertEqual(self.call('POST', '/api/stock/products', {'name': here['name'], 'unit': 'фл'}, by=there)['sku'], '00001')
        for path in ('/api/stock/operations', '/api/purchases/orders?show=all', '/api/stock/orders'):
            self.assertEqual(self.call('GET', path, by=there)['items'], [])
        for path in (f"/api/stock/products/{here['id']}", f"/api/purchases/orders/{order['id']}", f"/api/stock/orders/{order['id']}", '/api/stock/operations/1'):
            self.call('GET', path, status=404, by=there)
        self.call('POST', '/api/stock/issues', self.issue((lot, '1')), 404, there)
        self.call('POST', '/api/purchases/orders', {**self.order_body((here, '1', '1')), 'token': str(uuid.uuid4())}, 404, there)
        self.receipt((here, '1', 'A', '31.05.2027'), status=404, by=there)
        rid = self.request('10', submit=False).json()['id']
        mine = self.call('POST', '/api/stock/products', {'name': 'Свой товар', 'unit': 'шт', 'tracking': 'none'}, by=there)
        foreign = self.call('POST', '/api/purchases/orders', {**self.order_body((mine, '1', '1')), 'token': str(uuid.uuid4())}, by=there)
        self.assertEqual(foreign['number'], 1)
        foreign = self.call('POST', f"/api/purchases/orders/{foreign['id']}/status", {'action': 'confirm', 'version': foreign['version']}, by=there)
        self.call('POST', f"/api/purchases/orders/{foreign['id']}/payments", {'request': str(rid)}, 404, there)
        self.assertEqual(self.receipt((mine, '1', '', ''), by=there)['number'], 1)

    def test_journal_has_no_supplier_price_or_quantity(self):
        syrup = self.product()
        order = self.order((syrup, '37', '4141'))
        self.accept(order, (0, '37', 'SECRET', '31.05.2027'))
        rid = self.request('55', submit=False).json()['id']
        self.link(order, rid)
        issued = self.call('POST', '/api/stock/issues', self.issue((self.lot(syrup, 'SECRET'), '37')))
        self.call('POST', f"/api/stock/operations/{issued['id']}/reverse", {'token': str(uuid.uuid4()), 'reason': 'ошибка'}, 422)
        with unit() as s:
            rows = list(s.execute(select(Audit.action, Audit.detail).where(Audit.entity.in_(('stock_product', 'stock_document', 'purchase_order')))))
        self.assertEqual(sorted({action for action, _ in rows}), ['Добавлен товар', 'К заказу поставщику добавлена заявка на оплату', 'Подтверждён заказ поставщику',
                                                                 'Проведён приход товара', 'Проведён расход товара', 'Создан заказ поставщику'])
        for secret in ('поставщик"', 'аптека', '300000001', '4141', '37', 'SECRET', f'CF-{rid:05d}', 'request'):self.assertNotIn(secret, ' '.join(detail for _, detail in rows))

    def test_numbers_beyond_the_database_range_are_refused_politely(self):
        for path in ('/api/stock/products/', '/api/stock/orders/', '/api/stock/operations/', '/api/purchases/orders/'):
            self.call('GET', path + '99999999999', status=422)
            self.call('GET', path + '2147483647', status=404)
        self.call('POST', '/api/purchases/orders/99999999999/request', self.request_body('1'), 422)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(cls(name) for cls in (StockTests, PurchaseTests, ConvertedTests, AccessTests)
                              for name in cls.__dict__ if name.startswith('test_'))


def tearDownModule():base.tearDownModule()


if __name__ == '__main__':
    unittest.main()
