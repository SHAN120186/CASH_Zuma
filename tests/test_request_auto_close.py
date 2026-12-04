"""2.47.0: a request is closed at its approval when a confirmed bank statement already shows its payment.

Synthetic data only.
"""
import unittest
from datetime import timedelta

from sqlalchemy import select

from tests.test_bank_statement_suspense import SuspenseTests
from app.bank_statement_guard import unreconciled_statements
from app.bank_statement_models import BankStatementLine
from app.db import Account, Audit, Category, Ledger, PaymentRequest, User, unit
from app.services import account_balance

PAY = dict(name='Supplier', inn='300000002', debit='600.00')


class AutoCloseTests(SuspenseTests):
    twin = False
    auto_close = True

    def pending(self, amount='600', days=5, inn='300000002'):
        self.budget('100000')
        response = self.request(amount, client=self.requester[0], headers=self.requester[1])
        self.assertEqual(response.status_code, 200, response.text)
        rid = response.json()['id']
        with unit(True) as s:
            req = s.get(PaymentRequest, rid)
            req.counterparty_inn = inn
            req.created_at -= timedelta(days=days)        # created before the bank paid it
        return rid

    def stays(self, rid):
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'approved')
            self.assertIsNone(s.scalar(select(Ledger.id).where(Ledger.request_id == rid)))

    def state(self, rid):
        with unit() as s:
            s.info['company_id'] = self.company
            req = s.get(PaymentRequest, rid)
            entries = list(s.scalars(select(Ledger).where(Ledger.account_id == self.acc, Ledger.kind == 'out',
                                                          Ledger.amount == 60000)))
            line = s.scalar(select(BankStatementLine).where(BankStatementLine.document_number == 'PAY-1'))
            return dict(status=req.status, payments=[(e.request_id, str(e.date), e.category_id) for e in entries],
                        line=(line.status, line.request_id), book=account_balance(s, s.get(Account, self.acc)),
                        marks=len(unreconciled_statements(s, s.get(Account, self.acc))), category=req.category_id,
                        audit=s.scalar(select(Audit.id).where(Audit.entity == 'request', Audit.entity_id == str(rid),
                                                              Audit.action.like('Заявка закрыта автоматически%'))))

    def test_debit_waiting_on_review_closes_the_request_at_approval(self):
        rid = self.pending()                                    # on approval while the statement is confirmed
        checked = self.loaded(self.built([dict(PAY, doc='PAY-1')], day_from=self.day(-2)), actor=self.accountant)
        self.assertEqual(checked['rows'][0]['status'], 'review')
        self.assertEqual(self.approve(rid).status_code, 200)
        state = self.state(rid)
        self.assertEqual(state['status'], 'paid')
        self.assertEqual(state['payments'], [(rid, str(self.day(-2)), state['category'])])    # the bank date, once
        self.assertEqual((state['line'], state['book'], state['marks']), (('auto_paid', rid), 99940000, 0))
        self.assertIsNotNone(state['audit'])

    def test_debit_posted_to_sort_becomes_the_requests_payment(self):
        checked = self.loaded(self.built([dict(PAY, doc='PAY-1')], day_from=self.day(-2)), actor=self.accountant)
        self.assertEqual(checked['rows'][0]['status'], 'outgoing_candidate')     # nobody can name it yet
        rid = self.pending()
        self.assertEqual(self.approve(rid).status_code, 200)
        state = self.state(rid)
        self.assertEqual((state['status'], state['line'], state['book'], state['marks']),
                         ('paid', ('manual_paid', rid), 99940000, 0))
        self.assertEqual(state['payments'], [(rid, str(self.day(-2)), state['category'])])    # no second expense

    def test_two_similar_debits_leave_the_request_approved(self):
        self.loaded(self.built([dict(PAY, doc='PAY-1'), dict(PAY, doc='PAY-2')], day_from=self.day(-2)),
                    actor=self.accountant)
        rid = self.pending()
        self.assertEqual(self.approve(rid).status_code, 200)
        self.stays(rid)

    def test_debit_naming_another_request_is_not_taken(self):
        rid = self.pending()
        self.loaded(self.built([dict(PAY, doc='PAY-1', purpose=f'Оплата по счёту CF-{rid + 50:05d}')],
                               day_from=self.day(-2)), actor=self.accountant)
        self.assertEqual(self.approve(rid).status_code, 200)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'approved')

    def test_without_a_statement_nothing_changes(self):
        rid = self.pending()
        self.assertEqual(self.approve(rid).status_code, 200)
        self.stays(rid)

    def test_debit_before_the_request_existed_is_not_taken(self):
        # A regular payee is paid the same amount every month: last month's unsorted debit is not this payment.
        self.loaded(self.built([dict(PAY, doc='PAY-1')], day_from=self.day(-9)), actor=self.accountant)
        rid = self.pending()
        self.assertEqual(self.approve(rid).status_code, 200)
        self.stays(rid)

    def test_operation_recorded_by_hand_that_day_keeps_the_request_open(self):
        rid = self.pending()
        self.loaded(self.built([dict(PAY, doc='PAY-1')], day_from=self.day(-2)), actor=self.accountant)
        response = self.post('/api/ledger', {'account_id': self.acc, 'category_id': self.cat, 'kind': 'out',
                                             'amount': '600', 'date': str(self.day(-2)), 'reference': 'PAY-1',
                                             'counterparty': 'Supplier', 'note': 'Synthetic manual record of PAY-1'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.approve(rid).status_code, 200)
        self.stays(rid)
        with unit() as s:
            self.assertEqual(s.scalar(select(BankStatementLine.status).where(BankStatementLine.document_number == 'PAY-1')),
                             'review')

    def test_twin_request_paid_by_hand_without_bank_proof_is_a_rival(self):
        first = self.pending()
        self.assertEqual(self.approve(first).status_code, 200)
        with unit(True) as s:                                   # approved a few days ago
            req = s.get(PaymentRequest, first)
            req.approved_at -= timedelta(days=4)
        with unit() as s:
            version = s.get(PaymentRequest, first).version
        paid = self.ledger('600', 'out', reference='PP-77', request_id=first, request_version=version,
                           date=str(self.day(-1)))
        self.assertEqual(paid.status_code, 200, paid.text)
        second = self.pending()
        self.loaded(self.built([dict(PAY, doc='PAY-1')], day_from=self.day(-2)), actor=self.accountant)
        self.assertEqual(self.approve(second).status_code, 200)
        self.stays(second)

    def test_look_alike_request_on_approval_is_a_rival(self):
        self.loaded(self.built([dict(PAY, doc='PAY-1')], day_from=self.day(-2)), actor=self.accountant)
        rid = self.pending()
        self.pending()                                          # the same payee and amount, still on approval
        self.assertEqual(self.approve(rid).status_code, 200)
        self.stays(rid)

    def test_payment_to_the_company_itself_is_not_taken(self):
        rid = self.pending('50', inn='300000001')               # the company's own INN
        self.loaded(self.built([dict(doc='OWN-1', name='Synthetic own account', inn='300000001',
                                     acc='20200000000000000099', debit='50.00', purpose='Перевод собственных средств')],
                               day_from=self.day(-2)), actor=self.accountant)
        self.assertEqual(self.approve(rid).status_code, 200)
        self.stays(rid)

    def test_automatic_link_can_be_undone(self):
        self.loaded(self.built([dict(PAY, doc='PAY-1')], day_from=self.day(-2)), actor=self.accountant)
        rid = self.pending()
        self.assertEqual(self.approve(rid).json()['status'], 'paid')
        with unit() as s:
            line = s.scalar(select(BankStatementLine).where(BankStatementLine.document_number == 'PAY-1'))
            version = s.get(PaymentRequest, rid).version
        client, headers = self.stage_user('finance')
        response = client.post(f'/api/bank-statements/lines/{line.id}/request-link/unlink', headers=headers, json={
            'request_id': rid, 'request_version': version, 'reason': 'Synthetic wrong automatic link', 'confirm': True})
        self.assertEqual(response.status_code, 200, response.text)
        self.stays(rid)
        state = self.state(rid)
        self.assertEqual((state['line'], state['book']), (('auto_outgoing_posted', None), 99940000))


class OtherCardTests(AutoCloseTests):
    """Another bank card of the company holds a manual record of the same debit."""

    def setUp(self):
        super().setUp()
        with unit(True) as s:
            user = s.scalar(select(User).where(User.username == 'admin'))
            other = Account(company_id=self.company, name='Synthetic other bank card', kind='bank', currency='UZS',
                            opening=100000000, opening_date=self.day(-10), created_by=user.id)
            s.add(other); s.flush()
            s.add(Ledger(account_id=other.id, category_id=self.cat, kind='out', amount=60000, date=self.day(-2),
                         counterparty='Supplier', reference='PAY-1', note='Synthetic manual record on another card',
                         creator_id=user.id))

    def test_record_on_another_card_keeps_the_request_open(self):
        rid = self.pending()
        self.loaded(self.built([dict(PAY, doc='PAY-1')], day_from=self.day(-2)), actor=self.accountant)
        self.assertEqual(self.approve(rid).status_code, 200)
        self.stays(rid)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(AutoCloseTests(name) for name in loader.getTestCaseNames(AutoCloseTests)
                               if name in vars(AutoCloseTests))
    suite.addTests(OtherCardTests(name) for name in loader.getTestCaseNames(OtherCardTests) if name in vars(OtherCardTests))
    return suite


if __name__ == '__main__':
    unittest.main()
