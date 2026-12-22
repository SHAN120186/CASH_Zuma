from sqlalchemy import select
from tests.test_bank_statement_existing import ExistingOperationTests, tearDownModule
from app.bank_statement_existing import classify_existing, process_existing
from app.db import Ledger, unit
from app.services import account_balance

class TwoExistingCandidatesTests(ExistingOperationTests):
    def test_two_exact_entries_are_not_linked(self):
        with unit(True) as s:
            batch, lines, account, user, cat = self.prepared(s)
            first = self.existing(s, lines[0], account, user, cat)
            single = classify_existing(s, batch, lines, account, user, True)[lines[0].id]
            self.assertEqual((single['status'], single['ledger_id']), ('other_matched_candidate', first.id))
            second = Ledger(account_id=first.account_id, category_id=first.category_id,
                kind=first.kind, amount=first.amount, date=first.date, counterparty=first.counterparty,
                reference='BANK-'+lines[0].fingerprint, note='Synthetic candidate', creator_id=user.id)
            s.add(second); s.flush()
            self.assertNotEqual(first.id, second.id)
            self.assertTrue(lines[0].fingerprint)
            self.assertNotEqual(first.reference, second.reference)
            self.assertEqual((first.account_id, first.date, first.kind, first.amount,  first.counterparty),
                             (second.account_id, second.date, second.kind, second.amount,  second.counterparty))
            balance = account_balance(s, account)
            decision = classify_existing(s, batch, lines, account, user, True)[lines[0].id]
            self.assertEqual(decision['status'], 'review')
            self.assertEqual(process_existing(s, batch, lines, account, user, True), {})
            self.assertIsNone(lines[0].ledger_id)
            self.assertEqual(set(s.scalars(select(Ledger.id))), {first.id, second.id})
            self.assertEqual(account_balance(s, account), balance)
    def test_changed_candidate_is_not_linked_from_old_preview(self):
        with unit(True) as s:
            batch, lines, account, user, cat = self.prepared(s)
            first = self.existing(s, lines[0], account, user, cat)
            approved = classify_existing(s, batch, lines, account, user, True)[lines[0].id]
            self.assertEqual((approved['status'], approved['ledger_id']), ('other_matched_candidate', first.id))
            first.reference = 'UNRELATED-SYNTHETIC'; s.flush()
            second = self.existing(s, lines[0], account, user, cat)
            self.assertNotEqual(first.id, second.id)
            fresh = classify_existing(s, batch, lines, account, user, True)[lines[0].id]
            self.assertEqual((fresh['status'], fresh['ledger_id']), ('other_matched_candidate', second.id))
            balance = account_balance(s, account)
            before = [(e.id, e.reference, e.amount) for e in s.scalars(select(Ledger).order_by(Ledger.id))]
            counts = process_existing(s, batch, lines, account, user, True, approved={lines[0].id: approved})
            self.assertEqual(counts.get('review'), 1)
            self.assertEqual(lines[0].status, 'review')
            self.assertIsNone(lines[0].ledger_id)
            self.assertIn('Предпросмотр изменился', lines[0].reason)
            self.assertEqual([(e.id, e.reference, e.amount) for e in s.scalars(select(Ledger).order_by(Ledger.id))], before)
            self.assertEqual(account_balance(s, account), balance)
