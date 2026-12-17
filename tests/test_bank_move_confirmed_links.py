"""2.42.0: payments through the State Treasury and the links a person confirms in «Перенести операции на другой банк».

The owner's case of 01.12.2026 in synthetic form: the month statement of the new bank is committed on the new card,
the payments were recorded by hand on the old card, and the move must link them without posting anything twice.
Some bank lines repeat no single manual payment: one bank payment for two requests, one request paid in two bank
payments, a payment through the treasury whose correspondent is the treasury, a bank amount 8 tiyin lower than the
recorded one, and a cash withdrawal that the bank shows as two transfers and two small fees. Every name, number, INN
and amount is invented; dates are relative.
"""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import func, select

import tests.test_bank_account_move as move
import tests.test_site as base
from app.bank_statement_line_group import (accounted_group_line_ids, group_binding, group_note, treasury_payee,
                                           treasury_repeats)
from app.bank_statement_models import BankStatementLine
from app.db import Account, Audit, CashFunding, Category, Ledger, PaymentRequest, Setting, unit

TREASURY_ACCOUNT = '23402000300100001010'
ALL = dict(keep_balance=True, link_statement=True, align_target_opening=True, delete_source_drafts=True)


class ConfirmedLinkTests(move.BankAccountMoveTests):
    # ---------------------------------------------------------------- подготовка
    def treasury_row(self, n, day, amount, document, purpose):
        return {**self.move_bank_row(n, day, 'out', amount, document, 'Ягона газна хисобвараги', '201122919', purpose),
                'correspondent_account': TREASURY_ACCOUNT}

    def links_case(self, extra_rows=()):
        """The old card holds the manual payments of seven requests and one income from the cutoff; the new card's
        month statement (opening 0, while the new card opened at 15.00, so the import posts nothing) shows the bank."""
        self.income = self.income_category()
        r = {}
        r['a1'] = self.approved_request('600', counterparty='Supplier LLC', inn='301234567')
        r['a2'] = self.approved_request('450', counterparty='Supplier LLC', inn='301234567')
        r['b'] = self.approved_request('250', counterparty='Third Supplier LLC', inn='301234569')
        r['t1'] = self.approved_request('320', counterparty='Testing Centre', inn='301234570')
        r['t2'] = self.approved_request('400', counterparty='Power Grid JSC', inn='301234571')
        r['t3'] = self.approved_request('500', counterparty='Registration Centre', inn='301234572')
        r['f'] = self.approved_request('195.98', counterparty='Packing LLC', inn='301234573')
        self.r = r
        with unit(True) as s:
            s.get(Account, self.new).opening = 1_500
        self.hide(self.old)
        p = {}
        p['a1'] = self.entry(self.old, 'out', 60_000, self.day(3), request_id=r['a1'], reference='PP-700')
        p['a2'] = self.entry(self.old, 'out', 45_000, self.day(3), request_id=r['a2'], reference='PP-700/1')
        p['b'] = self.entry(self.old, 'out', 25_000, self.day(2), request_id=r['b'], reference='MANUAL-B')
        p['t1'] = self.entry(self.old, 'out', 32_000, self.day(3), request_id=r['t1'], reference='MANUAL-T1')
        p['t2'] = self.entry(self.old, 'out', 40_000, self.day(3), request_id=r['t2'], reference='PP-902')
        p['t3'] = self.entry(self.old, 'out', 50_000, self.day(2), request_id=r['t3'], reference='MANUAL-T3')
        p['f'] = self.entry(self.old, 'out', 19_598, self.day(2), request_id=r['f'], reference='MANUAL-F')
        p['m1'] = self.entry(self.old, 'in', 300_000, self.day(5), category=self.income, reference='PP-501')
        self.p = p
        with unit(True) as s:
            for rid in r.values():
                s.get(PaymentRequest, rid).status = 'paid'
        rows = [self.move_bank_row(1, self.day(5), 'in', '3000.00', 'PP-501', 'Buyer LLC', '301234590', 'Оплата за товар'),
                self.move_bank_row(2, self.day(4), 'out', '1050.00', 'PP-700', 'Supplier LLC', '301234567', 'Оплата поставки'),
                self.move_bank_row(3, self.day(4), 'out', '150.00', 'PP-801', 'Third Supplier LLC', '301234569', 'Оплата поставки'),
                self.move_bank_row(4, self.day(3), 'out', '100.00', 'PP-802', 'Third Supplier LLC', '301234569', 'Оплата поставки'),
                self.treasury_row(5, self.day(4), '320.00', 'PP-901', '09510~460010860262737015300199001~301234570~Испытания'),
                self.treasury_row(6, self.day(4), '400.00', 'PP-902', '08201~4014228606272393450954354~000000000~Электроэнергия'),
                self.treasury_row(7, self.day(3), '500.00', 'PP-903', '08201~4014228607262803425134054~000000000~Госпошлина'),
                self.move_bank_row(8, self.day(2), 'out', '195.90', 'PP-904', 'Packing LLC', '301234573', 'Гофрокороб'),
                *extra_rows]
        credit = sum(move.cents(row['amount']) for row in rows if row['direction'] == 'in')
        debit = sum(move.cents(row['amount']) for row in rows if row['direction'] == 'out')
        self.closing = credit - debit
        source = {**self.source(move.N_NEW, self.day(5), self.day(1)), 'opening_balance': '0.00',
                  'closing_balance': f'{self.closing / 100:.2f}', 'debit_total': f'{debit / 100:.2f}',
                  'credit_total': f'{credit / 100:.2f}', 'rows': rows}
        data, _ = self.import_month(source)
        self.batch_id = data['id']
        self.lines = {n: line.id for n, line in self.statement_lines(self.batch_id).items()}
        return data

    def everything(self, **extra):
        return dict(ALL, check_date=str(self.day(1)), bank_balance=f'{self.closing / 100:.2f}', **extra)

    def owner_links(self):
        p, n = self.p, self.lines
        return [{'ledger_ids': [p['a1'], p['a2']], 'line_ids': [n[2]]},
                {'ledger_ids': [p['b']], 'line_ids': [n[3], n[4]]},
                {'ledger_ids': [p['t3']], 'line_ids': [n[7]]},
                {'ledger_ids': [p['f']], 'line_ids': [n[8]], 'fix_amount': True}]

    def ledger(self, *ids):
        with unit() as s:
            return {row.id: (row.account_id, row.amount, row.date) for row in s.scalars(select(Ledger).where(Ledger.id.in_(ids)))}

    def accounted(self):
        from app.bank_statement_guard import accounted_line_ids
        with unit() as s:
            s.info['company_id'] = self.company
            lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == self.batch_id)))
            return accounted_line_ids(s, lines, s.get(Account, self.new))

    # ---------------------------------------------------------------- 1. правило казначейства
    def test_a_treasury_debit_names_its_payee_in_the_purpose(self):
        def line(purpose, document='PP-1', inn='201122919', account=TREASURY_ACCOUNT):
            return SimpleNamespace(correspondent_inn=inn, correspondent_account=account, purpose=purpose,
                                   document_number=document)
        named = line('09510~460010860262737015300199001~301234570~Испытания')
        self.assertEqual(treasury_payee(named), '301234570')
        self.assertTrue(treasury_repeats(named, '301234570', 'ANY'))
        self.assertFalse(treasury_repeats(named, '301234571', 'PP-1'), 'another payee INN is another payment')
        placeholder = line('08201~4014228606272393450954354~000000000~Электроэнергия', document='1007')
        self.assertTrue(treasury_repeats(placeholder, '306350099', '1007'), 'the placeholder INN needs the same document')
        self.assertFalse(treasury_repeats(placeholder, '306350099', '1009'))
        self.assertFalse(treasury_repeats(placeholder, '306350099', ''))
        self.assertFalse(treasury_repeats(line('08201~4014228606272393450954354~000000000~X', document=''), '306350099', ''))
        self.assertIsNone(treasury_payee(line('09510~460010860262737015300199001~301234570~X', inn='301234567',
                                              account='20208000000000000099')), 'not a treasury correspondent')
        self.assertIsNone(treasury_payee(line('Оплата поставки')), 'a plain purpose names no payee')
        self.assertFalse(treasury_repeats(placeholder, '000000000', 'MANUAL-1'),
                         'a placeholder request INN proves nothing either: only the document number does')
        self.assertTrue(treasury_repeats(placeholder, '000000000', '1007'))

    # ---------------------------------------------------------------- 2. сценарий владельца
    def test_without_the_confirmed_links_the_bank_check_refuses_and_names_the_rest(self):
        """The treasury rule links what it proves; the rest stays unlinked, the import would post its bank lines, and the
        bank check refuses: the same money would be counted twice."""
        self.links_case()
        review = self.checked(**self.everything())
        self.assertFalse(review['can_commit'])
        self.assertIn('bank_check', self.codes(review))
        links = review['links']
        linked = {item['ledger_id']: item['basis'] for item in links['items']}
        self.assertEqual(linked, {self.p['m1']: 'document', self.p['t1']: 'date', self.p['t2']: 'document'},
                         'the treasury payee INN and the document number with a placeholder INN')
        self.assertEqual({item['ledger_id'] for item in links['unlinked_rows']},
                         {self.p[key] for key in ('a1', 'a2', 'b', 't3', 'f')})
        self.assertEqual(review['bank_check']['difference'], '1995.98',
                         'exactly the unlinked manual payments are counted a second time by their bank lines')

    def test_the_confirmed_links_close_the_month_without_a_second_expense(self):
        self.links_case()
        count = self.ledger_count()
        state = self.state()
        review = self.checked(**self.everything(links=self.owner_links()))
        self.assertEqual(self.state(), state, 'the check is a dry run')
        self.assertEqual(review['blockers'], [], review['blockers'])
        self.assertTrue(review['can_commit'])
        self.assertEqual(review['posted'], [], 'the import posts none of the linked lines')
        self.assertEqual(review['links']['unlinked_rows'], [])
        self.assertEqual({key: review['bank_check'][key] for key in ('bank', 'ledger', 'statement', 'matches')},
                         {'bank': '284.10', 'ledger': '284.10', 'statement': '284.10', 'matches': True})
        self.assertEqual([(item['number'], item['amount'], item['amount_fix']) for item in review['confirmed_links']],
                         [(1, '1050.00', None), (2, '250.00', None), (3, '500.00', None),
                          (4, '195.90', {'ledger_id': self.p['f'], 'old': '195.98', 'new': '195.90', 'cash_funding_id': None})])
        confirmed = [item for item in review['links']['items'] if item['basis'] == 'confirmed']
        self.assertEqual(sorted((item['line'], item['ledger_id']) for item in confirmed),
                         [(2, self.p['a1']), (3, self.p['b']), (4, self.p['b']), (7, self.p['t3']), (8, self.p['f'])])

        done = self.commit(review['token'], **self.everything(links=self.owner_links()))
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(self.ledger_count(), count, 'no operation is created')
        lines = self.statement_lines(self.batch_id)
        self.assertEqual({n: (lines[n].status, lines[n].ledger_id, lines[n].request_id) for n in (2, 3, 4, 7, 8)},
                         {2: ('manual_match', self.p['a1'], self.r['a1']), 3: ('manual_match', self.p['b'], self.r['b']),
                          4: ('manual_match', self.p['b'], self.r['b']), 7: ('manual_match', self.p['t3'], self.r['t3']),
                          8: ('manual_match', self.p['f'], self.r['f'])})
        self.assertEqual(group_binding(lines[2]), {'bank_line_group': 1, 'ledger_ids': sorted([self.p['a1'], self.p['a2']]),
                                                   'line_ids': [lines[2].id], 'amount': 105_000})
        self.assertEqual(group_binding(lines[3])['line_ids'], sorted([lines[3].id, lines[4].id]))
        self.assertIsNone(group_binding(lines[7]), 'one line for one operation is a plain link')
        self.assertEqual(self.accounted(), set(self.lines.values()), 'every line of the month accounts for its money once')
        rows = self.ledger(*self.p.values())
        self.assertEqual({row[0] for row in rows.values()}, {self.new})
        self.assertEqual((rows[self.p['a1']][2], rows[self.p['a2']][2]), (self.day(4), self.day(4)), 'one bank day')
        self.assertEqual(rows[self.p['b']][2], self.day(3), 'paid in full on the last bank payment')
        self.assertEqual(rows[self.p['f']][1], 19_590, 'the bank amount')
        self.assertEqual(self.balance_on(self.new, self.day(1)), self.closing)
        with unit() as s:
            self.assertIsNone(s.get(Setting, f'bsu:{self.company}:{self.new}:{self.batch_id}'), 'the statement reconciles')
            fixed = json.loads(s.scalar(select(Audit.detail).where(
                Audit.action == 'Сумма операции исправлена по выписке при переносе', Audit.entity_id == str(self.p['f']))))
            self.assertEqual((fixed['old_amount'], fixed['new_amount'], fixed['request_id']), ('195.98', '195.90', self.r['f']))
            confirmed_audit = [json.loads(a.detail) for a in s.scalars(select(Audit).where(
                Audit.action == 'Связана строка выписки при переносе операций'))
                if json.loads(a.detail).get('basis') == 'confirmed']
            self.assertEqual(len(confirmed_audit), 5)
            self.assertEqual({req.status for req in s.scalars(select(PaymentRequest).where(
                PaymentRequest.id.in_(list(self.r.values()))))}, {'paid'}, 'every request stays paid')
        # «Повторная проверка выписки» keeps the links and posts nothing.
        client, headers = self.payer_client()
        count = self.ledger_count()
        statuses = {n: line.status for n, line in self.statement_lines(self.batch_id).items()}
        checked = client.post(f'/api/bank-statements/{self.batch_id}/reprocess/preview', headers=headers, json={})
        self.assertEqual(checked.status_code, 200, checked.text)
        self.assertFalse([row for row in checked.json()['rows'] if row['status'] == 'review'],
                         'every line of the month is accounted: a group is proved as a whole')
        reprocess = client.post(f'/api/bank-statements/{self.batch_id}/reprocess/commit', headers=headers, json={
            'preview_token': checked.json()['preview_token'], 'confirm': True})
        self.assertEqual(reprocess.status_code, 200, reprocess.text)
        self.assertEqual(self.ledger_count(), count)
        self.assertEqual({n: line.status for n, line in self.statement_lines(self.batch_id).items()}, statuses)
        grouped = next(row for row in checked.json()['rows'] if row['id'] == self.lines[2])
        self.assertEqual((grouped['line_group']['amount'], grouped['review_note']),
                         ('1050.00', 'Строки банка и операции связаны группой: сумма строк равна сумме операций '
                                     '(подтверждено при переносе операций).'))
        closing = self.closing_paid(self.payer_client())
        self.assertFalse({row['line_id'] for key in ('ready', 'manual', 'blocked') for row in closing[key]}
                         & set(self.lines.values()))
        self.assert_journal_matches_the_ledger()

    def test_a_changed_operation_breaks_its_group_and_the_lines_wait_again(self):
        self.links_case()
        review = self.checked(**self.everything(links=self.owner_links()))
        self.assertEqual(self.commit(review['token'], **self.everything(links=self.owner_links())).status_code, 200)
        with unit(True) as s:
            s.get(Ledger, self.p['a2']).amount = 45_001
        lines = self.statement_lines(self.batch_id)
        self.assertNotIn(lines[2].id, self.accounted(), 'the group no longer proves its sum')
        self.assertIn(lines[3].id, self.accounted())
        with unit(True) as s:
            s.get(Ledger, self.p['a2']).amount = 45_000
            # A line taken out of the group by hand breaks the whole group, not just itself.
            s.get(BankStatementLine, lines[4].id).review_note = 'Заметка человека'
        accounted = self.accounted()
        self.assertTrue({lines[2].id} <= accounted)
        self.assertFalse({lines[3].id, lines[4].id} & accounted)

    # ---------------------------------------------------------------- 3. отказы подтверждённых связей
    def test_a_confirmed_link_is_refused_unless_it_is_exact(self):
        self.links_case()
        p, n = self.p, self.lines
        cases = [
            ([{'ledger_ids': [p['b']], 'line_ids': [n[3]]}], 'сумма строк 150.00 не равна сумме операций 250.00'),
            ([{'ledger_ids': [p['a1'], p['a2']], 'line_ids': [n[2], n[3]]}], 'с одной стороны связи'),
            ([{'ledger_ids': [p['a1'], p['a2']], 'line_ids': [n[2]], 'fix_amount': True}], 'только у одной операции'),
            ([{'ledger_ids': [p['b']], 'line_ids': [n[1]]}], 'одного направления'),
            ([{'ledger_ids': [p['b']], 'line_ids': [999999]}], 'нет в подтверждённых выписках'),
            ([{'ledger_ids': [999999], 'line_ids': [n[3]]}], 'не переносится этим переносом'),
            ([{'ledger_ids': [p['t3']], 'line_ids': [n[7]]}, {'ledger_ids': [p['f']], 'line_ids': [n[7]]}], 'указана дважды'),
        ]
        for links, text in cases:
            review = self.checked(**self.everything(links=links))
            self.assertFalse(review['can_commit'], links)
            self.assertFalse(review['checked'], 'a wrong link stops the check before the dry run')
            self.assertTrue(any(item['code'] == 'confirmed_link' and text in item['text'] for item in review['blockers']),
                            (text, review['blockers']))
        alone = self.checked(**dict(self.everything(links=self.owner_links()), link_statement=False))
        self.assertIn('только вместе с отметкой «Связать с выпиской нового банка»',
                      next(item['text'] for item in alone['blockers'] if item['code'] == 'confirmed_link_flag'))
        # A purpose naming another request's CF number is never someone else's payment.
        with unit(True) as s:
            s.get(BankStatementLine, n[7]).purpose = f'Оплата по заявке {s.get(PaymentRequest, self.r["a1"]).number}'
        named = self.checked(**self.everything(links=[{'ledger_ids': [p['t3']], 'line_ids': [n[7]]}]))
        self.assertTrue(any('номер другой заявки' in item['text'] for item in named['blockers']))

    def test_the_signed_check_covers_the_confirmed_links(self):
        self.links_case()
        review = self.checked(**self.everything(links=self.owner_links()))
        other = self.owner_links()[:3] + [{'ledger_ids': [self.p['f']], 'line_ids': [self.lines[8]]}]
        state = self.state()
        refused = self.commit(review['token'], **self.everything(links=other))
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(self.state(), state)

    # ---------------------------------------------------------------- 4. снятие наличных: перевод и комиссия по банку
    def test_a_cash_withdrawal_shown_as_two_transfers_and_two_fees_takes_the_bank_fee(self):
        """The cash withdrawal was recorded with a 1% fee; the bank shows the net amount as two transfers to the
        company's card and two small fees. The transfer links to the two transfers (the withdrawal keeps its day) and the
        fee takes the bank fees, the withdrawal with it."""
        self.hide(self.old)
        with unit(True) as s:
            s.get(Account, self.new).opening = 1_500
        day = self.day(2)
        with unit(True) as s:
            s.info['company_id'] = self.company
            opened = s.get(Account, self.old).opening_date
            cash = Account(company_id=self.company, name='Синтетическая касса', kind='cash', currency='UZS', opening=0,
                           opening_date=opened, created_by=self.admin_id())
            transit = Account(company_id=self.company, name='Синтетические деньги в пути', kind='transit', currency='UZS',
                              opening=0, opening_date=opened, created_by=self.admin_id())
            fee_category = Category(company_id=self.company, name='Синтетическая комиссия за снятие', type='outcome',
                                    activity='operating')
            s.add_all([cash, transit, fee_category])
            s.flush()
            cash_request = PaymentRequest(creator_id=self.admin_id(), last_editor_id=self.admin_id(), category_id=self.cat,
                                          account_id=cash.id, counterparty='Synthetic payee', amount=9_900_000, due_date=day,
                                          purpose='Пополнение синтетической карты', status='approved', priority='normal')
            s.add(cash_request)
            s.flush()
            funding = CashFunding(company_id=self.company, request_id=cash_request.id, bank_account_id=self.old,
                                  cash_account_id=cash.id, transit_account_id=transit.id, gross_amount=10_000_000,
                                  fee_percent='1', fee_amount=100_000, net_amount=9_900_000, fee_category_id=fee_category.id,
                                  state='in_transit', withdraw_date=day, withdraw_reference='WITHDRAW-SYN-2',
                                  created_by=self.admin_id())
            self.funding_cash = cash.id
            s.add(funding)
            s.flush()
            transfer = Ledger(account_id=self.old, to_account_id=transit.id, kind='transfer', amount=9_900_000, date=day,
                              reference=f'CF-CASH-{funding.id}-WITHDRAW', creator_id=self.admin_id())
            fee = Ledger(account_id=self.old, category_id=fee_category.id, kind='out', amount=100_000, date=day,
                         reference=f'CF-CASH-{funding.id}-FEE', creator_id=self.admin_id())
            s.add_all([transfer, fee])
            s.flush()
            funding.transfer_ledger_id, funding.fee_ledger_id = transfer.id, fee.id
            funding_id, legs = funding.id, (transfer.id, fee.id)
        rows = [self.move_bank_row(1, self.day(5), 'in', '200000.00', 'PP-1', 'Buyer LLC', '301234590', 'Оплата за товар'),
                self.move_bank_row(2, self.day(4), 'out', '60000.00', 'PP-2', 'Synthetic owner', move.OWNER_INN,
                                   'Пополнение корпоративной карты'),
                self.move_bank_row(3, self.day(4), 'out', '240.00', 'PP-3', 'Synthetic bank', '301234591', 'Комиссия банка'),
                self.move_bank_row(4, self.day(3), 'out', '39000.00', 'PP-4', 'Synthetic owner', move.OWNER_INN,
                                   'Пополнение корпоративной карты'),
                self.move_bank_row(5, self.day(3), 'out', '156.00', 'PP-5', 'Synthetic bank', '301234591', 'Комиссия банка')]
        income = self.entry(self.old, 'in', 20_000_000, self.day(5), category=self.income_category(), reference='PP-1')
        credit = sum(move.cents(row['amount']) for row in rows if row['direction'] == 'in')
        debit = sum(move.cents(row['amount']) for row in rows if row['direction'] == 'out')
        self.closing = credit - debit
        source = {**self.source(move.N_NEW, self.day(5), self.day(1)), 'opening_balance': '0.00',
                  'closing_balance': f'{self.closing / 100:.2f}', 'debit_total': f'{debit / 100:.2f}',
                  'credit_total': f'{credit / 100:.2f}', 'rows': rows}
        data, _ = self.import_month(source)
        self.batch_id = data['id']
        n = {k: line.id for k, line in self.statement_lines(self.batch_id).items()}
        links = [{'ledger_ids': [legs[0]], 'line_ids': [n[2], n[4]]},
                 {'ledger_ids': [legs[1]], 'line_ids': [n[3], n[5]], 'fix_amount': True}]
        waiting = self.checked(**self.everything(links=links))
        self.assertTrue(any('только после получения наличных' in item['text'] for item in waiting['blockers']),
                        'until the cash is received the withdrawal is recalculated from its percent')
        with unit(True) as s:
            funding = s.get(CashFunding, funding_id)
            funding.state, funding.receive_date, funding.receive_reference = 'received', day, 'RECEIVE-SYN-2'
        review = self.checked(**self.everything(links=links))
        self.assertEqual(review['blockers'], [], review['blockers'])
        self.assertEqual(review['confirmed_links'][1]['amount_fix'],
                         {'ledger_id': legs[1], 'old': '1000.00', 'new': '396.00', 'cash_funding_id': funding_id})
        done = self.commit(review['token'], **self.everything(links=links))
        self.assertEqual(done.status_code, 200, done.text)
        with unit() as s:
            funding = s.get(CashFunding, funding_id)
            self.assertEqual((funding.fee_amount, funding.gross_amount, funding.net_amount, funding.fee_percent,
                              funding.bank_account_id), (39_600, 9_939_600, 9_900_000, '0.40', self.new))
            # The percent is of the withdrawal (gross), as everywhere else; the amounts are the bank's.
            self.assertEqual({row.id: (row.amount, row.date) for row in s.scalars(select(Ledger).where(Ledger.id.in_(legs)))},
                             {legs[0]: (9_900_000, day), legs[1]: (39_600, day)}, 'the withdrawal keeps its day')
            audit = json.loads(s.scalar(select(Audit.detail).where(
                Audit.action == 'Комиссия снятия наличных исправлена по выписке при переносе')))
            self.assertEqual((audit['before']['fee_amount'], audit['after']['fee_amount'], audit['after']['gross_amount']),
                             ('1000.00', '396.00', '99396.00'))
        from app.cash_funding import _require_active_legs
        with unit() as s:
            s.info['company_id'] = self.company
            _require_active_legs(s, s.get(CashFunding, funding_id))  # the withdrawal and its legs agree
        self.assertEqual(self.accounted(), set(n.values()))
        self.assertEqual(self.balance_on(self.new, self.day(1)), self.closing)
        self.assertIsNotNone(income)

    # ---------------------------------------------------------------- 5. отказы базы и память последнего ответа
    def test_a_failure_of_the_server_is_remembered_as_a_failure(self):
        from app import bank_account_move
        bank_account_move._LAST.clear()
        self.links_case()
        finance = self.stage_user('finance')
        with patch('app.bank_account_move._plan', side_effect=RuntimeError('synthetic')):
            try:
                response = self.preview(**self.everything())
                self.assertEqual(response.status_code, 500)
            except RuntimeError:
                pass
        kept = finance[0].get('/api/ledger/bank-move/last', headers=finance[1]).json()['preview']
        self.assertEqual(kept['error'], {'status': 500, 'detail': 'Сбой на сервере: RuntimeError.'})

    def test_an_operation_sharing_a_document_number_with_a_posted_bank_line_is_a_refusal(self):
        """A manual payment entered earlier from a draft of the same statement carries the number of the bank line; if
        the move posts that line, the two would share one number on the new card: the check refuses and names them."""
        self.links_case(extra_rows=[self.move_bank_row(9, self.day(5), 'in', '5000.00', 'PP-400', 'Third Buyer LLC',
                                                       '301234592', 'Оплата за товар')])
        lines = self.statement_lines(self.batch_id)
        with unit(True) as s:
            # The draft-made payment carries the number of an income line the move posts by the import rules.
            s.get(Ledger, self.p['f']).reference = 'BANK-' + lines[9].fingerprint
        review = self.checked(**self.everything(links=self.owner_links()))
        self.assertFalse(review['can_commit'])
        dry = [item['text'] for item in review['blockers'] if item['code'] == 'dry_run']
        self.assertTrue(dry and f'Операция № {self.p["f"]} старого банка' in dry[0] and 'одним номером документа' in dry[0],
                        review['blockers'])

    def test_group_metadata_is_read_only_from_a_consistent_note(self):
        line = SimpleNamespace(id=7, ledger_id=3, review_note=group_note([3, 4], [7], 1050))
        self.assertEqual(group_binding(line), {'bank_line_group': 1, 'ledger_ids': [3, 4], 'line_ids': [7], 'amount': 1050})
        self.assertEqual(group_binding(SimpleNamespace(id=7, ledger_id=3, review_note=group_note([3], [7], 1050)))['ledger_ids'],
                         [3], 'one line for one operation kept on another day is a group too')
        for note in ('', 'Заметка', group_note([5, 6], [7], 1050), group_note([3, 4], [8], 1050),
                     json.dumps({'bank_line_group': 1, 'ledger_ids': [3, 4], 'line_ids': [7], 'amount': '10.50'})):
            self.assertIsNone(group_binding(SimpleNamespace(id=7, ledger_id=3, review_note=note)), note)
        self.assertIsNone(group_binding(SimpleNamespace(id=7, ledger_id=None, review_note=group_note([3, 4], [7], 1050))))
        with unit() as s:
            self.assertEqual(accounted_group_line_ids(s, [], SimpleNamespace(id=1, company_id=1)), set())

    # ---------------------------------------------------------------- 6. проверка 2.42.0: группа целиком
    def moved(self):
        self.links_case()
        review = self.checked(**self.everything(links=self.owner_links()))
        done = self.commit(review['token'], **self.everything(links=self.owner_links()))
        self.assertEqual(done.status_code, 200, done.text)
        return self.statement_lines(self.batch_id)

    def test_no_other_line_is_linked_to_an_operation_or_request_of_a_group(self):
        """The plain link of a group line points at its first operation only; the second request of the group must not be
        offered or matched to another bank line of the same amount."""
        self.moved()
        _, (other,) = self.batch(self.new, self.day(4), self.day(4), 0, [self.line('out', 45_000, self.day(4))],
                                 number=move.N_THIRD)
        client, headers = self.payer_client()
        offered = client.get(f'/api/bank-statements/lines/{other}/candidates', headers=headers)
        self.assertEqual(offered.status_code, 200, offered.text)
        self.assertNotIn(self.r['a2'], [item['id'] for item in offered.json()['items']])
        refused = client.post(f'/api/bank-statements/lines/{other}/match', headers=headers, json={
            'request_id': self.r['a2'], 'request_version': self.version_of(self.r['a2']), 'confirm': True,
            'note': 'Синтетическая попытка второй связи'})
        self.assertEqual((refused.status_code, refused.json()['detail']), (409, 'Заявка уже связана с другой строкой выписки.'))
        self.assertEqual(self.accounted(), set(self.lines.values()))

    def test_an_imported_line_does_not_take_a_payment_of_a_group(self):
        self.moved()
        source = {**self.source(move.N_NEW, self.day(1), self.day(1)), 'opening_balance': f'{self.closing / 100:.2f}',
                  'closing_balance': f'{(self.closing - 45_000) / 100:.2f}', 'debit_total': '450.00', 'credit_total': '0.00',
                  'rows': [self.move_bank_row(1, self.day(1), 'out', '450.00', 'PP-777', 'Supplier LLC', '301234567',
                                              'Оплата поставки')]}
        preview = self.upload_statement(source, self.new)
        self.assertEqual(preview.status_code, 200, preview.text)
        row = preview.json()['rows'][0]
        self.assertNotEqual(row.get('ledger_id'), self.p['a2'], 'the second payment of the group is linked already')
        self.assertNotIn(row['status'], ('paid_match', 'auto_paid'))

    def test_a_group_is_proved_as_a_whole_from_part_of_its_lines(self):
        """The daily check passes the lines of one day; a request paid on two days is still accounted on each."""
        from app.bank_statement_guard import accounted_line_ids
        lines = self.moved()
        with unit() as s:
            s.info['company_id'] = self.company
            account = s.get(Account, self.new)
            for n in (3, 4):
                one = s.get(BankStatementLine, lines[n].id)
                self.assertEqual(accounted_line_ids(s, [one], account), {one.id}, n)
        from app.daily_reconciliation import build
        with unit() as s:
            s.info['company_id'] = self.company
            for offset, n in ((4, 3), (3, 4)):
                report = build(s, self.day(offset), 'UZS')
                rows = {row['id']: row for row in report['statement_rows']}
                self.assertTrue(rows[lines[n].id]['accounted'], (offset, n))

    def test_the_repeat_of_a_grouped_line_in_a_later_statement_is_resolved_against_it(self):
        lines = self.moved()
        prior = lines[2]
        from app.bank_statement_guard import accounted_line_ids
        batch_id, (repeat_id,) = self.batch(self.new, self.day(4), self.day(3), 0,
                                            [self.line('out', 105_000, self.day(4), 'ambiguous_duplicate', uncertain=True,
                                                       daily=False)], number=move.N_NEW)
        with unit(True) as s:
            repeat = s.get(BankStatementLine, repeat_id)
            for field in ('document_number', 'correspondent_mfo', 'correspondent_account', 'correspondent_name',
                          'correspondent_inn', 'purpose', 'fingerprint'):
                setattr(repeat, field, getattr(prior, field))
            from app.bank_statement_models import BankStatementBatch
            from app.db import now
            s.get(BankStatementBatch, batch_id).committed_at = now()
            s.get(BankStatementBatch, self.batch_id).committed_at = s.get(BankStatementBatch, self.batch_id).committed_at or now()
        client, headers = self.payer_client()
        found = client.get(f'/api/bank-statements/lines/{repeat_id}/duplicate-candidates', headers=headers)
        self.assertEqual(found.status_code, 200, found.text)
        items = found.json()['items']
        self.assertEqual([item['line_id'] for item in items], [prior.id], 'the grouped line is offered')
        done = client.post(f'/api/bank-statements/lines/{repeat_id}/duplicate-resolve', headers=headers, json={
            'prior_line_id': prior.id, 'token': items[0]['token'], 'confirm': True,
            'reason': 'Синтетический повтор строки группы'})
        self.assertEqual(done.status_code, 200, done.text)
        with unit() as s:
            s.info['company_id'] = self.company
            repeat = s.get(BankStatementLine, repeat_id)
            self.assertEqual((repeat.status, repeat.ledger_id), ('duplicate', self.p['a1']))
            self.assertEqual(accounted_line_ids(s, [repeat], s.get(Account, self.new)), {repeat_id},
                             'the repeat is accounted while its group holds')
            self.assertEqual(self.accounted(), set(self.lines.values()), 'and the group itself still holds')

    def test_both_repeats_of_a_two_line_group_are_resolved_in_one_overlapping_statement(self):
        from app.bank_statement_guard import accounted_line_ids
        from app.bank_statement_models import BankStatementBatch
        from app.db import now
        lines = self.moved()
        batch_id, repeats = self.batch(self.new, self.day(4), self.day(3), 0, [
            self.line('out', 15_000, self.day(4), 'ambiguous_duplicate', uncertain=True, daily=False),
            self.line('out', 10_000, self.day(3), 'ambiguous_duplicate', uncertain=True, daily=False)], number=move.N_NEW)
        with unit(True) as s:
            for repeat_id, n in zip(repeats, (3, 4)):
                repeat, prior = s.get(BankStatementLine, repeat_id), lines[n]
                for field in ('document_number', 'correspondent_mfo', 'correspondent_account', 'correspondent_name',
                              'correspondent_inn', 'purpose', 'fingerprint'):
                    setattr(repeat, field, getattr(prior, field))
            s.get(BankStatementBatch, batch_id).committed_at = now()
        client, headers = self.payer_client()
        for repeat_id, n in zip(repeats, (3, 4)):
            found = client.get(f'/api/bank-statements/lines/{repeat_id}/duplicate-candidates', headers=headers).json()['items']
            self.assertEqual([item['line_id'] for item in found], [lines[n].id], n)
            done = client.post(f'/api/bank-statements/lines/{repeat_id}/duplicate-resolve', headers=headers, json={
                'prior_line_id': lines[n].id, 'token': found[0]['token'], 'confirm': True,
                'reason': 'Синтетический повтор строки группы'})
            self.assertEqual(done.status_code, 200, done.text)
        with unit() as s:
            s.info['company_id'] = self.company
            both = [s.get(BankStatementLine, repeat_id) for repeat_id in repeats]
            self.assertEqual(accounted_line_ids(s, both, s.get(Account, self.new)), set(repeats))

    def test_a_transfer_keeps_its_day_and_amount_in_a_confirmed_link(self):
        """A confirmed transfer would move money on its other account too: its day is kept (the link is stored as a
        group, which needs no equal day) and its amount is never taken from the bank."""
        self.links_case(extra_rows=[{**self.move_bank_row(9, self.day(4), 'out', '100.00', 'PP-905', 'Synthetic owner',
                                                          move.OWNER_INN, 'Перевод собственных средств в кассу'),
                                     'correspondent_account': move.N_OTHER}])
        cash = self.account('Касса для перевода', 'cash', 'UZS', '0.00')
        transfer = self.entry(self.old, 'transfer', 10_000, self.day(2), to=cash, reference='MANUAL-CASH')
        line_id = self.statement_lines(self.batch_id)[9].id
        own = {'ledger_ids': [transfer], 'line_ids': [line_id]}
        same = self.checked(**self.everything(links=self.owner_links() + [dict(own, fix_amount=True)]))
        self.assertEqual(same['blockers'], [], 'the amounts already agree: the tick changes nothing')
        review = self.checked(**self.everything(links=self.owner_links() + [own]))
        self.assertEqual(review['blockers'], [], review['blockers'])
        done = self.commit(review['token'], **self.everything(links=self.owner_links() + [own]))
        self.assertEqual(done.status_code, 200, done.text)
        line = self.statement_lines(self.batch_id)[9]
        self.assertEqual((line.status, line.ledger_id), ('manual_transfer_match', transfer))
        self.assertEqual(group_binding(line)['ledger_ids'], [transfer], 'another day: stored as a group')
        self.assertEqual(self.ledger(transfer)[transfer][2], self.day(2), 'the transfer keeps its day')
        self.assertIn(line.id, self.accounted())
        self.assertEqual(self.balance_on(cash, self.day(1)), 10_000)
        from app.bank_statement_line_group import grouped_operations
        with unit() as s:
            self.assertIn(transfer, grouped_operations(s, self.new, 'out')[0])
            self.assertNotIn(transfer, grouped_operations(s, cash, 'in')[0], 'the other card of the transfer stays free')

    def test_a_kept_day_must_still_be_in_the_bank_month(self):
        from datetime import timedelta
        from app.bank_account_move import BankMoveIn, _confirmed
        from app.bank_statement_models import BankStatementBatch
        self.links_case()
        cash = self.account('Касса месяца', 'cash', 'UZS', '0.00')
        transfer = self.entry(self.old, 'transfer', 10_000, self.day(2), to=cash, reference='MANUAL-MONTH')
        later = self.day(2) + timedelta(days=40)
        batch_id, (line_id,) = self.batch(self.new, self.day(2), later, 0, [self.line('out', 10_000, later)],
                                          number=move.N_THIRD)
        with unit() as s:
            s.info['company_id'] = self.company
            row = s.get(Ledger, transfer)
            batch = s.get(BankStatementBatch, batch_id)
            data = BankMoveIn(**self.body(**self.everything(links=[{'ledger_ids': [transfer], 'line_ids': [line_id]}])))
            groups, problems = _confirmed(s, data, s.get(Account, self.old), s.get(Account, self.new), self.cutoff, [row],
                                          [row], [batch], {batch_id: [s.get(BankStatementLine, line_id)]})
        self.assertEqual(groups, [])
        self.assertIn('в разных месяцах', problems[0]['text'])
        # Nor is a transfer's amount ever taken from the bank: it would change its other account too.
        _, (near,) = self.batch(self.new, self.day(2), self.day(2), 0, [self.line('out', 10_005, self.day(2))],
                                number=move.N_THIRD)
        with unit() as s:
            s.info['company_id'] = self.company
            row = s.get(Ledger, transfer)
            line = s.get(BankStatementLine, near)
            batch = s.get(BankStatementBatch, line.batch_id)
            data = BankMoveIn(**self.body(**self.everything(links=[{'ledger_ids': [transfer], 'line_ids': [near],
                                                                    'fix_amount': True}])))
            groups, problems = _confirmed(s, data, s.get(Account, self.old), s.get(Account, self.new), self.cutoff, [row],
                                          [row], [batch], {batch.id: [line]})
        self.assertEqual(groups, [])
        self.assertIn('сумму перевода', problems[0]['text'])

    def test_a_one_to_one_link_of_a_withdrawal_leg_on_another_day_is_proved_as_a_group(self):
        from app.bank_statement_line_group import group_note
        line = SimpleNamespace(id=11, ledger_id=5, review_note=group_note([5], [11], 39_600))
        self.assertEqual(group_binding(line)['line_ids'], [11])


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(ConfirmedLinkTests(name) for name in ConfirmedLinkTests.__dict__ if name.startswith('test_'))


def tearDownModule():
    base.tearDownModule()


if __name__ == '__main__':
    unittest.main()
