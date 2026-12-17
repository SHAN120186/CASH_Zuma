"""An already posted bank debit closes its approved request without a second expense.

All data in this suite are synthetic.
"""
import atexit
import json
import unittest
from datetime import date, timedelta

from sqlalchemy import func, select

from tests.auto_close_switch import manual_tools_only
from tests.test_bank_statement_auto_integration import AutoBankIntegrationTests
from app.bank_statement_models import BankStatementBatch, BankStatementLine
from app.bank_statement_request_links import LINK_ACTION, UNLINK_ACTION
from app.bank_statement_unallocated import category_id as unallocated_id
from app.db import Account, Audit, Budget, Category, Company, Ledger, PaymentRequest, Setting, engine, now, unit
from app.services import account_balance, budget_state, deleted_ledger_ids
from app.treasury_models import RequestFxPlan

atexit.register(engine.dispose)
REASON = 'Банк уже списал оплату по этой заявке'


class RequestLinkTests(AutoBankIntegrationTests):
    auto_close = False

    def setUp(self):
        super().setUp()
        if not self.auto_close:
            manual_tools_only(self)

    def posted(self, raw=None):
        """The administrator confirms a statement; the external debit becomes «Не распределено»."""
        response = self.preview(raw or self.statement(False, external=True))
        self.assertEqual(response.status_code, 200, response.text)
        saved = self.confirmed(response.json())
        self.assertEqual(saved.status_code, 200, saved.text)
        return response.json()['id']

    def line(self, batch, document='OTH001'):
        with unit() as s:
            row = s.scalar(select(BankStatementLine).where(BankStatementLine.batch_id == batch,
                                                           BankStatementLine.document_number == document))
            self.assertEqual(row.status, 'auto_outgoing_posted')
            return row.id, row.ledger_id

    def approved_request(self, n='75', inn='300000005', category=None, client=None, account=None):
        client = client or self.requester
        body = {'category': category} if category else {}
        if account:
            body['account'] = account
        response = self.request(n, client=client[0], headers=client[1], **body)
        self.assertEqual(response.status_code, 200, response.text)
        rid = response.json()['id']
        with unit(True) as s:
            s.get(PaymentRequest, rid).counterparty_inn = inn
        approved = self.approve(rid)
        self.assertEqual(approved.status_code, 200, approved.text)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'approved')
        return rid

    def links(self, batch, client=None):
        client = client or self.accountant
        response = client[0].post(f'/api/bank-statements/{batch}/request-links/preview', headers=client[1], json={})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def link(self, batch, preview, line_ids=None, client=None, **extra):
        client = client or self.accountant
        if line_ids is None:
            line_ids = [row['line_id'] for row in preview['rows'] if row['status'] == 'ready']
        body = {'token': preview['token'], 'line_ids': line_ids, 'reason': REASON, 'confirm': True, **extra}
        return client[0].post(f'/api/bank-statements/{batch}/request-links/commit', headers=client[1], json=body)

    def unlink(self, line_id, rid, client=None, version=None, reason='Списание оплатило другой счёт поставщика'):
        client = client or self.stage_user('director')
        if version is None:
            with unit() as s:
                version = s.get(PaymentRequest, rid).version
        return client[0].post(f'/api/bank-statements/lines/{line_id}/request-link/unlink', headers=client[1],
            json={'request_id': rid, 'request_version': version, 'reason': reason, 'confirm': True})

    def ledger_snapshot(self):
        with unit() as s:
            return [(e.id, e.account_id, e.kind, e.amount, str(e.date), e.reference, e.reversal_of)
                    for e in s.scalars(select(Ledger).order_by(Ledger.id))]

    def balance(self):
        with unit() as s:
            return account_balance(s, s.get(Account, self.acc))

    def two_debit_statement(self, second_inn='300000006', first='40.00', second='35.00'):
        raw = self.statement(False, external=True).replace(b'75.00', first.encode())
        day = date.fromisoformat(self.date).strftime('%d.%m.%Y')
        extra = (f'<tr><td>{day}</td><td>OTH002</td><td>00014</td><td>20200000000000000003</td>'
                 f'<td>Synthetic second supplier</td><td>{second_inn}</td><td>Synthetic service purchase</td>'
                 f'<td>{second}</td><td></td></tr>').encode('cp1251')
        return raw.replace('<tr><td>Итоговый оборот'.encode('cp1251'), extra + '<tr><td>Итоговый оборот'.encode('cp1251'))

    def second_category(self):
        with unit(True) as s:
            category = Category(company_id=self.company, name='Synthetic services', type='outcome',
                                activity='operating', director_policy='always')
            s.add(category); s.flush()
            return category.id

    def test_owner_case_old_bank_request_is_moved_then_linked_without_second_expense(self):
        """2.40.0, случай владельца: списание нового банка учтено выпиской «Не распределено» ещё до переноса,
        заявка висит на старом (скрытом) банке. Перенос подсказывает привязку, привязка закрывает заявку,
        второй «Факт оплаты» не проводится, операций в учёте столько же."""
        batch = self.posted(); line_id, ledger_id = self.line(batch)
        with unit() as s:
            main = s.get(Account, self.acc)
            opening = str(main.opening_date)
        old = self.post('/api/accounts', {'name': 'Старый банк UZS', 'kind': 'bank', 'currency': 'UZS', 'opening': '1000000.00',
                                          'opening_date': opening})
        self.assertEqual(old.status_code, 200, old.text)
        old = old.json()['id']
        rid = self.approved_request(account=old)
        self.assertEqual(self.links(batch)['ready_count'], 0, 'the request is on another bank')
        manual = self.post('/api/ledger', {'account_id': old, 'category_id': self.cat, 'amount': '75', 'kind': 'out', 'date': self.date,
                                           'reference': 'PP-OLD', 'note': 'Оплата заявки', 'request_id': rid}, *self.accountant)
        self.assertEqual(manual.status_code, 409, manual.text)
        self.assertIn('уже учтено выпиской', manual.json()['detail'])
        hidden = self.post(f'/api/accounts/{old}/card-visibility', {'hidden': True})
        self.assertEqual(hidden.status_code, 200, hidden.text)
        before = self.ledger_snapshot()
        with unit() as s:
            version = s.get(PaymentRequest, rid).version
        moved = self.accountant[0].post(f'/api/requests/{rid}/payment-account', headers=self.accountant[1],
                                        json={'version': version, 'account_id': self.acc, 'reason': 'Оплата прошла через действующий банк'})
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual(moved.json()['link_ledger_ids'], [ledger_id])
        preview = self.links(batch)
        self.assertEqual(preview['ready_count'], 1, preview)
        result = self.link(batch, preview)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.ledger_snapshot(), before)
        with unit() as s:
            s.info['company_id'] = self.company
            self.assertEqual((s.get(PaymentRequest, rid).status, s.get(Ledger, ledger_id).request_id), ('paid', rid))

    def test_link_closes_request_with_the_existing_bank_debit(self):
        batch = self.posted(); line_id, ledger_id = self.line(batch)
        rid = self.approved_request()
        before, balance = self.ledger_snapshot(), self.balance()
        with unit() as s:
            s.info['company_id'] = self.company
            unknown = unallocated_id(s, 'out')
            self.assertEqual(s.get(Ledger, ledger_id).category_id, unknown)
            marker_before = {x.key for x in s.scalars(select(Setting).where(Setting.key.like('bsu:%')))}
        preview = self.links(batch)
        self.assertTrue(preview['can_link'])
        self.assertEqual(preview['ready_count'], 1, preview)
        row = preview['rows'][0]
        self.assertEqual((row['line_id'], row['ledger_id'], row['request_id'], row['status']), (line_id, ledger_id, rid, 'ready'))
        self.assertEqual((row['from_category_id'], row['category_id']), (unknown, self.cat))
        self.assertEqual(self.ledger_snapshot(), before)
        result = self.link(batch, preview)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual((result.json()['linked'], result.json()['failed']), (1, []))
        # No second expense: the same ledger rows and the same balance.
        self.assertEqual(self.ledger_snapshot(), before)
        self.assertEqual(self.balance(), balance)
        with unit() as s:
            s.info['company_id'] = self.company
            entry, req, line = s.get(Ledger, ledger_id), s.get(PaymentRequest, rid), s.get(BankStatementLine, line_id)
            self.assertEqual((entry.request_id, entry.category_id, entry.amount), (rid, self.cat, 7500))
            self.assertEqual(req.status, 'paid')
            self.assertEqual((line.status, line.request_id, line.ledger_id), ('manual_paid', rid, ledger_id))
            self.assertEqual(budget_state(s, self.cat, self.month, 'UZS')['used'], 7500)
            payment = s.scalar(select(Audit).where(Audit.entity == 'request', Audit.entity_id == str(rid),
                                                    Audit.action == 'Оплата заявки'))
            self.assertIn(f'операция {ledger_id}', payment.detail)
            audit = s.scalar(select(Audit).where(Audit.entity == 'bank_statement_line', Audit.entity_id == str(line_id),
                                                  Audit.action == LINK_ACTION))
            detail = json.loads(audit.detail)
            self.assertEqual((detail['ledger_id'], detail['before_category_id'], detail['reason']), (ledger_id, unknown, REASON))
            self.assertEqual({x.key for x in s.scalars(select(Setting).where(Setting.key.like('bsu:%')))}, marker_before)
        card = self.row(rid)
        self.assertEqual(card['status'], 'paid')
        # A repeated click with the old token is refused and changes nothing.
        self.assertEqual(self.link(batch, preview).status_code, 409)
        self.assertEqual(self.ledger_snapshot(), before)
        again = self.links(batch)
        self.assertEqual((again['ready_count'], len(again['linked'])), (0, 1))
        self.assertEqual(again['linked'][0]['request_id'], rid)
        listing = self.accountant[0].get('/api/bank-statements/request-links/batches', headers=self.accountant[1])
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertIn(batch, [item['id'] for item in listing.json()['items']])

    def test_request_or_statement_changed_after_preview_needs_new_preview(self):
        batch = self.posted(); rid = self.approved_request()
        preview = self.links(batch)
        self.assertEqual(preview['ready_count'], 1)
        with unit(True) as s:
            s.get(PaymentRequest, rid).purpose = 'Synthetic purpose changed after preview'
        before = self.ledger_snapshot()
        stale = self.link(batch, preview)
        self.assertEqual(stale.status_code, 409, stale.text)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'approved')
            self.assertIsNone(s.scalar(select(Ledger.id).where(Ledger.request_id == rid)))
        self.assertEqual(self.ledger_snapshot(), before)
        self.assertEqual(self.link(batch, preview, token='0' * 64).status_code, 409)
        fresh = self.links(batch)
        self.assertEqual(self.link(batch, fresh, confirm=False).status_code, 422)
        self.assertEqual(self.link(batch, fresh, reason='коротко').status_code, 422)
        self.assertEqual(self.link(batch, fresh, line_ids=[fresh['rows'][0]['line_id']] * 2).status_code, 422)
        self.assertEqual(self.link(batch, fresh, line_ids=[999999]).status_code, 409)
        done = self.link(batch, fresh)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(done.json()['linked'], 1)
        self.assertEqual(self.ledger_snapshot(), before)

    def test_reversed_entry_or_entry_with_request_is_not_offered(self):
        batch = self.posted(); line_id, ledger_id = self.line(batch)
        rid = self.approved_request()
        with unit(True) as s:
            other = PaymentRequest(creator_id=s.get(PaymentRequest, rid).creator_id, category_id=self.cat,
                account_id=self.acc, counterparty='Synthetic other', counterparty_inn='300000099', purpose='Synthetic',
                amount=7500, due_date=date.fromisoformat(self.date), status='paid')
            s.add(other); s.flush()
            s.get(Ledger, ledger_id).request_id = other.id
        self.assertEqual(self.links(batch)['rows'], [])
        with unit(True) as s:
            s.get(Ledger, ledger_id).request_id = None
        self.assertEqual(self.links(batch)['ready_count'], 1)
        reversed_ = self.post(f'/api/ledger/{ledger_id}/reverse', {'reason': 'Ошибочная синтетическая операция'})
        self.assertEqual(reversed_.status_code, 200, reversed_.text)
        self.assertEqual(self.links(batch)['rows'], [])

    def test_amount_inn_account_or_request_number_mismatch_is_blocked(self):
        batch = self.posted(); line_id, ledger_id = self.line(batch)
        other_account = self.post('/api/accounts', {'name': 'Synthetic second bank', 'kind': 'bank', 'currency': 'UZS',
            'opening': '1000.00', 'opening_date': str(date.fromisoformat(self.date) - timedelta(days=10))}).json()['id']
        wrong_inn = self.approved_request(inn='300000077')
        wrong_amount = self.approved_request(n='74')
        self.approved_request(account=other_account)
        preview = self.links(batch)
        self.assertEqual(preview['rows'], [], 'nothing pairs on amount and INN on this account')
        with unit(True) as s:
            s.get(BankStatementLine, line_id).purpose = f'Synthetic goods purchase {s.get(PaymentRequest, wrong_inn).number}'
        row = next(row for row in self.links(batch)['rows'] if row['request_id'] == wrong_inn)
        self.assertEqual((row['status'], row['reason']), ('blocked', 'ИНН получателя заявки не совпадает с выпиской.'))
        with unit(True) as s:
            s.get(BankStatementLine, line_id).purpose = f'Synthetic goods purchase {s.get(PaymentRequest, wrong_amount).number}'
        row = next(row for row in self.links(batch)['rows'] if row['request_id'] == wrong_amount)
        self.assertEqual((row['status'], row['reason']), ('blocked', 'Сумма заявки не совпадает со списанием.'))
        rid = self.approved_request()
        with unit(True) as s:
            s.get(BankStatementLine, line_id).purpose = f'Synthetic goods purchase {s.get(PaymentRequest, wrong_amount).number}'
        preview = self.links(batch)
        row = next(row for row in preview['rows'] if row['request_id'] == rid)
        self.assertEqual((row['status'], row['reason']), ('blocked', 'Номер заявки в назначении не совпадает.'))
        self.assertEqual(preview['ready_count'], 0)
        self.assertEqual(self.link(batch, preview, line_ids=[line_id]).status_code, 409)
        with unit(True) as s:
            s.get(BankStatementLine, line_id).purpose = f'Synthetic goods purchase {s.get(PaymentRequest, rid).number}'
        preview = self.links(batch)
        self.assertEqual([(row['request_id'], row['status']) for row in preview['rows'] if row['status'] == 'ready'], [(rid, 'ready')])
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, wrong_inn).status, 'approved')

    def test_two_requests_for_one_debit_and_two_debits_for_one_request_are_blocked(self):
        batch = self.posted(); line_id, _ = self.line(batch)
        first, second = self.approved_request(), self.approved_request()
        preview = self.links(batch)
        self.assertEqual({row['request_id'] for row in preview['rows']}, {first, second})
        self.assertEqual({row['reason'] for row in preview['rows']}, {'К списанию подходят несколько заявок.'})
        self.assertEqual(self.link(batch, preview, line_ids=[line_id]).status_code, 409)

    def test_one_request_matching_two_posted_debits_is_blocked(self):
        batch = self.posted(self.two_debit_statement(second_inn='300000005', first='37.50', second='37.50'))
        first, _ = self.line(batch); second, _ = self.line(batch, 'OTH002')
        rid = self.approved_request('37.50')
        preview = self.links(batch)
        self.assertEqual({row['line_id'] for row in preview['rows']}, {first, second})
        self.assertEqual({(row['request_id'], row['reason']) for row in preview['rows']},
                         {(rid, 'К заявке подходят несколько списаний.')})
        self.assertEqual(preview['ready_count'], 0)

    def test_request_matching_a_line_under_review_is_blocked(self):
        batch = self.posted(); line_id, _ = self.line(batch)
        rid = self.approved_request()
        with unit(True) as s:
            source = s.get(BankStatementLine, line_id)
            copy = {column.name: getattr(source, column.name) for column in BankStatementLine.__table__.columns
                    if column.name not in ('id', 'ledger_id')}
            copy.update(document_number='OTH009', line=source.line + 100, fingerprint='f' * 64, status='review',
                        reason='Synthetic row awaiting review', classification='')
            s.add(BankStatementLine(**copy))
        preview = self.links(batch)
        self.assertEqual([(row['request_id'], row['reason']) for row in preview['rows']],
                         [(rid, 'К заявке подходят несколько списаний.')])

    def test_bank_date_before_approval_is_blocked(self):
        batch = self.posted(); line_id, _ = self.line(batch)
        rid = self.approved_request()
        with unit(True) as s:
            s.get(PaymentRequest, rid).approved_at = now() + timedelta(days=1)
        preview = self.links(batch)
        self.assertEqual((preview['rows'][0]['status'], preview['rows'][0]['reason']),
                         ('blocked', 'Банк списал деньги раньше утверждения заявки.'))
        self.assertEqual(self.link(batch, preview, line_ids=[line_id]).status_code, 409)

    def test_hard_budget_fails_only_its_line(self):
        batch = self.posted(self.two_debit_statement())
        first, first_entry = self.line(batch); second, second_entry = self.line(batch, 'OTH002')
        services = self.second_category()
        limited = self.approved_request('40')
        free = self.approved_request('35', inn='300000006', category=services)
        with unit(True) as s:
            s.add(Budget(category_id=self.cat, month=self.month, currency='UZS', amount=1000, mode='hard'))
        before = self.ledger_snapshot()
        preview = self.links(batch)
        self.assertEqual(preview['ready_count'], 2, preview)
        result = self.link(batch, preview)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['linked'], 1)
        self.assertEqual([item['request_id'] for item in result.json()['failed']], [limited])
        self.assertIn('Бюджет статьи', result.json()['failed'][0]['reason'])
        self.assertEqual(self.ledger_snapshot(), before)
        with unit() as s:
            s.info['company_id'] = self.company
            self.assertEqual(s.get(PaymentRequest, limited).status, 'approved')
            self.assertEqual(s.get(PaymentRequest, free).status, 'paid')
            self.assertEqual(s.get(Ledger, first_entry).category_id, unallocated_id(s, 'out'))
            self.assertIsNone(s.get(Ledger, first_entry).request_id)
            self.assertEqual((s.get(Ledger, second_entry).request_id, s.get(Ledger, second_entry).category_id), (free, services))
            self.assertEqual(s.get(BankStatementLine, first).status, 'auto_outgoing_posted')
            self.assertEqual(s.get(BankStatementLine, second).status, 'manual_paid')
            self.assertFalse(s.scalar(select(func.count()).select_from(Audit).where(
                Audit.entity == 'bank_statement_line', Audit.entity_id == str(first), Audit.action == LINK_ACTION)))

    def test_rule_article_other_than_request_article_is_blocked(self):
        batch = self.posted(); line_id, ledger_id = self.line(batch)
        services = self.second_category()
        rid = self.approved_request()
        with unit(True) as s:
            s.get(Ledger, ledger_id).category_id = services
        preview = self.links(batch)
        self.assertEqual(preview['rows'][0]['reason'], 'Правило уже назначило списанию другую статью. Привязка недоступна.')
        with unit(True) as s:
            s.get(Ledger, ledger_id).category_id = self.cat
            # Even a hard limit already spent by this same debit does not block:
            # linking does not add spending to the article.
            s.add(Budget(category_id=self.cat, month=self.month, currency='UZS', amount=7500, mode='hard'))
        preview = self.links(batch)
        self.assertEqual(preview['ready_count'], 1)
        result = self.link(batch, preview)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['linked'], 1)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'paid')
            self.assertEqual(budget_state(s, self.cat, self.month, 'UZS')['used'], 7500)

    def test_participant_or_approver_cannot_link(self):
        batch = self.posted(); line_id, ledger_id = self.line(batch)
        rid = self.approved_request(client=self.accountant)
        preview = self.links(batch)
        self.assertEqual(preview['rows'][0]['status'], 'blocked')
        self.assertIn('не проводят её оплату', preview['rows'][0]['reason'])
        self.assertEqual(self.link(batch, preview, line_ids=[line_id]).status_code, 409)
        approver = self.stage_user('finance')
        view = self.links(batch, approver)
        self.assertEqual((view['can_link'], view['rows']), (False, []))
        self.assertEqual(self.link(batch, view, line_ids=[line_id], client=approver).status_code, 403)
        admin = self.client.post(f'/api/bank-statements/{batch}/request-links/commit', headers=self.h,
            json={'token': view['token'], 'line_ids': [line_id], 'reason': REASON, 'confirm': True})
        self.assertEqual(admin.status_code, 403, admin.text)
        with unit() as s:other = s.scalar(select(Company.id).where(Company.code == 'ZUMA'))
        hidden = self.client.post(f'/api/bank-statements/{batch}/request-links/preview',
                                  headers={**self.h, 'X-Company-ID': str(other)}, json={})
        self.assertIn(hidden.status_code, (403, 404), hidden.text)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'approved')
            self.assertIsNone(s.get(Ledger, ledger_id).request_id)

    def test_currency_plan_or_other_payment_blocks_link(self):
        batch = self.posted(); line_id, _ = self.line(batch)
        rid = self.approved_request()
        with unit(True) as s:
            req = s.get(PaymentRequest, rid)
            s.add(RequestFxPlan(company_id=self.company, request_id=rid, from_account_id=self.acc, uzs_amount=7500,
                                rate='1.00', to_account_id=self.acc, currency_amount=7500, created_by=req.creator_id))
        preview = self.links(batch)
        self.assertEqual(preview['rows'][0]['reason'], 'По заявке есть перевод в валюту, конвертация или частичная оплата.')
        self.assertEqual(self.link(batch, preview, line_ids=[line_id]).status_code, 409)

    def test_deleting_statement_after_link_returns_request_to_approved(self):
        batch = self.posted(); line_id, ledger_id = self.line(batch)
        rid = self.approved_request()
        self.assertEqual(self.link(batch, self.links(batch)).status_code, 200)
        with unit() as s:paid_version = s.get(PaymentRequest, rid).version
        item = self.client.get(f'/api/bank-statements/{batch}/delete-preview', headers=self.h)
        self.assertEqual(item.status_code, 200, item.text)
        removed = self.client.post(f'/api/bank-statements/{batch}/delete', headers=self.h,
            json={'confirm': True, 'reason': 'Synthetic correction of imported statement', 'expected': item.json()['delete_token']})
        self.assertEqual(removed.status_code, 200, removed.text)
        with unit() as s:
            s.info['company_id'] = self.company
            req = s.get(PaymentRequest, rid)
            self.assertEqual(req.status, 'approved')
            self.assertGreater(req.version, paid_version)
            self.assertIn(ledger_id, deleted_ledger_ids(s))
            self.assertIsNone(s.get(Ledger, ledger_id).request_id)
            self.assertEqual(s.get(BankStatementBatch, batch).status, 'deleted')
            self.assertEqual(account_balance(s, s.get(Account, self.acc)), 100000000)

    def test_unlink_restores_article_request_and_statement_line(self):
        batch = self.posted(); line_id, ledger_id = self.line(batch)
        rid = self.approved_request()
        before, balance = self.ledger_snapshot(), self.balance()
        self.assertEqual(self.link(batch, self.links(batch)).status_code, 200)
        linked = self.links(batch, self.stage_user('director'))
        self.assertEqual((linked['can_unlink'], linked['linked'][0]['line_id']), (True, line_id))
        self.assertEqual(self.unlink(line_id, rid, client=self.accountant).status_code, 403)
        self.assertEqual(self.unlink(line_id, rid, version=1).status_code, 409)
        short = self.unlink(line_id, rid, reason='коротко')
        self.assertEqual(short.status_code, 422, short.text)
        done = self.unlink(line_id, rid)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(done.json()['status'], 'approved')
        self.assertEqual(self.ledger_snapshot(), before)
        self.assertEqual(self.balance(), balance)
        with unit() as s:
            s.info['company_id'] = self.company
            entry, req, line = s.get(Ledger, ledger_id), s.get(PaymentRequest, rid), s.get(BankStatementLine, line_id)
            self.assertEqual((entry.request_id, entry.category_id), (None, unallocated_id(s, 'out')))
            self.assertEqual(req.status, 'approved')
            self.assertEqual((line.status, line.request_id, line.ledger_id), ('auto_outgoing_posted', None, ledger_id))
            self.assertTrue(s.scalar(select(Audit.id).where(Audit.entity == 'bank_statement_line',
                Audit.entity_id == str(line_id), Audit.action == UNLINK_ACTION)))
            self.assertEqual(budget_state(s, self.cat, self.month, 'UZS')['spent'], 0)
        self.assertEqual(self.unlink(line_id, rid).status_code, 409)
        again = self.links(batch)
        self.assertEqual((again['ready_count'], again['linked']), (1, []))
        self.assertEqual(self.link(batch, again).status_code, 200)

    def test_ordinary_statement_payment_cannot_be_unlinked_here(self):
        rid = self.approved()
        response = self.payment_preview(self.statement(True))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.payment_confirmed(response.json()).status_code, 200)
        with unit(True) as s:
            line = s.scalar(select(BankStatementLine).where(BankStatementLine.request_id == rid))
            self.assertEqual(line.status, 'auto_paid')
            # Even a «manual_paid» row needs the audited link made by this action.
            line.status = 'manual_paid'; line_id = line.id
        refused = self.unlink(line_id, rid)
        self.assertEqual(refused.status_code, 409, refused.text)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'paid')


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(RequestLinkTests(name) for name in RequestLinkTests.__dict__ if name.startswith('test_'))


if __name__ == '__main__':
    unittest.main()
