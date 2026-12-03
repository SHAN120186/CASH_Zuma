"""2.46.0: «Заменить выписку» — a bank file that repeats a confirmed statement and adds later days extends it.

Synthetic data only.
"""
import unittest

from sqlalchemy import select

from tests.test_bank_statement_suspense import SuspenseTests
from app.bank_statement_guard import unreconciled_statements
from app.bank_statement_models import BankStatementBatch, BankStatementLine
from app.db import Account, Ledger, unit
from app.services import account_balance

OWN = dict(acc='20200000000000000099', name='Synthetic Company', inn='300000001')
BUYER = dict(name='Synthetic Buyer', inn='300000003')
SUPPLIER = dict(name='Synthetic Supplier', inn='300000005')


class ExtendTests(SuspenseTests):
    twin = True   # a 50.00 own debit of this card waits (the same sum is recorded by hand on another card)

    def book(self):
        with unit() as s:
            s.info['company_id'] = self.company
            return account_balance(s, s.get(Account, self.acc))

    def marks(self):
        with unit() as s:
            s.info['company_id'] = self.company
            return len(unreconciled_statements(s, s.get(Account, self.acc)))

    def old_rows(self):
        return [dict(OWN, doc='WAIT1', debit='50.00', day=self.day(-3)),
                dict(BUYER, doc='INC1', credit='200.00', day=self.day(-3)),
                dict(SUPPLIER, doc='OUT1', debit='30.00', day=self.day(-2))]

    def confirmed_old(self):
        checked = self.loaded(self.built(self.old_rows(), day_from=self.day(-3), day_to=self.day(-2)))
        self.assertEqual((checked['result']['auto_income'], checked['result']['auto_outgoing'], checked['result']['review']),
                         (1, 1, 1))
        return checked

    def draft_of_month(self, extra=None, opening='1000000.00'):
        rows = self.old_rows() + (extra if extra is not None else [
            dict(BUYER, doc='INC2', credit='300.00', day=self.day(-1)),
            dict(SUPPLIER, doc='OUT2', debit='70.00', day=self.day())])
        return self.loaded(self.built(rows, opening=opening, day_from=self.day(-3), day_to=self.day()), commit=False)

    def extend(self, draft_id, client=None):
        cl, h = client or (self.client, self.h)
        seen = cl.post(f'/api/bank-statements/{draft_id}/extend/preview', headers=h)
        if seen.status_code != 200:
            return seen, None
        done = cl.post(f'/api/bank-statements/{draft_id}/extend/commit', headers=h,
                       json={'token': seen.json()['token'], 'confirm': True})
        return seen, done

    def test_month_file_extends_the_confirmed_statement_and_keeps_its_work(self):
        old = self.confirmed_old()
        with unit() as s:
            kept = {line.id: (line.status, line.ledger_id) for line in s.scalars(
                select(BankStatementLine).where(BankStatementLine.batch_id == old['id']))}
            operations = len(list(s.scalars(select(Ledger).where(Ledger.account_id == self.acc))))
        draft = self.draft_of_month()
        self.assertEqual(sum(row['status'] == 'ambiguous_duplicate' for row in draft['rows']), 3)   # the repeated days
        seen, done = self.extend(draft['id'])
        self.assertEqual(seen.status_code, 200, seen.text)
        self.assertEqual((seen.json()['target_id'], seen.json()['kept_lines'], seen.json()['new_lines'],
                          seen.json()['new_credit_total'], seen.json()['new_debit_total']),
                         (old['id'], 3, 2, '300.00', '70.00'))
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()['added_lines'], done.json()['period_to']), (2, str(self.day())))
        with unit() as s:
            batch = s.get(BankStatementBatch, old['id'])
            lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == old['id'])))
            self.assertEqual((batch.period_to, batch.closing, batch.credit_total, batch.debit_total),
                             (self.day(), 100035000, 50000, 15000))
            self.assertEqual(s.get(BankStatementBatch, draft['id']).status, 'deleted')
            # the work on the old lines is untouched; no operation was created or reversed
            self.assertEqual({line.id: (line.status, line.ledger_id) for line in lines if line.id in kept}, kept)
            self.assertEqual(len(list(s.scalars(select(Ledger).where(Ledger.account_id == self.acc)))), operations)
            self.assertEqual(sorted(line.document_number for line in lines if line.id not in kept), ['INC2', 'OUT2'])
        # The usual recheck posts the new days; one statement covers the whole period.
        done = self.reprocess(old['id'], self.recheck(old['id']))
        self.assertEqual((done.status_code, done.json()['posted'], done.json()['review']), (200, 2, 1))
        self.assertEqual(self.book(), 100035000 + 5000)     # bank closing + the debit still waiting
        history = self.client.get('/api/bank-statements/history', headers=self.h).json()['items']
        self.assertEqual([item['id'] for item in history], [old['id']])
        self.assertEqual(self.marks(), 1)
        # nothing twice on another recheck
        again = self.reprocess(old['id'], self.recheck(old['id']))
        self.assertEqual(again.json()['posted'], 0)

    def test_later_movements_of_the_last_day_are_added_too(self):
        # The old file was taken during its last day; the bank file of the month holds two more movements of that day.
        old = self.confirmed_old()
        draft = self.draft_of_month(extra=[dict(BUYER, doc='INC-LATE', credit='40.00', day=self.day(-2)),
                                           dict(SUPPLIER, doc='OUT-LATE', debit='15.00', day=self.day(-2)),
                                           dict(BUYER, doc='INC2', credit='300.00', day=self.day(-1))])
        seen, done = self.extend(draft['id'])
        self.assertEqual(seen.status_code, 200, seen.text)
        self.assertEqual((seen.json()['kept_lines'], seen.json()['new_lines']), (3, 3))
        self.assertEqual(done.status_code, 200, done.text)
        result = self.reprocess(old['id'], self.recheck(old['id']))
        self.assertEqual((result.status_code, result.json()['posted'], result.json()['review']), (200, 3, 1))
        self.assertEqual(self.book(), 100044500 + 5000)

    def test_extra_line_on_an_earlier_day_is_refused(self):
        self.confirmed_old()
        draft = self.draft_of_month(extra=[dict(BUYER, doc='INC-OLD', credit='40.00', day=self.day(-3)),
                                           dict(BUYER, doc='INC2', credit='300.00', day=self.day(-1))])
        seen, _ = self.extend(draft['id'])
        self.assertEqual(seen.status_code, 409, seen.text)
        self.assertIn('Банк изменил строки прошлых дней', seen.json()['detail'])

    def test_accountant_who_uploaded_the_file_can_extend(self):
        self.confirmed_old()
        draft = self.loaded(self.built(self.old_rows() + [dict(BUYER, doc='INC2', credit='300.00', day=self.day(-1))],
                                       day_from=self.day(-3), day_to=self.day(-1)), actor=self.accountant, commit=False)
        seen, done = self.extend(draft['id'], self.accountant)
        self.assertEqual((seen.status_code, done.status_code), (200, 200), (seen.text, done and done.text))

    def test_changed_past_day_is_refused(self):
        self.confirmed_old()
        rows = self.old_rows()
        rows[2] = dict(rows[2], purpose='Другое назначение')                 # the bank rewrote a past line
        draft = self.loaded(self.built(rows + [dict(BUYER, doc='INC2', credit='300.00', day=self.day(-1))],
                                       day_from=self.day(-3), day_to=self.day(-1)), commit=False)
        seen, _ = self.extend(draft['id'])
        self.assertEqual(seen.status_code, 409, seen.text)
        self.assertIn('Банк изменил строки прошлых дней', seen.json()['detail'])

    def test_other_start_or_opening_is_refused(self):
        self.confirmed_old()
        draft = self.loaded(self.built(self.old_rows()[2:] + [dict(BUYER, doc='INC2', credit='300.00', day=self.day(-1))],
                                       opening='1000150.00', day_from=self.day(-2), day_to=self.day(-1)), commit=False)
        seen, _ = self.extend(draft['id'])
        self.assertEqual(seen.status_code, 409, seen.text)
        self.assertIn('того же дня и того же остатка', seen.json()['detail'])

    def test_file_without_new_days_or_without_a_confirmed_statement_is_refused(self):
        draft = self.draft_of_month()
        seen, _ = self.extend(draft['id'])
        self.assertEqual(seen.status_code, 409, seen.text)
        self.assertIn('Подтверждённой выписки за эти дни нет', seen.json()['detail'])
        self.confirmed_old()
        shorter = self.loaded(self.built(self.old_rows()[:2], day_from=self.day(-3), day_to=self.day(-3)), commit=False)
        seen, _ = self.extend(shorter['id'])
        self.assertEqual(seen.status_code, 409, seen.text)
        self.assertIn('короче выписки', seen.json()['detail'])

    def test_stale_token_is_refused(self):
        old = self.confirmed_old()
        draft = self.draft_of_month()
        seen = self.client.post(f"/api/bank-statements/{draft['id']}/extend/preview", headers=self.h)
        self.assertEqual(seen.status_code, 200, seen.text)
        self.reprocess(old['id'], self.recheck(old['id']))                    # nothing changes: same token
        item = next(i for i in self.to_sort() if i['document_number'] == 'OUT1')
        self.assertEqual(self.release(item).status_code, 200)                 # the old statement changed
        done = self.client.post(f"/api/bank-statements/{draft['id']}/extend/commit", headers=self.h,
                                json={'token': seen.json()['token'], 'confirm': True})
        self.assertEqual(done.status_code, 409, done.text)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(ExtendTests(name) for name in loader.getTestCaseNames(ExtendTests) if name in vars(ExtendTests))


if __name__ == '__main__':
    unittest.main()
