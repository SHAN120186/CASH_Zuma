"""Синтетические корпоративные карты и валютные заявки (2.38.0).

Карта: оплату отмечает расчётный бухгалтер в карточке заявки, номер чека и комиссия необязательны,
ошибочную оплату отменяет руководство. Валютная заявка: «Конвертация» в карточке утверждённой
заявки одним шагом (сумы → валюта по курсу), поставщику платят обычным «Факт оплаты».
Документы версии 2.37 (блочный счёт, частичная оплата) больше не создаются, прежние только читаются.
Все счета, суммы, контрагенты и номера документов вымышлены.
"""
import unittest
from datetime import date, timedelta

from sqlalchemy import func, select

import tests.test_site as base
from app import clock
from app.db import Account, Audit, Category, Ledger, PaymentRequest, User, unit
from app.services import account_balance, today
from app.treasury_models import CardPayment, CurrencyConversion, FxConversion, PaymentSplit

AMOUNT_ERROR = 'Сумма должна быть положительной'
RATE_ERROR = 'Курс конвертации — положительное число сумов за единицу валюты, не более четырёх знаков после запятой.'
PROTECTED = 'Операция связана с оплатой корпоративной картой или конвертацией. Исправление выполняется в карточке заявки.'


class TreasuryTests(base.SiteTests):
    # ---------------------------------------------------------------- helpers
    def account(self, name, kind, currency, opening):
        response = self.post('/api/accounts', {'name': name, 'kind': kind, 'currency': currency, 'opening': opening,
                                               'opening_date': str(today() - timedelta(days=10))})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    def fee_category(self, name='Комиссия за оплату корп. картой'):
        response = self.post('/api/categories', {'name': name, 'type': 'outcome', 'activity': 'operating'})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    def income_category(self, name='Поступления в валюте'):
        response = self.post('/api/categories', {'name': name, 'type': 'income', 'activity': 'operating'})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    def system_category(self):
        """Служебная статья конвертации: в комиссии и заявках не выбирается."""
        with unit(True) as s:
            category = Category(company_id=self.company, name='Служебная статья конвертации (проверка)', type='outcome',
                                activity='conversion')
            s.add(category)
            s.flush()
            return category.id

    def balance(self, account_id):
        with unit() as s:
            return account_balance(s, s.get(Account, account_id))

    def entries(self, account_id):
        with unit() as s:
            return list(s.scalars(select(Ledger).where(Ledger.account_id == account_id).order_by(Ledger.id)))

    def user_id(self, username):
        with unit() as s:
            return s.scalar(select(User.id).where(User.username == username))

    def set_archived(self, account_id, archived=True):
        """Архивный счёт: интерфейс архивирует только пустой счёт, проверяем защиту самих действий."""
        with unit(True) as s:
            s.get(Account, account_id).archived = archived

    def payer_client(self):
        if not hasattr(self, 'payer'):
            self.payer = self.make_user('accountant', 'payer')
        return self.payer

    def treasury(self, rid, client=None):
        client = client or (self.client, self.h)
        response = client[0].get(f'/api/treasury/requests/{rid}', headers=client[1])
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def history(self, rid, client=None):
        client = client or (self.client, self.h)
        response = client[0].get(f'/api/requests/{rid}', headers=client[1])
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['history']

    def submitted(self, rid, docs=('internal',), client=None):
        """Автор прикладывает обязательные документы и отправляет заявку."""
        client = client or (self.client, self.h)
        for kind in docs:
            response = self.upload(rid, kind, client=client[0], headers=client[1])
            self.assertEqual(response.status_code, 200, response.text)
        response = self.post(f'/api/requests/{rid}/decision', {'action': 'submit'}, *client)
        self.assertEqual(response.status_code, 200, response.text)

    def approved(self, rid, docs=('internal',), client=None):
        """Отправка и весь маршрут: проверка бухгалтера, финансовый директор, директор."""
        self.submitted(rid, docs, client)
        response = self.approve(rid)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.row(rid)['status'], 'approved')

    def move_clock(self, day):
        """Другой рабочий день: прежние сеансы истекают, участники входят заново."""
        clock.FROZEN = day
        self.date, self.month = str(day), str(day)[:7]
        login = self.client.post('/api/login', json={'username': 'admin', 'password': base.PASSWORD})
        self.assertEqual(login.status_code, 200, login.text)
        self.h = {'X-CSRF-Token': login.json()['csrf']}
        for attr, name in (('approver', 'reviewer'), ('director', 'chief'), ('checker', 'checker'), ('payer', 'payer')):
            if hasattr(self, attr):
                getattr(self, attr)[0].close()
                setattr(self, attr, self.relogin(name))

    # ---------------------------------------------------------------- корпоративная карта
    def card_request(self, n='1000000', fee_percent='1', opening='5000000.00', submit=True, client=None, category=True):
        if not hasattr(self, 'card'):
            self.card = self.account('Корп. карта •• 4417', 'card', 'UZS', opening)
            self.card_fee = self.fee_category()
        body = self.request_body(n, purpose='Оплата хостинга корпоративной картой', account=self.card)
        body['card'] = {'fee_percent': fee_percent, **({'fee_category_id': self.card_fee} if category else {})}
        response = self.post('/api/requests', body, *(client or ()))
        self.assertEqual(response.status_code, 200, response.text)
        rid = response.json()['id']
        if submit:
            self.approved(rid, client=client)
        return rid

    def card_pay(self, rid, client=None, **body):
        """«Оплачено картой»: обязательна только дата, чек и комиссия по желанию."""
        card = self.treasury(rid)['card']
        payload = {'version': card['version'], 'request_version': self.version_of(rid), 'date': self.date,
                   'reference': '', 'fee_amount': '', **body}
        return self.post(f'/api/treasury/requests/{rid}/card-pay', payload, *(client or self.payer_client()))

    def card_cancel(self, rid, client=None, reason='Ошибочно учтённая оплата картой', version=None):
        version = version or self.treasury(rid)['card']['version']
        return self.post(f'/api/treasury/requests/{rid}/card-cancel', {'version': version, 'reason': reason},
                         *(client or self.stage_user('finance')))

    def plan_of(self, rid):
        with unit() as s:
            return s.scalar(select(CardPayment).where(CardPayment.request_id == rid))

    def test_card_fee_percent_is_optional_and_positive_fee_needs_category(self):
        self.card = self.account('Корп. карта •• 2001', 'card', 'UZS', '5000000.00')
        self.card_fee = self.fee_category()
        income = self.income_category('Возврат от поставщика')
        system = self.system_category()

        def create(card=None, n='1000000', account=None):
            body = self.request_body(n, purpose='Оплата хостинга корпоративной картой', account=account or self.card)
            if card is not None:
                body['card'] = card
            return self.post('/api/requests', body)

        def plan(rid):
            p = self.plan_of(rid)
            return (p.card_account_id, p.fee_percent, p.fee_amount, p.fee_category_id, p.state)

        # Пустой процент — без комиссии, статья не нужна; так же, если блок карты не передан.
        for card in ({'fee_percent': ''}, None):
            response = create(card)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(plan(response.json()['id']), (self.card, '0.00', 0, None, 'planned'))
        missing = create({'fee_percent': '1'})
        self.assertEqual(missing.status_code, 422, missing.text)
        self.assertEqual(missing.json()['detail'], 'Выберите статью комиссии за оплату корпоративной картой.')
        for category in (income, system):
            wrong = create({'fee_percent': '1', 'fee_category_id': category})
            self.assertEqual(wrong.status_code, 422, wrong.text)
            self.assertEqual(wrong.json()['detail'], 'Для комиссии выберите действующую расходную статью своей компании.')
        for percent in ('100', '-1', '1.234', 'один'):
            invalid = create({'fee_percent': percent, 'fee_category_id': self.card_fee})
            self.assertEqual(invalid.status_code, 422, invalid.text)
            self.assertEqual(invalid.json()['detail'], 'Комиссия должна быть от 0 до 99,99%, не более двух знаков после запятой.')
        # Комиссия в сотых долях с округлением половины вверх: 1,5% от 333,33 = 4,99995 → 5,00.
        rounded = create({'fee_percent': '1,5', 'fee_category_id': self.card_fee}, n='333.33')
        self.assertEqual(rounded.status_code, 200, rounded.text)
        self.assertEqual(plan(rounded.json()['id']), (self.card, '1.50', 500, self.card_fee, 'planned'))
        bank = create({'fee_percent': ''}, account=self.acc)
        self.assertEqual(bank.status_code, 422, bank.text)
        self.assertEqual(bank.json()['detail'], 'Комиссию корпоративной карты указывают только для канала «Корпоративная карта».')
        # Отказ откатывает всю запись: заявок без параметров карты не остаётся.
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(PaymentRequest)), 3)
            self.assertEqual(s.scalar(select(func.count()).select_from(CardPayment)), 3)

    def test_card_view_shows_fee_plan_without_card_balances(self):
        rid = self.card_request()
        view = self.treasury(rid)
        self.assertEqual((view['kind'], view['request_id'], view['number'], view['status']), ('card', rid, self.row(rid)['number'], 'approved'))
        card = view['card']
        self.assertEqual((card['state'], card['account_id'], card['currency'], card['fee_percent'], card['fee_amount'],
                          card['fee_category_id'], card['fee_category'], card['amount'], card['total'], card['actual_fee']),
                         ('planned', self.card, 'UZS', '1.00', '10000.00', self.card_fee, 'Комиссия за оплату корп. картой',
                          '1000000.00', '1010000.00', None))
        # Остаток карты в заявке не показывается и не фиксируется; реестра контроля больше нет.
        self.assertEqual([key for key in card if 'balance' in key or 'available' in key or 'control' in key], [])
        self.assertEqual((card['can_pay'], card['can_cancel'], card['fee_categories']), (False, False, []))
        with unit() as s:
            plan = s.scalar(select(CardPayment).where(CardPayment.request_id == rid))
            self.assertEqual((plan.balance_on_save, plan.available_on_save), (None, None))
        payer = self.payer_client()
        card = self.treasury(rid, payer)['card']
        self.assertTrue(card['can_pay'])
        self.assertIn({'id': self.card_fee, 'name': 'Комиссия за оплату корп. картой'}, card['fee_categories'])
        actions = payer[0].get(f'/api/requests/{rid}', headers=payer[1]).json()['actions']
        self.assertIn('card_pay', actions)
        self.assertNotIn('pay', actions)
        self.assertFalse(self.treasury(rid, self.stage_user('finance'))['card']['can_pay'])
        # Общий «Факт оплаты» для карты закрыт: оплату отмечают в карточке заявки.
        generic = self.ledger('1000000', 'out', 'GENERIC', request_id=rid, account_id=self.card)
        self.assertEqual(generic.status_code, 409, generic.text)
        self.assertIn('проводится в карточке заявки', generic.json()['detail'])
        # Заявку на согласовании бухгалтер видит, но оплатить её ещё нельзя.
        pending = self.card_request(submit=False)
        self.submitted(pending)
        self.assertFalse(self.treasury(pending, payer)['card']['can_pay'])
        self.assertEqual(self.entries(self.card), [])

    def test_card_payment_without_slip_or_fee_posts_one_operation(self):
        rid = self.card_request()
        paid = self.card_pay(rid)
        self.assertEqual(paid.status_code, 200, paid.text)
        view = paid.json()
        card = view['card']
        self.assertEqual((view['status'], card['state'], card['paid_date'], card['paid_reference'], card['actual_fee'], card['total']),
                         ('paid', 'paid', self.date, '', '0.00', '1000000.00'))
        self.assertIsNone(card['fee_ledger_id'])
        self.assertFalse(card['can_pay'])
        self.assertEqual(self.row(rid)['status'], 'paid')
        [entry] = self.entries(self.card)
        # Без номера чека операция получает служебный номер карты и заявки.
        self.assertEqual((entry.kind, entry.amount, entry.category_id, entry.request_id, entry.reference, str(entry.date), entry.counterparty),
                         ('out', 100000000, self.cat, rid, 'CARD-' + self.row(rid)['number'], self.date, 'Supplier'))
        self.assertEqual(card['payment_ledger_id'], entry.id)
        self.assertEqual(self.balance(self.card), 500000000 - 100000000)
        plan = self.plan_of(rid)
        self.assertEqual((plan.state, plan.paid_reference, plan.actual_fee, plan.fee_ledger_id, plan.control_status, plan.balance_before),
                         ('paid', '', 0, None, 'none', None))
        self.assertIn('Оплата корпоративной картой', [h['action'] for h in self.history(rid)])
        again = self.card_pay(rid, reference='SLIP-2')
        self.assertEqual(again.status_code, 409, again.text)
        self.assertEqual(again.json()['detail'], 'Оплата картой уже проведена. Обновите карточку, не повторяйте платёж.')
        self.assertEqual(len(self.entries(self.card)), 1)

    def test_card_payment_with_fee_posts_separate_fee_expense(self):
        rid = self.card_request()
        paid = self.card_pay(rid, reference='SLIP-1', fee_amount='12500.50', note='Банк удержал комиссию по тарифу')
        self.assertEqual(paid.status_code, 200, paid.text)
        card = paid.json()['card']
        self.assertEqual((card['paid_reference'], card['actual_fee'], card['total'], card['fee_category_id']),
                         ('SLIP-1', '12500.50', '1012500.50', self.card_fee))
        payment, fee = self.entries(self.card)
        self.assertEqual([(e.kind, e.amount, e.category_id, e.request_id, e.reference, str(e.date)) for e in (payment, fee)],
                         [('out', 100000000, self.cat, rid, 'SLIP-1', self.date), ('out', 1250050, self.card_fee, None, 'SLIP-1-FEE', self.date)])
        self.assertEqual((payment.note, fee.counterparty), ('Банк удержал комиссию по тарифу', 'Комиссия банка'))
        self.assertEqual((card['payment_ledger_id'], card['fee_ledger_id']), (payment.id, fee.id))
        self.assertEqual(self.balance(self.card), 500000000 - 100000000 - 1250050)
        # В заявке комиссии не было: статью комиссии бухгалтер выбирает при оплате.
        other = self.fee_category('Банковские услуги по картам')
        second = self.card_request(n='200000', fee_percent='', category=False)
        no_category = self.card_pay(second, fee_amount='2000')
        self.assertEqual(no_category.status_code, 422, no_category.text)
        self.assertEqual(no_category.json()['detail'], 'Для комиссии выберите действующую расходную статью своей компании.')
        paid = self.card_pay(second, reference='SLIP-2', fee_amount='2000', fee_category_id=other)
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertEqual((paid.json()['card']['fee_category_id'], paid.json()['card']['actual_fee']), (other, '2000.00'))
        fee = self.entries(self.card)[-1]
        self.assertEqual((fee.category_id, fee.amount, fee.reference, fee.request_id), (other, 200000, 'SLIP-2-FEE', None))
        self.assertEqual(self.balance(self.card), 500000000 - 100000000 - 1250050 - 20000000 - 200000)

    def test_card_payment_refusals_leave_the_card_untouched(self):
        rid = self.card_request(n='99500', opening='100000.00')
        pending = self.card_request(n='100', fee_percent='', category=False, submit=False)
        self.submitted(pending)
        early = self.card_pay(pending)
        self.assertEqual(early.status_code, 409, early.text)
        self.assertEqual(early.json()['detail'], 'Сначала заявка должна пройти все этапы согласования.')
        card, version = self.treasury(rid)['card'], self.version_of(rid)
        cases = (
            ({'version': card['version'] + 1}, 409, 'Заявка или параметры карты изменились. Обновите карточку.'),
            ({'request_version': version - 1}, 409, 'Заявка или параметры карты изменились. Обновите карточку.'),
            ({'date': str(today() + timedelta(days=1))}, 422, 'Будущий платёж — это заявка, а не факт оплаты.'),
            ({'date': str(today() - timedelta(days=1))}, 422,
             f'Дата оплаты не может быть раньше утверждения заявки и начала учёта карты ({self.date}).'),
            ({'fee_amount': '-5'}, 422, AMOUNT_ERROR),
            ({'fee_category_id': self.system_category()}, 422, 'Для комиссии выберите действующую расходную статью своей компании.'),
        )
        for changes, status, message in cases:
            with self.subTest(changes=changes):
                response = self.card_pay(rid, **{'fee_amount': '1000', **changes})
                self.assertEqual(response.status_code, status, response.text)
                self.assertIn(message, response.json()['detail'])
        # 99 500 + комиссия 1 000 больше остатка карты 100 000: оплата не проходит до пополнения.
        short = self.card_pay(rid, fee_amount='1000')
        self.assertEqual(short.status_code, 409, short.text)
        self.assertTrue(short.json()['detail'].startswith('Недостаточно средств на корпоративной карте'), short.text)
        self.assertIn('требуется 100500.00 UZS (сумма оплаты 99500.00 + комиссия 1000.00)', short.json()['detail'])
        self.assertEqual((self.entries(self.card), self.row(rid)['status']), ([], 'approved'))
        top_up = self.post('/api/ledger', {'account_id': self.acc, 'to_account_id': self.card, 'kind': 'transfer', 'amount': '1000',
                                           'date': self.date, 'reference': 'TOPUP-1', 'note': 'Пополнение корпоративной карты'})
        self.assertEqual(top_up.status_code, 200, top_up.text)
        paid = self.card_pay(rid, fee_amount='1000', reference='SLIP-7')
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertEqual(self.balance(self.card), 10000000 + 100000 - 9950000 - 100000)
        # Пока действует оплата с этим чеком, тот же номер на этой карте не закрывает другую заявку.
        second = self.card_request(n='100', fee_percent='', category=False)
        duplicate = self.card_pay(second, reference='SLIP-7')
        self.assertEqual(duplicate.status_code, 409, duplicate.text)
        self.assertEqual(duplicate.json()['detail'], 'На этой карте уже учтена оплата с таким номером чека.')
        self.assertEqual((self.row(second)['status'], self.balance(self.card)), ('approved', 50000))
        self.assertEqual(self.card_pay(second, reference='SLIP-8').status_code, 200)
        self.assertEqual(self.balance(self.card), 40000)

    def test_only_an_independent_settlement_accountant_pays_by_card(self):
        self.card = self.account('Корп. карта •• 7310', 'card', 'UZS', '5000000.00')
        self.card_fee = self.fee_category()
        employee = self.make_user('employee', 'requester')
        author = self.make_user('accountant', 'card_author')
        for client in (employee, author):
            self.addCleanup(client[0].close)
        own = self.card_request(client=employee)
        mine = self.card_request(client=author)
        bank_payer = 'Оплату банковской заявки проводит расчётный бухгалтер.'
        for rid, who, message in ((own, employee, bank_payer), (own, self.stage_user('finance'), bank_payer),
                                  (own, (self.client, self.h), bank_payer),
                                  (mine, author, 'Автор, редакторы и согласующие заявки')):
            with self.subTest(rid=rid, message=message):
                self.assertFalse(self.treasury(rid, who)['card']['can_pay'])
                response = self.card_pay(rid, client=who)
                self.assertEqual(response.status_code, 403, response.text)
                self.assertIn(message, response.json()['detail'])
        # Права проверяются раньше суммы: из отказа посторонний не узнаёт остаток карты.
        probe = self.card_pay(own, client=employee, fee_amount='99999999')
        self.assertEqual(probe.status_code, 403, probe.text)
        self.assertNotIn('остаток', probe.json()['detail'])
        self.assertEqual(self.entries(self.card), [])
        # Проверка реквизитов бухгалтером совместима с оплатой, как в банковском канале.
        checker = self.stage_user('check')
        self.assertTrue(self.treasury(mine, checker)['card']['can_pay'])
        self.assertEqual(self.card_pay(mine, client=checker).status_code, 200)
        self.assertEqual(self.card_pay(own).status_code, 200)
        self.assertEqual((self.row(own)['status'], self.row(mine)['status']), ('paid', 'paid'))
        self.assertEqual(self.balance(self.card), 500000000 - 2 * 100000000)

    def test_card_fee_budget_and_archived_card_block_payment_and_cancel(self):
        rid = self.card_request()
        budget = self.post('/api/budgets', {'category_id': self.card_fee, 'month': self.month, 'currency': 'UZS', 'amount': '5000',
                                            'mode': 'hard', 'reason': 'Жёсткий лимит комиссии по картам', 'source': 'test'})
        self.assertEqual(budget.status_code, 200, budget.text)
        over = self.card_pay(rid, fee_amount='10000')
        self.assertEqual(over.status_code, 409, over.text)
        self.assertEqual(over.json()['detail'], 'Жёсткий лимит статьи комиссии превышен. Сначала пересмотрите бюджет комиссии.')
        self.set_archived(self.card)
        archived = self.card_pay(rid, fee_amount='4000')
        self.assertEqual(archived.status_code, 409, archived.text)
        self.assertEqual(archived.json()['detail'], 'Корпоративная карта в архиве. Сначала восстановите её.')
        self.set_archived(self.card, False)
        paid = self.card_pay(rid, fee_amount='4000')
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertEqual(self.balance(self.card), 500000000 - 100000000 - 400000)
        # Ошибочную оплату на архивной карте не отменяют: карту сначала восстанавливают.
        self.set_archived(self.card)
        self.assertFalse(self.treasury(rid, self.stage_user('finance'))['card']['can_cancel'])
        refused = self.card_cancel(rid)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(refused.json()['detail'], 'Корпоративная карта в архиве. Сначала восстановите её, затем отменяйте оплату.')
        self.set_archived(self.card, False)
        self.assertTrue(self.treasury(rid, self.stage_user('finance'))['card']['can_cancel'])
        self.assertEqual(self.card_cancel(rid).status_code, 200)
        self.assertEqual(self.balance(self.card), 500000000)

    def test_card_cancel_reverses_both_operations_on_payment_date_and_slip_is_reused(self):
        rid = self.card_request()
        paid_on = self.date
        paid = self.card_pay(rid, reference='SLIP-1', fee_amount='10000')
        self.assertEqual(paid.status_code, 200, paid.text)
        card = paid.json()['card']
        payment_id, fee_id = card['payment_ledger_id'], card['fee_ledger_id']
        finance = self.stage_user('finance')
        # Операции оплаты картой не сторнируют по отдельности: отменяют оплату в карточке заявки.
        for leg in (payment_id, fee_id):
            storno = self.post(f'/api/ledger/{leg}/reverse', {'reason': 'Попытка отдельного сторно операции'}, *finance)
            self.assertEqual(storno.status_code, 409, storno.text)
            self.assertEqual(storno.json()['detail'], PROTECTED)
        denied = self.card_cancel(rid, client=self.payer_client())
        self.assertEqual(denied.status_code, 403, denied.text)
        self.assertEqual(denied.json()['detail'], 'Ошибочную оплату картой отменяет финансовый директор, директор или администратор.')
        self.assertEqual(self.card_cancel(rid, reason='Ошибка').status_code, 422)
        # Отмена через два дня: сторно получает исходную дату оплаты.
        self.move_clock(date(2026, 9, 18))
        stale = self.card_cancel(rid, version=card['version'] + 1)
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual(stale.json()['detail'], 'Параметры оплаты картой изменились. Обновите карточку.')
        cancelled = self.card_cancel(rid, reason='Ошибочно учтённая оплата картой')
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        view = cancelled.json()
        self.assertEqual((view['status'], view['card']['state'], view['card']['paid_reference'], view['card']['paid_date'],
                          view['card']['payment_ledger_id'], view['card']['fee_ledger_id'], view['card']['actual_fee']),
                         ('approved', 'planned', '', None, None, None, None))
        self.assertTrue(self.treasury(rid, self.payer_client())['card']['can_pay'])
        self.assertEqual(self.row(rid)['status'], 'approved')
        self.assertEqual(self.balance(self.card), 500000000)
        with unit() as s:
            reversals = {e.reversal_of: e for e in s.scalars(select(Ledger).where(Ledger.reversal_of.in_([payment_id, fee_id])))}
            self.assertEqual(sorted(reversals), sorted([payment_id, fee_id]))
            self.assertEqual([(reversals[x].kind, reversals[x].amount, reversals[x].category_id, str(reversals[x].date), reversals[x].note)
                              for x in (payment_id, fee_id)],
                             [('in', 100000000, self.cat, paid_on, 'Ошибочно учтённая оплата картой'),
                              ('in', 1000000, self.card_fee, paid_on, 'Ошибочно учтённая оплата картой')])
            # Сторнированная оплата больше не держит связь с заявкой: заявка снова ждёт оплаты.
            self.assertIsNone(s.get(Ledger, payment_id).request_id)
        again = self.card_cancel(rid)
        self.assertEqual(again.status_code, 409, again.text)
        self.assertEqual(again.json()['detail'], 'По заявке нет проведённой оплаты картой.')
        self.assertIn('Отменена оплата корпоративной картой', [h['action'] for h in self.history(rid)])
        # Тот же чек после отмены: в журнале номер получает суффикс, в заявке хранится исходный.
        repaid = self.card_pay(rid, reference='SLIP-1', fee_amount='10000')
        self.assertEqual(repaid.status_code, 200, repaid.text)
        card = repaid.json()['card']
        self.assertEqual((card['paid_reference'], card['paid_date']), ('SLIP-1', '2026-09-18'))
        with unit() as s:
            self.assertEqual((s.get(Ledger, card['payment_ledger_id']).reference, s.get(Ledger, card['fee_ledger_id']).reference),
                             ('SLIP-1/2', 'SLIP-1/2-FEE'))
        self.assertEqual(self.plan_of(rid).paid_reference, 'SLIP-1')
        self.assertEqual(self.balance(self.card), 500000000 - 100000000 - 1000000)

    def test_paid_card_request_keeps_its_channel_until_payment_is_cancelled(self):
        rid = self.card_request()
        self.assertEqual(self.card_pay(rid).status_code, 200)
        body = dict(self.request_body('1000000', purpose='Оплата хостинга корпоративной картой', account=self.acc),
                    version=self.version_of(rid), reason='Меняем канал оплаты на банковский')
        changed = self.client.put(f'/api/requests/{rid}', headers=self.h, json=body)
        self.assertEqual(changed.status_code, 409, changed.text)
        finance = self.stage_user('finance')
        removed = self.post(f'/api/requests/{rid}/delete', {'version': self.version_of(rid), 'reason': 'Удаляем оплаченную заявку'}, *finance)
        self.assertEqual(removed.status_code, 409, removed.text)
        self.assertEqual(removed.json()['detail'], 'Оплату корпоративной картой сначала отменяют в карточке заявки, затем заявку можно удалить.')
        closed = self.post(f'/api/requests/{rid}/decision', {'action': 'close', 'note': 'Оплата больше не требуется'})
        self.assertEqual(closed.status_code, 409, closed.text)
        row = self.row(rid)
        self.assertEqual((row['status'], row['account_id']), ('paid', self.card))
        self.assertEqual((self.plan_of(rid).state, self.plan_of(rid).card_account_id), ('paid', self.card))
        # После отмены оплаты заявку снова можно снять.
        self.assertEqual(self.card_cancel(rid).status_code, 200)
        removed = self.post(f'/api/requests/{rid}/delete', {'version': self.version_of(rid), 'reason': 'Удаляем заявку после отмены оплаты'}, *finance)
        self.assertEqual(removed.status_code, 200, removed.text)

    def test_closing_documents_after_card_payment_keep_approvals(self):
        rid = self.card_request()
        self.assertEqual(self.card_pay(rid).status_code, 200)
        before = self.row(rid)
        author = self.upload(rid, 'other', name='receipt.pdf')
        self.assertEqual(author.status_code, 200, author.text)
        self.assertEqual((author.json()['approval_reset'], author.json()['status']), (False, 'paid'))
        after = self.row(rid)
        self.assertEqual((after['status'], after['last_editor_id'], after['checked_by'], after['finance_approved_by'], after['approved_by']),
                         ('paid', before['last_editor_id'], before['checked_by'], before['finance_approved_by'], before['approved_by']))
        self.assertGreater(after['version'], before['version'])
        required = self.upload(rid, 'internal', name='indent.pdf')
        self.assertEqual(required.status_code, 409, required.text)
        self.assertEqual(required.json()['detail'], 'После оплаты картой прикладываются только прочие (закрывающие) документы.')
        payer = self.payer_client()
        self.assertIn('documents', payer[0].get(f'/api/requests/{rid}', headers=payer[1]).json()['actions'])
        accountant = self.upload(rid, 'other', client=payer[0], headers=payer[1], name='act.pdf')
        self.assertEqual(accountant.status_code, 200, accountant.text)
        stranger = self.make_user('employee', 'stranger')
        self.addCleanup(stranger[0].close)
        foreign = self.upload(rid, 'other', client=stranger[0], headers=stranger[1], name='foreign.pdf')
        self.assertEqual(foreign.status_code, 403, foreign.text)
        history = [h['action'] for h in self.history(rid)]
        self.assertEqual(history.count('Добавлен закрывающий документ'), 2)
        self.assertEqual(self.row(rid)['documents']['other'], 2)

    def test_card_draft_can_be_closed_and_its_plan_removed(self):
        rid = self.card_request(submit=False)
        closed = self.post(f'/api/requests/{rid}/decision', {'action': 'close', 'note': 'Оплата больше не требуется'})
        self.assertEqual(closed.status_code, 200, closed.text)
        with unit() as s:
            self.assertIsNone(s.get(PaymentRequest, rid))
            self.assertEqual(s.scalar(select(func.count()).select_from(CardPayment)), 0)

    # ---------------------------------------------------------------- валютная заявка и конвертация
    def fx_setup(self, uzs='200000000.00'):
        self.uzs = self.account('Сумовой расчётный счёт', 'bank', 'UZS', uzs)
        self.usd = self.account('Валютный счёт USD', 'bank', 'USD', '0.00')
        self.fx_fee = self.fee_category('Комиссия банка за конвертацию')

    def fx_request(self, n='5000', client=None, submit=True, account=None):
        body = self.request_body(n, purpose='Оплата инвойса INV-77 нерезиденту', account=account or self.usd, counterparty='Supplier GmbH')
        response = self.post('/api/requests', body, *(client or ()))
        self.assertEqual(response.status_code, 200, response.text)
        rid = response.json()['id']
        if submit:
            self.approved(rid, ('internal', 'contract'), client)
        return rid

    def convert(self, rid, client=None, **body):
        """«Конвертация» в карточке заявки: по умолчанию 64 000 000 сумов по курсу 12 800 = 5 000 USD сегодня."""
        payload = {'request_version': self.version_of(rid), 'date': self.date, 'from_account_id': self.uzs,
                   'uzs_amount': '64000000.00', 'rate': '12 800', **body}
        return self.post(f'/api/treasury/requests/{rid}/conversions', payload, *(client or self.payer_client()))

    def converted(self, rid, client=None, **body):
        response = self.convert(rid, client, **body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['kind'], 'fx')
        return response.json()['fx']

    def cancel(self, rid, conversion, client=None, reason='Ошибочно внесённая конвертация', version=None):
        return self.post(f"/api/treasury/requests/{rid}/conversions/{conversion['id']}/cancel",
                         {'version': version or conversion['version'], 'reason': reason}, *(client or self.stage_user('finance')))

    def legs(self, conversion_id):
        """Операции конвертации: продажа сумов, покупка валюты и комиссия (если была)."""
        with unit() as s:
            row = s.get(FxConversion, conversion_id)
            return tuple(s.get(Ledger, x) if x else None for x in (row.sell_ledger_id, row.buy_ledger_id, row.fee_ledger_id))

    def state_of(self, conversion_id):
        with unit() as s:
            return s.get(FxConversion, conversion_id).state

    def pay_fx(self, rid, value='5000', reference='SWIFT-1', client=None):
        """Обычный «Факт оплаты» валютной заявки с её валютного счёта."""
        return self.post('/api/ledger', {'account_id': self.usd, 'category_id': self.cat, 'kind': 'out', 'amount': value, 'date': self.date,
                                         'reference': reference, 'note': 'Оплата инвойса поставщику', 'request_id': rid},
                         *(client or self.payer_client()))

    def storno(self, ledger_id, client=None, reason='Сторно ошибочной конвертации'):
        return self.post(f'/api/ledger/{ledger_id}/reverse', {'reason': reason}, *(client or self.stage_user('finance')))

    def ledger_rows(self):
        return {r['id']: r for r in self.client.get('/api/ledger', headers=self.h).json()}

    def test_conversion_buys_currency_on_the_request_account(self):
        self.fx_setup()
        rid = self.fx_request('5000')
        view = self.treasury(rid, self.payer_client())
        fx = view['fx']
        self.assertEqual((view['kind'], fx['currency'], fx['account_id'], fx['amount'], fx['bought'], fx['missing'], fx['conversions']),
                         ('fx', 'USD', self.usd, '5000.00', '0.00', '5000.00', []))
        self.assertEqual((fx['can_convert'], fx['convert_after_approval'], fx['can_cancel']), (True, False, False))
        version = self.version_of(rid)
        response = self.convert(rid, fee_amount='50000', fee_category_id=self.fx_fee, reference='FX-DEAL-1', note='Покупка валюты под инвойс')
        self.assertEqual(response.status_code, 200, response.text)
        fx = response.json()['fx']
        self.assertEqual((fx['bought'], fx['missing']), ('5000.00', '0.00'))
        [conversion] = fx['conversions']
        cid = conversion['id']
        expected = {'date': self.date, 'state': 'done', 'from_account': 'Сумовой расчётный счёт', 'to_account': 'Валютный счёт USD',
                    'currency': 'USD', 'currency_amount': '5000.00', 'uzs_amount': '64000000.00', 'rate': '12800.00',
                    'fee_amount': '50000.00', 'reference': 'FX-DEAL-1', 'request_id': rid, 'number': self.row(rid)['number']}
        self.assertEqual({k: conversion[k] for k in expected}, expected)
        self.assertIsInstance(conversion['version'], int)
        with unit() as s:
            row = s.get(FxConversion, cid)
            self.assertEqual((row.company_id, row.request_id, str(row.date), row.from_account_id, row.to_account_id, row.uzs_amount,
                              row.rate, row.currency_amount, row.fee_amount, row.fee_category_id, row.reference, row.note, row.state,
                              row.created_by),
                             (self.company, rid, self.date, self.uzs, self.usd, 6400000000, '12800.00', 500000, 5000000, self.fx_fee,
                              'FX-DEAL-1', 'Покупка валюты под инвойс', 'done', self.user_id('payer')))
            sold, bought = s.get(Category, s.get(Ledger, row.sell_ledger_id).category_id), s.get(Category, s.get(Ledger, row.buy_ledger_id).category_id)
            self.assertEqual((sold.name, sold.type, sold.activity), ('Конвертация валюты: продажа сумов', 'outcome', 'conversion'))
            self.assertEqual((bought.name, bought.type, bought.activity), ('Конвертация валюты: покупка валюты', 'income', 'conversion'))
            sold_id, bought_id = sold.id, bought.id
            # Документы версии 2.37 больше не создаются: ни блочного счёта, ни частичной оплаты.
            self.assertEqual(s.scalar(select(func.count()).select_from(CurrencyConversion)), 0)
            self.assertEqual(s.scalar(select(func.count()).select_from(PaymentSplit)), 0)
            self.assertIsNone(s.scalar(select(Account.id).where(Account.kind == 'block')))
        sell, buy, fee = self.legs(cid)
        self.assertEqual([(e.account_id, e.kind, e.amount, e.category_id, e.reference, str(e.date), e.request_id) for e in (sell, buy, fee)],
                         [(self.uzs, 'out', 6400000000, sold_id, f'CONV-{cid}-UZS', self.date, None),
                          (self.usd, 'in', 500000, bought_id, f'CONV-{cid}-USD', self.date, None),
                          (self.uzs, 'out', 5000000, self.fx_fee, f'CONV-{cid}-FEE', self.date, None)])
        self.assertEqual((sell.counterparty, buy.counterparty, fee.counterparty),
                         ('Конвертация валюты', 'Конвертация валюты', 'Комиссия банка за конвертацию'))
        self.assertIn('по курсу 12800.00', sell.note)
        self.assertIn('документ банка FX-DEAL-1', sell.note)
        self.assertEqual(self.balance(self.uzs), 20000000000 - 6400000000 - 5000000)
        self.assertEqual(self.balance(self.usd), 500000)
        # Заявка остаётся утверждённой и ждёт обычного «Факт оплаты», но получает новую версию:
        # повтор той же формы (потерянный ответ, двойной клик, вторая вкладка) вторую конвертацию не проводит.
        self.assertEqual(self.row(rid)['status'], 'approved')
        self.assertGreater(self.version_of(rid), version)
        self.assertEqual(response.json()['version'], self.version_of(rid))
        replay = self.convert(rid, request_version=version)
        self.assertEqual(replay.status_code, 409, replay.text)
        self.assertEqual(replay.json()['detail'], 'Заявка изменилась. Обновите карточку.')
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(FxConversion)), 1)
        self.assertEqual((self.balance(self.uzs), self.balance(self.usd)), (20000000000 - 6400000000 - 5000000, 500000))
        entry = next(h for h in self.history(rid) if h['action'] == 'Получена валюта по конвертации')
        self.assertIn('FX-DEAL-1', entry['detail'])
        self.assertIn('12800.00', entry['detail'])

    def test_currency_request_is_paid_by_ordinary_payment_after_conversion(self):
        self.fx_setup()
        rid = self.fx_request('5000')
        early = self.pay_fx(rid)
        self.assertEqual(early.status_code, 409, early.text)
        self.assertTrue(early.json()['detail'].startswith('Недостаточно фактических средств'), early.text)
        fx = self.converted(rid)
        conversion = fx['conversions'][0]
        paid = self.pay_fx(rid)
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertEqual(self.row(rid)['status'], 'paid')
        self.assertEqual(self.balance(self.usd), 0)
        with unit() as s:
            payment = s.get(Ledger, paid.json()['id'])
            self.assertEqual((payment.account_id, payment.kind, payment.amount, payment.request_id, payment.category_id),
                             (self.usd, 'out', 500000, rid, self.cat))
        view = self.treasury(rid)
        self.assertEqual((view['status'], view['fx']['bought'], view['fx']['missing'], view['fx']['can_convert']),
                         ('paid', '5000.00', '0.00', False))
        late = self.convert(rid, uzs_amount='12800000.00')
        self.assertEqual(late.status_code, 409, late.text)
        self.assertEqual(late.json()['detail'], 'Валюту покупают под утверждённую заявку, прошедшую все этапы согласования.')
        # Валюта уже ушла поставщику: отмена конвертации увела бы валютный счёт в минус.
        refused = self.cancel(rid, conversion)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertTrue(refused.json()['detail'].startswith('Недостаточно средств на счёте «Валютный счёт USD»'), refused.text)
        storno = self.storno(self.legs(conversion['id'])[1].id)
        self.assertEqual(storno.status_code, 409, storno.text)
        self.assertEqual(self.state_of(conversion['id']), 'done')
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger).where(Ledger.reversal_of.is_not(None))), 0)
        self.assertEqual((self.balance(self.uzs), self.balance(self.usd)), (20000000000 - 6400000000, 0))

    def test_rate_formats_manual_currency_and_purchase_in_parts(self):
        self.fx_setup()
        rid = self.fx_request('5000')
        # Курс с неразрывным пробелом и запятой: 25 701 000 / 12 850,50 = 2 000 USD.
        fx = self.converted(rid, uzs_amount='25701000.00', rate='12 850,50')
        self.assertEqual((fx['bought'], fx['missing'], fx['conversions'][0]['rate'], fx['conversions'][0]['currency_amount']),
                         ('2000.00', '3000.00', '12850.50', '2000.00'))
        # Банк зачислил сумму сам: без курса он показывается расчётным.
        fx = self.converted(rid, uzs_amount='25560000.00', rate='', currency_amount='2000')
        self.assertEqual((fx['bought'], fx['missing'], fx['conversions'][1]['rate'], fx['conversions'][1]['currency_amount']),
                         ('4000.00', '1000.00', '12780.00', '2000.00'))
        # Больше нужного купить можно; половина цента округляется вверх: 64 000 064 / 12 800 = 5 000,005.
        fx = self.converted(rid, uzs_amount='64000064.00', rate='12 800')
        self.assertEqual((fx['bought'], fx['missing']), ('9000.01', '0.00'))
        self.assertEqual([c['currency_amount'] for c in fx['conversions']], ['2000.00', '2000.00', '5000.01'])
        self.assertEqual(len({c['id'] for c in fx['conversions']}), 3)
        self.assertEqual(self.balance(self.usd), 900001)
        self.assertEqual(self.balance(self.uzs), 20000000000 - 2570100000 - 2556000000 - 6400006400)
        # Курс и вписанная вручную другая зачисленная сумма: в документе курс расчётный, без противоречия суммам.
        fx = self.converted(rid, uzs_amount='1280000.00', rate='12 800', currency_amount='99')
        self.assertEqual((fx['conversions'][3]['rate'], fx['conversions'][3]['currency_amount']), ('12929.2929', '99.00'))
        # Опечатка в «Придёт» при указанном курсе (лишние нули) не проводится: расхождение больше 2%.
        typo = self.convert(rid, uzs_amount='1280000.00', rate='12 800', currency_amount='1000')
        self.assertEqual(typo.status_code, 422, typo.text)
        self.assertIn('больше чем на 2%', typo.json()['detail'])
        # Курс «12,800» (запятая перед тремя цифрами) неоднозначен и не читается как 12,8.
        ambiguous = self.convert(rid, uzs_amount='1280000.00', rate='12,800')
        self.assertEqual(ambiguous.status_code, 422, ambiguous.text)
        self.assertIn('неоднозначен', ambiguous.json()['detail'])
        # Покупка больше двух сумм заявки (5 000 USD) — ошибка в курсе или сумме.
        too_much = self.convert(rid, uzs_amount='128000000.00', rate='12 800')
        self.assertEqual(too_much.status_code, 422, too_much.text)
        self.assertIn('больше двух сумм заявки', too_much.json()['detail'])
        # Та же сумма, что и по курсу, сохраняет введённый курс.
        fx = self.converted(rid, uzs_amount='1280000.00', rate='12 800', currency_amount='100.00')
        self.assertEqual((fx['conversions'][4]['rate'], fx['conversions'][4]['currency_amount']), ('12800.00', '100.00'))
        with unit() as s:
            # Служебные статьи создаются один раз и переиспользуются.
            self.assertEqual(sorted(c.type for c in s.scalars(select(Category).where(Category.activity == 'conversion'))), ['income', 'outcome'])
            # Без комиссии отдельной операции комиссии нет.
            self.assertTrue(all(c.fee_ledger_id is None and c.fee_amount == 0 for c in s.scalars(select(FxConversion))))

    def test_conversion_input_refusals_leave_accounts_untouched(self):
        self.fx_setup()
        rid = self.fx_request('5000')
        card = self.account('Корп. карта •• 5120', 'card', 'UZS', '90000000.00')
        cash = self.account('Касса офиса', 'cash', 'UZS', '90000000.00')
        spare = self.account('Валютный счёт USD (резервный)', 'bank', 'USD', '10000.00')
        cid = next(c['id'] for c in self.client.get('/api/companies').json()['companies'] if c['code'] == 'ZUMA')
        foreign = self.post('/api/accounts', {'name': 'Сумовой счёт другой компании', 'kind': 'bank', 'currency': 'UZS',
                                              'opening': '90000000.00', 'opening_date': self.date}, headers={**self.h, 'X-Company-ID': str(cid)})
        self.assertEqual(foreign.status_code, 200, foreign.text)
        income, system = self.income_category(), self.system_category()
        version = self.version_of(rid)
        source = 'Списывать сумы на конвертацию можно с сумового банковского счёта.'
        fee_category = 'Для комиссии банка выберите расходную статью.'
        cases = (
            ({'from_account_id': self.usd}, 422, source),
            ({'from_account_id': spare}, 422, source),
            ({'from_account_id': card}, 422, source),
            ({'from_account_id': cash}, 422, source),
            ({'from_account_id': foreign.json()['id']}, 404, 'Запись не найдена'),
            ({'date': str(today() + timedelta(days=1))}, 422, 'Конвертацию вносят фактической датой банка, без будущей даты.'),
            ({'date': str(today() - timedelta(days=11))}, 422, 'Дата раньше начала учёта одного из счетов.'),
            ({'rate': '', 'currency_amount': ''}, 422, 'Укажите курс или сколько валюты пришло.'),
            ({'rate': '0'}, 422, RATE_ERROR),
            ({'rate': '-12800'}, 422, RATE_ERROR),
            ({'rate': 'двенадцать тысяч'}, 422, RATE_ERROR),
            ({'rate': '12800.12345'}, 422, RATE_ERROR),
            ({'rate': '10000001'}, 422, RATE_ERROR),
            ({'uzs_amount': '0.01'}, 422, 'По этому курсу валюты получается ноль. Проверьте курс.'),
            ({'uzs_amount': '0'}, 422, AMOUNT_ERROR),
            ({'uzs_amount': '64 000 000'}, 422, AMOUNT_ERROR),
            ({'rate': '', 'currency_amount': '0'}, 422, AMOUNT_ERROR),
            ({'fee_amount': '-5', 'fee_category_id': self.fx_fee}, 422, AMOUNT_ERROR),
            ({'fee_amount': '50000'}, 422, fee_category),
            ({'fee_amount': '50000', 'fee_category_id': income}, 422, fee_category),
            ({'fee_amount': '50000', 'fee_category_id': system}, 422, fee_category),
            ({'request_version': version - 1}, 409, 'Заявка изменилась. Обновите карточку.'),
            ({'from_account_id': self.acc}, 409, 'Недостаточно доступных средств на счёте «Test bank»'),
        )
        for changes, status, message in cases:
            with self.subTest(changes=changes):
                response = self.convert(rid, **changes)
                self.assertEqual(response.status_code, status, response.text)
                self.assertIn(message, response.json()['detail'])
        # Счёт зачисления задаёт сама заявка: другой счёт в запросе не принимается.
        forced = self.convert(rid, to_account_id=spare)
        self.assertEqual(forced.status_code, 422, forced.text)
        # Жёсткий лимит статьи комиссии банка блокирует конвертацию с комиссией.
        budget = self.post('/api/budgets', {'category_id': self.fx_fee, 'month': self.month, 'currency': 'UZS', 'amount': '10',
                                            'mode': 'hard', 'reason': 'Жёсткий лимит банковских комиссий', 'source': 'test'})
        self.assertEqual(budget.status_code, 200, budget.text)
        limited = self.convert(rid, fee_amount='50000', fee_category_id=self.fx_fee)
        self.assertEqual(limited.status_code, 409, limited.text)
        self.assertEqual(limited.json()['detail'], 'Жёсткий лимит статьи комиссии превышен. Сначала пересмотрите бюджет.')
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(FxConversion)), 0)
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger)), 0)
        self.assertEqual((self.balance(self.uzs), self.balance(self.usd), self.treasury(rid)['fx']['bought']), (20000000000, 0, '0.00'))

    def test_conversion_only_inside_an_approved_currency_bank_request(self):
        self.fx_setup()
        finance = self.stage_user('finance')
        rid = self.fx_request('5000', submit=False)
        status = 'Валюту покупают под утверждённую заявку, прошедшую все этапы согласования.'
        draft = self.convert(rid, client=finance)
        self.assertEqual(draft.status_code, 409, draft.text)
        self.assertEqual(draft.json()['detail'], status)
        fx = self.treasury(rid, finance)['fx']
        self.assertEqual((fx['missing'], fx['can_convert'], fx['convert_after_approval']), ('5000.00', False, True))
        # Сумовая банковская заявка и заявка по корпоративной карте валюту не покупают.
        card = self.account('Корп. карта •• 5120', 'card', 'UZS', '1000000.00')
        for account, kind in ((self.uzs, None), (card, 'card')):
            other = self.post('/api/requests', self.request_body('1000', account=account))
            self.assertEqual(other.status_code, 200, other.text)
            refused = self.convert(other.json()['id'], client=finance)
            self.assertEqual(refused.status_code, 409, refused.text)
            self.assertEqual(refused.json()['detail'], 'Конвертация проводится только в валютной банковской заявке.')
            view = self.treasury(other.json()['id'])
            self.assertEqual(view['kind'], kind)
            self.assertNotIn('fx', view)
        # На согласовании бухгалтер видит, что конвертация станет доступна после утверждения.
        self.submitted(rid, ('internal', 'contract'))
        payer = self.payer_client()
        fx = self.treasury(rid, payer)['fx']
        self.assertEqual((fx['can_convert'], fx['convert_after_approval']), (False, True))
        pending = self.convert(rid)
        self.assertEqual(pending.status_code, 409, pending.text)
        self.assertEqual(pending.json()['detail'], status)
        self.assertEqual(self.approve(rid).status_code, 200)
        fx = self.treasury(rid, payer)['fx']
        self.assertEqual((fx['can_convert'], fx['convert_after_approval']), (True, False))
        self.assertEqual(self.converted(rid)['bought'], '5000.00')
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(FxConversion)), 1)

    def test_conversion_rights_follow_role_and_section_access(self):
        self.fx_setup()
        employee = self.make_user('employee', 'requester')
        self.addCleanup(employee[0].close)
        rid = self.fx_request('5000', client=employee)
        own = self.convert(rid, client=employee, uzs_amount='12800000.00')
        self.assertEqual(own.status_code, 403, own.text)
        self.assertEqual(own.json()['detail'], 'Конвертацию проводит расчётный бухгалтер, финансовый директор или директор.')
        self.assertFalse(self.treasury(rid, employee)['fx']['can_convert'])
        # Бухгалтер, у которого «Операции» или «Заявки» открыты только для просмотра, конвертацию не вносит.
        for name, sections, message in (('fx_ledger_view', {'ledger': 'view'}, 'Конвертацию проводит'),
                                        ('fx_requests_view', {'requests': 'view'}, 'Для этого раздела доступен только просмотр.')):
            with self.subTest(sections=sections):
                self.make_user('accountant', name)[0].close()
                saved = self.client.put(f'/api/admin/users/{self.user_id(name)}/sections', headers=self.h, json={
                    'company_id': self.company, 'version': 0, 'sections': sections, 'reason': 'Explicit owner approved module policy'})
                self.assertEqual(saved.status_code, 200, saved.text)
                accountant = self.relogin(name)
                self.addCleanup(accountant[0].close)
                self.assertFalse(self.treasury(rid, accountant)['fx']['can_convert'])
                response = self.convert(rid, client=accountant, uzs_amount='12800000.00')
                self.assertEqual(response.status_code, 403, response.text)
                self.assertIn(message, response.json()['detail'])
        # Право вести операции (write) само по себе конвертацию не даёт: оператор её не вносит.
        operator = self.make_user('operator', 'fx_operator')
        self.addCleanup(operator[0].close)
        self.assertFalse(self.treasury(rid, operator)['fx']['can_convert'])
        self.assertEqual(self.convert(rid, client=operator, uzs_amount='12800000.00').status_code, 403)
        self.assertEqual(self.treasury(rid)['fx']['conversions'], [])
        # Конвертацию вносят расчётный бухгалтер, финансовый директор, директор и администратор.
        for who in (self.payer_client(), self.stage_user('finance'), self.stage_user('director'), (self.client, self.h)):
            self.assertTrue(self.treasury(rid, who)['fx']['can_convert'])
            self.converted(rid, client=who, uzs_amount='12800000.00')
        fx = self.treasury(rid)['fx']
        self.assertEqual((fx['bought'], fx['missing'], len(fx['conversions'])), ('4000.00', '1000.00', 4))
        with unit() as s:
            self.assertEqual({c.created_by for c in s.scalars(select(FxConversion))},
                             {self.user_id(name) for name in ('payer', 'reviewer', 'chief', 'admin')})

    def test_requester_sees_bought_currency_without_conversion_details(self):
        self.fx_setup()
        employee = self.make_user('employee', 'requester')
        self.addCleanup(employee[0].close)
        rid = self.fx_request('5000', client=employee)
        fx = self.converted(rid, fee_amount='50000', fee_category_id=self.fx_fee, reference='FX-SECRET-1')
        conversion = fx['conversions'][0]
        hidden = {'uzs_amount': None, 'rate': None, 'fee_amount': None, 'reference': ''}
        own = self.treasury(rid, employee)['fx']
        self.assertEqual((own['bought'], own['missing'], own['can_convert'], own['can_cancel']), ('5000.00', '0.00', False, False))
        self.assertEqual({k: own['conversions'][0][k] for k in ('date', 'currency_amount', *hidden)},
                         {'date': self.date, 'currency_amount': '5000.00', **hidden})
        # Разовый доступ к разделу заявок не открывает кассиру курсы, суммы в сумах и номера документов.
        self.make_user('cashier', 'cash_desk')[0].close()
        saved = self.client.put(f"/api/admin/users/{self.user_id('cash_desk')}/sections", headers=self.h, json={
            'company_id': self.company, 'version': 0, 'sections': {'requests': 'view'}, 'reason': 'Explicit owner approved module policy'})
        self.assertEqual(saved.status_code, 200, saved.text)
        cashier = self.relogin('cash_desk')
        self.addCleanup(cashier[0].close)
        seen = self.treasury(rid, cashier)['fx']['conversions'][0]
        self.assertEqual({k: seen[k] for k in hidden}, hidden)
        self.assertNotIn('FX-SECRET-1', str(self.history(rid, cashier)))
        self.assertEqual(self.cancel(rid, conversion, reason='Банк отменил сделку по конвертации').status_code, 200)
        history = self.history(rid, employee)
        steps = [h for h in history if h['action'] in ('Получена валюта по конвертации', 'Отменена конвертация')]
        self.assertEqual([h['action'] for h in steps], ['Получена валюта по конвертации', 'Отменена конвертация'])
        self.assertTrue(all(h['detail'] == '' for h in steps))
        self.assertNotIn('FX-SECRET-1', str(history))
        self.assertFalse([h['action'] for h in history if '64000000.00' in h['detail'] or '12800.00' in h['detail']])
        # Финансовое руководство видит подробности конвертации и её отмены.
        details = {h['action']: h['detail'] for h in self.history(rid)}
        self.assertIn('FX-SECRET-1', details['Получена валюта по конвертации'])
        self.assertIn('Банк отменил сделку по конвертации', details['Отменена конвертация'])

    def test_conversion_respects_uzs_reserved_for_approved_requests(self):
        self.fx_setup()
        rid = self.fx_request('5000')
        uzs_request = self.post('/api/requests', self.request_body('150000000', purpose='Оплата поставщику сырья в сумах', account=self.uzs))
        self.assertEqual(uzs_request.status_code, 200, uzs_request.text)
        self.approved(uzs_request.json()['id'], ('internal', 'contract'))
        reserved = self.convert(rid)
        self.assertEqual(reserved.status_code, 409, reserved.text)
        self.assertTrue(reserved.json()['detail'].startswith('Недостаточно доступных средств на счёте «Сумовой расчётный счёт»'), reserved.text)
        self.assertIn('резерв утверждённых заявок 150000000.00', reserved.json()['detail'])
        # Свободные 50 000 000 сумов покрывают конвертацию вместе с комиссией банка.
        fx = self.converted(rid, uzs_amount='49950000.00', fee_amount='50000', fee_category_id=self.fx_fee)
        self.assertEqual((fx['bought'], fx['missing']), ('3902.34', '1097.66'))
        more = self.convert(rid, uzs_amount='12800.00')
        self.assertEqual(more.status_code, 409, more.text)
        self.assertEqual((self.balance(self.uzs), self.balance(self.usd)), (15000000000, 390234))

    def test_bank_document_of_conversion_is_counted_once(self):
        self.fx_setup()
        rid = self.fx_request('5000')
        self.converted(rid, uzs_amount='12800000.00', reference='FX-DEAL-1')
        repeated = self.convert(rid, uzs_amount='12800000.00', reference='FX-DEAL-1')
        self.assertEqual(repeated.status_code, 409, repeated.text)
        self.assertEqual(repeated.json()['detail'], 'Этот банковский документ уже учтён конвертацией. Повторный денежный факт заблокирован.')
        manual = self.post('/api/ledger', {'account_id': self.usd, 'category_id': self.income_category(), 'kind': 'in', 'amount': '1000',
                                           'date': self.date, 'reference': 'FX-DEAL-1', 'note': 'Поступление по тому же документу банка'})
        self.assertEqual(manual.status_code, 409, manual.text)
        self.assertEqual(manual.json()['detail'], 'Этот банковский документ уже учтён конвертацией. Повторный денежный факт заблокирован.')
        # Документ уже в журнале: конвертация с тем же номером в тот же день не проводится.
        expense = self.post('/api/ledger', {'account_id': self.uzs, 'category_id': self.cat, 'kind': 'out', 'amount': '100',
                                            'date': self.date, 'reference': 'PP-55', 'note': 'Расход по банковской выписке'})
        self.assertEqual(expense.status_code, 200, expense.text)
        after = self.convert(rid, uzs_amount='12800000.00', reference='PP-55')
        self.assertEqual(after.status_code, 409, after.text)
        self.assertEqual(after.json()['detail'], 'Этот банковский документ уже учтён. Повторный денежный факт заблокирован.')
        # Номер сверяется по счетам и дате: в другой день это другой документ банка.
        fx = self.converted(rid, uzs_amount='12800000.00', reference='FX-DEAL-1', date=str(today() - timedelta(days=1)))
        self.assertEqual((fx['bought'], [c['reference'] for c in fx['conversions']]), ('2000.00', ['FX-DEAL-1', 'FX-DEAL-1']))
        self.assertEqual(self.balance(self.usd), 200000)

    def test_bank_statement_lines_link_to_conversion_legs_without_new_operations(self):
        """Строку выписки о списании сумов связывают с продажей сумов, строку зачисления валюты — с покупкой валюты."""
        from app.bank_statement_models import BankStatementBatch, BankStatementLine
        from app.db import now
        self.fx_setup()
        rid = self.fx_request('5000')
        conversion = self.converted(rid, fee_amount='50000', fee_category_id=self.fx_fee, reference='PP-77')['conversions'][0]
        sell, buy, fee = self.legs(conversion['id'])
        day = date.fromisoformat(self.date)
        with unit(True) as s:
            admin = s.scalar(select(User).where(User.username == 'admin'))
            lines = {}
            for key, account, currency, number, direction, value in (('uzs', self.uzs, 'UZS', '20208000000000000001', 'out', sell.amount),
                                                                    ('usd', self.usd, 'USD', '20208840000000000002', 'in', buy.amount)):
                batch = BankStatementBatch(company_id=self.company, account_id=account, created_by=admin.id, filename='synthetic.xls',
                    sha256=key[0] * 64, account_number=number, owner_name='Synthetic Company', owner_inn='300000001', currency=currency,
                    period_from=day, period_to=day, opening=0, closing=0, debit_total=0, credit_total=0, balance_matches=True,
                    declared_totals_match=True, source_ready=True, status='committed', committed_at=now())
                s.add(batch)
                s.flush()
                line = BankStatementLine(company_id=self.company, batch_id=batch.id, account_id=account, line=1, date=day,
                    direction=direction, amount=value, document_number='PP-77', correspondent_mfo='00014',
                    correspondent_account='20208000900000000003', correspondent_name='Synthetic bank conversion desk',
                    correspondent_inn='300000002', purpose='Покупка иностранной валюты', fingerprint=key[0] * 63 + '1',
                    occurrence=1, status='review', reason='', include_in_daily=True, uncertain=False)
                s.add(line)
                s.flush()
                lines[key] = line.id
            ledger_count = s.scalar(select(func.count()).select_from(Ledger))
        for key, expected, source, target in (('uzs', sell.id, 'Сумовой расчётный счёт', 'Валютный счёт USD'),
                                              ('usd', buy.id, 'Сумовой расчётный счёт', 'Валютный счёт USD')):
            found = self.client.get(f"/api/bank-statements/lines/{lines[key]}/transfer-candidates", headers=self.h)
            self.assertEqual(found.status_code, 200, found.text)
            items = found.json()['items']
            self.assertEqual([i['ledger_id'] for i in items], [expected])
            self.assertEqual((items[0]['from_account'], items[0]['to_account'], items[0]['counterparty_account_confirmed']),
                             (source, target, False))
            linked = self.client.post(f"/api/bank-statements/lines/{lines[key]}/transfer-link", headers=self.h, json={
                'ledger_id': expected, 'token': items[0]['token'], 'reason': 'Сверено с выпиской банка по конвертации', 'confirm': True})
            self.assertEqual(linked.status_code, 200, linked.text)
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger)), ledger_count)
            self.assertEqual({(s.get(BankStatementLine, i).status, s.get(BankStatementLine, i).ledger_id) for i in lines.values()},
                             {('manual_transfer_match', sell.id), ('manual_transfer_match', buy.id)})
        # Комиссия и отменённая конвертация связью перевода не предлагаются.
        self.assertIsNotNone(fee)
        # Отмена конвертации снова требует сверки обеих выписок, как обычное «Сторно» связанной операции.
        from app.bank_statement_guard import unreconciled_statements
        with unit() as s:
            before = {a: len(unreconciled_statements(s, s.get(Account, a))) for a in (self.uzs, self.usd)}
        cancelled = self.cancel(rid, conversion)
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        with unit() as s:
            after = {a: len(unreconciled_statements(s, s.get(Account, a))) for a in (self.uzs, self.usd)}
        # 2.45.0: в этой искусственной выписке сумового счёта начальный остаток не равен учёту, поэтому её отметка
        # появляется уже при связывании строки; после отмены конвертации отмечены обе выписки.
        self.assertTrue(all(after[a] >= max(before[a], 1) for a in after), (before, after))

    def test_review_guards_rate_floor_overdraft_cancel_and_protected_reversal_delete(self):
        from app.main import ledger_edit_token
        self.fx_setup()
        rid = self.fx_request('5000')
        # «12.800» (точка как разделитель тысяч) читается как 12,8 сума за доллар: курс меньше 100 не принимается.
        low = self.convert(rid, uzs_amount='1920000.00', rate='12.800')
        self.assertEqual(low.status_code, 422, low.text)
        self.assertIn('меньше 100', low.json()['detail'])
        self.assertEqual(self.convert(rid, uzs_amount='0.01', rate='0.0001').status_code, 422)
        # Разрешённый овердрафт не позволяет отменой «вернуть» уже потраченную валюту в минус.
        with unit(True) as s:
            s.get(Account, self.usd).allow_overdraft = True
        conversion = self.converted(rid)['conversions'][0]
        self.assertEqual(self.pay_fx(rid).status_code, 200)
        spent = self.cancel(rid, conversion)
        self.assertEqual(spent.status_code, 409, spent.text)
        self.assertIn('ушёл бы в минус', spent.json()['detail'])
        self.assertEqual(self.state_of(conversion['id']), 'done')
        # Через удаление строки сторно защищённую операцию конвертации не удалить.
        other = self.fx_request('5000')
        second = self.converted(other)['conversions'][0]
        self.assertEqual(self.cancel(other, second).status_code, 200)
        sell = self.legs(second['id'])[0]
        with unit() as s:
            reversal = s.scalar(select(Ledger).where(Ledger.reversal_of == sell.id))
            token = ledger_edit_token(reversal)
        removed = self.client.request('DELETE', f'/api/ledger/{reversal.id}', headers=self.h,
                                      json={'reason': 'Попытка удалить защищённую операцию', 'expected': token})
        self.assertEqual(removed.status_code, 409, removed.text)

    def test_euro_request_buys_euro_on_its_own_account(self):
        self.fx_setup()
        eur = self.account('Валютный счёт EUR', 'bank', 'EUR', '0.00')
        rid = self.fx_request('1000', account=eur)
        fx = self.converted(rid, uzs_amount='13950250.00', rate='13 950,25')
        conversion = fx['conversions'][0]
        self.assertEqual((fx['currency'], fx['account_id'], fx['bought'], fx['missing'], conversion['currency'], conversion['to_account']),
                         ('EUR', eur, '1000.00', '0.00', 'EUR', 'Валютный счёт EUR'))
        sell, buy, fee = self.legs(conversion['id'])
        self.assertEqual((sell.reference, buy.reference, buy.account_id, fee), (f"CONV-{conversion['id']}-UZS", f"CONV-{conversion['id']}-EUR", eur, None))
        self.assertEqual((self.balance(eur), self.balance(self.usd)), (100000, 0))

    def test_conversion_cancel_in_request_card_reverses_every_leg_on_its_date(self):
        self.fx_setup()
        rid = self.fx_request('5000')
        other = self.fx_request('1000', submit=False)
        day = str(today() - timedelta(days=2))
        fx = self.converted(rid, date=day, fee_amount='50000', fee_category_id=self.fx_fee, reference='FX-DEAL-9')
        conversion = fx['conversions'][0]
        self.assertFalse(fx['can_cancel'])
        self.assertTrue(self.treasury(rid, self.stage_user('finance'))['fx']['can_cancel'])
        legs = self.legs(conversion['id'])
        mismatch = 'Конвертация уже отменена или относится к другой заявке. Обновите карточку.'
        for response, status, message in (
                (self.cancel(rid, conversion, client=self.payer_client()), 403,
                 'Ошибочную конвертацию отменяет финансовый директор, директор или администратор.'),
                (self.cancel(rid, conversion, version=conversion['version'] + 1), 409, 'Конвертация изменилась. Обновите карточку.'),
                (self.cancel(other, conversion), 409, mismatch)):
            self.assertEqual(response.status_code, status, response.text)
            self.assertEqual(response.json()['detail'], message)
        self.assertEqual(self.cancel(rid, conversion, reason='Ошибка').status_code, 422)
        self.assertEqual(self.state_of(conversion['id']), 'done')
        cancelled = self.cancel(rid, conversion, reason='Банк отменил сделку по конвертации')
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        fx = cancelled.json()['fx']
        self.assertEqual((fx['bought'], fx['missing'], fx['conversions'], fx['can_cancel']), ('0.00', '5000.00', [], False))
        with unit() as s:
            row = s.get(FxConversion, conversion['id'])
            self.assertEqual((row.state, row.cancel_reason, row.cancelled_by), ('cancelled', 'Банк отменил сделку по конвертации', self.user_id('reviewer')))
            self.assertIsNotNone(row.cancelled_at)
            reversals = {e.reversal_of: e for e in s.scalars(select(Ledger).where(Ledger.reversal_of.in_([leg.id for leg in legs])))}
        self.assertEqual([(reversals[leg.id].account_id, reversals[leg.id].kind, reversals[leg.id].amount, reversals[leg.id].category_id,
                           str(reversals[leg.id].date), reversals[leg.id].note) for leg in legs],
                         [(leg.account_id, 'in' if leg.kind == 'out' else 'out', leg.amount, leg.category_id, day,
                           'Банк отменил сделку по конвертации') for leg in legs])
        self.assertEqual((self.balance(self.uzs), self.balance(self.usd)), (20000000000, 0))
        again = self.cancel(rid, conversion)
        self.assertEqual(again.status_code, 409, again.text)
        self.assertEqual(again.json()['detail'], mismatch)
        self.assertIn('Отменена конвертация', [h['action'] for h in self.history(rid)])
        rows = self.ledger_rows()
        self.assertTrue(all(rows[leg.id]['reversed'] and not rows[leg.id]['can_reverse'] for leg in legs))
        # Отменённый документ банка можно внести заново.
        fx = self.converted(rid, date=day, reference='FX-DEAL-9')
        self.assertEqual((fx['bought'], fx['missing']), ('5000.00', '0.00'))

    def test_ledger_storno_of_any_conversion_leg_cancels_the_whole_conversion(self):
        self.fx_setup()
        rid = self.fx_request('5000')
        first = self.converted(rid, uzs_amount='25600000.00', fee_amount='20000', fee_category_id=self.fx_fee)['conversions'][0]
        second = self.converted(rid, uzs_amount='25600000.00', fee_amount='20000', fee_category_id=self.fx_fee)['conversions'][1]
        first_legs, second_legs = self.legs(first['id']), self.legs(second['id'])
        rows = self.ledger_rows()
        for leg in first_legs + second_legs:
            row = rows[leg.id]
            self.assertEqual((row['can_reverse'], row['cash_funding_protected'], row['can_edit'], row['can_delete']), (True, True, False, False))
        # Отдельно исправить или удалить операцию конвертации нельзя.
        sell = rows[first_legs[0].id]
        body = {key: sell[key] for key in ('account_id', 'to_account_id', 'category_id', 'kind', 'date', 'counterparty', 'reference', 'request_id', 'receipt_id')}
        edited = self.client.put(f"/api/ledger/{sell['id']}", headers=self.h, json={
            **body, 'amount': '25000000', 'note': 'Исправляем сумму продажи', 'expected': sell['edit_token'], 'reason': 'Попытка отдельной правки операции'})
        self.assertEqual(edited.status_code, 409, edited.text)
        self.assertEqual(edited.json()['detail'], PROTECTED)
        deleted = self.client.request('DELETE', f"/api/ledger/{sell['id']}", headers=self.h,
                                      json={'expected': sell['edit_token'], 'reason': 'Попытка удалить операцию конвертации'})
        self.assertEqual(deleted.status_code, 409, deleted.text)
        self.assertEqual(deleted.json()['detail'], PROTECTED)
        # «Сторно» выполняет финансовый директор или директор, а не бухгалтер.
        self.assertEqual(self.storno(first_legs[1].id, client=self.payer_client()).status_code, 403)
        storno = self.storno(first_legs[1].id)
        self.assertEqual(storno.status_code, 200, storno.text)
        with unit() as s:
            self.assertEqual(s.get(Ledger, storno.json()['id']).reversal_of, first_legs[1].id)
            reversed_ids = set(s.scalars(select(Ledger.reversal_of).where(Ledger.reversal_of.is_not(None))))
        self.assertEqual(reversed_ids, {leg.id for leg in first_legs})
        self.assertEqual((self.state_of(first['id']), self.state_of(second['id'])), ('cancelled', 'done'))
        fx = self.treasury(rid)['fx']
        self.assertEqual((fx['bought'], [c['id'] for c in fx['conversions']]), ('2000.00', [second['id']]))
        # «Сторно» комиссии тоже отменяет конвертацию целиком: сумы, валюту и комиссию.
        storno = self.storno(second_legs[2].id)
        self.assertEqual(storno.status_code, 200, storno.text)
        with unit() as s:
            self.assertEqual(s.get(Ledger, storno.json()['id']).reversal_of, second_legs[2].id)
        self.assertEqual(self.state_of(second['id']), 'cancelled')
        self.assertEqual((self.treasury(rid)['fx']['bought'], self.balance(self.uzs), self.balance(self.usd)), ('0.00', 20000000000, 0))
        rows = self.ledger_rows()
        self.assertFalse(any(rows[leg.id]['can_reverse'] for leg in first_legs + second_legs))
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(Audit).where(Audit.action == 'Сторно операции конвертации')), 6)

    def test_request_with_bought_currency_keeps_its_account(self):
        self.fx_setup()
        spare = self.account('Валютный счёт USD (второй)', 'bank', 'USD', '0.00')
        rid = self.fx_request('5000')
        self.converted(rid, uzs_amount='12800000.00')
        returned = self.post(f'/api/requests/{rid}/decision', {'action': 'return', 'note': 'Уточните назначение платежа'}, *self.stage_user('finance'))
        self.assertEqual(returned.status_code, 200, returned.text)
        fx = self.treasury(rid)['fx']
        self.assertEqual((self.row(rid)['status'], fx['bought'], fx['missing'], fx['can_convert']), ('returned', '1000.00', '4000.00', False))

        def edit(account, purpose='Оплата инвойса INV-77 нерезиденту'):
            body = dict(self.request_body('5000', purpose=purpose, account=account, counterparty='Supplier GmbH'),
                        version=self.version_of(rid), reason='Уточнение заявки после возврата')
            return self.client.put(f'/api/requests/{rid}', headers=self.h, json=body)

        for account in (spare, self.uzs):
            moved = edit(account)
            self.assertEqual(moved.status_code, 409, moved.text)
            self.assertEqual(moved.json()['detail'], 'Под заявку уже куплена валюта на её счёт: счёт заявки менять нельзя.')
        self.assertEqual(self.row(rid)['account_id'], self.usd)
        kept = edit(self.usd, 'Оплата инвойса INV-77 нерезиденту, уточнено назначение')
        self.assertEqual(kept.status_code, 200, kept.text)
        self.assertEqual(self.treasury(rid)['fx']['bought'], '1000.00')

    def test_closed_or_deleted_request_keeps_its_conversion_on_the_accounts(self):
        self.fx_setup()
        closed = self.fx_request('5000')
        deleted = self.fx_request('1000')
        first = self.converted(closed)['conversions'][0]
        second = self.converted(deleted, uzs_amount='12800000.00')['conversions'][0]
        # «Закрыть без оплаты» удаляет неоплаченную заявку полностью; конвертация — факт на счетах, связь снимается.
        response = self.post(f'/api/requests/{closed}/decision', {'action': 'close', 'note': 'Поставщик отменил поставку, оплата не нужна'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['permanent'], True)
        response = self.post(f'/api/requests/{deleted}/delete', {'version': self.version_of(deleted), 'reason': 'Дубликат заявки, удаляем'},
                             *self.stage_user('finance'))
        self.assertEqual(response.status_code, 200, response.text)
        with unit() as s:
            self.assertIsNone(s.get(PaymentRequest, closed))
            self.assertEqual(s.get(PaymentRequest, deleted).status, 'deleted')
            rows = {c.id: c for c in s.scalars(select(FxConversion))}
            self.assertEqual((rows[first['id']].state, rows[first['id']].request_id), ('done', None))
            self.assertEqual(rows[second['id']].state, 'done')
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger)), 4)
        self.assertEqual((self.balance(self.uzs), self.balance(self.usd)), (20000000000 - 6400000000 - 1280000000, 600000))
        # Конвертация без заявки по-прежнему отменяется «Сторно» любой её операции.
        storno = self.storno(self.legs(first['id'])[1].id)
        self.assertEqual(storno.status_code, 200, storno.text)
        self.assertEqual(self.state_of(first['id']), 'cancelled')
        self.assertEqual((self.balance(self.uzs), self.balance(self.usd)), (20000000000 - 1280000000, 100000))

    def test_conversion_is_not_income_or_expense_in_reports(self):
        self.fx_setup()
        rid = self.fx_request('5000')
        self.converted(rid, fee_amount='50000', fee_category_id=self.fx_fee)
        usd = self.client.get('/api/dashboard', headers=self.h, params={'currency': 'USD'}).json()
        self.assertEqual((usd['balance'], usd['fact_in'], usd['fact_out']), ('5000.00', '0.00', '0.00'))
        uzs = self.client.get('/api/dashboard', headers=self.h, params={'currency': 'UZS'}).json()
        self.assertEqual((uzs['fact_in'], uzs['fact_out']), ('0.00', '50000.00'))
        month = today().month - 1

        def groups(currency):
            response = self.client.get('/api/report', headers=self.h, params={'year': today().year, 'currency': currency, 'company_id': self.company})
            self.assertEqual(response.status_code, 200, response.text)
            return {g['activity']: g['values'][month] for g in response.json()['groups']}

        # В отчёте каждой валюты конвертация — отдельный раздел, а комиссия банка — обычная выплата.
        self.assertEqual(groups('UZS'), {'operating': '-50000.00', 'investing': '0.00', 'financing': '0.00', 'conversion': '-64000000.00'})
        self.assertEqual(groups('USD'), {'operating': '0.00', 'investing': '0.00', 'financing': '0.00', 'conversion': '5000.00'})
        group = self.client.get('/api/group-report', headers=self.h, params={'company_id': self.company, 'currency': 'USD', 'month': self.month})
        self.assertEqual(group.status_code, 200, group.text)
        self.assertEqual({k: group.json()[k] for k in ('income_day', 'expense_day', 'conversion_day', 'closing')},
                         {'income_day': '0.00', 'expense_day': '0.00', 'conversion_day': '5000.00', 'closing': '5000.00'})
        # Оплата поставщику — обычная выплата по статье заявки.
        self.assertEqual(self.pay_fx(rid).status_code, 200)
        usd = self.client.get('/api/dashboard', headers=self.h, params={'currency': 'USD'}).json()
        self.assertEqual((usd['balance'], usd['fact_in'], usd['fact_out']), ('0.00', '0.00', '5000.00'))
        self.assertEqual(groups('USD'), {'operating': '-5000.00', 'investing': '0.00', 'financing': '0.00', 'conversion': '5000.00'})

    def test_archived_accounts_block_conversion_and_its_cancel(self):
        self.fx_setup()
        rid = self.fx_request('5000')
        self.set_archived(self.uzs)
        source = self.convert(rid)
        self.assertEqual(source.status_code, 409, source.text)
        self.assertEqual(source.json()['detail'], 'Счёт в архиве. Сначала восстановите его.')
        self.set_archived(self.uzs, False)
        conversion = self.converted(rid, uzs_amount='12800000.00')['conversions'][0]
        self.set_archived(self.usd)
        self.assertFalse(self.treasury(rid, self.payer_client())['fx']['can_convert'])
        target = self.convert(rid, uzs_amount='12800000.00')
        self.assertEqual(target.status_code, 409, target.text)
        self.assertEqual(target.json()['detail'], 'Счёт в архиве. Сначала восстановите его.')
        refused = self.cancel(rid, conversion)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(refused.json()['detail'], 'Счёт конвертации в архиве. Сначала восстановите его.')
        self.assertEqual(self.state_of(conversion['id']), 'done')
        self.set_archived(self.usd, False)
        self.assertEqual(self.cancel(rid, conversion).status_code, 200)
        self.assertEqual((self.balance(self.uzs), self.balance(self.usd)), (20000000000, 0))

    # ---------------------------------------------------------------- документы версии 2.37
    def legacy_conversion(self, rid, **fields):
        """Документ конвертации 2.37 в базе: новые такие документы не создаются, прежние читаются."""
        values = dict(company_id=self.company, request_id=rid, source_account_id=self.uzs, target_account_id=self.usd,
                      planned_amount=200000, planned_rate='12800', planned_uzs=2560000000, fee_percent='0.00', planned_fee=0,
                      block_amount=2560000000, fee_category_id=self.fx_fee, created_by=self.user_id('admin'))
        values.update(fields)
        with unit(True) as s:
            conversion = CurrencyConversion(**values)
            s.add(conversion)
            s.flush()
            return conversion.id

    def test_legacy_credited_conversion_counts_as_bought(self):
        self.fx_setup()
        rid = self.fx_request('5000')
        self.legacy_conversion(rid, state='credited', credit_date=today(), credit_reference='KV-LEGACY-1', rate='12800.00',
                               sold_uzs=2560000000, credited_amount=200000, actual_fee=0)
        self.legacy_conversion(rid, state='cancelled', credited_amount=100000)
        fx = self.treasury(rid)['fx']
        self.assertEqual((fx['bought'], fx['missing'], fx['conversions']), ('2000.00', '3000.00', []))
        fx = self.converted(rid, uzs_amount='38400000.00')
        self.assertEqual((fx['bought'], fx['missing'], len(fx['conversions'])), ('5000.00', '0.00', 1))
        # Прежняя зачисленная конвертация сохраняется: полностью заявку не удаляют, её снимают действием «Удалить».
        closed = self.post(f'/api/requests/{rid}/decision', {'action': 'close', 'note': 'Оплата больше не требуется поставщику'})
        self.assertEqual(closed.status_code, 409, closed.text)
        self.assertIn('По заявке учтена конвертация', closed.json()['detail'])
        deleted = self.post(f'/api/requests/{rid}/delete', {'version': self.version_of(rid), 'reason': 'Снимаем заявку после проверки'},
                            *self.stage_user('finance'))
        self.assertEqual(deleted.status_code, 200, deleted.text)
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(CurrencyConversion)), 2)

    def test_legacy_uzs_on_block_account_keep_the_request_open(self):
        self.fx_setup()
        rid = self.fx_request('5000')
        admin = self.user_id('admin')
        with unit(True) as s:
            block = Account(name='Блочный счёт под конвертацию', kind='block', currency='UZS', company_id=self.company, opening=0,
                            opening_date=today() - timedelta(days=10), created_by=admin)
            s.add(block)
            s.flush()
            transfer = Ledger(account_id=self.uzs, to_account_id=block.id, kind='transfer', amount=6400000000, date=today(),
                              reference='PP-LEGACY-1', note='Перевод сумов на блочный счёт по конвертации 2.37', creator_id=admin)
            s.add(transfer)
            s.flush()
            block_id, transfer_id = block.id, transfer.id
        self.legacy_conversion(rid, state='blocked', block_account_id=block_id, block_ledger_id=transfer_id, block_date=today(),
                               block_reference='PP-LEGACY-1', planned_amount=500000, planned_uzs=6400000000, block_amount=6400000000)
        self.assertEqual((self.balance(self.uzs), self.balance(block_id)), (20000000000 - 6400000000, 6400000000))
        fx = self.treasury(rid)['fx']
        self.assertEqual((fx['bought'], fx['missing']), ('0.00', '5000.00'))
        finance = self.stage_user('finance')
        blocked = 'Сумы по заявке находятся на блочном счёте. Сначала учтите зачисление валюты или верните сумы на расчётный счёт.'
        for response in (self.post(f'/api/requests/{rid}/decision', {'action': 'close', 'note': 'Оплата больше не требуется поставщику'}),
                         self.post(f'/api/requests/{rid}/delete', {'version': self.version_of(rid), 'reason': 'Удаляем заявку с сумами на блоке'}, *finance),
                         self.post(f'/api/requests/{rid}/decision', {'action': 'return', 'note': 'Уточните назначение платежа'}, *finance)):
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(response.json()['detail'], blocked)
        self.assertEqual(self.row(rid)['status'], 'approved')
        # Операция прежнего документа защищена от отдельного сторно.
        storno = self.storno(transfer_id)
        self.assertEqual(storno.status_code, 409, storno.text)
        self.assertEqual(storno.json()['detail'], PROTECTED)
        self.assertFalse(self.ledger_rows()[transfer_id]['can_reverse'])
        # Сумы на блочном счёте — актив компании, но не к оплате.
        dashboard = self.client.get('/api/dashboard', headers=self.h, params={'currency': 'UZS'}).json()
        self.assertEqual(dashboard['in_transit_balance'], '64000000.00')

    def test_legacy_payment_part_is_not_removed_separately(self):
        self.fx_setup()
        parent = self.fx_request('5000')
        child = self.fx_request('2000')
        with unit(True) as s:
            s.add(PaymentSplit(company_id=self.company, parent_request_id=parent, child_request_id=child, sequence=1, amount=200000,
                               parent_amount_before=700000, created_by=self.user_id('admin')))
        finance = self.stage_user('finance')
        part = 'Это часть оплаты валютной заявки: её не удаляют и не меняют отдельно.'
        for response in (self.post(f'/api/requests/{child}/delete', {'version': self.version_of(child), 'reason': 'Удаляем часть оплаты'}, *finance),
                         self.post(f'/api/requests/{child}/decision', {'action': 'close', 'note': 'Закрываем часть оплаты отдельно'})):
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(response.json()['detail'], part)
        closed = self.post(f'/api/requests/{parent}/decision', {'action': 'close', 'note': 'Закрываем исходную валютную заявку'})
        self.assertEqual(closed.status_code, 409, closed.text)
        self.assertIn('Заявка связана с частичной оплатой поставщику.', closed.json()['detail'])
        self.assertEqual((self.row(parent)['status'], self.row(child)['status']), ('approved', 'approved'))

    # ---------------------------------------------------------------- прочее
    def test_removed_treasury_section_endpoints_are_gone(self):
        for method, path in (('get', '/api/treasury/card-balance'), ('get', '/api/treasury/card-control'), ('get', '/api/treasury/report'),
                             ('post', '/api/conversions'), ('post', '/api/treasury/card-control/1'),
                             ('post', '/api/treasury/requests/1/supplier-pay'), ('post', '/api/treasury/conversions/1/block')):
            with self.subTest(path=path):
                response = getattr(self.client, method)(path, headers=self.h, **({'json': {}} if method == 'post' else {}))
                self.assertEqual(response.status_code, 404, response.text)

    def test_bot_maps_new_account_kinds_to_supported_values(self):
        from app.bot_api import bot_account_kind
        self.assertEqual(bot_account_kind('card'), {'kind': 'bank', 'source_kind': 'card'})
        self.assertEqual(bot_account_kind('block'), {'kind': 'bank', 'source_kind': 'block'})
        self.assertEqual(bot_account_kind('transit'), {'kind': 'cash', 'source_kind': 'transit'})
        self.assertEqual(bot_account_kind('bank'), {'kind': 'bank'})


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(TreasuryTests(name) for name in TreasuryTests.__dict__ if name.startswith('test_'))


def tearDownModule():
    base.tearDownModule()


if __name__ == '__main__':
    unittest.main()
