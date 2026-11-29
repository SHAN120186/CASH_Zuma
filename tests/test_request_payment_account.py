"""2.40.0: «Сменить банк оплаты» у утверждённой неоплаченной заявки (решения владельца D1, D2).

Компания перешла в новый банк: карточка старого счёта скрыта, а утверждённые заявки остались на нём.
Банк меняется без повторного согласования — только старый банк → действующий банк той же компании и валюты,
меняется только счёт заявки. Все счета, суммы, контрагенты и ИНН вымышлены.
"""
import hashlib
import unittest
from datetime import date, timedelta

from sqlalchemy import func, select

import tests.test_treasury as treasury
from app.bank_statement_models import BankStatementBatch, BankStatementLine
from app.db import Account, Audit, CashFunding, Company, Ledger, PaymentRequest, unit
from app.services import funds_state, today
from app.treasury_models import CurrencyConversion, FxConversion, PaymentSplit, RequestFxPlan

INN = '301234567'
REASON = 'Старый банк закрыт, платим с нового счёта'


class PaymentAccountTests(treasury.TreasuryTests):
    # ---------------------------------------------------------------- helpers
    def banks(self, new_opening='500000.00'):
        """Старый банк — счёт self.acc из общей подготовки; новый банк той же компании и валюты."""
        self.old = self.acc
        self.new = self.account('Новый банк UZS', 'bank', 'UZS', new_opening)

    def hide(self, account_id, hidden=True):
        response = self.post(f'/api/accounts/{account_id}/card-visibility', {'hidden': hidden})
        self.assertEqual(response.status_code, 200, response.text)

    def approved_request(self, n='600', counterparty='Supplier LLC', inn=INN, client=None, account=None):
        body = {**self.request_body(n, purpose='Оплата поставки по договору 7/2026', account=account or self.old,
                                    counterparty=counterparty), 'counterparty_inn': inn}
        response = self.post('/api/requests', body, *(client or ()))
        self.assertEqual(response.status_code, 200, response.text)
        rid = response.json()['id']
        self.approved(rid, ('internal', 'contract'), client)
        return rid

    def card(self, rid, client=None):
        client = client or (self.client, self.h)
        response = client[0].get(f'/api/requests/{rid}', headers=client[1])
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def change(self, rid, account_id, client=None, reason=REASON, version=None):
        payload = {'version': version or self.version_of(rid), 'account_id': account_id, 'reason': reason}
        return self.post(f'/api/requests/{rid}/payment-account', payload, *(client or self.stage_user('finance')))

    def preview(self, source=None, target=None, client=None):
        return self.post('/api/requests/payment-account/preview',
                         {'from_account_id': source or self.old, 'to_account_id': target or self.new},
                         *(client or self.stage_user('finance')))

    def commit(self, token, source=None, target=None, client=None, reason=REASON):
        return self.post('/api/requests/payment-account/commit',
                         {'from_account_id': source or self.old, 'to_account_id': target or self.new,
                          'token': token, 'reason': reason}, *(client or self.stage_user('finance')))

    def account_of(self, rid):
        with unit() as s:
            return s.get(PaymentRequest, rid).account_id

    def funds(self, account_id):
        with unit() as s:
            return funds_state(s, s.get(Account, account_id), today())

    def admin_id(self):
        return self.user_id('admin')

    def statement(self, account_id, status='committed'):
        """Синтетическая выписка счёта: строки добавляет тест."""
        with unit(True) as s:
            account = s.get(Account, account_id)
            batch = BankStatementBatch(company_id=account.company_id, account_id=account.id, created_by=self.admin_id(),
                                       filename='synthetic.xlsx', sha256=hashlib.sha256(f'{account_id}{status}'.encode()).hexdigest(),
                                       account_number='20208000900000000001', owner_name='UZGERMED (synthetic)',
                                       owner_inn='309999999', currency=account.currency, period_from=today(), period_to=today(),
                                       opening=0, closing=0, debit_total=0, credit_total=0, balance_matches=True,
                                       declared_totals_match=True, source_ready=True, status=status)
            s.add(batch)
            s.flush()
            return batch.id

    def line(self, batch_id, n, *, status='review', inn=INN, purpose='Оплата поставки', request_id=None, ledger_id=None,
             day=None, name='Supplier LLC'):
        with unit(True) as s:
            batch = s.get(BankStatementBatch, batch_id)
            count = s.scalar(select(func.count()).select_from(BankStatementLine))
            row = BankStatementLine(company_id=batch.company_id, batch_id=batch.id, account_id=batch.account_id, line=count + 1,
                                    date=day or today(), direction='out', amount=n, document_number=f'PP-{count + 1}',
                                    correspondent_mfo='00000', correspondent_account='20208000000000000099',
                                    correspondent_name=name, correspondent_inn=inn, purpose=purpose,
                                    fingerprint=hashlib.sha256(f'line{count}'.encode()).hexdigest(), status=status,
                                    include_in_daily=True, request_id=request_id, ledger_id=ledger_id)
            s.add(row)
            s.flush()
            return row.id

    def posted_debit(self, account_id, n, **extra):
        """Списание нового банка, уже учтённое выпиской без заявки («Не распределено» или по правилу статьи)."""
        batch = self.statement(account_id)
        with unit(True) as s:
            entry = Ledger(account_id=account_id, category_id=self.cat, kind='out', amount=n, date=today(),
                           counterparty='Supplier LLC', reference=f'BANK-synthetic-{n}', creator_id=self.admin_id())
            s.add(entry)
            s.flush()
            entry_id = entry.id
        self.line(batch, n, status='auto_outgoing_posted', ledger_id=entry_id, **extra)
        return entry_id

    # ---------------------------------------------------------------- 1. перенос и оплата
    def test_move_keeps_approvals_and_payer_pays_from_the_new_bank(self):
        self.banks()
        rid = self.approved_request()
        before = self.row(rid)
        finance = self.stage_user('finance')
        self.assertNotIn('change_bank', self.card(rid, finance)['actions'])
        self.assertFalse(self.card(rid, finance)['account_hidden'])
        # Пока карточка старого банка видна, банк не меняется.
        refused = self.change(rid, self.new)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertIn('скройте карточку', refused.json()['detail'])
        self.hide(self.old)
        card = self.card(rid, finance)
        self.assertTrue(card['account_hidden'])
        self.assertIn('change_bank', card['actions'])
        listed = finance[0].get('/api/requests', headers=finance[1]).json()
        self.assertIn('change_bank', next(r for r in listed if r['id'] == rid)['actions'])
        self.assertTrue(next(r for r in listed if r['id'] == rid)['account_hidden'])

        response = self.change(rid, self.new)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result['request']['account_id'], self.new)
        self.assertEqual((result['funds']['before']['reserved'], result['funds']['after']['reserved']), ('0.00', '600.00'))
        self.assertFalse(result['funds']['after']['short'])
        after = self.row(rid)
        self.assertEqual(after['account_id'], self.new)
        self.assertEqual(after['version'], before['version'] + 1)
        self.assertFalse(after['account_hidden'])
        for key in ('status', 'amount', 'date', 'counterparty', 'counterparty_inn', 'category_id', 'checked_by',
                    'finance_approved_by', 'approved_by', 'approved_on', 'last_editor_id', 'route', 'approval_stage', 'currency'):
            self.assertEqual(after[key], before[key], key)
        entry = next(h for h in self.history(rid) if h['action'] == 'Сменён банк оплаты')
        self.assertIn('"reason": "Старый банк закрыт', entry['detail'])
        self.assertNotIn('change_bank', self.card(rid, finance)['actions'])

        payer = self.payer_client()
        self.assertIn('pay', self.card(rid, payer)['actions'])
        # Финансовый директор не оплачивает; со старого банка оплата больше не проходит.
        refused = self.ledger('600', 'out', 'PAY-1', client=finance, request_id=rid, account_id=self.new)
        self.assertEqual(refused.status_code, 403, refused.text)
        refused = self.ledger('600', 'out', 'PAY-2', request_id=rid, account_id=self.old)
        self.assertIn(refused.status_code, (409, 422), refused.text)
        paid = self.ledger('600', 'out', 'PAY-3', request_id=rid, account_id=self.new)
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertEqual(self.row(rid)['status'], 'paid')
        self.assertEqual(self.balance(self.new), 50_000_000 - 60_000)
        self.assertEqual(self.balance(self.old), 100_000_000)

    # ---------------------------------------------------------------- 2. права
    def test_rights_follow_the_owner_decision(self):
        self.banks()
        rids = [self.approved_request(str(600 + n)) for n in range(4)]
        self.hide(self.old)
        operator = self.make_user('operator', 'operator1')
        employee = self.make_user('employee', 'employee1')
        cashier = self.make_user('cashier', 'cashier1')
        for client in (operator, employee, cashier):
            self.addCleanup(client[0].close)
        for client in (operator, employee, cashier, (self.client, self.h)):
            response = self.change(rids[0], self.new, client)
            self.assertEqual(response.status_code, 403, response.text)
            self.assertEqual(self.preview(client=client).status_code, 403)
        self.assertNotIn('change_bank', self.card(rids[0])['actions'])
        self.assertEqual(self.account_of(rids[0]), self.old)

        # Расчётный бухгалтер меняет банк и сам же оплачивает: смена банка — не правка заявки.
        payer = self.payer_client()
        self.assertIn('change_bank', self.card(rids[0], payer)['actions'])
        response = self.change(rids[0], self.new, payer)
        self.assertEqual(response.status_code, 200, response.text)
        paid = self.ledger(str(600), 'out', 'PAY-A', request_id=rids[0], account_id=self.new)
        self.assertEqual(paid.status_code, 200, paid.text)

        # Директор и ВрИО финансового директора.
        response = self.change(rids[1], self.new, self.stage_user('director'))
        self.assertEqual(response.status_code, 200, response.text)
        deputy = self.make_user('employee', 'deputy')
        deputy[0].close()
        delegation = self.client.post('/api/delegations', headers=self.h, json={
            'user_id': self.user_id('deputy'), 'replaced_user_id': self.user_id('reviewer'), 'role': 'finance',
            'starts_on': self.date, 'ends_on': self.date, 'reason': 'Отпуск финансового директора'})
        self.assertEqual(delegation.status_code, 200, delegation.text)
        deputy = self.relogin('deputy')
        self.addCleanup(deputy[0].close)
        response = self.change(rids[2], self.new, deputy)
        self.assertEqual(response.status_code, 200, response.text)
        with unit() as s:
            audit = s.scalar(select(Audit).where(Audit.entity == 'request', Audit.entity_id == str(rids[2]),
                                                 Audit.action == 'Сменён банк оплаты'))
            self.assertEqual(audit.role, 'finance')
            self.assertEqual(audit.acting_for_id, self.user_id('reviewer'))

        # Раздел «Операции» только для просмотра: менять банк нельзя.
        uid = self.user_id('payer')
        access = self.client.put(f'/api/admin/users/{uid}/sections', headers=self.h, json={
            'company_id': self.company, 'version': 0, 'sections': {'ledger': 'view'}, 'reason': 'Synthetic view-only ledger'})
        self.assertEqual(access.status_code, 200, access.text)
        self.payer[0].close()
        self.payer = self.relogin('payer')
        self.assertNotIn('change_bank', self.card(rids[3], self.payer)['actions'])
        self.assertEqual(self.change(rids[3], self.new, self.payer).status_code, 403)
        self.assertEqual(self.account_of(rids[3]), self.old)

    # ---------------------------------------------------------------- 3. отказы
    def test_refusals_leave_the_request_on_the_old_bank(self):
        self.banks()
        rid = self.approved_request()
        pending = self.post('/api/requests', {**self.request_body('700', purpose='Оплата поставки по договору 8/2026'),
                                              'counterparty_inn': INN})
        self.assertEqual(pending.status_code, 200, pending.text)
        pending = pending.json()['id']
        self.submitted(pending, ('internal', 'contract'))
        usd = self.account('Валютный банк', 'bank', 'USD', '0.00')
        archived = self.account('Банк в архиве', 'bank', 'UZS', '0.00')
        hidden = self.account('Второй старый банк', 'bank', 'UZS', '0.00')
        late = self.account('Банк, открытый позже', 'bank', 'UZS', '0.00')
        cash = self.account('Касса офиса', 'cash', 'UZS', '0.00')
        self.set_archived(archived)
        self.hide(self.old)
        self.hide(hidden)
        with unit(True) as s:
            other = s.scalar(select(Company).where(Company.code == 'ZUMA'))
            foreign = Account(company_id=other.id, name='Банк другой компании', kind='bank', currency='UZS', opening=0,
                              opening_date=date(2026, 1, 1), created_by=self.admin_id())
            s.add(foreign)
            s.get(Account, late).opening_date = s.get(PaymentRequest, rid).due_date + timedelta(days=1)
            s.flush()
            foreign = foreign.id
        cases = [(pending, self.new, 'утверждённой'), (rid, usd, 'Валюта'), (rid, archived, 'архиве'),
                 (rid, hidden, 'скрыта'), (rid, self.old, 'другой банковский'), (rid, late, 'начала учёта'),
                 (rid, cash, 'банковским')]
        for request_id, target, text in cases:
            response = self.change(request_id, target)
            self.assertEqual(response.status_code, 409, (target, response.text))
            self.assertIn(text, response.json()['detail'])
        self.assertEqual(self.change(rid, foreign).status_code, 404)
        stale = self.change(rid, self.new, version=self.version_of(rid) - 1)
        self.assertEqual(stale.status_code, 409, stale.text)
        short = self.change(rid, self.new, reason='коротко')
        self.assertEqual(short.status_code, 422, short.text)

        def refused(text):
            response = self.change(rid, self.new)
            self.assertEqual(response.status_code, 409, response.text)
            self.assertIn(text, response.json()['detail'])
            self.assertEqual(self.account_of(rid), self.old)

        admin = self.admin_id()
        with unit(True) as s:
            entry = Ledger(account_id=self.old, category_id=self.cat, kind='out', amount=60_000, date=today(),
                           counterparty='Supplier LLC', reference='SYN-LINKED', creator_id=admin, request_id=rid)
            s.add(entry)
        refused('операция в учёте')
        with unit(True) as s:
            s.delete(s.scalar(select(Ledger).where(Ledger.reference == 'SYN-LINKED')))
        draft = self.statement(self.old, 'preview')
        self.line(draft, 60_000, status='auto_pay_candidate', request_id=rid)
        refused('строкой банковской выписки')
        with unit(True) as s:
            s.execute(BankStatementLine.__table__.delete())
            s.add(CashFunding(company_id=self.company, request_id=rid, bank_account_id=self.old, cash_account_id=cash,
                              gross_amount=60_000, fee_percent='0', fee_amount=0, net_amount=60_000, fee_category_id=self.cat,
                              created_by=admin))
        refused('наличных')
        with unit(True) as s:
            s.execute(CashFunding.__table__.delete())
            s.add(RequestFxPlan(company_id=self.company, request_id=rid, from_account_id=self.old, uzs_amount=60_000,
                                rate='1', to_account_id=self.old, currency_amount=60_000, created_by=admin))
        refused('в валюту')
        with unit(True) as s:
            s.execute(RequestFxPlan.__table__.delete())
            s.add(FxConversion(company_id=self.company, request_id=rid, date=today(), from_account_id=self.new,
                               to_account_id=self.old, uzs_amount=1, rate='1', currency_amount=1, created_by=admin))
        refused('конвертация')
        with unit(True) as s:
            s.execute(FxConversion.__table__.delete())
            s.add(CurrencyConversion(company_id=self.company, request_id=rid, source_account_id=self.new,
                                     target_account_id=self.old, created_by=admin, **self.currency_conversion_fields()))
        refused('конвертация')
        with unit(True) as s:
            s.execute(CurrencyConversion.__table__.delete())
            s.add(PaymentSplit(company_id=self.company, parent_request_id=pending, child_request_id=rid, sequence=1,
                               amount=60_000, parent_amount_before=130_000, created_by=admin))
        refused('частичной оплатой')
        with unit(True) as s:
            s.execute(PaymentSplit.__table__.delete())
        self.assertEqual(self.change(rid, self.new).status_code, 200)
        self.assertEqual(self.account_of(rid), self.new)

    def currency_conversion_fields(self):
        """Обязательные поля прежней конвертации 2.37 (план без движения денег)."""
        columns = {c.name: c for c in CurrencyConversion.__table__.columns}
        values = {}
        for name, column in columns.items():
            if name in ('id', 'company_id', 'request_id', 'source_account_id', 'target_account_id', 'created_by'):
                continue
            if column.nullable or column.default is not None or column.server_default is not None:
                continue
            python = column.type.python_type
            values[name] = {int: 1, str: '1', date: today()}.get(python, 1)
        values['state'] = 'planned'
        return values

    # ---------------------------------------------------------------- 4. резерв переезжает
    def test_reserve_moves_to_the_new_bank(self):
        self.banks('500000.00')
        rid = self.approved_request('400000')
        self.assertEqual(self.funds(self.old)['reserved'], 40_000_000)
        self.hide(self.old)
        self.assertEqual(self.change(rid, self.new).status_code, 200)
        self.assertEqual((self.funds(self.old)['reserved'], self.funds(self.new)['reserved']), (0, 40_000_000))
        self.assertEqual(self.funds(self.new)['available'], 10_000_000)
        # Перевод с нового банка сверх остатка за вычетом резерва заявки отклоняется.
        transfer = self.ledger('200000', 'transfer', 'TR-1', account_id=self.new, to_account_id=self.old,
                               category_id=None, note='Перевод между своими счетами')
        self.assertEqual(transfer.status_code, 409, transfer.text)
        transfer = self.ledger('50000', 'transfer', 'TR-2', account_id=self.new, to_account_id=self.old,
                               category_id=None, note='Перевод между своими счетами')
        self.assertEqual(transfer.status_code, 200, transfer.text)

    # ---------------------------------------------------------------- 5. массовый перенос
    def test_bulk_move_is_all_or_nothing_and_signed(self):
        self.banks()
        first = self.approved_request('600')
        second = self.approved_request('700', counterparty='Second Supplier', inn='302222222')
        blocked = self.approved_request('800', counterparty='Third Supplier', inn='303333333')
        with unit(True) as s:
            s.add(RequestFxPlan(company_id=self.company, request_id=blocked, from_account_id=self.old, uzs_amount=80_000,
                                rate='1', to_account_id=self.old, currency_amount=80_000, created_by=self.admin_id()))
        self.assertEqual(self.preview().status_code, 409, 'the old bank card is still visible')
        self.hide(self.old)
        response = self.preview()
        self.assertEqual(response.status_code, 200, response.text)
        review = response.json()
        self.assertEqual([r['id'] for r in review['eligible']], [first, second])
        self.assertEqual([r['id'] for r in review['blocked']], [blocked])
        self.assertIn('в валюту', review['blocked'][0]['reasons'][0])
        self.assertEqual(review['total'], '1300.00')
        self.assertEqual((review['funds']['before']['reserved'], review['funds']['after']['reserved']), ('0.00', '1300.00'))
        self.assertEqual(review['eligible'][0]['number'], f'CF-{first:05d}')

        self.assertEqual(self.commit('0' * 64).status_code, 409)
        # Одна заявка изменилась после предпросмотра: не переносится ни одна.
        with unit(True) as s:
            s.get(PaymentRequest, second).decision_note = 'Synthetic concurrent change'
        stale = self.commit(review['token'])
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual((self.account_of(first), self.account_of(second)), (self.old, self.old))
        # Токен другого пользователя не подходит.
        fresh = self.preview().json()
        self.assertEqual(self.commit(fresh['token'], client=self.stage_user('director')).status_code, 409)
        self.assertEqual(self.commit(fresh['token'], reason='коротко').status_code, 422)
        done = self.commit(fresh['token'])
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()['moved'], done.json()['ids']), (2, [first, second]))
        self.assertEqual((self.account_of(first), self.account_of(second), self.account_of(blocked)),
                         (self.new, self.new, self.old))
        self.assertEqual(self.commit(fresh['token']).status_code, 409, 'a repeated commit moves nothing')
        with unit() as s:
            actions = [a.action for a in s.scalars(select(Audit).where(Audit.action.in_(
                ('Сменён банк оплаты', 'Заявки перенесены на другой банк'))).order_by(Audit.id))]
            summary = s.scalar(select(Audit).where(Audit.action == 'Заявки перенесены на другой банк'))
        self.assertEqual(actions, ['Сменён банк оплаты', 'Сменён банк оплаты', 'Заявки перенесены на другой банк'])
        self.assertEqual((summary.entity, summary.entity_id), ('account', str(self.old)))

    # ---------------------------------------------------------------- 6. защита от двойного расхода
    def test_existing_bank_debit_blocks_the_move(self):
        self.banks()
        rid = self.approved_request('600')
        other = self.approved_request('700', counterparty='Second Supplier', inn='302222222')
        self.hide(self.old)
        entry = self.posted_debit(self.new, 60_000)
        refused = self.change(rid, self.new)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertIn(f'операция #{entry}', refused.json()['detail'])
        self.assertIn('Привяжите', refused.json()['detail'])
        review = self.preview().json()
        self.assertEqual([r['id'] for r in review['eligible']], [other])
        self.assertEqual([r['id'] for r in review['blocked']], [rid])
        # Другой ИНН и без номера заявки — не тот платёж.
        with unit(True) as s:
            s.scalar(select(BankStatementLine).where(BankStatementLine.ledger_id == entry)).correspondent_inn = '309000000'
        self.assertEqual([r['id'] for r in self.preview().json()['eligible']], [rid, other])
        # Номер заявки в назначении платежа находит списание и без ИНН.
        with unit(True) as s:
            s.scalar(select(BankStatementLine).where(BankStatementLine.ledger_id == entry)).purpose = f'Оплата по заявке CF-{rid:05d}'
        self.assertEqual([r['id'] for r in self.preview().json()['blocked']], [rid])
        # Сторнированное списание не мешает.
        with unit(True) as s:
            s.add(Ledger(account_id=self.new, category_id=self.cat, kind='in', amount=60_000, date=today(),
                         counterparty='Supplier LLC', reference='REV-synthetic', creator_id=self.admin_id(), reversal_of=entry))
        self.assertEqual([r['id'] for r in self.preview().json()['eligible']], [rid, other])
        # Списание старого банка на проверке: сначала сопоставить строку старого банка.
        batch = self.statement(self.old)
        self.line(batch, 70_000, inn='302222222')
        refused = self.change(other, self.new)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertIn('сопоставьте строку старого банка', refused.json()['detail'])
        self.assertEqual(self.change(rid, self.new).status_code, 200)

    # ---------------------------------------------------------------- 7. заявка финансового директора
    def test_finance_author_route_stays_complete(self):
        self.banks()
        finance = self.stage_user('finance')
        rid = self.approved_request(client=finance)
        before = self.row(rid)
        self.assertEqual(before['status'], 'approved')
        self.hide(self.old)
        response = self.change(rid, self.new, finance)
        self.assertEqual(response.status_code, 200, response.text)
        with unit() as s:
            from app.services import route_complete
            r = s.get(PaymentRequest, rid)
            self.assertTrue(r.finance_author)
            self.assertTrue(route_complete(r))
        self.assertEqual(self.row(rid)['last_editor_id'], before['last_editor_id'])
        self.assertIn('pay', self.card(rid, self.payer_client())['actions'])

    # ---------------------------------------------------------------- напоминание бота
    def test_bank_change_does_not_restart_the_payment_reminder(self):
        from app.bot_api import pending_items
        from app.db import TelegramLink
        self.banks()
        rid = self.approved_request()
        self.payer_client()
        with unit(True) as s:
            s.add(TelegramLink(user_id=self.user_id('payer'), telegram_user_id=700001))
            s.info['audit_maintenance'] = True
            for row in s.scalars(select(Audit).where(Audit.entity == 'request', Audit.entity_id == str(rid))):
                row.created_at = row.created_at - timedelta(hours=2)

        def entered():
            with unit() as s:
                return {i['request_id']: i['stage_entered_at'] for i in pending_items(s)}[rid]

        first = entered()
        self.hide(self.old)
        self.assertEqual(self.change(rid, self.new).status_code, 200)
        self.assertEqual(entered(), first)

    # ---------------------------------------------------------------- 8. новая заявка на старый банк
    def test_new_request_cannot_choose_the_old_bank(self):
        self.banks()
        draft = self.post('/api/requests', self.request_body('600', purpose='Черновик на старом банке'))
        self.assertEqual(draft.status_code, 200, draft.text)
        draft = draft.json()
        self.hide(self.old)
        refused = self.post('/api/requests', self.request_body('600', purpose='Новая заявка на старый банк'))
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertIn('скрыта', refused.json()['detail'])
        # Черновик, уже стоящий на старом банке, правится без смены счёта.
        body = {**self.request_body('650', purpose='Черновик на старом банке'), 'version': draft['version'],
                'reason': 'Уточнена сумма по счёту поставщика'}
        edited = self.client.put(f"/api/requests/{draft['id']}", json=body, headers=self.h)
        self.assertEqual(edited.status_code, 200, edited.text)
        # Перевести черновик на другой скрытый банк нельзя, на действующий — можно.
        body = {**self.request_body('650', purpose='Черновик на новом банке', account=self.new),
                'version': edited.json()['version'], 'reason': 'Оплата пойдёт с нового банка'}
        moved = self.client.put(f"/api/requests/{draft['id']}", json=body, headers=self.h)
        self.assertEqual(moved.status_code, 200, moved.text)
        body = {**self.request_body('650', purpose='Черновик на старом банке', account=self.old),
                'version': moved.json()['version'], 'reason': 'Попытка вернуть старый банк'}
        back = self.client.put(f"/api/requests/{draft['id']}", json=body, headers=self.h)
        self.assertEqual(back.status_code, 409, back.text)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(PaymentAccountTests(name) for name in PaymentAccountTests.__dict__ if name.startswith('test_'))


if __name__ == '__main__':
    unittest.main()
