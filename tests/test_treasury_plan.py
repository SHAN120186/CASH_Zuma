"""2.39.0: сумовую заявку расчётный бухгалтер переводит в валюту на этапе «Проверка» (решение владельца).

Сотрудник пишет заявку в сумах, бухгалтер на проверке вписывает курс банка и выбирает валютный счёт —
заявка становится валютной, финансовый директор и директор утверждают валютную сумму. После утверждения
валюту покупают «Конвертацией», поставщику платят «Факт оплаты». Синтетические данные.
"""
import unittest

from sqlalchemy import func, select

import tests.test_treasury as treasury
from app.db import Category, PaymentRequest, unit
from app.services import requires_director
from app.treasury_models import RequestFxPlan

UZS_128M = 12_800_000_000  # 128 000 000.00 сумов в тийинах


class CurrencyPlanTests(treasury.TreasuryTests):
    def uzs_request(self, n='128000000', submit=True):
        body = self.request_body(n, purpose='Оплата инвойса INV-118 поставщику сырья', account=self.uzs, counterparty='Supplier GmbH')
        response = self.post('/api/requests', body)
        self.assertEqual(response.status_code, 200, response.text)
        rid = response.json()['id']
        if submit:
            self.submitted(rid, ('internal', 'contract'))
            self.assertEqual(self.row(rid)['approval_stage'], 'check')
        return rid

    def plan(self, rid, client=None, **body):
        payload = {'version': self.version_of(rid), 'to_account_id': self.usd, 'rate': '12 800', **body}
        return self.post(f'/api/treasury/requests/{rid}/currency-plan', payload, *(client or self.stage_user('check')))

    def planned(self, rid, client=None, **body):
        response = self.plan(rid, client, **body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['kind'], 'fx')
        return response.json()['fx']

    def revert(self, rid, client=None, version=None):
        return self.post(f'/api/treasury/requests/{rid}/currency-plan/cancel', {'version': version or self.version_of(rid)},
                         *(client or self.stage_user('check')))

    def plans(self):
        with unit() as s:
            return s.scalar(select(func.count()).select_from(RequestFxPlan))

    def test_checker_converts_and_management_approves_dollars_then_purchase_and_payment(self):
        self.fx_setup()
        rid = self.uzs_request()
        checker = self.stage_user('check')
        view = self.treasury(rid, checker)
        self.assertEqual(view['kind'], 'uzs')
        self.assertTrue(view['uzs']['can_plan'])
        self.assertEqual([a['id'] for a in view['uzs']['accounts']], [self.usd])
        self.assertIn('currency_plan', self.history_row(rid, checker)['actions'])
        # Автор и согласующие следующих этапов перевести заявку не могут.
        self.assertIsNone(self.treasury(rid)['kind'])
        self.assertEqual(self.plan(rid, (self.client, self.h)).status_code, 403)
        self.assertEqual(self.plan(rid, self.stage_user('finance')).status_code, 403)

        fx = self.planned(rid)
        self.assertEqual((fx['currency'], fx['amount'], fx['bought'], fx['missing']), ('USD', '10000.00', '0.00', '10000.00'))
        self.assertEqual({k: fx['plan'][k] for k in ('uzs_amount', 'rate', 'from_account_id', 'currency_amount', 'can_revert')},
                         {'uzs_amount': '128000000.00', 'rate': '12800.00', 'from_account_id': self.uzs,
                          'currency_amount': '10000.00', 'can_revert': True})
        row = self.row(rid)
        self.assertEqual((row['currency'], row['amount'], row['account_id'], row['approval_stage']), ('USD', '10000.00', self.usd, 'check'))
        self.assertIn('Заявка переведена в валюту', [h['action'] for h in self.history(rid)])
        # Деньги не двигались: перевод — решение о валюте оплаты.
        self.assertEqual((self.balance(self.uzs), self.balance(self.usd)), (20_000_000_000, 0))

        # Тот же бухгалтер проверяет заявку дальше: перевод не делает его «редактором».
        self.assertEqual(self.check(rid).status_code, 200)
        self.assertEqual(self.row(rid)['approval_stage'], 'finance')
        self.assertFalse(self.treasury(rid, checker)['fx']['plan']['can_revert'])
        self.assertEqual(self.revert(rid).status_code, 409)
        self.assertEqual(self.approve(rid).status_code, 200)
        self.assertEqual(self.row(rid)['status'], 'approved')

        # Первая платёжка: покупка валюты; вторая: оплата поставщику в долларах.
        bought = self.converted(rid, uzs_amount='128000000.00', rate='12800')
        self.assertEqual((bought['bought'], bought['missing']), ('10000.00', '0.00'))
        self.assertEqual(self.pay_fx(rid, '10000').status_code, 200)
        self.assertEqual(self.row(rid)['status'], 'paid')
        self.assertEqual((self.balance(self.uzs), self.balance(self.usd)), (20_000_000_000 - UZS_128M, 0))

    def history_row(self, rid, client):
        response = client[0].get(f'/api/requests/{rid}', headers=client[1])
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_refusals_leave_the_request_unchanged(self):
        self.fx_setup()
        eur = self.account('Валютный счёт EUR', 'bank', 'EUR', '0.00')
        draft = self.uzs_request(submit=False)
        self.assertEqual(self.plan(draft).status_code, 404)  # черновик бухгалтеру не виден
        self.assertEqual(self.plan(draft, (self.client, self.h)).status_code, 403)  # автор и администратор не проверяют
        rid = self.uzs_request()
        for body, status in (({'rate': '12,800'}, 422), ({'rate': '12.800'}, 422), ({'rate': '0'}, 422), ({'rate': 'abc'}, 422),
                             ({'to_account_id': self.uzs}, 422), ({'version': self.version_of(rid) + 1}, 409)):
            response = self.plan(rid, **body)
            self.assertEqual(response.status_code, status, (body, response.text))
        employee = self.make_user('employee', 'requester')
        self.assertIn(self.plan(rid, employee).status_code, (403, 404))
        self.set_archived(eur)
        self.assertEqual(self.plan(rid, to_account_id=eur).status_code, 409)
        self.assertEqual(self.plans(), 0)
        row = self.row(rid)
        self.assertEqual((row['currency'], row['amount']), ('UZS', '128000000.00'))
        # Валютную заявку повторно не переводят; после проверки перевод уже не делается.
        self.planned(rid)
        self.assertEqual(self.plan(rid).status_code, 409)
        other = self.uzs_request('64000000')
        self.assertEqual(self.check(other).status_code, 200)
        self.assertEqual(self.plan(other).status_code, 409)
        usd_request = self.fx_request('5000', submit=False)
        self.submitted(usd_request, ('internal', 'contract'))
        self.assertEqual(self.plan(usd_request).status_code, 409)

    def test_revert_restores_uzs_request_and_route_exactly(self):
        self.fx_setup()
        rid = self.uzs_request()
        with unit() as s:
            before = s.get(PaymentRequest, rid)
            route = (before.route_policy, before.route_threshold, before.route_at)
        self.planned(rid)
        self.assertEqual(self.revert(rid, version=self.version_of(rid) + 1).status_code, 409)
        self.assertEqual(self.revert(rid, self.stage_user('finance')).status_code, 403)
        response = self.revert(rid)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['kind'], 'uzs')
        row = self.row(rid)
        self.assertEqual((row['currency'], row['amount'], row['account_id'], row['approval_stage']), ('UZS', '128000000.00', self.uzs, 'check'))
        with unit() as s:
            after = s.get(PaymentRequest, rid)
            self.assertEqual((after.route_policy, after.route_threshold, after.route_at), route)
        self.assertEqual(self.plans(), 0)
        self.assertIn('Заявка возвращена в сумы', [h['action'] for h in self.history(rid)])
        # Можно перевести снова, например по другому курсу.
        self.assertEqual(self.planned(rid, rate='12 900')['amount'], '9922.48')

    def test_route_only_strengthens_after_conversion(self):
        self.fx_setup()
        with unit(True) as s:
            c = s.get(Category, self.cat)
            c.director_policy = 'threshold'
            c.director_threshold_uzs = 10_000_000_000   # 100 000 000 сумов: 128 млн — нужен директор
            c.director_threshold_usd = 2_000_000        # 20 000 USD: 10 000 USD — директор не нужен
        rid = self.uzs_request()
        with unit() as s:
            self.assertTrue(requires_director(s.get(PaymentRequest, rid)))
        self.planned(rid)
        with unit() as s:
            converted = s.get(PaymentRequest, rid)
            self.assertTrue(requires_director(converted))
            self.assertEqual(converted.route_policy, 'always')
        # Обратный случай: в сумах директор не нужен, в долларах по порогу статьи — нужен.
        with unit(True) as s:
            c = s.get(Category, self.cat)
            c.director_threshold_uzs = 20_000_000_000   # 200 000 000 сумов
            c.director_threshold_usd = 500_000          # 5 000 USD
        second = self.uzs_request()
        with unit() as s:
            self.assertFalse(requires_director(s.get(PaymentRequest, second)))
        self.planned(second)
        with unit() as s:
            self.assertTrue(requires_director(s.get(PaymentRequest, second)))
        self.assertEqual(self.check(second).status_code, 200)
        self.assertEqual(self.finance_approve(second).status_code, 200)
        self.assertEqual(self.row(second)['approval_stage'], 'director')

    def test_edit_after_return_drops_the_plan_and_close_removes_it(self):
        self.fx_setup()
        rid = self.uzs_request()
        self.planned(rid)
        returned = self.post(f'/api/requests/{rid}/decision', {'action': 'return', 'note': 'Уточните инвойс поставщика'}, *self.stage_user('check'))
        self.assertEqual(returned.status_code, 200, returned.text)
        self.assertIsNotNone(self.treasury(rid)['fx']['plan'])
        body = {**self.request_body('128000000', purpose='Оплата инвойса INV-118 поставщику сырья', account=self.uzs, counterparty='Supplier GmbH'),
                'version': self.version_of(rid), 'reason': 'Поставщик выставил счёт в сумах', 'status': 'draft'}
        edited = self.client.put(f'/api/requests/{rid}', json=body, headers=self.h)
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(self.plans(), 0)
        self.assertEqual(self.row(rid)['currency'], 'UZS')
        # Перевод и полное удаление неоплаченной заявки: план удаляется вместе с ней.
        second = self.uzs_request()
        self.planned(second)
        closed = self.post(f'/api/requests/{second}/decision', {'action': 'close', 'note': 'Поставка отменена поставщиком'})
        self.assertEqual(closed.status_code, 200, closed.text)
        self.assertEqual(self.plans(), 0)

    def test_author_sees_how_the_request_was_converted_but_cannot_revert(self):
        self.fx_setup()
        author = self.make_user('employee', 'requester')
        body = self.request_body('128000000', purpose='Оплата инвойса INV-118 поставщику сырья', account=self.uzs, counterparty='Supplier GmbH')
        created = self.post('/api/requests', body, *author)
        self.assertEqual(created.status_code, 200, created.text)
        rid = created.json()['id']
        self.submitted(rid, ('internal', 'contract'), author)
        self.assertEqual(self.treasury(rid, author)['kind'], None)
        self.planned(rid)
        plan = self.treasury(rid, author)['fx']['plan']
        self.assertEqual((plan['uzs_amount'], plan['rate'], plan['from_account'], plan['can_revert']), ('128000000.00', None, '', False))
        # В истории автор видит запись о переводе без курса и счетов.
        entry = next(h for h in self.history(rid, author) if h['action'] == 'Заявка переведена в валюту')
        self.assertEqual(entry['detail'], '')
        self.assertIn('12800.00', next(h for h in self.history(rid) if h['action'] == 'Заявка переведена в валюту')['detail'])
        self.assertEqual(self.revert(rid, author).status_code, 403)


    # ---------------------------------------------------------------- находки независимой проверки
    def threshold_policy(self, uzs, usd):
        with unit(True) as s:
            c = s.get(Category, self.cat)
            c.director_policy, c.director_threshold_uzs, c.director_threshold_usd = 'threshold', uzs, usd

    def required(self, rid):
        with unit() as s:
            return requires_director(s.get(PaymentRequest, rid))

    def return_and_resubmit(self, rid):
        returned = self.post(f'/api/requests/{rid}/decision', {'action': 'return', 'note': 'Уточните реквизиты поставщика'}, *self.stage_user('check'))
        self.assertEqual(returned.status_code, 200, returned.text)
        resubmitted = self.post(f'/api/requests/{rid}/decision', {'action': 'submit'})
        self.assertEqual(resubmitted.status_code, 200, resubmitted.text)
        self.assertEqual(self.row(rid)['approval_stage'], 'check')

    def test_return_and_resubmit_keep_the_director_needed_by_the_sum_amount(self):
        self.fx_setup()
        self.threshold_policy(10_000_000_000, 2_000_000)  # 100 млн сумов / 20 000 USD
        rid = self.uzs_request()
        self.planned(rid)
        self.assertTrue(self.required(rid))
        self.return_and_resubmit(rid)
        self.assertEqual(self.row(rid)['currency'], 'USD')
        self.assertTrue(self.required(rid), 'resubmission re-snapshots the USD route but keeps the director')
        self.assertEqual(self.check(rid).status_code, 200)
        self.assertEqual(self.finance_approve(rid).status_code, 200)
        self.assertEqual(self.row(rid)['approval_stage'], 'director')

    def test_revert_after_resubmission_never_weakens_the_route(self):
        self.fx_setup()
        self.threshold_policy(20_000_000_000, 500_000)  # в сумах директор не нужен, в долларах по порогу — нужен
        rid = self.uzs_request()
        self.assertFalse(self.required(rid))
        self.planned(rid)
        self.assertTrue(self.required(rid))
        self.return_and_resubmit(rid)
        reverted = self.revert(rid)
        self.assertEqual(reverted.status_code, 200, reverted.text)
        self.assertEqual(self.row(rid)['currency'], 'UZS')
        self.assertTrue(self.required(rid), 'the route was re-taken after conversion: the revert keeps the stricter route')

    def test_category_change_drops_the_plan_so_revert_cannot_restore_another_route(self):
        self.fx_setup()
        other = self.post('/api/categories', {'name': 'Оборудование цеха', 'type': 'outcome', 'activity': 'operating'})
        self.assertEqual(other.status_code, 200, other.text)
        rid = self.uzs_request()
        self.planned(rid)
        body = {**self.request_body('10000', purpose='Оплата инвойса INV-118 поставщику сырья', account=self.usd,
                                    category=other.json()['id'], counterparty='Supplier GmbH'),
                'version': self.version_of(rid), 'reason': 'Статья уточнена по договору поставки', 'status': 'pending'}
        edited = self.client.put(f'/api/requests/{rid}', json=body, headers=self.h)
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(self.plans(), 0)
        self.assertEqual(self.revert(rid).status_code, 409)
        self.assertEqual(self.row(rid)['currency'], 'USD')

    def test_whoever_converted_does_not_approve_later_stages_even_acting_as_accountant(self):
        self.fx_setup()
        finance = self.stage_user('finance')
        checker = self.stage_user('check')
        delegation = self.client.post('/api/delegations', headers=self.h, json={
            'user_id': self.user_id('reviewer'), 'replaced_user_id': self.user_id('checker'), 'role': 'accountant',
            'starts_on': self.date, 'ends_on': self.date, 'reason': 'Отпуск бухгалтера по графику'})
        self.assertEqual(delegation.status_code, 200, delegation.text)
        finance[0].close()
        self.approver = acting = self.relogin('reviewer')
        rid = self.uzs_request()
        self.planned(rid, acting)
        self.assertEqual(self.post(f'/api/requests/{rid}/decision', {'action': 'check'}, *checker).status_code, 200)
        self.assertEqual(self.row(rid)['approval_stage'], 'finance')
        self.assertNotIn('approve', self.history_row(rid, acting)['actions'])
        refused = self.post(f'/api/requests/{rid}/decision', {'action': 'approve', 'note': 'Подтверждаю необходимость расхода'}, *acting)
        self.assertEqual(refused.status_code, 403, refused.text)
        self.assertIn('перевёл заявку в валюту', refused.json()['detail'])

    def test_revert_button_hides_when_the_sum_account_is_archived(self):
        self.fx_setup()
        rid = self.uzs_request()
        self.planned(rid)
        self.set_archived(self.uzs)
        self.assertFalse(self.treasury(rid, self.stage_user('check'))['fx']['plan']['can_revert'])
        self.assertEqual(self.revert(rid).status_code, 409)


    # ---------------------------------------------------------------- 2.40.0: директор не теряется, когда правка снимает перевод
    def second_category(self, uzs, usd):
        created = self.post('/api/categories', {'name': 'Сырьё по импортному контракту', 'type': 'outcome', 'activity': 'operating'})
        self.assertEqual(created.status_code, 200, created.text)
        with unit(True) as s:
            c = s.get(Category, created.json()['id'])
            c.director_policy, c.director_threshold_uzs, c.director_threshold_usd = 'threshold', uzs, usd
        return created.json()['id']

    def test_category_change_after_conversion_keeps_the_director(self):
        self.fx_setup()
        self.threshold_policy(10_000_000_000, 2_000_000)
        other = self.second_category(10_000_000_000, 2_000_000)
        rid = self.uzs_request()
        self.planned(rid)
        body = {**self.request_body('10000', purpose='Оплата инвойса INV-118 поставщику сырья', account=self.usd, category=other,
                                    counterparty='Supplier GmbH'),
                'version': self.version_of(rid), 'reason': 'Статья уточнена по договору поставки', 'status': 'pending'}
        edited = self.client.put(f'/api/requests/{rid}', json=body, headers=self.h)
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(self.plans(), 0)
        self.assertTrue(self.required(rid), 'the plan is gone, but the director needed by the sum amount stays')

    def test_amount_edit_after_return_keeps_the_director(self):
        self.fx_setup()
        self.threshold_policy(10_000_000_000, 2_000_000)
        rid = self.uzs_request()
        self.planned(rid)
        returned = self.post(f'/api/requests/{rid}/decision', {'action': 'return', 'note': 'Уточните сумму инвойса'}, *self.stage_user('check'))
        self.assertEqual(returned.status_code, 200, returned.text)
        body = {**self.request_body('9999.99', purpose='Оплата инвойса INV-118 поставщику сырья', account=self.usd, counterparty='Supplier GmbH'),
                'version': self.version_of(rid), 'reason': 'Сумма по уточнённому инвойсу', 'status': 'draft'}
        edited = self.client.put(f'/api/requests/{rid}', json=body, headers=self.h)
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(self.plans(), 0)
        self.assertEqual(self.post(f'/api/requests/{rid}/decision', {'action': 'submit'}).status_code, 200)
        self.assertTrue(self.required(rid))
        self.assertEqual(self.check(rid).status_code, 200)
        self.assertEqual(self.finance_approve(rid).status_code, 200)
        self.assertEqual(self.row(rid)['approval_stage'], 'director')

    def test_reverted_request_edited_in_sums_follows_the_sum_policy(self):
        self.fx_setup()
        self.threshold_policy(20_000_000_000, 500_000)  # в сумах директор не нужен
        rid = self.uzs_request()
        self.planned(rid)
        self.assertEqual(self.revert(rid).status_code, 200)
        self.return_and_resubmit(rid)
        self.assertFalse(self.required(rid), 'after «Вернуть в сумы» the UZS policy applies again')


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(CurrencyPlanTests(name) for name in CurrencyPlanTests.__dict__ if name.startswith('test_'))


if __name__ == '__main__':
    unittest.main()
