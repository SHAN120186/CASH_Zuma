"""2.41.0: «Перенести операции на другой банк».

Выписки нового банка с даты переноса попали на старую (скрытую) карточку банка. Перенос переводит операции,
выписки и документы с этой даты на новую карточку, остаток старого банка уходит одной внутренней операцией, а
остаток нового банка на конец дня сверки сравнивается с введённым остатком банка. Все счета, номера банковских
счетов, суммы, контрагенты и ИНН вымышлены, даты относительные.
"""
import hashlib
import json
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import func, select

import tests.test_request_payment_account as payment_account
from app.bank_statement_identity import confirmed_bank_binding, move_key, number_owner
from app.bank_statement_models import BankStatementBatch, BankStatementLine
from app.db import Account, Audit, Ledger, PaymentRequest, Receipt, Setting, User, unit
from app.services import account_balance, today

N_OLD = '20208000900000000001'
N_NEW = '20208000900000000777'
N_OTHER = '20208000900000000555'
N_THIRD = '20208000900000000333'
OWNER_INN = '309999999'
REASON = 'Выписки нового банка загружены на старую карточку'


def cents(value):
    return int(round(float(value) * 100))


class BankAccountMoveTests(payment_account.PaymentAccountTests):
    # ---------------------------------------------------------------- подготовка
    def setUp(self):
        super().setUp()
        self.banks(new_opening='0.00')
        self.cutoff = today() - timedelta(days=5)
        self.check_day = today() - timedelta(days=1)
        self.counter = 0

    def day(self, offset):
        return today() - timedelta(days=offset)

    def entry(self, account_id, kind, amount, day, *, to=None, category=None, request_id=None, receipt_id=None,
              reference=None, reversal_of=None):
        self.counter += 1
        with unit(True) as s:
            row = Ledger(account_id=account_id, to_account_id=to, kind=kind, amount=amount, date=day,
                         category_id=None if kind == 'transfer' else (category or self.cat),
                         counterparty='Synthetic LLC', reference=reference or f'SYN-{self.counter}', note='Синтетическая операция',
                         request_id=request_id, receipt_id=receipt_id, reversal_of=reversal_of, creator_id=self.admin_id())
            s.add(row)
            s.flush()
            return row.id

    def batch(self, account_id, start, end, opening, lines=(), *, number=N_OLD, status='committed', ready=True, marker=False):
        """Синтетическая выписка: конечный остаток = начальный + поступления − списания."""
        self.counter += 1
        closing = opening + sum(l['amount'] if l['direction'] == 'in' else -l['amount'] for l in lines)
        with unit(True) as s:
            account = s.get(Account, account_id)
            batch = BankStatementBatch(company_id=account.company_id, account_id=account.id, created_by=self.admin_id(),
                                       filename=f'synthetic-{self.counter}.xlsx',
                                       sha256=hashlib.sha256(f'file{self.counter}'.encode()).hexdigest(),
                                       account_number=number, owner_name='Synthetic owner', owner_inn=OWNER_INN,
                                       currency=account.currency, period_from=start, period_to=end, opening=opening,
                                       closing=closing, debit_total=sum(l['amount'] for l in lines if l['direction'] == 'out'),
                                       credit_total=sum(l['amount'] for l in lines if l['direction'] == 'in'),
                                       balance_matches=True, declared_totals_match=True, source_ready=ready, status=status)
            s.add(batch)
            s.flush()
            ids = []
            from app.bank_statement_guard import CREATED_BANK_STATUSES
            for index, item in enumerate(lines, 1):
                fingerprint = hashlib.sha256(f'line{self.counter}-{index}'.encode()).hexdigest()
                line = BankStatementLine(company_id=batch.company_id, batch_id=batch.id, account_id=account.id, line=index,
                                         date=item['day'], direction=item['direction'], amount=item['amount'],
                                         document_number=f'D{self.counter}-{index}', correspondent_mfo='00000',
                                         correspondent_account='20208000000000000099', correspondent_name='Synthetic LLC',
                                         correspondent_inn='301234567', purpose='Синтетическое назначение',
                                         fingerprint=fingerprint, status=item.get('status', 'review'),
                                         include_in_daily=item.get('daily', True), uncertain=item.get('uncertain', False),
                                         ledger_id=item.get('ledger'), request_id=item.get('request'))
                s.add(line)
                s.flush()
                ids.append(line.id)
                if item.get('ledger') and line.status in CREATED_BANK_STATUSES:
                    # Операция, созданная выпиской, носит номер её строки (как при подтверждении выписки).
                    s.get(Ledger, item['ledger']).reference = 'BANK-' + fingerprint
            if marker:
                s.add(Setting(key=f'bsu:{batch.company_id}:{account.id}:{batch.id}', value='{}'))
            return batch.id, ids

    def line(self, direction, amount, day, status='review', **extra):
        return {'direction': direction, 'amount': amount, 'day': day, 'status': status, **extra}

    def body(self, **extra):
        return {'from_account_id': self.old, 'to_account_id': self.new, 'cutoff': str(self.cutoff),
                'check_date': str(self.check_day), 'bank_balance': '0.00', **extra}

    def preview(self, client=None, **extra):
        return self.post('/api/ledger/bank-move/preview', self.body(**extra), *(client or self.stage_user('finance')))

    def commit(self, token, client=None, reason=REASON, **extra):
        return self.post('/api/ledger/bank-move/commit', {**self.body(**extra), 'token': token, 'reason': reason,
                                                          'confirm': True}, *(client or self.stage_user('finance')))

    def checked(self, client=None, **extra):
        response = self.preview(client, **extra)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def run_move(self, client=None, **extra):
        review = self.checked(client, **extra)
        self.assertEqual(review['blockers'], [])
        self.assertTrue(review['can_commit'], review)
        response = self.commit(review['token'], client, **extra)
        self.assertEqual(response.status_code, 200, response.text)
        return review, response.json()

    def codes(self, review):
        return {item['code'] for item in review['blockers']}

    def scenario(self, old_pending_credit=0):
        """Старый банк: «октябрь» до даты переноса и «ноябрь» после неё — выписка нового банка на старой карточке."""
        self.income = self.income_category()
        self.cash = self.account('Касса синтетическая', 'cash', 'UZS', '1000.00')
        self.approved_rid = self.approved_request('600')
        self.paid_rid = self.approved_request('600', counterparty='Paid Supplier LLC', inn='301234568')
        self.hide(self.old)
        self.i1 = self.entry(self.old, 'in', 20_000_000, self.day(8), category=self.income)
        self.batch_a, self.lines_a = self.batch(self.old, self.day(10), self.day(6), 100_000_000,
            [self.line('in', 20_000_000, self.day(8), 'auto_income_posted', ledger=self.i1)]
            + ([self.line('in', old_pending_credit, self.day(7))] if old_pending_credit else []))
        with unit(True) as s:
            receipt = Receipt(account_id=self.old, category_id=self.income, counterparty='Buyer LLC', inn='301234569',
                              amount=30_000, due_date=self.day(4), creator_id=self.admin_id(), status='received')
            s.add(receipt)
            s.flush()
            self.receipt = receipt.id
        self.o1 = self.entry(self.old, 'out', 5_000_000, self.day(4))
        self.i2 = self.entry(self.old, 'in', 30_000, self.day(4), category=self.income, receipt_id=self.receipt)
        self.f1 = self.entry(self.old, 'out', 1_000, self.day(3))
        self.p1 = self.entry(self.old, 'out', 60_000, self.day(3), request_id=self.paid_rid)
        with unit(True) as s:
            s.get(PaymentRequest, self.paid_rid).status = 'paid'
        self.t1 = self.entry(self.cash, 'transfer', 10_000, self.day(2), to=self.old)
        self.batch_b, self.lines_b = self.batch(self.old, self.day(4), self.day(1), 120_000_000 + old_pending_credit, [
            self.line('out', 5_000_000, self.day(4), 'auto_outgoing_posted', ledger=self.o1),
            self.line('in', 30_000, self.day(4), 'auto_income_posted', ledger=self.i2),
            self.line('out', 1_000, self.day(3), 'auto_fee_posted', ledger=self.f1),
            self.line('out', 60_000, self.day(3), 'auto_paid', ledger=self.p1, request=self.paid_rid),
            self.line('in', 10_000, self.day(2), 'manual_transfer_match', ledger=self.t1),
            self.line('in', 5_000, self.day(2), 'review')], marker=True)
        # Банк на конец дня сверки: учтено 114 979 000, ещё не проведено поступление 5 000.
        self.bank = f'{(114_984_000 + old_pending_credit) / 100:.2f}'

    def ledger_rows(self, *ids):
        with unit() as s:
            return {row.id: (row.account_id, row.to_account_id, row.kind, row.amount, row.date, row.reference, row.category_id,
                             row.request_id, row.receipt_id) for row in s.scalars(select(Ledger).where(Ledger.id.in_(ids)))}

    def balance_on(self, account_id, day):
        with unit() as s:
            return account_balance(s, s.get(Account, account_id), day)

    def report(self):
        response = self.client.get('/api/report', params={'year': today().year, 'currency': 'UZS'}, headers=self.h)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def state(self):
        """Всё, что перенос мог бы изменить: для проверки, что предпросмотр ничего не сохраняет."""
        with unit() as s:
            return (sorted((r.id, r.account_id, r.to_account_id, r.amount, r.date) for r in s.scalars(select(Ledger))),
                    sorted((b.id, b.account_id) for b in s.scalars(select(BankStatementBatch))),
                    sorted((l.id, l.account_id) for l in s.scalars(select(BankStatementLine))),
                    sorted((r.id, r.account_id, r.version, r.status) for r in s.scalars(select(PaymentRequest))),
                    sorted((r.id, r.account_id, r.version) for r in s.scalars(select(Receipt))),
                    sorted((x.key, x.value) for x in s.scalars(select(Setting))),
                    s.scalar(select(func.count()).select_from(Audit)))

    def assert_journal_matches_the_ledger(self):
        """The one-query journal of the move gives exactly the figures _posting_summary reads from the ledger."""
        from app.bank_account_move import _Journal, _flows
        from app.bank_statement_api import _line_data, _posting_summary
        from app.bank_statement_incoming import opening_matches
        with unit() as s:
            s.info['company_id'] = self.company
            cards = [s.get(Account, self.old), s.get(Account, self.new)]
            journal = _Journal(cards, _flows(s, [card.id for card in cards]))
            for batch in s.scalars(select(BankStatementBatch).where(BankStatementBatch.account_id.in_([self.old, self.new]))):
                account = next(card for card in cards if card.id == batch.account_id)
                self.assertEqual(journal(batch, account), (opening_matches(s, batch, account),
                                                           account_balance(s, account, batch.period_to)))
                for day in (batch.period_from, batch.period_to, today()):
                    self.assertEqual(journal.balance(account, day), account_balance(s, account, day))
                lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch.id)))
                plain = _posting_summary(s, batch, lines, account, [_line_data(l) for l in lines], scope='result')
                fast = _posting_summary(s, batch, lines, account, [_line_data(l) for l in lines], scope='result',
                                        balances=journal)
                self.assertEqual(fast, plain)

    # ---------------------------------------------------------------- 1. перенос целиком
    def test_happy_path_moves_operations_statements_documents_and_balance(self):
        self.scenario()
        # Удалённая выписка после даты переноса — история старого банка: она тоже переходит и считается в предпросмотре.
        deleted_batch, _ = self.batch(self.old, self.day(3), self.day(2), 0, status='deleted')
        report_before = self.report()
        days = [self.day(n) for n in range(0, 11)]
        totals_before = {d: self.balance_on(self.old, d) + self.balance_on(self.new, d) + self.balance_on(self.cash, d)
                         for d in days}
        before_rows = self.ledger_rows(self.i1, self.o1, self.i2, self.f1, self.p1, self.t1)
        self.assert_journal_matches_the_ledger()
        state = self.state()
        review = self.checked(bank_balance=self.bank)
        self.assertEqual(self.state(), state, 'the preview saves nothing')
        self.assertEqual(review['blockers'], [], review['blockers'])
        self.assertTrue(review['can_commit'])
        self.assertEqual(review['carry'], {'date': str(self.cutoff), 'amount': '1200000.00', 'rule': 'keeps_october'})
        self.assertEqual(review['moves']['ledger']['count'], 5)
        self.assertEqual(review['moves']['statements'], 2, 'the preview counts every statement that moves')
        self.assertEqual([r['id'] for r in review['moves']['approved_requests']], [self.approved_rid])
        self.assertEqual([r['id'] for r in review['moves']['paid_requests']], [self.paid_rid])
        self.assertEqual(review['bank_check'], {'date': str(self.check_day), 'bank': '1149840.00', 'ledger': '1149790.00',
                                                'pending': {'count': 1, 'net': '50.00', 'old_card': {'count': 0, 'net': '0.00'}},
                                                'statement': '1149840.00',
                                                'statement_batch_ids': [self.batch_b], 'difference': '0.00',
                                                'matches': True, 'ledger_equals_bank': False})
        self.assertEqual(review['new_expenses'], 0)
        moved = next(item for item in review['statements'] if item['id'] == self.batch_b)
        self.assertTrue(moved['moved'] and moved['after']['opening_matches'] and moved['after']['closing_matches'])

        _, result = self.run_move(bank_balance=self.bank)
        self.assert_journal_matches_the_ledger()
        self.assertEqual(result['moved']['ledger'], 5)
        self.assertEqual(result['moved']['statements'], 2)
        self.assertEqual(result['next_step'], 'close_paid')
        after_rows = self.ledger_rows(self.i1, self.o1, self.i2, self.f1, self.p1, self.t1)
        self.assertEqual(after_rows[self.i1], before_rows[self.i1], 'October stays on the old card')
        for row_id in (self.o1, self.i2, self.f1, self.p1):
            self.assertEqual(after_rows[row_id][0], self.new)
            self.assertEqual(after_rows[row_id][2:], before_rows[row_id][2:], 'ids, amounts, dates, documents and links stay')
        self.assertEqual(after_rows[self.t1][:2], (self.cash, self.new), 'only the old side of a transfer changes')
        with unit() as s:
            batch = s.get(BankStatementBatch, self.batch_b)
            self.assertEqual(batch.account_id, self.new)
            self.assertEqual({l.account_id for l in s.scalars(select(BankStatementLine).where(
                BankStatementLine.batch_id == self.batch_b))}, {self.new})
            self.assertEqual(s.get(BankStatementBatch, self.batch_a).account_id, self.old)
            self.assertEqual(s.get(BankStatementBatch, deleted_batch).account_id, self.new)
            self.assertIsNone(s.get(Setting, f'bsu:{self.company}:{self.old}:{self.batch_b}'))
            self.assertIsNotNone(s.get(Setting, f'bsu:{self.company}:{self.new}:{self.batch_b}'), 'the pending credit keeps a marker')
            carry = s.get(Ledger, result['carry_ledger_id'])
            self.assertEqual((carry.account_id, carry.to_account_id, carry.kind, carry.amount, carry.date),
                             (self.old, self.new, 'transfer', 120_000_000, self.cutoff))
            self.assertEqual(s.get(PaymentRequest, self.paid_rid).account_id, self.new)
            self.assertEqual(s.get(PaymentRequest, self.approved_rid).account_id, self.new)
            self.assertEqual(s.get(PaymentRequest, self.approved_rid).status, 'approved')
            self.assertEqual(s.get(Receipt, self.receipt).account_id, self.new)
            record = json.loads(s.get(Setting, move_key(self.company, self.old)).value)
            self.assertEqual((record['source_id'], record['target_id'], record['cutoff'], record['account_numbers']),
                             (self.old, self.new, str(self.cutoff), [N_OLD]))
            actions = [a.action for a in s.scalars(select(Audit).where(Audit.id > state[-1]))]
        for action in ('Операции перенесены на другой банк', 'Перенос остатка на другой банк', 'Выписка перенесена на другой банк',
                       'Оплата перенесена на другой банк', 'Поступление перенесено на другой банк', 'Сменён банк оплаты'):
            self.assertIn(action, actions)
        self.assertNotIn('Оплата заявки', actions)
        # Старый банк — ноль с даты переноса, до неё без изменений; новый на день сверки — остаток банка минус непроведённое.
        self.assertEqual(self.balance_on(self.old, self.day(6)), 120_000_000)
        for offset in range(0, 6):
            self.assertEqual(self.balance_on(self.old, self.day(offset)), 0)
        self.assertEqual(self.balance_on(self.new, self.check_day) + 5_000, cents(self.bank))
        totals_after = {d: self.balance_on(self.old, d) + self.balance_on(self.new, d) + self.balance_on(self.cash, d)
                        for d in days}
        self.assertEqual(totals_after, totals_before, 'company totals per day are unchanged')
        self.assertEqual(self.report(), report_before, 'Cash Flow is unchanged: the carry is an internal transfer')
        # Повтор: переносить нечего.
        again = self.checked(bank_balance=self.bank)
        self.assertTrue(again['nothing'])
        self.assertFalse(again['can_commit'])
        self.assertEqual(again['repeat'], {'runs': 1})

    # ---------------------------------------------------------------- 2. права
    def test_rights_follow_the_owner_decision(self):
        self.scenario()
        operator = self.make_user('operator', 'operator1')
        employee = self.make_user('employee', 'employee1')
        cashier = self.make_user('cashier', 'cashier1')
        founder = self.make_user('founder', 'founder1')
        for client in (operator, employee, cashier, founder):
            self.addCleanup(client[0].close)
        for client in (operator, employee, cashier, founder, (self.client, self.h)):
            response = self.preview(client, bank_balance=self.bank)
            self.assertEqual(response.status_code, 403, response.text)
            self.assertEqual(self.commit('a' * 64, client, bank_balance=self.bank).status_code, 403)
        self.assertIn('финансовый директор, директор или расчётный бухгалтер',
                      self.preview((self.client, self.h), bank_balance=self.bank).json()['detail'])
        for client in (self.stage_user('director'), self.payer_client()):
            self.assertTrue(self.checked(client, bank_balance=self.bank)['can_commit'])
        # ВрИО финансового директора.
        self.stage_user('finance')
        deputy = self.make_user('employee', 'deputy')
        deputy[0].close()
        delegation = self.client.post('/api/delegations', headers=self.h, json={
            'user_id': self.user_id('deputy'), 'replaced_user_id': self.user_id('reviewer'), 'role': 'finance',
            'starts_on': self.date, 'ends_on': self.date, 'reason': 'Отпуск финансового директора'})
        self.assertEqual(delegation.status_code, 200, delegation.text)
        deputy = self.relogin('deputy')
        self.addCleanup(deputy[0].close)
        self.assertTrue(self.checked(deputy, bank_balance=self.bank)['can_commit'])
        # Раздел «Операции» только для просмотра: переносить нельзя.
        viewer = self.make_user('accountant', 'viewer1')
        viewer[0].close()
        access = self.client.put(f"/api/admin/users/{self.user_id('viewer1')}/sections", headers=self.h, json={
            'company_id': self.company, 'version': 0, 'sections': {'ledger': 'view'}, 'reason': 'Synthetic view-only ledger'})
        self.assertEqual(access.status_code, 200, access.text)
        viewer = self.relogin('viewer1')
        self.addCleanup(viewer[0].close)
        self.assertEqual(self.preview(viewer, bank_balance=self.bank).status_code, 403)
        self.assertEqual(viewer[0].get('/api/ledger/bank-move/records', headers=viewer[1]).status_code, 403)
        listed = self.payer_client()[0].get('/api/ledger/bank-move/records', headers=self.payer_client()[1])
        self.assertEqual((listed.status_code, listed.json()), (200, {'items': []}))
        # Расчётный бухгалтер проводит перенос сам.
        _, result = self.run_move(self.payer_client(), bank_balance=self.bank)
        self.assertEqual(result['to_account']['id'], self.new)
        listed = self.payer_client()[0].get('/api/ledger/bank-move/records', headers=self.payer_client()[1]).json()
        self.assertEqual([(i['from_account']['id'], i['to_account']['id'], i['cutoff']) for i in listed['items']],
                         [(self.old, self.new, str(self.cutoff))])

    # ---------------------------------------------------------------- 3. границы счетов и дат
    def test_account_and_date_gates_change_nothing(self):
        visible = self.preview(bank_balance='0')
        self.assertEqual(visible.status_code, 409, visible.text)
        self.assertIn('скройте карточку старого банка', visible.json()['detail'])
        self.hide(self.old)
        usd = self.account('Синтетический банк USD', 'bank', 'USD', '0.00')
        hidden_target = self.account('Ещё один старый банк', 'bank', 'UZS', '0.00')
        self.hide(hidden_target)
        archived = self.account('Архивный банк', 'bank', 'UZS', '0.00')
        self.set_archived(archived)
        state = self.state()
        for target, text in ((usd, 'Валюта нового счёта другая.'), (hidden_target, 'Карточка нового счёта скрыта'),
                             (archived, 'Новый счёт в архиве.'), (self.old, 'Выберите другой банковский счёт.')):
            response = self.preview(to_account_id=target, bank_balance='0')
            self.assertEqual(response.status_code, 409, response.text)
            self.assertIn(text, response.json()['detail'])
        for extra in ({'cutoff': str(today() + timedelta(days=1))}, {'cutoff': str(self.day(10))},
                      {'check_date': str(self.day(6))}, {'check_date': str(today() + timedelta(days=1))},
                      {'bank_balance': '12.345'}, {'bank_balance': 'много'}):
            response = self.preview(**{'bank_balance': '0', **extra})
            self.assertEqual(response.status_code, 422, (extra, response.text))
        self.assertEqual(self.state()[:-1], state[:-1])
        # Повторный перенос — только на тот же счёт с той же даты; цепочки не поддерживаются.
        self.run_move(bank_balance='1000000.00')
        other = self.account('Третий банк', 'bank', 'UZS', '0.00')
        response = self.preview(to_account_id=other, bank_balance='0')
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn('Повторный перенос — только на тот же счёт', response.json()['detail'])
        response = self.preview(cutoff=str(self.day(4)), bank_balance='0')
        self.assertEqual(response.status_code, 409, response.text)
        self.hide(self.new)
        chained = self.preview(from_account_id=self.new, to_account_id=other, bank_balance='0')
        self.assertEqual(chained.status_code, 409, chained.text)
        self.assertIn('Цепочки переносов не поддерживаются', chained.json()['detail'])

    # ---------------------------------------------------------------- 4. дата переноса остатка
    def test_statement_starting_on_the_cutoff_moves_the_balance_a_day_earlier(self):
        self.hide(self.old)
        self.batch_a, _ = self.batch(self.old, self.day(10), self.day(6), 100_000_000)
        o1 = self.entry(self.old, 'out', 1_000_000, self.cutoff)
        batch_b, _ = self.batch(self.old, self.cutoff, self.day(1), 100_000_000,
                                [self.line('out', 1_000_000, self.cutoff, 'auto_outgoing_posted', ledger=o1)])
        review = self.checked(bank_balance='990000.00')
        self.assertEqual(review['carry']['date'], str(self.day(6)))
        self.assertEqual(review['carry']['rule'], 'batch_starts_on_cutoff')
        self.assertEqual(self.codes(review), {'carry_conflict'})
        self.assertFalse(review['can_commit'])
        conflict = review['blockers'][0]
        self.assertEqual(conflict['items'], [self.batch_a])
        self.assertIn('перестанет сходиться', conflict['text'])
        # С согласием старая выписка (скрытая карточка) перестаёт сходиться, новая сходится с первого дня.
        review, result = self.run_move(bank_balance='990000.00', accept_old_statement_breaks=True)
        statements = {item['id']: item for item in review['statements']}
        self.assertTrue(statements[self.batch_a]['acknowledged'])
        self.assertTrue(statements[batch_b]['after']['opening_matches'])
        self.assertTrue(statements[batch_b]['after']['complete'])
        with unit() as s:
            self.assertIsNotNone(s.get(Setting, f'bsu:{self.company}:{self.old}:{self.batch_a}'))
            self.assertIsNone(s.get(Setting, f'bsu:{self.company}:{self.new}:{batch_b}'))
            self.assertEqual(s.get(Ledger, result['carry_ledger_id']).date, self.day(6))
        self.assertEqual(self.balance_on(self.new, self.check_day), 99_000_000)
        self.assert_journal_matches_the_ledger()

    # ---------------------------------------------------------------- 5. сверка с остатком банка
    def test_bank_figure_must_match_ledger_plus_pending_and_the_statement(self):
        self.scenario()
        wrong = self.checked(bank_balance='1149790.00')
        self.assertIn('bank_check', self.codes(wrong))
        self.assertIn('Разница -50.00 UZS', next(b['text'] for b in wrong['blockers'] if b['code'] == 'bank_check'))
        self.assertIsNone(wrong['token'])
        refused = self.commit('b' * 64, bank_balance='1149790.00')
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(refused.json()['detail'], 'Операции или счета изменились. Проверьте перенос заново.')
        # Неопределённая строка выписки не входит в непроведённое, но входит в остаток файла.
        with unit(True) as s:
            batch = s.get(BankStatementBatch, self.batch_b)
            s.add(BankStatementLine(company_id=batch.company_id, batch_id=batch.id, account_id=batch.account_id, line=99,
                                    date=self.day(2), direction='in', amount=7_000, document_number='U-1',
                                    correspondent_mfo='0', correspondent_account='0', correspondent_name='Synthetic LLC',
                                    correspondent_inn='301234567', purpose='Повтор', fingerprint='f' * 64,
                                    status='review', include_in_daily=True, uncertain=True))
            batch.closing += 7_000
            batch.credit_total += 7_000
        review = self.checked(bank_balance=self.bank)
        self.assertEqual(self.codes(review), {'statement_check'})
        self.assertEqual(review['bank_check']['statement'], '1149910.00')

    # ---------------------------------------------------------------- 6. блокеры
    def test_blockers_refuse_the_move_and_roll_back(self):
        self.scenario()
        state = self.state()
        cases = []
        # Выписка через дату переноса.
        straddle, _ = self.batch(self.old, self.day(6), self.day(4), 120_000_000)
        cases.append(('straddle', lambda s: s.delete(s.get(BankStatementBatch, straddle))))
        # Черновик, заходящий на дату переноса.
        draft, _ = self.batch(self.old, self.day(3), self.day(2), 0, status='preview')
        cases.append(('draft_after_cutoff', lambda s: s.delete(s.get(BankStatementBatch, draft))))
        for code, fix in cases:
            review = self.checked(bank_balance=self.bank)
            self.assertIn(code, self.codes(review))
            self.assertFalse(review['can_commit'])
            self.assertFalse(review['checked'], 'no dry run while the data cannot be moved honestly')
            with unit(True) as s:
                fix(s)
        # Активный перевод между старым и новым банком после даты переноса.
        transfer = self.entry(self.old, 'transfer', 1_000, self.day(2), to=self.new)
        self.assertIn('self_transfer', self.codes(self.checked(bank_balance=self.bank)))
        # Сторнированная пара остаётся на месте и не мешает.
        reverse = self.entry(self.new, 'transfer', 1_000, self.day(2), to=self.old, reversal_of=transfer)
        review = self.checked(bank_balance=self.bank)
        self.assertEqual(review['blockers'], [])
        self.assertEqual([item['id'] for item in review['kept_in_place']], [transfer, reverse])
        # Тот же документ уже есть на новом банке.
        with unit() as s:
            reference = s.get(Ledger, self.o1).reference
        duplicate = self.entry(self.new, 'out', 5_000_000, self.day(4), reference=reference)
        self.assertIn('reference_collision', self.codes(self.checked(bank_balance=self.bank)))
        with unit(True) as s:
            s.delete(s.get(Ledger, duplicate))
        # Связь строки старой выписки с переносимой операцией.
        with unit(True) as s:
            s.get(BankStatementLine, self.lines_b[0]).ledger_id = self.i1
        self.assertIn('cross_link', self.codes(self.checked(bank_balance=self.bank)))
        with unit(True) as s:
            s.get(BankStatementLine, self.lines_b[0]).ledger_id = self.o1
        # Непроведённое списание в выписке старого банка до даты переноса.
        late, _ = self.batch(self.old, self.day(7), self.day(7), 120_000_000, [self.line('out', 2_000, self.day(7))])
        review = self.checked(bank_balance=self.bank)
        self.assertIn('old_pending_debits', self.codes(review))
        self.assertTrue(review['checked'], 'the dry run still shows the whole picture')
        self.assertEqual(self.commit('c' * 64, bank_balance=self.bank).status_code, 409)
        with unit(True) as s:
            for line in s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == late)):
                s.delete(line)
            s.flush()
            s.delete(s.get(BankStatementBatch, late))
        # Учёт нового банка начат позже даты переноса остатка.
        with unit(True) as s:
            s.get(Account, self.new).opening_date = self.day(4)
        self.assertIn('target_opening_date', self.codes(self.checked(bank_balance=self.bank)))
        with unit(True) as s:
            s.get(Account, self.new).opening_date = self.day(10)
        # Тот же файл уже на новом банке.
        with unit() as s:
            sha = s.get(BankStatementBatch, self.batch_b).sha256
        same, _ = self.batch(self.new, self.day(9), self.day(9), 0, number=N_NEW)
        with unit(True) as s:
            s.get(BankStatementBatch, same).sha256 = sha
        self.assertIn('same_file', self.codes(self.checked(bank_balance=self.bank)))
        self.assertEqual(len(self.state()[0]), len(state[0]) + 2, 'only the two test transfers were added')
        with unit() as s:
            self.assertEqual(s.get(BankStatementBatch, self.batch_b).account_id, self.old)
            self.assertIsNone(s.get(Setting, move_key(self.company, self.old)))

    def test_approved_request_that_cannot_move_blocks_everything(self):
        self.scenario()
        # Списание по заявке уже учтено выпиской старого банка до даты переноса — его привязывают, а не переносят.
        early = self.entry(self.old, 'out', 60_000, self.day(7))
        self.batch(self.old, self.day(7), self.day(7), 120_000_000, [
            self.line('out', 60_000, self.day(7), 'auto_outgoing_posted', ledger=early)])
        with unit(True) as s:
            s.get(BankStatementLine, s.scalar(select(BankStatementLine.id).where(BankStatementLine.ledger_id == early))) \
                .correspondent_inn = payment_account.INN
            approved = s.get(PaymentRequest, self.approved_rid)
            approved.approved_at = approved.approved_at - timedelta(days=9)
        review = self.checked(bank_balance=self.bank)
        self.assertIn('request', self.codes(review))
        item = next(b for b in review['blockers'] if b['code'] == 'request')
        self.assertIn('уже учтено выпиской старого банка', item['text'])
        state = self.state()
        self.assertEqual(self.commit('d' * 64, bank_balance=self.bank).status_code, 409)
        self.assertEqual(self.state(), state)

    # ---------------------------------------------------------------- 7. подпись
    def test_changed_data_after_preview_needs_a_new_check(self):
        self.scenario()
        review = self.checked(bank_balance=self.bank)
        with unit(True) as s:
            s.get(Ledger, self.o1).note = 'Исправлено основание'
        refused = self.commit(review['token'], bank_balance=self.bank)
        self.assertEqual((refused.status_code, refused.json()['detail']),
                         (409, 'Операции или счета изменились. Проверьте перенос заново.'))
        review = self.checked(bank_balance=self.bank)
        with unit(True) as s:
            s.get(Account, self.new).opening = 1
        self.assertEqual(self.commit(review['token'], bank_balance=self.bank).status_code, 409)
        with unit(True) as s:
            s.get(Account, self.new).opening = 0
        review = self.checked(bank_balance=self.bank)
        self.assertEqual(self.commit(review['token'], bank_balance=self.bank, cutoff=str(self.day(4))).status_code, 409)
        self.assertEqual(self.commit(review['token'], bank_balance=self.bank).status_code, 200)

    # ---------------------------------------------------------------- 8. после переноса
    def test_old_card_takes_nothing_from_the_cutoff_and_a_straggler_moves_on_repeat(self):
        # Поступление октября есть в выписке старого банка, но ещё не проведено: банк уже держит эти деньги.
        self.scenario(old_pending_credit=2_000)
        review, _ = self.run_move(bank_balance=self.bank)
        self.assertEqual(review['bank_check']['pending'], {'count': 2, 'net': '70.00',
                                                           'old_card': {'count': 1, 'net': '20.00'}})
        self.assertIn('pending_credits', {item['code'] for item in review['warnings']})
        late = self.post('/api/ledger', {'account_id': self.old, 'category_id': self.income, 'amount': '10', 'kind': 'in',
                                         'date': str(self.day(2)), 'reference': 'LATE-1', 'note': 'Поступление после даты переноса'})
        self.assertEqual(late.status_code, 409, late.text)
        self.assertIn('ведутся на «Новый банк UZS»', late.json()['detail'])
        transfer = self.post('/api/ledger', {'account_id': self.cash, 'to_account_id': self.old, 'amount': '10',
                                             'kind': 'transfer', 'date': str(self.day(1)), 'reference': 'LATE-2',
                                             'note': 'Перевод на старый банк после переноса'})
        self.assertEqual(transfer.status_code, 409, transfer.text)
        # До даты переноса старый банк по-прежнему принимает операции; остаток затем переносится повторно.
        straggler = self.post('/api/ledger', {'account_id': self.old, 'category_id': self.income, 'amount': '20', 'kind': 'in',
                                              'date': str(self.day(7)), 'reference': 'OCT-LATE', 'note': 'Поступление октября'})
        self.assertEqual(straggler.status_code, 200, straggler.text)
        with unit(True) as s:
            line = s.get(BankStatementLine, self.lines_a[1])
            line.status, line.ledger_id = 'manual_distinct_income', straggler.json()['id']
            s.get(Ledger, straggler.json()['id']).reference = 'BANK-' + line.fingerprint
        self.assertEqual(self.balance_on(self.old, today()), 2_000)
        review = self.checked(bank_balance=self.bank)
        self.assertEqual(review['carry'], {'date': str(self.cutoff), 'amount': '20.00', 'rule': 'repeat'})
        self.assertEqual(review['moves']['ledger']['count'], 0)
        self.run_move(bank_balance=self.bank)
        self.assertEqual(self.balance_on(self.old, today()), 0)
        self.assertEqual(self.balance_on(self.new, self.check_day), 114_981_000)
        with unit() as s:
            record = json.loads(s.get(Setting, move_key(self.company, self.old)).value)
        self.assertEqual([run['carry_amount'] for run in record['runs']], ['1200000.00', '20.00'])

    def test_repeat_check_does_not_count_what_the_earlier_move_brought_to_the_new_bank(self):
        # 2.41.1: the operations and statements an earlier run moved are not the new bank's own rows.
        self.scenario()
        self.run_move(bank_balance=self.bank)

        def warning(review, code):
            return next((item for item in review['warnings'] if item['code'] == code), None)

        again = self.checked(bank_balance=self.bank)
        self.assertIsNone(warning(again, 'target_rows'), again['warnings'])
        self.assertIsNone(warning(again, 'target_batches'), again['warnings'])
        # A genuinely own operation and statement of the new bank are still named, and only they are counted.
        self.entry(self.new, 'out', 1_000, self.day(1))
        self.batch(self.new, self.day(1), self.day(1), 0, number=N_NEW)
        again = self.checked(bank_balance=self.bank)
        self.assertEqual(warning(again, 'target_rows')['params'], {'date': self.cutoff.strftime('%d.%m.%Y'), 'count': '1'})
        self.assertEqual(warning(again, 'target_batches')['params'], {'date': self.cutoff.strftime('%d.%m.%Y'), 'count': '1'})

    def test_moved_statement_is_deleted_on_the_new_card(self):
        self.scenario()
        self.run_move(bank_balance=self.bank)
        preview = self.client.get(f'/api/bank-statements/{self.batch_b}/delete-preview', headers=self.h)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()['account_name'], 'Новый банк UZS')
        deleted = self.client.post(f'/api/bank-statements/{self.batch_b}/delete', headers=self.h, json={
            'expected': preview.json()['delete_token'], 'reason': 'Синтетическая проверка удаления', 'confirm': True})
        self.assertEqual(deleted.status_code, 200, deleted.text)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, self.paid_rid).status, 'approved')
            self.assertEqual(s.get(Receipt, self.receipt).status, 'expected')

    def test_conversion_follows_its_money_and_can_still_be_cancelled(self):
        from app.treasury_models import FxConversion
        self.hide(self.old)
        usd = self.account('Синтетический банк USD', 'bank', 'USD', '0.00')
        system = self.system_category()
        sell = self.entry(self.old, 'out', 10_000_000, self.day(3), category=system)
        fee = self.entry(self.old, 'out', 100_000, self.day(3))
        buy = self.entry(usd, 'in', 80_000, self.day(3), category=system)
        with unit(True) as s:
            conversion = FxConversion(company_id=self.company, date=self.day(3), from_account_id=self.old, to_account_id=usd,
                                      uzs_amount=10_000_000, rate='12500', currency_amount=80_000, fee_amount=100_000,
                                      fee_category_id=self.cat, reference='FX-SYN-1', state='done', sell_ledger_id=sell,
                                      fee_ledger_id=fee, buy_ledger_id=buy, created_by=self.admin_id())
            s.add(conversion)
            s.flush()
            conversion_id = conversion.id
        review, _ = self.run_move(bank_balance='899000.00')
        self.assertEqual(review['moves']['conversions'], [{'kind': 'FxConversion', 'id': conversion_id}])
        with unit() as s:
            self.assertEqual((s.get(FxConversion, conversion_id).from_account_id, s.get(FxConversion, conversion_id).to_account_id),
                             (self.new, usd))
            self.assertEqual((s.get(Ledger, sell).account_id, s.get(Ledger, buy).account_id), (self.new, usd))
        cancelled = self.post(f'/api/ledger/{sell}/reverse', {'reason': 'Ошибочная синтетическая конвертация'},
                              *self.stage_user('finance'))
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(self.balance_on(self.new, today()), 100_000_000)
        self.assertEqual(self.balance_on(self.old, today()), 0)

    def test_double_counted_new_bank_and_negative_carry_are_refused(self):
        # У нового банка уже есть свой остаток: перенесённая выписка и остаток банка его не содержат.
        with unit(True) as s:
            s.get(Account, self.new).opening = 50_000_000
            s.get(Account, self.new).opening_date = self.day(20)
        self.scenario()
        state = self.state()
        review = self.checked(bank_balance=self.bank)
        self.assertEqual(self.codes(review), {'reconciliation', 'bank_check'})
        self.assertIn(f'выписка № {self.batch_b} ', next(b['text'] for b in review['blockers'] if b['code'] == 'reconciliation'))
        self.assertEqual(review['bank_check']['difference'], '-500000.00')
        self.assertIsNone(review['token'])
        self.assertEqual(self.state(), state)
        # Отрицательный остаток старого банка не переносится.
        self.entry(self.old, 'out', 130_000_000, self.day(7))
        review = self.checked(bank_balance=self.bank)
        self.assertIn('negative_carry', self.codes(review))
        self.assertFalse(review['checked'])
        self.assertEqual(self.commit('e' * 64, bank_balance=self.bank).status_code, 409)

    def request_on_the_new_bank(self):
        """An approved request already moved to the new bank (2.40 «Сменить банк оплаты»), approved long ago."""
        rid = self.approved_request('600', account=self.new)
        with unit(True) as s:
            s.get(PaymentRequest, rid).approved_at = datetime.combine(self.day(20), datetime.min.time())
        self.hide(self.old)
        return rid

    def closing_paid(self, client):
        response = client[0].post('/api/bank-statements/request-links/company/preview', headers=client[1], json={})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_old_card_debit_of_a_request_on_another_bank_names_the_request(self):
        """Neither the move nor «Закрыть оплаченные» closes it: the request goes back to the old bank."""
        from app import requests_api
        rid = self.request_on_the_new_bank()
        number = self.row(rid)['number']
        october, (line_id,) = self.batch(self.old, self.day(10), self.day(6), 100_000_000,
                                         [self.line('out', 60_000, self.day(7))])
        with unit(True) as s:
            s.get(BankStatementLine, line_id).purpose = f'Оплата по заявке {number}'
        self.batch(self.old, self.day(4), self.day(1), 99_940_000)

        def blocker():
            review = self.checked(bank_balance='999400.00')
            item, = [item for item in review['blockers'] if item['code'].startswith('old_pending')]
            self.assertFalse(review['can_commit'])
            return item

        item = blocker()
        self.assertEqual((item['code'], item['params']['number'], item['params']['batch']),
                         ('old_pending_request', number, str(october)))
        self.assertIn(f'по заявке {number}', item['text'])
        self.assertIn('возвращает заявку на старый банк', item['text'])
        self.assertNotIn('Закрыть оплаченные', item['text'])
        # Without the number: the same amount and payee INN after the approval.
        with unit(True) as s:
            s.get(BankStatementLine, line_id).purpose = 'Оплата поставки по договору 7/2026'
        item = blocker()
        self.assertEqual((item['code'], item['params']['number']), ('old_pending_request', number))
        # A request the mover does not see is not named.
        real = requests_api.can_view_request
        with patch.object(requests_api, 'can_view_request', lambda s, user, r: r.id != rid and real(s, user, r)):
            item = blocker()
        self.assertEqual(item['code'], 'old_pending_other_bank')
        self.assertNotIn('number', item['params'])
        self.assertNotIn(number, item['text'])
        # A number of another request, or a debit before the approval, keeps the general text.
        with unit(True) as s:
            s.get(BankStatementLine, line_id).purpose = f'Оплата по заявке CF-{rid + 1000:05d}'
        self.assertEqual(blocker()['code'], 'old_pending_debits')
        with unit(True) as s:
            s.get(BankStatementLine, line_id).purpose = 'Оплата поставки по договору 7/2026'
            s.get(PaymentRequest, rid).approved_at = datetime.combine(self.day(6), datetime.min.time())
        self.assertEqual(blocker()['code'], 'old_pending_debits')

    def test_request_whose_old_card_debit_predates_the_cutoff_is_not_sent_to_the_move(self):
        accountant = self.make_user('accountant', 'payer_acc')
        rid = self.request_on_the_new_bank()
        debit = self.entry(self.old, 'out', 60_000, self.day(7))
        _, (line_id,) = self.batch(self.old, self.day(10), self.day(6), 100_000_000,
                                   [self.line('out', 60_000, self.day(7), 'auto_outgoing_posted', ledger=debit)])
        self.batch(self.old, self.day(4), self.day(1), 99_940_000)
        stuck, = self.closing_paid(accountant)['stuck']
        self.assertEqual((stuck['request_id'], stuck['line_id'], stuck['action'], stuck['hint']),
                         (rid, line_id, 'move_operations', ''), 'no move yet: the cutoff is not known')
        self.run_move(bank_balance='999400.00')
        stuck, = self.closing_paid(accountant)['stuck']
        self.assertEqual((stuck['request_id'], stuck['line_id'], stuck['action']), (rid, line_id, 'before_cutoff'))
        self.assertEqual(stuck['hint'], 'Списание учтено выпиской старого банка до даты переноса — перенос операций '
                                        'его не закроет. Финансовый директор возвращает заявку на старый банк и '
                                        'сопоставляет её там.')
        self.assertTrue(self.checked(bank_balance='999400.00')['nothing'], 'a repeat move has nothing to transfer')

    def test_old_statement_pinned_to_a_moved_payment_blocks(self):
        self.scenario()
        # Строка октябрьской выписки старого банка связана с ноябрьской операцией: связь порвалась бы.
        with unit(True) as s:
            line = s.get(BankStatementLine, self.lines_a[0])
            line.status, line.ledger_id = 'manual_match', self.o1
        review = self.checked(bank_balance=self.bank)
        self.assertIn('cross_link', self.codes(review))
        self.assertIn(f'операцией № {self.o1}', next(b['text'] for b in review['blockers'] if b['code'] == 'cross_link'))

    def test_marker_or_request_change_after_the_check_needs_a_new_check(self):
        self.scenario()
        review = self.checked(bank_balance=self.bank)
        with unit(True) as s:
            s.add(Setting(key=f'bsu:{self.company}:{self.old}:{self.batch_a}', value='{}'))
        self.assertEqual(self.commit(review['token'], bank_balance=self.bank).json()['detail'],
                         'Операции или счета изменились. Проверьте перенос заново.')
        with unit(True) as s:
            s.delete(s.get(Setting, f'bsu:{self.company}:{self.old}:{self.batch_a}'))
        review = self.checked(bank_balance=self.bank)
        with unit(True) as s:
            s.get(PaymentRequest, self.approved_rid).decision_note = 'Синтетическое уточнение'
        self.assertEqual(self.commit(review['token'], bank_balance=self.bank).status_code, 409)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, self.approved_rid).account_id, self.old)

    def test_cash_withdrawal_follows_its_statement_and_stays_linked(self):
        from app.bank_statement_guard import accounted_line_ids
        from app.db import CashFunding, Category
        self.hide(self.old)
        self.batch(self.old, self.day(10), self.day(6), 100_000_000)
        day = self.day(3)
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
                                          purpose='Синтетическая выдача наличных', status='approved', priority='normal')
            s.add(cash_request)
            s.flush()
            funding = CashFunding(company_id=self.company, request_id=cash_request.id, bank_account_id=self.old,
                                  cash_account_id=cash.id, transit_account_id=transit.id, gross_amount=10_000_000,
                                  fee_percent='1', fee_amount=100_000, net_amount=9_900_000, fee_category_id=fee_category.id,
                                  state='in_transit', withdraw_date=day, withdraw_reference='WITHDRAW-SYN-1',
                                  created_by=self.admin_id())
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
        batch_id, (line_id,) = self.batch(self.old, self.day(4), self.day(1), 100_000_000,
                                          [self.line('out', 10_000_000, day, 'cash_funding_matched', ledger=legs[0])])
        with unit(True) as s:
            line = s.get(BankStatementLine, line_id)
            line.document_number, line.classification = 'WITHDRAW-SYN-1', 'internal_transfer'
            line.review_note = json.dumps({'cash_funding_binding': 1, 'funding_id': funding_id, 'component': 'gross',
                                           'ledger_ids': list(legs), 'gross_amount': '100000.00', 'fee_amount': '1000.00',
                                           'net_amount': '99000.00'})
        review, _ = self.run_move(bank_balance='900000.00')
        self.assertEqual(review['moves']['cash_fundings'], [funding_id])
        self.assertTrue(next(item for item in review['statements'] if item['id'] == batch_id)['after']['complete'])
        with unit() as s:
            s.info['company_id'] = self.company
            self.assertEqual(s.get(CashFunding, funding_id).bank_account_id, self.new)
            self.assertEqual({s.get(Ledger, leg).account_id for leg in legs}, {self.new})
            lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch_id)))
            self.assertEqual(accounted_line_ids(s, lines, s.get(Account, self.new)), {line_id},
                             'the withdrawal stays one linked bank fact on the new card, without a second debit')
            self.assertIsNone(s.get(Setting, f'bsu:{self.company}:{self.new}:{batch_id}'))

    def legacy(self, state, block_day=None, *, sold=0, fee=0):
        """Прежняя конвертация 2.37 со старого банка: план без денег или перевод на блочный счёт."""
        from app.treasury_models import CurrencyConversion
        with unit(True) as s:
            s.info['company_id'] = self.company
            if not getattr(self, 'usd', None):
                old = s.get(Account, self.old)
                self.usd = Account(company_id=self.company, name='Синтетический банк USD', kind='bank', currency='USD',
                                   opening=0, opening_date=old.opening_date, created_by=self.admin_id())
                self.block = Account(company_id=self.company, name='Синтетический блочный счёт', kind='block', currency='UZS',
                                     opening=0, opening_date=old.opening_date, created_by=self.admin_id())
                s.add_all([self.usd, self.block])
                s.flush()
                self.usd, self.block = self.usd.id, self.block.id
            request = PaymentRequest(creator_id=self.admin_id(), last_editor_id=self.admin_id(), category_id=self.cat,
                                     account_id=self.usd, counterparty='Supplier GmbH', amount=80_000, due_date=self.day(1),
                                     purpose='Синтетический валютный платёж', status='paid', priority='normal')
            s.add(request)
            s.flush()
            conversion = CurrencyConversion(company_id=self.company, request_id=request.id, source_account_id=self.old,
                                            target_account_id=self.usd, block_account_id=self.block, planned_amount=80_000,
                                            planned_rate='12500.00', planned_uzs=10_000_000, fee_percent='0.00', planned_fee=0,
                                            block_amount=10_000_000, fee_category_id=self.cat, state=state,
                                            sold_uzs=sold or None, actual_fee=fee or None, created_by=self.admin_id())
            if block_day is not None:
                self.counter += 1
                entry = Ledger(account_id=self.old, to_account_id=self.block, kind='transfer', amount=10_000_000,
                               date=block_day, reference=f'PP-B-{self.counter}', counterparty='Перевод на блочный счёт',
                               creator_id=self.admin_id())
                s.add(entry)
                s.flush()
                conversion.block_date, conversion.block_ledger_id = block_day, entry.id
            s.add(conversion)
            s.flush()
            return conversion.id

    def test_legacy_conversion_blocks_only_while_its_return_would_land_on_the_old_bank(self):
        from app.treasury_models import CurrencyConversion
        self.hide(self.old)
        # План 2.37 без денег: этапов блочного счёта больше нет, отменить его нечем — перенос он не держит.
        self.legacy('planned')
        # Валюта куплена полностью до даты переноса: на блочном счёте ничего не осталось.
        self.legacy('credited', self.day(8), sold=9_990_000, fee=10_000)
        review = self.checked(bank_balance='900000.00')
        self.assertEqual(review['blockers'], [], review['blockers'])
        # Остаток на блочном счёте с переводом до даты переноса: его возврат пришёл бы на старый банк.
        left = self.legacy('credited', self.day(7), sold=9_000_000, fee=10_000)
        review = self.checked(bank_balance='800000.00')
        self.assertEqual(self.codes(review), {'legacy_unfinished'})
        self.assertFalse(review['can_commit'])
        with unit(True) as s:
            s.delete(s.get(CurrencyConversion, left))
        # Перевод на блочный счёт с даты переноса уходит на новый банк вместе с конвертацией.
        moving = self.legacy('blocked', self.day(3))
        review, _ = self.run_move(bank_balance='700000.00')
        self.assertEqual(review['moves']['conversions'], [{'kind': 'CurrencyConversion', 'id': moving}])
        with unit() as s:
            conversion = s.get(CurrencyConversion, moving)
            self.assertEqual(conversion.source_account_id, self.new)
            self.assertEqual(s.get(Ledger, conversion.block_ledger_id).account_id, self.new)
        self.assertEqual(self.balance_on(self.old, today()), 0)
        self.assertEqual(self.balance_on(self.new, today()), 70_000_000)

    # ---------------------------------------------------------------- 9. номер банковского счёта после переноса
    def upload_statement(self, source, account_id=None):
        params = {'account_id': account_id, 'currency': 'UZS'} if account_id else {}
        client, headers = self.payer_client()
        with patch('app.bank_statement_api.parse_bank_statement', return_value=source):
            self.counter += 1
            return client.post('/api/bank-statements/preview', params=params, content=f'upload-{self.counter}'.encode(),
                               headers={**headers, 'X-Filename': 'synthetic.xls'})

    def source(self, number, start, end):
        return {'account_number': number, 'owner_name': 'Synthetic owner', 'owner_inn': OWNER_INN,
                'period_from': str(start), 'period_to': str(end), 'opening_balance': '0.00', 'closing_balance': '0.00',
                'debit_total': '0.00', 'credit_total': '0.00', 'balance_matches': True, 'declared_totals_match': True,
                'ready': True, 'rows': []}

    def binding(self, account_id, number, start, end):
        with unit() as s:
            s.info['company_id'] = self.company
            try:
                confirmed_bank_binding(s, s.get(Account, account_id), number, OWNER_INN, period=(start, end))
                return 'ok'
            except HTTPException as exc:
                return exc.detail

    def test_same_number_on_both_cards_is_routed_by_period(self):
        self.hide(self.old)
        self.batch(self.old, self.day(10), self.day(6), 100_000_000)
        self.batch(self.old, self.day(4), self.day(3), 100_000_000)
        self.run_move(bank_balance='1000000.00')
        self.assertEqual(self.binding(self.new, N_OLD, self.day(2), self.day(1)), 'ok')
        self.assertEqual(self.binding(self.old, N_OLD, self.day(9), self.day(8)), 'ok')
        self.assertIn('ведутся на «Новый банк UZS»', self.binding(self.old, N_OLD, self.day(2), self.day(1)))
        self.assertIn('относится к старому банку', self.binding(self.new, N_OLD, self.day(9), self.day(8)))
        self.assertIn('пересекает дату переноса', self.binding(self.new, N_OLD, self.day(6), self.day(4)))
        with unit() as s:
            self.assertEqual(number_owner(s, self.company, N_OLD, self.day(2), self.day(1)), self.new)
            self.assertEqual(number_owner(s, self.company, N_OLD, self.day(9), self.day(8)), self.old)
            self.assertIsNone(number_owner(s, self.company, N_OTHER, self.day(2), self.day(1)))
        # Файл без выбранного счёта сам попадает на нужную карточку.
        later = self.upload_statement(self.source(N_OLD, self.day(1), self.day(1)))
        self.assertEqual((later.status_code, later.json()['account']['id']), (200, self.new), later.text)
        earlier = self.upload_statement(self.source(N_OLD, self.day(7), self.day(7)))
        self.assertEqual((earlier.status_code, earlier.json()['account']['id']), (200, self.old), earlier.text)
        straddle = self.upload_statement(self.source(N_OLD, self.day(6), self.day(4)))
        self.assertEqual(straddle.status_code, 409, straddle.text)
        refused = self.upload_statement(self.source(N_OLD, self.day(2), self.day(2)), self.old)
        self.assertEqual(refused.status_code, 409, refused.text)
        # Новый банк может получить и свой собственный номер, но не третий.
        self.assertEqual(self.binding(self.new, N_NEW, self.day(9), self.day(9)), 'ok')
        # Правило «один номер — одна карточка» для остальных счетов прежнее.
        third = self.account('Третий банк', 'bank', 'UZS', '0.00')
        self.assertEqual(self.binding(third, N_OLD, self.day(2), self.day(1)),
                         'Банковский счёт уже связан с другим счётом сайта. Проверьте соответствие.')

    def test_different_numbers_keep_the_new_bank_number_and_add_the_old_one(self):
        self.hide(self.old)
        self.batch(self.old, self.day(10), self.day(6), 100_000_000)
        self.batch(self.old, self.day(4), self.day(3), 100_000_000)
        self.batch(self.new, self.day(9), self.day(9), 0, number=N_NEW)
        review, _ = self.run_move(bank_balance='1000000.00')
        self.assertEqual(review['binding']['numbers'], [N_OLD])
        self.assertEqual(review['binding']['moved_numbers'], [N_OLD])
        self.assertEqual(self.binding(self.new, N_NEW, self.day(2), self.day(2)), 'ok')
        self.assertEqual(self.binding(self.new, N_OLD, self.day(2), self.day(2)), 'ok')
        self.assertEqual(self.binding(self.new, N_OTHER, self.day(2), self.day(2)),
                         'Банковский счёт уже связан с другим счётом сайта. Проверьте соответствие.')
        self.assertEqual(self.binding(self.old, N_NEW, self.day(8), self.day(8)),
                         'Банковский счёт уже связан с другим счётом сайта. Проверьте соответствие.')
        own = self.upload_statement(self.source(N_NEW, self.day(1), self.day(1)))
        self.assertEqual((own.status_code, own.json()['account']['id']), (200, self.new), own.text)
        moved = self.upload_statement(self.source(N_OLD, self.day(1), self.day(1)))
        self.assertEqual((moved.status_code, moved.json()['account']['id']), (200, self.new), moved.text)
        earlier = self.upload_statement(self.source(N_OLD, self.day(8), self.day(8)))
        self.assertEqual((earlier.status_code, earlier.json()['account']['id']), (200, self.old), earlier.text)

    def test_without_a_move_record_one_number_stays_on_one_card(self):
        self.batch(self.old, self.day(10), self.day(6), 100_000_000)
        self.assertEqual(self.binding(self.new, N_OLD, self.day(2), self.day(2)),
                         'Банковский счёт уже связан с другим счётом сайта. Проверьте соответствие.')
        self.assertEqual(self.binding(self.old, N_OTHER, self.day(2), self.day(2)),
                         'Банковский счёт уже связан с другим счётом сайта. Проверьте соответствие.')
        self.assertEqual(self.binding(self.old, N_OLD, self.day(2), self.day(2)), 'ok')
        self.assertEqual(self.upload_statement(self.source(N_OLD, self.day(1), self.day(1))).json()['account']['id'], self.old)


    # ---------------------------------------------------------------- 10. Telegram: покрытие выписками
    def test_bot_coverage_skips_the_old_card_from_the_cutoff(self):
        import os
        from app.db import TelegramGroup
        self.scenario()
        chat = -1007777777777
        with unit(True) as s:
            s.add(TelegramGroup(chat_id=chat, title='Synthetic group', companies='UZGERMED', added_by=self.admin_id()))
        path = '/api/bot/v1/group-statement-reconciliation'
        auth = ('synthetic-bot', 'synthetic-secret-' + 'x' * 24)
        with patch.dict(os.environ, {'BOT_CLIENT_ID': auth[0], 'BOT_CLIENT_SECRET': auth[1]}):
            def missing(offset):
                response = self.client.get(path, params={'chat_id': chat, 'report_date': str(self.day(offset))}, auth=auth)
                self.assertEqual(response.status_code, 200, response.text)
                return [row['account_name'] for row in response.json()['missing_accounts']]
            self.assertEqual(missing(2), ['Новый банк UZS'])
            self.run_move(bank_balance=self.bank)
            self.assertEqual(missing(2), [], 'the moved statement covers the new card; the old card is not missing')
            self.assertEqual(missing(7), ['Новый банк UZS'], 'before the cutoff the old card still reports')

    # ---------------------------------------------------------------- 11. собственные переводы на перенесённый номер
    def own_statement(self, account_id, start, end, lines):
        """Выписка третьего банка компании: строки (день, сумма, номер получателя, статус, операция) — переводы себе."""
        self.counter += 1
        with unit(True) as s:
            account = s.get(Account, account_id)
            debit = sum(item[1] for item in lines)
            batch = BankStatementBatch(company_id=account.company_id, account_id=account.id, created_by=self.admin_id(),
                                       filename=f'third-{self.counter}.xlsx',
                                       sha256=hashlib.sha256(f'third{self.counter}'.encode()).hexdigest(),
                                       account_number=N_THIRD, owner_name='Synthetic owner', owner_inn=OWNER_INN,
                                       currency='UZS', period_from=start, period_to=end, opening=debit, closing=0,
                                       debit_total=debit, credit_total=0, balance_matches=True, declared_totals_match=True,
                                       source_ready=True, status='committed')
            s.add(batch)
            s.flush()
            ids = []
            for index, (day, amount, number, status, ledger) in enumerate(lines, 1):
                fingerprint = hashlib.sha256(f'third{self.counter}-{index}'.encode()).hexdigest()
                line = BankStatementLine(company_id=batch.company_id, batch_id=batch.id, account_id=account.id, line=index,
                                         date=day, direction='out', amount=amount, document_number=f'T{self.counter}-{index}',
                                         correspondent_mfo='00000', correspondent_account=number,
                                         correspondent_name='Synthetic owner', correspondent_inn=OWNER_INN,
                                         purpose='Перевод собственных средств', fingerprint=fingerprint, status=status,
                                         include_in_daily=True, ledger_id=ledger)
                s.add(line)
                s.flush()
                if ledger:
                    s.get(Ledger, ledger).reference = 'BANK-' + fingerprint
                ids.append(line.id)
            return batch.id, ids

    def destinations(self, line_id):
        """Счета, которые «Оформить исторический перевод» предлагает для строки, и ответ проверки по каждому банку пары."""
        from app.bank_statement_historical_transfers import _destination
        response = self.client.get(f'/api/bank-statements/lines/{line_id}/historical-transfer/options', headers=self.h)
        self.assertEqual(response.status_code, 200, response.text)
        offered = [(row['id'], row['correspondence_confirmed']) for row in response.json()['accounts']]
        checks = {}
        with unit() as s:
            s.info['company_id'] = self.company
            line = s.get(BankStatementLine, line_id)
            batch = s.get(BankStatementBatch, line.batch_id)
            for card in (self.old, self.new):
                try:
                    checks[card] = _destination(s, line, batch, s.get(Account, line.account_id), card)[1]
                except HTTPException as exc:
                    checks[card] = exc.detail
        return offered, checks

    def annotations(self, *line_ids):
        from app.bank_statement_expenses import expense_annotations
        result = {}
        with unit() as s:
            s.info['company_id'] = self.company
            for line_id in line_ids:
                line = s.get(BankStatementLine, line_id)
                batch = s.get(BankStatementBatch, line.batch_id)
                lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch.id)))
                row = expense_annotations(s, batch, lines, None)[line_id]
                result[line_id] = (row['expense_kind'], row['expense_reason'], row['expense_evidence'])
        return result

    def same_number_handover(self):
        """Номер N_OLD у обоих банков пары: октябрь — старый банк, ноябрь — новый. Третий банк уже переводил на N_OLD
        и в октябре, и в ноябре (подтверждённые пары), а две строки на N_OLD ещё на проверке — до и после даты переноса."""
        self.hide(self.old)
        self.third = self.account('Третий банк', 'bank', 'UZS', '10000000.00')
        oct_entry = self.entry(self.third, 'transfer', 1_000_000, self.day(8), to=self.old)
        nov_entry = self.entry(self.third, 'transfer', 1_000_000, self.day(3), to=self.old)
        self.batch(self.old, self.day(10), self.day(6), 100_000_000,
                   [self.line('in', 1_000_000, self.day(8), 'manual_transfer_match', ledger=oct_entry)])
        self.batch(self.old, self.day(4), self.day(3), 101_000_000,
                   [self.line('in', 1_000_000, self.day(3), 'manual_transfer_match', ledger=nov_entry)])
        _, (self.oct_pair,) = self.own_statement(self.third, self.day(9), self.day(7),
                                                 [(self.day(8), 1_000_000, N_OLD, 'manual_transfer_match', oct_entry)])
        self.own_statement(self.third, self.day(4), self.day(3),
                           [(self.day(3), 1_000_000, N_OLD, 'historical_transfer_posted', nov_entry)])
        _, (self.oct_line, self.nov_line) = self.own_statement(self.third, self.day(7), self.day(2), [
            (self.day(7), 500_000, N_OLD, 'review', None), (self.day(2), 400_000, N_OLD, 'review', None)])

    def move_now(self):
        review = self.checked(bank_balance='0.00')
        return self.run_move(bank_balance=review['bank_check']['ledger'])

    def test_own_transfer_to_a_handed_over_number_resolves_to_the_card_of_its_date(self):
        self.same_number_handover()
        wrong = 'Счёт получателя не соответствует подтверждённым банковским реквизитам строки.'
        # Без записи о переносе правило прежнее: номер N_OLD — только старый банк, по обе стороны будущей даты.
        for line_id in (self.oct_line, self.nov_line):
            self.assertEqual(self.destinations(line_id), ([(self.old, True)], {self.old: True, self.new: wrong}))
        self.move_now()
        # После переноса подтверждённая пара по другую сторону даты не отменяет получателя: он определяется датой строки.
        self.assertEqual(self.destinations(self.oct_line), ([(self.old, True)], {self.old: True, self.new: wrong}))
        self.assertEqual(self.destinations(self.nov_line), ([(self.new, True)], {self.old: wrong, self.new: True}))

    def test_moved_number_evidence_keeps_the_new_bank_own_number(self):
        self.hide(self.old)
        third = self.account('Третий банк', 'bank', 'UZS', '10000000.00')
        self.batch(self.new, self.day(9), self.day(9), 0, number=N_NEW)
        nov_entry = self.entry(third, 'transfer', 1_000_000, self.day(4), to=self.old)
        self.batch(self.old, self.day(10), self.day(6), 100_000_000)
        self.batch(self.old, self.day(4), self.day(3), 100_000_000,
                   [self.line('in', 1_000_000, self.day(4), 'manual_transfer_match', ledger=nov_entry)])
        self.own_statement(third, self.day(4), self.day(4), [(self.day(4), 1_000_000, N_OLD, 'historical_transfer_posted', nov_entry)])
        _, (to_new_before, to_new_after, to_old_before, to_old_after) = self.own_statement(third, self.day(7), self.day(2), [
            (self.day(7), 100_000, N_NEW, 'review', None), (self.day(2), 200_000, N_NEW, 'review', None),
            (self.day(7), 300_000, N_OLD, 'review', None), (self.day(2), 400_000, N_OLD, 'review', None)])
        for line_id in (to_new_before, to_new_after):
            self.assertEqual(self.destinations(line_id)[0], [(self.new, True)])
        self.move_now()
        # Ноябрьская пара «третий банк → N_OLD» теперь на новом банке, но его собственный номер N_NEW остаётся за ним.
        wrong = 'Счёт получателя не соответствует подтверждённым банковским реквизитам строки.'
        self.assertEqual(self.destinations(to_new_before)[0], [(self.new, True)])
        self.assertEqual(self.destinations(to_new_after)[0], [(self.new, True)])
        self.assertEqual(self.destinations(to_old_before), ([(self.old, True)], {self.old: True, self.new: wrong}))
        self.assertEqual(self.destinations(to_old_after), ([(self.new, True)], {self.old: wrong, self.new: True}))

    def test_own_transfers_to_a_handed_over_number_stay_internal_transfers(self):
        self.same_number_handover()
        lines = (self.oct_line, self.nov_line, self.oct_pair)
        own = ('internal_transfer', None, 'confirmed_own_account')
        self.assertEqual(self.annotations(*lines), {line_id: own for line_id in lines})
        self.move_now()
        self.assertEqual(self.annotations(*lines), {line_id: own for line_id in lines},
                         'the pair of cards is one own account on the line date, not «own_account_not_unique»')

    def late_october_income(self):
        """Поступление октября проведено на старый банк после переноса (до даты переноса — разрешено)."""
        late = self.post('/api/ledger', {'account_id': self.old, 'category_id': self.income_category(), 'amount': '2000000',
                                         'kind': 'in', 'date': str(self.day(7)), 'reference': 'OCT-LATE',
                                         'note': 'Поступление октября'})
        self.assertEqual(late.status_code, 200, late.text)
        self.assertEqual(self.balance_on(self.old, today()), 200_000_000)

    def old_rows_from_the_cutoff(self):
        with unit() as s:
            return sorted((row.kind, row.amount, row.reference) for row in s.scalars(
                select(Ledger).where(Ledger.account_id == self.old, Ledger.date >= self.cutoff)))

    def test_cash_withdrawal_through_the_old_bank_is_refused_from_the_cutoff(self):
        from app.db import CashFunding
        cash = self.account('Синтетическая касса', 'cash', 'UZS', '0')
        fee = self.fee_category('Синтетическая комиссия за снятие')
        body = self.request_body('990000', account=cash)
        body['cash_funding'] = {'bank_account_id': self.old, 'gross_amount': '1000000', 'fee_percent': '1',
                                'fee_category_id': fee}
        created = self.post('/api/requests', body)
        self.assertEqual(created.status_code, 200, created.text)
        rid = created.json()['id']
        self.approved(rid, ('internal',))
        self.hide(self.old)
        self.batch(self.old, self.day(10), self.day(6), 100_000_000)
        review, _ = self.move_now()
        self.assertIn('unfunded_fundings', {item['code'] for item in review['warnings']})
        self.late_october_income()
        rows, state = self.old_rows_from_the_cutoff(), self.state()
        version = self.client.get(f'/api/requests/{rid}', headers=self.h).json()['cash_funding']['version']
        payload = {'version': version, 'date': str(self.day(0)), 'reference': 'WITHDRAW-SYN-2',
                   'note': 'Синтетическое снятие наличных'}
        checker = self.stage_user('check')
        moved = 'операции этого счёта ведутся на «Новый банк UZS»'
        preview = self.post(f'/api/requests/{rid}/cash-funding/withdraw/preview', payload, *checker)
        self.assertEqual(preview.status_code, 409, preview.text)
        self.assertIn(moved, preview.json()['detail'])
        commit = self.post(f'/api/requests/{rid}/cash-funding/withdraw/commit',
                           {**payload, 'token': 'f' * 64, 'confirm': True}, *checker)
        self.assertEqual(commit.status_code, 409, commit.text)
        self.assertIn(moved, commit.json()['detail'])
        self.assertEqual(self.old_rows_from_the_cutoff(), rows)
        self.assertEqual(self.state(), state)
        with unit() as s:
            funding = s.scalar(select(CashFunding).where(CashFunding.request_id == rid))
            self.assertEqual((funding.state, funding.transfer_ledger_id, funding.fee_ledger_id), ('unfunded', None, None))

    def test_conversion_from_the_old_bank_is_refused_from_the_cutoff(self):
        from app.treasury_models import FxConversion
        self.hide(self.old)
        self.batch(self.old, self.day(10), self.day(6), 100_000_000)
        self.move_now()
        self.late_october_income()
        usd = self.account('Синтетический банк USD', 'bank', 'USD', '0.00')
        rid = self.fx_request('10', account=usd)
        payer = self.payer_client()

        def convert(source, version):
            return self.post(f'/api/treasury/requests/{rid}/conversions', {
                'request_version': version, 'date': str(self.day(0)), 'from_account_id': source,
                'uzs_amount': '128000.00', 'rate': '12800'}, *payer)
        version = self.version_of(rid)
        rows, state = self.old_rows_from_the_cutoff(), self.state()
        refused = convert(self.old, version)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertIn('операции этого счёта ведутся на «Новый банк UZS»', refused.json()['detail'])
        self.assertEqual(self.old_rows_from_the_cutoff(), rows)
        self.assertEqual(self.state(), state)
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(FxConversion)), 0)
        # Тот же перевод в валюту с нового банка проходит.
        done = convert(self.new, version)
        self.assertEqual(done.status_code, 200, done.text)
        with unit() as s:
            self.assertEqual(s.scalar(select(FxConversion.from_account_id)), self.new)

    # ---------------------------------------------------------------- 12. 2.41.2: без переноса остатка
    def keep_case(self, extra_request=False):
        """Synthetic model of the 2.41.2 case. The old card's ledger ends «October» with a positive balance
        (1 200 000.00), while the statement of the new bank account opens «November» with 0. November payments of
        paid requests and two incomes were recorded by hand on the old card; the new card's own statement of the
        first November days is committed (a fee and a buyer's payment, posted at import)."""
        self.income = self.income_category()
        self.r1 = self.approved_request('600')
        self.r2 = self.approved_request('450', counterparty='Second Supplier LLC', inn='301234568')
        self.r3 = self.approved_request('250', counterparty='Third Supplier LLC', inn='301234569') if extra_request else None
        rids = [rid for rid in (self.r1, self.r2, self.r3) if rid]
        with unit(True) as s:
            for rid in rids:
                s.get(PaymentRequest, rid).approved_at = datetime.combine(self.day(20), datetime.min.time())
        self.hide(self.old)
        self.entry(self.old, 'in', 20_000_000, self.day(8), category=self.income)
        self.p1 = self.entry(self.old, 'out', 60_000, self.day(3), request_id=self.r1, reference='MANUAL-PAY-1')
        self.p2 = self.entry(self.old, 'out', 45_000, self.day(2), request_id=self.r2, reference='MANUAL-PAY-2')
        self.p3 = self.entry(self.old, 'out', 25_000, self.day(2), request_id=self.r3, reference='MANUAL-PAY-3') \
            if extra_request else None
        self.m1 = self.entry(self.old, 'in', 30_000, self.day(3), category=self.income, reference='PP-501')
        self.m2 = self.entry(self.old, 'in', 12_000, self.day(2), category=self.income, reference='PP-502')
        with unit(True) as s:
            for rid in rids:
                s.get(PaymentRequest, rid).status = 'paid'
        fee = self.entry(self.new, 'out', 1_000, self.day(5))
        buyer = self.entry(self.new, 'in', 500_000, self.day(4), category=self.income)
        self.nov_a, _ = self.batch(self.new, self.day(5), self.day(4), 0, [
            self.line('out', 1_000, self.day(5), 'auto_fee_posted', ledger=fee),
            self.line('in', 500_000, self.day(4), 'auto_income_posted', ledger=buyer)], number=N_NEW)
        self.kept = 120_000_000

    def later_statement(self, r2_day=None, r3_day=None):
        """The rest of «November» on the new card. The lines of the payments and incomes recorded by hand on the old card
        stay on review (2.40 guards); the bank's own fee is posted. Opening = closing of the first November statement."""
        fee = self.entry(self.new, 'out', 2_000, self.day(1))
        lines = [self.line('out', 60_000, self.day(3)), self.line('out', 45_000, r2_day or self.day(2)),
                 self.line('in', 30_000, self.day(3)), self.line('in', 12_000, self.day(2)),
                 self.line('out', 2_000, self.day(1), 'auto_fee_posted', ledger=fee)]
        if self.r3:
            lines.insert(2, self.line('out', 25_000, r3_day or self.day(2)))
        batch_id, ids = self.batch(self.new, self.day(3), self.day(1), 499_000, lines, number=N_NEW, marker=True)
        inns = ['301234567', '301234568'] + (['301234569'] if self.r3 else [])
        with unit(True) as s:
            for line_id, inn in zip(ids, inns):
                s.get(BankStatementLine, line_id).correspondent_inn = inn
            for line_id, document in zip(ids[len(inns):len(inns) + 2], ('PP-501', 'PP-502')):
                s.get(BankStatementLine, line_id).document_number = document
        return batch_id, ids

    def ledger_count(self):
        with unit() as s:
            return s.scalar(select(func.count()).select_from(Ledger))

    def test_keep_balance_moves_the_operations_and_leaves_the_old_balance(self):
        import os
        from app.db import TelegramGroup
        self.keep_case()
        check = {'check_date': str(self.day(4)), 'bank_balance': '4990.00'}
        # With the balance carried, the new bank would hold the old card's 1 200 000.00 that the bank does not show.
        carried = self.checked(**check)
        self.assertIn('bank_check', self.codes(carried))
        self.assertEqual(carried['bank_check']['difference'], '-1200000.00')
        self.assertFalse(carried['keep_balance'])
        self.assertIsNone(carried['balance_stays'])
        count, state = self.ledger_count(), self.state()
        review = self.checked(keep_balance=True, **check)
        self.assertEqual(self.state(), state, 'the preview saves nothing')
        self.assertEqual(review['blockers'], [], review['blockers'])
        self.assertTrue(review['can_commit'] and review['keep_balance'])
        self.assertEqual(review['carry'], {'date': str(self.cutoff), 'amount': '1200000.00', 'rule': 'stays'})
        stays = review['balance_stays']
        self.assertEqual((stays['code'], stays['params']['amount'], stays['params']['account']),
                         ('balance_stays', '1200000.00', 'Test bank'))
        self.assertIn('— 1200000.00 UZS — остаётся на «Test bank»: перенос остатка не проводится', stays['text'])
        self.assertEqual(review['balances']['source'], {'end_before_cutoff': '1200000.00', 'after_from_carry_date': '1200000.00'})
        self.assertEqual((review['bank_check']['ledger'], review['bank_check']['statement'], review['bank_check']['matches']),
                         ('4990.00', '4990.00', True))
        self.assertEqual(review['moves']['ledger']['count'], 4)
        self.assertEqual(sorted(r['id'] for r in review['moves']['paid_requests']), sorted([self.r1, self.r2]))
        # The signed check covers the mode: the same token does not commit the other mode.
        refused = self.commit(review['token'], **check)
        self.assertEqual((refused.status_code, refused.json()['detail']), (409, 'Операции или счета изменились. Проверьте перенос заново.'))
        self.assertEqual(self.state(), state)
        response = self.commit(review['token'], keep_balance=True, **check)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertTrue(result['keep_balance'])
        self.assertIsNone(result['carry_ledger_id'])
        self.assertEqual(result['balance_stays']['params']['amount'], '1200000.00')
        # No carry row and no new expense: the same journal rows, only the old side of the November ones changed.
        self.assertEqual(self.ledger_count(), count)
        rows = self.ledger_rows(self.p1, self.p2, self.m1, self.m2)
        self.assertEqual({row[0] for row in rows.values()}, {self.new})
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger).where(
                Ledger.counterparty == 'Перенос остатка на другой банк')), 0)
            self.assertEqual({s.get(PaymentRequest, rid).account_id for rid in (self.r1, self.r2)}, {self.new})
            self.assertEqual({s.get(PaymentRequest, rid).status for rid in (self.r1, self.r2)}, {'paid'})
            record = json.loads(s.get(Setting, move_key(self.company, self.old)).value)
            summary = json.loads(s.scalar(select(Audit.detail).where(Audit.action == 'Операции перенесены на другой банк')))
            actions = [a.action for a in s.scalars(select(Audit).where(Audit.id > state[-1]))]
        self.assertTrue(record['keep_balance'])
        self.assertEqual({key: record['runs'][0][key] for key in ('carry_amount', 'carry_ledger_id', 'kept_amount')},
                         {'carry_amount': '0.00', 'carry_ledger_id': None, 'kept_amount': '1200000.00'})
        self.assertEqual((summary['mode'], summary['keep_balance'], summary['carry']['amount'], summary['carry']['ledger_id']),
                         ('keep_balance', True, '0.00', None))
        self.assertEqual(summary['kept_balance'], {'account_id': self.old, 'amount': '1200000.00', 'currency': 'UZS',
                                                   'date': str(self.cutoff - timedelta(days=1))})
        self.assertNotIn('Перенос остатка на другой банк', actions)
        # The old card keeps 1 200 000.00 from the cutoff; before it nothing changed; the new card holds November.
        for offset in range(0, 7):
            self.assertEqual(self.balance_on(self.old, self.day(offset)), self.kept)
        self.assertEqual(self.balance_on(self.new, self.day(4)), 499_000)
        self.assertEqual(self.balance_on(self.new, today()), 499_000 - 60_000 - 45_000 + 30_000 + 12_000)
        self.assert_journal_matches_the_ledger()
        # A repeat run keeps the mode of the first one.
        other = self.preview(**check)
        self.assertEqual(other.status_code, 409, other.text)
        self.assertEqual(other.json()['detail'], 'Первый перенос операций этого банка проведён без переноса остатка. '
                         'Повторный перенос — в том же режиме: отметьте «Не переносить остаток старого банка».')
        self.assertTrue(self.checked(keep_balance=True, **check)['nothing'])
        listed = self.client.get('/api/ledger/bank-move/records', headers=self.h)
        self.assertEqual(listed.status_code, 403, 'the admin does not move operations')
        payer = self.payer_client()
        item, = payer[0].get('/api/ledger/bank-move/records', headers=payer[1]).json()['items']
        self.assertEqual((item['keep_balance'], item['runs'][0]['kept_amount'], item['runs'][0]['carry_amount']),
                         (True, '1200000.00', '0.00'))
        # The old card stays a hidden card with that balance: no operation from the cutoff, no archive while it holds
        # money, listed as hidden, and the bot does not count it as a bank without a statement from the cutoff.
        late = self.post('/api/ledger', {'account_id': self.old, 'category_id': self.income, 'amount': '10', 'kind': 'in',
                                         'date': str(self.day(2)), 'reference': 'LATE-KEEP', 'note': 'Поступление после переноса'})
        self.assertEqual(late.status_code, 409, late.text)
        self.assertIn('ведутся на «Новый банк UZS»', late.json()['detail'])
        card = next(a for a in self.client.get('/api/accounts', headers=self.h).json() if a['id'] == self.old)
        self.assertEqual((card['hidden_from_list'], card['balance'], card['archived']), (True, '1200000.00', False))
        archived = self.post(f'/api/accounts/{self.old}/archive', {'archived': True, 'reason': 'Синтетическая проверка архива'})
        self.assertEqual(archived.status_code, 409, archived.text)
        self.assertIn('нулевым балансом', archived.json()['detail'])
        chat = -1007777777778
        with unit(True) as s:
            s.add(TelegramGroup(chat_id=chat, title='Synthetic group', companies='UZGERMED', added_by=self.admin_id()))
        auth = ('synthetic-bot', 'synthetic-secret-' + 'y' * 24)
        with patch.dict(os.environ, {'BOT_CLIENT_ID': auth[0], 'BOT_CLIENT_SECRET': auth[1]}):
            response = self.client.get('/api/bot/v1/group-statement-reconciliation',
                                       params={'chat_id': chat, 'report_date': str(self.day(4))}, auth=auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['missing_accounts'], [])
        accountant = self.make_user('accountant', 'payer_keep')
        self.assertEqual(self.closing_paid(accountant)['stuck'], [])

    def test_keep_balance_is_refused_while_new_bank_review_lines_repeat_the_moved_manual_operations(self):
        """The owner's order: the whole November statement is committed on the new card first. Its lines of the payments
        and incomes recorded by hand on the old card are on review, so after the move the new card would hold them twice:
        once as the moved operations and once as unposted statement lines. The unchanged checks refuse the move."""
        self.keep_case()
        batch_id, ids = self.later_statement()
        # Before the move the review lines cannot be matched: the paid request and its payment are still on the old card.
        payer = self.payer_client()
        matched = self.post(f'/api/bank-statements/lines/{ids[0]}/match', {
            'request_id': self.r1, 'request_version': self.version_of(self.r1), 'confirm': True,
            'note': 'Синтетическая проверка сопоставления'}, *payer)
        self.assertEqual(matched.status_code, 409, matched.text)
        self.assertEqual(matched.json()['detail'], 'Заявка изменилась или её счёт, сумма либо ИНН не совпадают.')
        state = self.state()
        review = self.checked(keep_balance=True, check_date=str(self.day(1)), bank_balance='4340.00')
        self.assertEqual(self.state(), state)
        self.assertEqual(self.codes(review), {'reconciliation', 'bank_check'})
        self.assertFalse(review['can_commit'])
        statement = next(item for item in review['statements'] if item['id'] == batch_id)
        self.assertTrue(statement['before']['closing_matches'])
        self.assertFalse(statement['after']['closing_matches'])
        # Ledger 4 340.00 already holds the moved payments and incomes; the same four review lines (−1 050 + 420) are
        # counted again as unposted, so ledger + unposted = 3 710.00 against the bank's 4 340.00.
        self.assertEqual({key: review['bank_check'][key] for key in ('bank', 'ledger', 'pending', 'statement', 'difference')},
                         {'bank': '4340.00', 'ledger': '4340.00', 'statement': '4340.00', 'difference': '630.00',
                          'pending': {'count': 4, 'net': '-630.00', 'old_card': {'count': 0, 'net': '0.00'}}})
        self.assertTrue(review['bank_check']['ledger_equals_bank'])
        # With the balance carried the move is refused as well (the old 1 200 000.00 on top).
        carried = self.checked(check_date=str(self.day(1)), bank_balance='4340.00')
        self.assertIn('bank_check', self.codes(carried))
        self.assertEqual(carried['bank_check']['difference'], '-1199370.00')

    def test_review_lines_of_moved_manual_payments_are_matched_without_a_second_expense(self):
        """After a move without the balance, review lines that repeat the moved manual operations: «Закрыть оплаченные» and
        the repeated check do not take them (the requests are paid), /match links each payment to its moved operation
        when the bank date is the date of the manual payment; then the repeated check links the incomes by document."""
        self.keep_case(extra_request=True)
        self.run_move(keep_balance=True, check_date=str(self.day(4)), bank_balance='4990.00')
        # The rest of November arrives with the lines on review, as committed in the owner's order (simulated here).
        batch_id, ids = self.later_statement(r3_day=self.day(1))
        pay1, pay2, pay3, in1, in2, _ = ids
        accountant = self.payer_client()
        count = self.ledger_count()
        closing = self.closing_paid(accountant)
        listed = {row['line_id'] for key in ('ready', 'manual', 'blocked') for row in closing[key]}
        self.assertFalse(listed & set(ids), 'paid requests are not candidates of «Закрыть оплаченные»')
        self.assertEqual(closing['stuck'], [])

        def reprocess():
            response = self.post(f'/api/bank-statements/{batch_id}/reprocess/preview', {}, *accountant)
            self.assertEqual(response.status_code, 200, response.text)
            preview = response.json()
            done = self.post(f'/api/bank-statements/{batch_id}/reprocess/commit',
                             {'preview_token': preview['preview_token'], 'confirm': True}, *accountant)
            self.assertEqual(done.status_code, 200, done.text)
            return {row['id']: row for row in preview['rows']}, done.json()

        rows, done = reprocess()
        for line_id in (pay1, pay2, pay3):
            self.assertEqual((rows[line_id]['status'], rows[line_id]['reason']),
                             ('review', 'Похожая заявка требует проверки перед списанием.'))
        self.assertEqual((rows[in1]['status'], rows[in1]['ledger_id']), ('income_matched_candidate', self.m1))
        self.assertEqual((done['posted'], done['linked'], done['full_reconciliation']), (0, 0, False),
                         'the statement does not reconcile while the payment lines repeat the moved payments')
        self.assertEqual(self.ledger_count(), count)

        def match(line_id, rid):
            return self.post(f'/api/bank-statements/lines/{line_id}/match', {
                'request_id': rid, 'request_version': self.version_of(rid), 'confirm': True,
                'note': 'Строка выписки — перенесённая ручная оплата'}, *accountant)

        offered = accountant[0].get(f'/api/bank-statements/lines/{pay1}/candidates', headers=accountant[1]).json()['items']
        self.assertEqual([(item['id'], item['status']) for item in offered], [(self.r1, 'paid')])
        for line_id, rid, entry in ((pay1, self.r1, self.p1), (pay2, self.r2, self.p2)):
            linked = match(line_id, rid)
            self.assertEqual(linked.status_code, 200, linked.text)
            self.assertEqual((linked.json()['status'], linked.json()['ledger_id']), ('manual_match', entry))
        # A manual payment recorded on another day than the bank debit is not found by /match.
        other_day = match(pay3, self.r3)
        self.assertEqual((other_day.status_code, other_day.json()['detail']),
                         (409, 'Не найдена действующая операция оплаты за эту дату.'))
        self.assertEqual(self.ledger_count(), count, 'no second expense')
        rows, done = reprocess()
        self.assertEqual(done['linked'], 0, 'one unmatched payment line still keeps the whole statement unreconciled')
        # Once that payment carries the bank date (here: corrected directly), /match links it and the check links the incomes.
        with unit(True) as s:
            s.get(Ledger, self.p3).date = self.day(1)
        self.assertEqual(match(pay3, self.r3).status_code, 200)
        rows, done = reprocess()
        self.assertEqual((done['posted'], done['linked'], done['full_reconciliation']), (0, 2, True))
        with unit() as s:
            self.assertEqual({s.get(BankStatementLine, line_id).ledger_id for line_id in (in1, in2)}, {self.m1, self.m2})
            self.assertIsNone(s.get(Setting, f'bsu:{self.company}:{self.new}:{batch_id}'))
        self.assertEqual(self.ledger_count(), count)
        self.assertEqual(self.balance_on(self.old, today()), self.kept)
        self.assertEqual(self.balance_on(self.new, today()), 434_000 - 25_000)

    def test_rest_of_the_month_imported_after_the_move_links_the_moved_manual_operations(self):
        """An order that needs no new tool: commit on the new card only the days before the first operation recorded by
        hand on the old card, move without the balance, then import the rest. The import links each payment recorded on
        the bank date to its paid request (paid_match) and each income recorded with the bank document number
        (income_matched): no second expense or income, and the statement reconciles."""
        self.keep_case()
        self.run_move(keep_balance=True, check_date=str(self.day(4)), bank_balance='4990.00')
        count = self.ledger_count()

        def row(line, day, direction, amount, document, name, inn, purpose):
            return {'line': line, 'date': str(day), 'direction': direction, 'amount': amount, 'document_number': document,
                    'correspondent_mfo': '00000', 'correspondent_account': '20208000000000000099',
                    'correspondent_name': name, 'correspondent_inn': inn, 'purpose': purpose}

        source = {**self.source(N_NEW, self.day(3), self.day(1)), 'opening_balance': '4990.00', 'closing_balance': '4360.00',
                  'debit_total': '1050.00', 'credit_total': '420.00', 'rows': [
                      row(1, self.day(3), 'out', '600.00', 'PP-601', 'Supplier LLC', '301234567', 'Оплата поставки'),
                      row(2, self.day(2), 'out', '450.00', 'PP-602', 'Second Supplier LLC', '301234568', 'Оплата поставки'),
                      row(3, self.day(3), 'in', '300.00', 'PP-501', 'Synthetic LLC', '301234567', 'Оплата за товар'),
                      row(4, self.day(2), 'in', '120.00', 'PP-502', 'Synthetic LLC', '301234567', 'Оплата за товар')]}
        preview = self.upload_statement(source, self.new)
        self.assertEqual(preview.status_code, 200, preview.text)
        data = preview.json()
        self.assertEqual([(r['line'], r['status']) for r in data['rows']], [
            (1, 'paid_match'), (2, 'paid_match'), (3, 'income_matched_candidate'), (4, 'income_matched_candidate')])
        payer = self.payer_client()
        committed = payer[0].post(f"/api/bank-statements/{data['id']}/commit", headers=payer[1], json={
            'confirm_account': True, 'confirm_currency': True, 'preview_token': data['preview_token']})
        self.assertEqual(committed.status_code, 200, committed.text)
        result = committed.json()
        self.assertEqual((result['linked_paid'], result['income_linked'], result['full_reconciliation'], result['review']),
                         (2, 2, True, 0))
        self.assertEqual(self.ledger_count(), count, 'no second expense or income')
        with unit() as s:
            lines = {l.line: l for l in s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == data['id']))}
        self.assertEqual({n: (lines[n].ledger_id, lines[n].request_id) for n in lines},
                         {1: (self.p1, self.r1), 2: (self.p2, self.r2), 3: (self.m1, None), 4: (self.m2, None)})
        self.assertEqual(self.balance_on(self.new, today()), 436_000)
        self.assertEqual(self.balance_on(self.old, today()), self.kept)

    def test_keep_balance_skips_the_carry_rules_but_keeps_the_other_checks(self):
        self.hide(self.old)
        batch_a, _ = self.batch(self.old, self.day(10), self.day(6), 100_000_000)
        o1 = self.entry(self.old, 'out', 1_000_000, self.cutoff)
        batch_b, _ = self.batch(self.old, self.cutoff, self.day(1), 100_000_000,
                                [self.line('out', 1_000_000, self.cutoff, 'auto_outgoing_posted', ledger=o1)])
        # The moved statement opens with the old balance: the carry-date rule and its conflict do not apply, and the
        # statement would stop reconciling on the new card without that balance, so the move is refused.
        review = self.checked(keep_balance=True, bank_balance='990000.00')
        self.assertEqual(review['carry'], {'date': str(self.cutoff), 'amount': '1000000.00', 'rule': 'stays'})
        self.assertNotIn('carry_conflict', self.codes(review))
        self.assertIn('reconciliation', self.codes(review))
        statements = {item['id']: item for item in review['statements']}
        self.assertFalse(statements[batch_b]['after']['opening_matches'])
        self.assertNotIn(batch_a, statements, 'the old statement ending before the cutoff is not touched')
        # The new bank's accounting must start by the cutoff.
        with unit(True) as s:
            s.get(Account, self.new).opening_date = self.day(4)
        review = self.checked(keep_balance=True, bank_balance='990000.00')
        item = next(b for b in review['blockers'] if b['code'] == 'target_opening_keep')
        self.assertIn('а операции переносятся с', item['text'])
        self.assertFalse(review['checked'])
        with unit(True) as s:
            s.get(Account, self.new).opening_date = self.day(10)
        # A negative old balance blocks only the carry.
        self.entry(self.old, 'out', 120_000_000, self.day(7))
        self.assertIn('negative_carry', self.codes(self.checked(bank_balance='990000.00')))
        review = self.checked(keep_balance=True, bank_balance='990000.00')
        self.assertNotIn('negative_carry', self.codes(review))
        self.assertTrue(review['checked'])

    def test_keep_balance_leaves_old_pending_credits_on_the_old_bank(self):
        self.scenario(old_pending_credit=2_000)
        carried = self.checked(bank_balance=self.bank)
        self.assertIn('pending_credits', {item['code'] for item in carried['warnings']})
        self.assertEqual(carried['bank_check']['pending']['old_card'], {'count': 1, 'net': '20.00'})
        kept = self.checked(keep_balance=True, bank_balance=self.bank)
        codes = {item['code'] for item in kept['warnings']}
        self.assertIn('pending_credits_keep', codes)
        self.assertNotIn('pending_credits', codes)
        self.assertEqual(kept['bank_check']['pending']['old_card'], {'count': 0, 'net': '0.00'},
                         'without the carry their money does not reach the new bank')

    def test_a_carried_move_refuses_a_repeat_without_the_balance(self):
        """The other direction of the same-mode rule: a first run that carried the balance (also a 2.41.0 record without
        the mode) refuses a repeat without it, in the check and in the commit; the carried repeat still works."""
        self.scenario()
        self.run_move(bank_balance=self.bank)
        with unit(True) as s:
            row = s.get(Setting, move_key(self.company, self.old))
            data = json.loads(row.value)
            self.assertIs(data.pop('keep_balance'), False)
            row.value = json.dumps(data, ensure_ascii=False)
        message = ('Первый перенос операций этого банка проведён с переносом остатка. Повторный перенос — в том же '
                   'режиме: снимите отметку «Не переносить остаток старого банка».')
        state = self.state()
        refused = self.preview(keep_balance=True, bank_balance=self.bank)
        self.assertEqual((refused.status_code, refused.json()['detail']), (409, message))
        refused = self.commit('a' * 64, keep_balance=True, bank_balance=self.bank)
        self.assertEqual((refused.status_code, refused.json()['detail']), (409, message))
        self.assertEqual(self.state(), state)
        again = self.checked(bank_balance=self.bank)
        self.assertFalse(again['keep_balance'])
        self.assertTrue(again['nothing'])

    def move_bank_row(self, line, day, direction, amount, document, name, inn, purpose):
        return {'line': line, 'date': str(day), 'direction': direction, 'amount': amount, 'document_number': document,
                'correspondent_mfo': '00000', 'correspondent_account': '20208000000000000099',
                'correspondent_name': name, 'correspondent_inn': inn, 'purpose': purpose}

    def test_whole_month_imported_before_the_move_posts_nothing_twice_and_the_move_links_it(self):
        """2.41.3, the owner's order with a real import: the new bank's month is committed on the new card before the move.
        The lines repeating what was recorded by hand on the old card — payments of paid requests (one on another day),
        incomes and an own transfer — stay on review with a reason naming the old card, even when an approved request of
        the new card matches the debit; the buyer's payment is posted. Reprocessing and «Закрыть оплаченные» do not pay
        them either. The move without the balance with «Связать с выпиской нового банка» then links every moved row to
        its line with the bank date: no second expense or income, the statement reconciles."""
        self.keep_case()
        with unit(True) as s:  # the whole month comes from the import instead of the synthetic first days
            for line in s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == self.nov_a)):
                s.delete(line)
            s.flush()
            s.delete(s.get(BankStatementBatch, self.nov_a))
            for entry in s.scalars(select(Ledger).where(Ledger.account_id == self.new)):
                s.delete(entry)
        cash = self.account('Касса синтетическая', 'cash', 'UZS', '0.00')
        x1 = self.entry(self.old, 'transfer', 20_000, self.day(3), to=cash, reference='MANUAL-CASH-1')
        # An approved request of the new card with the payee and amount of the manual payment p1, due on the bank day.
        r5 = self.approved_request('600', account=self.new)
        with unit(True) as s:
            r5_row = s.get(PaymentRequest, r5)
            r5_row.due_date, r5_row.approved_at = self.day(4), datetime.combine(self.day(20), datetime.min.time())
        r5_version = self.version_of(r5)
        count = self.ledger_count()
        source = {**self.source(N_NEW, self.day(5), self.day(1)), 'opening_balance': '0.00', 'closing_balance': '4170.00',
                  'debit_total': '1250.00', 'credit_total': '5420.00', 'rows': [
                      self.move_bank_row(1, self.day(4), 'in', '5000.00', 'PP-400', 'Buyer LLC', '301234570', 'Оплата за товар'),
                      self.move_bank_row(2, self.day(4), 'out', '600.00', 'PP-601', 'Supplier LLC', '301234567', 'Оплата поставки'),
                      self.move_bank_row(3, self.day(2), 'out', '450.00', 'PP-602', 'Second Supplier LLC', '301234568',
                                         'Оплата поставки'),
                      self.move_bank_row(4, self.day(3), 'in', '300.00', 'PP-501', 'Synthetic LLC', '301234567', 'Оплата за товар'),
                      self.move_bank_row(5, self.day(1), 'in', '120.00', 'PP-502', 'Synthetic LLC', '301234567', 'Оплата за товар'),
                      {**self.move_bank_row(6, self.day(3), 'out', '200.00', 'PP-604', 'Synthetic owner', OWNER_INN,
                                            'Перевод собственных средств в кассу'), 'correspondent_account': N_OTHER}]}
        preview = self.upload_statement(source, self.new)
        self.assertEqual(preview.status_code, 200, preview.text)
        data = preview.json()
        rows = {r['line']: r for r in data['rows']}
        self.assertEqual({n: rows[n]['status'] for n in rows},
                         {1: 'income_candidate', 2: 'review', 3: 'review', 4: 'review', 5: 'review', 6: 'review'})
        day = lambda offset: f'{self.day(offset):%d.%m.%Y}'
        self.assertEqual(rows[2]['reason'], f'Это списание уже внесено вручную на «Test bank» {day(3)} по заявке '
                         f'{self.row(self.r1)["number"]}: строка оставлена на проверке, чтобы не учесть его дважды.')
        self.assertEqual(rows[4]['reason'], f'Это поступление уже внесено вручную на «Test bank» {day(3)}: строка оставлена '
                         'на проверке, чтобы не учесть его дважды.')
        self.assertIn(f'уже внесено вручную на «Test bank» {day(2)}', rows[5]['reason'])
        self.assertEqual(rows[6]['reason'], f'Этот перевод уже внесён вручную на «Test bank» {day(3)}: строка оставлена на '
                         'проверке, чтобы не учесть его дважды.')
        payer = self.payer_client()
        committed = payer[0].post(f"/api/bank-statements/{data['id']}/commit", headers=payer[1], json={
            'confirm_account': True, 'confirm_currency': True, 'preview_token': data['preview_token']})
        self.assertEqual(committed.status_code, 200, committed.text)
        self.assertEqual((committed.json()['auto_income'], committed.json()['auto_paid'], committed.json()['review']), (1, 0, 5))
        self.assertEqual(self.ledger_count() - count, 1, 'only the buyer: no second expense, income or transfer')
        with unit() as s:
            lines = {l.line: l for l in s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == data['id']))}
            self.assertEqual(s.get(PaymentRequest, r5).status, 'approved')
        # The stored reason names the old card, not the request: only the live reason names it, to who sees it.
        self.assertEqual(lines[2].reason, rows[2]['reason'].replace(f' по заявке {self.row(self.r1)["number"]}', ''))
        self.assertNotIn('CF-', lines[2].reason)
        self.assertEqual((lines[2].status, lines[2].request_id, lines[2].ledger_id), ('review', None, None))
        # Neither the repeated check nor «Закрыть оплаченные» pays the request of the new card with that line.
        response = self.post(f"/api/bank-statements/{data['id']}/reprocess/preview", {}, *payer)
        self.assertEqual(response.status_code, 200, response.text)
        again = {row['line']: row for row in response.json()['rows']}
        self.assertEqual([again[n]['status'] for n in (2, 3, 4, 5, 6)], ['review'] * 5)
        self.assertEqual(again[2]['reason'], rows[2]['reason'])
        closing = self.closing_paid(payer)
        self.assertFalse({row['line_id'] for key in ('ready', 'manual') for row in closing[key]} & {lines[2].id})
        blocked = next(row for row in closing['blocked'] if row['line_id'] == lines[2].id)
        self.assertEqual(blocked['reason'], rows[2]['reason'])
        # The move links every moved row to its line, with the bank date.
        state = self.state()
        check = dict(keep_balance=True, link_statement=True, check_date=str(self.day(1)), bank_balance='4170.00')
        review = self.checked(**check)
        self.assertEqual(self.state(), state, 'the preview saves nothing')
        self.assertEqual(review['blockers'], [], review['blockers'])
        self.assertTrue(review['options']['link_statement']['default'])
        links = review['links']
        self.assertEqual((links['count'], links['dates_changed'], links['unlinked_rows'], links['unlinked_lines']), (5, 2, [], []))
        self.assertEqual({item['ledger_id']: (item['line'], item['old_date'], item['new_date']) for item in links['items']},
                         {self.p1: (2, str(self.day(3)), str(self.day(4))), self.p2: (3, str(self.day(2)), str(self.day(2))),
                          self.m1: (4, str(self.day(3)), str(self.day(3))), self.m2: (5, str(self.day(2)), str(self.day(1))),
                          x1: (6, str(self.day(3)), str(self.day(3)))})
        self.assertEqual({key: review['bank_check'][key] for key in ('bank', 'ledger', 'statement', 'difference', 'matches')},
                         {'bank': '4170.00', 'ledger': '4170.00', 'statement': '4170.00', 'difference': '0.00', 'matches': True})
        self.assertEqual(review['new_expenses'], 0)
        result = self.commit(review['token'], **check)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['links']['count'], 5)
        self.assertEqual(self.ledger_count() - count, 1, 'the move creates no ledger row')
        with unit() as s:
            lines = {l.line: l for l in s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == data['id']))}
            dates = {entry.id: entry.date for entry in s.scalars(select(Ledger).where(Ledger.id.in_([self.p1, self.m2])))}
            self.assertIsNone(s.get(Setting, f'bsu:{self.company}:{self.new}:{data["id"]}'), 'the statement reconciles')
            r5_row = s.get(PaymentRequest, r5)
            self.assertEqual((r5_row.status, r5_row.account_id, r5_row.version), ('approved', self.new, r5_version))
            audits = [a.action for a in s.scalars(select(Audit).where(Audit.id > state[-1]))]
        self.assertEqual({n: (lines[n].status, lines[n].ledger_id) for n in (2, 3, 4, 5, 6)},
                         {2: ('manual_match', self.p1), 3: ('manual_match', self.p2), 4: ('income_matched', self.m1),
                          5: ('income_matched', self.m2), 6: ('manual_transfer_match', x1)})
        self.assertEqual((lines[2].request_id, lines[2].classification), (self.r1, f'paid:{self.day(4)}'))
        self.assertEqual(dates, {self.p1: self.day(4), self.m2: self.day(1)})
        self.assertEqual(audits.count('Связана строка выписки при переносе операций'), 5)
        self.assertEqual(audits.count('Дата операции исправлена по выписке при переносе'), 2)
        self.assertEqual(self.balance_on(self.new, today()), 417_000)
        self.assertEqual(self.balance_on(self.old, today()), self.kept)
        # Nothing is left for «Закрыть оплаченные»: the request of the new card keeps waiting for its own debit.
        closing = self.closing_paid(payer)
        self.assertFalse({row['line_id'] for key in ('ready', 'manual', 'blocked') for row in closing[key]}
                         & {line.id for line in lines.values()})
        self.assert_journal_matches_the_ledger()

    def test_payment_recorded_on_another_day_is_linked_by_the_draft_date_correction_after_the_move(self):
        """After a move without the balance, a request paid by hand on the old card on another day than the bank debit
        (its document number = the bank's) is linked by the existing draft tool «Исправить дату списания»; the commit
        then links every line once: no second expense or income, the statement reconciles, the old card keeps X."""
        self.keep_case()
        with unit(True) as s:  # keep the new card non-negative: its synthetic fee moves to the buyer's day
            for line in s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == self.nov_a)):
                line.date = self.day(4)
                if line.ledger_id:
                    s.get(Ledger, line.ledger_id).date = self.day(4)
        self.run_move(keep_balance=True, check_date=str(self.day(4)), bank_balance='4990.00')
        count = self.ledger_count()
        source = {**self.source(N_NEW, self.day(3), self.day(1)), 'opening_balance': '4990.00', 'closing_balance': '4360.00',
                  'debit_total': '1050.00', 'credit_total': '420.00', 'rows': [
                      self.move_bank_row(1, self.day(3), 'out', '600.00', 'PP-601', 'Supplier LLC', '301234567', 'Оплата поставки'),
                      self.move_bank_row(2, self.day(1), 'out', '450.00', 'MANUAL-PAY-2', 'Second Supplier LLC', '301234568',
                                         'Оплата поставки'),
                      self.move_bank_row(3, self.day(3), 'in', '300.00', 'PP-501', 'Synthetic LLC', '301234567', 'Оплата за товар'),
                      self.move_bank_row(4, self.day(2), 'in', '120.00', 'PP-502', 'Synthetic LLC', '301234567', 'Оплата за товар')]}
        finance = self.stage_user('finance')
        with patch('app.bank_statement_api.parse_bank_statement', return_value=source):
            preview = finance[0].post('/api/bank-statements/preview', params={'account_id': self.new, 'currency': 'UZS'},
                                      content=b'synthetic-rest-of-month', headers={**finance[1], 'X-Filename': 'synthetic.xls'})
        self.assertEqual(preview.status_code, 200, preview.text)
        data = preview.json()
        self.assertEqual({r['line']: r['status'] for r in data['rows']},
                         {1: 'paid_match', 2: 'review', 3: 'income_matched_candidate', 4: 'income_matched_candidate'})
        self.assertTrue(data['can_correct_payment_date'])
        evidence = {'request_id': self.r2, 'document_number': 'MANUAL-PAY-2'}
        checked = finance[0].post(f"/api/bank-statements/{data['id']}/payment-date/preview", headers=finance[1], json=evidence)
        self.assertEqual(checked.status_code, 200, checked.text)
        self.assertEqual((checked.json()['ledger_id'], checked.json()['old_date'], checked.json()['bank_date']),
                         (self.p2, str(self.day(2)), str(self.day(1))))
        done = finance[0].post(f"/api/bank-statements/{data['id']}/payment-date/confirm", headers=finance[1],
                               json={**evidence, 'expected': checked.json()['expected']})
        self.assertEqual(done.status_code, 200, done.text)
        resumed = finance[0].post(f"/api/bank-statements/{data['id']}/resume", headers=finance[1], json={})
        self.assertEqual(resumed.status_code, 200, resumed.text)
        data = resumed.json()
        committed = finance[0].post(f"/api/bank-statements/{data['id']}/commit", headers=finance[1], json={
            'confirm_account': True, 'confirm_currency': True, 'preview_token': data['preview_token']})
        self.assertEqual(committed.status_code, 200, committed.text)
        result = committed.json()
        self.assertEqual((result['linked_paid'], result['income_linked'], result['full_reconciliation']), (1, 2, True))
        self.assertEqual(self.ledger_count(), count, 'no second expense or income')
        with unit() as s:
            lines = {l.line: l for l in s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == data['id']))}
            self.assertEqual(s.get(Ledger, self.p2).date, self.day(1))
        self.assertEqual({n: (lines[n].status, lines[n].ledger_id) for n in lines},
                         {1: ('paid_match', self.p1), 2: ('manual_match', self.p2), 3: ('income_matched', self.m1),
                          4: ('income_matched', self.m2)})
        self.assertEqual(self.balance_on(self.old, today()), self.kept)
        self.assertEqual(self.balance_on(self.new, today()), 436_000)


    # ---------------------------------------------------------------- 13. 2.41.3: связь с выпиской нового банка
    def real_case(self, extra_rows=()):
        """Synthetic model of the owner's case (all names, numbers, INNs and amounts invented). The old card (hidden)
        keeps an unexplained balance before the cutoff (1 000 000.00, the owner keeps it there). After the cutoff people
        recorded by hand on the old card the payments of three approved requests, two incomes and three transfers to own
        cash accounts, often not on the bank day. The new card opened a few days earlier with a small positive balance
        (15.00) and no operations, while the bank says 0 on the cutoff; an approved request of 9 000.00 sits on it. The
        month statement of the new card arrives with an import on the new card; copies of it were saved as drafts on the
        old card (one draft line is even linked to a manual payment)."""
        self.income = self.income_category()
        cash = self.account('Касса синтетическая', 'cash', 'UZS', '0.00')
        branch = self.account('Касса филиала', 'cash', 'UZS', '0.00')
        self.rids = [self.approved_request('600'), self.approved_request('450', counterparty='Second Supplier LLC', inn='301234568'),
                     self.approved_request('250', counterparty='Third Supplier LLC', inn='301234569')]
        self.r4 = self.approved_request('9000', counterparty='New Bank Supplier LLC', inn='301234580', account=self.new)
        with unit(True) as s:
            for rid in self.rids + [self.r4]:
                s.get(PaymentRequest, rid).approved_at = datetime.combine(self.day(20), datetime.min.time())
            s.get(Account, self.new).opening = 1_500
        self.r4_version = self.version_of(self.r4)
        self.hide(self.old)
        # Manual operations on the old card: (ledger id, bank line) with the day the person chose.
        self.p1 = self.entry(self.old, 'out', 60_000, self.day(4), request_id=self.rids[0], reference='MANUAL-PAY-1')
        self.p2 = self.entry(self.old, 'out', 45_000, self.day(3), request_id=self.rids[1], reference='MANUAL-PAY-2')
        self.p3 = self.entry(self.old, 'out', 25_000, self.day(2), request_id=self.rids[2], reference='MANUAL-PAY-3')
        with unit(True) as s:
            for rid in self.rids:
                s.get(PaymentRequest, rid).status = 'paid'
        self.m1 = self.entry(self.old, 'in', 300_000, self.day(5), category=self.income, reference='PP-501')
        self.m2 = self.entry(self.old, 'in', 12_000, self.day(3), category=self.income, reference='MANUAL-IN-2')
        self.x1 = self.entry(self.old, 'transfer', 20_000, self.day(4), to=cash, reference='MANUAL-CASH-1')
        self.x2 = self.entry(self.old, 'transfer', 8_000, self.day(2), to=branch, reference='MANUAL-CASH-2')
        self.x3 = self.entry(self.old, 'transfer', 5_000, self.day(1), to=cash, reference='MANUAL-CASH-3')
        own = lambda n, day, amount, document: {**self.move_bank_row(n, day, 'out', amount, document, 'Synthetic owner',
                                                                     OWNER_INN, 'Перевод собственных средств в кассу'),
                                                'correspondent_account': N_OTHER}
        rows = [self.move_bank_row(1, self.day(3), 'out', '600.00', 'PP-601', 'Supplier LLC', '301234567', 'Оплата поставки'),
                self.move_bank_row(2, self.day(3), 'out', '450.00', 'PP-602', 'Second Supplier LLC', '301234568', 'Оплата поставки'),
                self.move_bank_row(3, self.day(4), 'out', '250.00', 'PP-603', 'Third Supplier LLC', '301234569', 'Оплата поставки'),
                self.move_bank_row(4, self.day(5), 'in', '3000.00', 'PP-501', 'Buyer LLC', '301234590', 'Оплата за товар'),
                self.move_bank_row(5, self.day(2), 'in', '120.00', 'PP-502', 'Second Buyer LLC', '301234591', 'Оплата за товар'),
                own(6, self.day(3), '200.00', 'PP-604'), own(7, self.day(2), '80.00', 'PP-605'), own(8, self.day(1), '50.00', 'PP-606'),
                *extra_rows]
        credit = sum(int(round(float(r['amount']) * 100)) for r in rows if r['direction'] == 'in')
        debit = sum(int(round(float(r['amount']) * 100)) for r in rows if r['direction'] == 'out')
        self.closing = credit - debit
        source = {**self.source(N_NEW, self.day(5), self.day(1)), 'opening_balance': '0.00',
                  'closing_balance': f'{self.closing / 100:.2f}', 'debit_total': f'{debit / 100:.2f}',
                  'credit_total': f'{credit / 100:.2f}', 'rows': rows}
        # Copies of the statement saved as drafts on the old card, one of them linked to the first manual payment.
        self.copy_a, _ = self.batch(self.old, self.day(5), self.day(1), 0, [
            self.line('out', 60_000, self.day(4), 'paid_match', ledger=self.p1, request=self.rids[0])], number=N_NEW,
            status='preview')
        self.copy_b, _ = self.batch(self.old, self.day(5), self.day(3), 0, [self.line('in', 300_000, self.day(5))],
                                    number=N_NEW, status='preview')
        return source

    def import_month(self, source):
        """Step (1): the accountant commits the month statement on the new card as usual."""
        preview = self.upload_statement(source, self.new)
        self.assertEqual(preview.status_code, 200, preview.text)
        data = preview.json()
        payer = self.payer_client()
        committed = payer[0].post(f"/api/bank-statements/{data['id']}/commit", headers=payer[1], json={
            'confirm_account': True, 'confirm_currency': True, 'preview_token': data['preview_token']})
        self.assertEqual(committed.status_code, 200, committed.text)
        return data, committed.json()

    def statement_lines(self, batch_id):
        with unit() as s:
            return {l.line: l for l in s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch_id))}

    def test_the_owner_sequence_links_the_month_statement_in_one_move(self):
        """(1) commit the new-card statement, (2) one move without the balance that links the statement, aligns the new
        card's opening and deletes the copies, (3) «Закрыть оплаченные» has nothing left. No ledger row is created, every
        manual row takes the bank date, the statement reconciles and the old card keeps its balance."""
        source = self.real_case()
        count = self.ledger_count()
        data, result = self.import_month(source)
        rows = {r['line']: r for r in data['rows']}
        self.assertEqual({r['status'] for r in rows.values()}, {'review'})
        for n in range(1, 9):
            self.assertRegex(rows[n]['reason'], r'^Эт(о|от) .* уже внес[её]но? вручную на «Test bank» ', n)
        self.assertEqual((result['review'], result['auto_income'], result['full_reconciliation']), (8, 0, False))
        self.assertEqual(self.ledger_count(), count, 'step (1) posts nothing a second time')
        batch_id = data['id']

        move = dict(keep_balance=True, check_date=str(self.day(1)), bank_balance=f'{self.closing / 100:.2f}')
        plain = self.checked(**move)
        self.assertTrue({'draft_after_cutoff', 'cross_link'} <= self.codes(plain))
        self.assertFalse(plain['checked'])
        options = plain['options']
        self.assertEqual((options['link_statement']['available'], options['link_statement']['default'],
                          options['link_statement']['statement_ids']), (True, True, [batch_id]))
        self.assertEqual({key: options['align_target_opening'][key] for key in ('available', 'account', 'before', 'after',
                                                                              'statement_id', 'problem')},
                         {'available': True, 'account': 'Новый банк UZS', 'before': '15.00', 'after': '0.00',
                          'statement_id': batch_id, 'problem': None})
        self.assertEqual((options['delete_source_drafts']['count'],
                          sorted(item['id'] for item in options['delete_source_drafts']['drafts'])),
                         (2, sorted([self.copy_a, self.copy_b])))

        move.update(link_statement=True, align_target_opening=True, delete_source_drafts=True)
        state = self.state()
        review = self.checked(**move)
        self.assertEqual(self.state(), state, 'the preview is a pure dry run')
        self.assertEqual(review['blockers'], [], review['blockers'])
        self.assertTrue(review['can_commit'])
        links = review['links']
        self.assertEqual((links['count'], links['dates_changed'], links['unlinked_rows'], links['unlinked_lines'], links['manual']),
                         (8, 4, [], [], 0))
        self.assertEqual({item['ledger_id']: (item['line'], item['new_date']) for item in links['items']},
                         {self.p1: (1, str(self.day(3))), self.p2: (2, str(self.day(3))), self.p3: (3, str(self.day(4))),
                          self.m1: (4, str(self.day(5))), self.m2: (5, str(self.day(2))), self.x1: (6, str(self.day(3))),
                          self.x2: (7, str(self.day(2))), self.x3: (8, str(self.day(1)))})
        self.assertEqual(next(item for item in links['items'] if item['ledger_id'] == self.p1)['number'],
                         self.row(self.rids[0])['number'])
        self.assertEqual(review['opening_change'], {'account_id': self.new, 'account': 'Новый банк UZS', 'before': '15.00',
                                                    'after': '0.00', 'statement_id': batch_id,
                                                    'statement_date': str(self.day(5)), 'statement_opening': '0.00'})
        self.assertEqual(sorted(item['id'] for item in review['deleted_drafts']), sorted([self.copy_a, self.copy_b]))
        self.assertEqual(review['posted'], [])
        self.assertEqual({key: review['bank_check'][key] for key in ('bank', 'ledger', 'statement', 'matches')},
                         {'bank': '1490.00', 'ledger': '1490.00', 'statement': '1490.00', 'matches': True})
        self.assertTrue(review['funds']['after']['short'], 'the reservation of the new card is shown, not enforced')
        statement = next(item for item in review['statements'] if item['id'] == batch_id)
        self.assertEqual((statement['before']['opening_matches'], statement['after']['complete']), (False, True))

        response = self.commit(review['token'], **move)
        self.assertEqual(response.status_code, 200, response.text)
        done = response.json()
        self.assertEqual((done['links']['count'], done['opening_change']['after'], len(done['deleted_drafts'])), (8, '0.00', 2))
        self.assertEqual(self.ledger_count(), count, 'no ledger row is created')
        lines = self.statement_lines(batch_id)
        self.assertEqual({n: (lines[n].status, lines[n].ledger_id) for n in lines},
                         {1: ('manual_match', self.p1), 2: ('manual_match', self.p2), 3: ('manual_match', self.p3),
                          4: ('income_matched', self.m1), 5: ('income_matched', self.m2),
                          6: ('manual_transfer_match', self.x1), 7: ('manual_transfer_match', self.x2),
                          8: ('manual_transfer_match', self.x3)})
        with unit() as s:
            ledger = {row.id: row for row in s.scalars(select(Ledger).where(Ledger.id.in_(
                [self.p1, self.p2, self.p3, self.m1, self.m2, self.x1, self.x2, self.x3])))}
            order = (self.p1, self.p2, self.p3, self.m1, self.m2, self.x1, self.x2, self.x3)
            self.assertEqual({row_id: ledger[row_id].date for row_id in order},
                             {row_id: lines[n].date for n, row_id in enumerate(order, 1)}, 'every manual row takes the bank date')
            self.assertEqual({row.account_id for row in ledger.values()}, {self.new})
            self.assertEqual(s.get(Account, self.new).opening, 0)
            self.assertEqual({s.get(BankStatementBatch, i).status for i in (self.copy_a, self.copy_b)}, {'deleted'})
            self.assertIsNone(s.get(Setting, f'bsu:{self.company}:{self.new}:{batch_id}'), 'the statement reconciles')
            r4 = s.get(PaymentRequest, self.r4)
            self.assertEqual((r4.status, r4.account_id, r4.version), ('approved', self.new, self.r4_version))
            record = json.loads(s.get(Setting, move_key(self.company, self.old)).value)
            summary = json.loads(s.scalar(select(Audit.detail).where(Audit.action == 'Операции перенесены на другой банк')))
            opening_audit = json.loads(s.scalar(select(Audit.detail).where(Audit.action == 'Изменён счёт / начальный остаток',
                                                                          Audit.entity_id == str(self.new))))
            dated = {int(a.entity_id): json.loads(a.detail) for a in s.scalars(select(Audit).where(
                Audit.action == 'Дата операции исправлена по выписке при переносе'))}
            drafts = [a.entity_id for a in s.scalars(select(Audit).where(Audit.action == 'Удалена банковская выписка'))]
        run = record['runs'][0]
        self.assertEqual({key: run[key] for key in ('link_statement', 'align_target_opening', 'delete_source_drafts', 'links',
                                                    'dates_changed', 'deleted_draft_ids')},
                         {'link_statement': True, 'align_target_opening': True, 'delete_source_drafts': True, 'links': 8,
                          'dates_changed': 4, 'deleted_draft_ids': sorted([self.copy_a, self.copy_b])})
        self.assertEqual(run['opening']['after'], '0.00')
        self.assertEqual((summary['link_statement'], summary['links']['count'], summary['opening_change']['before'],
                          sorted(summary['deleted_draft_ids'])), (True, 8, '15.00', sorted([self.copy_a, self.copy_b])))
        self.assertEqual((opening_audit['before']['opening'], opening_audit['after']['opening'],
                          opening_audit['after']['opening_date']), ('15.00', '0.00', opening_audit['before']['opening_date']))
        self.assertEqual(set(dated), {self.p1, self.p3, self.m2, self.x1}, 'the rows whose day differed from the bank')
        self.assertEqual((dated[self.p3]['old_date'], dated[self.p3]['bank_date']), (str(self.day(2)), str(self.day(4))))
        self.assertEqual(sorted(drafts), sorted([str(self.copy_a), str(self.copy_b)]))
        # The bank figure: the new card holds the statement closing on the check day; the old card keeps its balance.
        self.assertEqual(self.balance_on(self.new, self.day(1)), self.closing)
        for offset in (0, 1, 5):
            self.assertEqual(self.balance_on(self.old, self.day(offset)), 100_000_000)
        # Step (3): nothing of this statement is left for «Закрыть оплаченные»; the request of the new card waits.
        closing = self.closing_paid(self.payer_client())
        self.assertFalse({row['line_id'] for key in ('ready', 'manual', 'blocked') for row in closing[key]}
                         & {line.id for line in lines.values()})
        self.assert_journal_matches_the_ledger()

    def test_unposted_bank_lines_are_posted_once_the_new_opening_matches(self):
        """The import could not post the new card's statement because its opening differed from the bank (15.00 vs 0),
        so the bank's own movements are still unposted. Without them the moved manual payments would take the new card
        below zero: the move posts them by the import rules once the opening matches (before the manual rows arrive, so
        their repeats stay on review and are linked), all or nothing, and the statement reconciles."""
        source = self.real_case(extra_rows=[
            self.move_bank_row(9, self.day(5), 'in', '5000.00', 'PP-400', 'Third Buyer LLC', '301234592', 'Оплата за товар')])
        count = self.ledger_count()
        data, _ = self.import_month(source)
        self.assertEqual(self.ledger_count(), count)
        move = dict(keep_balance=True, link_statement=True, delete_source_drafts=True, check_date=str(self.day(1)),
                    bank_balance=f'{self.closing / 100:.2f}')
        # Without the opening the bank's own income stays unposted: the check sees it pending and the moved rows linked.
        review = self.checked(**move)
        self.assertEqual(review['posted'], [])
        self.assertEqual(review['bank_check']['pending']['count'], 1)
        self.assertIn('bank_check', self.codes(review), 'the new card still holds 15.00 the bank does not show')
        review = self.checked(align_target_opening=True, **move)
        self.assertEqual(review['blockers'], [], review['blockers'])
        self.assertEqual(review['posted'], [{'batch_id': data['id'], 'period_from': str(self.day(5)),
                                             'period_to': str(self.day(1)), 'posted': 1, 'linked': 0, 'debits': 0,
                                             'credits': 1, 'incomes': 1, 'expenses': 0, 'fees': 0, 'interest': 0,
                                             'credit_amount': '5000.00', 'debit_amount': '0.00'}])
        self.assertEqual((review['links']['count'], review['bank_check']['pending']['count'], review['new_expenses'],
                          review['new_incomes']), (8, 0, 0, 1))
        response = self.commit(review['token'], align_target_opening=True, **move)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.ledger_count() - count, 1, 'the buyer\'s payment, posted once; no repeat of a manual row')
        lines = self.statement_lines(data['id'])
        self.assertEqual(lines[9].status, 'auto_income_posted')
        self.assertEqual({lines[n].status for n in range(1, 9)}, {'manual_match', 'income_matched', 'manual_transfer_match'})
        with unit() as s:
            self.assertIsNone(s.get(Setting, f'bsu:{self.company}:{self.new}:{data["id"]}'))
        self.assertEqual(self.balance_on(self.new, self.day(1)), self.closing)

    def test_copies_alone_are_deleted_and_any_other_draft_still_blocks(self):
        source = self.real_case()
        self.import_month(source)
        other, _ = self.batch(self.old, self.day(5), self.day(2), 0, [self.line('in', 1_000, self.day(4))], number=N_OTHER,
                              status='preview')
        move = dict(keep_balance=True, link_statement=True, align_target_opening=True, delete_source_drafts=True,
                    check_date=str(self.day(1)), bank_balance=f'{self.closing / 100:.2f}')
        review = self.checked(**move)
        self.assertEqual(self.codes(review), {'draft_after_cutoff'})
        self.assertIn(f'Черновик выписки № {other} ', review['blockers'][0]['text'])
        self.assertEqual(review['options']['delete_source_drafts']['count'], 2)
        with unit(True) as s:
            s.get(BankStatementBatch, other).status = 'deleted'
        self.run_move(**move)
        with unit() as s:
            self.assertEqual(s.get(BankStatementBatch, self.copy_a).status, 'deleted')

    def test_opening_alignment_is_refused_when_the_new_card_has_history_before_the_cutoff(self):
        source = self.real_case()
        data, _ = self.import_month(source)
        move = dict(keep_balance=True, link_statement=True, delete_source_drafts=True, check_date=str(self.day(1)),
                    bank_balance=f'{self.closing / 100:.2f}', align_target_opening=True)
        self.entry(self.new, 'in', 1_000, self.day(7), category=self.income)
        review = self.checked(**move)
        self.assertEqual(review['options']['align_target_opening']['problem'], 'opening_rows')
        item = next(b for b in review['blockers'] if b['code'] == 'opening_rows')
        # The form shows the refusal itself, also without the tick.
        self.assertEqual(review['options']['align_target_opening']['problem_item'], item)
        plain = self.checked(**{**move, 'align_target_opening': False})
        self.assertEqual(plain['options']['align_target_opening']['problem_item']['text'], item['text'])
        self.assertEqual(item['text'], f'Начальный остаток «Новый банк UZS» не меняется: на новом банке есть операции до '
                                       f'{self.cutoff:%d.%m.%Y}: 1.')
        self.assertFalse(review['can_commit'])
        self.assertIsNone(review['opening_change'])

    def test_ambiguous_pairs_are_listed_and_not_linked(self):
        """Two incomes of the same amount recorded by hand on the same day and two bank credits of that amount on one
        day: neither side has a single best candidate, so nothing of them is linked; they are listed for a person and
        the bank check refuses the move. The unique payment is linked."""
        self.income = self.income_category()
        rid = self.approved_request('600')
        with unit(True) as s:
            s.get(PaymentRequest, rid).approved_at = datetime.combine(self.day(20), datetime.min.time())
        self.hide(self.old)
        pay = self.entry(self.old, 'out', 60_000, self.day(3), request_id=rid, reference='MANUAL-PAY-1')
        with unit(True) as s:
            s.get(PaymentRequest, rid).status = 'paid'
        twins = [self.entry(self.old, 'in', 10_000, self.day(3), category=self.income, reference=ref)
                 for ref in ('MANUAL-A', 'MANUAL-B')]
        batch_id, ids = self.batch(self.new, self.day(5), self.day(1), 100_000, [
            self.line('in', 10_000, self.day(2)), self.line('in', 10_000, self.day(2)), self.line('out', 60_000, self.day(3))],
            number=N_NEW, marker=True)
        with unit(True) as s:
            s.get(Account, self.new).opening = 100_000
        review = self.checked(keep_balance=True, link_statement=True, check_date=str(self.day(1)), bank_balance='600.00')
        links = review['links']
        self.assertEqual([(item['ledger_id'], item['line_id']) for item in links['items']], [(pay, ids[2])])
        self.assertEqual(sorted((item['ledger_id'], item['reason'], item['candidates']) for item in links['unlinked_rows']),
                         sorted((twin, 'ambiguous', 2) for twin in twins))
        self.assertEqual(sorted((item['line_id'], item['candidates']) for item in links['unlinked_lines']),
                         [(ids[0], 2), (ids[1], 2)])
        self.assertEqual(links['manual'], 4)
        self.assertIn('bank_check', self.codes(review))
        self.assertFalse(review['can_commit'])

    def test_a_bank_date_in_another_month_is_refused(self):
        from datetime import date
        self.hide(self.old)
        # Both cards opened in August: the cutoff is 28.08, a manual payment of 30.08 is the bank's debit of 01.09.
        self.cutoff, self.check_day = date(2026, 8, 28), date(2026, 9, 2)
        with unit(True) as s:
            for account_id in (self.old, self.new):
                s.get(Account, account_id).opening_date = date(2026, 8, 20)
            s.get(Account, self.new).opening = 100_000
        late = self.entry(self.old, 'out', 7_000, date(2026, 8, 30), reference='MANUAL-AUG-30')
        batch_id, (line_id,) = self.batch(self.new, self.cutoff, self.check_day, 100_000,
                                          [self.line('out', 7_000, date(2026, 9, 1))], number=N_NEW, marker=True)
        self.stage_user('finance')
        state = self.state()
        review = self.checked(keep_balance=True, link_statement=True, bank_balance='930.00')
        self.assertEqual(self.state(), state)
        item = next(b for b in review['blockers'] if b['code'] == 'link_month')
        self.assertEqual(item['text'], f'Операция № {late} от 30.08.2026 повторяет строку 1 выписки № {batch_id} от '
                                       '01.09.2026, но дата банка в другом месяце: дату операции нужно исправить отдельно '
                                       '(администратор), затем проверьте перенос заново.')
        self.assertEqual([(row['ledger_id'], row['reason']) for row in review['links']['unlinked_rows']], [(late, 'month')])
        self.assertEqual(review['links']['count'], 0)
        self.assertFalse(review['can_commit'])
        refused = self.commit('f' * 64, keep_balance=True, link_statement=True, bank_balance='930.00')
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(self.state(), state)
        with unit() as s:
            self.assertEqual((s.get(Ledger, late).date, s.get(BankStatementLine, line_id).status), (date(2026, 8, 30), 'review'))

    def test_a_signed_check_covers_the_new_ticks(self):
        source = self.real_case()
        self.import_month(source)
        move = dict(keep_balance=True, link_statement=True, align_target_opening=True, delete_source_drafts=True,
                    check_date=str(self.day(1)), bank_balance=f'{self.closing / 100:.2f}')
        review = self.checked(**move)
        self.assertTrue(review['can_commit'])
        state = self.state()
        for flag in ('link_statement', 'align_target_opening', 'delete_source_drafts'):
            refused = self.commit(review['token'], **{**move, flag: False})
            self.assertEqual((refused.status_code, refused.json()['detail']),
                             (409, 'Операции или счета изменились. Проверьте перенос заново.'), flag)
        self.assertEqual(self.state(), state)
        # The same rights as the move: the director and the settlement accountant may run it, an employee may not.
        employee = self.make_user('employee', 'worker_2413')
        self.assertEqual(self.preview(employee, **move).status_code, 403)
        director = self.checked(self.stage_user('director'), **move)
        self.assertTrue(director['can_commit'])

    # ---------------------------------------------------------------- 14. проверка 2.41.3
    MOVE_ALL = dict(keep_balance=True, link_statement=True, align_target_opening=True, delete_source_drafts=True)

    def move_all(self):
        return dict(self.MOVE_ALL, check_date=str(self.day(1)), bank_balance=f'{self.closing / 100:.2f}')

    def named(self, name, kind='cash'):
        with unit() as s:
            return s.scalar(select(Account.id).where(Account.name == name, Account.kind == kind))

    def test_a_transfer_taking_the_bank_date_may_not_take_its_cash_desk_below_zero(self):
        """x1 (old card → cash desk, 200.00) was recorded on day(4); the bank debited it on day(3), and the cash desk
        spent the 200.00 on day(4). With the bank date the cash desk would be −200.00 on day(4): the move is refused by a
        blocker naming the cash desk, nothing changes and the cash desk still accepts postings."""
        from app.services import validate_running_balance
        source = self.real_case()
        cash = self.named('Касса синтетическая')
        self.entry(cash, 'out', 20_000, self.day(4), reference='CASH-SPEND-1')
        self.import_month(source)
        state = self.state()
        review = self.checked(**self.move_all())
        self.assertEqual(self.state(), state)
        self.assertFalse(review['can_commit'])
        item = next(b for b in review['blockers'] if b['code'] == 'running_balance')
        self.assertEqual(item['text'], f'После переноса остаток «Касса синтетическая» на {self.day(4):%d.%m.%Y} станет '
                                       'отрицательным: -200.00 UZS.')
        self.assertEqual(item['items'], [self.x1])
        self.assertEqual(self.commit('f' * 64, **self.move_all()).status_code, 409)
        self.assertEqual(self.state(), state)
        with unit() as s:
            validate_running_balance(s, s.get(Account, cash))
            self.assertEqual(s.get(Ledger, self.x1).date, self.day(4))

    def test_a_transfer_another_bank_already_matched_keeps_its_day(self):
        """x4 (old card → a third bank card, 70.00) is matched by a line of the third card's committed statement on day(3);
        the new bank debited it on day(4). The single row cannot carry both bank dates: the move does not link it on another
        day (the third card's statement keeps reconciling), lists it and the bank check refuses the move."""
        from app.bank_statement_api import _line_data, _posting_summary
        third = self.account('Карта компании', 'bank', 'UZS', '0.00')
        own = {**self.move_bank_row(9, self.day(4), 'out', '70.00', 'PP-609', 'Synthetic owner', OWNER_INN,
                                    'Перевод собственных средств на карту'), 'correspondent_account': N_THIRD}
        source = self.real_case(extra_rows=[own])
        x4 = self.entry(self.old, 'transfer', 7_000, self.day(3), to=third, reference='MANUAL-CARD-4')
        c_batch, (c_line,) = self.batch(third, self.day(5), self.day(1), 0, [
            self.line('in', 7_000, self.day(3), 'manual_transfer_match', ledger=x4)], number=N_THIRD)

        def third_state():
            with unit() as s:
                s.info['company_id'] = self.company
                batch = s.get(BankStatementBatch, c_batch)
                lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == c_batch)))
                summary = _posting_summary(s, batch, lines, s.get(Account, third), [_line_data(l) for l in lines],
                                           scope='result')
                return summary['closing_matches'], summary['pending']['count'], s.get(Ledger, x4).date
        self.assertEqual(third_state(), (True, 0, self.day(3)))
        data, _ = self.import_month(source)
        self.assertEqual(self.statement_lines(data['id'])[9].status, 'review', 'its old-card side is not matched yet')
        review = self.checked(**self.move_all())
        self.assertNotIn(x4, [item['ledger_id'] for item in review['links']['items']])
        self.assertEqual(next(item['reason'] for item in review['links']['unlinked_rows'] if item['ledger_id'] == x4),
                         'no_line')
        self.assertIn('bank_check', self.codes(review))
        self.assertFalse(review['can_commit'])
        self.assertEqual(third_state(), (True, 0, self.day(3)))

    def test_a_transfer_taking_the_bank_date_may_not_break_a_statement_of_its_other_bank(self):
        """x4 (old card → bank B, 70.00) was recorded on day(3); the new bank debited it on day(4). Bank B's committed
        statement for day(6) — day(4) shows no such credit and reconciles. Taking the bank date would put 70.00 into it:
        the move lists B's statement with the others and refuses."""
        bank_b = self.account('Bank B', 'bank', 'UZS', '0.00')
        own = {**self.move_bank_row(9, self.day(4), 'out', '70.00', 'PP-609', 'Synthetic owner', OWNER_INN,
                                    'Перевод собственных средств'), 'correspondent_account': N_THIRD}
        source = self.real_case(extra_rows=[own])
        x4 = self.entry(self.old, 'transfer', 7_000, self.day(3), to=bank_b, reference='MANUAL-B-4')
        b_batch, _ = self.batch(bank_b, self.day(6), self.day(4), 0, [], number=N_THIRD)
        self.import_month(source)
        state = self.state()
        review = self.checked(**self.move_all())
        self.assertEqual(self.state(), state, 'the dry run refreshes bank B and rolls it back')
        self.assertIn((x4, str(self.day(3)), str(self.day(4))),
                      [(item['ledger_id'], item['old_date'], item['new_date']) for item in review['links']['items']])
        item = next(b for b in review['blockers'] if b['code'] == 'reconciliation')
        self.assertEqual(item['text'], f'После переноса выписка № {b_batch} за {self.day(6):%d.%m.%Y} — '
                                       f'{self.day(4):%d.%m.%Y} перестанет сходиться с учётом.')
        statement = next(item for item in review['statements'] if item['id'] == b_batch)
        self.assertEqual((statement['counterpart'], statement['account_id'], statement['before']['complete'],
                          statement['after']['closing_matches']), (True, bank_b, True, False))
        self.assertFalse(review['can_commit'])

    def test_one_manual_income_holds_one_line_and_its_genuine_twin_is_posted(self):
        """One income recorded by hand on the old card (300.00, document PP-501) and two bank credits of 300.00: its repeat
        (PP-501, the same day) and another buyer's payment a day later. The guard holds only the repeat (one to one, the
        move's rule); the other buyer's payment is posted at import, and the move links the rest."""
        self.keep_case()
        with unit(True) as s:
            for line in s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == self.nov_a)):
                s.delete(line)
            s.flush()
            s.delete(s.get(BankStatementBatch, self.nov_a))
            for entry in s.scalars(select(Ledger).where(Ledger.account_id == self.new)):
                s.delete(entry)
        count = self.ledger_count()
        source = {**self.source(N_NEW, self.day(5), self.day(1)), 'opening_balance': '0.00', 'closing_balance': '4670.00',
                  'debit_total': '1050.00', 'credit_total': '5720.00', 'rows': [
                      self.move_bank_row(1, self.day(4), 'in', '5000.00', 'PP-400', 'Buyer LLC', '301234570', 'Оплата за товар'),
                      self.move_bank_row(2, self.day(4), 'out', '600.00', 'PP-601', 'Supplier LLC', '301234567', 'Оплата поставки'),
                      self.move_bank_row(3, self.day(2), 'out', '450.00', 'PP-602', 'Second Supplier LLC', '301234568',
                                         'Оплата поставки'),
                      self.move_bank_row(4, self.day(3), 'in', '300.00', 'PP-501', 'Synthetic LLC', '301234567', 'Оплата за товар'),
                      self.move_bank_row(5, self.day(1), 'in', '120.00', 'PP-502', 'Synthetic LLC', '301234567', 'Оплата за товар'),
                      self.move_bank_row(6, self.day(2), 'in', '300.00', 'PP-777', 'Other Buyer LLC', '301234599',
                                         'Оплата за товар')]}
        data, result = self.import_month(source)
        rows = {r['line']: r for r in data['rows']}
        self.assertEqual({n: rows[n]['status'] for n in rows},
                         {1: 'income_candidate', 2: 'review', 3: 'review', 4: 'review', 5: 'review', 6: 'income_candidate'})
        self.assertIn('уже внесено вручную на «Test bank»', rows[4]['reason'])
        self.assertEqual(result['auto_income'], 2, 'the other buyer\'s payment is posted, the repeat is not')
        self.assertEqual(self.ledger_count() - count, 2)
        check = dict(keep_balance=True, link_statement=True, check_date=str(self.day(1)), bank_balance='4670.00')
        review = self.checked(**check)
        self.assertEqual(review['blockers'], [], review['blockers'])
        self.assertEqual((review['links']['count'], review['links']['manual'], review['links']['released_lines']), (4, 0, []))
        self.assertEqual(self.commit(review['token'], **check).status_code, 200)
        lines = self.statement_lines(data['id'])
        self.assertEqual({n: lines[n].status for n in lines},
                         {1: 'auto_income_posted', 2: 'manual_match', 3: 'manual_match', 4: 'income_matched',
                          5: 'income_matched', 6: 'auto_income_posted'})
        self.assertEqual(self.ledger_count() - count, 2, 'the move creates nothing')

    def test_a_line_held_only_by_a_row_linked_elsewhere_is_released_by_the_move(self):
        """Two credits of 300.00 on the new card were both held (each statement or check holds the line it sees) by one
        income recorded by hand on the old card. The move links the income to its repeat (the same document); the other
        line repeats nothing any more: it is listed apart from «сопоставить вручную», its reason says so, and «Повторная
        проверка выписки» posts it."""
        from app.bank_statement_other_card import IN, RELEASED
        self.income = self.income_category()
        self.hide(self.old)
        m1 = self.entry(self.old, 'in', 30_000, self.day(3), category=self.income, reference='PP-501')
        batch_id, ids = self.batch(self.new, self.day(5), self.day(1), 100_000, [
            self.line('in', 30_000, self.day(3)), self.line('in', 30_000, self.day(2))], number=N_NEW, marker=True)
        held = IN.format(card='Test bank', date=f'{self.day(3):%d.%m.%Y}')
        with unit(True) as s:
            s.get(Account, self.new).opening = 100_000
            first, second = s.get(BankStatementLine, ids[0]), s.get(BankStatementLine, ids[1])
            first.document_number, first.reason = 'PP-501', held
            second.correspondent_name, second.correspondent_inn, second.reason = 'Other Buyer LLC', '301234599', held
        check = dict(keep_balance=True, link_statement=True, check_date=str(self.day(1)), bank_balance='1600.00')
        review = self.checked(**check)
        self.assertEqual(review['blockers'], [], review['blockers'])
        links = review['links']
        self.assertEqual([(item['ledger_id'], item['line_id']) for item in links['items']], [(m1, ids[0])])
        self.assertEqual((links['unlinked_lines'], links['manual']), ([], 0))
        self.assertEqual([(item['line_id'], item['amount']) for item in links['released_lines']], [(ids[1], '300.00')])
        self.assertEqual(links['totals']['released_lines'], 1)
        self.assertEqual(self.commit(review['token'], **check).status_code, 200)
        with unit() as s:
            line = s.get(BankStatementLine, ids[1])
            self.assertEqual((line.status, line.reason, line.ledger_id), ('review', RELEASED, None))
            summary = json.loads(s.scalar(select(Audit.detail).where(Audit.action == 'Операции перенесены на другой банк')))
        self.assertEqual(summary['links']['released_line_ids'], [ids[1]])
        payer = self.payer_client()
        again = self.post(f'/api/bank-statements/{batch_id}/reprocess/preview', {}, *payer)
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(next(row for row in again.json()['rows'] if row['id'] == ids[1])['status'], 'income_candidate')

    def test_a_purpose_naming_a_request_of_this_card_is_not_held_by_another_request_paid_by_hand(self):
        """No move: two live banks of one company. Request X (old card) was paid by hand; request Y of the new card has the
        same payee and amount. A new-card debit naming CF-Y pays Y; a debit naming CF-X stays on review naming the card."""
        with unit(True) as s:
            s.get(Account, self.new).opening = 1_000_000
        x = self.approved_request('600')
        y = self.approved_request('600', account=self.new)
        with unit(True) as s:
            for rid in (x, y):
                s.get(PaymentRequest, rid).approved_at = datetime.combine(self.day(20), datetime.min.time())
        self.entry(self.old, 'out', 60_000, self.day(3), request_id=x, reference='MANUAL-X')
        with unit(True) as s:
            s.get(PaymentRequest, x).status = 'paid'
        source = {**self.source(N_NEW, self.day(5), self.day(1)), 'opening_balance': '10000.00', 'closing_balance': '8800.00',
                  'debit_total': '1200.00', 'credit_total': '0.00', 'rows': [
                      self.move_bank_row(1, self.day(2), 'out', '600.00', 'PP-1', 'Supplier LLC', '301234567',
                                         f'Оплата по заявке {self.row(y)["number"]}'),
                      self.move_bank_row(2, self.day(4), 'out', '600.00', 'PP-2', 'Supplier LLC', '301234567',
                                         f'Оплата по заявке {self.row(x)["number"]}')]}
        data, result = self.import_month(source)
        rows = {r['line']: r for r in data['rows']}
        self.assertEqual(rows[1]['status'], 'auto_pay_candidate', rows[1]['reason'])
        self.assertEqual((rows[2]['status'], rows[2]['reason']), ('review', f'Это списание уже внесено вручную на «Test bank» '
                         f'{self.day(3):%d.%m.%Y} по заявке {self.row(x)["number"]}: строка оставлена на проверке, чтобы не учесть его дважды.'))
        self.assertEqual(result['auto_paid'], 1)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, y).status, 'paid')

    def test_a_reviewed_line_with_a_note_is_no_longer_held(self):
        """An income of the same amount recorded by hand on another card holds a credit of another payer. The accountant's
        explicit review of the line as a receipt, with a note, lifts the hold: «Повторная проверка выписки» posts it."""
        income = self.income_category()
        self.entry(self.old, 'in', 120_000, self.day(3), category=income, reference='MANUAL-IN-B')
        source = {**self.source(N_NEW, self.day(5), self.day(1)), 'opening_balance': '0.00', 'closing_balance': '1200.00',
                  'debit_total': '0.00', 'credit_total': '1200.00', 'rows': [
                      self.move_bank_row(1, self.day(2), 'in', '1200.00', 'PP-777', 'Other Buyer LLC', '301234599',
                                         'Оплата за товар')]}
        data, _ = self.import_month(source)
        line_id = data['rows'][0]['id']
        self.assertEqual(data['rows'][0]['status'], 'review')
        payer = self.payer_client()

        def reprocess():
            response = self.post(f"/api/bank-statements/{data['id']}/reprocess/preview", {}, *payer)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()
        self.assertEqual(reprocess()['rows'][0]['status'], 'review')
        reviewed = payer[0].post(f'/api/bank-statements/lines/{line_id}/review', headers=payer[1], json={
            'classification': 'receipt', 'note': 'Оплата другого покупателя, вручную не вносилась'})
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        preview = reprocess()
        self.assertEqual(preview['rows'][0]['status'], 'income_candidate')
        done = payer[0].post(f"/api/bank-statements/{data['id']}/reprocess/commit", headers=payer[1], json={
            'preview_token': preview['preview_token'], 'confirm': True})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(self.statement_lines(data['id'])[1].status, 'auto_income_posted')

    def test_the_stored_guard_reason_names_no_request_and_fits_the_line(self):
        """The reason a held line keeps names the card, never the request (the history shows it to everyone who sees the
        statement); a long card name is shortened so the reason is never cut."""
        long_name = 'Старый банк синтетический с очень длинным названием карточки 01'
        self.keep_case()
        with unit(True) as s:
            s.get(Account, self.old).name = long_name
            for line in s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == self.nov_a)):
                s.delete(line)
            s.flush()
            s.delete(s.get(BankStatementBatch, self.nov_a))
            for entry in s.scalars(select(Ledger).where(Ledger.account_id == self.new)):
                s.delete(entry)
        source = {**self.source(N_NEW, self.day(5), self.day(1)), 'opening_balance': '0.00', 'closing_balance': '-600.00',
                  'debit_total': '600.00', 'credit_total': '0.00', 'rows': [
                      self.move_bank_row(1, self.day(4), 'out', '600.00', 'PP-601', 'Supplier LLC', '301234567',
                                         'Оплата поставки')]}
        data, _ = self.import_month(source)
        self.assertIn(f'по заявке {self.row(self.r1)["number"]}', data['rows'][0]['reason'], 'the payer sees the request')
        label = long_name[:39] + '…'
        stored = (f'Это списание уже внесено вручную на «{label}» {self.day(3):%d.%m.%Y}: строка оставлена на проверке, '
                  'чтобы не учесть его дважды.')
        self.assertLessEqual(len(stored), 160)
        self.assertEqual(self.statement_lines(data['id'])[1].reason, stored)
        payer = self.payer_client()
        with unit(True) as s:
            user = s.scalar(select(User).where(User.username == 'payer').execution_options(company_unscoped=True))
            s.merge(Setting(key=f'sections:{self.company}:{user.id}',
                            value=json.dumps({'version': 1, 'sections': {'requests': 'hidden'}})))
        for path in (f"/api/bank-statements/{data['id']}", f"/api/bank-statements/history/{data['id']}"):
            response = payer[0].get(path, headers=payer[1])
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['rows'][0]['reason'], stored, path)

    def test_the_signed_check_covers_what_the_alignment_posts(self):
        """With «Привести начальный остаток» the move posts the bank's own lines by the import rules. A receipt planned on
        the new card after the check would change that posting: the old check no longer confirms the move."""
        source = self.real_case(extra_rows=[
            self.move_bank_row(9, self.day(5), 'in', '5000.00', 'PP-400', 'Third Buyer LLC', '301234592', 'Оплата за товар')])
        self.import_month(source)
        review = self.checked(**self.move_all())
        self.assertTrue(review['can_commit'], review['blockers'])
        self.assertEqual((review['posted'][0]['incomes'], review['new_incomes']), (1, 1))
        with unit(True) as s:
            receipt = Receipt(account_id=self.new, category_id=self.income, counterparty='Third Buyer LLC', inn='301234592',
                              amount=500_000, due_date=self.day(5), creator_id=self.admin_id(), status='expected')
            s.add(receipt)
            s.flush()
            receipt_id = receipt.id
        state = self.state()
        refused = self.commit(review['token'], **self.move_all())
        self.assertEqual((refused.status_code, refused.json()['detail']),
                         (409, 'Операции или счета изменились. Проверьте перенос заново.'))
        self.assertEqual(self.state(), state)
        again = self.checked(**self.move_all())
        self.assertNotEqual(again['token'], review['token'])
        done = self.commit(again['token'], **self.move_all())
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()['new_incomes'], done.json()['posted'][0]['credit_amount']), (1, '5000.00'))
        with unit() as s:
            self.assertEqual(s.get(Receipt, receipt_id).status, 'received')

    # ---------------------------------------------------------------- 14. 2.41.5: последний результат
    def test_the_latest_check_and_move_are_kept_for_their_user_only(self):
        """2.41.5: a check or a move that outlives the client's wait still finishes; its user reads the answer back.
        Another user sees nothing, a refusal is kept as a refusal, and an old answer never moves anything by itself."""
        from app import bank_account_move
        bank_account_move._LAST.clear()
        self.scenario()
        finance = self.stage_user('finance')
        director = self.stage_user('director')
        last = lambda client: client[0].get('/api/ledger/bank-move/last', headers=client[1])
        self.assertEqual((last(finance).status_code, last(finance).json()), (200, {'preview': None, 'commit': None}))

        review = self.checked(bank_balance=self.bank)
        kept = last(finance).json()
        self.assertEqual(kept['preview']['reply'], review)
        self.assertEqual(kept['preview']['input'], self.body(bank_balance=self.bank) | {
            'accept_old_statement_breaks': False, 'keep_balance': False, 'link_statement': False,
            'align_target_opening': False, 'delete_source_drafts': False, 'links': []})
        self.assertIsNone(kept['commit'])
        self.assertEqual(last(director).json(), {'preview': None, 'commit': None}, 'another user sees nothing')

        state = self.state()
        refused = self.commit('0' * 64, bank_balance=self.bank)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(self.state(), state)
        self.assertEqual(last(finance).json()['commit']['error'], {'status': 409, 'detail': refused.json()['detail']})
        self.assertNotIn('token', last(finance).json()['commit']['input'])

        done = self.commit(review['token'], bank_balance=self.bank)
        self.assertEqual(done.status_code, 200, done.text)
        kept = last(finance).json()
        self.assertEqual(kept['commit']['reply'], done.json())
        self.assertEqual(kept['preview']['reply']['token'], review['token'])
        again = self.commit(kept['preview']['reply']['token'], bank_balance=self.bank)
        self.assertEqual(again.status_code, 409, 'a kept answer cannot move anything a second time')
        self.assertEqual(last(finance).json()['commit']['error']['detail'], again.json()['detail'], 'the latest attempt')
        records = finance[0].get('/api/ledger/bank-move/records', headers=finance[1]).json()['items']
        self.assertEqual(len(records), 1, 'the move itself stays in the records')

def load_tests(loader, tests, pattern):
    return unittest.TestSuite(BankAccountMoveTests(name) for name in BankAccountMoveTests.__dict__ if name.startswith('test_'))


if __name__ == '__main__':
    unittest.main()
