"""Private bot archive API on synthetic, disposable data only."""
import io
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = tempfile.TemporaryDirectory()
os.environ['DATA_DIR'] = TMP.name
os.environ['ALLOWED_HOSTS'] = 'testserver,localhost,127.0.0.1'
os.environ['COOKIE_SECURE'] = '0'
os.environ['PUBLIC_ORIGIN'] = ''
os.environ.pop('DATABASE_URL', None)
if os.getenv('TEST_DATABASE_URL'):
    from sqlalchemy.engine import make_url
    if not (make_url(os.environ['TEST_DATABASE_URL']).database or '').startswith('zuma_test_'):
        raise RuntimeError('Test database must start with zuma_test_')
    os.environ['DATABASE_URL'] = os.environ['TEST_DATABASE_URL']
BOT = ('archive-test-bot', 'test-only-archive-secret-' + 'x' * 32)

from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import select
from app import clock
from app.db import Base, Company, CompanyUser, ReportArchive, ReportArchiveFile, Setting, TelegramLink, User, engine, initialize, unit
from app.main import app
from app.security import hash_password

PDF = b'%PDF-1.4\nsynthetic private report\n%%EOF\n'
def xlsx():
    book = Workbook(); book.active['A1'] = 'synthetic'
    out = io.BytesIO(); book.save(out); book.close()
    return out.getvalue()
XLSX = xlsx()

def tearDownModule():
    engine.dispose()

class BotArchiveTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {'BOT_CLIENT_ID': BOT[0], 'BOT_CLIENT_SECRET': BOT[1], 'BOT_REPORT_GROUPS': ''})
        self.env.start(); self.addCleanup(self.env.stop)
        clock.FROZEN = date(2026, 12, 7)
        Base.metadata.drop_all(engine); initialize()
        with unit(True) as s:
            self.companies = {c.code: c.id for c in s.scalars(select(Company))}
            self.users = {}
            for idx, role in enumerate(('director', 'finance', 'investor', 'auditor'), 1):
                user = User(username='archive_'+role, name=role, role=role, password_hash=hash_password('TestOnlyPassword123!'))
                s.add(user); s.flush()
                s.add(CompanyUser(company_id=self.companies['UZGERMED'], user_id=user.id, role=role))
                s.add(TelegramLink(user_id=user.id, telegram_user_id=10000+idx))
                self.users[role] = user.id
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.cid = self.companies['UZGERMED']
        self.other = self.companies['ZUMA']

    def tearDown(self):
        clock.FROZEN = None

    def body(self, company=None, key=None):
        return {'company_id': company or self.cid, 'title': 'Synthetic report',
                'period_start': '2026-01-01', 'period_end': '2026-01-31', 'request_key': str(key or uuid4())}

    def create(self, telegram=10001, body=None):
        return self.client.post('/api/bot/v1/report-archives', params={'telegram_user_id': telegram}, json=body or self.body(), auth=BOT)

    def upload(self, rid, fmt, telegram=10001, company=None, content=None, name=None):
        return self.client.put(f'/api/bot/v1/report-archives/{rid}/files/{fmt}',
            params={'telegram_user_id': telegram, 'company_id': company or self.cid},
            content=content if content is not None else (PDF if fmt == 'pdf' else XLSX),
            headers={'X-Filename': quote(name or ('report.'+fmt))}, auth=BOT)

    def listing(self, telegram=10001, company=None, **kwargs):
        return self.client.get('/api/bot/v1/report-archives',
            params={'telegram_user_id': telegram, 'company_id': company or self.cid, **kwargs}, auth=BOT)

    def download(self, rid, telegram=10001, company=None):
        return self.client.get(f'/api/bot/v1/report-archives/{rid}/files/pdf',
            params={'telegram_user_id': telegram, 'company_id': company or self.cid}, auth=BOT)

    def test_director_pair_idempotency_and_private_bytes(self):
        body = self.body(); r = self.create(body=body); self.assertEqual(r.status_code, 200, r.text)
        rid = r.json()['id']; self.assertEqual(self.create(body=body).json()['id'], rid)
        self.assertEqual(self.upload(rid, 'pdf').json()['status'], 'draft')
        self.assertEqual(self.download(rid).status_code, 404)
        r = self.upload(rid, 'xlsx'); self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['status'], 'ready')
        download = self.download(rid); self.assertEqual(download.status_code, 200, download.text)
        self.assertEqual(download.content, PDF); self.assertEqual(download.headers['cache-control'], 'no-store')
        self.assertEqual(self.upload(rid, 'pdf', content=b'%PDF-1.5\nchanged').status_code, 409)
        self.assertEqual([x['id'] for x in self.listing().json()['items']], [rid])

    def test_finance_can_upload_own_draft_without_receiving_ready_files(self):
        r = self.client.get('/api/bot/v1/report-archive-companies', params={'telegram_user_id':10002}, auth=BOT)
        self.assertEqual(r.status_code, 200, r.text)
        company = next(x for x in r.json()['items'] if x['id'] == self.cid)
        self.assertTrue(company['can_upload']); self.assertFalse(company['can_download'])
        director = self.create().json()['id']; finance = self.create(10002).json()['id']
        self.assertEqual([x['id'] for x in self.listing(10002, include_drafts=True).json()['items']], [finance])
        self.assertEqual(self.upload(director, 'pdf', telegram=10002).status_code, 403)
        self.assertEqual(self.upload(finance, 'pdf', telegram=10002).status_code, 200)
        self.assertEqual(self.upload(finance, 'xlsx', telegram=10002).json()['status'], 'ready')
        self.assertEqual(self.listing(10002, include_drafts=True).json()['items'], [])
        self.assertEqual(self.download(finance, telegram=10002).status_code, 403)

    def test_investor_read_only_and_auditor_no_archive(self):
        rid = self.create().json()['id']; self.upload(rid, 'pdf'); self.upload(rid, 'xlsx')
        self.assertEqual(self.download(rid, telegram=10003).status_code, 200)
        self.assertEqual(self.create(10003).status_code, 403)
        self.assertEqual(self.upload(rid, 'pdf', telegram=10003).status_code, 403)
        self.assertEqual(self.listing(10004).status_code, 403)
        self.assertEqual(self.download(rid, telegram=10004).status_code, 403)
        self.assertEqual(self.create(10004).status_code, 403)

    def test_company_isolation_link_revocation_and_authentication(self):
        rid = self.create().json()['id']
        self.assertEqual(self.create(body=self.body(self.other)).status_code, 403)
        self.assertEqual(self.upload(rid, 'pdf', company=self.other).status_code, 403)
        self.assertEqual(self.listing(company=self.other).status_code, 403)
        self.assertEqual(self.client.get('/api/bot/v1/report-archive-companies', params={'telegram_user_id':10001}).status_code, 401)
        with unit(True) as s:
            user = s.get(User, self.users['director']); user.active = False
        self.assertEqual(self.upload(rid, 'pdf').status_code, 403)

    def test_section_hidden_and_view_only_restrict_access(self):
        import json
        with unit(True) as s:
            s.add(Setting(key=f'sections:{self.cid}:{self.users["director"]}', value=json.dumps({'version': 1, 'sections': {'report':'hidden'}})))
        self.assertEqual(self.listing().status_code, 403)
        self.assertEqual(self.create().status_code, 403)
        companies = self.client.get('/api/bot/v1/report-archive-companies', params={'telegram_user_id':10001}, auth=BOT).json()['items']
        self.assertFalse(any(x['id'] == self.cid for x in companies))
        with unit(True) as s:
            s.get(Setting, f'sections:{self.cid}:{self.users["director"]}').value = json.dumps({'version': 2, 'sections': {'report':'view'}})
        self.assertEqual(self.create().status_code, 403)

    def test_invalid_files_and_size_limit(self):
        rid = self.create().json()['id']
        self.assertEqual(self.upload(rid, 'pdf', content=b'not a pdf').status_code, 422)
        self.assertEqual(self.upload(rid, 'xlsx', content=b'bad').status_code, 422)
        self.assertEqual(self.upload(rid, 'pdf', name='../report.pdf').status_code, 422)
        self.assertEqual(self.upload(rid, 'pdf', content=b'%PDF-' + b'x'*(20*1024*1024)).status_code, 413)
        for entry in ('../escape.xml', 'xl/vbaProject.bin', 'huge.xml'):
            output = io.BytesIO()
            with ZipFile(io.BytesIO(XLSX)) as original, ZipFile(output, 'w', ZIP_DEFLATED) as archive:
                for item in original.infolist(): archive.writestr(item, original.read(item.filename))
                archive.writestr(entry, b'x'*(31*1024*1024) if entry == 'huge.xml' else b'unsafe')
            self.assertEqual(self.upload(rid, 'xlsx', content=output.getvalue()).status_code, 422)
        self.assertEqual(self.listing(include_drafts=True).json()['items'][0]['formats'], [])

    def test_revocation_during_upload_cannot_write_bytes(self):
        from app.bot_report_archives import valid_file
        rid = self.create().json()['id']
        def revoke(raw, filename, fmt):
            result = valid_file(raw, filename, fmt)
            with unit(True) as s:
                s.get(CompanyUser, (self.cid, self.users['director'])).role = 'investor'
            return result
        with patch('app.bot_report_archives.valid_file', side_effect=revoke):
            result = self.upload(rid, 'pdf')
        self.assertEqual(result.status_code, 403, result.text)
        with unit() as s:
            self.assertEqual(list(s.scalars(select(ReportArchiveFile))), [])

    def test_inactive_company_and_forced_password_block_every_download(self):
        rid = self.create().json()['id']; self.upload(rid, 'pdf'); self.upload(rid, 'xlsx')
        with unit(True) as s:
            s.get(User, self.users['director']).must_change_password = True
        self.assertEqual(self.download(rid).status_code, 403)
        with unit(True) as s:
            s.get(User, self.users['director']).must_change_password = False
            s.get(Company, self.cid).active = False
        self.assertEqual(self.download(rid).status_code, 403)

    def test_concurrent_creation_and_pair_publication_postgres(self):
        if engine.dialect.name != 'postgresql': self.skipTest('requires isolated PostgreSQL')
        import threading
        barrier = threading.Barrier(2); responses = []; errors = []
        def run_create():
            try:
                client = TestClient(app)
                barrier.wait(timeout=10)
                r = client.post('/api/bot/v1/report-archives', params={'telegram_user_id':10001}, json=self.body(), auth=BOT)
                responses.append((r.status_code, r.json())); client.close()
            except Exception as exc: errors.append(exc)
        workers = [threading.Thread(target=run_create) for _ in range(2)]
        for worker in workers: worker.start()
        for worker in workers: worker.join(timeout=30)
        self.assertFalse(any(worker.is_alive() for worker in workers)); self.assertEqual(errors, [])
        self.assertEqual([r[0] for r in responses], [200, 200])
        self.assertEqual({r[1]['version'] for r in responses}, {1, 2})
        rid = responses[0][1]['id']; barrier = threading.Barrier(2); responses = []; errors = []
        def run_upload(fmt, content):
            try:
                client = TestClient(app)
                barrier.wait(timeout=10)
                r = client.put(f'/api/bot/v1/report-archives/{rid}/files/{fmt}',
                    params={'telegram_user_id':10001, 'company_id':self.cid}, content=content,
                    headers={'X-Filename': 'report.'+fmt}, auth=BOT)
                responses.append((r.status_code, r.json())); client.close()
            except Exception as exc: errors.append(exc)
        workers = [threading.Thread(target=run_upload, args=('pdf', PDF)), threading.Thread(target=run_upload, args=('xlsx', XLSX))]
        for worker in workers: worker.start()
        for worker in workers: worker.join(timeout=30)
        self.assertFalse(any(worker.is_alive() for worker in workers)); self.assertEqual(errors, [])
        self.assertEqual(sorted(r[0] for r in responses), [200, 200])
        self.assertEqual(self.download(rid).content, PDF)
