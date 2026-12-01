"""2.40.0: защиты от второго расхода, когда заявка осталась на старом банке, а платёж прошёл через другой.

G1 — списание без заявки не проводится автоматически, если на другом банковском счёте той же компании и валюты
есть открытая заявка с той же суммой и ИНН. G2 — ручной «Факт оплаты» не записывает расход второй раз, если
списание по заявке уже учтено подтверждённой выпиской как «Не распределено». Синтетические данные.
"""
import unittest
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select

from tests.test_bank_statement_unallocated_out import UnallocatedOutTests
from app.bank_statement_suspense import REQUEST_OTHER_BANK
from app.bank_statement_unallocated_out import classify_unallocated_out, process_unallocated_out
from app.db import Account, Category, Ledger, PaymentRequest
from app.db import unit
from app.payment_guards import posted_statement_debit, refuse_posted_statement_debit


class PaymentGuardTests(UnallocatedOutTests):
    def other_bank(self, s, account, currency='UZS', name='Synthetic old bank'):
        other = Account(company_id=account.company_id, name=name, kind='bank', currency=currency, opening=100000000,
                        opening_date=account.opening_date, created_by=account.created_by)
        s.add(other)
        s.flush()
        return other

    def request_on(self, s, user, account, category, status='approved', inn='300000002', amount=60000, approved=None):
        req = PaymentRequest(creator_id=user.id, category_id=category.id, account_id=account.id, counterparty='Synthetic supplier',
                             counterparty_inn=inn, amount=amount, due_date=datetime.now().date(), purpose='Synthetic request',
                             status=status, approved_at=approved)
        s.add(req)
        s.flush()
        return req

    def test_open_request_on_another_bank_posts_the_debit_to_sort_and_a_paid_one_keeps_it_in_review(self):
        with unit(True) as s:
            batch, lines, account, user, cat = self.prepare_out(s)
            line = lines[0]
            old = self.other_bank(s, account)
            req = self.request_on(s, user, old, cat)
            # 2.44.0: the money left this bank, so the debit is posted «На разбор»; the request is linked after its bank is changed.
            decision = classify_unallocated_out(s, batch, lines, account, user, cat.id)[line.id]
            self.assertEqual((decision['status'], decision['suspense_hint'], decision['category_id']),
                             ('outgoing_candidate', REQUEST_OTHER_BANK, cat.id))
            # Оплаченная без подтверждения выпиской своего банка — по-прежнему держит строку на проверке.
            req.status = 'paid'
            s.flush()
            decision = classify_unallocated_out(s, batch, lines, account, user, cat.id)[line.id]
            self.assertEqual(decision['status'], 'review')
            self.assertIn('проверьте, каким банком она оплачена', decision['reason'])
            req.status = 'approved'
            # Другой ИНН или другая валюта — не мешают.
            for change in ({'counterparty_inn': '300000099'},):
                for key, value in change.items():
                    setattr(req, key, value)
                s.flush()
                self.assertEqual(classify_unallocated_out(s, batch, lines, account, user, cat.id)[line.id]['status'], 'outgoing_candidate', change)
                req.status, req.counterparty_inn = 'approved', '300000002'
            req.account_id = self.other_bank(s, account, currency='USD', name='Synthetic USD bank').id
            s.flush()
            self.assertEqual(classify_unallocated_out(s, batch, lines, account, user, cat.id)[line.id]['status'], 'outgoing_candidate')

    def test_manual_payment_is_refused_when_the_statement_already_posted_the_debit(self):
        with unit(True) as s:
            batch, lines, account, user, cat = self.prepare_out(s, status='committed')
            self.assertEqual(process_unallocated_out(s, batch, lines, account, user, cat.id)['auto_outgoing_posted'], 1)
            entry = s.scalar(select(Ledger))
            old = self.other_bank(s, account)
            req = self.request_on(s, user, old, cat, approved=datetime.combine(lines[0].date - timedelta(days=1), datetime.min.time()))
            self.assertEqual(posted_statement_debit(s, req)[0].id, entry.id)
            with self.assertRaises(HTTPException) as refused:
                refuse_posted_statement_debit(s, req)
            self.assertEqual(refused.exception.status_code, 409)
            self.assertIn(f'операция № {entry.id}', refused.exception.detail)
            self.assertIn('Заявки, уже оплаченные банком', refused.exception.detail)
            # 2.44.0: утверждена позже списания — списание «На разбор» всё равно может быть этой оплатой
            # (банк заплатил раньше): ручной факт отклоняется с подсказкой вернуть строку на проверку.
            req.approved_at = datetime.combine(lines[0].date + timedelta(days=1), datetime.min.time())
            s.flush()
            self.assertEqual(posted_statement_debit(s, req)[0].id, entry.id)
            with self.assertRaises(HTTPException) as early:
                refuse_posted_statement_debit(s, req)
            self.assertIn('раньше утверждения заявки', early.exception.detail)
            self.assertIn('Вернуть на проверку', early.exception.detail)
            req.approved_at = datetime.combine(lines[0].date - timedelta(days=1), datetime.min.time())
            # Списанию поставили статью — это другой расход, защита его больше не учитывает.
            ordinary = s.scalar(select(Category).where(Category.company_id == self.company, Category.type == 'outcome',
                                                       Category.activity != 'unclassified'))
            entry.category_id = ordinary.id
            s.flush()
            self.assertIsNone(posted_statement_debit(s, req))
            entry.category_id = cat.id
            # Сторнированное списание не учитывается.
            s.add(Ledger(account_id=account.id, category_id=cat.id, kind='in', amount=entry.amount, date=entry.date,
                         counterparty='', reference='REV', note='', creator_id=user.id, reversal_of=entry.id))
            s.flush()
            self.assertIsNone(posted_statement_debit(s, req))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(PaymentGuardTests(name) for name in PaymentGuardTests.__dict__ if name.startswith('test_'))


if __name__ == '__main__':
    unittest.main()
