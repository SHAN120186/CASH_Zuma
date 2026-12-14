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

    def wider(self, opening='999990.00', extra=()):
        rows = [dict(BUYER, doc='PREFIX', credit='10.00', day=self.day(-5)),
                *self.old_rows(), *extra,
                dict(BUYER, doc='LATE', credit='30.00', day=self.day(-2)),
                dict(SUPPLIER, doc='NEW', debit='20.00', day=self.day(-1))]
        return self.loaded(self.built(rows, opening=opening, day_from=self.day(-5), day_to=self.day()), commit=False)

    def test_earlier_start_checks_bridge_preserves_history_and_replays_once(self):
        old = self.confirmed_old()
        draft = self.wider()
        before = self.book()
        seen, done = self.extend(draft['id'])
        self.assertEqual(seen.status_code, 200, seen.text)
        plan = seen.json()
        self.assertEqual((plan['kept_lines'],plan['new_lines'],plan['last_day_added']), (3,2,1))
        self.assertEqual(plan['new_period'], [str(self.day(-3)),str(self.day())])
        self.assertEqual([d['added'] for d in plan['days']], [1,1,0])
        self.assertEqual([d['bank'] for d in plan['days']], ['1000150.00','1000130.00','1000130.00'])
        self.assertEqual(plan['days'][0]['difference'], '-20.00')
        self.assertEqual((plan['new_credit_total'],plan['new_debit_total']), ('30.00','20.00'))
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(self.book(), before)
        self.assertEqual(self.extend(draft['id'])[0].status_code, 409)
        with unit() as s:
            b = s.get(BankStatementBatch,old['id'])
            self.assertEqual((b.opening,b.credit_total,b.debit_total,b.closing),(100000000,23000,10000,100013000))
            docs = list(s.scalars(select(BankStatementLine.document_number).where(BankStatementLine.batch_id==b.id)))
            self.assertCountEqual(docs, ['WAIT1','INC1','OUT1','LATE','NEW'])
        first = self.reprocess(old['id'],self.recheck(old['id']))
        self.assertEqual((first.status_code,first.json()['posted']), (200,2),first.text)
        self.assertEqual(self.book(),before+1000)
        self.reprocess(old['id'],self.recheck(old['id']))
        self.assertEqual(self.book(),before+1000)

    def test_earlier_file_with_different_balance_at_boundary_is_rejected(self):
        self.confirmed_old()
        seen, _ = self.extend(self.wider('999990.01')['id'])
        self.assertEqual(seen.status_code,409,seen.text)
        self.assertIn('начальным остатком',seen.json()['detail'])

    def test_earlier_start_cannot_bypass_extension_via_ordinary_commit(self):
        self.confirmed_old()
        draft = self.wider()
        before = self.book()
        blocked = self.confirmed(draft, self.cat)
        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertIn('объединение', blocked.json()['detail'])
        self.assertEqual(self.book(), before)

    def test_daily_bank_values_after_extension_include_idle_days_and_require_verified_rows(self):
        from app.daily_reconciliation import build
        old = self.confirmed_old()
        _, done = self.extend(self.wider()['id'])
        self.assertEqual(done.status_code, 200)
        with unit() as s:
            s.info['company_id'] = self.company
            def bank(offset):
                return next(row for row in build(s, self.day(offset), 'UZS')['banks'] if row['id'] == self.acc)
            added, idle = bank(-2), bank(0)
            self.assertEqual((added['bank_opening'], added['bank_closing']), ('1000150.00','1000150.00'))
            self.assertTrue(added['calculated_from_lines'])
            self.assertEqual((idle['bank_opening'], idle['bank_closing']), ('1000130.00','1000130.00'))
            self.assertFalse(idle['reconciled'])
            s.get(BankStatementBatch, old['id']).closing += 1
            self.assertIsNone(bank(0)['bank_closing'])

    def test_daily_group_timing_preserves_the_real_balance_and_validates_the_whole_group(self):
        from app.daily_reconciliation import build
        from app.bank_statement_line_group import group_note
        old = self.confirmed_old()
        with unit(True) as s:
            s.info['company_id'] = self.company
            rows = list(s.scalars(select(BankStatementLine).where(
                BankStatementLine.batch_id == old['id'], BankStatementLine.direction == 'out'
            ).order_by(BankStatementLine.date)))
            first, second = rows
            entry = s.get(Ledger, second.ledger_id)
            entry.amount = first.amount + second.amount
            for row in rows:
                row.ledger_id = entry.id
                row.status = 'other_matched'
                row.review_note = group_note([entry.id], [first.id, second.id], entry.amount)
            s.flush()
            def daily(day):
                return next(b for b in build(s, day, 'UZS')['banks'] if b['id'] == self.acc)
            before = daily(first.date)
            self.assertEqual((before['difference'], before['group_timing']), ('50.00', '50.00'))
            self.assertFalse(before['reconciled'])
            after = daily(second.date)
            self.assertEqual((after['difference'], after['group_timing']), ('0.00', '0.00'))
            self.assertFalse(after['reconciled'])  # The actual opening still differs.
            second.review_note = ''
            s.flush()
            broken = daily(first.date)
            self.assertEqual((broken['group_timing'], broken['pending_count']), ('0.00', 1))

    def test_changed_journal_invalidates_daily_preview(self):
        self.confirmed_old()
        draft = self.wider()
        path = f"/api/bank-statements/{draft['id']}/extend"
        plan = self.client.post(path+'/preview', headers=self.h).json()
        with unit(True) as s:
            s.info['company_id'] = self.company
            s.get(Account, self.acc).opening += 1
        result = self.client.post(path+'/commit', headers=self.h,
                                  json={'token': plan['token'], 'confirm': True})
        self.assertEqual(result.status_code, 409, result.text)
        self.assertIn('изменились', result.json()['detail'])

    def test_earlier_file_cannot_change_closed_days_or_repost_last_payment(self):
        self.confirmed_old()
        for row in (dict(BUYER,doc='EARLY',credit='10.00',day=self.day(-3)), self.old_rows()[-1]):
            draft = self.wider(extra=[row])
            result, _ = self.extend(draft['id'])
            self.assertEqual(result.status_code,409,result.text)

    def test_rolling_export_cannot_omit_prior_rows_on_a_closed_day(self):
        self.loaded(self.built(self.old_rows(), day_from=self.day(-4),day_to=self.day(-2)))
        prior = self.old_rows()[-1]
        additions = [dict(BUYER,doc='CREDIT2',day=self.day(-2),credit='14.50'),
                     dict(SUPPLIER,doc='OUT2',day=self.day(-1),debit='12.25')]
        def rolling(rows,opening='1000150.00'):
            return self.loaded(self.built(rows,opening=opening,day_from=self.day(-3),
                                           day_to=self.day(-1)),commit=False)
        draft = rolling([prior]+additions,'1000000.00')
        rejected, _ = self.extend(draft['id'])
        self.assertEqual(rejected.status_code,409)

    def test_rolling_opening_and_repeated_tail(self):
        rows = self.old_rows()
        rows[0]['day'] = rows[1]['day'] = self.day(-4)
        old = self.loaded(self.built(rows, day_from=self.day(-4),day_to=self.day(-2)))
        prior = rows[-1]
        extra = [dict(BUYER,doc='CREDIT2',day=self.day(-2),credit='14.50'),
                 dict(SUPPLIER,doc='OUT2',day=self.day(-1),debit='12.25')]
        def rolling(items,opening='1000150.00'):
            return self.loaded(self.built(items,opening=opening,day_from=self.day(-3),
                                           day_to=self.day(-1)),commit=False)
        for bad in (rolling([prior]+extra,'1000149.99'),rolling(extra),rolling([prior,prior]+extra)):
            self.assertEqual(self.extend(bad['id'])[0].status_code,409)
        valid = rolling([prior]+extra)
        self.assertEqual(self.confirmed(valid,self.cat).status_code,409)
        before = self.book()
        preview,done = self.extend(valid['id'])
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(done.status_code,200,done.text)
        self.assertEqual(done.json()['target_id'],old['id'])
        self.assertEqual(done.json()['added_lines'],2)
        self.assertEqual(done.json()['closing'],'1000122.25')
        self.assertEqual(before,self.book())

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
