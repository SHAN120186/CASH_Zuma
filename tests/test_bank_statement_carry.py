"""2.45.0: the next statement is posted while lines of earlier statements of the card still wait.

Synthetic data only. The bank opening may differ from the book exactly by ALL lines still waiting in earlier
confirmed statements; any other difference stops the statement as before.
"""
import unittest

from sqlalchemy import select

from tests.test_bank_statement_suspense import SuspenseTests
from app.bank_statement_api import SHORT_BOOK_REASON
from app.bank_statement_carry import earlier_waiting, opening_carry
from app.bank_statement_guard import pending_bank_debit_hold, unreconciled_statements
from app.bank_statement_models import BankStatementBatch, BankStatementLine
from app.db import Account, Category, Ledger, Receipt, User, unit
from app.services import account_balance

OWN = dict(acc='20200000000000000099', name='Synthetic Company', inn='300000001')
BUYER = dict(name='Synthetic Buyer', inn='300000003')
SUPPLIER = dict(name='Synthetic Supplier', inn='300000005')
OPENING_REASON = 'Начальный остаток выписки не совпадает с остатком счёта сайта.'
OTHER_NOTE = 'Это другое списание, не запись на второй карточке'


class CarryTests(SuspenseTests):
    # PartialPostingTests.setUp (twin=True) records 50.00 by hand on ANOTHER bank card of the company: a 50.00 own
    # debit of this card is a doubt of double counting and waits on review, without touching this card's book.
    twin = True

    def book(self):
        with unit() as s:
            s.info['company_id'] = self.company
            return account_balance(s, s.get(Account, self.acc))

    def marked(self):
        with unit() as s:
            s.info['company_id'] = self.company
            return sorted(int(mark.key.rsplit(':', 1)[-1]) for mark in unreconciled_statements(s, s.get(Account, self.acc)))

    def waiting_only(self):
        """Marked statements that are posted completely and wait only for lines of earlier statements."""
        with unit() as s:
            s.info['company_id'] = self.company
            return sorted(int(mark.key.rsplit(':', 1)[-1]) for mark in unreconciled_statements(s, s.get(Account, self.acc))
                          if '"earlier_only":true' in mark.value)

    def line(self, doc):
        with unit() as s:
            row = s.scalar(select(BankStatementLine).where(BankStatementLine.document_number == doc)
                           .order_by(BankStatementLine.id))
            return row.id, row.status, row.reason

    def first(self, extra=()):
        """S1, day -2: +200.00 posted, the own debit 50.00 waits. Bank closing 1 000 150.00, book 1 000 200.00."""
        rows = [dict(OWN, doc='WAIT1', debit='50.00'), dict(BUYER, doc='INC1', credit='200.00'), *extra]
        checked = self.loaded(self.built(rows, day_from=self.day(-2)))
        self.assertEqual(checked['result']['auto_income'], 1)
        return checked

    def second(self, commit=True, opening='1000150.00', rows=None):
        """S2, day -1: opens from the BANK closing of S1."""
        rows = rows or [dict(BUYER, doc='INC2', credit='300.00')]
        return self.loaded(self.built(rows, opening=opening, day_from=self.day(-1)), commit=commit)

    def resolve(self, first):
        """The accountant says the waiting debit is another movement; the recheck posts it «На разбор»."""
        reviewed = self.accountant[0].post(f"/api/bank-statements/lines/{self.line('WAIT1')[0]}/review",
            headers=self.accountant[1], json={'classification': 'other', 'note': OTHER_NOTE})
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        return self.reprocess(first['id'], self.recheck(first['id']))

    def remove(self, batch_id):
        seen = self.client.get(f'/api/bank-statements/{batch_id}/delete-preview', headers=self.h)
        self.assertEqual(seen.status_code, 200, seen.text)
        return self.client.post(f'/api/bank-statements/{batch_id}/delete', headers=self.h, json={
            'confirm': True, 'reason': 'Synthetic: the statement is removed', 'expected': seen.json()['delete_token']})

    # ---------------------------------------------------------------- the cascade is gone
    def test_next_statement_is_posted_while_an_earlier_debit_waits(self):
        first = self.first()
        self.assertEqual((first['result']['review'], first['result']['full_reconciliation'], self.book()),
                         (1, False, 100020000))
        self.assert_hold(5000)
        checked = self.second(commit=False)
        row, = checked['rows']
        # The bank opening is 50.00 below the book: exactly the debit still waiting in S1.
        self.assertEqual((checked['opening_matches'], checked['statement_opening'], checked['site_opening']),
                         (True, '1000150.00', '1000200.00'))
        self.assertEqual(checked['earlier_waiting'], {'count': 1, 'credit_total': '0.00', 'debit_total': '50.00',
                                                      'doubtful': 0, 'explains': True})
        self.assertEqual((row['status'], row['posting_state'], row['reason']), ('income_candidate', 'ready', ''))
        self.assertEqual((checked['posting_summary']['partial_allowed'], checked['posting_summary']['carried']),
                         (True, '-50.00'))
        done = self.confirmed(checked, self.cat)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()['auto_income'], done.json()['review'], done.json()['posting_summary']['carried'],
                          done.json()['full_reconciliation']), (1, 0, '-50.00', False))
        # The book is the bank closing of S2 (1 000 450.00) plus the debit of S1 it does not hold yet.
        self.assertEqual(self.book(), 100050000)
        self.assert_hold(5000)                               # held once, by its own statement
        # S2 keeps the mark (its book closing differs from the bank) with the note «nothing to do here».
        self.assertEqual((self.marked(), self.waiting_only()), ([first['id'], checked['id']], [checked['id']]))
        self.assertEqual(self.line('INC2')[1:], ('auto_income_posted', ''))
        # Nothing twice on a recheck of S2.
        again = self.reprocess(checked['id'], self.recheck(checked['id']))
        self.assertEqual((again.status_code, again.json()['posted']), (200, 0))
        with unit() as s:
            self.assertEqual(len(list(s.scalars(select(Ledger).where(Ledger.account_id == self.acc)))), 2)

    def test_resolving_the_waiting_line_reconciles_every_statement(self):
        first = self.first()
        self.second()
        third = self.loaded(self.built([dict(BUYER, doc='INC3', credit='100.00'), dict(SUPPLIER, doc='OUT3', debit='75.00')],
                                       opening='1000450.00', day_from=self.day()))
        self.assertEqual((third['result']['auto_income'], third['result']['auto_outgoing'], third['result']['review']),
                         (1, 1, 0))
        second_id = self.marked()[1]
        self.assertEqual((self.marked(), self.waiting_only(), self.book()),
                         ([first['id'], second_id, third['id']], [second_id, third['id']], 100047500 + 5000))
        self.assert_hold(5000)
        cards = self.client.get('/api/accounts', headers=self.h).json()
        card = next(item for item in cards if item['id'] == self.acc)
        self.assertEqual((card['unreconciled_statements'], card['unreconciled_earlier_only'], card['bank_pending_debits']),
                         (3, 2, '50.00'))
        listed = {item['id']: item['waits_earlier'] for item in
                  self.client.get('/api/bank-statements/reprocess/batches', headers=self.h).json()['items']}
        self.assertEqual(listed, {first['id']: False, second_id: True, third['id']: True})
        done = self.resolve(first)
        self.assertEqual((done.json()['posted'], done.json()['full_reconciliation']), (1, True))
        self.assertEqual((self.marked(), self.book()), ([], 100047500))   # the bank closing of S3
        self.assert_hold(0)
        seen = self.recheck(third['id'])
        self.assertEqual((seen['opening_matches'], seen['earlier_waiting'], seen['posting_summary']['carried']),
                         (True, None, '0.00'))

    def test_earlier_waiting_credit_explains_the_opening_but_gives_no_book_money(self):
        with unit(True) as s:
            user = s.scalar(select(User).where(User.username == 'admin'))
            income = s.scalar(select(Category.id).where(Category.company_id == self.company, Category.type == 'income'))
            s.add(Receipt(account_id=self.acc, category_id=income, counterparty='Synthetic Buyer', inn='', amount=25000,
                          due_date=self.day(-2), status='expected', creator_id=user.id))
        first = self.loaded(self.built([dict(doc='C1', name='Synthetic Buyer', inn='', credit='250.00')], day_from=self.day(-2)))
        self.assertEqual((first['result']['auto_income'], first['result']['review'], self.book()), (0, 1, 100000000))
        second = self.second(commit=False, opening='1000250.00',
                             rows=[dict(BUYER, doc='INC2', credit='10.00'), dict(SUPPLIER, doc='BIG', debit='1000100.00')])
        self.assertEqual((second['opening_matches'], second['posting_summary']['carried']), (True, '250.00'))
        self.assertEqual(second['earlier_waiting'], {'count': 1, 'credit_total': '250.00', 'debit_total': '0.00',
                                                     'doubtful': 0, 'explains': True})
        done = self.confirmed(second, self.cat)
        self.assertEqual(done.status_code, 200, done.text)
        # The bank had the money of the waiting receipt, the book has not: the debit above the book waits.
        self.assertEqual((done.json()['auto_income'], done.json()['auto_outgoing'], done.json()['review']), (1, 0, 1))
        self.assertEqual(self.line('BIG')[1:], ('review', SHORT_BOOK_REASON))    # not «пополните счёт»
        self.assert_hold(100010000)

    def test_statement_with_only_a_waiting_line_explains_the_next_day(self):
        first = self.loaded(self.built([dict(OWN, doc='WAIT1', debit='50.00')], day_from=self.day(-2)))
        self.assertEqual((first['result']['review'], self.book()), (1, 100000000))
        second = self.second(opening='999950.00')
        self.assertEqual((second['result']['auto_income'], second['result']['review']), (1, 0))
        self.assertEqual((self.marked(), self.waiting_only(), self.book()),
                         ([first['id'], second['id']], [second['id']], 100030000))

    def test_identical_rows_of_one_file_explain_the_next_opening(self):
        twin = dict(SUPPLIER, doc='SAME', debit='40.00')
        first = self.loaded(self.built([twin, dict(twin), dict(BUYER, doc='INC1', credit='200.00')], day_from=self.day(-2)))
        self.assertEqual([row['status'] for row in first['rows'][:2]], ['ambiguous_duplicate', 'ambiguous_duplicate'])
        # The file's totals prove the bank debited 40.00 twice; the book holds neither.
        second = self.second(commit=False, opening='1000120.00')
        self.assertEqual((second['opening_matches'], second['posting_summary']['carried'],
                          second['earlier_waiting']['count']), (True, '-80.00', 2))

    # ---------------------------------------------------------------- what still stops
    def test_any_other_difference_still_stops_the_statement(self):
        self.first()
        checked = self.second(commit=False, opening='1000150.01')     # one tiyin away from «book − waiting lines»
        row, = checked['rows']
        self.assertEqual((checked['opening_matches'], row['status'], row['posting_state'], row['reason']),
                         (False, 'review', 'pending', OPENING_REASON))
        self.assertEqual((checked['earlier_waiting']['count'], checked['earlier_waiting']['explains']), (1, False))
        done = self.confirmed(checked, self.cat)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()['auto_income'], done.json()['review']), (0, 1))

    def test_never_a_subset_of_the_waiting_lines(self):
        self.first(extra=[dict(SUPPLIER, doc='OUT1', debit='30.00')])       # bank closing 1 000 120.00
        item = next(i for i in self.to_sort() if i['document_number'] == 'OUT1')
        self.assertEqual(self.release(item).status_code, 200)               # two debits wait now: 50.00 and 30.00
        manual = self.ledger('30', 'out', 'SYN-HAND-30', date=str(self.day(-2)), counterparty='Synthetic Supplier')
        self.assertEqual(manual.status_code, 200, manual.text)              # one of them is recorded by hand
        mixed = self.second(commit=False, opening='1000120.00')
        row, = mixed['rows']
        # The difference (50.00) is one of the two waiting lines, not all of them: stop until the other is linked.
        self.assertEqual((mixed['opening_matches'], row['status'], row['reason']), (False, 'review', OPENING_REASON))
        self.assertEqual((mixed['earlier_waiting']['count'], mixed['earlier_waiting']['debit_total'],
                          mixed['earlier_waiting']['explains']), (2, '80.00', False))

    def test_waiting_line_already_recorded_by_hand_opens_exactly_as_before(self):
        self.first()
        manual = self.ledger('50', 'out', 'SYN-HAND-50', date=str(self.day(-2)), counterparty='Synthetic Company')
        self.assertEqual(manual.status_code, 200, manual.text)              # the book has the movement: 1 000 150.00
        second = self.second(commit=False)
        self.assertEqual((second['opening_matches'], second['earlier_waiting'], second['posting_summary']['carried']),
                         (True, None, '0.00'))

    def test_operation_recorded_inside_the_next_period_stops_it(self):
        self.first()
        # The waiting debit is recorded by hand on the day of S2: the opening is explained, the closing is not.
        manual = self.ledger('50', 'out', 'SYN-HAND-50', date=str(self.day(-1)), counterparty='Synthetic Company')
        self.assertEqual(manual.status_code, 200, manual.text)
        checked = self.second(commit=False)
        self.assertEqual((checked['opening_matches'], checked['posting_summary']['closing_matches'],
                          checked['posting_summary']['partial_allowed']), (True, False, False))
        self.assertEqual(checked['rows'][0]['posting_state'], 'pending')

    def test_draft_statement_explains_nothing(self):
        self.loaded(self.built([dict(OWN, doc='WAIT1', debit='50.00')], day_from=self.day(-2)), commit=False)
        second = self.second(commit=False, opening='999950.00')
        self.assertEqual((second['opening_matches'], second['rows'][0]['reason']), (False, OPENING_REASON))

    def test_repeat_in_an_overlapping_statement_is_counted_once(self):
        wait = dict(OWN, doc='WAIT1', debit='50.00', day=self.day(-2))
        self.loaded(self.built([wait], day_from=self.day(-3), day_to=self.day(-2)))
        overlap = self.loaded(self.built([wait], day_from=self.day(-2), day_to=self.day(-2)))
        self.assertEqual(overlap['rows'][0]['status'], 'ambiguous_duplicate')
        second = self.second(opening='999950.00')
        self.assertEqual((second['opening_matches'], second['result']['auto_income'], second['earlier_waiting']['count'],
                          second['earlier_waiting']['debit_total']), (True, 1, 1, '50.00'))

    # ---------------------------------------------------------------- later actions
    def test_signed_check_is_void_when_the_waiting_lines_change(self):
        first = self.first()
        second = self.second(commit=False)
        self.assertEqual(self.resolve(first).json()['posted'], 1)
        stale = self.confirmed(second, self.cat)
        self.assertEqual(stale.status_code, 409, stale.text)

    def test_return_to_review_after_the_later_statement_keeps_it_explained(self):
        first = self.first(extra=[dict(SUPPLIER, doc='OUT1', debit='30.00')])   # bank closing 1 000 120.00
        second = self.second(opening='1000120.00')
        self.assertEqual(second['result']['auto_income'], 1)
        self.assert_hold(5000)
        item = next(i for i in self.to_sort() if i['document_number'] == 'OUT1')
        self.assertEqual(self.release(item).status_code, 200)
        self.assert_hold(8000)                                              # both waiting debits of S1, once each
        self.assertEqual((self.book(), self.marked(), self.waiting_only()),
                         (100042000 + 8000, [first['id'], second['id']], [second['id']]))
        seen = self.recheck(second['id'])
        self.assertEqual((seen['opening_matches'], seen['posting_summary']['partial_allowed'],
                          seen['earlier_waiting']['count'], seen['posting_summary']['carried']), (True, True, 2, '-80.00'))
        third = self.loaded(self.built([dict(BUYER, doc='INC3', credit='100.00')], opening='1000420.00', day_from=self.day()))
        self.assertEqual((third['result']['auto_income'], third['result']['review']), (1, 0))

    def test_statement_whose_waiting_lines_explain_a_later_one_is_deleted_after_it(self):
        first = self.loaded(self.built([dict(OWN, doc='WAIT1', debit='50.00')], day_from=self.day(-2)))   # owns no operation
        second = self.second(opening='999950.00')
        self.assertEqual(second['result']['auto_income'], 1)
        refused = self.remove(first['id'])
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertIn(f"объясняют начальный остаток выписки № {second['id']}", refused.json()['detail'])
        self.assert_hold(5000)
        self.assertEqual(self.remove(second['id']).status_code, 200)        # the later one first
        self.assertEqual(self.remove(first['id']).status_code, 200)
        self.assertEqual((self.marked(), self.book()), ([], 100000000))

    def test_statement_that_explains_nothing_can_be_deleted(self):
        first = self.loaded(self.built([dict(OWN, doc='WAIT1', debit='50.00')], day_from=self.day(-2)))
        manual = self.ledger('50', 'out', 'SYN-HAND-50', date=str(self.day(-2)), counterparty='Synthetic Company')
        self.assertEqual(manual.status_code, 200, manual.text)              # the book already has it
        self.assertEqual(self.second(opening='999950.00')['result']['auto_income'], 1)
        self.assertEqual(self.remove(first['id']).status_code, 200)

    def test_statement_confirmed_before_the_release_is_posted_by_a_recheck(self):
        self.first()
        raw = self.built([dict(BUYER, doc='INC2', credit='300.00'), dict(SUPPLIER, doc='OUT2', debit='75.00')],
                         opening='1000150.00', day_from=self.day(-1))
        checked = self.preview(raw).json()
        stuck = self.confirmed(checked, token=False)                        # the old way: every line stays on review
        self.assertEqual(stuck.status_code, 200, stuck.text)
        again = self.recheck(checked['id'])
        self.assertEqual((again['opening_matches'], again['posting_summary']['ready']['count']), (True, 2))
        done = self.reprocess(checked['id'], again)
        self.assertEqual((done.status_code, done.json()['posted'], done.json()['review']), (200, 2, 0))
        self.assertEqual(self.book(), 100037500 + 5000)

    def test_debit_posted_in_one_statement_and_its_resolved_repeat_are_held_once(self):
        # S2 and S3 overlap and both keep the mark only because WAIT1 of S1 waits. OUT2 is posted in S2 and its
        # repeat in S3 is resolved by a person: the two lines claim one operation and must not be held at all.
        out2 = dict(SUPPLIER, doc='OUT2', debit='70.00', day=self.day(-1))
        self.first()
        second = self.second(rows=[out2])
        self.assertEqual(second['result']['auto_outgoing'], 1)
        third = self.loaded(self.built([out2, dict(BUYER, doc='INC3', credit='300.00', day=self.day())],
                                       opening='1000150.00', day_from=self.day(-1), day_to=self.day()))
        with unit() as s:
            repeat_id = s.scalar(select(BankStatementLine.id).where(BankStatementLine.document_number == 'OUT2',
                                                                    BankStatementLine.batch_id == third['id']))
        found = self.client.get(f'/api/bank-statements/lines/{repeat_id}/duplicate-candidates', headers=self.h)
        self.assertEqual(found.status_code, 200, found.text)
        item = found.json()['items'][0]
        done = self.client.post(f'/api/bank-statements/lines/{repeat_id}/duplicate-resolve', headers=self.h, json={
            'prior_line_id': item['line_id'], 'token': item['token'], 'reason': 'Synthetic: the same bank row',
            'confirm': True})
        self.assertEqual(done.status_code, 200, done.text)
        again = self.reprocess(third['id'], self.recheck(third['id']))
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(self.book(), 100038000 + 5000)       # bank closing 1 000 380.00 + the waiting debit of S1
        self.assert_hold(5000)                                # WAIT1 only

    def test_own_transfer_tool_checks_a_later_statement_without_the_line_it_posts(self):
        from app.bank_statement_historical_transfers import _state
        first = self.first(extra=[dict(SUPPLIER, doc='OUT1', debit='30.00')])   # bank closing 1 000 120.00
        item = next(i for i in self.to_sort() if i['document_number'] == 'OUT1')
        self.assertEqual(self.release(item).status_code, 200)               # two debits of S1 wait: 50.00 and 30.00
        second = self.second(opening='1000120.00')
        self.assertEqual(second['result']['auto_income'], 1)
        with unit() as s:
            s.info['company_id'] = self.company
            account = s.get(Account, self.acc)
            later = s.get(BankStatementBatch, second['id'])
            wait = s.scalar(select(BankStatementLine).where(BankStatementLine.document_number == 'WAIT1'))
            self.assertTrue(_state(s, later, account)['valid'])
            # Posting WAIT1 as an own transfer moves the book and removes the line from what explains S2.
            self.assertTrue(_state(s, later, account, delta=-wait.amount, movement_date=wait.date,
                                   posting_line_id=wait.id)['valid'])
            self.assertFalse(_state(s, later, account, delta=-wait.amount, movement_date=wait.date)['valid'])

    def test_statement_without_the_mark_explains_nothing(self):
        from app.db import Setting
        first = self.first()
        with unit(True) as s:
            for mark in list(s.scalars(select(Setting).where(Setting.key.like('bsu:%')))):
                s.delete(mark)                                              # a damaged state: the mark is gone
        checked = self.second(commit=False)
        self.assertEqual((checked['opening_matches'], checked['earlier_waiting']['count']), (False, 0))
        self.assertEqual(first['result']['review'], 1)

    # ---------------------------------------------------------------- found by the independent review
    def identical_rows(self, clicked):
        # E1 holds the debit X once (posted); E2 covers the same day and holds X twice: the bank debited it twice.
        # Whichever of the two identical rows the person resolves as the repeat, one movement still waits.
        x = dict(SUPPLIER, doc='OUTX', debit='40.00', day=self.day(-2))
        first = self.loaded(self.built([x], day_from=self.day(-3), day_to=self.day(-2)))
        self.assertEqual(first['result']['auto_outgoing'], 1)
        twice = self.loaded(self.built([x, dict(x)], day_from=self.day(-2), day_to=self.day(-2)))
        second = self.second(opening='999920.00')                      # book 999 960.00 − the second X
        self.assertEqual((second['opening_matches'], second['result']['auto_income']), (True, 1))
        with unit() as s:
            rows = [line.id for line in s.scalars(select(BankStatementLine).where(
                BankStatementLine.batch_id == twice['id']).order_by(BankStatementLine.id))]
        found = self.client.get(f'/api/bank-statements/lines/{rows[clicked]}/duplicate-candidates', headers=self.h)
        self.assertEqual(found.status_code, 200, found.text)
        item = found.json()['items'][0]
        done = self.client.post(f'/api/bank-statements/lines/{rows[clicked]}/duplicate-resolve', headers=self.h,
            json={'prior_line_id': item['line_id'], 'token': item['token'],
                  'reason': 'Synthetic: the same bank row', 'confirm': True})
        self.assertEqual(done.status_code, 200, done.text)
        third = self.loaded(self.built([dict(BUYER, doc='INC3', credit='100.00')], opening='1000220.00',
                                       day_from=self.day()), commit=False)
        self.assertEqual((third['opening_matches'], third['earlier_waiting']['count'],
                          third['earlier_waiting']['debit_total']), (True, 1, '40.00'))
        with unit() as s:
            kept = sorted((line.status, line.include_in_daily) for line in s.scalars(select(BankStatementLine).where(
                BankStatementLine.batch_id == twice['id'])))
        self.assertEqual(kept, [('ambiguous_duplicate', True), ('duplicate', False)])
        self.assert_hold(4000)

    def test_first_of_two_identical_rows_resolved_as_the_repeat(self):
        self.identical_rows(0)

    def test_second_of_two_identical_rows_resolved_as_the_repeat(self):
        self.identical_rows(1)

    def test_later_statement_is_marked_again_when_the_waiting_lines_stop_netting_to_zero(self):
        # S1: a debit 50.00 waits and a receipt 50.00 is posted; S2 is posted over the debit (marked, «only waits»).
        first = self.loaded(self.built([dict(OWN, doc='WAIT1', debit='50.00'), dict(BUYER, doc='INC1', credit='50.00')],
                                       day_from=self.day(-2)))            # bank closing 1 000 000.00, book 1 000 050.00
        second = self.second(opening='1000000.00')
        self.assertEqual((self.marked(), self.waiting_only()), ([first['id'], second['id']], [second['id']]))
        # The receipt is returned to review: a debit and a receipt of 50.00 wait, S2's book equals the bank again.
        item = next(i for i in self.client.get('/api/bank-statements/income-unallocated', headers=self.h).json()['items']
                    if i['document_number'] == 'INC1')
        self.assertEqual(self.release(item).status_code, 200)
        self.assertEqual((self.marked(), self.book()), ([first['id']], 100030000))
        # The recheck of S1 posts the receipt again: S2 differs from the bank by the waiting debit — marked again.
        done = self.reprocess(first['id'], self.recheck(first['id']))
        self.assertEqual((done.status_code, done.json()['posted']), (200, 1))
        self.assertEqual((self.marked(), self.waiting_only()), ([first['id'], second['id']], [second['id']]))
        self.assert_hold(5000)

    def test_statement_with_half_of_a_net_zero_pair_is_not_deleted_from_under_a_later_one(self):
        # A receipt of 50.00 waits in E1 and a debit of 50.00 waits in E2: the next statement opens exactly, but
        # only because BOTH wait. E2 cannot be deleted from under it (the difference would lose its explanation
        # as soon as the receipt is resolved).
        with unit(True) as s:
            user = s.scalar(select(User).where(User.username == 'admin'))
            income = s.scalar(select(Category.id).where(Category.company_id == self.company, Category.type == 'income'))
            s.add(Receipt(account_id=self.acc, category_id=income, counterparty='Synthetic Buyer', inn='', amount=5000,
                          due_date=self.day(-3), status='expected', creator_id=user.id))
        self.loaded(self.built([dict(doc='C1', name='Synthetic Buyer', inn='', credit='50.00'),
                                dict(BUYER, doc='INC0', credit='200.00')], day_from=self.day(-3)))   # bank 1 000 250.00
        middle = self.loaded(self.built([dict(OWN, doc='WAIT1', debit='50.00')], opening='1000250.00',
                                        day_from=self.day(-2)))                                    # bank 1 000 200.00
        self.assertEqual((middle['opening_matches'], middle['result']['review'], self.book()), (True, 1, 100020000))
        later = self.second(opening='1000200.00')
        self.assertEqual((later['opening_matches'], later['earlier_waiting'], later['result']['auto_income']),
                         (True, None, 1))
        refused = self.remove(middle['id'])
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(self.remove(later['id']).status_code, 200)        # the later one first
        self.assertEqual(self.remove(middle['id']).status_code, 200)

    def test_statement_whose_waiting_lines_net_to_zero_can_be_deleted(self):
        # E holds a debit and a receipt of 50.00, both waiting (money sent out and returned the same day). The next
        # statement opens exactly with or without them: deleting E takes no explanation away.
        with unit(True) as s:
            user = s.scalar(select(User).where(User.username == 'admin'))
            income = s.scalar(select(Category.id).where(Category.company_id == self.company, Category.type == 'income'))
            s.add(Receipt(account_id=self.acc, category_id=income, counterparty='Synthetic Buyer', inn='', amount=5000,
                          due_date=self.day(-2), status='expected', creator_id=user.id))
        first = self.loaded(self.built([dict(OWN, doc='WAIT1', debit='50.00'),
                                        dict(doc='C1', name='Synthetic Buyer', inn='', credit='50.00')],
                                       day_from=self.day(-2)))
        self.assertEqual((first['result']['review'], self.book()), (2, 100000000))
        later = self.second(opening='1000000.00')
        self.assertEqual((later['opening_matches'], later['result']['auto_income'], later['result']['full_reconciliation']),
                         (True, 1, True))
        self.assertEqual(self.remove(first['id']).status_code, 200)
        self.assertEqual(self.recheck(later['id'])['opening_matches'], True)

    def test_bot_report_says_reconciled_only_by_the_exact_rule(self):
        from app.bot_api import statement_report_warnings
        from app.db import Company

        def report():
            with unit() as s:
                companies = {company.id: company for company in s.scalars(select(Company))}
                accounts = {account.id: account for account in s.scalars(select(Account))}
                return ' | '.join(item['message'] for item in statement_report_warnings(s, companies, accounts, self.day()))

        first = self.first()
        second = self.second()                                           # posted over the waiting debit of S1
        text = report()
        self.assertIn(f"Сверка выписки №{second['id']}", text)
        self.assertNotIn('Состояние: сверено', text)                    # the book closing differs from the bank
        self.resolve(first)
        self.assertIn('Состояние: сверено', report())

    def test_company_tool_and_the_recheck_use_one_rule(self):
        # The line that waits sits in a statement no request could claim; a later statement posted over it holds
        # a debit an approved request pays. «Закрыть оплаченные по выпискам» offers what the recheck would pay.
        self.loaded(self.built([dict(OWN, doc='WAIT1', debit='50.00'), dict(BUYER, doc='INC1', credit='200.00')],
                               day_from=self.day(-1)))
        later = self.loaded(self.built([dict(BUYER, doc='INC2', credit='1000.00'),
                                        dict(doc='PAY001', name='Supplier', inn='300000002', debit='600.00')],
                                       opening='1000150.00', day_from=self.day()), actor=self.accountant)
        self.assertTrue(later['opening_matches'])
        rid = self.approved()                                            # 600.00 to INN 300000002, approved today
        cl, h = self.accountant
        for item in cl.get('/api/bank-statements/outgoing-unallocated', headers=h).json()['items']:
            if item['document_number'] == 'PAY001':                     # posted «На разбор»: back to review
                self.assertEqual(self.release(item, actor=self.accountant).status_code, 200)
        again = self.recheck(later['id'], actor=self.accountant)
        row = next(r for r in again['rows'] if r['document_number'] == 'PAY001')
        self.assertEqual((row['status'], row['posting_state'], row.get('request_id')), ('auto_pay_candidate', 'ready', rid))
        preview = cl.post('/api/bank-statements/request-links/company/preview', headers=h, json={})
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual([(r['kind'], r['document_number']) for r in preview.json()['ready']], [('pay', 'PAY001')])

    def test_fully_posted_statements_of_a_long_chain_are_not_read_again(self):
        # While one old line waits every later statement keeps the mark. Their lines are all linked to live
        # operations, so a check reads only the statement that holds the waiting line — not one per statement.
        from sqlalchemy import event
        from app.db import engine
        self.first()
        opening = 100015000
        for index, offset in enumerate((-1, 0)):
            self.loaded(self.built([dict(BUYER, doc=f'INC-{index}', credit='10.00')], opening=f'{opening / 100:.2f}',
                                   day_from=self.day(offset)))
            opening += 1000
        self.assertEqual(len(self.marked()), 3)
        seen = []
        listen = lambda conn, cursor, statement, *rest: seen.append(statement)
        with unit() as s:
            s.info['company_id'] = self.company
            account = s.get(Account, self.acc)
            last = s.scalar(select(BankStatementBatch).order_by(BankStatementBatch.id.desc()))
            event.listen(engine, 'before_cursor_execute', listen)
            try:
                waiting = earlier_waiting(s, last, account)
            finally:
                event.remove(engine, 'before_cursor_execute', listen)
        self.assertEqual((waiting['count'], waiting['net']), (1, -5000))
        loads = [text for text in seen if 'FROM bank_statement_lines' in text and 'bank_statement_lines.purpose' in text]
        self.assertEqual(len(loads), 1, loads)                           # the lines of the first statement only

    # ---------------------------------------------------------------- the rule itself
    def test_rule_reads_only_marked_confirmed_statements_before_the_period(self):
        first = self.first()
        second = self.second()
        with unit() as s:
            s.info['company_id'] = self.company
            account = s.get(Account, self.acc)
            one, two = s.get(BankStatementBatch, first['id']), s.get(BankStatementBatch, second['id'])
            self.assertEqual((opening_carry(s, one, account), opening_carry(s, two, account)), (0, -5000))
            waiting = earlier_waiting(s, two, account)
            self.assertEqual((waiting['count'], waiting['net'], waiting['doubtful']), (1, -5000, 0))
            self.assertEqual(earlier_waiting(s, one, account)['count'], 0)   # nothing before the first statement
            self.assertEqual(pending_bank_debit_hold(s, account), 5000)


def load_tests(loader, tests, pattern):
    # Only the tests written here: the inherited ones run in their own modules.
    return unittest.TestSuite(CarryTests(name) for name in loader.getTestCaseNames(CarryTests) if name in vars(CarryTests))


if __name__ == '__main__':
    unittest.main()
