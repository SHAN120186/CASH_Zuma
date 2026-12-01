"""2.40.0: closing approved requests by the request number CF-xxxxx and the card search.

Synthetic statements only. The CF key never weakens the existing guards: INN and
amount must match, the number must be the only one, the match is one-to-one
across current and earlier confirmed lines, and the bank date is not earlier
than approval. Every check counts operations so that no second expense appears.
"""
import json
import unittest
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select

from tests.test_bank_statement_api import BankStatementTests
from app.bank_statement_suspense import REQUEST, REQUEST_EARLY
from app.bank_statement_models import BankStatementLine
from app.bank_statement_request_number import PREDATES_APPROVAL
from app.db import Account, Budget, Ledger, PaymentRequest, Setting, User, engine, unit
from app.section_access import key
from app.services import today


class CfNumberMatchTests(BankStatementTests):
    # ---------- helpers ----------
    def day(self, shift=0):
        return str(today() + timedelta(days=shift))

    def cf_row(self, rid=None, number='1', date=None, amount='600.00', inn='300000002', line=6, purpose=None):
        row = self.bank_row(number, date=date, amount=amount, inn=inn, line=line)
        row['purpose'] = purpose if purpose is not None else f'Оплата по заявке CF-{rid:05d} по договору'
        return row

    def cf_source(self, rows, opening='1000.00'):
        days = [row['date'] for row in rows]
        debit = sum(Decimal(row['amount']) for row in rows if row['direction'] == 'out')
        source = self.source(rows)
        source.update(period_from=min(days), period_to=max(days + [self.date]), opening_balance=opening,
                      debit_total=f'{debit:.2f}', closing_balance=f'{Decimal(opening) - debit:.2f}')
        return source

    def move(self, rid, *, due=None, approved=None):
        with unit(True) as s:
            req = s.get(PaymentRequest, rid)
            if due is not None:
                req.due_date = today() + timedelta(days=due)
            if approved is not None:
                req.approved_at -= timedelta(days=approved)

    def exact_opening(self):
        # Site opening equals the statement opening, so the signed full
        # reconciliation path is available.
        with unit(True) as s:
            s.get(Account, self.acc).opening = 100000

    def payments(self, rid):
        with unit() as s:
            return list(s.scalars(select(Ledger).where(Ledger.request_id == rid)))

    def status(self, rid):
        with unit() as s:
            return s.get(PaymentRequest, rid).status

    def committed_review(self, rows):
        preview = self.preview(self.cf_source(rows))
        self.assertEqual(preview.status_code, 200, preview.text)
        done = self.commit(preview.json()['id'])
        self.assertEqual(done.status_code, 200, done.text)
        return preview.json()

    def reasons(self, batch_id):
        with unit() as s:
            return [line.reason for line in s.scalars(select(BankStatementLine).where(
                BankStatementLine.batch_id == batch_id).order_by(BankStatementLine.line))]

    def matches(self, rid, client=None):
        cl, h = client or self.payer
        return cl.get(f'/api/requests/{rid}/bank-matches', headers=h)

    # ---------- 2A: the CF key ----------
    def test_cf_with_other_date_pays_once_on_the_bank_date(self):
        rid = self.approved()
        self.exact_opening()
        self.move(rid, due=2, approved=3)
        bank_day = self.day(-2)
        preview = self.preview(self.cf_source([self.cf_row(rid, date=bank_day)]))
        self.assertEqual(preview.status_code, 200, preview.text)
        row = preview.json()['rows'][0]
        self.assertEqual((row['status'], row['request_id']), ('auto_pay_candidate', rid))
        self.assertEqual(row['request_version'], self.version_of(rid))
        self.assertTrue(preview.json()['full_reconciliation'], preview.text)
        self.assertEqual(self.payments(rid), [])
        done = self.commit(preview.json()['id'], confirm_account=True, confirm_currency=True,
                           preview_token=preview.json()['preview_token'])
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(done.json()['auto_paid'], 1)
        self.assertTrue(done.json()['full_reconciliation'], done.text)
        entries = self.payments(rid)
        self.assertEqual([(str(e.date), e.amount, e.kind) for e in entries], [(bank_day, 60000, 'out')])
        with unit() as s:
            req = s.get(PaymentRequest, rid)
            self.assertEqual(req.status, 'paid')
            self.assertNotEqual(str(req.due_date), bank_day)
            line = s.scalar(select(BankStatementLine).where(BankStatementLine.batch_id == preview.json()['id']))
            self.assertEqual((line.status, line.request_id, line.ledger_id), ('auto_paid', rid, entries[0].id))
        again = self.preview(self.cf_source([self.cf_row(rid, date=bank_day)]))
        self.assertEqual(again.json()['rows'][0]['status'], 'ambiguous_duplicate')
        self.assertEqual(self.commit(again.json()['id']).json()['auto_paid'], 0)
        self.assertEqual(len(self.payments(rid)), 1)

    def test_legacy_commit_pays_by_number_today_when_planned_later(self):
        rid = self.approved()
        self.move(rid, due=1)
        preview = self.preview(self.cf_source([self.cf_row(rid)]))
        self.assertEqual(preview.json()['rows'][0]['status'], 'auto_pay_candidate')
        self.assertEqual(self.commit(preview.json()['id']).json()['auto_paid'], 1)
        self.assertEqual([str(e.date) for e in self.payments(rid)], [self.date])

    def test_number_of_another_request_stays_in_review(self):
        rid = self.approved()
        self.move(rid, due=1)
        other = self.request('700')
        self.assertEqual(other.status_code, 200, other.text)
        other_id = other.json()['id']
        with unit(True) as s:
            s.get(PaymentRequest, other_id).counterparty_inn = '300000002'
        self.assertEqual(self.approve(other_id).status_code, 200)
        preview = self.preview(self.cf_source([self.cf_row(other_id)]))
        self.assertEqual(preview.status_code, 200, preview.text)
        row = preview.json()['rows'][0]
        self.assertEqual((row['status'], row['request_id']), ('review', None))
        # Planned date still matches, but the purpose names another request.
        self.move(rid, due=0)
        preview = self.preview(self.cf_source([self.cf_row(other_id, number='2')]))
        self.assertEqual(preview.json()['rows'][0]['status'], 'review')
        self.assertEqual(self.reasons(preview.json()['id']), ['Номер заявки в назначении не совпадает.'])
        self.assertEqual(self.commit(preview.json()['id']).json()['auto_paid'], 0)
        self.assertEqual((self.status(rid), self.status(other_id)), ('approved', 'approved'))
        self.assertEqual(self.payments(rid) + self.payments(other_id), [])

    def test_two_request_numbers_stay_in_review(self):
        rid = self.approved()
        self.move(rid, due=1)
        purpose = f'Оплата CF-{rid:05d} и CF-{rid + 1:05d}'
        preview = self.preview(self.cf_source([self.cf_row(purpose=purpose)]))
        self.assertEqual(preview.json()['rows'][0]['status'], 'review')
        self.assertEqual(self.reasons(preview.json()['id']), ['В назначении указано несколько заявок.'])
        self.assertEqual(self.commit(preview.json()['id']).json()['auto_paid'], 0)
        self.assertEqual(self.status(rid), 'approved')

    def test_number_with_another_inn_or_amount_stays_in_review(self):
        rid = self.approved()
        self.move(rid, due=1)
        for changed in ({'inn': '300000999'}, {'amount': '600.01'}):
            with self.subTest(**changed):
                preview = self.preview(self.cf_source([self.cf_row(rid, **changed)]))
                self.assertEqual(preview.json()['rows'][0]['status'], 'review')
                self.assertEqual(self.commit(preview.json()['id']).json()['auto_paid'], 0)
        self.assertEqual((self.status(rid), self.payments(rid)), ('approved', []))

    def test_bank_date_before_approval_stays_in_review_with_reason(self):
        rid = self.approved()
        preview = self.preview(self.cf_source([self.cf_row(rid, date=self.day(-1))]))
        row = preview.json()['rows'][0]
        self.assertEqual((row['status'], row['reason'], row['request_id']), ('review', PREDATES_APPROVAL, None))
        self.assertEqual(self.commit(preview.json()['id']).json()['auto_paid'], 0)
        cl, h = self.payer
        reviews = cl.get('/api/bank-statements/reviews', headers=h).json()['items']
        self.assertEqual([item['reason'] for item in reviews], [PREDATES_APPROVAL])
        self.assertEqual((self.status(rid), self.payments(rid)), ('approved', []))
        found = self.matches(rid)
        self.assertEqual(found.status_code, 200, found.text)
        item, = found.json()['items']
        self.assertTrue(item['debit_predates_approval'])
        self.assertEqual(found.json()['approved_on'], self.date)

    def test_early_reason_is_not_shown_to_a_reader_without_request_access(self):
        rid = self.approved()
        with unit(True) as s:
            user = s.scalar(select(User).where(User.username == 'statement_payer').execution_options(company_unscoped=True))
            s.add(Setting(key=key(self.company, user.id), value=json.dumps({'version': 1, 'sections': {'requests': 'hidden'}})))
        preview = self.preview(self.cf_source([self.cf_row(rid, date=self.day(-1))]))
        row = preview.json()['rows'][0]
        self.assertEqual(row['status'], 'review')
        self.assertNotEqual(row['reason'], PREDATES_APPROVAL)

    def test_two_lines_with_one_number_both_stay_in_review(self):
        rid = self.approved()
        self.move(rid, due=1)
        rows = [self.cf_row(rid, number='1'), self.cf_row(rid, number='2', line=7)]
        preview = self.preview(self.cf_source(rows))
        self.assertEqual([row['status'] for row in preview.json()['rows']], ['review', 'review'])
        self.assertEqual(self.commit(preview.json()['id']).json()['auto_paid'], 0)
        self.assertEqual((self.status(rid), self.payments(rid)), ('approved', []))

    def test_line_before_approval_makes_a_later_line_with_the_number_ambiguous(self):
        rid = self.approved()
        self.move(rid, due=1, approved=2)
        rows = [self.cf_row(rid, number='3', date=self.day(-3)), self.cf_row(rid, number='4', line=7)]
        preview = self.preview(self.cf_source(rows))
        self.assertEqual([row['status'] for row in preview.json()['rows']], ['review', 'review'])
        self.assertEqual(preview.json()['rows'][0]['reason'], PREDATES_APPROVAL)
        self.assertEqual(self.commit(preview.json()['id']).json()['auto_paid'], 0)
        self.assertEqual((self.status(rid), self.payments(rid)), ('approved', []))

    def test_number_in_an_earlier_confirmed_line_blocks_a_later_line(self):
        self.budget('100000')
        created = self.request('600')
        rid = created.json()['id']
        with unit(True) as s:
            s.get(PaymentRequest, rid).counterparty_inn = '300000002'
        self.move(rid, due=1)
        first = self.committed_review([self.cf_row(rid, number='1')])
        self.assertEqual(first['rows'][0]['status'], 'review')
        self.assertEqual(self.approve(rid).status_code, 200)
        preview = self.preview(self.cf_source([self.cf_row(rid, number='2')]))
        self.assertEqual(preview.json()['rows'][0]['status'], 'review')
        self.assertEqual(self.commit(preview.json()['id']).json()['auto_paid'], 0)
        self.assertEqual((self.status(rid), self.payments(rid)), ('approved', []))

    def test_hard_budget_of_the_bank_month_returns_line_to_review_with_error(self):
        rid = self.approved()
        self.move(rid, due=20)
        with unit() as s:
            self.assertNotEqual(str(s.get(PaymentRequest, rid).due_date)[:7], self.month)
        with unit(True) as s:
            budget = s.scalar(select(Budget).where(Budget.category_id == self.cat, Budget.month == self.month))
            budget.mode, budget.amount = 'hard', 10000
        preview = self.preview(self.cf_source([self.cf_row(rid)]))
        self.assertEqual(preview.json()['rows'][0]['status'], 'auto_pay_candidate')
        done = self.commit(preview.json()['id'])
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()['auto_paid'], done.json()['review']), (0, 1))
        with unit() as s:
            line = s.scalar(select(BankStatementLine).where(BankStatementLine.batch_id == preview.json()['id']))
            self.assertEqual((line.status, line.request_id, line.ledger_id), ('review', None, None))
            self.assertIn(f'Бюджет статьи на {self.month} превышен', line.reason)
            self.assertIn('Лимит жёсткий', line.reason)
        self.assertEqual((self.status(rid), self.payments(rid)), ('approved', []))

    # ---------- 2B: reprocessing an already confirmed statement ----------
    def test_reprocess_pays_by_number_in_a_committed_statement(self):
        self.exact_opening()
        self.budget('100000')
        created = self.request('600')
        rid = created.json()['id']
        with unit(True) as s:
            s.get(PaymentRequest, rid).counterparty_inn = '300000002'
        self.move(rid, due=2)
        first = self.committed_review([self.cf_row(rid)])
        line_id = first['rows'][0]['id']
        # 2.44.0: the check offers to post the debit «На разбор»; this statement was confirmed the old way and kept it.
        self.assertEqual((first['rows'][0]['status'], first['rows'][0]['suspense_hint']), ('outgoing_candidate', REQUEST))
        self.assertEqual(self.reasons(first['id'])[0][:3], 'Нет')
        self.assertEqual(self.approve(rid).status_code, 200)
        cl, h = self.payer
        listed = cl.get('/api/bank-statements/reprocess/batches', headers=h).json()['items']
        self.assertIn(first['id'], [item['id'] for item in listed])
        preview = cl.post(f"/api/bank-statements/{first['id']}/reprocess/preview", headers=h, json={})
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertTrue(preview.json()['full_reconciliation'], preview.text)
        row = next(row for row in preview.json()['rows'] if row['id'] == line_id)
        self.assertEqual((row['status'], row['request_id']), ('auto_pay_candidate', rid))
        self.assertEqual(self.payments(rid), [])
        body = {'preview_token': preview.json()['preview_token'], 'confirm': True}
        done = cl.post(f"/api/bank-statements/{first['id']}/reprocess/commit", headers=h, json=body)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(done.json()['posted'], 1)
        self.assertTrue(done.json()['full_reconciliation'], done.text)
        self.assertEqual([str(e.date) for e in self.payments(rid)], [self.date])
        self.assertEqual(self.status(rid), 'paid')
        replay = cl.post(f"/api/bank-statements/{first['id']}/reprocess/commit", headers=h, json=body)
        self.assertEqual(replay.status_code, 409, replay.text)
        self.assertEqual(len(self.payments(rid)), 1)

    def test_reprocess_keeps_a_debit_before_approval_in_review(self):
        self.exact_opening()
        rid = self.approved()
        first = self.committed_review([self.cf_row(rid, date=self.day(-1))])
        cl, h = self.payer
        preview = cl.post(f"/api/bank-statements/{first['id']}/reprocess/preview", headers=h, json={})
        self.assertEqual(preview.status_code, 200, preview.text)
        row = preview.json()['rows'][0]
        # 2.44.0: the money left the bank, so the debit is posted «На разбор»; the request is never paid by it
        # automatically — a person returns the line to review and matches it with the evidence.
        self.assertEqual((row['status'], row['suspense_hint'], row.get('request_id')), ('outgoing_candidate', REQUEST_EARLY, None))
        self.assertEqual(self.payments(rid), [])

    # ---------- 2C: «Найти оплату в выписках» ----------
    def test_card_search_found_and_not_found(self):
        rid = self.approved()
        empty = self.matches(rid)
        self.assertEqual(empty.status_code, 200, empty.text)
        self.assertEqual((empty.json()['items'], empty.json()['request_status']), ([], 'approved'))
        self.move(rid, due=1)
        source = self.committed_review([self.bank_row('1')])
        found = self.matches(rid)
        self.assertEqual(found.status_code, 200, found.text)
        item, = found.json()['items']
        self.assertEqual((item['line_id'], item['date'], item['amount'], item['document_number']),
                         (source['rows'][0]['id'], self.date, '600.00', '1'))
        self.assertEqual((item['date_differs'], item['numbers'], item['number_matches'], item['number_conflict'],
                          item['debit_predates_approval']), (True, [], False, False, False))
        self.assertEqual(found.json()['request_version'], self.version_of(rid))
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger)), 0)
        employee = self.make_user('employee', 'statement_employee')
        try:
            self.assertEqual(self.matches(rid, employee).status_code, 403)
        finally:
            employee[0].close()

    def test_card_search_marks_another_number(self):
        rid = self.approved()
        self.move(rid, due=1)
        self.committed_review([self.cf_row(purpose=f'Оплата CF-{rid + 5:05d}')])
        item, = self.matches(rid).json()['items']
        self.assertEqual((item['numbers'], item['number_matches'], item['number_conflict']),
                         ([f'CF-{rid + 5:05d}'], False, True))

    def test_server_refuses_to_match_a_line_naming_another_request(self):
        rid = self.approved()
        self.move(rid, due=1)
        self.committed_review([self.cf_row(purpose=f'Оплата CF-{rid + 5:05d}')])
        found = self.matches(rid).json()
        item, = found['items']
        cl, h = self.payer
        result = cl.post(f"/api/bank-statements/lines/{item['line_id']}/match", headers=h, json={
            'request_id': rid, 'request_version': found['request_version'], 'payment_date': item['date'],
            'confirm': True, 'note': 'Попытка сопоставить чужую строку'})
        self.assertEqual(result.status_code, 409, result.text)
        self.assertIn('номер другой заявки', result.json()['detail'])
        self.assertEqual((self.status(rid), self.payments(rid)), ('approved', []))
        listed = cl.get(f"/api/bank-statements/lines/{item['line_id']}/candidates", headers=h)
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()['items'], [])

    def test_card_search_hides_foreign_account_and_linked_lines(self):
        rid = self.approved()
        self.move(rid, due=1)
        second = self.post('/api/accounts', {'name': 'Second synthetic bank', 'kind': 'bank', 'currency': 'UZS',
                                             'opening': '1000.00', 'opening_date': self.day(-10)}).json()['id']
        foreign = self.preview({**self.cf_source([self.bank_row('9')]), 'account_number': '20200000000000000009'},
                               params={'account_id': second, 'currency': 'UZS'})
        self.assertEqual(foreign.status_code, 200, foreign.text)
        self.assertEqual(self.commit(foreign.json()['id']).status_code, 200)
        with unit() as s:
            line = s.scalar(select(BankStatementLine).where(BankStatementLine.batch_id == foreign.json()['id']))
            self.assertEqual((line.status, line.account_id), ('review', second))
        self.assertEqual(self.matches(rid).json()['items'], [])
        # Both lines wait for review; one is then matched to another request
        # and disappears from this card.
        other = self.request('600')
        other_id = other.json()['id']
        with unit(True) as s:
            s.get(PaymentRequest, other_id).counterparty_inn = '300000002'
        self.assertEqual(self.approve(other_id).status_code, 200)
        self.move(other_id, due=1)
        source = self.committed_review([self.bank_row('1'), self.bank_row('2', line=7)])
        self.assertEqual([row['status'] for row in source['rows']], ['review', 'review'])
        first, second_line = (row['id'] for row in source['rows'])
        self.assertEqual(sorted(item['line_id'] for item in self.matches(rid).json()['items']), sorted([first, second_line]))
        cl, h = self.payer
        linked = cl.post(f'/api/bank-statements/lines/{first}/match', headers=h, json={
            'request_id': other_id, 'request_version': self.version_of(other_id), 'confirm': True,
            'note': 'Сверено с банковской платёжкой'})
        self.assertEqual(linked.status_code, 200, linked.text)
        self.assertEqual([item['line_id'] for item in self.matches(rid).json()['items']], [second_line])

    def test_match_from_card_pays_on_the_bank_date_without_second_expense(self):
        rid = self.approved()
        self.move(rid, due=1, approved=3)
        bank_day = self.day(-2)
        self.committed_review([self.bank_row('1', date=bank_day)])
        found = self.matches(rid).json()
        item, = found['items']
        self.assertEqual(item['date'], bank_day)
        cl, h = self.payer
        body = {'request_id': rid, 'request_version': found['request_version'], 'payment_date': item['date'],
                'confirm': True, 'note': 'Найдено в карточке заявки по выписке'}
        result = cl.post(f"/api/bank-statements/lines/{item['line_id']}/match", headers=h, json=body)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual((result.json()['status'], result.json()['payment_date']), ('manual_paid', bank_day))
        self.assertEqual([str(e.date) for e in self.payments(rid)], [bank_day])
        self.assertEqual(self.status(rid), 'paid')
        self.assertEqual(self.matches(rid).json()['items'], [])
        repeat = cl.post(f"/api/bank-statements/lines/{item['line_id']}/match", headers=h, json=body)
        self.assertEqual(repeat.status_code, 409, repeat.text)
        self.assertEqual(len(self.payments(rid)), 1)

    def test_match_from_card_with_stale_version_is_rejected(self):
        rid = self.approved()
        self.move(rid, due=1)
        self.committed_review([self.bank_row('1')])
        found = self.matches(rid).json()
        item, = found['items']
        with unit(True) as s:
            s.get(PaymentRequest, rid).purpose = 'Synthetic purpose changed after the search'
        cl, h = self.payer
        result = cl.post(f"/api/bank-statements/lines/{item['line_id']}/match", headers=h, json={
            'request_id': rid, 'request_version': found['request_version'], 'payment_date': item['date'],
            'confirm': True, 'note': 'Найдено в карточке заявки по выписке'})
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual((self.status(rid), self.payments(rid)), ('approved', []))
        with unit() as s:
            self.assertEqual(s.get(BankStatementLine, item['line_id']).status, 'review')
        self.assertEqual([i['line_id'] for i in self.matches(rid).json()['items']], [item['line_id']])

    def test_card_search_of_a_paid_request_lists_nothing(self):
        rid = self.approved()
        paid = self.ledger('600', 'out', request_id=rid)
        self.assertEqual(paid.status_code, 200, paid.text)
        found = self.matches(rid)
        self.assertEqual((found.status_code, found.json()['items'], found.json()['request_status']), (200, [], 'paid'))


def tearDownModule():
    engine.dispose()


def load_tests(loader, tests, pattern):
    # Do not re-run inherited BankStatementTests and SiteTests here.
    return unittest.TestSuite(CfNumberMatchTests(name) for name in CfNumberMatchTests.__dict__ if name.startswith('test_'))
