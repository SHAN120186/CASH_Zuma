"""2.44.0 «На разбор»: a confirmed statement posts every movement; only a doubt of double counting waits (synthetic)."""
import unittest
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import select

from tests.auto_close_switch import manual_tools_only
from tests.test_bank_partial_posting import PartialPostingTests
from app.bank_statement_guard import unreconciled_statements
from app.bank_statement_line_group import payee_inns, pays_inn
from app.bank_statement_models import BankStatementLine
from app.bank_statement_suspense import OWN_OUT, PLAN_NEAR, RELEASE_ACTION, REQUEST, RETURNED, TWIN_OUT
from app.db import Account, Audit, Category, Ledger, PaymentRequest, User, unit
from app.services import account_balance, post_ledger

REASON = 'Перевод оформлен вручную позже выписки'


class SuspenseTests(PartialPostingTests):
    auto_close = False

    def setUp(self):
        super().setUp()
        if not self.auto_close:
            manual_tools_only(self)

    twin = False  # nothing is recorded by hand elsewhere: the unclear debit is only unclear

    def posted(self):
        """The statement with a debit to the company's own INN is confirmed: nothing waits on review."""
        checked = self.partial_preview()
        result = self.confirmed(checked, self.cat)
        self.assertEqual(result.status_code, 200, result.text)
        return checked, result.json()

    def own_line(self, s):
        return s.scalar(select(BankStatementLine).where(BankStatementLine.document_number == 'PENDING-OWN'))

    def to_sort(self):
        result = self.client.get('/api/bank-statements/outgoing-unallocated', headers=self.h)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()['items']

    def release(self, item, reason=REASON, actor=None, confirm=True):
        client, headers = actor or (self.client, self.h)
        return client.post(f"/api/bank-statements/lines/{item['id']}/suspense/release", headers=headers,
                           json={'edit_token': item['edit_token'], 'reason': reason, 'confirm': confirm})

    def test_unclear_debit_is_posted_to_sort_and_the_book_equals_the_bank(self):
        checked = self.partial_preview()
        summary = checked['posting_summary']
        self.assertTrue(checked['full_reconciliation'])
        self.assertEqual(summary['ready'], {'count': 3, 'credit_total': '200.00', 'debit_total': '70.00'})
        self.assertEqual(summary['pending'], {'count': 0, 'credit_total': '0.00', 'debit_total': '0.00'})
        own = checked['rows'][2]
        self.assertEqual((own['status'], own['posting_state'], own['suspense_hint'], own['category_source']),
                         ('outgoing_candidate', 'ready', OWN_OUT, 'unclassified_out'))
        self.assert_hold(0)
        result = self.confirmed(checked, self.cat)
        self.assertEqual(result.status_code, 200, result.text)
        data = result.json()
        self.assertTrue(data['full_reconciliation'])
        self.assertEqual((data['auto_income'], data['auto_fee'], data['auto_outgoing'], data['review']), (1, 1, 1, 0))
        # «На разбор» = everything still in «Не распределено»: the receipt without an article and the unclear debit.
        self.assertEqual(data['suspense'], {'count': 2, 'credit_total': '200.00', 'debit_total': '50.00'})
        self.assertEqual(data['posting_summary']['bank_closing'], data['posting_summary']['ledger_closing'])
        self.assert_hold(0)
        with unit() as s:
            s.info['company_id'] = self.company
            account = s.get(Account, self.acc)
            self.assertEqual(account_balance(s, account), 100013000)  # the bank closing balance, to the tiyin
            self.assertEqual(unreconciled_statements(s, account), [])  # no red notice on the bank card
            line = self.own_line(s)
            entry = s.get(Ledger, line.ledger_id)
            category = s.get(Category, entry.category_id)
            self.assertEqual((line.status, line.reason), ('auto_outgoing_posted', OWN_OUT))
            self.assertEqual((entry.kind, entry.amount, entry.to_account_id, entry.request_id, category.activity),
                             ('out', 5000, None, None, 'unclassified'))
        items = self.to_sort()
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0]['hint'], items[0]['can_release'], items[0]['purpose']),
                         (OWN_OUT, True, 'Synthetic own transfer needs evidence'))
        # A second confirmation or recheck posts nothing twice.
        retry = self.reprocess(checked['id'], self.recheck(checked['id']))
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual((retry.json()['posted'], retry.json()['full_reconciliation']), (0, True))
        with unit() as s:
            self.assertEqual(len(list(s.scalars(select(Ledger)))), 3)

    def test_release_returns_the_line_to_review_and_the_recheck_posts_it_again(self):
        checked, _ = self.posted()
        item = self.to_sort()[0]
        self.assertEqual(self.release(item, confirm=False).status_code, 422)
        self.assertEqual(self.release(item, reason='коротко').status_code, 422)
        self.assertEqual(self.release({**item, 'edit_token': '0' * 64}).status_code, 409)
        result = self.release(item)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['status'], 'review')
        self.assert_hold(5000)  # the debit waits again and is held from the available funds
        with unit() as s:
            s.info['company_id'] = self.company
            account = s.get(Account, self.acc)
            self.assertEqual(account_balance(s, account), 100018000)
            self.assertEqual(len(unreconciled_statements(s, account)), 1)
            line = self.own_line(s)
            self.assertEqual((line.status, line.ledger_id, line.reason), ('review', None, RETURNED))
            cancelled = s.get(Ledger, item['ledger_id'])
            inverse = s.scalar(select(Ledger).where(Ledger.reversal_of == cancelled.id))
            self.assertEqual(cancelled.reference, f'BANK-{line.fingerprint}~R{cancelled.id}')
            self.assertEqual((inverse.kind, inverse.amount, inverse.date), ('in', 5000, cancelled.date))
            audit = s.scalar(select(Audit).where(Audit.action == RELEASE_ACTION, Audit.entity_id == str(line.id)))
            self.assertIn(REASON, audit.detail)
        self.assertEqual(self.to_sort(), [])
        self.assertEqual(self.release(item).status_code, 409)  # nothing to return twice
        # Linked to nothing, the line is posted «На разбор» again: it never stays in limbo.
        again = self.recheck(checked['id'])
        row = next(r for r in again['rows'] if r['document_number'] == 'PENDING-OWN')
        self.assertEqual((row['status'], row['posting_state'], row['suspense_hint']), ('outgoing_candidate', 'ready', OWN_OUT))
        done = self.reprocess(checked['id'], again)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()['posted'], done.json()['full_reconciliation']), (1, True))
        self.assert_hold(0)
        with unit() as s:
            s.info['company_id'] = self.company
            self.assertEqual(account_balance(s, s.get(Account, self.acc)), 100013000)
            line = self.own_line(s)
            self.assertEqual((line.status, line.reason), ('auto_outgoing_posted', OWN_OUT))
            self.assertEqual(s.get(Ledger, line.ledger_id).reference, 'BANK-' + line.fingerprint)

    def test_operation_recorded_by_hand_later_is_linked_after_release_without_a_second_expense(self):
        checked, _ = self.posted()
        day = date.fromisoformat(self.date)
        manual = SimpleNamespace(account_id=self.acc, to_account_id=None, category_id=self.cat,
            kind='out', amount='50.00', date=day, counterparty='Synthetic own uncertain movement',
            reference='PENDING-OWN', note='Synthetic manual record made after the statement',
            request_id=None, request_version=None, receipt_id=None)
        # While the debit lies «На разбор», the same operation by hand would count the money twice: it is refused.
        with unit(True) as s:
            s.info['company_id'] = self.company
            user = s.scalar(select(User).where(User.role == 'admin'))
            with self.assertRaises(HTTPException) as refused:
                post_ledger(s, user, manual)
            self.assertIn('уже учтено выпиской «На разбор»', refused.exception.detail)
        # The way: return the line to review, record the real operation, recheck — the line is linked to it.
        result = self.release(self.to_sort()[0])
        self.assertEqual(result.status_code, 200, result.text)
        with unit(True) as s:
            s.info['company_id'] = self.company
            user = s.scalar(select(User).where(User.role == 'admin'))
            manual_id = post_ledger(s, user, manual).id
        again = self.recheck(checked['id'])
        row = next(r for r in again['rows'] if r['document_number'] == 'PENDING-OWN')
        self.assertEqual((row['status'], row['ledger_id']), ('other_matched_candidate', manual_id))
        done = self.reprocess(checked['id'], again)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()['posted'], done.json()['linked'], done.json()['full_reconciliation']), (0, 1, True))
        with unit() as s:
            s.info['company_id'] = self.company
            account = s.get(Account, self.acc)
            self.assertEqual(account_balance(s, account), 100013000)
            self.assertEqual(unreconciled_statements(s, account), [])
            line = self.own_line(s)
            self.assertEqual((line.status, line.ledger_id), ('other_matched', manual_id))

    def test_sorted_line_and_other_roles_cannot_release(self):
        self.posted()
        item = self.to_sort()[0]
        self.assertEqual(self.release(item, actor=self.requester).status_code, 403)
        anonymous = self.client.post(f"/api/bank-statements/lines/{item['id']}/suspense/release",
                                     json={'edit_token': item['edit_token'], 'reason': REASON, 'confirm': True})
        self.assertIn(anonymous.status_code, (401, 403))
        named = self.client.post(f"/api/bank-statements/lines/{item['id']}/outgoing-category", headers=self.h,
            json={'category_id': self.cat, 'edit_token': item['edit_token'], 'reason': 'Это зарплата сотрудников'})
        self.assertEqual(named.status_code, 200, named.text)
        with unit() as s:
            self.assertEqual(self.own_line(s).reason, '')  # the article answers the hint
        self.assertEqual(self.to_sort(), [])
        self.assertEqual(self.release(item).status_code, 409)
        with unit() as s:
            self.assertEqual(len(list(s.scalars(select(Ledger)))), 3)

    def test_debit_like_an_approved_request_is_posted_to_sort_then_linked_without_a_second_expense(self):
        rid = self.approved()
        with unit(True) as s:
            # The bank paid on another day than planned and named no request number: not an exact match.
            s.get(PaymentRequest, rid).due_date = date.fromisoformat(self.date) + timedelta(days=3)
        response = self.payment_preview(self.statement(), self.cat)
        self.assertEqual(response.status_code, 200, response.text)
        checked = response.json()
        row = next(r for r in checked['rows'] if r['document_number'] == 'PAY001')
        self.assertEqual((row['status'], row['suspense_hint'], row.get('request_id')), ('outgoing_candidate', REQUEST, None))
        done = self.payment_confirmed(checked, self.cat)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertTrue(done.json()['full_reconciliation'])
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'approved')
            self.assertEqual(len(list(s.scalars(select(Ledger)))), 3)
            self.assertEqual(account_balance(s, s.get(Account, self.acc)), 99958000)  # the bank closing balance
        # The fact by hand would count the money twice: it is refused and points at the posted debit.
        cl, h = self.accountant
        fact = cl.post('/api/ledger', headers=h, json={'account_id': self.acc, 'category_id': self.cat, 'kind': 'out',
            'amount': '600', 'date': self.date, 'reference': 'MANUAL-600', 'note': 'Оплата по заявке', 'request_id': rid})
        self.assertEqual(fact.status_code, 409, fact.text)
        self.assertIn('уже учтено выпиской', fact.json()['detail'])
        # «Закрыть оплаченные по выпискам»: one click links the posted debit, the request is paid on the bank date.
        preview = cl.post('/api/bank-statements/request-links/company/preview', headers=h, json={})
        self.assertEqual(preview.status_code, 200, preview.text)
        ready, = preview.json()['ready']
        self.assertEqual((ready['kind'], ready['request_id']), ('link', rid))
        closed = cl.post('/api/bank-statements/request-links/company/commit', headers=h, json={
            'token': preview.json()['token'], 'line_ids': [ready['line_id']], 'pay_line_ids': [], 'pairs': [],
            'reason': 'Оплата банком на другую дату, чем в заявке', 'confirm': True})
        self.assertEqual(closed.status_code, 200, closed.text)
        self.assertEqual((closed.json()['linked'], closed.json()['paid']), (1, 0))
        with unit() as s:
            s.info['company_id'] = self.company
            payment = s.scalar(select(Ledger).where(Ledger.request_id == rid))
            line = s.get(BankStatementLine, ready['line_id'])
            self.assertEqual((s.get(PaymentRequest, rid).status, str(payment.date), payment.amount), ('paid', self.date, 60000))
            self.assertEqual((line.status, line.reason, line.ledger_id), ('manual_paid', '', payment.id))
            self.assertEqual(len(list(s.scalars(select(Ledger)))), 3)  # no second expense
            self.assertEqual(account_balance(s, s.get(Account, self.acc)), 99958000)
            self.assertEqual(unreconciled_statements(s, s.get(Account, self.acc)), [])

    # ---------------------------------------------------------------- found by the independent review of 2.44.0
    def day(self, offset=0):
        return date.fromisoformat(self.date) + timedelta(days=offset)

    def built(self, rows, opening='1000000.00', day_from=None, day_to=None):
        """A synthetic statement of the test bank: rows are dicts(doc, name, inn, purpose, debit, credit, day)."""
        day_from = day_from or self.day(); day_to = day_to or day_from
        text = lambda value: value.strftime('%d.%m.%Y')
        debit = sum(Decimal(row.get('debit') or '0') for row in rows)
        credit = sum(Decimal(row.get('credit') or '0') for row in rows)
        head = f'''<html><body><table>
        <tr><td>Сведения о работе счета c {text(day_from)} по {text(day_to)}</td></tr>
        <tr><td>Cчет: 20200000000000000001 Synthetic Company ИНН: 300000001</td></tr>
        <tr><td>Остаток на начало периода: {Decimal(opening):.2f}</td><td>Остаток на конец периода: {Decimal(opening) + credit - debit:.2f}</td></tr>
        </table><table><tr><th>Дата</th><th>Номер документа</th><th>МФО корресп.</th>
        <th>Счет корреспондента</th><th>Наименование корресп.</th><th>ИНН корреспондента</th>
        <th>Назначение платежа</th><th>Дебет</th><th>Кредит</th></tr>'''
        body = ''.join(f"<tr><td>{text(row.get('day') or day_from)}</td><td>{row['doc']}</td><td>00014</td>"
                       f"<td>{row.get('acc', '20200000000000000002')}</td><td>{row['name']}</td><td>{row.get('inn', '')}</td>"
                       f"<td>{row.get('purpose', 'Synthetic purpose')}</td><td>{row.get('debit', '')}</td><td>{row.get('credit', '')}</td></tr>"
                       for row in rows)
        tail = f'<tr><td>Итоговый оборот</td><td>{debit:.2f}</td><td>{credit:.2f}</td></tr></table></body></html>'
        return (head + body + tail).encode('cp1251')

    def loaded(self, raw, actor=None, commit=True):
        response = self.preview(raw, self.cat, *(actor or ()))
        self.assertEqual(response.status_code, 200, response.text)
        checked = response.json()
        if commit:
            done = self.confirmed(checked, self.cat, *(actor or ()))
            self.assertEqual(done.status_code, 200, done.text)
            checked['result'] = done.json()
        return checked

    def marks(self):
        with unit() as s:
            s.info['company_id'] = self.company
            return len(unreconciled_statements(s, s.get(Account, self.acc)))

    def test_fact_warning_follows_the_selected_order_and_never_guesses_by_amount(self):
        # Multiple payees and one amount. An approved request without an INN can trigger
        # the duplicate guard on any row. Only one document number identifies a single row.
        first, second = self.day(-4), self.day(-2)
        self.loaded(self.built([
            dict(doc='AX-101', name='Other vendor', inn='300000005', debit='600.00', day=first),
            dict(doc='AX-101', name='Another vendor', inn='300000006', debit='600.00', day=self.day(-3)),
            dict(doc='BX-202', name='Supplier', inn='300000002', debit='600.00', day=second),
        ], day_from=first, day_to=second), actor=self.accountant)
        rid = self.approved()
        with unit(True) as s:
            req = s.get(PaymentRequest, rid)
            req.counterparty_inn = ''
            s.flush()
            version = req.version
            lines = list(s.scalars(select(BankStatementLine).order_by(BankStatementLine.date)))
            self.assertEqual([row.status for row in lines], ['auto_outgoing_posted'] * 3)
            earlier, repeated, selected = (row.ledger_id for row in lines)
            balance = account_balance(s, s.get(Account, self.acc))
        cl, h = self.accountant
        preview = cl.get(f'/api/bank-statements/payment-evidence/{rid}', headers=h, params={
            'account_id': self.acc, 'currency': 'UZS', 'fact_date': self.date, 'reference': 'BX-202'})
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual([row['date'] for row in preview.json()['rows']], [str(second)])

        def warning(reference):
            fact = cl.post('/api/ledger', headers=h, json={'account_id': self.acc, 'category_id': self.cat,
                'kind': 'out', 'amount': '600', 'date': self.date, 'reference': reference,
                'note': 'Synthetic payment', 'request_id': rid, 'request_version': version})
            self.assertEqual(fact.status_code, 409, fact.text)
            return fact.json()['detail']

        detail = warning(' BX-202 ')
        self.assertIn('BX-202', detail)
        self.assertIn(f'операция № {selected}', detail)
        self.assertIn(second.strftime('%d.%m.%Y'), detail)
        self.assertNotIn(f'операция № {earlier}', detail)
        self.assertIn('нет ИНН', detail)
        self.assertNotIn('Вернуть на проверку', detail)
        self.assertNotIn('удалите', detail)
        for reference in ('UNKNOWN', 'AX-101'):
            ambiguous = warning(reference)
            self.assertIn('несколько списаний', ambiguous)
            self.assertNotIn('операция №', ambiguous)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest, rid).status, 'approved')
            self.assertEqual([(t.id, t.request_id) for t in s.scalars(select(Ledger).order_by(Ledger.date))],
                             [(earlier, None), (repeated, None), (selected, None)])
            self.assertEqual(account_balance(s, s.get(Account, self.acc)), balance)

    def test_bank_paid_before_the_request_existed_is_matched_after_the_return(self):
        # The bank paid first; the statement posts the debit (nobody can name it yet). The request comes later.
        early = self.day(-2)
        checked = self.loaded(self.built([dict(doc='PAY-EARLY', name='Supplier', inn='300000002', debit='600.00')],
                                         day_from=early), actor=self.accountant)
        self.assertTrue(checked['result']['full_reconciliation'])
        rid = self.approved()  # 600.00 to INN 300000002, approved today
        cl, h = self.accountant
        fact = cl.post('/api/ledger', headers=h, json={'account_id': self.acc, 'category_id': self.cat, 'kind': 'out',
            'amount': '600', 'date': self.date, 'reference': 'MANUAL-600', 'note': 'Оплата по заявке', 'request_id': rid})
        self.assertEqual(fact.status_code, 409, fact.text)
        self.assertIn('раньше утверждения заявки', fact.json()['detail'])
        item, = cl.get('/api/bank-statements/outgoing-unallocated', headers=h).json()['items']
        self.assertEqual(self.release(item, actor=self.accountant).status_code, 200)
        with unit() as s:
            version = s.get(PaymentRequest, rid).version
        matched = cl.post(f"/api/bank-statements/lines/{item['id']}/match", headers=h, json={
            'request_id': rid, 'request_version': version, 'payment_date': str(early), 'confirm': True,
            'note': 'Synthetic: the bank paid before the approval'})
        self.assertEqual(matched.status_code, 200, matched.text)
        with unit() as s:
            s.info['company_id'] = self.company
            payment = s.scalar(select(Ledger).where(Ledger.request_id == rid))
            self.assertEqual((s.get(PaymentRequest, rid).status, payment.date, payment.amount), ('paid', early, 60000))
            self.assertEqual(account_balance(s, s.get(Account, self.acc)), 99940000)  # one expense, the bank balance
            self.assertEqual(s.get(BankStatementLine, item['id']).status, 'manual_paid')
            self.assertEqual(unreconciled_statements(s, s.get(Account, self.acc)), [])

    def test_debit_of_a_request_approved_after_the_bank_date_waits_as_before(self):
        rid = self.approved()  # approved today
        checked = self.loaded(self.built([dict(doc='PAY-EARLY', name='Supplier', inn='300000002', debit='600.00')],
                                         day_from=self.day(-2)), actor=self.accountant)
        self.assertEqual((checked['rows'][0]['status'], checked['result']['auto_outgoing'], checked['result']['review']),
                         ('review', 0, 1))
        with unit() as s:
            self.assertEqual((s.get(PaymentRequest, rid).status, len(list(s.scalars(select(Ledger))))), ('approved', 0))

    def test_line_with_a_repeat_in_another_statement_cannot_be_returned(self):
        own = dict(doc='OWN1', acc='20200000000000000099', name='Synthetic Company', inn='300000001', debit='50.00')
        first, second = self.day(-1), self.day()
        self.assertTrue(self.loaded(self.built([dict(own, day=first)], day_from=first))['result']['full_reconciliation'])
        overlap = self.loaded(self.built([dict(own, day=first), dict(doc='INC2', name='Synthetic Buyer', inn='300000003',
                                                                     credit='200.00', day=second)], day_from=first, day_to=second))
        repeat = next(row for row in overlap['rows'] if row['document_number'] == 'OWN1')
        self.assertEqual(repeat['status'], 'ambiguous_duplicate')
        item = next(i for i in self.to_sort() if i['id'] != repeat['id'])
        self.assertFalse(item['can_release'])
        refused = self.release(item)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertIn('повтор в другой подтверждённой выписке', refused.json()['detail'])
        with unit() as s:
            self.assertEqual(len(list(s.scalars(select(Ledger).where(Ledger.reversal_of.is_not(None))))), 0)

    def test_plain_storno_of_the_automatic_row_returns_the_line_to_review(self):
        checked, _ = self.posted()
        item = self.to_sort()[0]
        storno = self.client.post(f"/api/ledger/{item['ledger_id']}/reverse", headers=self.h,
                                  json={'reason': 'Это не расход, а перевод на свой счёт'})
        self.assertEqual(storno.status_code, 200, storno.text)
        with unit() as s:
            line = self.own_line(s)
            self.assertEqual((line.status, line.ledger_id, line.reason), ('review', None, RETURNED))
            self.assertTrue(s.get(Ledger, item['ledger_id']).reference.endswith(f"~R{item['ledger_id']}"))
        reviews = self.client.get('/api/bank-statements/reviews', headers=self.h).json()['items']
        self.assertEqual([row['document_number'] for row in reviews], ['PENDING-OWN'])
        done = self.reprocess(checked['id'], self.recheck(checked['id']))
        self.assertEqual((done.json()['posted'], done.json()['full_reconciliation']), (1, True))

    def test_recheck_after_a_return_also_settles_the_later_statements(self):
        own = dict(acc='20200000000000000099', name='Synthetic Company', inn='300000001')
        first = self.loaded(self.built([dict(own, doc='OWN1', debit='50.00')], day_from=self.day(-2)))
        self.loaded(self.built([dict(doc='INC2', name='Synthetic Buyer', inn='300000003', credit='200.00')],
                               opening='999950.00', day_from=self.day(-1)))
        self.loaded(self.built([dict(doc='INC3', name='Synthetic Buyer', inn='300000003', credit='300.00')],
                               opening='1000150.00', day_from=self.day()))
        self.assertEqual(self.marks(), 0)
        self.assertEqual(self.release(self.to_sort()[0]).status_code, 200)
        self.assertEqual(self.marks(), 3)  # the book of every later day differs from the bank again
        done = self.reprocess(first['id'], self.recheck(first['id']))
        self.assertEqual((done.json()['posted'], done.json()['full_reconciliation']), (1, True))
        self.assertEqual(self.marks(), 0)

    def test_returned_line_is_posted_again_next_to_a_similar_debit_of_another_day(self):
        own = dict(acc='20200000000000000099', name='Synthetic Company', inn='300000001', debit='50.00')
        checked = self.loaded(self.built([dict(own, doc='OWN1', day=self.day(-1)), dict(own, doc='OWN2', day=self.day())],
                                         day_from=self.day(-1), day_to=self.day()))
        self.assertTrue(checked['result']['full_reconciliation'])
        item = next(i for i in self.to_sort() if i['document_number'] == 'OWN1')
        self.assertEqual(self.release(item).status_code, 200)
        again = self.recheck(checked['id'])
        row = next(r for r in again['rows'] if r['document_number'] == 'OWN1')
        self.assertEqual((row['status'], row['suspense_hint']), ('outgoing_candidate', OWN_OUT))
        done = self.reprocess(checked['id'], again)
        self.assertEqual((done.json()['posted'], done.json()['full_reconciliation']), (1, True))

    def test_own_debit_waits_when_the_same_amount_is_recorded_by_hand_on_a_neighbouring_day(self):
        # The transfer was recorded by hand dated today; the statement of yesterday shows the bank debit.
        with unit(True) as s:
            user = s.scalar(select(User).where(User.username == 'admin'))
            cash = Account(company_id=self.company, name='Synthetic cash desk', kind='cash', currency='UZS',
                           opening=0, opening_date=self.day(-5), created_by=user.id)
            s.add(cash);s.flush()
            s.add(Ledger(account_id=self.acc, to_account_id=cash.id, category_id=None, kind='transfer', amount=5000,
                         date=self.day(), counterparty='', reference='TR-1', note='Synthetic transfer recorded by hand',
                         creator_id=user.id))
        own = dict(doc='TR77', acc='20200000000000000099', name='Synthetic Company', inn='300000001', debit='50.00')
        checked = self.loaded(self.built([own], day_from=self.day(-1)))
        self.assertEqual((checked['rows'][0]['status'], checked['rows'][0]['reason']), ('review', TWIN_OUT))
        self.assertEqual(checked['result']['auto_outgoing'], 0)
        with unit() as s:
            s.info['company_id'] = self.company
            self.assertEqual(account_balance(s, s.get(Account, self.acc)), 99995000)  # one debit of 50.00, not two

    def test_refused_request_payment_is_still_recorded_to_sort(self):
        # The confirming payer is the author of the request: the payment is refused, the bank fact is not lost.
        self.budget('100000')
        created = self.request('600', client=self.accountant[0], headers=self.accountant[1])
        self.assertEqual(created.status_code, 200, created.text)
        rid = created.json()['id']
        with unit(True) as s:
            s.get(PaymentRequest, rid).counterparty_inn = '300000002'
        self.assertEqual(self.approve(rid).status_code, 200)
        response = self.payment_preview(self.statement(), self.cat)
        self.assertEqual(response.status_code, 200, response.text)
        checked = response.json()
        self.assertIn('auto_pay_candidate', [row['status'] for row in checked['rows']])
        done = self.payment_confirmed(checked, self.cat)
        self.assertEqual(done.status_code, 200, done.text)
        data = done.json()
        self.assertEqual((data['auto_paid'], data['auto_outgoing'], data['review'], data['full_reconciliation']), (0, 1, 0, True))
        with unit() as s:
            s.info['company_id'] = self.company
            line = s.scalar(select(BankStatementLine).where(BankStatementLine.document_number == 'PAY001'))
            self.assertEqual((line.status, line.reason, s.get(PaymentRequest, rid).status), ('auto_outgoing_posted', REQUEST, 'approved'))
            self.assertEqual(account_balance(s, s.get(Account, self.acc)), 99958000)
            self.assertIsNotNone(s.scalar(select(Audit.id).where(Audit.entity_id == str(line.id),
                Audit.action == 'Оплата заявки по выписке не проведена: списание учтено «На разбор»')))

    def test_manual_fact_of_a_request_without_inn_is_refused_while_the_debit_is_to_sort(self):
        checked = self.loaded(self.built([dict(doc='PAY-X', name='Foreign Supplier', inn='300000009', debit='600.00')]))
        self.assertTrue(checked['result']['full_reconciliation'])
        self.budget('100000')
        created = self.request('600', client=self.requester[0], headers=self.requester[1])
        rid = created.json()['id']
        with unit(True) as s:
            s.get(PaymentRequest, rid).counterparty_inn = ''
        self.assertEqual(self.approve(rid).status_code, 200)
        cl, h = self.accountant
        fact = cl.post('/api/ledger', headers=h, json={'account_id': self.acc, 'category_id': self.cat, 'kind': 'out',
            'amount': '600', 'date': self.date, 'reference': 'MANUAL-600', 'note': 'Оплата по заявке', 'request_id': rid})
        self.assertEqual(fact.status_code, 409, fact.text)
        self.assertIn('уже учтено выпиской', fact.json()['detail'])
        with unit() as s:
            self.assertEqual(len(list(s.scalars(select(Ledger)))), 1)

    def test_confirmation_posts_what_the_check_showed_when_a_payment_and_a_fee_share_a_document(self):
        rows = [dict(doc='777', name='Synthetic supplier', inn='300000005', purpose='Synthetic goods', debit='75.00'),
                dict(doc='777', name='Synthetic bank fee', inn='300000001', purpose='00011 Погаш. ком. SWIFT - synthetic', debit='20.00')]
        checked = self.loaded(self.built(rows))
        self.assertTrue(checked['full_reconciliation'])
        self.assertEqual((checked['result']['auto_fee'], checked['result']['auto_outgoing'], checked['result']['review'],
                          checked['result']['full_reconciliation']), (1, 1, 0, True))

    def test_statement_confirmed_before_2_44_is_fully_posted_by_the_payers_recheck(self):
        # The production case: a statement confirmed earlier keeps its unclear lines on review; after the update the
        # settlement accountant (no general write right) rechecks it and the book becomes equal to the bank.
        checked = self.partial_preview(actor=self.accountant)
        legacy = self.confirmed(checked, None, *self.accountant, token=False)
        self.assertEqual(legacy.status_code, 200, legacy.text)
        with unit() as s:
            self.assertEqual(len(list(s.scalars(select(Ledger)))), 0)
        self.assert_hold(7000)
        again = self.recheck(checked['id'], actor=self.accountant)
        self.assertEqual([row['posting_state'] for row in again['rows']], ['ready', 'ready', 'ready'])
        self.assertTrue(again['full_reconciliation'])
        done = self.reprocess(checked['id'], again, actor=self.accountant)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()['posted'], done.json()['review'], done.json()['full_reconciliation']), (3, 0, True))
        self.assertEqual(done.json()['suspense'], {'count': 2, 'credit_total': '200.00', 'debit_total': '50.00'})
        self.assert_hold(0)
        with unit() as s:
            s.info['company_id'] = self.company
            account = s.get(Account, self.acc)
            self.assertEqual(account_balance(s, account), 100013000)
            self.assertEqual(unreconciled_statements(s, account), [])
            self.assertEqual({entry.to_account_id for entry in s.scalars(select(Ledger))}, {None})  # never a transfer

    # ---------------------------------------------------------------- found by the second independent pass
    def test_gross_cash_withdrawal_recorded_on_a_neighbouring_day_holds_the_debit(self):
        # «Наличные через банк» is recorded by hand today; the bank debited the gross sum yesterday in ONE line.
        from app.db import CashFunding
        with unit(True) as s:
            s.info['company_id'] = self.company
            bank = s.get(Account, self.acc)
            user = s.scalar(select(User).where(User.username == 'admin'))
            cash = Account(company_id=self.company, name='Synthetic cash', kind='cash', currency='UZS',
                           opening=0, opening_date=bank.opening_date, created_by=user.id)
            transit = Account(company_id=self.company, name='Synthetic transit', kind='transit', currency='UZS',
                              opening=0, opening_date=bank.opening_date, created_by=user.id)
            fee_cat = Category(company_id=self.company, name='Synthetic withdrawal fee', type='outcome', activity='operating')
            s.add_all([cash, transit, fee_cat]);s.flush()
            req = PaymentRequest(creator_id=user.id, last_editor_id=user.id, category_id=self.cat, account_id=cash.id,
                counterparty='Synthetic payee', amount=9900000, due_date=self.day(), purpose='Synthetic cash request',
                status='approved', priority='urgent')
            s.add(req);s.flush()
            funding = CashFunding(company_id=self.company, request_id=req.id, bank_account_id=bank.id,
                cash_account_id=cash.id, transit_account_id=transit.id, gross_amount=10000000, fee_percent='1',
                fee_amount=100000, net_amount=9900000, fee_category_id=fee_cat.id, state='in_transit',
                withdraw_date=self.day(), withdraw_reference='WITHDRAW-001', created_by=user.id)
            s.add(funding);s.flush()
            s.add_all([Ledger(account_id=bank.id, to_account_id=transit.id, kind='transfer', amount=9900000,
                              date=self.day(), reference=f'CF-CASH-{funding.id}-WITHDRAW', creator_id=user.id),
                       Ledger(account_id=bank.id, category_id=fee_cat.id, kind='out', amount=100000,
                              date=self.day(), reference=f'CF-CASH-{funding.id}-FEE', creator_id=user.id)])
        gross = dict(doc='WITHDRAW-001', acc='20200000000000000099', name='Synthetic Company', inn='300000001', debit='100000.00')
        checked = self.loaded(self.built([gross], day_from=self.day(-1)))
        self.assertEqual((checked['rows'][0]['status'], checked['rows'][0]['reason']), ('review', TWIN_OUT))
        self.assertEqual(checked['result']['auto_outgoing'], 0)

    def test_one_operation_by_hand_holds_one_line_and_a_persons_decision_lifts_the_hold(self):
        with unit(True) as s:
            user = s.scalar(select(User).where(User.username == 'admin'))
            cash = Account(company_id=self.company, name='Synthetic cash desk', kind='cash', currency='UZS',
                           opening=0, opening_date=self.day(-9), created_by=user.id)
            s.add(cash);s.flush()
            s.add(Ledger(account_id=self.acc, to_account_id=cash.id, category_id=None, kind='transfer', amount=5000,
                         date=self.day(), counterparty='', reference='TR-1', note='Synthetic transfer recorded by hand',
                         creator_id=user.id))
        own = dict(acc='20200000000000000099', name='Synthetic Company', inn='300000001', debit='50.00')
        rows = [dict(own, doc='OWN1', day=self.day(-3)), dict(own, doc='OWN2', day=self.day(-2)), dict(own, doc='OWN3', day=self.day(-1))]
        checked = self.loaded(self.built(rows, day_from=self.day(-3), day_to=self.day(-1)))
        # Only the nearest line waits for the operation recorded by hand; the other two are posted.
        self.assertEqual([(row['document_number'], row['status']) for row in checked['rows']],
                         [('OWN1', 'outgoing_candidate'), ('OWN2', 'outgoing_candidate'), ('OWN3', 'review')])
        self.assertEqual((checked['result']['auto_outgoing'], checked['result']['review']), (2, 1))
        with unit() as s:
            held = s.scalar(select(BankStatementLine).where(BankStatementLine.document_number == 'OWN3'))
            self.assertEqual(held.reason, TWIN_OUT)  # the real reason is kept for the accountant
            held_id = held.id
        # The accountant says it is another movement: the hold is lifted and the next recheck posts the line.
        reviewed = self.accountant[0].post(f'/api/bank-statements/lines/{held_id}/review', headers=self.accountant[1],
            json={'classification': 'other', 'note': 'Это другое списание, не перевод от сегодняшнего дня'})
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        done = self.reprocess(checked['id'], self.recheck(checked['id']))
        self.assertEqual((done.json()['posted'], done.json()['review']), (1, 0))

    def test_recheck_of_a_confirmed_statement_posts_exactly_what_its_check_showed(self):
        # Three equal own debits wait in a statement confirmed earlier; one operation is recorded by hand later.
        # The recheck holds only the nearest line, and its confirmation posts the other two: the still open lines of
        # the same (already confirmed) statement are not «prior» lines.
        own = dict(acc='20200000000000000099', name='Synthetic Company', inn='300000001', debit='50.00')
        rows = [dict(own, doc='OWN1', day=self.day(-3)), dict(own, doc='OWN2', day=self.day(-2)), dict(own, doc='OWN3', day=self.day(-1))]
        checked = self.partial_preview(self.built(rows, day_from=self.day(-3), day_to=self.day(-1)), actor=self.accountant)
        legacy = self.confirmed(checked, None, *self.accountant, token=False)
        self.assertEqual(legacy.status_code, 200, legacy.text)
        with unit(True) as s:
            user = s.scalar(select(User).where(User.username == 'admin'))
            cash = Account(company_id=self.company, name='Synthetic cash desk', kind='cash', currency='UZS',
                           opening=0, opening_date=self.day(-9), created_by=user.id)
            s.add(cash);s.flush()
            s.add(Ledger(account_id=self.acc, to_account_id=cash.id, category_id=None, kind='transfer', amount=5000,
                         date=self.day(), counterparty='', reference='TR-1', note='Synthetic transfer recorded by hand',
                         creator_id=user.id))
        again = self.recheck(checked['id'], actor=self.accountant)
        self.assertEqual([(row['document_number'], row['posting_state']) for row in again['rows']],
                         [('OWN1', 'ready'), ('OWN2', 'ready'), ('OWN3', 'pending')])
        done = self.reprocess(checked['id'], again, actor=self.accountant)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()['posted'], done.json()['review']), (2, 1))
        with unit() as s:
            self.assertEqual({line.document_number: (line.status, line.reason) for line in s.scalars(select(BankStatementLine))},
                             {'OWN1': ('auto_outgoing_posted', OWN_OUT), 'OWN2': ('auto_outgoing_posted', OWN_OUT),
                              'OWN3': ('review', TWIN_OUT)})
        self.assertEqual(self.recheck(checked['id'], actor=self.accountant)['posting_summary']['ready']['count'], 0)

    def test_early_debit_of_a_regular_payee_is_matched_after_the_return(self):
        # The supplier is paid the same amount regularly. The previous request is paid and proven by its own bank
        # line five days ago; the bank pays the next delivery before its request is approved.
        old = self.approved()
        with unit(True) as s:
            req = s.get(PaymentRequest, old)
            req.approved_at = req.approved_at - timedelta(days=6); req.due_date = self.day(-5)
        pay = dict(name='Supplier', inn='300000002', debit='600.00')
        first = self.loaded(self.built([dict(pay, doc='PAY-OLD')], day_from=self.day(-5)), actor=self.accountant)
        self.assertEqual(first['result']['auto_paid'], 1)
        second = self.loaded(self.built([dict(pay, doc='PAY-NEW')], opening='999400.00', day_from=self.day(-2)),
                             actor=self.accountant)
        self.assertEqual(second['result']['auto_outgoing'], 1)
        new = self.approved()  # approved today, after the bank date
        cl, h = self.accountant
        item, = cl.get('/api/bank-statements/outgoing-unallocated', headers=h).json()['items']
        self.assertEqual(self.release(item, actor=self.accountant).status_code, 200)
        with unit() as s:
            version = s.get(PaymentRequest, new).version
        matched = cl.post(f"/api/bank-statements/lines/{item['id']}/match", headers=h, json={
            'request_id': new, 'request_version': version, 'payment_date': str(self.day(-2)), 'confirm': True,
            'note': 'Synthetic: the bank paid before the approval'})
        self.assertEqual(matched.status_code, 200, matched.text)
        with unit() as s:
            s.info['company_id'] = self.company
            self.assertEqual([s.get(PaymentRequest, key).status for key in (old, new)], ['paid', 'paid'])
            self.assertEqual(account_balance(s, s.get(Account, self.acc)), 99880000)  # two payments, two bank debits
            self.assertEqual(unreconciled_statements(s, s.get(Account, self.acc)), [])

    def test_credit_without_inn_waits_for_a_plan_without_inn_and_the_plan_fact_is_guarded(self):
        from app.db import Receipt
        with unit(True) as s:
            user = s.scalar(select(User).where(User.username == 'admin'))
            income = s.scalar(select(Category.id).where(Category.company_id == self.company, Category.type == 'income'))
            plan = Receipt(account_id=self.acc, category_id=income, counterparty='Synthetic Buyer', inn='', amount=25000,
                           due_date=self.day(), status='expected', creator_id=user.id)
            s.add(plan);s.flush();plan_id = plan.id
        checked = self.loaded(self.built([dict(doc='C1', name='Synthetic Buyer', inn='', credit='250.00')]))
        self.assertEqual((checked['rows'][0]['status'], checked['rows'][0]['reason']), ('review', PLAN_NEAR))
        self.assertEqual(checked['result']['auto_income'], 0)
        # A credit posted «На разбор» before the plan existed: the plan's fact by hand would count it twice.
        with unit(True) as s:
            s.delete(s.get(Receipt, plan_id))
        done = self.reprocess(checked['id'], self.recheck(checked['id']))
        self.assertEqual((done.json()['posted'], done.json()['full_reconciliation']), (1, True))
        with unit(True) as s:
            user = s.scalar(select(User).where(User.username == 'admin'))
            income = s.scalar(select(Category.id).where(Category.company_id == self.company, Category.type == 'income'))
            plan = Receipt(account_id=self.acc, category_id=income, counterparty='Synthetic Buyer', inn='', amount=25000,
                           due_date=self.day(), status='expected', creator_id=user.id)
            s.add(plan);s.flush();plan_id = plan.id;category = plan.category_id
        fact = self.client.post('/api/ledger', headers=self.h, json={'account_id': self.acc, 'category_id': category, 'kind': 'in',
            'amount': '250', 'date': self.date, 'reference': 'PLAN-IN-1', 'note': 'Поступление по плану', 'receipt_id': plan_id})
        self.assertEqual(fact.status_code, 409, fact.text)
        self.assertIn('уже учтено выпиской «На разбор»', fact.json()['detail'])

    def test_manual_operation_of_the_same_day_and_amount_is_refused_while_the_line_is_to_sort(self):
        self.posted()
        fact = self.client.post('/api/ledger', headers=self.h, json={'account_id': self.acc, 'category_id': self.cat, 'kind': 'out',
            'amount': '50', 'date': self.date, 'reference': 'MANUAL-50', 'note': 'Ручной расход на ту же сумму'})
        self.assertEqual(fact.status_code, 409, fact.text)
        self.assertIn('уже учтено выпиской «На разбор»', fact.json()['detail'])
        with unit() as s:
            self.assertEqual(len(list(s.scalars(select(Ledger)))), 3)

    def test_admin_edit_of_the_automatic_row_into_a_transfer_keeps_the_line_accounted(self):
        from app.main import ledger_edit_token
        self.posted()
        item = self.to_sort()[0]
        cash = self.post('/api/accounts', {'name': 'Synthetic cash desk', 'kind': 'cash', 'currency': 'UZS', 'opening': '0',
                                           'opening_date': str(self.day(-5))})
        self.assertEqual(cash.status_code, 200, cash.text)
        with unit() as s:
            entry = s.get(Ledger, item['ledger_id'])
            expected = ledger_edit_token(entry)
            body = {'account_id': entry.account_id, 'to_account_id': cash.json()['id'], 'category_id': None, 'kind': 'transfer',
                    'amount': '50.00', 'date': str(entry.date), 'counterparty': '', 'reference': entry.reference,
                    'note': 'Перевод на свой счёт, исправлено администратором', 'request_id': None, 'receipt_id': None,
                    'expected': expected, 'reason': 'Это перевод в кассу, а не расход'}
        edited = self.client.put(f"/api/ledger/{item['ledger_id']}", headers=self.h, json=body)
        self.assertEqual(edited.status_code, 200, edited.text)
        with unit() as s:
            s.info['company_id'] = self.company
            line = self.own_line(s)
            self.assertEqual((line.status, line.ledger_id, line.reason), ('manual_transfer_match', edited.json()['id'], ''))
            account = s.get(Account, self.acc)
            self.assertEqual(account_balance(s, account), 100013000)  # still the bank balance: one debit
            self.assertEqual(unreconciled_statements(s, account), [])
        self.assertEqual(self.to_sort(), [])

    def test_long_digits_after_cf_never_reach_the_request_query(self):
        row = dict(doc='P1', name='Synthetic supplier', inn='300000005', purpose='Оплата по счёту CF-2026120100123', debit='75.00')
        checked = self.loaded(self.built([row]))
        self.assertEqual((checked['rows'][0]['status'], checked['rows'][0]['reason']),
                         ('review', 'Возможно списание по заявке: требуется проверка.'))

    def test_approved_requests_reservation_does_not_veto_a_bank_debit(self):
        # Almost all money is reserved by an approved request: the debit of the bank is a fact and is still recorded.
        self.budget('200000000')
        response = self.request('999900', client=self.requester[0], headers=self.requester[1])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.approve(response.json()['id']).status_code, 200)
        _, data = self.posted()
        self.assertTrue(data['full_reconciliation'])
        self.assertEqual((data['auto_outgoing'], data['review']), (1, 0))


class TreasuryPayeeTests(unittest.TestCase):
    """A payment through the State Treasury single account pays the INN named in its purpose (owner, 01.12.2026)."""
    def line(self, inn='201122919', account='23402000300100001010', purpose='09510~400110860262667094100079001~300000002~customs'):
        return SimpleNamespace(correspondent_inn=inn, correspondent_account=account, purpose=purpose)

    def test_payee_of_a_treasury_purpose(self):
        self.assertEqual(payee_inns(self.line()), {'201122919', '300000002'})
        self.assertTrue(pays_inn(self.line(), '300000002'))
        self.assertFalse(pays_inn(self.line(), '300000009'))
        self.assertFalse(pays_inn(self.line(), ''))

    def test_placeholder_and_ordinary_lines(self):
        placeholder = self.line(purpose='09510~400110860262667094100079001~000000000~customs')
        self.assertEqual(payee_inns(placeholder), {'201122919'})
        ordinary = self.line(inn='300000005', account='20208000900100001010', purpose='09510~1~300000002~text')
        self.assertEqual(payee_inns(ordinary), {'300000005'})
        self.assertEqual(payee_inns(self.line(inn='', account='', purpose='')), set())


def load_tests(loader, tests, pattern):
    # Only the tests written here: the inherited ones run in their own modules.
    suite = unittest.TestSuite()
    for case in (SuspenseTests, TreasuryPayeeTests):
        suite.addTests(case(name) for name in loader.getTestCaseNames(case) if name in vars(case))
    return suite


if __name__ == '__main__':
    unittest.main()
