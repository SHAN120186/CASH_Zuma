"""Request number, text and amount filters share one scoped query."""
import unittest
from datetime import date, timedelta

import tests.test_site as base
from app.db import PaymentRequest, now, unit
from app.treasury_models import PaymentSplit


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

    def test_amount_digits_match_any_visible_digits_but_do_not_cross_the_decimal_separator(self):
        from app.services import amount
        values=('25000','125000','1250.99','205','52','1.25','25','0.25','0','100000000000000','12.50','0.05')
        for rid,value in enumerate(values,1):
            self.insert_request(rid,amount=amount(value,allow_zero=True))
        self.assert_matches('',[1,2,3,6,7,8],amount_digits='25')
        self.assert_matches('',[2,3],amount_digits='125')
        self.assert_matches('',[1,2],amount_digits='25000')
        self.assert_matches('',[1,2,10],amount_digits='00')
        self.assert_matches('',[4,12],amount_digits='05')
        self.assert_matches('',[5],amount_digits='52')
        self.assert_matches('',[10],amount_digits='100000000000000')
        self.assert_matches('',[1],amount='25000.00')
        self.assert_matches('',[6],amount='1.25')
        self.assert_matches('',[8],amount='0,25')
        self.assert_matches('',[7],amount='25')

    def test_amount_digits_match_the_fraction_only_when_displayed(self):
        self.insert_request(1,amount=1200)
        self.insert_request(2,amount=1200,account_id=self.account('Dollar test',currency='USD'))
        self.insert_request(3,amount=1200,account_id=self.account('Euro test',currency='EUR'))
        self.assert_matches('',[2,3],amount_digits='00')
        self.assert_matches('',[],amount_digits='00',currency='UZS')
        self.assert_matches('',[2],amount_digits='00',currency='USD')
        self.assert_matches('',[3],amount_digits='00',currency='EUR')

    def test_amount_digits_respect_filters_before_pagination(self):
        for rid in range(1,10):
            self.insert_request(rid,amount=1234567 if rid%2 else 1324567,status='pending')
        self.insert_request(10,amount=1234567,status='paid',approved_at=now())
        self.insert_request(11,amount=1234567,status='deleted')
        self.insert_request(12,amount=1234567,account_id=self.account('Euro test',currency='EUR'))
        filters=dict(amount_digits='23',currency='UZS',archive='active',state='pending',date_from=self.date,date_to=self.date)
        for page,expected in enumerate(([1,3],[5,7],[9],[]),1):
            data=self.listing('neutral',page=page,page_size=2,**filters)
            self.assertEqual(data['total'],5)
            self.assertEqual([r['id'] for r in data['items']],expected)
        self.assert_matches('CF-00003',[3],**filters)
        self.assert_matches('CF-00002',[],**filters)
        self.assert_matches('',[10],amount_digits='23',archive='archived')
        self.assert_matches('',[12],amount_digits='23',currency='EUR')

    def test_amount_digits_reject_wildcards_incomplete_and_ambiguous_filters(self):
        for part in ('2','2.5','2 5','25%','_5','-2','٢٥','9'*16):
            with self.subTest(part=part):
                response=self.client.get('/api/requests',params={'amount_digits':part},headers=self.h)
                self.assertEqual(response.status_code,422)
        response=self.client.get('/api/requests',params={'amount_digits':'25','amount':'25.00'},headers=self.h)
        self.assertEqual(response.status_code,422)

    def test_amount_exact_minor_units_and_grouped_decimals(self):
        self.insert_request(1,amount=700000000)
        self.insert_request(2,amount=700000050)
        self.insert_request(3,amount=700000051)
        self.insert_request(4,amount=0)
        self.insert_request(5,amount=9999999999999999)
        for value in ('7000000.50','7000000,5',' 7 000 000,50 ','7\u00a0000\u00a0000.5','7\u202f000\u202f000,50'):
            with self.subTest(value=value):
                self.assert_matches('',[2],amount=value)
        self.assert_matches('',[1],amount='7000000')
        self.assert_matches('',[],amount='7000000.49')
        self.assert_matches('',[4],amount='0')
        self.assert_matches('',[5],amount='99 999 999 999 999,99')
        self.assert_matches('',[],amount='100000000000000')
        for value in ('',' \u00a0 '):
            self.assert_matches('',[1,2,3,4,5],amount=value)

    def test_amount_rejects_malformed_values_instead_of_rounding_or_ignoring_them(self):
        for value in ('-1','-0','+1','1e3','NaN','Infinity','1_234','1 23','1 0000','1  000',
                      '10,','1,2.3','1.234','1,000','1.000','100000000000000.01','9'*5000):
            with self.subTest(value=value[:30]):
                response=self.client.get('/api/requests',params={'amount':value},headers=self.h)
                self.assertEqual(response.status_code,422)
                self.assertIn('Введите сумму',response.json()['detail'])

    def test_amount_filters_before_pagination_and_count(self):
        for rid in range(1,11):
            self.insert_request(rid,amount=12345 if rid%2==0 else 12346)
        for page,expected in enumerate(([2,4],[6,8],[10],[]),start=1):
            data=self.listing('',amount='123.45',page_size=2,page=page)
            self.assertEqual(data['total'],5)
            self.assertEqual([r['id'] for r in data['items']],expected)
        response=self.client.get('/api/requests',params={'amount':'123.45'},headers=self.h)
        self.assertEqual(response.status_code,200)
        self.assertEqual([r['id'] for r in response.json()],[2,4,6,8,10])

    def test_amount_combines_with_number_text_archive_status_period_and_currency(self):
        self.insert_request(1,amount=1000,status='pending',counterparty='Expected')
        self.insert_request(2,amount=1001,status='pending',counterparty='Expected')
        self.insert_request(3,amount=1000,status='paid',approved_at=now())
        self.insert_request(4,amount=1000,status='deleted')
        self.insert_request(5,amount=1000,account_id=self.account('Other currency',currency='USD'))
        self.insert_request(6,amount=1000,due_date=date.fromisoformat(self.date)+timedelta(days=1))
        self.insert_request(7,amount=1000,account_id=self.account('Euro account',currency='EUR'))
        self.assert_matches('CF-00001',[1],amount='10')
        self.assert_matches('CF-00002',[],amount='10')
        self.assert_matches('expected',[1],amount='10')
        self.assert_matches('',[1,5,7,6],amount='10',archive='active')
        self.assert_matches('',[3],amount='10',archive='archived')
        self.assert_matches('',[1],amount='10',state='pending')
        self.assert_matches('',[5],amount='10',currency='USD')
        self.assert_matches('',[7],amount='10',currency='EUR')
        self.assert_matches('',[1,3],amount='10',date_from=self.date,date_to=self.date,currency='UZS')

    def test_amount_preserves_employee_and_company_visibility(self):
        self.insert_request(1,amount=1050)
        employee,h=self.make_user('employee','amount_search_employee')
        self.addCleanup(employee.close)
        uid=employee.get('/api/me',headers=h).json()['user']['id']
        self.insert_request(2,amount=1050,creator_id=uid)
        _,other_h,other_cat,other_acc=self.second_company()
        self.insert_request(3,amount=1050,category_id=other_cat,account_id=other_acc)
        self.assert_matches('',[2],client=employee,headers=h,amount='10.50')
        self.assert_matches('',[1,2],amount='10.50')
        self.assert_matches('',[3],headers=other_h,amount='10.50')
        self.assert_matches('',[2],client=employee,headers=h,amount_digits='10')
        self.assert_matches('',[1,2],amount_digits='10')
        self.assert_matches('',[3],headers=other_h,amount_digits='10')

    def test_amount_follows_visible_balance_then_total_for_split_payments(self):
        self.insert_request(1,status='approved',amount=400)
        self.insert_request(2,status='paid',amount=250)
        self.insert_request(3,status='paid',amount=350)
        self.insert_request(4,status='cancelled',amount=100)
        with unit(True) as s:
            for child,paid,before in ((2,250,1000),(3,350,750),(4,100,400)):
                s.add(PaymentSplit(company_id=self.company,parent_request_id=1,child_request_id=child,
                                   sequence=child-1,amount=paid,parent_amount_before=before,created_by=1))
        self.assert_matches('',[1],amount='4',archive='active')
        self.assert_matches('',[],amount='10')
        self.assert_matches('',[],amount_digits='10',archive='active')
        with unit(True) as s:
            s.get(PaymentRequest,1).status='paid'
        result=self.assert_matches('',[1],amount='10',archive='archived',currency='UZS',state='paid')
        self.assertEqual(result['items'][0]['installment']['original'],'10.00')
        self.assert_matches('',[1],amount_digits='10',archive='archived',currency='UZS',state='paid')
        self.assert_matches('',[],amount_digits='00',archive='archived')
        self.assert_matches('',[],amount='4',archive='archived')


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(RequestNumberSearchTests(name) for name in RequestNumberSearchTests.__dict__ if name.startswith('test_'))


def tearDownModule():base.tearDownModule()
