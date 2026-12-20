"""Synthetic end-to-end bank import tests; never connect to production."""
import unittest
import json
from datetime import timedelta
from unittest.mock import patch
from sqlalchemy import func, select

from tests.test_site import SiteTests
from tests.test_bank_period_parser import raw, workbook, daily_workbook, numeric_export
from tests import test_bank_statement_parser as html_fixture
from app.bank_statement_models import BankStatementBatch, BankStatementLine
from app.db import PaymentRequest, Ledger, Account, Company, CompanyUser, Setting, User, unit, engine
from app.section_access import key


class BankStatementTests(SiteTests):
    def setUp(self):
        super().setUp()
        self.payer = self.make_user('accountant', 'statement_payer')
        self.counter = 0

    def approved(self, amount='600'):
        self.budget('100000')
        response = self.request(amount)
        self.assertEqual(response.status_code, 200, response.text)
        rid = response.json()['id']
        with unit(True) as s:
            s.get(PaymentRequest, rid).counterparty_inn = '300000002'
        result = self.approve(rid)
        self.assertEqual(result.status_code, 200, result.text)
        return rid

    def source(self, rows=None, ready=True):
        if rows is None:
            rows = [self.bank_row()]
        return {'account_number':'20200000000000000001', 'owner_name':'Test', 'owner_inn':'300000001',
                'period_from':self.date, 'period_to':self.date, 'opening_balance':'1000.00',
                'closing_balance':'400.00', 'debit_total':'600.00', 'credit_total':'0.00',
                'balance_matches':ready, 'declared_totals_match':ready, 'ready':ready, 'rows':rows}

    def bank_row(self, number='1', date=None, amount='600.00', inn='300000002', line=6):
        return {'line':line,'date':date or self.date,'document_number':number,'correspondent_mfo':'00014',
                'correspondent_account':'20200000000000000002','correspondent_name':'Supplier',
                'correspondent_inn':inn,'purpose':'Оплата по договору', 'debit':amount, 'credit':'0.00',
                'amount':amount,'direction':'out'}

    def preview(self, source, params=None):
        self.counter += 1
        if params is None:
            params = {'account_id': self.acc, 'currency': 'UZS'}
        with patch('app.bank_statement_api.parse_bank_statement', return_value=source):
            cl, headers = self.payer
            return cl.post('/api/bank-statements/preview', params=params,
                           content=f'synthetic-{self.counter}'.encode(), headers={**headers, 'X-Filename':'test.xls'})

    def commit(self, id, **kwargs):
        cl, headers = self.payer
        return cl.post(f'/api/bank-statements/{id}/commit',headers=headers,
                       json=kwargs or {'confirm_account':True,'confirm_currency':True})

    def xlsx_upload(self, content, filename='Synthetic.XLSX', currency='UZS'):
        client, headers = self.payer
        return client.post('/api/bank-statements/preview', params={'account_id': self.acc, 'currency': currency},
                           content=content, headers={**headers, 'X-Filename': filename})

    def test_link_existing_payment_in_draft_with_different_date(self):
        rid = self.approved()
        with unit(True) as s:
            req = s.get(PaymentRequest, rid)
            req.status = 'paid'
            entry = Ledger(account_id=self.acc, category_id=req.category_id, kind='out',
                           amount=req.amount, date=req.due_date + timedelta(days=2),
                           reference='existing', request_id=rid, creator_id=req.creator_id)
            s.add(entry)
            s.flush()
            eid, day, version = entry.id, str(entry.date), req.version
        source = self.source()
        draft = self.preview(source).json()
        row = draft['rows'][0]
        client, headers = self.payer
        path = f"/api/bank-statements/lines/{row['id']}"
        body = dict(request_id=rid, request_version=version, payment_date=day,
                    confirm=True, note='Verified contract and bank receipt')
        with unit(True) as s:
            payer_id = s.get(BankStatementBatch, draft['id']).created_by
            s.get(User, payer_id).role = 'finance'
        found = client.get(path + '/candidates?draft=true', headers=headers)
        self.assertEqual(found.status_code, 200, found.text)
        self.assertEqual(found.json()['items'][0]['date'], day)
        response = client.post(path + '/match?draft=true', headers=headers, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        response = client.post(f"/api/bank-statements/{draft['id']}/resume", headers=headers, json={})
        linked = response.json()['rows'][0]
        self.assertEqual((linked['status'], linked['request_id'], linked['ledger_id']), ('manual_match', rid, eid))
        with unit() as s:
            self.assertEqual(list(s.scalars(select(Ledger.id).where(Ledger.request_id == rid))), [eid])

    def test_xlsx_upload_creates_one_resumable_preview_without_posting(self):
        book = workbook()
        book.active['A3'] = 'Счет: 20214000111111111111 OOO UZGERMED TEST ИНН: 111000222'
        content = raw(book)
        rid = self.approved()
        with unit() as s:
            ledger_before = s.scalar(select(func.count()).select_from(Ledger))

        first = self.xlsx_upload(content)
        self.assertEqual(first.status_code, 200, first.text)
        draft = first.json()
        self.assertEqual((draft['status'], draft['filename']), ('preview', 'Synthetic.XLSX'))
        statement = draft['statement']
        self.assertEqual((statement['period_from'], statement['period_to']), ('2025-04-01', '2025-04-05'))
        self.assertEqual((statement['opening_balance'], statement['credit_total'], statement['debit_total'],
                          statement['closing_balance']), ('25.00', '30.15', '10.00', '45.15'))
        rows = draft['rows']
        self.assertEqual([(r['document_number'], r['direction'], r['amount']) for r in rows],
                         [('0008', 'in', '30.15'), ('77', 'out', '10.00')])
        self.assertTrue(all(r['ledger_id'] is None for r in rows))
        repeated = self.xlsx_upload(content)
        self.assertEqual(repeated.status_code, 200, repeated.text)
        client, headers = self.payer
        resumed = client.post(f"/api/bank-statements/{draft['id']}/resume", json={}, headers=headers)
        self.assertEqual(resumed.status_code, 200, resumed.text)
        for response in (repeated, resumed):
            self.assertEqual(response.json()['id'], draft['id'])
            self.assertEqual(response.json()['statement'], statement)
            self.assertEqual([r['id'] for r in response.json()['rows']], [r['id'] for r in rows])
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(BankStatementBatch)), 1)
            self.assertEqual(s.scalar(select(func.count()).select_from(BankStatementLine)), 2)
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger)), ledger_before)
            self.assertEqual(s.get(PaymentRequest, rid).status, 'approved')

    def test_exported_numeric_cells_preview_twice_and_reject_an_already_saved_file(self):
        from openpyxl.utils.datetime import to_excel
        book = workbook()
        book.active['A3'] = 'Счет: 20214000111111111111 OOO UZGERMED TEST ИНН: 111000222'
        book.active['F7'] = 123456789
        data = numeric_export(book, A6=str(to_excel(book.active['A6'].value)), B7='7.7E1', F7='1.23456789E8')
        with unit() as s:
            before = list(s.scalars(select(Ledger.id)))
        first = self.xlsx_upload(data)
        self.assertEqual(first.status_code, 200, first.text)
        draft = first.json()
        self.assertEqual(draft['status'], 'preview')
        self.assertEqual(draft['rows'][1]['document_number'], '77')
        self.assertEqual(self.xlsx_upload(data).json()['id'], draft['id'])
        with unit(True) as s:
            # Simulate an existing confirmed batch without posting a transaction.
            s.get(BankStatementBatch, draft['id']).status = 'committed'
        self.assertEqual(self.xlsx_upload(data).status_code, 409)
        with unit() as s:
            self.assertEqual(list(s.scalars(select(Ledger.id))), before)
            self.assertEqual(s.scalar(select(func.count()).select_from(BankStatementBatch)), 1)
            self.assertEqual(s.scalar(select(func.count()).select_from(BankStatementLine)), 2)

    def test_bad_date_reports_location_without_creating_a_preview(self):
        book = workbook()
        book.active['A6'] = 'Private data'
        result = self.xlsx_upload(raw(book))
        self.assertEqual(result.status_code, 422)
        self.assertRegex(result.json()['detail'], r'Строка 6 .*A6.*ДД.ММ.ГГГГ')
        self.assertNotIn('Private data', result.text)
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(BankStatementBatch)), 0)
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger)), 0)

    def test_file_size_limit_is_distinct_from_an_unknown_request_size(self):
        from app.bank_statement_parser import MAX_BYTES
        client, headers = self.payer
        for path in ('preview', 'compare-period'):
            for size, message in ((str(MAX_BYTES+1), 'Файл больше 5 МБ.'),
                                  ('invalid', 'Не удалось определить размер файла выписки.'),
                                  (str(MAX_BYTES), None)):
                result = client.post('/api/bank-statements/' + path,
                    params={'account_id':self.acc, 'currency':'UZS'}, content=b'not XLSX',
                    headers={**headers, 'Content-Length':size, 'X-Filename':'Synthetic.xlsx'})
                with self.subTest(path=path, size=size):
                    if message:
                        self.assertEqual(result.status_code, 413)
                        self.assertEqual(result.json()['detail'], message)
                    else:
                        self.assertNotEqual(result.status_code, 413)

    def test_xlsx_upload_rejects_invalid_or_empty_workbook_before_saving(self):
        empty = workbook()
        empty.active.delete_rows(6, 2)
        empty.active['H6'] = empty.active['I6'] = 0
        empty.active['B4'] = 'Остаток на конец периода: 25.00'
        formula = workbook()
        formula.active['H7'] = '=1+9'
        html = html_fixture.raw(html_fixture.HEADER, html_fixture.OUT, html_fixture.IN, html_fixture.FOOTER)
        for description, content in [('damaged archive', b'PK invalid'), ('renamed HTML', html),
                                     ('zero movements', raw(empty)), ('formula', raw(formula))]:
            with self.subTest(file=description):
                response = self.xlsx_upload(content)
                self.assertEqual(response.status_code, 422, response.text)
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(BankStatementBatch)), 0)
            self.assertEqual(s.scalar(select(func.count()).select_from(BankStatementLine)), 0)

    def test_xlsx_upload_checks_encoded_currency_and_previously_bound_owner(self):
        book = workbook()
        book.active['A3'] = 'Счет: 20214840111111111111 OOO UZGERMED TEST ИНН: 300000001'
        self.assertEqual(self.xlsx_upload(raw(book)).status_code, 409)

        saved = self.preview(self.source()).json()
        self.assertEqual(self.commit(saved['id']).status_code, 200)
        book.active['A3'] = 'Счет: 20200000000000000001 OOO UZGERMED TEST ИНН: 300000099'
        self.assertEqual(self.xlsx_upload(raw(book)).status_code, 409)
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(BankStatementBatch)), 1)

    def test_upload_without_account_reuses_only_a_committed_binding(self):
        book = workbook()
        book.active['A3'] = 'Счет: 20200000000000000001 Пример ИНН: 300000001'
        client, headers = self.payer
        upload = dict(content=raw(book), headers={**headers, 'X-Filename': 'example.xlsx'})
        path = '/api/bank-statements/preview'
        source = self.source()
        draft = self.preview(source).json()
        before = client.post(path, **upload)
        self.assertEqual((before.status_code, before.json()['detail']),
                         (409, 'Выберите банковский счёт для этой выписки.'))
        self.assertEqual(self.commit(draft['id']).status_code, 200)
        with unit() as s:
            ledger_count = s.scalar(select(func.count()).select_from(Ledger))
        found = client.post(path, **upload)
        self.assertEqual(found.status_code, 200, found.text)
        result = found.json()
        self.assertEqual((result['status'], result['account']['id'], result['account']['currency']),
                         ('preview', self.acc, 'UZS'))
        self.assertEqual(client.post(path, **upload).json()['id'], result['id'])
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger)), ledger_count)
        with unit(True) as s:
            s.get(Account, self.acc).archived = True
        archived = client.post(path, **upload)
        self.assertEqual((archived.status_code, archived.json()['detail']),
                         (409, 'Выберите банковский счёт для этой выписки.'))

    def test_auto_account_requires_current_company_and_matching_requisites(self):
        source = self.source()
        saved = self.preview(source).json()
        self.assertEqual(self.commit(saved['id']).status_code, 200)
        for params in ({'account_id': self.acc}, {'currency': 'UZS'}):
            self.assertEqual(self.preview(source, params=params).status_code, 422)
        for changed in ({'owner_inn': '300000009'}, {'currency': 'USD'}):
            self.assertEqual(self.preview({**source, **changed}, params={}).status_code, 409)
        wrong_number = self.preview({**source, 'account_number': '20200000000000000009'}, params={})
        self.assertEqual((wrong_number.status_code, wrong_number.json()['detail']),
                         (409, 'Выберите банковский счёт для этой выписки.'))

        with unit(True) as s:
            company_id = s.scalar(select(Company.id).where(Company.code == 'ZUMA'))
            user_id = s.get(BankStatementBatch, saved['id']).created_by
            s.delete(s.get(CompanyUser, (self.company, user_id)))
            s.add(CompanyUser(company_id=company_id, user_id=user_id, role='accountant'))
        client, headers = self.payer
        with patch('app.bank_statement_api.parse_bank_statement', return_value=source):
            foreign = client.post('/api/bank-statements/preview', content=b'cross-company',
                                  headers={**headers, 'X-Company-ID': str(company_id), 'X-Filename': 'example.xls'})
        self.assertEqual((foreign.status_code, foreign.json()['detail']),
                         (409, 'Выберите банковский счёт для этой выписки.'))
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(BankStatementBatch)), 1)

    def test_ambiguous_legacy_binding_requires_account_choice(self):
        source = self.source()
        first = self.preview(source).json()
        self.assertEqual(self.commit(first['id']).status_code, 200)
        second_account = self.post('/api/accounts', {'name': 'Second test bank', 'kind': 'bank',
            'currency': 'UZS', 'opening': '0', 'opening_date': self.date}).json()['id']
        second = self.preview({**source, 'account_number': '20200000000000000009'}, params={
            'account_id': second_account, 'currency': 'UZS'}).json()
        self.assertEqual(self.commit(second['id']).status_code, 200)
        with unit(True) as s:
            # Reproduce inconsistent pre-existing history that the current manual import rejects.
            s.get(BankStatementBatch, second['id']).account_number = source['account_number']
        result = self.preview(source, params={})
        self.assertEqual((result.status_code, result.json()['detail']),
                         (409, 'Выберите банковский счёт для этой выписки.'))

    def test_unique_match_without_cf_and_no_preview_posting(self):
        rid = self.approved()
        response = self.preview(self.source()); self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['rows'][0]['status'],'auto_pay_candidate')
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest,rid).status,'approved')
            self.assertIsNone(s.scalar(select(Ledger).where(Ledger.request_id==rid)))
        denied = self.commit(response.json()['id'],confirm_account=True,confirm_currency=False)
        self.assertEqual(denied.status_code,422,denied.text)
        done = self.commit(response.json()['id']); self.assertEqual(done.status_code,200,done.text)
        self.assertEqual(done.json()['auto_paid'],1)
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest,rid).status,'paid')
            self.assertIsNotNone(s.scalar(select(Ledger).where(Ledger.request_id==rid)))

    def test_two_possible_bank_lines_or_requests_are_reviewed(self):
        rid = self.approved()
        rows = [self.bank_row('1'), self.bank_row('2',line=7)]
        result = self.preview(self.source(rows)); self.assertEqual(result.status_code,200,result.text)
        self.assertTrue(all(r['status']=='review' for r in result.json()['rows']))
        with unit(True) as s:
            req = s.get(PaymentRequest,rid)
            duplicate = PaymentRequest(creator_id=req.creator_id,category_id=req.category_id,
                account_id=req.account_id,counterparty=req.counterparty,counterparty_inn=req.counterparty_inn,
                purpose='Другой черновик',amount=req.amount,due_date=req.due_date,status='draft')
            s.add(duplicate)
        result = self.preview(self.source()); self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['rows'][0]['status'],'review')
        self.assertEqual(self.commit(result.json()['id']).json()['auto_paid'],0)

    def test_previous_disputed_row_blocks_later_different_document(self):
        first = self.preview(self.source()); self.assertEqual(first.status_code,200,first.text)
        self.assertEqual(self.commit(first.json()['id']).status_code,200)
        self.approved()
        second = self.preview(self.source([self.bank_row('other')])); self.assertEqual(second.status_code,200,second.text)
        self.assertEqual(second.json()['rows'][0]['status'],'review')
        self.assertEqual(self.commit(second.json()['id']).json()['auto_paid'],0)

    def test_overlap_with_different_bank_description_is_review_only(self):
        first = self.preview(self.source()).json()
        self.assertEqual(self.commit(first['id']).status_code, 200)
        revised = self.bank_row()
        revised.update(correspondent_name='Supplier LLC', purpose='Another bank rendering')
        repeat = self.preview(self.source([revised]))
        self.assertEqual(repeat.status_code, 200, repeat.text)
        with unit() as s:
            line = s.scalar(select(BankStatementLine).where(BankStatementLine.batch_id == repeat.json()['id']))
            self.assertTrue(line.uncertain)
            self.assertEqual(line.status, 'ambiguous_duplicate')
            self.assertIsNone(line.ledger_id)

    def test_operating_days_upload_reuses_draft_without_posting(self):
        data = raw(daily_workbook())
        first = self.xlsx_upload(data)
        self.assertEqual(first.status_code, 200, first.text)
        result = first.json()
        again = self.xlsx_upload(data)
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()['id'], result['id'])
        self.assertEqual((result['status'], len(result['rows'])), ('preview', 2))
        self.assertEqual(result['statement']['closing_balance'], '50.00')
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger)), 0)

    def test_mismatch_and_duplicate_rows_do_not_pay(self):
        self.approved()
        rows=[self.bank_row('1'),self.bank_row('1',line=7)]
        p=self.preview(self.source(rows)); self.assertEqual(p.status_code,200,p.text)
        self.assertTrue(all(r['status']=='ambiguous_duplicate' and r['uncertain'] for r in p.json()['rows']))
        self.assertEqual(self.commit(p.json()['id']).json()['auto_paid'],0)
        bad=self.preview(self.source([self.bank_row('3',inn='300000999')])); self.assertEqual(bad.status_code,200,bad.text)
        self.assertEqual(bad.json()['rows'][0]['status'],'review')
        blocked=self.preview(self.source([self.bank_row('4')],ready=False)); self.assertEqual(blocked.status_code,200,blocked.text)
        self.assertEqual(self.commit(blocked.json()['id']).status_code,409)

    def test_different_rows_have_different_candidates_and_sales_cannot_view_daily(self):
        self.approved()
        rows = [self.bank_row('1'),self.bank_row('2',amount='1.00',inn='300000999',line=7)]
        preview = self.preview(self.source(rows)); self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual([line['status'] for line in preview.json()['rows']], ['auto_pay_candidate','review'])
        sales, headers = self.make_user('sales','statement_sales')
        try:
            with unit(True) as s:
                user = s.scalar(select(User).where(User.username == 'statement_sales').execution_options(company_unscoped=True))
                s.add(Setting(key=key(self.company,user.id),value=json.dumps({'version':1,'sections':{'home':'view'}})))
            result = sales.get('/api/bank-statements/daily',params={'date':self.date,'currency':'UZS'},headers=headers)
            self.assertEqual(result.status_code,403,result.text)
        finally:
            sales.close()

    def test_insufficient_actual_balance_never_posts(self):
        rid = self.approved()
        with unit(True) as s:
            s.get(Account,self.acc).opening = 0
        preview=self.preview(self.source()); self.assertEqual(preview.status_code,200,preview.text)
        result=self.commit(preview.json()['id']); self.assertEqual(result.status_code,200,result.text)
        self.assertEqual((result.json()['auto_paid'],result.json()['review']),(0,1))
        cl,h=self.payer
        reviews=cl.get('/api/bank-statements/reviews',headers=h).json()['items']
        self.assertIn('Недостаточно фактических средств',reviews[0]['reason'])
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest,rid).status,'approved')
            self.assertIsNone(s.scalar(select(Ledger).where(Ledger.request_id==rid)))

    def test_manual_match_different_planned_date_then_duplicate_blocked(self):
        rid = self.approved()
        with unit(True) as s:
            s.get(PaymentRequest,rid).due_date += timedelta(days=1)
        preview=self.preview(self.source()); self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(preview.json()['rows'][0]['status'],'review')
        self.assertEqual(self.commit(preview.json()['id']).status_code,200)
        cl,h=self.payer; line_id=preview.json()['rows'][0]['id']
        result=cl.get(f'/api/bank-statements/lines/{line_id}/candidates',headers=h)
        self.assertEqual(result.status_code,200,result.text)
        candidate=result.json()['items'][0]
        self.assertNotEqual(candidate['date'],self.date)
        body={'request_id':rid,'request_version':candidate['version'],'confirm':True,'note':'Проверено по документу банка'}
        result=cl.post(f'/api/bank-statements/lines/{line_id}/match',headers=h,json=body)
        self.assertEqual(result.status_code,200,result.text); self.assertEqual(result.json()['status'],'manual_paid')
        self.assertEqual(cl.post(f'/api/bank-statements/lines/{line_id}/match',headers=h,json=body).status_code,409)
        with unit() as s:
            self.assertEqual(len(list(s.scalars(select(Ledger).where(Ledger.request_id==rid)))),1)

    def test_manual_link_existing_payment_does_not_post_twice(self):
        rid=self.approved()
        paid=self.ledger('600','out',request_id=rid); self.assertEqual(paid.status_code,200,paid.text)
        with unit(True) as s:
            req=s.get(PaymentRequest,rid); req.due_date += timedelta(days=1)
            # Another plausible request makes the automatic result ambiguous;
            # a person can still select the proven existing payment.
            s.add(PaymentRequest(creator_id=req.creator_id,category_id=req.category_id,
                account_id=req.account_id,counterparty=req.counterparty,counterparty_inn=req.counterparty_inn,
                purpose='Synthetic ambiguous request',amount=req.amount,
                due_date=req.due_date-timedelta(days=1),status='draft'))
        preview=self.preview(self.source()); self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(self.commit(preview.json()['id']).status_code,200)
        cl,h=self.payer; line_id=preview.json()['rows'][0]['id']
        candidates=cl.get(f'/api/bank-statements/lines/{line_id}/candidates',headers=h).json()['items']
        candidate=next(c for c in candidates if c['id']==rid)
        result=cl.post(f'/api/bank-statements/lines/{line_id}/match',headers=h,json={
            'request_id':rid,'request_version':candidate['version'],'confirm':True,'note':'Сверено с банковским документом'})
        self.assertEqual(result.status_code,200,result.text); self.assertEqual(result.json()['status'],'manual_match')
        with unit() as s:
            self.assertEqual(len(list(s.scalars(select(Ledger).where(Ledger.request_id==rid)))),1)

    def test_other_company_cannot_see_import_and_commit_cannot_be_replayed(self):
        p=self.preview(self.source()); self.assertEqual(p.status_code,200,p.text)
        self.assertEqual(self.commit(p.json()['id']).status_code,200)
        with unit() as s:entries=s.scalar(select(func.count(Ledger.id)))
        # 2.50.0: a repeated «Провести выписку» is refused and posts nothing twice.
        repeat=self.commit(p.json()['id']);self.assertEqual(repeat.status_code,409);self.assertIn('уже обработана',repeat.json()['detail'])
        with unit() as s:self.assertEqual(s.scalar(select(func.count(Ledger.id))),entries)
        with unit() as s:
            other=s.scalar(select(Company.id).where(Company.code=='ZUMA'))
        cl,h=self.payer
        foreign={**h,'X-Company-ID':str(other)}
        result=cl.get(f"/api/bank-statements/{p.json()['id']}",headers=foreign)
        self.assertIn(result.status_code,(403,404),result.text)

    def test_failed_payment_does_not_undo_other_row(self):
        first=self.approved('700')
        response=self.request('600'); self.assertEqual(response.status_code,200,response.text)
        second=response.json()['id']
        with unit(True) as s:
            s.get(PaymentRequest,second).counterparty_inn='300000003'
        self.assertEqual(self.approve(second).status_code,200)
        with unit(True) as s:
            s.get(Account,self.acc).opening=60000
        p=self.preview(self.source([self.bank_row('1',amount='700.00'),
            self.bank_row('2',amount='600.00',inn='300000003',line=7)]))
        self.assertEqual(p.status_code,200,p.text)
        result=self.commit(p.json()['id']); self.assertEqual(result.status_code,200,result.text)
        self.assertEqual((result.json()['auto_paid'],result.json()['review']),(1,1))
        with unit() as s:
            self.assertEqual(s.get(PaymentRequest,first).status,'approved')
            self.assertEqual(s.get(PaymentRequest,second).status,'paid')

    def test_hidden_requests_do_not_trigger_or_disclose_match(self):
        self.approved()
        with unit(True) as s:
            user=s.scalar(select(User).where(User.username=='statement_payer').execution_options(company_unscoped=True))
            s.add(Setting(key=key(self.company,user.id),value=json.dumps({'version':1,'sections':{'requests':'hidden'}})))
        p=self.preview(self.source()); self.assertEqual(p.status_code,200,p.text)
        line=p.json()['rows'][0]
        self.assertEqual(line['status'],'review'); self.assertIsNone(line['request_id'])
        self.assertEqual(self.commit(p.json()['id']).json()['auto_paid'],0)


def load_tests(loader, tests, pattern):
    # Do not re-run inherited SiteTests here.
    return unittest.TestSuite(BankStatementTests(name) for name in BankStatementTests.__dict__ if name.startswith('test_'))


def tearDownModule():
    engine.dispose()
