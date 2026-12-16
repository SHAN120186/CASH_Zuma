"""Synthetic, real signed import and reversal, no live accounts."""
from datetime import timedelta
from decimal import Decimal
import unittest

from sqlalchemy import event, select

from tests import test_bank_statement_api as api
from app import clock
from app.db import Account, Ledger, PaymentRequest, engine, unit
from app.services import account_balance, effective_cashflows
from app.treasury_models import PaymentSplit


class InstallmentTests(api.BankStatementTests):
    def setUp(self):
        super().setUp()
        with unit(True) as s:
            s.get(Account, self.acc).opening = 1000000000
        self.budget('20000000')
        created = self.request('10000000').json()
        self.rid, self.number = created['id'], created['number']
        with unit(True) as s:
            s.get(PaymentRequest, self.rid).counterparty_inn = '300000002'
        self.assertEqual(self.approve(self.rid).status_code, 200)

    def part(self, value='6000000.00', doc='21', line=6, **kw):
        return {**self.bank_row(number=doc, amount=value, date=str(clock.FROZEN), line=line),
                'purpose': f'Оплата {self.number}', **kw}

    def draft(self, rows, opening='10000000.00'):
        total = sum(Decimal(row['debit']) for row in rows)
        source = dict(self.source(rows), opening_balance=opening, debit_total=str(total),
                      closing_balance=str(Decimal(opening)-total),
                      period_from=str(clock.FROZEN), period_to=str(clock.FROZEN))
        response = self.preview(source)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def signed(self, draft, expected=200):
        result = self.commit(draft['id'], confirm_account=True, confirm_currency=True,
                             preview_token=draft['preview_token'])
        self.assertEqual(result.status_code, expected, result.text)
        return result.json()

    def check_book(self, remaining, count):
        with unit() as s:
            self.assertEqual(account_balance(s, s.get(Account, self.acc), clock.FROZEN), remaining)
            req = s.get(PaymentRequest, self.rid)
            self.assertEqual(req.status, 'approved' if remaining else 'paid')
            if remaining:
                self.assertEqual(req.amount, remaining)
            entries = list(s.scalars(effective_cashflows(s).where(Ledger.account_id == self.acc)))
            self.assertEqual(len(entries), count)
            self.assertEqual(len({e.request_id for e in entries if e.request_id}), count)
            self.assertEqual(sum(e.amount for e in entries), 1000000000 - remaining)
        for archive, expected in (('active', bool(remaining)), ('archived', not remaining)):
            response = self.client.get('/api/requests', params={'archive': archive},
                                       headers={**self.h, 'X-Company-ID':str(self.company)})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual([r['id'] for r in response.json()], [self.rid] if expected else [])
            if expected and count:
                self.assertEqual(response.json()[0]['installment']['original'], '10000000.00')

    def test_two_days_signed_replay_and_final(self):
        p = self.draft([self.part()])
        self.assertEqual(p['rows'][0].get('installment', {}).get('remaining'), '4000000.00', p['rows'])
        self.check_book(1000000000, 0)
        result = self.signed(p)
        self.assertEqual(result['auto_paid'], 0)
        self.assertTrue(result['full_reconciliation'], result)
        self.assertEqual(result['partial_payments'][0]['paid'], '6000000.00')
        self.assertEqual(self.row(self.rid)['installment']['remaining'], '4000000.00')
        self.signed(p, 409)
        replay = self.draft([self.part()])
        self.assertFalse(any(row.get('installment') or row['status'] == 'auto_pay_candidate'
                             for row in replay['rows']))
        self.assertTrue(replay['rows'][0]['uncertain'])
        self.check_book(400000000, 1)
        clock.FROZEN += timedelta(days=1)
        self.payer[0].close()
        self.client.close()
        self.payer = self.relogin('statement_payer')
        self.client, self.h = self.relogin('admin')
        final = self.signed(self.draft([self.part('4000000.00', '22')], '4000000.00'))
        self.assertEqual(final['auto_paid'], 1, final)
        self.assertEqual(final['partial_payments'], [])
        self.check_book(0, 2)
        self.assertEqual(self.row(self.rid)['installment']['paid'], '10000000.00')

    def test_uzs_part_cannot_be_removed_or_closed_separately(self):
        self.signed(self.draft([self.part()]))
        with unit() as s:
            child = s.scalar(select(PaymentSplit.child_request_id).where(
                PaymentSplit.parent_request_id == self.rid))
            version = s.get(PaymentRequest, child).version
        finance = self.stage_user('finance')
        for action, payload in (
            ('delete', {'reason': 'Проверка удаления части оплаты'}),
            ('decision', {'action': 'close', 'note': 'Проверка закрытия части оплаты'}),
        ):
            with self.subTest(action=action):
                response = self.post(f'/api/requests/{child}/{action}', dict(payload, version=version), *finance)
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(response.json()['detail'],
                                 'Это часть оплаты заявки: её не удаляют и не меняют отдельно.')
                self.check_book(400000000, 1)

    def test_card_loads_all_parts_in_the_existing_query_budget(self):
        self.signed(self.draft([self.part('2000000.00'), self.part('4000000.00', '22', line=7)]))
        with unit() as s:
            children = list(s.scalars(select(PaymentSplit.child_request_id).where(
                PaymentSplit.parent_request_id == self.rid)))
        self.assertEqual(len(children), 2)

        def installment(rid):
            selects = []
            def record(conn, cursor, statement, parameters, context, many):
                if statement.lstrip().lower().startswith('select'):
                    selects.append(statement)
            event.listen(engine, 'before_cursor_execute', record)
            try:
                card = self.client.get(f'/api/requests/{rid}', headers=self.h)
            finally:
                event.remove(engine, 'before_cursor_execute', record)
            self.assertEqual(card.status_code, 200, card.text)
            self.assertLessEqual(len(selects), 5)
            return card.json()['installment']

        partial = installment(self.rid)
        self.assertEqual((partial['paid'], partial['remaining']), ('6000000.00', '4000000.00'))
        for rid in children:
            self.assertEqual(installment(rid), {'parent_number': self.number})
        self.check_book(400000000, 2)

    def test_legacy_parent_keeps_its_number_when_a_new_installment_gets_an_annual_number(self):
        # Reproduce a pre-upgrade request without changing any foreign keys.
        with unit(True) as s:
            s.get(PaymentRequest, self.rid).registration_number = None
        self.number = f'CF-{self.rid:05d}'
        self.signed(self.draft([self.part()]))
        with unit() as s:
            child_id = s.scalar(select(PaymentSplit.child_request_id).where(
                PaymentSplit.parent_request_id == self.rid))
        self.assertIsNotNone(child_id)
        child = self.row(child_id)
        self.assertRegex(child['number'], rf'^CF-U-{clock.FROZEN.year}-[0-9]{{5}}$')
        self.assertEqual(child['installment'], {'parent_number': self.number})
        self.assertEqual(self.row(self.rid)['number'], self.number)
        self.assertEqual(self.row(self.rid)['installment']['remaining'], '4000000.00')
        self.check_book(400000000, 1)

    def test_two_parts_same_file(self):
        draft = self.draft([self.part(), self.part('4000000.00', '22', line=7)])
        self.assertEqual([r.get('installment', {}).get('remaining') for r in draft['rows']],
                         ['4000000.00', '0.00'], draft['rows'])
        result = self.signed(draft)
        self.assertEqual(result['auto_paid'], 1, result)
        self.assertTrue(result['full_reconciliation'])
        self.check_book(0, 2)
        headers = {**self.h, 'X-Company-ID':str(self.company)}
        path = f"/api/bank-statements/{draft['id']}/delete"
        preview = self.client.get(path+'-preview', headers=headers)
        self.assertEqual(preview.status_code, 200, preview.text)
        deleted = self.client.post(path, headers=headers, json={'expected':preview.json()['delete_token'],
                                   'reason':'Проверка отмены тестовой выписки целиком','confirm':True})
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.check_book(1000000000, 0)

    def test_identical_amounts_different_documents(self):
        first = self.draft([self.part('5000000.00')])
        self.assertEqual(first['rows'][0]['expense_kind'], 'request')
        self.signed(first)
        self.check_book(500000000, 1)
        self.payer[0].close()
        self.client.close()
        clock.FROZEN += timedelta(days=1)
        self.payer = self.relogin('statement_payer')
        self.client, self.h = self.relogin('admin')
        final = self.draft([self.part('5000000.00','22')],'5000000.00')
        self.assertEqual(final['rows'][0]['status'], 'auto_pay_candidate',final['rows'])
        self.signed(final)
        self.check_book(0, 2)

    def test_three_payments_across_an_extended_file(self):
        old = self.draft([self.part()])
        self.signed(old)
        next_draft = self.draft([self.part(), self.part('1500000.00','22',line=7)])
        client, headers = self.payer
        base = f"/api/bank-statements/{next_draft['id']}/extend"
        seen = client.post(base+'/preview', headers=headers)
        self.assertEqual(seen.status_code, 200, seen.text)
        done = client.post(base+'/commit', headers=headers, json={'token':seen.json()['token'],'confirm':True})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(done.json()['added_lines'], 1)
        self.check_book(400000000, 1)
        base = f"/api/bank-statements/{old['id']}/reprocess"
        preview = client.post(base+'/preview',headers=headers,json={})
        self.assertEqual(preview.status_code, 200, preview.text)
        payload = {'confirm': True,'preview_token':preview.json()['preview_token']}
        result = client.post(base+'/commit',headers=headers,json=payload)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()['full_reconciliation'], result.text)
        self.assertEqual(result.json()['partial_payments'][0]['paid'], '7500000.00')
        self.check_book(250000000, 2)
        self.assertEqual(client.post(base+'/commit',headers=headers,json=payload).status_code, 409)
        self.check_book(250000000, 2)
        clock.FROZEN += timedelta(days=1)
        self.payer[0].close()
        self.client.close()
        self.payer = self.relogin('statement_payer')
        self.client, self.h = self.relogin('admin')
        self.signed(self.draft([self.part('2500000.00','23')],'2500000.00'))
        self.check_book(0, 3)

    def test_mismatched_payee_and_multiple_references_do_not_reduce_reserve(self):
        p = self.draft([self.part(correspondent_inn='300000003'),
                        self.part('3000000.00','22',line=7,purpose=f'{self.number} и CF-00099')])
        self.assertEqual([row['status'] for row in p['rows']], ['review','review'])
        self.signed(p)
        self.check_book(1000000000, 0)

    def test_receipt_without_article_and_bank_part(self):
        incoming = self.part('1000000.00','22',line=7,direction='in',purpose='Оплата покупателя',
                             correspondent_inn='300000003',debit='0.00',credit='1000000.00')
        source = dict(self.source([self.part(),incoming]), opening_balance='10000000.00',
                      debit_total='6000000.00',credit_total='1000000.00',closing_balance='5000000.00')
        draft = self.preview(source).json()
        self.assertEqual(draft['rows'][1].get('category_source'), 'unclassified')
        result = self.signed(draft)
        self.assertEqual(result['suspense']['credit_total'],'1000000.00')
        self.assertEqual(result['posting_summary']['ledger_closing'], '5000000.00')
        self.assertEqual(result['partial_payments'][0]['remaining'], '4000000.00')

    def test_stale_confirmation(self):
        p = self.draft([self.part()])
        with unit(True) as s:
            s.get(PaymentRequest, self.rid).decision_note = 'Версия изменилась'
        self.signed(p, 409)
        self.check_book(1000000000, 0)

    def test_conflicting_document_stays_for_review(self):
        draft = self.draft([self.part(), self.part('4000000.00', line=7)])
        self.assertFalse(any(row.get('installment') for row in draft['rows']))
        self.signed(draft)
        self.check_book(1000000000, 0)

    def test_reversal_returns_only_the_open_reserve(self):
        self.signed(self.draft([self.part()]))
        with unit() as s:
            part = s.scalar(select(PaymentSplit))
            entry_id = s.scalar(select(Ledger.id).where(Ledger.request_id == part.child_request_id))
        response = self.post(f'/api/ledger/{entry_id}/reverse',
                             {'reason':'Исправление частичной оплаты по выписке'}, *self.stage_user('finance'))
        self.assertEqual(response.status_code, 200, response.text)
        self.check_book(1000000000, 0)
        self.assertIsNone(self.row(self.rid)['installment'])


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(InstallmentTests(name) for name in loader.getTestCaseNames(InstallmentTests)
                              if name in vars(InstallmentTests))


def tearDownModule():
    api.tearDownModule()
