"""2.47.0: a request is closed at its approval when a confirmed bank statement already shows its payment.

Synthetic data only.
"""
import unittest

from sqlalchemy import select

from tests.test_bank_statement_suspense import SuspenseTests
from app.bank_statement_guard import unreconciled_statements
from app.bank_statement_models import BankStatementLine
from app.db import Account, Audit, Category, Ledger, PaymentRequest, unit
from app.services import account_balance

PAY = dict(name='Supplier', inn='300000002', debit='600.00')


class AutoCloseTests(SuspenseTests):
    twin = False

    def pending(self, amount='600'):
        self.budget('100000')
        response = self.request(amount, client=self.requester[0], headers=self.requester[1])
        self.assertEqual(response.status_code, 200, response.text)
        rid = response.json()['id']
        with unit(True) as s:
            s.get(PaymentRequest, rid).counterparty_inn = '300000002'
        return rid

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
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'approved')
            self.assertIsNone(s.scalar(select(Ledger.id).where(Ledger.request_id == rid)))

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
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'approved')


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(AutoCloseTests(name) for name in loader.getTestCaseNames(AutoCloseTests) if name in vars(AutoCloseTests))


if __name__ == '__main__':
    unittest.main()
