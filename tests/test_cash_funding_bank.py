"""2.48.0: «Сменить банк» of a cash withdrawal not taken yet keeps the approval. Synthetic data only."""
import json
import unittest

from sqlalchemy import select

import tests.test_cash_funding as funding_base
from app.cash_funding_bank import ACTION
from app.db import Account, Audit, CashFunding, PaymentRequest, unit


class CashFundingBankTests(funding_base.CashFundingTests):
    def other_bank(self, currency='UZS', name='Synthetic new bank'):
        response = self.post('/api/accounts', {'name': name, 'kind': 'bank', 'currency': currency, 'opening': '5000000',
                                               'opening_date': self.date})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    def change(self, rid, bank, client=None, headers=None, version=None, reason='Старый банк закрыт, деньги уйдут с нового'):
        if version is None:
            version = self.row(rid)['cash_funding']['version']
        return self.post(f'/api/requests/{rid}/cash-funding/bank',
                         {'version': version, 'bank_account_id': bank, 'reason': reason}, client, headers)

    def snapshot(self, rid):
        with unit() as s:
            req = s.get(PaymentRequest, rid)
            funding = s.scalar(select(CashFunding).where(CashFunding.request_id == rid))
            return dict(status=req.status, approved_by=req.approved_by, finance=req.finance_approved_by,
                        checked=req.checked_by, approved_at=req.approved_at, bank=funding.bank_account_id,
                        gross=funding.gross_amount, net=funding.net_amount, fee=funding.fee_amount)

    def test_bank_changes_and_the_approval_stays(self):
        rid = self.cash_request()
        before = self.snapshot(rid)
        self.assertEqual(before['status'], 'approved')
        self.assertIn('cash_bank', self.row(rid)['actions'])
        bank = self.other_bank()
        response = self.change(rid, bank)
        self.assertEqual(response.status_code, 200, response.text)
        after = self.snapshot(rid)
        self.assertEqual(after, {**before, 'bank': bank})
        with unit() as s:
            audit = s.scalar(select(Audit).where(Audit.entity == 'request', Audit.entity_id == str(rid),
                                                 Audit.action == ACTION))
            detail = json.loads(audit.detail)
            self.assertEqual((detail['before']['bank_account_id'], detail['after']['bank_account_id']), (self.acc, bank))
        # The withdrawal now leaves the new bank.
        self.funding_action(rid, 'withdraw', *self.stage_user('check'))
        with unit() as s:
            funding = s.scalar(select(CashFunding).where(CashFunding.request_id == rid))
            from app.db import Ledger
            self.assertEqual(s.get(Ledger, funding.transfer_ledger_id).account_id, bank)

    def test_request_on_approval_keeps_its_stage(self):
        rid = self.cash_request(submit=False)
        self.assertEqual(self.upload(rid).status_code, 200)
        self.assertEqual(self.post(f'/api/requests/{rid}/decision', {'action': 'submit'}).status_code, 200)
        before = self.snapshot(rid)
        self.assertEqual(before['status'], 'pending')
        bank = self.other_bank()
        self.assertEqual(self.change(rid, bank).status_code, 200)
        self.assertEqual(self.snapshot(rid), {**before, 'bank': bank})

    def test_after_the_withdrawal_the_bank_does_not_change(self):
        rid = self.cash_request()
        self.funding_action(rid, 'withdraw', *self.stage_user('check'))
        self.assertNotIn('cash_bank', self.row(rid)['actions'])
        self.assertEqual(self.change(rid, self.other_bank()).status_code, 409)

    def test_other_currency_archived_same_bank_and_stale_version_are_refused(self):
        rid = self.cash_request()
        self.assertEqual(self.change(rid, self.other_bank('USD', 'Synthetic dollar bank')).status_code, 422)
        self.assertEqual(self.change(rid, self.acc).status_code, 422)
        archived = self.other_bank(name='Synthetic closed bank')
        with unit(True) as s:
            s.get(Account, archived).archived = True
        self.assertEqual(self.change(rid, archived).status_code, 409)
        version = self.row(rid)['cash_funding']['version']
        self.assertEqual(self.change(rid, self.other_bank(name='Synthetic bank 2'), version=version + 5).status_code, 409)
        self.assertEqual(self.snapshot(rid)['bank'], self.acc)

    def test_only_the_right_to_edit_requests_changes_the_bank(self):
        rid = self.cash_request()
        bank = self.other_bank()
        client, headers = self.make_user('accountant', 'synthetic_payer_bank')
        self.assertEqual(self.change(rid, bank, client, headers).status_code, 403)
        self.assertEqual(self.snapshot(rid)['bank'], self.acc)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(CashFundingBankTests(name) for name in loader.getTestCaseNames(CashFundingBankTests)
                              if name in vars(CashFundingBankTests))


if __name__ == '__main__':
    unittest.main()
