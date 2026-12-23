from unittest.mock import patch
from sqlalchemy import select
from tests import test_request_auto_close as base
from app import bank_statement_features as flags
from app.db import PaymentRequest, unit, Ledger
from app.bank_statement_models import BankStatementLine
from app.services import local_date

class ApprovalDayTests(base.AutoCloseTests):
    def test_approval_day_fact_not_auto_linked(self):
        with patch.object(flags, 'EARLY_LINK_COMPANY_IDS', frozenset({self.company})):
            self.assertTrue(flags.early_link_enabled(self.company))
            view = self.loaded(self.built([dict(base.PAY, doc='PAY-1')], day_from=self.day(0)), actor=self.accountant)
            self.assertEqual(view['rows'][0]['status'], 'outgoing_candidate')
            with unit() as s:
                s.info['company_id'] = self.company
                line = s.scalar(select(BankStatementLine).where(BankStatementLine.document_number == 'PAY-1'))
                self.assertIsNotNone(line.ledger_id)
                ledger_id = line.ledger_id
                self.assertIsNone(s.get(Ledger, ledger_id).request_id)
                bank_date = line.date
                before = list(s.scalars(select(Ledger.id).where(Ledger.account_id == self.acc).order_by(Ledger.id)))
            rid = self.pending()
            self.assertEqual(self.approve(rid).status_code, 200)
            with unit() as s:
                s.info['company_id'] = self.company
                req = s.get(PaymentRequest, rid)
                line = s.scalar(select(BankStatementLine).where(BankStatementLine.document_number == 'PAY-1'))
                after = list(s.scalars(select(Ledger.id).where(Ledger.account_id == self.acc).order_by(Ledger.id)))
                self.assertEqual(local_date(req.approved_at), bank_date)
                actual = (req.status, line.request_id, line.ledger_id, s.get(Ledger, ledger_id).request_id, after)
                self.assertEqual(actual, ('approved', None, ledger_id, None, before))

    def test_prior_day_fact_not_auto_linked(self):
        with patch.object(flags, 'EARLY_LINK_COMPANY_IDS', frozenset({self.company})):
            self.assertTrue(flags.early_link_enabled(self.company))
            view = self.loaded(self.built([dict(base.PAY, doc='PAY-1')], day_from=self.day(-1)), actor=self.accountant)
            self.assertEqual(view['rows'][0]['status'], 'outgoing_candidate')
            rid = self.pending()
            before = self.state(rid)
            self.assertEqual(len(before['payments']), 1)
            self.assertIsNone(before['payments'][0][0])
            self.assertIsNone(before['line'][1])
            self.assertEqual(self.approve(rid).status_code, 200)
            with unit() as s:
                req = s.get(PaymentRequest, rid)
                line = s.scalar(select(BankStatementLine).where(BankStatementLine.document_number == 'PAY-1'))
                self.assertLess(local_date(req.created_at), line.date)
                self.assertLess(line.date, local_date(req.approved_at))
            after = self.state(rid)
            self.assertEqual((after['status'], after['line'], after['payments']), ('approved', before['line'], before['payments']))
