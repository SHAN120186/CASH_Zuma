"""2.48.0: «Сменить банк» of a cash withdrawal not taken yet keeps the approval. Synthetic data only."""
import json
import time
import unittest
from datetime import timedelta

from sqlalchemy import select

import tests.test_cash_funding as funding_base
from app.cash_funding_bank import ACTION
from app.db import Account, Audit, CashFunding, PaymentRequest, Setting, TelegramLink, User, unit
from app.services import today


class CashFundingBankTests(funding_base.CashFundingTests):
    def other_bank(self, currency='UZS', name='Synthetic new bank'):
        response = self.post('/api/accounts', {'name': name, 'kind': 'bank', 'currency': currency, 'opening': '5000000',
                                               'opening_date': self.date})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    def hide(self, account):
        response = self.post(f'/api/accounts/{account}/card-visibility', {'hidden': True})
        self.assertEqual(response.status_code, 200, response.text)

    def old_card_request(self, **options):
        """A cash request whose plan names the test bank, and the test bank's card is hidden: an old bank."""
        rid = self.cash_request(**options)
        self.hide(self.acc)
        return rid

    def statement_debit(self, amount, day=None, document='777', request_id=None, status='review'):
        """A committed statement of the old bank (the test bank) with one debit."""
        from app.bank_statement_models import BankStatementBatch, BankStatementLine
        from app.db import now
        day = day or today()
        with unit(True) as s:
            s.info['company_id'] = self.company
            bank = s.get(Account, self.acc)
            admin = s.scalar(select(User).where(User.username == 'admin'))
            batch = BankStatementBatch(
                company_id=self.company, account_id=bank.id, created_by=admin.id, filename='Synthetic old bank.html',
                sha256=f'{document:0>64}'[:64], account_number='20208000000000000001', owner_name='Synthetic company',
                owner_inn='300000001', currency='UZS', period_from=day, period_to=day, opening=bank.opening,
                closing=bank.opening - amount, debit_total=amount, credit_total=0, balance_matches=True,
                declared_totals_match=True, source_ready=True, status='committed', committed_at=now())
            s.add(batch)
            s.flush()
            s.add(BankStatementLine(
                company_id=self.company, batch_id=batch.id, account_id=bank.id, line=1, date=day, direction='out',
                amount=amount, document_number=document, correspondent_mfo='00014',
                correspondent_account='20208000000000000002', correspondent_name='Synthetic company',
                correspondent_inn='300000001', purpose='Снятие наличных в кассу', fingerprint=f'{document:f>64}'[:64],
                status=status, classification='unresolved', include_in_daily=True, request_id=request_id))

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
        rid = self.old_card_request()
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
        self.hide(self.acc)
        before = self.snapshot(rid)
        self.assertEqual(before['status'], 'pending')
        bank = self.other_bank()
        self.assertEqual(self.change(rid, bank).status_code, 200)
        self.assertEqual(self.snapshot(rid), {**before, 'bank': bank})

    def test_after_the_withdrawal_the_bank_does_not_change(self):
        rid = self.cash_request()
        self.funding_action(rid, 'withdraw', *self.stage_user('check'))
        self.hide(self.acc)
        self.assertNotIn('cash_bank', self.row(rid)['actions'])
        self.assertEqual(self.change(rid, self.other_bank()).status_code, 409)

    def test_other_currency_archived_same_bank_and_stale_version_are_refused(self):
        rid = self.old_card_request()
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
        rid = self.old_card_request()
        bank = self.other_bank()
        client, headers = self.make_user('accountant', 'synthetic_payer_bank')
        self.assertEqual(self.change(rid, bank, client, headers).status_code, 403)
        self.assertEqual(self.snapshot(rid)['bank'], self.acc)

    # ---------------------------------------------------------------- found by the independent review of 2.48.0
    def test_only_an_old_card_is_left_and_the_button_follows_it(self):
        rid = self.cash_request()
        bank = self.other_bank()
        self.assertNotIn('cash_bank', self.row(rid)['actions'])
        response = self.change(rid, bank)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn('скройте карточку старого банка', response.json()['detail'])
        self.hide(self.acc)
        self.assertIn('cash_bank', self.row(rid)['actions'])
        listed = self.client.get('/api/requests?paginated=true&page=1&page_size=50', headers=self.h).json()['items']
        self.assertIn('cash_bank', next(item for item in listed if item['id'] == rid)['actions'])
        self.assertEqual(self.snapshot(rid)['bank'], self.acc)

    def test_draft_is_corrected_by_the_usual_edit(self):
        rid = self.cash_request(submit=False)
        self.hide(self.acc)
        self.assertNotIn('cash_bank', self.row(rid)['actions'])
        response = self.change(rid, self.other_bank())
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn('обычной правкой', response.json()['detail'])
        self.assertEqual(self.snapshot(rid)['bank'], self.acc)

    def test_hidden_or_moved_new_bank_is_refused(self):
        rid = self.old_card_request()
        hidden = self.other_bank(name='Synthetic other old card')
        self.hide(hidden)
        response = self.change(rid, hidden)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn('Карточка нового банка скрыта', response.json()['detail'])
        moved = self.other_bank(name='Synthetic moved card')
        with unit(True) as s:
            from app.bank_statement_identity import move_key
            s.add(Setting(key=move_key(self.company, moved), value=json.dumps({
                'source_id': moved, 'target_id': self.acc, 'cutoff': str(today() - timedelta(days=5)),
                'account_numbers': []})))
        response = self.change(rid, moved)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn('перенесены на другой счёт', response.json()['detail'])
        self.assertEqual(self.snapshot(rid)['bank'], self.acc)

    def test_debit_of_the_old_bank_statement_keeps_the_bank(self):
        """The old bank's statement already shows the gross (or net) debit: the cash may have left the old bank, so
        moving the plan would let the same withdrawal be booked twice."""
        rid = self.old_card_request()
        bank = self.other_bank()
        self.statement_debit(100000000)  # the gross 1 000 000.00 of the plan
        response = self.change(rid, bank)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn('возможно, наличные по заявке уже сняты со старого банка', response.json()['detail'])
        self.assertEqual(self.snapshot(rid)['bank'], self.acc)

    def test_net_debit_counts_and_unrelated_debits_do_not(self):
        rid = self.old_card_request()
        bank = self.other_bank()
        # Tied to another request, long before the request existed, another amount: none of them can be this cash.
        other = self.cash_request()
        self.statement_debit(100000000, document='801', request_id=other)
        self.statement_debit(100000000, day=today() - timedelta(days=31), document='802')
        self.statement_debit(55500000, document='803')
        self.assertEqual(self.change(rid, bank).status_code, 200)
        rid2 = self.cash_request()
        self.statement_debit(99000000, document='804')  # the net 990 000.00, the fee in a separate line
        self.assertEqual(self.change(rid2, bank).status_code, 409)

    def test_debit_shortly_before_the_request_also_keeps_the_bank(self):
        # The bank paid on the eve of the request: the request was written after the payment.
        rid = self.old_card_request()
        self.statement_debit(100000000, day=today() - timedelta(days=1), document='805')
        self.assertEqual(self.change(rid, self.other_bank()).status_code, 409)

    def test_stale_form_and_decision_after_the_change_are_refused(self):
        rid = self.cash_request(submit=False)
        self.assertEqual(self.upload(rid).status_code, 200)
        self.assertEqual(self.post(f'/api/requests/{rid}/decision', {'action': 'submit'}).status_code, 200)
        self.hide(self.acc)
        stale = self.row(rid)
        bank = self.other_bank()
        response = self.change(rid, bank)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertGreater(response.json()['request_version'], stale['version'])
        funding = stale['cash_funding']
        body = {'company_id': stale['company_id'], 'account_id': stale['account_id'], 'channel': 'cash',
                'currency': stale['currency'], 'category_id': stale['category_id'], 'counterparty': stale['counterparty'],
                'amount': stale['amount'], 'date': stale['date'], 'purpose': stale['purpose'] + ' (уточнено)',
                'priority': stale['priority'], 'status': 'pending', 'version': stale['version'],
                'reason': 'Уточнено назначение платежа без смены банка',
                'cash_funding': {'bank_account_id': funding['bank_account_id'], 'gross_amount': funding['gross_amount'],
                                 'fee_percent': funding['fee_percent'], 'fee_category_id': funding['fee_category_id']}}
        self.assertEqual(self.client.put(f'/api/requests/{rid}', json=body, headers=self.h).status_code, 409)
        client, headers = self.stage_user('check')
        decision = client.post(f'/api/requests/{rid}/decision', json={'action': 'check', 'version': stale['version']},
                               headers=headers)
        self.assertEqual(decision.status_code, 409, decision.text)
        self.assertEqual(self.snapshot(rid)['bank'], bank)
        with unit() as s:
            audit = s.scalar(select(Audit).where(Audit.entity == 'request', Audit.entity_id == str(rid),
                                                 Audit.action == ACTION))
            detail = json.loads(audit.detail)
            self.assertEqual((detail['version'], detail['new_version']), (stale['version'], response.json()['request_version']))

    def test_section_grant_alone_does_not_change_the_bank(self):
        rid = self.old_card_request()
        bank = self.other_bank()
        client, headers = self.make_user('employee', 'synthetic_requester')
        with unit(True) as s:
            uid = s.scalar(select(User.id).where(User.username == 'synthetic_requester')
                           .execution_options(company_unscoped=True))
            s.add(Setting(key=f'sections:{self.company}:{uid}', value=json.dumps({'version': 1, 'sections': {'requests': 'edit'}})))
        card = client.get(f'/api/requests/{rid}', headers=headers)
        if card.status_code == 200:
            self.assertNotIn('cash_bank', card.json()['actions'])
        self.assertEqual(self.change(rid, bank, client, headers).status_code, 403)
        self.assertEqual(self.snapshot(rid)['bank'], self.acc)
        finance, finance_headers = self.make_user('finance', 'synthetic_finance_director')
        self.assertEqual(self.change(rid, bank, finance, finance_headers).status_code, 200)

    def test_bot_keeps_the_waiting_time_of_the_stage(self):
        rid = self.cash_request(submit=False)
        self.assertEqual(self.upload(rid).status_code, 200)
        self.assertEqual(self.post(f'/api/requests/{rid}/decision', {'action': 'submit'}).status_code, 200)
        for _ in range(2):  # the accountant's check and the finance director: the request waits for the director
            stage = self.row(rid)['approval_stage']
            if stage == 'director':
                break
            response = self.check(rid) if stage == 'check' else self.post(
                f'/api/requests/{rid}/decision', {'action': 'approve', 'note': 'Подтверждаю необходимость'},
                *self.stage_user(stage))
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.row(rid)['approval_stage'], 'director')
        self.hide(self.acc)
        director = self.stage_user('director')
        with unit(True) as s:
            user = s.scalar(select(User).where(User.username == 'chief').execution_options(company_unscoped=True))
            s.add(TelegramLink(user_id=user.id, telegram_user_id=777000111))
        from app.bot_api import pending_items

        def entered():
            with unit() as s:
                return [(item['stage'], item['stage_entered_at']) for item in pending_items(s) if item['request_id'] == rid]
        before = entered()
        self.assertTrue(before)
        time.sleep(1.1)
        self.assertEqual(self.change(rid, self.other_bank()).status_code, 200)
        self.assertEqual(entered(), before)
        director[0].close()


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(CashFundingBankTests(name) for name in loader.getTestCaseNames(CashFundingBankTests)
                              if name in vars(CashFundingBankTests))


if __name__ == '__main__':
    unittest.main()
