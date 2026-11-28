"""Синтетическое казначейство: корпоративная карта, конвертация через блочный счёт и частичная оплата."""
import unittest
from datetime import date, timedelta

from sqlalchemy import func, select

import tests.test_site as base
from app.db import Account, Category, Ledger, PaymentRequest, unit
from app.services import account_balance, today
from app.treasury_models import CardPayment, CurrencyConversion, PaymentSplit


class TreasuryTests(base.SiteTests):
    # ---------------------------------------------------------------- helpers
    def account(self, name, kind, currency, opening):
        response = self.post('/api/accounts', {'name': name, 'kind': kind, 'currency': currency, 'opening': opening,
                                               'opening_date': str(today() - timedelta(days=10))})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    def fee_category(self, name='Комиссия за оплату корп. картой'):
        response = self.post('/api/categories', {'name': name, 'type': 'outcome', 'activity': 'operating'})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    def balance(self, account_id):
        with unit() as s:
            return account_balance(s, s.get(Account, account_id))

    def payer_client(self):
        if not hasattr(self, 'payer'):
            self.payer = self.make_user('accountant', 'payer')
        return self.payer

    def controller_client(self):
        # Сверку отмечает другой сотрудник бухгалтерии, не тот, кто провёл оплату.
        if not hasattr(self, 'controller'):
            self.controller = self.make_user('accountant', 'controller')
        return self.controller

    def treasury(self, rid, client=None):
        client = client or (self.client, self.h)
        response = client[0].get(f'/api/treasury/requests/{rid}', headers=client[1])
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def approved(self, rid, docs=('internal',)):
        for kind in docs:
            self.assertEqual(self.upload(rid, kind).status_code, 200)
        response = self.post(f'/api/requests/{rid}/decision', {'action': 'submit'})
        self.assertEqual(response.status_code, 200, response.text)
        response = self.approve(rid)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.row(rid)['status'], 'approved')

    def card_request(self, n='1000000', fee_percent='1', opening='5000000.00', submit=True):
        if not hasattr(self, 'card'):
            self.card = self.account('Корп. карта Humo •• 4417', 'card', 'UZS', opening)
            self.card_fee = self.fee_category()
        body = self.request_body(n, purpose='Оплата хостинга корпоративной картой', account=self.card)
        body['card'] = {'fee_percent': fee_percent, 'fee_category_id': self.card_fee}
        response = self.post('/api/requests', body)
        self.assertEqual(response.status_code, 200, response.text)
        rid = response.json()['id']
        if submit:
            self.approved(rid)
        return rid

    def card_pay(self, rid, fee=None, client=None, reference='SLIP-1', note=''):
        view = self.treasury(rid)['card']
        payload = {'version': view['version'], 'request_version': self.version_of(rid), 'date': self.date,
                   'reference': reference, 'fee_amount': fee if fee is not None else view['fee_amount'], 'note': note}
        return self.post(f'/api/treasury/requests/{rid}/card-pay', payload, *(client or self.payer_client()))

    def fx_setup(self):
        self.uzs = self.account('Сумовой расчётный счёт', 'bank', 'UZS', '200000000.00')
        self.usd = self.account('Валютный счёт USD', 'bank', 'USD', '0.00')
        self.fx_fee = self.fee_category('Комиссия банка за конвертацию')

    def fx_request(self, n='10000'):
        body = self.request_body(n, purpose='Оплата инвойса INV-77 нерезиденту', account=self.usd, counterparty='Supplier GmbH')
        response = self.post('/api/requests', body)
        self.assertEqual(response.status_code, 200, response.text)
        rid = response.json()['id']
        self.approved(rid, ('internal', 'contract'))
        return rid

    def plan(self, rid, amount='10000', rate='12850.50', fee='0.5'):
        response = self.post(f'/api/treasury/requests/{rid}/conversions', {
            'request_version': self.version_of(rid), 'source_account_id': self.uzs, 'amount': amount, 'rate': rate,
            'fee_percent': fee, 'fee_category_id': self.fx_fee})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['fx']['conversions'][-1]

    def step(self, conversion, action, client=None, **body):
        payload = {'version': conversion['version'], 'date': self.date, 'reference': body.pop('reference', 'DOC-' + action), **body}
        return self.post(f"/api/treasury/conversions/{conversion['id']}/{action}", payload, *(client or self.payer_client()))

    # ---------------------------------------------------------------- iteration 1
    def test_card_payment_posts_amount_and_fee_and_reduces_balance(self):
        rid = self.card_request()
        view = self.treasury(rid)
        self.assertEqual(view['kind'], 'card')
        card = view['card']
        self.assertEqual((card['balance_on_save'], card['fee_amount'], card['total']), ('5000000.00', '10000.00', '1010000.00'))
        self.assertEqual(self.row(rid)['required_documents'], ['internal'])
        payer = self.payer_client()
        actions = payer[0].get(f'/api/requests/{rid}', headers=payer[1]).json()['actions']
        self.assertIn('card_pay', actions)
        self.assertNotIn('pay', actions)
        generic = self.ledger('1000000', 'out', 'GENERIC', request_id=rid, account_id=self.card)
        self.assertEqual(generic.status_code, 409, generic.text)
        self.assertIn('корпоративной картой', generic.json()['detail'])
        paid = self.card_pay(rid)
        self.assertEqual(paid.status_code, 200, paid.text)
        card = paid.json()['card']
        self.assertEqual((card['state'], card['control_status']), ('paid', 'to_check'))
        self.assertEqual((card['balance_before'], card['balance_after']), ('5000000.00', '3990000.00'))
        self.assertEqual(self.row(rid)['status'], 'paid')
        self.assertEqual(self.balance(self.card), 399000000)
        with unit() as s:
            entries = list(s.scalars(select(Ledger).where(Ledger.account_id == self.card).order_by(Ledger.id)))
            self.assertEqual([(e.kind, e.amount, e.category_id, e.request_id) for e in entries],
                             [('out', 100000000, self.cat, rid), ('out', 1000000, self.card_fee, None)])
            fee_id = entries[1].id
        again = self.card_pay(rid, reference='SLIP-2')
        self.assertEqual(again.status_code, 409, again.text)
        reverse = self.post(f'/api/ledger/{fee_id}/reverse', {'reason': 'Попытка отдельного сторно комиссии'})
        self.assertEqual(reverse.status_code, 409, reverse.text)
        register = payer[0].get('/api/treasury/card-control', headers=payer[1]).json()
        self.assertEqual(register['counts']['to_check'], 1)
        row = register['items'][0]
        self.assertEqual((row['number'], row['fee'], row['total']), (f'CF-{rid:05d}', '10000.00', '1010000.00'))
        self.assertEqual((row['can_control'], row['paid_by_you']), (False, True))
        own = self.post(f"/api/treasury/card-control/{row['id']}", {'version': row['version'], 'status': 'verified',
                        'statement_checked': True, 'documents_checked': True}, *payer)
        self.assertEqual(own.status_code, 403, own.text)
        controller = self.controller_client()
        row = controller[0].get('/api/treasury/card-control', headers=controller[1]).json()['items'][0]
        self.assertEqual((row['can_control'], row['paid_by_you']), (True, False))
        early = self.post(f"/api/treasury/card-control/{row['id']}", {'version': row['version'], 'status': 'verified'}, *controller)
        self.assertEqual(early.status_code, 422, early.text)
        done = self.post(f"/api/treasury/card-control/{row['id']}", {'version': row['version'], 'status': 'verified',
                         'statement_checked': True, 'documents_checked': True, 'note': 'Сверено с выпиской'}, *controller)
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(done.json()['control_status'], 'verified')
        report = self.client.get('/api/treasury/report', headers=self.h).json()
        line = next(x for x in report['cards'] if x['account_id'] == self.card)
        self.assertEqual((line['opening'], line['spent'], line['fees'], line['closing'], line['balanced']),
                         ('5000000.00', '1000000.00', '10000.00', '3990000.00', True))
        self.assertEqual(line['control']['verified'], 1)

    def test_card_overdraft_is_blocked_until_top_up(self):
        rid = self.card_request(n='99500', opening='100000.00')
        check = self.client.get('/api/treasury/card-balance', headers=self.h,
                                params={'account_id': self.card, 'amount': '99500', 'fee_percent': '1', 'request_id': rid}).json()
        self.assertEqual((check['enough'], check['shortage']), (False, '495.00'))
        denied = self.card_pay(rid)
        self.assertEqual(denied.status_code, 409, denied.text)
        self.assertIn('Недостаточно средств на корпоративной карте', denied.json()['detail'])
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger).where(Ledger.account_id == self.card)), 0)
        top_up = self.post('/api/ledger', {'account_id': self.acc, 'to_account_id': self.card, 'kind': 'transfer', 'amount': '1000',
                                           'date': self.date, 'reference': 'TOPUP-1', 'note': 'Пополнение корпоративной карты'})
        self.assertEqual(top_up.status_code, 200, top_up.text)
        paid = self.card_pay(rid)
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertEqual(self.balance(self.card), 10000000 + 100000 - 9950000 - 99500)

    def test_card_fee_needs_category_and_changed_fee_needs_reason(self):
        self.card = self.account('Корп. карта Uzcard', 'card', 'UZS', '1000000.00')
        self.card_fee = self.fee_category()
        body = self.request_body('1000', account=self.card)
        body['card'] = {'fee_percent': '2'}
        missing = self.post('/api/requests', body)
        self.assertEqual(missing.status_code, 422, missing.text)
        body['card'] = {'fee_percent': '2', 'fee_category_id': self.cat_conversion_guard()}
        system = self.post('/api/requests', body)
        self.assertEqual(system.status_code, 422, system.text)
        rid = self.card_request(n='1000', fee_percent='2', opening='1000000.00')
        changed = self.card_pay(rid, fee='25')
        self.assertEqual(changed.status_code, 422, changed.text)
        paid = self.card_pay(rid, fee='25', note='Банк удержал комиссию по тарифу 2,5%')
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertEqual(paid.json()['card']['actual_fee'], '25.00')

    def cat_conversion_guard(self):
        with unit(True) as s:
            category = Category(company_id=self.company, name='Служебная проверка конвертации', type='outcome', activity='conversion')
            s.add(category)
            s.flush()
            return category.id

    def test_closing_documents_after_card_payment_keep_approvals(self):
        rid = self.card_request()
        self.assertEqual(self.card_pay(rid).status_code, 200)
        before = self.row(rid)
        author = self.upload(rid, 'other', name='receipt.pdf')
        self.assertEqual(author.status_code, 200, author.text)
        self.assertEqual((author.json()['approval_reset'], author.json()['status']), (False, 'paid'))
        after = self.row(rid)
        self.assertEqual((after['status'], after['last_editor_id'], after['checked_by'], after['approved_by']),
                         ('paid', before['last_editor_id'], before['checked_by'], before['approved_by']))
        self.assertGreater(after['version'], before['version'])
        required = self.upload(rid, 'internal', name='indent.pdf')
        self.assertEqual(required.status_code, 409, required.text)
        payer = self.payer_client()
        self.assertIn('documents', payer[0].get(f'/api/requests/{rid}', headers=payer[1]).json()['actions'])
        accountant = self.upload(rid, 'other', client=payer[0], headers=payer[1], name='act.pdf')
        self.assertEqual(accountant.status_code, 200, accountant.text)
        history = [h['action'] for h in self.client.get(f'/api/requests/{rid}', headers=self.h).json()['history']]
        self.assertIn('Добавлен закрывающий документ', history)
        controller = self.controller_client()
        row = controller[0].get('/api/treasury/card-control', headers=controller[1]).json()['items'][0]
        self.assertEqual(row['documents'], 3)
        done = self.post(f"/api/treasury/card-control/{row['id']}", {'version': row['version'], 'status': 'verified',
                         'statement_checked': True, 'documents_checked': True}, *controller)
        self.assertEqual(done.status_code, 200, done.text)
        frozen = self.upload(rid, 'other', name='late.pdf')
        self.assertEqual(frozen.status_code, 409, frozen.text)

    def test_one_bank_document_credits_only_one_conversion(self):
        self.fx_setup()
        first_rid = self.fx_request('1000')
        second_rid = self.fx_request('2000')
        first = self.step(self.plan(first_rid, amount='1000', rate='12800', fee='0'), 'block', reference='PP-A').json()['fx']['conversions'][0]
        second = self.step(self.plan(second_rid, amount='2000', rate='12800', fee='0'), 'block', reference='PP-B').json()['fx']['conversions'][0]
        credited = self.step(first, 'credit', reference='KV-SAME', amount='1000', rate='12800', fee='0')
        self.assertEqual(credited.status_code, 200, credited.text)
        repeated = self.step(second, 'credit', reference='KV-SAME', amount='2000', rate='12800', fee='0')
        self.assertEqual(repeated.status_code, 409, repeated.text)
        self.assertEqual(self.balance(self.usd), 100000)
        reused_block = self.step(self.plan(second_rid, amount='10', rate='12800', fee='0'), 'block', reference='PP-A')
        self.assertEqual(reused_block.status_code, 409, reused_block.text)

    def test_card_payment_cancel_restores_balance_and_request(self):
        rid = self.card_request()
        self.assertEqual(self.card_pay(rid).status_code, 200)
        view = self.treasury(rid)['card']
        # A paid card request is not soft-deleted: the payment is cancelled in the card first.
        removed = self.post(f'/api/requests/{rid}/delete', {'version': self.version_of(rid), 'reason': 'Удаляем оплаченную заявку'})
        self.assertEqual(removed.status_code, 409, removed.text)
        # Supporting documents stay after the card payment: closing documents are only added.
        with unit() as s:
            from app.db import RequestDocument
            doc_id = s.scalar(select(RequestDocument.id).where(RequestDocument.request_id == rid))
        kept = self.post(f'/api/request-documents/{doc_id}/remove', {'version': self.version_of(rid), 'reason': 'Убираем основание заявки'})
        self.assertEqual(kept.status_code, 409, kept.text)
        denied = self.post(f'/api/treasury/requests/{rid}/card-cancel', {'version': view['version'], 'reason': 'Ошибочно учтённая оплата картой'},
                           *self.payer_client())
        self.assertEqual(denied.status_code, 403, denied.text)
        cancelled = self.post(f'/api/treasury/requests/{rid}/card-cancel', {'version': view['version'], 'reason': 'Ошибочно учтённая оплата картой'},
                              *self.stage_user('finance'))
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()['card']['state'], 'planned')
        self.assertEqual(self.row(rid)['status'], 'approved')
        self.assertEqual(self.balance(self.card), 500000000)
        # The real slip number is reused after the cancellation; the journal keeps it unique with a suffix.
        again = self.card_pay(rid)
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()['card']['paid_reference'], 'SLIP-1')
        with unit() as s:
            plan = s.scalar(select(CardPayment).where(CardPayment.request_id == rid))
            self.assertEqual(s.get(Ledger, plan.payment_ledger_id).reference, 'SLIP-1/2')

    def test_checker_may_pay_card_and_conversion_steps_need_independent_accountant(self):
        # As in the bank channel, the checking accountant may pay a card request.
        rid = self.card_request()
        checker = self.stage_user('check')
        self.assertTrue(self.treasury(rid, checker)['card']['can_pay'])
        self.assertEqual(self.card_pay(rid, client=checker).status_code, 200)
        # A request authored by a settlement accountant: the author does not confirm bank steps of its conversion.
        self.fx_setup()
        author = self.payer_client()
        body = self.request_body('1000', purpose='Оплата инвойса INV-90 нерезиденту', account=self.usd, counterparty='Supplier GmbH')
        response = self.post('/api/requests', body, *author)
        self.assertEqual(response.status_code, 200, response.text)
        fx_rid = response.json()['id']
        for kind in ('internal', 'contract'):
            self.assertEqual(self.upload(fx_rid, kind, client=author[0], headers=author[1]).status_code, 200)
        self.assertEqual(self.post(f'/api/requests/{fx_rid}/decision', {'action': 'submit'}, *author).status_code, 200)
        self.assertEqual(self.approve(fx_rid).status_code, 200)
        version = self.version_of(fx_rid)
        conversion = self.plan(fx_rid, amount='1000', rate='12800', fee='0')
        # Planning moves the request version, so a replayed plan form is refused.
        self.assertGreater(self.version_of(fx_rid), version)
        replay = self.post(f'/api/treasury/requests/{fx_rid}/conversions', {
            'request_version': version, 'source_account_id': self.uzs, 'amount': '1000', 'rate': '12800',
            'fee_percent': '0', 'fee_category_id': self.fx_fee})
        self.assertEqual(replay.status_code, 409, replay.text)
        self.assertFalse(self.treasury(fx_rid, author)['fx']['conversions'][0]['can_block'])
        own = self.step(conversion, 'block', client=author, reference='PP-OWN')
        self.assertEqual(own.status_code, 403, own.text)
        self.assertTrue(self.treasury(fx_rid, checker)['fx']['conversions'][0]['can_block'])
        blocked = self.step(conversion, 'block', client=checker, reference='PP-OWN')
        self.assertEqual(blocked.status_code, 200, blocked.text)
        # Planned amount differs from the transfer: an explanation is required.
        second = self.plan(fx_rid, amount='10', rate='12800', fee='0')
        odd = self.step(second, 'block', client=checker, reference='PP-ODD', amount='200000')
        self.assertEqual(odd.status_code, 422, odd.text)

    def test_fx_card_hides_account_figures_from_requester(self):
        self.fx_setup()
        employee = self.make_user('employee', 'requester')
        body = self.request_body('1200', purpose='Оплата подписки нерезиденту', account=self.usd, counterparty='Supplier GmbH')
        response = self.post('/api/requests', body, *employee)
        self.assertEqual(response.status_code, 200, response.text)
        fx = self.treasury(response.json()['id'], employee)['fx']
        self.assertTrue(fx['restricted'])
        self.assertEqual((fx['account']['balance'], fx['account']['free'], fx['need_to_convert'], fx['max_payment']), (None, None, None, None))
        self.assertEqual(fx['conversions'], [])
        self.assertEqual(fx['requested'], '1200.00')
        self.assertFalse(self.treasury(response.json()['id'])['fx']['restricted'])

    def test_need_to_convert_counts_currency_spent_on_another_request(self):
        self.fx_setup()
        first = self.fx_request('10000')
        conversion = self.plan(first, amount='10000', rate='12800', fee='0')
        conversion = self.step(conversion, 'block').json()['fx']['conversions'][0]
        credited = self.step(conversion, 'credit', amount='10000', rate='12800', fee='0', reference='SWIFT-IN')
        self.assertEqual(credited.status_code, 200, credited.text)
        second = self.fx_request('3000')
        payer = self.payer_client()
        paid = self.post(f'/api/treasury/requests/{second}/supplier-pay', {'request_version': self.version_of(second), 'amount': '3000',
                         'date': self.date, 'reference': 'SWIFT-B'}, *payer)
        self.assertEqual(paid.status_code, 200, paid.text)
        fx = self.treasury(first)['fx']
        # 10 000 USD were bought for the first request, 3 000 USD of them paid the second one.
        self.assertEqual((fx['earmarked'], fx['earmarked_spent'], fx['need_to_convert']), ('7000.00', '3000.00', '3000.00'))
        # Conversion legs are an exchange between own accounts: not income or expense on the overview.
        dashboard = self.client.get('/api/dashboard?currency=USD', headers=self.h).json()
        self.assertEqual(dashboard['fact_in'], '0.00')
        with unit() as s:
            category_id = s.scalar(select(Category.id).where(Category.activity == 'conversion', Category.type == 'income'))
        renamed = self.client.put(f'/api/categories/{category_id}', json={'name': 'Покупка валюты', 'type': 'income', 'activity': 'operating'},
                                  headers=self.h)
        self.assertEqual(renamed.status_code, 409, renamed.text)

    def test_card_draft_can_be_closed_and_its_plan_removed(self):
        rid = self.card_request(submit=False)
        closed = self.post(f'/api/requests/{rid}/decision', {'action': 'close', 'note': 'Оплата больше не требуется'})
        self.assertEqual(closed.status_code, 200, closed.text)
        with unit() as s:
            self.assertIsNone(s.get(PaymentRequest, rid))
            self.assertEqual(s.scalar(select(func.count()).select_from(CardPayment)), 0)

    # ---------------------------------------------------------------- iteration 2
    def test_usd_request_full_cycle_with_partial_payment_and_leftovers(self):
        self.fx_setup()
        rid = self.fx_request('10000')
        view = self.treasury(rid)['fx']
        self.assertEqual((view['payment_status'], view['need_to_convert']), ('unpaid', '10000.00'))
        conversion = self.plan(rid, rate='12\u00a0850,50')
        self.assertEqual((conversion['planned_uzs'], conversion['planned_fee'], conversion['block_amount']),
                         ('128505000.00', '642525.00', '129147525.00'))
        early = self.step(conversion, 'credit', amount='10000', rate='12850.50')
        self.assertEqual(early.status_code, 409, early.text)
        blocked = self.step(conversion, 'block', reference='PP-101')
        self.assertEqual(blocked.status_code, 200, blocked.text)
        conversion = blocked.json()['fx']['conversions'][0]
        self.assertEqual(conversion['state'], 'blocked')
        self.assertEqual(self.balance(self.uzs), 20000000000 - 12914752500)
        with unit() as s:
            block = s.scalar(select(Account).where(Account.kind == 'block'))
            self.assertEqual((block.currency, account_balance(s, block)), ('UZS', 12914752500))
            block_id = block.id
        dashboard = self.client.get('/api/dashboard?currency=UZS', headers=self.h).json()
        self.assertEqual(dashboard['in_transit_balance'], '129147525.00')
        credited = self.step(conversion, 'credit', reference='FX-DEAL-7', amount='10050', rate='12\u202f780', fee='642000')
        self.assertEqual(credited.status_code, 200, credited.text)
        fx = credited.json()['fx']
        conversion = fx['conversions'][0]
        self.assertEqual((conversion['state'], conversion['sold_uzs'], conversion['credited_amount'], conversion['leftover_uzs']),
                         ('credited', '128439000.00', '10050.00', '66525.00'))
        self.assertEqual(conversion['effective_rate'], '12780.00')
        self.assertEqual(self.balance(self.usd), 1005000)
        self.assertEqual(fx['converted'], '10050.00')
        self.assertTrue(all(conversion['documents'][key] for key in ('block', 'sell', 'buy', 'fee')))
        kept = self.post(f'/api/requests/{rid}/delete', {'version': self.version_of(rid), 'reason': 'Попытка удалить заявку с остатком сумов'},
                         *self.stage_user('finance'))
        self.assertEqual(kept.status_code, 409, kept.text)
        returned = self.step(conversion, 'return', reference='PP-102')
        self.assertEqual(returned.status_code, 200, returned.text)
        self.assertEqual(self.balance(block_id), 0)
        self.assertEqual(self.balance(self.uzs), 20000000000 - 12914752500 + 6652500)
        payer = self.payer_client()
        too_much = self.post(f'/api/treasury/requests/{rid}/supplier-pay', {'request_version': self.version_of(rid), 'amount': '10001',
                             'date': self.date, 'reference': 'SWIFT-1'}, *payer)
        self.assertEqual(too_much.status_code, 422, too_much.text)
        part = self.post(f'/api/treasury/requests/{rid}/supplier-pay', {'request_version': self.version_of(rid), 'amount': '6000',
                         'date': self.date, 'reference': 'SWIFT-1', 'note': 'Предоплата 60% по инвойсу'}, *payer)
        self.assertEqual(part.status_code, 200, part.text)
        fx = part.json()['fx']
        self.assertEqual((fx['payment_status'], fx['requested'], fx['paid'], fx['outstanding']), ('partial', '10000.00', '6000.00', '4000.00'))
        # Bought currency stays earmarked for the unpaid remainder (never more than it); the excess is the free remainder.
        self.assertEqual((fx['earmarked'], fx['need_to_convert'], fx['unused_converted']), ('4000.00', '0.00', '50.00'))
        self.assertEqual(fx['parent_payable'], '4000.00')
        self.assertEqual(self.row(rid)['amount'], '4000.00')
        child = fx['parts'][0]['request_id']
        self.assertEqual(self.row(child)['status'], 'paid')
        self.assertEqual(self.treasury(child)['fx']['parent']['id'], rid)
        final = self.post(f'/api/treasury/requests/{rid}/supplier-pay', {'request_version': self.version_of(rid), 'amount': '4000',
                          'date': self.date, 'reference': 'SWIFT-2'}, *payer)
        self.assertEqual(final.status_code, 200, final.text)
        fx = final.json()['fx']
        self.assertEqual((fx['payment_status'], fx['paid'], fx['outstanding'], fx['unused_converted']), ('paid', '10000.00', '0.00', '50.00'))
        self.assertEqual(fx['account']['free'], '50.00')
        self.assertEqual([p['amount'] for p in fx['parts']], ['6000.00', '4000.00'])
        self.assertEqual(self.balance(self.usd), 5000)
        uzs_report = self.client.get('/api/report', headers=self.h, params={'year': today().year, 'currency': 'UZS',
                                     'company_id': self.company, 'as_of': self.date}).json()
        group = next(g for g in uzs_report['groups'] if g['activity'] == 'conversion')
        self.assertEqual(group['values'][today().month - 1], '-128439000.00')
        usd_report = self.client.get('/api/report', headers=self.h, params={'year': today().year, 'currency': 'USD',
                                     'company_id': self.company, 'as_of': self.date}).json()
        group = next(g for g in usd_report['groups'] if g['activity'] == 'conversion')
        self.assertEqual(group['values'][today().month - 1], '10050.00')
        report = self.client.get('/api/treasury/report', headers=self.h).json()['fx']
        row = next(r for r in report['requests'] if r['request_id'] == rid)
        self.assertEqual((row['requested'], row['blocked_uzs'], row['converted'], row['paid'], row['free'], row['status']),
                         ('10000.00', '129147525.00', '10050.00', '10000.00', '50.00', 'paid'))
        self.assertFalse(any(r['request_id'] == child for r in report['requests']))
        bootstrap = self.client.get('/api/bootstrap', headers=self.h).json()
        system = [c for c in bootstrap['categories'] if c['activity'] == 'conversion']
        self.assertEqual(len(system), 2)
        self.assertTrue(all(c['retired'] for c in system))

    def test_block_requires_approval_and_respects_uzs_reserves(self):
        self.fx_setup()
        body = self.request_body('100', account=self.usd, counterparty='Supplier GmbH')
        rid = self.post('/api/requests', body).json()['id']
        for kind in ('internal', 'contract'):
            self.assertEqual(self.upload(rid, kind).status_code, 200)
        self.assertEqual(self.post(f'/api/requests/{rid}/decision', {'action': 'submit'}).status_code, 200)
        conversion = self.plan(rid, amount='100', rate='12800', fee='0')
        pending = self.step(conversion, 'block')
        self.assertEqual(pending.status_code, 409, pending.text)
        self.assertEqual(self.approve(rid).status_code, 200)
        uzs_rid = self.post('/api/requests', self.request_body('199000000', account=self.uzs)).json()['id']
        self.approved(uzs_rid, ('internal', 'contract'))
        reserved = self.step(conversion, 'block')
        self.assertEqual(reserved.status_code, 409, reserved.text)
        self.assertIn('Недостаточно доступных средств', reserved.json()['detail'])

    def test_credit_cannot_spend_more_than_blocked_and_conversion_legs_are_protected(self):
        self.fx_setup()
        rid = self.fx_request('1000')
        conversion = self.plan(rid, amount='1000', rate='12800', fee='0')
        conversion = self.step(conversion, 'block').json()['fx']['conversions'][0]
        excess = self.step(conversion, 'credit', amount='1000', rate='12900', fee='0')
        self.assertEqual(excess.status_code, 409, excess.text)
        self.assertIn('На блочном счёте', excess.json()['detail'])
        with unit() as s:
            block_leg = s.scalar(select(CurrencyConversion.block_ledger_id))
        reverse = self.post(f'/api/ledger/{block_leg}/reverse', {'reason': 'Попытка отдельного сторно перевода'})
        self.assertEqual(reverse.status_code, 409, reverse.text)
        deleted = self.post(f'/api/requests/{rid}/delete', {'version': self.version_of(rid), 'reason': 'Попытка удалить заявку с блоком'},
                            *self.stage_user('finance'))
        self.assertEqual(deleted.status_code, 409, deleted.text)
        manual = self.post('/api/ledger', {'account_id': conversion and self.block_account_id(), 'category_id': self.cat, 'kind': 'out',
                           'amount': '1', 'date': self.date, 'reference': 'MANUAL-BLOCK', 'note': 'Ручной расход с блочного счёта'})
        self.assertEqual(manual.status_code, 409, manual.text)
        refund = self.step(conversion, 'return', reference='PP-REFUND')
        self.assertEqual(refund.status_code, 200, refund.text)
        self.assertEqual(refund.json()['fx']['conversions'][0]['state'], 'cancelled')
        self.assertEqual(self.balance(self.uzs), 20000000000)

    def block_account_id(self):
        with unit() as s:
            return s.scalar(select(Account.id).where(Account.kind == 'block'))

    def test_reversed_split_does_not_increase_payable_on_parent(self):
        self.fx_setup()
        deposit = self.post('/api/ledger', {'account_id': self.usd, 'category_id': self.cat_income(),
            'kind':'in', 'amount':'300', 'date':self.date, 'reference':'FX-IN', 'note':'Synthetic deposit'})
        self.assertEqual(deposit.status_code, 200, deposit.text)
        parent = self.fx_request('300')
        def pay(value, reference):
            return self.post(f'/api/treasury/requests/{parent}/supplier-pay', {
                'request_version':self.version_of(parent), 'amount':value, 'date':self.date,
                'reference':reference}, *self.payer_client())
        part = pay('100', 'FX-PART')
        self.assertEqual(part.status_code, 200, part.text)
        entry = part.json()['fx']['parts'][0]['ledger_id']
        reversed_part = self.post(f'/api/ledger/{entry}/reverse', {'reason':'Synthetic partial payment reversal'},
                                  *self.stage_user('finance'))
        self.assertEqual(reversed_part.status_code, 200, reversed_part.text)
        fx = self.treasury(parent, self.payer_client())['fx']
        self.assertEqual((fx['outstanding'], fx['parent_payable']), ('300.00', '200.00'))
        self.assertEqual(pay('300', 'FX-EXCESS').status_code, 422)
        self.assertEqual(pay('200', 'FX-PARENT').status_code, 200)

    def test_treasury_visibility_at_login_and_register_access(self):
        for role in ('accountant', 'finance', 'director', 'employee'):
            with self.subTest(role=role):
                client, headers = self.make_user(role, 'treasury_' + role)
                self.addCleanup(client.close)
                visible = role != 'employee'
                session = client.get('/api/me', headers=headers)
                self.assertEqual(session.status_code, 200, session.text)
                self.assertEqual(session.json()['user']['treasury'], visible)
                register = client.get('/api/treasury/card-control', headers=headers)
                self.assertEqual(register.status_code, 200 if visible else 403, register.text)

    def test_supplier_payment_keeps_segregation_and_budget_reserve(self):
        self.fx_setup()
        self.post('/api/ledger', {'account_id': self.usd, 'category_id': self.cat_income(), 'kind': 'in', 'amount': '5000',
                                  'date': self.date, 'reference': 'USD-IN', 'note': 'Поступление валюты от покупателя'})
        rid = self.fx_request('3000')
        author = self.post(f'/api/treasury/requests/{rid}/supplier-pay', {'request_version': self.version_of(rid), 'amount': '1000',
                           'date': self.date, 'reference': 'SWIFT-A'}, *self.stage_user('finance'))
        self.assertEqual(author.status_code, 403, author.text)
        part = self.post(f'/api/treasury/requests/{rid}/supplier-pay', {'request_version': self.version_of(rid), 'amount': '1000',
                         'date': self.date, 'reference': 'SWIFT-B'}, *self.payer_client())
        self.assertEqual(part.status_code, 200, part.text)
        with unit() as s:
            s.info['company_id'] = self.company
            parent = s.get(PaymentRequest, rid)
            split = s.scalar(select(PaymentSplit))
            child = s.get(PaymentRequest, split.child_request_id)
            self.assertEqual((parent.status, parent.amount, child.status, child.amount), ('approved', 200000, 'paid', 100000))
            self.assertEqual((child.checked_by, child.finance_approved_by, child.approved_by),
                             (parent.checked_by, parent.finance_approved_by, parent.approved_by))
        from app.services import budget_state
        with unit() as s:
            s.info['company_id'] = self.company
            state = budget_state(s, self.cat, self.month, 'USD')
        # The paid part is spent once and only the remaining parent amount stays reserved.
        self.assertEqual((state['spent'], state['reserved']), (100000, 200000))
        self.assertEqual(self.client.get('/api/treasury/report', headers=self.h).json()['fx']['accounts'][0]['free'], '2000.00')

    def cat_income(self):
        response = self.post('/api/categories', {'name': 'Поступления в валюте', 'type': 'income', 'activity': 'operating'})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    # ---------------------------------------------------------------- second review
    def credited(self, rid, amount, rate='12800', reference=None):
        conversion = self.plan(rid, amount=amount, rate=rate, fee='0')
        blocked = self.step(conversion, 'block', reference=reference or f'PP-{rid}-{amount}')
        self.assertEqual(blocked.status_code, 200, blocked.text)
        conversion = next(c for c in blocked.json()['fx']['conversions'] if c['id'] == conversion['id'])
        credit = self.step(conversion, 'credit', amount=amount, rate=rate, fee='0', reference=f'KV-{rid}-{amount}')
        self.assertEqual(credit.status_code, 200, credit.text)
        return credit.json()['fx']

    def figures(self, rid, *keys):
        fx = self.treasury(rid)['fx']
        return tuple(fx[k] for k in keys)

    def usd_income(self, value, day=None):
        income = self.post('/api/ledger', {'account_id': self.usd, 'category_id': self.cat_income(), 'kind': 'in', 'amount': value,
                                           'date': day or self.date, 'reference': f'USD-IN-{value}', 'note': 'Поступление валюты от покупателя'})
        self.assertEqual(income.status_code, 200, income.text)

    def supplier_pay(self, rid, value, reference, day=None):
        response = self.post(f'/api/treasury/requests/{rid}/supplier-pay', {'request_version': self.version_of(rid), 'amount': value,
                             'date': day or self.date, 'reference': reference}, *self.payer_client())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['fx']

    def report_row(self, rid, **params):
        response = self.client.get('/api/treasury/report', headers=self.h, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return next((r for r in response.json()['fx']['requests'] if r['request_id'] == rid), None)

    def test_currency_of_request_back_on_approval_stays_earmarked(self):
        self.fx_setup()
        first = self.fx_request('1000')
        self.credited(first, '1000')
        second = self.fx_request('1000')
        self.assertEqual(self.figures(second, 'need_to_convert'), ('1000.00',))
        later = (date.fromisoformat(self.dues['urgent']) + timedelta(days=7)).isoformat()
        moved = self.post(f'/api/requests/{first}/decision', {'action': 'reschedule', 'date': later,
                          'note': 'Поставщик перенёс отгрузку на неделю'}, *self.stage_user('finance'))
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual(self.row(first)['status'], 'pending')
        # The currency bought for the first request is still its own, not free for the second one.
        self.assertEqual(self.figures(first, 'earmarked', 'need_to_convert'), ('1000.00', '0.00'))
        self.assertEqual(self.figures(second, 'need_to_convert', 'spare_on_account'), ('1000.00', '0.00'))

    def test_payment_before_the_credit_used_spare_currency(self):
        self.fx_setup()
        self.usd_income('600')
        late = (today() + timedelta(days=30)).isoformat()
        body = self.request_body('1000', purpose='Оплата инвойса INV-1 нерезиденту', account=self.usd, counterparty='Supplier GmbH', date=late)
        first = self.post('/api/requests', body).json()['id']
        self.approved(first, ('internal', 'contract'))
        self.supplier_pay(first, '600', 'SWIFT-A1')
        self.credited(first, '400')
        second = self.fx_request('400')
        # 400 USD were bought for the remainder of the first request after 600 were paid from spare currency.
        self.assertEqual(self.figures(first, 'earmarked', 'need_to_convert'), ('400.00', '0.00'))
        self.assertEqual(self.figures(second, 'need_to_convert'), ('400.00',))

    def test_conversion_in_progress_of_another_request_is_counted(self):
        self.fx_setup()
        self.usd_income('1000')
        first = self.fx_request('1000')
        self.plan(first, amount='1000', rate='12800', fee='0')
        second = self.fx_request('1000')
        # 1 000 on the account plus 1 000 in progress cover both requests.
        self.assertEqual(self.figures(first, 'need_to_convert'), ('0.00',))
        self.assertEqual(self.figures(second, 'need_to_convert', 'spare_on_account'), ('0.00', '1000.00'))

    def test_report_keeps_requests_returned_or_removed_after_conversion(self):
        self.fx_setup()
        first = self.fx_request('1000')
        self.credited(first, '1000')
        second = self.fx_request('500')
        self.credited(second, '500')
        returned = self.post(f'/api/requests/{first}/decision', {'action': 'return', 'note': 'Уточните назначение платежа'},
                             *self.stage_user('finance'))
        self.assertEqual(returned.status_code, 200, returned.text)
        deleted = self.post(f'/api/requests/{second}/delete', {'version': self.version_of(second), 'reason': 'Дубликат заявки, удаляем'},
                            *self.stage_user('finance'))
        self.assertEqual(deleted.status_code, 200, deleted.text)
        row = self.report_row(first)
        self.assertEqual((row['status'], row['converted'], row['outstanding'], row['free']), ('unpaid', '1000.00', '1000.00', '0.00'))
        row = self.report_row(second)
        # The removed request's currency is free; its documents and conversion stay in the report.
        self.assertEqual((row['status'], row['converted'], row['outstanding'], row['free']), ('removed', '500.00', '0.00', '500.00'))

    def test_return_for_rework_waits_for_uzs_on_the_block_account(self):
        self.fx_setup()
        rid = self.fx_request('1000')
        conversion = self.plan(rid, amount='1000', rate='12800', fee='0')
        self.assertEqual(self.step(conversion, 'block', reference='PP-A').status_code, 200)
        for action in ('return',):
            refused = self.post(f'/api/requests/{rid}/decision', {'action': action, 'note': 'Уточните назначение платежа'},
                                *self.stage_user('finance'))
            self.assertEqual(refused.status_code, 409, refused.text)
            self.assertIn('блочном счёте', refused.json()['detail'])

    def test_past_period_report_uses_the_state_at_its_end(self):
        from app import clock
        for stage in ('check', 'finance', 'director'):
            self.stage_user(stage)
        self.payer_client()
        clock.FROZEN = date(2026, 9, 7)
        try:
            self.fx_setup()
            self.usd_income('1000', '2026-09-07')
            body = self.request_body('1000', purpose='Оплата инвойса INV-5 нерезиденту', account=self.usd, counterparty='Supplier GmbH',
                                     date='2026-09-07')
            first = self.post('/api/requests', body).json()['id']
            self.approved(first, ('internal', 'contract'))
            clock.FROZEN = date(2026, 9, 16)
            self.supplier_pay(first, '1000', 'SWIFT-LATE', '2026-09-16')
            later = self.fx_request('500')
            params = {'date_from': '2026-09-01', 'date_to': '2026-09-10'}
            row = self.report_row(first, **params)
            # On 10 September the first request was approved and unpaid; the later request did not exist yet.
            self.assertEqual((row['status'], row['paid'], row['outstanding']), ('unpaid', '0.00', '1000.00'))
            self.assertIsNone(self.report_row(later, **params))
        finally:
            clock.FROZEN = None

    def test_removed_paid_parent_keeps_its_payment_and_return_is_a_report_event(self):
        self.fx_setup()
        rid = self.fx_request('1000')
        self.credited(rid, '1000')
        child = self.supplier_pay(rid, '600', 'SWIFT-P1')['parts'][0]['request_id']
        self.supplier_pay(rid, '400', 'SWIFT-P2')
        deleted = self.post(f'/api/requests/{rid}/delete', {'version': self.version_of(rid), 'reason': 'Скрываем дубликат в реестре'},
                            *self.stage_user('finance'))
        self.assertEqual(deleted.status_code, 200, deleted.text)
        fx = self.treasury(child)['fx']
        self.assertEqual((fx['payment_status'], fx['paid'], fx['outstanding'], fx['unused_converted']), ('paid', '1000.00', '0.00', '0.00'))
        row = self.report_row(rid)
        self.assertEqual((row['status'], row['paid'], row['free']), ('paid', '1000.00', '0.00'))

    def test_requester_history_hides_conversion_details_and_role_rights_rule_the_treasury(self):
        self.fx_setup()
        employee = self.make_user('employee', 'requester')
        body = self.request_body('1200', purpose='Оплата подписки нерезиденту', account=self.usd, counterparty='Supplier GmbH')
        rid = self.post('/api/requests', body, *employee).json()['id']
        for kind in ('internal', 'contract'):
            self.assertEqual(self.upload(rid, kind, client=employee[0], headers=employee[1]).status_code, 200)
        self.assertEqual(self.post(f'/api/requests/{rid}/decision', {'action': 'submit'}, *employee).status_code, 200)
        self.assertEqual(self.approve(rid).status_code, 200)
        self.credited(rid, '1200', reference='PP-SECRET-1')
        history = employee[0].get(f'/api/requests/{rid}', headers=employee[1]).json()['history']
        steps = [h for h in history if h['action'] in ('Запланирована конвертация', 'Сумы переведены на блочный счёт', 'Зачислена валюта по конвертации')]
        self.assertEqual(len(steps), 3)
        self.assertTrue(all(h['detail'] == '' for h in steps))
        self.assertNotIn('PP-SECRET-1', str(history))
        self.assertIn('PP-SECRET-1', str(self.client.get(f'/api/requests/{rid}', headers=self.h).json()['history']))
        # A personal section grant does not open card and currency balances to a cashier.
        cashier = self.make_user('cashier', 'cash-desk')
        uid = cashier[0].get('/api/me', headers=cashier[1]).json()['user']['id']
        saved = self.client.put(f'/api/admin/users/{uid}/sections', headers=self.h, json={'company_id': self.company, 'version': 0,
                                'sections': {'requests': 'view'}, 'reason': 'Explicit owner approved module policy'})
        self.assertEqual(saved.status_code, 200, saved.text)
        cashier = self.relogin('cash-desk')
        self.assertEqual(cashier[0].get('/api/treasury/report', headers=cashier[1]).status_code, 403)
        self.assertEqual(cashier[0].get('/api/treasury/card-control', headers=cashier[1]).status_code, 403)
        self.assertFalse(cashier[0].get('/api/me', headers=cashier[1]).json()['user']['treasury'])
        visible = cashier[0].get(f'/api/treasury/requests/{rid}', headers=cashier[1])
        if visible.status_code == 200:
            self.assertTrue(visible.json()['fx']['restricted'])
        self.assertTrue(self.payer_client()[0].get('/api/me', headers=self.payer_client()[1]).json()['user']['treasury'])
        # Conversion categories are set only by conversion steps, also in imports and statements.
        with unit() as s:
            category_id = s.scalar(select(Category.id).where(Category.activity == 'conversion', Category.type == 'income'))
        manual = self.post('/api/ledger', {'account_id': self.usd, 'category_id': category_id, 'kind': 'in', 'amount': '10',
                                           'date': self.date, 'reference': 'IMPORT-1', 'note': 'Импорт операции с поступлением'})
        self.assertEqual(manual.status_code, 422, manual.text)

    def test_card_slip_after_reversal(self):
        first = self.card_request(n="100", fee_percent="0", opening="5000")
        second = self.card_request(n="100", fee_percent="0")
        self.assertEqual(self.card_pay(first, reference="R-15").status_code, 200)
        self.assertEqual(self.card_pay(second, reference="R-15").status_code, 409)
        reversal = self.post(
            f"/api/treasury/requests/{first}/card-cancel",
            {"version": self.treasury(first)["card"]["version"], "reason": "Исправление тестовой оплаты"},
            *self.stage_user("finance"),
        )
        self.assertEqual(reversal.status_code, 200, reversal.text)
        self.assertEqual(self.card_pay(first, reference="R-15").status_code, 200)
        self.assertEqual(self.balance(self.card), 490000)
        duplicate = self.card_pay(second, reference="R-15")
        self.assertEqual(
            (duplicate.status_code, self.balance(self.card), self.row(second)["status"]),
            (409, 490000, "approved"),
            "Тот же действующий чек не должен закрывать вторую заявку или уменьшать остаток.",
        )

    def test_fx_credit_and_manual_income(self):
        self.fx_setup()
        request = self.fx_request(n="100")
        self.credited(request, "100", rate="10000")
        self.assertEqual(self.balance(self.usd), 10000)
        duplicate = self.post("/api/ledger", {
            "account_id": self.usd, "category_id": self.cat_income(), "kind": "in",
            "amount": "100", "date": self.date, "reference": f"KV-{request}-100",
            "note": "Поступление по тому же банковскому документу",
        })
        self.assertEqual(
            (duplicate.status_code, self.balance(self.usd)), (409, 10000),
            "Один документ на 100 USD должен увеличить остаток только один раз.",
        )

    def test_existing_income_blocks_fx_credit_and_renaming_cannot_create_duplicate(self):
        from app.main import ledger_edit_token
        self.fx_setup()
        rid = self.fx_request(n='100')
        data = dict(account_id=self.usd, category_id=self.cat_income(), kind='in', amount='100',
                    date=self.date, reference='USD-01', note='Самостоятельное валютное поступление')
        income = self.post('/api/ledger', data)
        self.assertEqual(income.status_code, 200, income.text)
        plan = self.plan(rid, amount='100', rate='10000', fee='0')
        blocked = self.step(plan, 'block', reference='UZ-01')
        self.assertEqual(blocked.status_code, 200, blocked.text)
        conversion = blocked.json()['fx']['conversions'][0]
        def credit(reference):
            return self.step(conversion, 'credit', amount='100', rate='10000', fee='0', reference=reference)
        self.assertEqual(credit('USD-01').status_code, 409)
        self.assertEqual(self.balance(self.usd), 10000)
        posted = credit('USD-02')
        self.assertEqual(posted.status_code, 200, posted.text)
        entry_id = income.json()['id']
        with unit() as s:
            token = ledger_edit_token(s.get(Ledger, entry_id))
        update = dict(data, reference='USD-02', expected=token, reason='Исправляем номер банковского документа')
        duplicate = self.client.put(f'/api/ledger/{entry_id}', headers=self.h, json=update)
        self.assertEqual(duplicate.status_code, 409, duplicate.text)
        with unit() as s:
            self.assertEqual(s.get(Ledger, entry_id).reference, 'USD-01')
        self.assertEqual(self.balance(self.usd), 20000)

    def test_historical_report_excludes_future_submission(self):
        from app import clock
        self.fx_setup()
        response = self.post("/api/requests", self.request_body(
            "300", account=self.usd, priority="normal", date="2026-09-30",
            purpose="Оплата инвойса INV-777", counterparty="Supplier GmbH",
        ))
        self.assertEqual(response.status_code, 200, response.text)
        request = response.json()["id"]
        period = {"date_from": self.date, "date_to": self.date}
        self.assertIsNone(self.report_row(request, **period))
        clock.FROZEN = date.fromisoformat(self.date) + timedelta(days=1)
        login = self.client.post("/api/login", json={"username": "admin", "password": base.PASSWORD})
        self.assertEqual(login.status_code, 200, login.text)
        self.h = {"X-CSRF-Token": login.json()["csrf"]}
        self.approved(request, ("internal", "contract"))
        self.assertIsNone(self.report_row(request, **period), "На отчётную дату заявка была черновиком.")
        self.assertEqual(self.report_row(request)["requested"], "300.00")

    def test_historical_report_follows_status_changes_saved_in_editor(self):
        from app import clock
        self.fx_setup()
        data = self.request_body('100', account=self.usd, priority='normal', date='2026-09-30',
                                 purpose='Оплата инвойса INV-178', counterparty='Supplier GmbH')
        def draft():
            response = self.post('/api/requests', data)
            self.assertEqual(response.status_code, 200, response.text)
            rid = response.json()['id']
            for kind in ('internal', 'contract'):
                self.assertEqual(self.upload(rid, kind).status_code, 200)
            return rid

        def save(rid, status):
            body = dict(data, status=status, version=self.version_of(rid), reason='Уточнение заявки в форме')
            response = self.client.put(f'/api/requests/{rid}', headers=self.h, json=body)
            self.assertEqual(response.status_code, 200, response.text)

        sent, waiting = draft(), draft()
        save(sent, 'pending')
        period = dict(date_from=self.date, date_to=self.date)
        clock.FROZEN = date.fromisoformat(self.date) + timedelta(days=1)
        login = self.client.post('/api/login', json={'username': 'admin', 'password': base.PASSWORD})
        self.assertEqual(login.status_code, 200, login.text)
        self.h = {'X-CSRF-Token': login.json()['csrf']}
        save(sent, 'draft')
        save(waiting, 'pending')
        self.assertIsNone(self.report_row(waiting, **period))
        self.assertEqual(self.report_row(sent, **period)['outstanding'], '100.00')
        self.assertEqual(self.report_row(waiting)['outstanding'], '100.00')
        self.assertIsNone(self.report_row(sent))

    def test_register_cursor_on_same_date_and_with_filters(self):
        requests = [self.card_request(n='100', fee_percent='0') for _ in range(3)]
        for rid in requests:
            self.assertEqual(self.card_pay(rid, reference=f'REG-{rid}').status_code, 200)

        def page(**params):
            response = self.client.get('/api/treasury/card-control', headers=self.h,
                                       params={'status': 'all', 'limit': 2, **params})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        first = page()
        self.assertEqual([r['request_id'] for r in first['items']], [requests[2], requests[1]])
        second = page(cursor=first['next_cursor'])
        self.assertEqual([r['request_id'] for r in second['items']], requests[:1])
        self.assertIsNone(second['next_cursor'])
        filtered = page(status='verified', cursor=first['next_cursor'])
        self.assertEqual(filtered['items'], [])
        self.assertIsNone(filtered['next_cursor'])
        invalid = self.client.get('/api/treasury/card-control', headers=self.h, params={'cursor': 'invalid'})
        self.assertEqual(invalid.status_code, 422)

    def test_bot_maps_new_account_kinds_to_supported_values(self):
        from app.bot_api import bot_account_kind
        self.assertEqual(bot_account_kind('card'), {'kind': 'bank', 'source_kind': 'card'})
        self.assertEqual(bot_account_kind('block'), {'kind': 'bank', 'source_kind': 'block'})
        self.assertEqual(bot_account_kind('transit'), {'kind': 'cash', 'source_kind': 'transit'})
        self.assertEqual(bot_account_kind('bank'), {'kind': 'bank'})


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(TreasuryTests(name) for name in TreasuryTests.__dict__ if name.startswith('test_'))


def tearDownModule():
    base.tearDownModule()


if __name__ == '__main__':
    unittest.main()
