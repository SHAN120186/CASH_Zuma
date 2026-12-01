"""2.44.0 «На разбор»: a confirmed statement posts every movement; only a doubt of double counting waits (synthetic)."""
import unittest
from datetime import date, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from tests.test_bank_partial_posting import PartialPostingTests
from app.bank_statement_guard import unreconciled_statements
from app.bank_statement_line_group import payee_inns, pays_inn
from app.bank_statement_models import BankStatementLine
from app.bank_statement_suspense import OWN_OUT, RELEASE_ACTION, REQUEST, RETURNED
from app.db import Account, Audit, Category, Ledger, PaymentRequest, User, unit
from app.services import account_balance, post_ledger

REASON = 'Перевод оформлен вручную позже выписки'


class SuspenseTests(PartialPostingTests):
    twin = False  # nothing is recorded by hand elsewhere: the unclear debit is only unclear

    def posted(self):
        """The statement with a debit to the company's own INN is confirmed: nothing waits on review."""
        checked = self.partial_preview()
        result = self.confirmed(checked, self.cat)
        self.assertEqual(result.status_code, 200, result.text)
        return checked, result.json()

    def own_line(self, s):
        return s.scalar(select(BankStatementLine).where(BankStatementLine.document_number == 'PENDING-OWN'))

    def to_sort(self):
        result = self.client.get('/api/bank-statements/outgoing-unallocated', headers=self.h)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()['items']

    def release(self, item, reason=REASON, actor=None, confirm=True):
        client, headers = actor or (self.client, self.h)
        return client.post(f"/api/bank-statements/lines/{item['id']}/suspense/release", headers=headers,
                           json={'edit_token': item['edit_token'], 'reason': reason, 'confirm': confirm})

    def test_unclear_debit_is_posted_to_sort_and_the_book_equals_the_bank(self):
        checked = self.partial_preview()
        summary = checked['posting_summary']
        self.assertTrue(checked['full_reconciliation'])
        self.assertEqual(summary['ready'], {'count': 3, 'credit_total': '200.00', 'debit_total': '70.00'})
        self.assertEqual(summary['pending'], {'count': 0, 'credit_total': '0.00', 'debit_total': '0.00'})
        own = checked['rows'][2]
        self.assertEqual((own['status'], own['posting_state'], own['suspense_hint'], own['category_source']),
                         ('outgoing_candidate', 'ready', OWN_OUT, 'unclassified_out'))
        self.assert_hold(0)
        result = self.confirmed(checked, self.cat)
        self.assertEqual(result.status_code, 200, result.text)
        data = result.json()
        self.assertTrue(data['full_reconciliation'])
        self.assertEqual((data['auto_income'], data['auto_fee'], data['auto_outgoing'], data['review']), (1, 1, 1, 0))
        # «На разбор» = everything still in «Не распределено»: the receipt without an article and the unclear debit.
        self.assertEqual(data['suspense'], {'count': 2, 'credit_total': '200.00', 'debit_total': '50.00'})
        self.assertEqual(data['posting_summary']['bank_closing'], data['posting_summary']['ledger_closing'])
        self.assert_hold(0)
        with unit() as s:
            s.info['company_id'] = self.company
            account = s.get(Account, self.acc)
            self.assertEqual(account_balance(s, account), 100013000)  # the bank closing balance, to the tiyin
            self.assertEqual(unreconciled_statements(s, account), [])  # no red notice on the bank card
            line = self.own_line(s)
            entry = s.get(Ledger, line.ledger_id)
            category = s.get(Category, entry.category_id)
            self.assertEqual((line.status, line.reason), ('auto_outgoing_posted', OWN_OUT))
            self.assertEqual((entry.kind, entry.amount, entry.to_account_id, entry.request_id, category.activity),
                             ('out', 5000, None, None, 'unclassified'))
        items = self.to_sort()
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0]['hint'], items[0]['can_release'], items[0]['purpose']),
                         (OWN_OUT, True, 'Synthetic own transfer needs evidence'))
        # A second confirmation or recheck posts nothing twice.
        retry = self.reprocess(checked['id'], self.recheck(checked['id']))
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual((retry.json()['posted'], retry.json()['full_reconciliation']), (0, True))
        with unit() as s:
            self.assertEqual(len(list(s.scalars(select(Ledger)))), 3)

    def test_release_returns_the_line_to_review_and_the_recheck_posts_it_again(self):
        checked, _ = self.posted()
        item = self.to_sort()[0]
        self.assertEqual(self.release(item, confirm=False).status_code, 422)
        self.assertEqual(self.release(item, reason='коротко').status_code, 422)
        self.assertEqual(self.release({**item, 'edit_token': '0' * 64}).status_code, 409)
        result = self.release(item)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['status'], 'review')
        self.assert_hold(5000)  # the debit waits again and is held from the available funds
        with unit() as s:
            s.info['company_id'] = self.company
            account = s.get(Account, self.acc)
            self.assertEqual(account_balance(s, account), 100018000)
            self.assertEqual(len(unreconciled_statements(s, account)), 1)
            line = self.own_line(s)
            self.assertEqual((line.status, line.ledger_id, line.reason), ('review', None, RETURNED))
            cancelled = s.get(Ledger, item['ledger_id'])
            inverse = s.scalar(select(Ledger).where(Ledger.reversal_of == cancelled.id))
            self.assertEqual(cancelled.reference, f'BANK-{line.fingerprint}~R{cancelled.id}')
            self.assertEqual((inverse.kind, inverse.amount, inverse.date), ('in', 5000, cancelled.date))
            audit = s.scalar(select(Audit).where(Audit.action == RELEASE_ACTION, Audit.entity_id == str(line.id)))
            self.assertIn(REASON, audit.detail)
        self.assertEqual(self.to_sort(), [])
        self.assertEqual(self.release(item).status_code, 409)  # nothing to return twice
        # Linked to nothing, the line is posted «На разбор» again: it never stays in limbo.
        again = self.recheck(checked['id'])
        row = next(r for r in again['rows'] if r['document_number'] == 'PENDING-OWN')
        self.assertEqual((row['status'], row['posting_state'], row['suspense_hint']), ('outgoing_candidate', 'ready', OWN_OUT))
        done = self.reprocess(checked['id'], again)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()['posted'], done.json()['full_reconciliation']), (1, True))
        self.assert_hold(0)
        with unit() as s:
            s.info['company_id'] = self.company
            self.assertEqual(account_balance(s, s.get(Account, self.acc)), 100013000)
            line = self.own_line(s)
            self.assertEqual((line.status, line.reason), ('auto_outgoing_posted', OWN_OUT))
            self.assertEqual(s.get(Ledger, line.ledger_id).reference, 'BANK-' + line.fingerprint)

    def test_operation_recorded_by_hand_later_is_linked_after_release_without_a_second_expense(self):
        checked, _ = self.posted()
        with unit(True) as s:
            s.info['company_id'] = self.company
            user = s.scalar(select(User).where(User.role == 'admin'))
            day = date.fromisoformat(self.date)
            # The real operation, recorded by hand after the statement: the same day, amount, document and payee.
            manual = post_ledger(s, user, SimpleNamespace(account_id=self.acc, to_account_id=None, category_id=self.cat,
                kind='out', amount='50.00', date=day, counterparty='Synthetic own uncertain movement',
                reference='PENDING-OWN', note='Synthetic manual record made after the statement',
                request_id=None, request_version=None, receipt_id=None))
            manual_id = manual.id
            # The book is now below the bank by the double: exactly what a person must repair.
            self.assertEqual(account_balance(s, s.get(Account, self.acc)), 100008000)
        result = self.release(self.to_sort()[0])
        self.assertEqual(result.status_code, 200, result.text)
        again = self.recheck(checked['id'])
        row = next(r for r in again['rows'] if r['document_number'] == 'PENDING-OWN')
        self.assertEqual((row['status'], row['ledger_id']), ('other_matched_candidate', manual_id))
        done = self.reprocess(checked['id'], again)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()['posted'], done.json()['linked'], done.json()['full_reconciliation']), (0, 1, True))
        with unit() as s:
            s.info['company_id'] = self.company
            account = s.get(Account, self.acc)
            self.assertEqual(account_balance(s, account), 100013000)
            self.assertEqual(unreconciled_statements(s, account), [])
            line = self.own_line(s)
            self.assertEqual((line.status, line.ledger_id), ('other_matched', manual_id))

    def test_sorted_line_and_other_roles_cannot_release(self):
        self.posted()
        item = self.to_sort()[0]
        self.assertEqual(self.release(item, actor=self.requester).status_code, 403)
        anonymous = self.client.post(f"/api/bank-statements/lines/{item['id']}/suspense/release",
                                     json={'edit_token': item['edit_token'], 'reason': REASON, 'confirm': True})
        self.assertIn(anonymous.status_code, (401, 403))
        named = self.client.post(f"/api/bank-statements/lines/{item['id']}/outgoing-category", headers=self.h,
            json={'category_id': self.cat, 'edit_token': item['edit_token'], 'reason': 'Это зарплата сотрудников'})
        self.assertEqual(named.status_code, 200, named.text)
        with unit() as s:
            self.assertEqual(self.own_line(s).reason, '')  # the article answers the hint
        self.assertEqual(self.to_sort(), [])
        self.assertEqual(self.release(item).status_code, 409)
        with unit() as s:
            self.assertEqual(len(list(s.scalars(select(Ledger)))), 3)

    def test_debit_like_an_approved_request_is_posted_to_sort_then_linked_without_a_second_expense(self):
        rid = self.approved()
        with unit(True) as s:
            # The bank paid on another day than planned and named no request number: not an exact match.
            s.get(PaymentRequest, rid).due_date = date.fromisoformat(self.date) + timedelta(days=3)
        response = self.payment_preview(self.statement(), self.cat)
        self.assertEqual(response.status_code, 200, response.text)
        checked = response.json()
        row = next(r for r in checked['rows'] if r['document_number'] == 'PAY001')
        self.assertEqual((row['status'], row['suspense_hint'], row.get('request_id')), ('outgoing_candidate', REQUEST, None))
        done = self.payment_confirmed(checked, self.cat)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertTrue(done.json()['full_reconciliation'])
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'approved')
            self.assertEqual(len(list(s.scalars(select(Ledger)))), 3)
            self.assertEqual(account_balance(s, s.get(Account, self.acc)), 99958000)  # the bank closing balance
        # The fact by hand would count the money twice: it is refused and points at the posted debit.
        cl, h = self.accountant
        fact = cl.post('/api/ledger', headers=h, json={'account_id': self.acc, 'category_id': self.cat, 'kind': 'out',
            'amount': '600', 'date': self.date, 'reference': 'MANUAL-600', 'note': 'Оплата по заявке', 'request_id': rid})
        self.assertEqual(fact.status_code, 409, fact.text)
        self.assertIn('уже учтено выпиской', fact.json()['detail'])
        # «Закрыть оплаченные по выпискам»: one click links the posted debit, the request is paid on the bank date.
        preview = cl.post('/api/bank-statements/request-links/company/preview', headers=h, json={})
        self.assertEqual(preview.status_code, 200, preview.text)
        ready, = preview.json()['ready']
        self.assertEqual((ready['kind'], ready['request_id']), ('link', rid))
        closed = cl.post('/api/bank-statements/request-links/company/commit', headers=h, json={
            'token': preview.json()['token'], 'line_ids': [ready['line_id']], 'pay_line_ids': [], 'pairs': [],
            'reason': 'Оплата банком на другую дату, чем в заявке', 'confirm': True})
        self.assertEqual(closed.status_code, 200, closed.text)
        self.assertEqual((closed.json()['linked'], closed.json()['paid']), (1, 0))
        with unit() as s:
            s.info['company_id'] = self.company
            payment = s.scalar(select(Ledger).where(Ledger.request_id == rid))
            line = s.get(BankStatementLine, ready['line_id'])
            self.assertEqual((s.get(PaymentRequest, rid).status, str(payment.date), payment.amount), ('paid', self.date, 60000))
            self.assertEqual((line.status, line.reason, line.ledger_id), ('manual_paid', '', payment.id))
            self.assertEqual(len(list(s.scalars(select(Ledger)))), 3)  # no second expense
            self.assertEqual(account_balance(s, s.get(Account, self.acc)), 99958000)
            self.assertEqual(unreconciled_statements(s, s.get(Account, self.acc)), [])

    def test_approved_requests_reservation_does_not_veto_a_bank_debit(self):
        # Almost all money is reserved by an approved request: the debit of the bank is a fact and is still recorded.
        self.budget('200000000')
        response = self.request('999900', client=self.requester[0], headers=self.requester[1])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.approve(response.json()['id']).status_code, 200)
        _, data = self.posted()
        self.assertTrue(data['full_reconciliation'])
        self.assertEqual((data['auto_outgoing'], data['review']), (1, 0))


class TreasuryPayeeTests(unittest.TestCase):
    """A payment through the State Treasury single account pays the INN named in its purpose (owner, 01.12.2026)."""
    def line(self, inn='201122919', account='23402000300100001010', purpose='09510~400110860262667094100079001~300000002~customs'):
        return SimpleNamespace(correspondent_inn=inn, correspondent_account=account, purpose=purpose)

    def test_payee_of_a_treasury_purpose(self):
        self.assertEqual(payee_inns(self.line()), {'201122919', '300000002'})
        self.assertTrue(pays_inn(self.line(), '300000002'))
        self.assertFalse(pays_inn(self.line(), '300000009'))
        self.assertFalse(pays_inn(self.line(), ''))

    def test_placeholder_and_ordinary_lines(self):
        placeholder = self.line(purpose='09510~400110860262667094100079001~000000000~customs')
        self.assertEqual(payee_inns(placeholder), {'201122919'})
        ordinary = self.line(inn='300000005', account='20208000900100001010', purpose='09510~1~300000002~text')
        self.assertEqual(payee_inns(ordinary), {'300000005'})
        self.assertEqual(payee_inns(self.line(inn='', account='', purpose='')), set())


def load_tests(loader, tests, pattern):
    # Only the tests written here: the inherited ones run in their own modules.
    suite = unittest.TestSuite()
    for case in (SuspenseTests, TreasuryPayeeTests):
        suite.addTests(case(name) for name in loader.getTestCaseNames(case) if name in vars(case))
    return suite


if __name__ == '__main__':
    unittest.main()
