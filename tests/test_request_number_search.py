"""Request numbers use the same scoped, filtered query as text search."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from unittest.mock import patch

from sqlalchemy import create_engine, text

from app.bank_statement_request_number import request_numbers
from app.request_numbering import registration, ensure_registration
from app.db import Company

import tests.test_site as base
from app.db import PaymentRequest, now, unit


class RequestNumberSearchTests(base.SiteTests):
    def insert_request(self, rid, **values):
        data={'id':rid,'creator_id':1,'category_id':self.cat,'account_id':self.acc,
              'counterparty':'Neutral vendor','purpose':'Neutral payment','amount':100,
              'due_date':date.fromisoformat(self.date),'status':'draft'}
        data.update(values)
        with unit(True) as s:s.add(PaymentRequest(**data))
        return rid

    def listing(self, q, client=None, headers=None, **params):
        response=(client or self.client).get('/api/requests',
            params={'paginated':'true','q':q,**params},headers=headers or self.h)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def assert_matches(self, q, expected, **params):
        data=self.listing(q,**params)
        self.assertEqual([r['id'] for r in data['items']],expected)
        self.assertEqual(data['total'],len(expected))
        return data

    def test_company_sequences_search_exact_markers_and_archived_number(self):
        self.insert_request(93, purpose="old text CF-U-2026-00001")
        cid, headers, cat, account = self.second_company()
        one = self.request(submit=False).json()
        other = self.request(submit=False, headers=headers, account=account, category=cat).json()
        self.assertEqual(one['number'], 'CF-U-2026-00001')
        self.assertEqual(other['number'], 'CF-Z-2026-00001')
        self.assertEqual(self.row(93)['number'], 'CF-00093')
        self.assertEqual(self.row(one['id'])['number'], one['number'])
        self.assert_matches(one['number'].lower(), [one['id']])
        self.assert_matches(one['number'], [], headers=headers)
        self.assert_matches(other['number'], [other['id']], headers=headers)
        self.assert_matches(f"CF-{one['id']:05d}", [])
        with unit() as s:
            s.info['company_id'] = self.company
            self.assertEqual(request_numbers('платёж '+one['number'], s), {one['id']})
            self.assertEqual(request_numbers('CF-93', s), {93})
            self.assertEqual(request_numbers(f"CF-{one['id']}", s), {0})
            self.assertEqual(request_numbers(one['number'] + ' ' + other['number'], s), {one['id'], 0})
            self.assertEqual(request_numbers('CF-U-2027-00001', s), {0})
            self.assertEqual(request_numbers('CF-U-2026-00001 CF-U-2026-00002', s), {one['id'], 0})
            self.assertEqual(request_numbers('CF-9999999999999999999', s), {0})
            self.assertEqual(request_numbers('CF-U-2026-' + '1'*5000, s), {0})
        removed = self.post(f"/api/requests/{one['id']}/decision", {'action':'close', 'note':'Remove unused draft in this test'})
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assert_matches(one['number'], [])
        self.assertEqual(self.request(submit=False).json()['number'], 'CF-U-2026-00002')

    def test_new_year_is_tashkent_creation_year_and_rollback_is_atomic(self):
        with unit(True) as s:
            future = Company(code='XYZ-1', name='New company')
            s.add(future)
            s.flush()
            self.assertRegex(registration(s, future.id)['registration_number'], rf'^CF-C{future.id}-2026-00001$')
            for code, prefix in (('SAMO','S'),('FAZO','F'),('UZYARN','UY')):
                company = s.query(Company).filter_by(code=code).first()
                if company is None:
                    company = Company(code=code, name=code+' sample')
                    s.add(company)
                    s.flush()
                self.assertEqual(registration(s, company.id)['registration_number'], f'CF-{prefix}-2026-00001')
        with self.assertRaisesRegex(RuntimeError, 'rolled back'):
            with unit(True) as s:
                self.assertEqual(registration(s, self.company)['registration_number'], 'CF-U-2026-00001')
                raise RuntimeError('rolled back')
        with unit(True) as s, patch('app.request_numbering.clock.utcnow',return_value=datetime(2026,12,31,18,59,59)):
            self.assertEqual(registration(s, self.company)['registration_number'], 'CF-U-2026-00001')
        with unit(True) as s, patch('app.request_numbering.clock.utcnow',return_value=datetime(2026,12,31,19)):
            self.assertEqual(registration(s, self.company)['registration_number'], 'CF-U-2027-00001')

    def test_serialized_concurrent_allocations_never_repeat(self):
        def allocate(_):
            with unit(True) as s:
                return registration(s, self.company)['registration_number']
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sorted(pool.map(allocate, range(8))), [f'CF-U-2026-{i:05d}' for i in range(1,9)])

    def test_additive_upgrade_keeps_existing_identifiers(self):
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        with engine.begin() as c:
            c.execute(text('CREATE TABLE payment_requests(id INTEGER PRIMARY KEY)'))
            c.execute(text('INSERT INTO payment_requests VALUES (93), (120)'))
        ensure_registration(engine)
        ensure_registration(engine)
        with engine.connect() as c:
            self.assertEqual(c.execute(text('SELECT * FROM payment_requests ORDER BY id')).all(), [(93,None),(120,None)])

    def test_number_formats_match_exact_id_and_return_display_number(self):
        self.insert_request(93)
        self.insert_request(193)
        for q in ('93','00093','CF-00093','cf-00093','  CF-00093 \t',' CF-93 '):
            with self.subTest(q=q):
                data=self.assert_matches(q,[93])
                self.assertEqual(data['items'][0]['number'],'CF-00093')
        for q in ('3','CF-0009','CF-'):
            with self.subTest(q=q):self.assert_matches(q,[])
        self.assertEqual(self.row(93)['number'],'CF-00093')

    def test_number_search_filters_before_pagination(self):
        for rid in range(1,13):self.insert_request(rid)
        self.insert_request(93)
        unfiltered=self.listing('',page=3,page_size=5)
        self.assertEqual(unfiltered['total'],13)
        self.assertIn(93,[r['id'] for r in unfiltered['items']])
        self.assert_matches('CF-00093',[93],page=1,page_size=5)
        page=self.listing('93',page=2,page_size=5)
        self.assertEqual(page['total'],1)
        self.assertEqual(page['items'],[])
        response=self.client.get('/api/requests',params={'q':'CF-00093'},headers=self.h)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual([r['id'] for r in response.json()],[93])

    def test_number_search_preserves_company_and_employee_visibility(self):
        self.insert_request(93)
        employee,h=self.make_user('employee','number_search_employee')
        try:
            uid=employee.get('/api/me',headers=h).json()['user']['id']
            self.insert_request(94,creator_id=uid)
            for q in ('93','CF-00093'):
                with self.subTest(q=q):self.assert_matches(q,[],client=employee,headers=h)
            self.assert_matches('CF-00094',[94],client=employee,headers=h)
        finally:employee.close()
        _,other_h,other_cat,other_acc=self.second_company()
        self.insert_request(95,category_id=other_cat,account_id=other_acc)
        self.assert_matches('CF-00093',[],headers=other_h)
        self.assert_matches('CF-00095',[95],headers=other_h)
        self.assert_matches('95',[])

    def test_number_search_preserves_archive_status_period_and_currency(self):
        self.insert_request(93,status='paid',approved_at=now()-timedelta(days=2))
        self.assert_matches('CF-00093',[],archive='active')
        self.assert_matches('CF-00093',[93],archive='archived')
        self.assert_matches('93',[],state='pending')
        self.assert_matches('93',[93],state='paid')
        day=date.fromisoformat(self.date)
        self.assert_matches('93',[],date_from=str(day+timedelta(days=1)))
        self.assert_matches('93',[],date_to=str(day-timedelta(days=1)))
        self.assert_matches('93',[],currency='USD')
        self.assert_matches('93',[93],currency='UZS')
        self.assert_matches('93',[],archive='active',date_from=self.date,date_to=self.date)
        self.assert_matches('93',[93],archive='archived',date_from=self.date,date_to=self.date)
        self.assert_matches('93',[93],archive='all',date_from=self.date,date_to=self.date)

    def test_number_search_never_returns_deleted_requests(self):
        self.insert_request(93,status='deleted',approved_at=now()-timedelta(days=2))
        for q in ('93','CF-00093'):
            for params in ({},{'archive':'archived'},{'date_from':self.date,'date_to':self.date}):
                with self.subTest(q=q,params=params):self.assert_matches(q,[],**params)

    def test_text_search_is_preserved_and_large_numbers_are_safe(self):
        self.insert_request(93,purpose='Unique purpose token')
        self.insert_request(94,counterparty='Unique vendor token',purpose='Invoice 93')
        self.assert_matches('  Unique purpose  ',[93])
        self.assert_matches('unique vendor',[94])
        self.assert_matches('Test bank',[93,94])
        self.assert_matches('93',[93,94])  # Numeric text still participates in the OR.
        for q in ('9223372036854775808','CF-9223372036854775808','9'*5000,'CF-'+'9'*5000):
            with self.subTest(length=len(q)):self.assert_matches(q,[])
        self.assert_matches('0'*5000+'93',[93])


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(RequestNumberSearchTests(name) for name in RequestNumberSearchTests.__dict__ if name.startswith('test_'))


def tearDownModule():base.tearDownModule()
