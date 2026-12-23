"""Upload endpoints read the body on the event loop and do every check, parse and DB write in the threadpool.

A blocking parse or a write transaction on the event loop freezes the whole site (even /health)
while one big file is processed. Each test wraps functions that run inside the moved part and
records whether they were called with a running asyncio loop (event loop thread) or without one
(threadpool worker). Responses are checked for a normal and an error case. Synthetic data only."""
import asyncio
import base64
import io
import os
import unittest
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4

import tests.test_site as base
import tests.test_bank_statement_api as bank_tests
from tests.test_cashflow_osv import bank_book, template_book
from openpyxl import Workbook
from sqlalchemy import select
from fastapi.testclient import TestClient

from app import bank_period_comparison, bank_statement_api, bot_report_archives, budget_import, cashflow_osv
from app import counterparties_api, erp, plan_import
from app.bank_statement_parser import StatementParseError
from app.db import CompanyUser, TelegramLink, User, unit
from app.security import hash_password


def on_loop():
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


@contextmanager
def track(*targets):
    """Wrap module functions; yields {name: [True if called on the event loop thread, ...]}."""
    calls = {}
    with ExitStack() as stack:
        for module, name in targets:
            original = getattr(module, name)
            calls[name] = []
            def wrapper(*args, _original=original, _calls=calls[name], **kwargs):
                _calls.append(on_loop())
                return _original(*args, **kwargs)
            stack.enter_context(patch.object(module, name, wrapper))
        yield calls


def workbook(rows):
    book = Workbook(); sheet = book.active
    for row in rows:
        sheet.append(row)
    out = io.BytesIO(); book.save(out); book.close()
    return out.getvalue()


class OffLoopTestCase(unittest.TestCase):
    setUp = base.SiteTests.setUp
    tearDown = base.SiteTests.tearDown
    post = base.SiteTests.post
    make_user = base.SiteTests.make_user
    ready = base.SiteTests.ready
    request_body = base.SiteTests.request_body
    ledger = base.SiteTests.ledger
    version_of = base.SiteTests.version_of
    row = base.SiteTests.row
    admin_headers = base.SiteTests.admin_headers

    def assertOffLoop(self, calls):
        for name, seen in calls.items():
            self.assertTrue(seen, f'{name} was not called')
            self.assertEqual(set(seen), {False}, f'{name} ran on the event loop thread')


class ProbeTests(OffLoopTestCase):
    def test_probe_sees_event_loop_in_async_body_reader(self):
        # The detector itself: read_upload is awaited on the loop and must be reported as such.
        seen = []
        original = erp.read_upload
        async def reader(*args, **kwargs):
            seen.append(on_loop())
            return await original(*args, **kwargs)
        with patch.object(erp, 'read_upload', reader):
            r = self.client.post('/api/import/preview', content=b'x', headers={**self.h, 'X-Filename': 'x.txt'})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(seen, [True])


class ErpUploadTests(OffLoopTestCase):
    def import_preview(self, rows, name='operations.csv', headers=None):
        import csv
        out = io.StringIO(); writer = csv.writer(out, delimiter=';'); writer.writerow(erp.HEADERS)
        for row in rows:
            writer.writerow([row.get(k, '') for k in erp.HEADERS])
        return self.client.post('/api/import/preview', content=out.getvalue().encode(),
                                headers={**(headers or self.h), 'X-Filename': name, 'Content-Type': 'application/octet-stream'})

    def import_row(self):
        return {'date': self.date, 'kind': 'out', 'account_id': self.acc, 'category_id': self.cat, 'amount': '100',
                'reference': 'OFFLOOP-1', 'counterparty': 'Supplier', 'note': 'Оплата подтверждена выпиской'}

    def test_import_preview(self):
        with track((erp, 'session_user'), (erp, 'parse_rows'), (erp, 'log')) as calls:
            r = self.import_preview([self.import_row()])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()['can_commit']); self.assertEqual(r.json()['count'], 1)
        self.assertOffLoop(calls)
        with track((erp, 'session_user'), (erp, 'parse_rows')) as calls:
            r = self.import_preview([self.import_row()], name='operations.txt')
        self.assertEqual((r.status_code, r.json()['detail']), (422, 'Поддерживаются CSV UTF-8 и XLSX.'))
        self.assertOffLoop(calls)
        anonymous = TestClient(base.app); self.addCleanup(anonymous.close)
        with track((erp, 'session_user')) as calls:
            r = anonymous.post('/api/import/preview', content=b'x', headers={'X-Filename': 'operations.csv'})
        self.assertEqual((r.status_code, r.json()['detail']), (401, 'Сессия завершена. Войдите снова.'))
        self.assertOffLoop(calls)

    def test_ledger_document(self):
        entry = self.ledger('100', 'in', reference='OFFLOOP-DOC'); self.assertEqual(entry.status_code, 200, entry.text)
        id = entry.json()['id']
        with track((erp, 'session_user'), (erp, 'writable_ledger'), (erp, 'log')) as calls:
            r = self.client.post(f'/api/ledger/{id}/document', content=base.PDF,
                                 headers={**self.h, 'X-Filename': 'receipt.pdf', 'Content-Type': 'application/octet-stream'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['url'], f"/api/documents/{r.json()['id']}")
        self.assertOffLoop(calls)
        with track((erp, 'session_user'), (erp, 'writable_ledger')) as calls:
            r = self.client.post(f'/api/ledger/{id}/document', content=b'<script>bad</script>',
                                 headers={**self.h, 'X-Filename': 'bad.html'})
        self.assertEqual((r.status_code, r.json()['detail']), (422, 'Документ: PDF, PNG или JPEG, максимум 10 МБ.'))
        self.assertOffLoop(calls)

    def test_request_document(self):
        r = self.post('/api/requests', self.request_body()); self.assertEqual(r.status_code, 200, r.text)
        rid = r.json()['id']
        h = {**self.h, 'Content-Type': 'application/octet-stream', 'X-Filename': 'document.pdf'}
        with track((erp, 'session_user'), (erp, 'request_document_access'), (erp, 'request_file_type'), (erp, 'log')) as calls:
            r = self.client.post(f'/api/requests/{rid}/documents', params={'kind': 'internal'}, content=base.PDF, headers=h)
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual((body['kind'], body['version'], body['status'], body['approval_reset']), ('internal', 1, 'draft', False))
        self.assertOffLoop(calls)
        with track((erp, 'session_user'), (erp, 'request_file_type')) as calls:
            r = self.client.post(f'/api/requests/{rid}/documents', params={'kind': 'contract'}, content=b'not a pdf', headers=h)
        self.assertEqual((r.status_code, r.json()['detail']), (422, erp.REQUEST_FILE_ERROR))
        self.assertOffLoop(calls)


class BankStatementPreviewTests(OffLoopTestCase):
    source = bank_tests.BankStatementTests.source
    bank_row = bank_tests.BankStatementTests.bank_row

    def setUp(self):
        base.SiteTests.setUp(self)
        self.payer = self.make_user('accountant', 'offloop_payer')

    def upload(self, parse, params=None):
        client, headers = self.payer
        with patch.object(bank_statement_api, 'parse_bank_statement', parse):
            return client.post('/api/bank-statements/preview', params=params or {'account_id': self.acc, 'currency': 'UZS'},
                               content=b'synthetic-statement', headers={**headers, 'X-Filename': 'test.xls'})

    def test_preview(self):
        source = self.source(); parsed = []
        def parse(raw):
            parsed.append(on_loop()); return source
        with track((bank_statement_api, 'session_user'), (bank_statement_api, 'log')) as calls:
            r = self.upload(parse)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()['rows']), 1); self.assertTrue(r.json()['preview_token'])
        self.assertEqual(parsed, [False]); self.assertOffLoop(calls)
        def broken(raw):
            parsed.append(on_loop()); raise StatementParseError('Synthetic broken statement.')
        parsed.clear()
        with track((bank_statement_api, 'session_user')) as calls:
            r = self.upload(broken)
        self.assertEqual((r.status_code, r.json()['detail']), (422, 'Synthetic broken statement.'))
        self.assertEqual(parsed, [False]); self.assertOffLoop(calls)
        with track((bank_statement_api, 'session_user')) as calls:
            r = self.upload(parse, params={'account_id': self.acc})
        self.assertEqual((r.status_code, r.json()['detail']), (422, 'Укажите банковский счёт и валюту вместе.'))
        self.assertOffLoop(calls)

    def test_compare_period(self):
        source = {**self.source(), 'owner_name': 'OOO UZGERMED TEST'}; parsed = []
        def parse(raw):
            parsed.append(on_loop()); return source
        def compare(parser):
            with patch.object(bank_period_comparison, 'parse_period_statement', parser):
                return self.client.post('/api/bank-statements/compare-period',
                    params={'account_id': self.acc, 'currency': 'UZS', 'confirm_account': True},
                    headers={**self.h, 'X-Filename': 'Synthetic.xlsx'}, content=b'synthetic')
        with track((bank_period_comparison, '_context'), (bank_period_comparison, '_report')) as calls:
            r = compare(parse)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['statement']['closing_balance'], '400.00')
        self.assertEqual(parsed, [False]); self.assertOffLoop(calls)
        def broken(raw):
            parsed.append(on_loop()); raise StatementParseError('Synthetic broken period.')
        parsed.clear()
        with track((bank_period_comparison, '_context')) as calls:
            r = compare(broken)
        self.assertEqual((r.status_code, r.json()['detail']), (422, 'Synthetic broken period.'))
        self.assertEqual(parsed, [False]); self.assertOffLoop(calls)

    def test_compare_period_reads_again_when_a_colleague_saves_meanwhile(self):
        """In a worker thread other requests go on: a change between two reads must not reach the user as an error."""
        source = {**self.source(), 'owner_name': 'OOO UZGERMED TEST'}; untouched = deepcopy(source); parsed = []
        def compare(revisions):
            parsed.clear(); seen = iter(revisions)
            with patch.object(bank_period_comparison, 'parse_period_statement', lambda raw: parsed.append(1) or source), \
                    patch.object(bank_period_comparison, 'revision', lambda s: next(seen)):
                return self.client.post('/api/bank-statements/compare-period',
                    params={'account_id': self.acc, 'currency': 'UZS', 'confirm_account': True},
                    headers={**self.h, 'X-Filename': 'Synthetic.xlsx'}, content=b'synthetic'), list(seen)
        quiet, rest = compare([[1, 1], [1, 1]])
        self.assertEqual((quiet.status_code, rest), (200, []), quiet.text)
        busy, rest = compare([[1, 1], [2, 2], [2, 2], [3, 3], [3, 3], [3, 3]])
        self.assertEqual((busy.status_code, busy.json(), rest), (200, quiet.json(), []))
        self.assertEqual(parsed, [1], 'the file is parsed once')
        self.assertEqual(source, untouched, 'an attempt leaves no traces for the next one')
        refused, rest = compare([[n, n] for n in range(8)])
        self.assertEqual((refused.status_code, refused.json()['detail'], len(rest)),
                         (409, 'Данные изменились во время сверки. Откройте выписку повторно.', 2))


class ImportUploadTests(OffLoopTestCase):
    def test_plan_import_preview(self):
        from datetime import date
        companies = {c['code']: c['id'] for c in self.client.get('/api/bootstrap').json()['companies']}
        book = Workbook(); ws = book.active; ws.title = 'план на год'; ws['H7'] = 'Б'; ws['I7'] = 'А'; ws['J7'] = 'В'
        ws['A8'] = date(2026, 1, 1); ws['E8'] = 'Жами ҳаражатлар'
        ws['A9'] = date(2026, 1, 1); ws['B9'] = 1; ws['C9'] = '61'; ws['E9'] = 'Закупка сырья'; ws['H9'] = 20; ws['I9'] = 10; ws['J9'] = 30
        out = io.BytesIO(); book.save(out); book.close()
        url = f"/api/plan-import/preview?company_id={companies['UZGERMED']}&year=2026&month_from=1&month_to=1"
        h = {**self.h, 'Content-Type': 'application/octet-stream'}
        with track((plan_import, 'session_user'), (plan_import, 'parse_plan_workbook'), (plan_import, 'log')) as calls:
            r = self.client.post(url, content=out.getvalue(), headers={**h, 'X-Filename': 'plan.xlsx'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()['can_commit']); self.assertEqual(r.json()['months'], [1])
        self.assertOffLoop(calls)
        with track((plan_import, 'session_user')) as calls:
            r = self.client.post(url, content=out.getvalue(), headers={**h, 'X-Filename': 'plan.csv'})
        self.assertEqual((r.status_code, r.json()['detail']), (422, 'Для планов поддерживается только XLSX.'))
        self.assertOffLoop(calls)

    def test_counterparties_preview(self):
        buyer, headers = self.make_user('procurement', 'offloop_buyer'); self.addCleanup(buyer.close)
        h = {**headers, 'X-Filename': 'counterparties.xlsx', 'Content-Type': 'application/octet-stream'}
        payload = workbook([['Контрагент', 'ИНН', 'Примечание'], ['Synthetic buyer', '001234567', 'Отсрочка 30 дней']])
        with track((counterparties_api, 'session_user'), (counterparties_api, 'excel_rows')) as calls:
            r = buyer.post('/api/counterparties/import/preview', content=payload, headers=h)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {'rows': [{'name': 'Synthetic buyer', 'inn': '001234567', 'note': 'Отсрочка 30 дней'}],
                                    'errors': [], 'skipped': 0, 'updated': 0, 'can_commit': True})
        self.assertOffLoop(calls)
        with track((counterparties_api, 'session_user'), (counterparties_api, 'excel_rows')) as calls:
            r = buyer.post('/api/counterparties/import/preview', content=b'not a workbook', headers=h)
        self.assertEqual((r.status_code, r.json()['detail']), (422, 'Не удалось прочитать Excel. Используйте XLSX.'))
        self.assertOffLoop(calls)

    def test_budget_import_preview(self):
        url = '/api/budgets/import/preview?month=' + self.month
        h = {**self.h, 'X-Filename': 'budget.xlsx'}
        with track((budget_import, 'session_user'), (budget_import, 'parse_budget'), (budget_import, 'snapshot')) as calls:
            r = self.client.post(url, content=workbook([['Код статьи', 'Название', 'Сумма'], ['001', 'Synthetic A', 150]]), headers=h)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([(x['code'], x['amount']) for x in r.json()['rows']], [('001', '150.00')])
        self.assertOffLoop(calls)
        with track((budget_import, 'session_user'), (budget_import, 'parse_budget')) as calls:
            r = self.client.post(url, content=b'not a workbook', headers=h)
        self.assertEqual((r.status_code, r.json()['detail']), (422, 'Не удалось прочитать Excel бюджета.'))
        self.assertOffLoop(calls)

    def test_cashflow_osv_preview(self):
        h = {**self.h, 'X-Company-ID': str(self.company)}
        data = {'bank_filename': 'bank.xlsx', 'bank_base64': base64.b64encode(bank_book()).decode(),
                'template_filename': 'template.xlsx', 'template_base64': base64.b64encode(template_book()).decode()}
        with track((cashflow_osv, 'edit'), (cashflow_osv, 'parse_bank'), (cashflow_osv, 'parse_template'), (cashflow_osv, 'log')) as calls:
            r = self.client.post('/api/cashflow-osv/preview', headers=h, json=data)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()['can_commit']); self.assertTrue(r.json()['has_template'])
        self.assertOffLoop(calls)
        with track((cashflow_osv, 'edit')) as calls:
            r = self.client.post('/api/cashflow-osv/preview', headers={**h, 'Content-Type': 'application/json'}, content=b'{"bank_filename":')
        self.assertEqual((r.status_code, r.json()['detail']), (422, 'Нужны банковский XLSX и, при наличии, XLSX образца отчёта.'))
        self.assertOffLoop(calls)


class BotArchiveUploadTests(OffLoopTestCase):
    BOT = ('offloop-test-bot', 'test-only-offloop-secret-' + 'x' * 32)

    def setUp(self):
        env = patch.dict(os.environ, {'BOT_CLIENT_ID': self.BOT[0], 'BOT_CLIENT_SECRET': self.BOT[1], 'BOT_REPORT_GROUPS': ''})
        env.start(); self.addCleanup(env.stop)
        base.SiteTests.setUp(self)
        with unit(True) as s:
            user = User(username='offloop_director', name='director', role='director', password_hash=hash_password('TestOnlyPassword123!'))
            s.add(user); s.flush()
            s.add(CompanyUser(company_id=self.company, user_id=user.id, role='director'))
            s.add(TelegramLink(user_id=user.id, telegram_user_id=20001))

    def upload(self, rid, fmt, content):
        return self.client.put(f'/api/bot/v1/report-archives/{rid}/files/{fmt}',
            params={'telegram_user_id': 20001, 'company_id': self.company}, content=content,
            headers={'X-Filename': quote('report.' + fmt)}, auth=self.BOT)

    def test_upload_file(self):
        r = self.client.post('/api/bot/v1/report-archives', params={'telegram_user_id': 20001}, auth=self.BOT,
            json={'company_id': self.company, 'title': 'Synthetic report', 'period_start': '2026-01-01',
                  'period_end': '2026-01-31', 'request_key': str(uuid4())})
        self.assertEqual(r.status_code, 200, r.text)
        rid = r.json()['id']
        names = ('authenticate_bot', 'authorize', 'valid_file', 'log')
        with track(*[(bot_report_archives, n) for n in names]) as calls:
            r = self.upload(rid, 'pdf', b'%PDF-1.4\nsynthetic private report\n%%EOF\n')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['status'], 'draft')
        self.assertOffLoop(calls)
        with track(*[(bot_report_archives, n) for n in names[:3]]) as calls:
            r = self.upload(rid, 'xlsx', b'PK\x03\x04 not a workbook')
        self.assertEqual((r.status_code, r.json()['detail']),
                         (422, 'Нужен корректный, не зашифрованный XLSX без макросов (до 100 МБ после распаковки).'))
        self.assertOffLoop(calls)


def tearDownModule():
    base.tearDownModule()


if __name__ == '__main__':
    unittest.main()
