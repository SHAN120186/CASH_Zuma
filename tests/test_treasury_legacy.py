"""Документы 2.37 после обновления до 2.38.0: сумы прежней конвертации на блочном счёте возвращает руководство.

Прежние документы создаются напрямую в базе так, как их оставила версия 2.37 (служебный блочный счёт, перевод сумов
на него и конвертация в состоянии «blocked» или «credited»). Синтетические данные, без реальных организаций."""
import unittest
from datetime import date, timedelta

from sqlalchemy import func, select

import tests.test_site as base
from app.db import Account, Ledger, PaymentRequest, User, unit
from app.services import account_balance, today
from app.treasury_models import CurrencyConversion

UZS_TO_BLOCK = 2_560_000_000  # 25 600 000.00 сумов в тийинах


class LegacyBlockAccountTests(base.SiteTests):
    def account(self, name, kind, currency, opening):
        response = self.post('/api/accounts', {'name': name, 'kind': kind, 'currency': currency, 'opening': opening,
                                               'opening_date': str(today() - timedelta(days=10))})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    def balance(self, account_id):
        with unit() as s:
            return account_balance(s, s.get(Account, account_id))

    def treasury(self, rid, client=None):
        client = client or (self.client, self.h)
        response = client[0].get(f'/api/treasury/requests/{rid}', headers=client[1])
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def legacy_setup(self, state='blocked', author=None):
        self.uzs = self.account('Сумовой расчётный счёт', 'bank', 'UZS', '50000000.00')
        self.usd = self.account('Валютный счёт USD', 'bank', 'USD', '0.00')
        fee = self.post('/api/categories', {'name': 'Комиссия банка за конвертацию', 'type': 'outcome', 'activity': 'operating'})
        self.assertEqual(fee.status_code, 200, fee.text)
        body = self.request_body('2000', purpose='Оплата инвойса нерезиденту', account=self.usd, counterparty='Supplier GmbH')
        client, headers = author or (None, None)
        created = self.post('/api/requests', body, client, headers)
        self.assertEqual(created.status_code, 200, created.text)
        rid = created.json()['id']
        for kind in ('internal', 'contract'):
            self.assertEqual(self.upload(rid, kind, client, headers).status_code, 200)
        self.assertEqual(self.post(f'/api/requests/{rid}/decision', {'action': 'submit'}, client, headers).status_code, 200)
        self.assertEqual(self.approve(rid).status_code, 200)
        self.assertEqual(self.row(rid)['status'], 'approved')
        with unit(True) as s:
            admin = s.scalar(select(User).where(User.username == 'admin'))
            uzs = s.get(Account, self.uzs)
            block = Account(name='Блочный счёт UZS', kind='block', currency='UZS', company_id=uzs.company_id, opening=0,
                            opening_date=date(2000, 1, 1), allow_overdraft=False, created_by=admin.id)
            s.add(block)
            s.flush()
            entry = Ledger(account_id=uzs.id, to_account_id=block.id, kind='transfer', amount=UZS_TO_BLOCK, date=today(),
                           reference='PP-B', counterparty='Перевод на блочный счёт', note='Конвертация версии 2.37',
                           creator_id=admin.id)
            s.add(entry)
            s.flush()
            conversion = CurrencyConversion(
                company_id=uzs.company_id, request_id=rid, source_account_id=uzs.id, target_account_id=self.usd,
                block_account_id=block.id, planned_amount=200000, planned_rate='12800.00', planned_uzs=UZS_TO_BLOCK,
                fee_percent='0.00', planned_fee=0, block_amount=UZS_TO_BLOCK, fee_category_id=fee.json()['id'], state=state,
                block_date=today(), block_reference='PP-B', block_ledger_id=entry.id, created_by=admin.id)
            if state == 'credited':
                # Банк продал 25 500 000.00 сумов и взял 40 000.00 комиссии; 60 000.00 остались на блочном счёте.
                conversion.sold_uzs, conversion.actual_fee, conversion.credited_amount = 2_550_000_000, 4_000_000, 199_200
                conversion.credit_date, conversion.rate = today(), '12801.61'
            s.add(conversion)
            s.flush()
            self.block, self.conversion = block.id, conversion.id
        return rid

    def legacy_return(self, rid, client, reason='Банк вернул сумы с блочного счёта', **body):
        payload = {'request_version': self.version_of(rid), 'date': self.date, 'reason': reason, **body}
        return self.post(f'/api/treasury/requests/{rid}/legacy-return', payload, *client)

    def test_blocked_legacy_conversion_is_returned_by_management_and_unblocks_the_request(self):
        rid = self.legacy_setup()
        self.assertEqual(self.balance(self.uzs), 5_000_000_000 - UZS_TO_BLOCK)
        self.assertEqual(self.treasury(rid)['fx']['legacy'], {'leftover': '25600000.00', 'can_return': True})
        closed = self.post(f'/api/requests/{rid}/decision', {'action': 'close', 'note': 'Закрываем без оплаты по ошибке'},
                           *self.stage_user('finance'))
        self.assertEqual(closed.status_code, 409, closed.text)
        self.assertIn('блочном', closed.json()['detail'])
        payer = self.make_user('accountant', 'payer')
        self.assertFalse(self.treasury(rid, payer)['fx']['legacy']['can_return'])
        self.assertEqual(self.legacy_return(rid, payer).status_code, 403)
        finance = self.stage_user('finance')
        stale = self.legacy_return(rid, finance, request_version=self.version_of(rid) + 1)
        self.assertEqual(stale.status_code, 409, stale.text)
        future = self.legacy_return(rid, finance, date=str(today() + timedelta(days=1)))
        self.assertEqual(future.status_code, 422, future.text)
        self.assertEqual(self.legacy_return(rid, finance, reason='коротко').status_code, 422)
        returned = self.legacy_return(rid, finance)
        self.assertEqual(returned.status_code, 200, returned.text)
        self.assertIsNone(returned.json()['fx']['legacy'])
        self.assertEqual((self.balance(self.block), self.balance(self.uzs)), (0, 5_000_000_000))
        with unit() as s:
            conversion = s.get(CurrencyConversion, self.conversion)
            entry = s.get(Ledger, conversion.return_ledger_id)
            self.assertEqual((conversion.state, conversion.returned_uzs, conversion.return_date), ('cancelled', UZS_TO_BLOCK, today()))
            self.assertEqual((entry.kind, entry.account_id, entry.to_account_id, entry.amount, entry.reference),
                             ('transfer', self.block, self.uzs, UZS_TO_BLOCK, f'FX-{self.conversion}-RETURN'))
            return_id = entry.id
        self.assertEqual(self.legacy_return(rid, finance).status_code, 409)
        # Операция возврата — часть документа 2.37: отдельно её не сторнируют.
        reversed_ = self.post(f'/api/ledger/{return_id}/reverse', {'reason': 'Попытка отдельного сторно возврата'})
        self.assertEqual(reversed_.status_code, 409, reversed_.text)
        # Сумы больше не на блочном счёте: заявку снимают действием «Удалить», история и документы сохраняются.
        deleted = self.post(f'/api/requests/{rid}/delete', {'version': self.version_of(rid), 'reason': 'Поставка отменена поставщиком'},
                            *finance)
        self.assertEqual(deleted.status_code, 200, deleted.text)

    def test_credited_legacy_conversion_returns_only_the_leftover_and_keeps_bought_currency(self):
        rid = self.legacy_setup('credited')
        view = self.treasury(rid)['fx']
        self.assertEqual((view['bought'], view['legacy']['leftover']), ('1992.00', '60000.00'))
        returned = self.legacy_return(rid, self.stage_user('finance'))
        self.assertEqual(returned.status_code, 200, returned.text)
        self.assertEqual(returned.json()['fx']['bought'], '1992.00')
        with unit() as s:
            conversion = s.get(CurrencyConversion, self.conversion)
            self.assertEqual((conversion.state, conversion.returned_uzs), ('credited', 6_000_000))
        self.assertEqual(self.balance(self.block), UZS_TO_BLOCK - 6_000_000)

    def test_requester_without_account_access_does_not_see_the_uzs_leftover(self):
        author = self.make_user('employee', 'requester')
        rid = self.legacy_setup(author=author)
        self.assertIsNone(self.treasury(rid, author)['fx']['legacy'])
        self.assertEqual(self.treasury(rid)['fx']['legacy']['leftover'], '25600000.00')
        self.assertEqual(self.legacy_return(rid, author).status_code, 403)

    def test_a_2_37_plan_without_money_does_not_block_changing_the_request_account(self):
        self.uzs = self.account('Сумовой расчётный счёт', 'bank', 'UZS', '50000000.00')
        self.usd = self.account('Валютный счёт USD', 'bank', 'USD', '0.00')
        second = self.account('Второй валютный счёт USD', 'bank', 'USD', '0.00')
        fee = self.post('/api/categories', {'name': 'Комиссия банка за конвертацию', 'type': 'outcome', 'activity': 'operating'}).json()['id']
        body = self.request_body('2000', purpose='Оплата инвойса нерезиденту', account=self.usd, counterparty='Supplier GmbH')
        created = self.post('/api/requests', body)
        self.assertEqual(created.status_code, 200, created.text)
        rid = created.json()['id']
        with unit(True) as s:
            admin = s.scalar(select(User).where(User.username == 'admin'))
            uzs = s.get(Account, self.uzs)
            s.add(CurrencyConversion(company_id=uzs.company_id, request_id=rid, source_account_id=uzs.id, target_account_id=self.usd,
                                     planned_amount=200000, planned_rate='12800.00', planned_uzs=UZS_TO_BLOCK, fee_percent='0.00',
                                     planned_fee=0, block_amount=UZS_TO_BLOCK, fee_category_id=fee, state='planned', created_by=admin.id))
        edited = self.client.put(f'/api/requests/{rid}', headers=self.h,
                                 json={**self.request_body('2000', purpose='Оплата инвойса нерезиденту', account=second,
                                                           counterparty='Supplier GmbH'), 'version': self.version_of(rid),
                                       'reason': 'Оплата пойдёт со второго валютного счёта'})
        self.assertEqual(edited.status_code, 200, edited.text)
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(CurrencyConversion)), 0)
            self.assertEqual(s.get(PaymentRequest, rid).account_id, second)

    def test_return_date_cannot_precede_the_block_transfer(self):
        rid = self.legacy_setup()
        early = self.legacy_return(rid, self.stage_user('finance'), date=str(today() - timedelta(days=1)))
        self.assertEqual(early.status_code, 422, early.text)
        self.assertEqual(self.balance(self.block), UZS_TO_BLOCK)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(LegacyBlockAccountTests(name) for name in LegacyBlockAccountTests.__dict__ if name.startswith('test_'))


if __name__ == '__main__':
    unittest.main()
