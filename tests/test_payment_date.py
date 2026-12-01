"""2.43.0: дата оплаты, которую назначает согласующий (решение владельца 01.12.2026).

Финансовый директор и директор назначают или переносят дату оплаты при утверждении и у утверждённой заявки без нового
согласования; расчётный бухгалтер видит эту дату, а ручной «Факт оплаты» открывается в неё. Списание, которое банк уже
провёл (строка выписки), закрывает заявку и раньше. Все суммы и названия вымышлены, даты относительные.
"""
import json
import unittest
from datetime import date, timedelta

from sqlalchemy import select

import tests.test_site as base
import tests.test_cash_funding as cash_funding
import tests.test_treasury as treasury
from app.db import Audit, PaymentRequest, unit


class PaymentDateTests(treasury.TreasuryTests):
    def setUp(self):
        super().setUp()
        self.today = date.fromisoformat(self.date)
        self.later = self.today + timedelta(days=9)

    def new_request(self, n='600'):
        response = self.post('/api/requests', self.request_body(n))
        self.assertEqual(response.status_code, 200, response.text)
        rid = response.json()['id']
        self.submitted(rid, ('internal', 'contract'))
        self.assertEqual(self.check(rid).status_code, 200)
        return rid

    def decide(self, rid, action, stage='finance', **extra):
        return self.post(f'/api/requests/{rid}/decision', {'action': action, **extra}, *self.stage_user(stage))

    def approve_all(self, rid, note='Утверждаю', **extra):
        """Финансовый директор (с датой, если она дана), затем директор, если он нужен по маршруту."""
        response = self.decide(rid, 'approve', note=note, **extra)
        if response.status_code == 200 and self.row(rid)['status'] == 'pending':
            self.assertEqual(self.row(rid)['approval_stage'], 'director')
            response = self.decide(rid, 'approve', stage='director', note='Подтверждаю')
        return response

    def pay(self, rid, amount='600', day=None):
        return self.ledger(amount, 'out', f'PAY-{rid}', request_id=rid, date=str(day or self.today))

    def stored(self, rid):
        with unit() as s:
            r = s.get(PaymentRequest, rid)
            return r.status, r.due_date, r.pay_from, r.finance_approved_by is not None, r.checked_by is not None

    def view(self, rid, client=None):
        client = client or self.payer_client()
        response = client[0].get(f'/api/requests/{rid}', headers=client[1])
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    # ---------------------------------------------------------------- утверждение
    def test_approval_without_a_date_keeps_everything_as_before(self):
        rid = self.new_request()
        self.assertEqual(self.approve_all(rid).status_code, 200)
        status, due, pay_from, *_ = self.stored(rid)
        self.assertEqual((status, pay_from), ('approved', None))
        row = self.view(rid)
        self.assertEqual((row['pay_from'], row['pay_wait']), (None, None))
        self.assertIn('pay', row['actions'])
        self.assertEqual(self.pay(rid).status_code, 200)

    def test_the_finance_director_approves_with_a_later_date_and_payment_opens_on_it(self):
        rid = self.new_request()
        approved = self.approve_all(rid, note='Оплатить позже', date=str(self.later))
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(self.stored(rid), ('approved', self.later, self.later, True, True))
        row = self.view(rid)
        self.assertEqual((row['status'], row['date'], row['pay_from'], row['pay_wait']),
                         ('approved', str(self.later), str(self.later), str(self.later)))
        self.assertNotIn('pay', row['actions'], 'the pay button is closed until the date')
        self.assertIn('pay_wait', row['actions'], 'the payer is told that only the date closes the payment')
        self.assertNotIn('pay_wait', self.view(rid, self.stage_user('finance'))['actions'], 'not a payer: no mark')
        refused = self.pay(rid)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(refused.json()['detail'], f'Оплата по заявке откроется {self.later:%d.%m.%Y}: эту дату оплаты назначил '
                                                   'согласующий. Перенести её может финансовый директор или директор.')
        self.assertEqual(self.stored(rid)[0], 'approved', 'nothing is returned to approval')
        # On the date the button opens and the payment goes through.
        self.move_clock(self.later)
        row = self.view(rid)
        self.assertEqual((row['pay_wait'], 'pay' in row['actions'], 'pay_wait' in row['actions']), (None, True, False))
        paid = self.pay(rid, day=self.later)
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertEqual(self.stored(rid)[0], 'paid')

    def test_a_past_date_is_refused_at_approval(self):
        rid = self.new_request()
        refused = self.decide(rid, 'approve', note='Утверждаю', date=str(self.today - timedelta(days=1)))
        self.assertEqual((refused.status_code, refused.json()['detail']), (422, 'Дата оплаты не может быть прошедшей.'))
        self.assertEqual(self.stored(rid)[0], 'pending')

    # ---------------------------------------------------------------- перенос у утверждённой заявки
    def test_moving_the_date_of_an_approved_request_needs_no_new_approval(self):
        rid = self.new_request()
        self.assertEqual(self.approve_all(rid).status_code, 200)
        version = self.version_of(rid)
        moved = self.decide(rid, 'reschedule', note='Оплата после поступления выручки', date=str(self.later))
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual(self.stored(rid), ('approved', self.later, self.later, True, True),
                         'the request stays approved with every approval mark')
        self.assertGreater(self.version_of(rid), version)
        self.assertEqual(self.pay(rid).status_code, 409)
        with unit() as s:
            detail = json.loads(s.scalar(select(Audit.detail).where(
                Audit.action == 'Действие по заявке: pay_date', Audit.entity_id == str(rid)).order_by(Audit.id)))
        self.assertEqual((detail['before']['status'], detail['after']['status'], detail['after']['date'],
                          detail['after']['pay_from'], detail['reason']),
                         ('approved', 'approved', str(self.later), str(self.later), 'Оплата после поступления выручки'))
        # The date can be brought back to today: payment opens at once.
        back = self.decide(rid, 'reschedule', note='Платим сегодня, деньги есть', date=str(self.today))
        self.assertEqual(back.status_code, 200, back.text)
        self.assertEqual(self.stored(rid)[:3], ('approved', self.today, self.today))
        self.assertEqual(self.pay(rid).status_code, 200)

    def test_the_director_moves_the_date_too_and_the_reason_is_required(self):
        rid = self.new_request()
        self.assertEqual(self.approve_all(rid).status_code, 200)
        short = self.decide(rid, 'reschedule', stage='director', note='позже', date=str(self.later))
        self.assertEqual(short.status_code, 422, short.text)
        past = self.decide(rid, 'reschedule', stage='director', note='Перенос на прошедший день',
                           date=str(self.today - timedelta(days=1)))
        self.assertEqual((past.status_code, past.json()['detail']), (422, 'Дата оплаты не может быть прошедшей.'))
        moved = self.decide(rid, 'reschedule', stage='director', note='Перенос по решению директора', date=str(self.later))
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual(self.stored(rid)[:3], ('approved', self.later, self.later))

    def test_the_administrator_reschedule_still_returns_the_request_to_approval(self):
        rid = self.new_request()
        self.assertEqual(self.approve_all(rid).status_code, 200)
        far = date.fromisoformat(self.dues['urgent']) + timedelta(days=14)
        moved = self.post(f'/api/requests/{rid}/decision', {'action': 'reschedule', 'note': 'Перенос администратором',
                                                            'date': str(far)})
        if moved.status_code == 200:
            status, due, pay_from, finance, checked = self.stored(rid)
            self.assertEqual((status, due, pay_from, finance, checked), ('pending', far, None, False, True))
        else:
            self.assertIn(moved.status_code, (403, 422), moved.text)

    def test_the_date_survives_a_return_to_the_finance_director_and_a_new_approval(self):
        """The payer returns the request; it is approved again without touching the date: the gate still holds."""
        rid = self.new_request()
        self.assertEqual(self.approve_all(rid, note='Позже', date=str(self.later)).status_code, 200)
        payer = self.payer_client()
        back = self.post(f'/api/requests/{rid}/decision', {'action': 'return_finance', 'note': 'Нужно уточнить реквизиты'}, *payer)
        self.assertEqual(back.status_code, 200, back.text)
        self.assertEqual(self.stored(rid)[:3], ('pending', self.later, self.later))
        self.assertEqual(self.approve_all(rid).status_code, 200)
        self.assertEqual(self.stored(rid)[:3], ('approved', self.later, self.later))
        self.assertEqual(self.pay(rid).status_code, 409, 'the date set by the approver is not lost')

    def test_a_new_date_from_the_author_drops_the_approver_date(self):
        rid = self.new_request()
        self.assertEqual(self.approve_all(rid, note='Позже', date=str(self.later)).status_code, 200)
        returned = self.decide(rid, 'return', note='Нужно уточнить договор поставки')
        self.assertEqual(returned.status_code, 200, returned.text)
        self.assertEqual(self.stored(rid)[:3], ('returned', self.later, self.later))
        body = {**self.request_body('600'), 'status': 'draft', 'reason': 'Автор меняет плановую дату', 'version': self.version_of(rid)}
        edited = self.client.put(f'/api/requests/{rid}', json=body, headers=self.h)
        self.assertEqual(edited.status_code, 200, edited.text)
        status, due, pay_from, *_ = self.stored(rid)
        self.assertEqual((due, pay_from), (date.fromisoformat(self.dues['urgent']), None))

    def test_moving_the_date_of_a_pending_request_leaves_the_approver_able_to_approve(self):
        rid = self.new_request()
        moved = self.decide(rid, 'reschedule', note='Оплата после поступления выручки', date=str(self.later))
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual(self.stored(rid)[:3], ('pending', self.later, self.later))
        finance = self.stage_user('finance')
        self.assertIn('approve', self.view(rid, finance)['actions'], 'moving the date is not an edit of the request')
        self.assertEqual(self.approve_all(rid).status_code, 200)
        self.assertEqual(self.stored(rid)[:3], ('approved', self.later, self.later))
        with unit() as s:
            actions = list(s.scalars(select(Audit.action).where(Audit.entity == 'request', Audit.entity_id == str(rid),
                                                                Audit.action.like('Действие по заявке: %'))))
        self.assertIn('Действие по заявке: pay_date', actions)
        self.assertNotIn('Действие по заявке: reschedule', actions)

    def test_the_author_among_approvers_cannot_move_their_own_request_without_approval(self):
        finance = self.stage_user('finance')
        response = self.post('/api/requests', self.request_body('600'), *finance)
        self.assertEqual(response.status_code, 200, response.text)
        rid = response.json()['id']
        self.submitted(rid, ('internal', 'contract'), finance)
        self.assertEqual(self.approve(rid).status_code, 200)
        if self.row(rid)['status'] != 'approved':
            self.skipTest('the synthetic route does not approve a finance-authored request')
        far = date.fromisoformat(self.dues['urgent']) + timedelta(days=14)
        moved = self.post(f'/api/requests/{rid}/decision', {'action': 'reschedule', 'note': 'Перенос своей заявки', 'date': str(far)},
                          *finance)
        self.assertEqual(moved.status_code, 200, moved.text)
        status, due, pay_from, *_ = self.stored(rid)
        self.assertEqual((status, pay_from), ('pending', None), 'an own request goes back to approval, as before')

    def test_a_move_into_a_month_over_budget_needs_a_new_approval(self):
        rid = self.new_request()
        self.assertEqual(self.approve_all(rid).status_code, 200)
        next_month = (self.today.replace(day=1) + timedelta(days=32)).replace(day=3)
        limit = self.post('/api/budgets', {'category_id': self.cat, 'month': str(next_month)[:7], 'currency': 'UZS', 'amount': '100',
                                           'mode': 'soft', 'reason': 'Синтетический лимит следующего месяца'})
        self.assertEqual(limit.status_code, 200, limit.text)
        refused = self.decide(rid, 'reschedule', note='Перенос на следующий месяц', date=str(next_month))
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertIn('перенос на этот месяц без нового согласования невозможен', refused.json()['detail'])
        self.assertEqual(self.stored(rid)[:3], ('approved', date.fromisoformat(self.dues['urgent']), None))

    def test_a_debit_the_bank_already_made_closes_the_request_before_the_date(self):
        """The date closes the payer's manual fact only: a bank statement line is a fact that already happened."""
        from types import SimpleNamespace
        from app.db import Account, User
        from app.services import post_ledger
        rid = self.new_request()
        self.assertEqual(self.approve_all(rid, note='Позже', date=str(self.later)).status_code, 200)
        self.payer_client()
        with unit(True) as s:
            s.info['company_id'] = self.company
            req = s.get(PaymentRequest, rid)
            payer = s.scalar(select(User).where(User.username == 'payer'))
            op = SimpleNamespace(account_id=req.account_id, to_account_id=None, category_id=req.category_id, kind='out',
                                 amount='600', date=self.today, counterparty=req.counterparty, reference='BANK-SYNTHETIC',
                                 note='Банковская выписка', request_id=rid, request_version=req.version, receipt_id=None)
            from fastapi import HTTPException
            with self.assertRaises(HTTPException) as manual:
                post_ledger(s, payer, op, manual_payment=True)
            self.assertEqual(manual.exception.status_code, 409)
            self.assertIn('Оплата по заявке откроется', manual.exception.detail)
            entry = post_ledger(s, payer, op, bank_statement_fact=True)
            self.assertEqual(entry.request_id, rid)
            self.assertEqual(s.get(PaymentRequest, rid).status, 'paid')
            self.assertIsNotNone(s.get(Account, req.account_id))

    def test_the_request_list_shows_when_payment_opens(self):
        rid = self.new_request()
        self.assertEqual(self.approve_all(rid, note='Позже', date=str(self.later)).status_code, 200)
        payer = self.payer_client()
        rows = payer[0].get('/api/requests', headers=payer[1]).json()
        row = next(item for item in rows if item['id'] == rid)
        self.assertEqual((row['pay_wait'], 'pay' in row['actions']), (str(self.later), False))


class PaymentDateCashTests(PaymentDateTests, cash_funding.CashFundingTests):
    """Наличные через банк: комиссия снятия и её бюджет при переносе даты."""

    def cash_approved(self, same_article=False):
        rid = self.cash_request(submit=False)
        if same_article:
            body = self.request_body('990000', account=self.cash)
            body['cash_funding'] = {'bank_account_id': self.acc, 'gross_amount': '1000000', 'fee_percent': '1',
                                    'fee_category_id': self.cat}
            body.update(status='draft', reason='Комиссия на статье заявки', version=self.version_of(rid))
            edited = self.client.put(f'/api/requests/{rid}', json=body, headers=self.h)
            self.assertEqual(edited.status_code, 200, edited.text)
        self.submitted(rid, ('internal', 'contract'))
        self.assertEqual(self.check(rid).status_code, 200)
        return rid

    def next_month_day(self):
        return (self.today.replace(day=28) + timedelta(days=4)).replace(day=1) + timedelta(days=5)

    def limit(self, month, amount, category):
        response = self.post('/api/budgets', {'category_id': category, 'month': month, 'currency': 'UZS', 'amount': amount,
                                              'mode': 'soft', 'reason': 'Синтетический лимит следующего месяца'})
        self.assertEqual(response.status_code, 200, response.text)

    def funding(self, rid):
        from app.db import CashFunding
        with unit() as s:
            f = s.scalar(select(CashFunding).where(CashFunding.request_id == rid))
            r = s.get(PaymentRequest, rid)
            return r.status, r.due_date, r.pay_from, r.approved_overrun, f.approved_fee_month, f.approved_fee_overrun

    def test_a_move_into_a_month_over_the_fee_budget_needs_a_new_approval(self):
        """The withdrawal fee has its own article: nobody accepted its overrun in the new month either."""
        for same_article in (False, True):
            rid = self.cash_approved(same_article)
            day = self.next_month_day()
            # The request fits the month exactly where it shares the article; only the fee does not.
            self.limit(str(day)[:7], '990000' if same_article else '100', self.cat if same_article else self.fee_cat)
            self.assertEqual(self.approve_all(rid).status_code, 200)
            before = self.funding(rid)
            refused = self.decide(rid, 'reschedule', note='Перенос на следующий месяц', date=str(day))
            self.assertEqual(refused.status_code, 409, (same_article, refused.text))
            self.assertIn('перенос на этот месяц без нового согласования невозможен', refused.json()['detail'])
            self.assertEqual(self.funding(rid), before, 'nothing changes: no overrun is accepted by the move')

    def test_the_cash_withdrawal_waits_for_the_date_too(self):
        rid = self.cash_approved()
        self.assertEqual(self.approve_all(rid, note='Позже', date=str(self.later)).status_code, 200)
        row = self.view(rid)
        self.assertNotIn('cash_withdraw', row['actions'])
        self.assertEqual(row['pay_wait'], str(self.later))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([*(PaymentDateTests(name) for name in PaymentDateTests.__dict__ if name.startswith('test_')),
                               *(PaymentDateCashTests(name) for name in PaymentDateCashTests.__dict__
                                 if name.startswith('test_'))])


def tearDownModule():
    base.tearDownModule()


if __name__ == '__main__':
    unittest.main()
