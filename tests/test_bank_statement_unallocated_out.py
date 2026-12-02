"""Synthetic bank-debit tests; no real files or production data."""
import unittest
from datetime import date, datetime, timedelta
from fastapi import HTTPException
from sqlalchemy import select

from tests.test_bank_statement_incoming import IncomingTests
from app.bank_statement_unallocated_out import classify_unallocated_out, process_unallocated_out
from app.bank_statement_suspense import FEE, NO_INN, OWN_OUT, REQUEST
from app.cash_report import report
from app.db import Budget, Category, Ledger, PaymentRequest, User, engine, unit
from app.services import account_balance
from app.security import scope_user


class UnallocatedOutTests(IncomingTests):
    def prepare_out(self,s,count=1,status='preview'):
        batch,lines,account,user,_=self.prepared(s,count,status)
        category=Category(company_id=self.company,name='Synthetic unallocated expense',
                          type='outcome',activity='unclassified',cost_group='other')
        s.add(category)
        for line in lines:line.direction='out';line.correspondent_name='Synthetic supplier';line.purpose='Synthetic goods payment'
        s.flush()
        return batch,lines,account,user,category

    def test_external_debit_is_previewed_without_write_then_posted_once(self):
        with unit(True) as s:
            batch,lines,account,user,cat=self.prepare_out(s)
            before=account_balance(s,account)
            preview=classify_unallocated_out(s,batch,lines,account,user,unallocated=True)[lines[0].id]
            self.assertEqual((preview['status'],preview['category_id'],preview['category_source']),
                             ('outgoing_candidate',None,'unclassified_out'))
            self.assertIsNone(s.scalar(select(Ledger.id)))
            self.assertEqual(process_unallocated_out(s,batch,lines,account,user)['review'],1)
            self.assertEqual(account_balance(s,account),before)
            self.assertEqual(process_unallocated_out(s,batch,lines,account,user,cat.id)['auto_outgoing_posted'],1)
            self.assertEqual(account_balance(s,account),before-60000)
            entry=s.scalar(select(Ledger))
            self.assertEqual((entry.kind,entry.category_id,entry.amount),('out',cat.id,60000))
            self.assertEqual(process_unallocated_out(s,batch,lines,account,user,cat.id),{})
            data=report(s,2026,'UZS',self.company,as_of=date.fromisoformat(self.date))
            self.assertEqual(next(g for g in data['groups'] if g['activity']=='unclassified')['values'][8],'-600.00')

    def test_distinct_documents_equal_amount_are_two_debits(self):
        with unit(True) as s:
            batch,lines,account,user,cat=self.prepare_out(s,count=2)
            before=account_balance(s,account)
            self.assertTrue(all(d['status']=='outgoing_candidate' for d in
                classify_unallocated_out(s,batch,lines,account,user,cat.id).values()))
            self.assertEqual(process_unallocated_out(s,batch,lines,account,user,cat.id)['auto_outgoing_posted'],2)
            self.assertEqual(account_balance(s,account),before-120000)
            self.assertEqual(len(list(s.scalars(select(Ledger)))),2)

    def test_bank_payer_cannot_post_without_reviewed_decision(self):
        self.stage_user('check')
        with unit(True) as s:
            batch,lines,account,user,cat=self.prepare_out(s)
            user=s.scalar(select(User).where(User.username=='checker'))
            scope_user(user,'accountant')
            self.assertEqual(classify_unallocated_out(s,batch,lines,account,user,cat.id)[lines[0].id]['status'],'outgoing_candidate')
            self.assertEqual(process_unallocated_out(s,batch,lines,account,user,cat.id)['review'],1)
            self.assertIsNone(s.scalar(select(Ledger.id)))

    def decided(self,s,batch,lines,account,user,cat):
        result=classify_unallocated_out(s,batch,lines,account,user,cat.id)[lines[0].id]
        return result['status'],result.get('suspense_hint'),result.get('category_id')

    def test_own_inn_missing_inn_known_own_account_or_transfer_are_posted_to_sort(self):
        # 2.44.0: the money left the bank, so the debit is posted «На разбор» with a hint instead of waiting.
        with unit(True) as s:
            batch,lines,account,user,cat=self.prepare_out(s)
            line=lines[0]
            line.correspondent_inn=''
            self.assertEqual(self.decided(s,batch,lines,account,user,cat),('outgoing_candidate',NO_INN,cat.id))
            line.correspondent_inn=batch.owner_inn
            self.assertEqual(self.decided(s,batch,lines,account,user,cat),('outgoing_candidate',OWN_OUT,cat.id))
            line.correspondent_inn='300000002';line.correspondent_account=batch.account_number
            self.assertEqual(self.decided(s,batch,lines,account,user,cat),('outgoing_candidate',OWN_OUT,cat.id))
            for purpose in ('Пополнение корпоративной карты','Пополнение корп.пл.карты'):
                line.correspondent_account='20200000000000000002';line.purpose=purpose
                self.assertEqual(self.decided(s,batch,lines,account,user,cat),('outgoing_candidate',OWN_OUT,cat.id))
            self.assertIsNone(s.scalar(select(Ledger.id)))
            before=account_balance(s,account)
            self.assertEqual(process_unallocated_out(s,batch,lines,account,user,cat.id)['auto_outgoing_posted'],1)
            entry=s.scalar(select(Ledger))
            self.assertEqual((entry.kind,entry.category_id,entry.amount,entry.to_account_id),('out',cat.id,60000,None))
            self.assertEqual((line.status,line.reason,account_balance(s,account)),('auto_outgoing_posted',OWN_OUT,before-60000))

    def test_possible_commissions_percent_or_request_reference_are_posted_to_sort(self):
        with unit(True) as s:
            batch,lines,account,user,cat=self.prepare_out(s)
            line=lines[0]
            for purpose in ('Погаш. ком. SWIFT', 'Комиссия банка', 'Начисленные %%',
                            'Оплата процентов', 'Оплата по тарифу bank fee',
                            'Расчетно-кассовое обслуживание'):
                line.purpose=purpose
                self.assertEqual(self.decided(s,batch,lines,account,user,cat),('outgoing_candidate',FEE,cat.id),purpose)
            # A request number the program cannot find (or cannot link) still waits for a person.
            line.purpose='Test CF-00005'
            decision=classify_unallocated_out(s,batch,lines,account,user,cat.id)[line.id]
            self.assertEqual((decision['status'],decision['reason']),('review','Возможно списание по заявке: требуется проверка.'))
            self.assertIsNone(s.scalar(select(Ledger.id)))

    def test_possible_open_request_is_posted_to_sort_and_a_paid_one_stays_review(self):
        with unit(True) as s:
            batch,lines,account,user,cat=self.prepare_out(s)
            req=PaymentRequest(creator_id=user.id,category_id=cat.id,account_id=account.id,
                counterparty=lines[0].correspondent_name,counterparty_inn='',amount=lines[0].amount,
                due_date=lines[0].date+timedelta(days=1),purpose='Synthetic request',status='draft')
            s.add(req);s.flush()
            # A request without an INN cannot be linked to a posted debit afterwards: the pair waits for a person.
            decision=classify_unallocated_out(s,batch,lines,account,user,cat.id)[lines[0].id]
            self.assertEqual((decision['status'],decision['reason']),('review','Похожая заявка требует проверки перед списанием.'))
            # A request that is not approved yet could not be linked afterwards (the bank paid before the approval).
            req.counterparty_inn=lines[0].correspondent_inn;s.flush()
            self.assertEqual(classify_unallocated_out(s,batch,lines,account,user,cat.id)[lines[0].id]['status'],'review')
            # Approved after the bank date: the same wait.
            req.due_date-=timedelta(days=90);req.status='approved'
            req.approved_at=datetime.combine(lines[0].date+timedelta(days=1),datetime.min.time());s.flush()
            self.assertEqual(classify_unallocated_out(s,batch,lines,account,user,cat.id)[lines[0].id]['status'],'review')
            # Approved not later than the bank date, the same payee and amount: the debit is posted «На разбор»
            # and linked to the request afterwards without a second expense.
            req.approved_at=datetime.combine(lines[0].date-timedelta(days=1),datetime.min.time());s.flush()
            self.assertEqual(self.decided(s,batch,lines,account,user,cat),('outgoing_candidate',REQUEST,cat.id))
            # A debit without an INN and a request of the same amount: the same wait.
            inn=lines[0].correspondent_inn;lines[0].correspondent_inn='';s.flush()
            self.assertEqual(classify_unallocated_out(s,batch,lines,account,user,cat.id)[lines[0].id]['status'],'review')
            lines[0].correspondent_inn=inn;s.flush()
            # A paid request whose payment no bank line proves may be this debit recorded by hand: never twice.
            req.status='paid';s.flush()
            self.assertEqual(classify_unallocated_out(s,batch,lines,account,user,cat.id)[lines[0].id]['status'],'review')
            self.assertEqual(process_unallocated_out(s,batch,lines,account,user,cat.id)['review'],1)
            self.assertIsNone(s.scalar(select(Ledger.id)))

    def test_prior_same_document_changed_amount_or_inn_and_manual_ledger_stay_review(self):
        with unit(True) as s:
            prior,prior_lines,account,user,cat=self.prepare_out(s,status='committed')
            # Second fixture uses a distinct synthetic system category name.
            s.delete(cat);s.flush()
            batch,lines,account,user,cat=self.prepare_out(s)
            lines[0].amount+=100;lines[0].correspondent_inn='300000003';lines[0].fingerprint='f'*64;s.flush()
            self.assertEqual(classify_unallocated_out(s,batch,lines,account,user,cat.id)[lines[0].id]['status'],'review')
            prior_lines[0].document_number='DIFFERENT';s.flush()
            existing=Ledger(account_id=account.id,category_id=cat.id,kind='out',amount=60000,
                date=lines[0].date,counterparty='Synthetic supplier',reference=lines[0].document_number,
                note='Synthetic existing entry',creator_id=user.id)
            s.add(existing);s.flush()
            self.assertEqual(process_unallocated_out(s,batch,lines,account,user,cat.id)['review'],1)
            self.assertEqual(len(list(s.scalars(select(Ledger)))),1)

    def test_reversed_existing_transaction_never_posts_again(self):
        with unit(True) as s:
            batch,lines,account,user,cat=self.prepare_out(s)
            old=Ledger(account_id=account.id,category_id=cat.id,kind='out',amount=lines[0].amount,
                date=lines[0].date,counterparty='Synthetic supplier',reference='DOC-0',note='',creator_id=user.id)
            s.add(old);s.flush()
            reverse=Ledger(account_id=account.id,category_id=cat.id,kind='in',amount=old.amount,
                date=old.date,counterparty='',reference='REV-OLD',note='',creator_id=user.id,reversal_of=old.id)
            s.add(reverse);s.flush()
            self.assertEqual(process_unallocated_out(s,batch,lines,account,user,cat.id)['review'],1)
            self.assertEqual(len(list(s.scalars(select(Ledger)))),2)

    def test_rights_opening_bad_source_and_wrong_category_are_enforced(self):
        with unit(True) as s:
            batch,lines,account,user,cat=self.prepare_out(s)
            line=lines[0]
            batch.opening+=1
            self.assertEqual(classify_unallocated_out(s,batch,lines,account,user,cat.id)[line.id]['status'],'review')
            batch.opening-=1;batch.source_ready=False
            self.assertEqual(classify_unallocated_out(s,batch,lines,account,user,cat.id)[line.id]['status'],'review')
            batch.source_ready=True;user._permissions=frozenset({'ledger','pay_cash'})
            self.assertEqual(process_unallocated_out(s,batch,lines,account,user,cat.id)['review'],1)
            del user._permissions
            with self.assertRaises(HTTPException):classify_unallocated_out(s,batch,lines,account,user,999999)
            ordinary=s.scalar(select(Category).where(Category.company_id==self.company,Category.type=='outcome',Category.activity!='unclassified'))
            with self.assertRaises(HTTPException):classify_unallocated_out(s,batch,lines,account,user,ordinary.id)
            self.assertIsNone(s.scalar(select(Ledger.id)))

    def test_hard_budget_and_reserved_funds_cannot_be_bypassed(self):
        with unit(True) as s:
            batch,lines,account,user,cat=self.prepare_out(s)
            s.add(Budget(category_id=cat.id,month=self.month,currency='UZS',amount=0,mode='hard',source='Synthetic'))
            s.flush()
            self.assertEqual(process_unallocated_out(s,batch,lines,account,user,cat.id)['review'],1)
            self.assertIsNone(s.scalar(select(Ledger.id)))
            budget=s.scalar(select(Budget).where(Budget.category_id==cat.id));budget.amount=100000000;s.flush()
            req=PaymentRequest(creator_id=user.id,category_id=cat.id,account_id=account.id,counterparty='Other supplier',
                counterparty_inn='300000099',amount=account.opening,due_date=date.fromisoformat(self.date)+timedelta(days=1),
                purpose='Synthetic approved obligation',status='approved')
            s.add(req);s.flush()
            self.assertEqual(process_unallocated_out(s,batch,lines,account,user,cat.id)['review'],1)
            self.assertIsNone(s.scalar(select(Ledger.id)))

    def test_distinct_prior_document_can_be_followed_by_equal_amount(self):
        with unit(True) as s:
            old,old_lines,account,user,cat=self.prepare_out(s,status='committed')
            self.assertEqual(process_unallocated_out(s,old,old_lines,account,user,cat.id)['auto_outgoing_posted'],1)
            # Reuse the same company-scoped system article.
            from app.bank_statement_models import BankStatementBatch, BankStatementLine
            batch=BankStatementBatch(company_id=self.company,account_id=account.id,created_by=user.id,
                filename='second.xls',sha256='b'*64,account_number=old.account_number,owner_name=old.owner_name,
                owner_inn=old.owner_inn,currency='UZS',period_from=old.period_from,period_to=old.period_to,
                opening=old.opening,closing=old.closing,debit_total=60000,credit_total=0,balance_matches=True,
                declared_totals_match=True,source_ready=True,status='preview')
            s.add(batch);s.flush()
            line=BankStatementLine(company_id=self.company,batch_id=batch.id,account_id=account.id,line=6,
                date=old_lines[0].date,direction='out',amount=60000,document_number='DOC-1',
                correspondent_mfo='00014',correspondent_account='20200000000000000002',
                correspondent_name='Synthetic supplier',correspondent_inn='300000002',purpose='Synthetic goods payment',
                fingerprint='f'*64,occurrence=1,status='review',include_in_daily=True)
            s.add(line);s.flush()
            self.assertEqual(classify_unallocated_out(s,batch,[line],account,user,cat.id)[line.id]['status'],'outgoing_candidate')
            self.assertEqual(process_unallocated_out(s,batch,[line],account,user,cat.id)['auto_outgoing_posted'],1)
            self.assertEqual(len(list(s.scalars(select(Ledger)))),2)

    def test_paid_request_is_ignored_only_when_prior_bank_link_is_proven_active(self):
        with unit(True) as s:
            old,old_lines,account,user,cat=self.prepare_out(s,status='committed')
            req=PaymentRequest(creator_id=user.id,category_id=cat.id,account_id=account.id,
                counterparty='Synthetic supplier',counterparty_inn='300000002',amount=60000,
                due_date=old_lines[0].date,purpose='Synthetic request',status='paid')
            s.add(req);s.flush()
            entry=Ledger(account_id=account.id,category_id=cat.id,kind='out',amount=60000,
                date=old_lines[0].date,counterparty='Synthetic supplier',reference='DOC-0',
                note='',creator_id=user.id,request_id=req.id)
            s.add(entry);s.flush()
            old_lines[0].status='auto_paid';old_lines[0].ledger_id=entry.id;old_lines[0].request_id=req.id
            from app.bank_statement_models import BankStatementBatch, BankStatementLine
            batch=BankStatementBatch(company_id=self.company,account_id=account.id,created_by=user.id,
                filename='new.xls',sha256='c'*64,account_number=old.account_number,owner_name=old.owner_name,
                owner_inn=old.owner_inn,currency='UZS',period_from=old.period_from,period_to=old.period_to,
                opening=old.opening,closing=old.closing,debit_total=60000,credit_total=0,balance_matches=True,
                declared_totals_match=True,source_ready=True,status='preview')
            s.add(batch);s.flush()
            line=BankStatementLine(company_id=self.company,batch_id=batch.id,account_id=account.id,line=6,
                date=old_lines[0].date,direction='out',amount=60000,document_number='DOC-NEW',
                correspondent_mfo='00014',correspondent_account='20200000000000000002',
                correspondent_name='Synthetic supplier',correspondent_inn='300000002',purpose='Synthetic payment',
                fingerprint='d'*64,occurrence=1,status='review',include_in_daily=True)
            s.add(line);s.flush()
            self.assertEqual(classify_unallocated_out(s,batch,[line],account,user,cat.id)[line.id]['status'],'outgoing_candidate')
            old_lines[0].uncertain=True;s.flush()
            self.assertEqual(classify_unallocated_out(s,batch,[line],account,user,cat.id)[line.id]['status'],'review')


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(UnallocatedOutTests(name) for name in UnallocatedOutTests.__dict__ if name.startswith('test_'))


def tearDownModule():
    engine.dispose()
