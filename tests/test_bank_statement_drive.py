"""No network or real credentials. Exercise the same discovery, XLSX and preview routes."""
from hashlib import sha256
import json
import os
import unittest
from unittest.mock import patch

from sqlalchemy import select, func

from tests import test_bank_statement_api as api
from tests.test_bank_period_parser import raw, workbook
from app.db import Account, Company, Ledger, unit
from app.bank_statement_drive import XLSX
from app.bank_statement_models import BankStatementBatch

FOLDER = 'synthetic-bank-folder'
PATH = '/api/bank-statements/drive/'


class FakeDrive:
    def __init__(self, contents):
        self.contents = contents
        self.downloads = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get(self, url, params, **kw):
        if url.endswith('/files'):
            assert FOLDER in params['q']
            index = int(params.get('pageToken', 0))
            self.page = {'files':[]}
            if self.contents:
                data = self.contents[index]
                self.page['files'].append(dict(id='synthetic_file_'+str(index),mimeType=XLSX,
                    sha256Checksum=sha256(data).hexdigest(),size=str(len(data)),parents=[FOLDER]))
                if index+1 < len(self.contents):
                    self.page['nextPageToken'] = str(index+1)
        else:
            assert params['alt'] == 'media'
            self.downloads += 1
            self.data = self.contents[int(url.rsplit('_',1)[1])]
        return self

    def json(self):
        return self.page

    def raise_for_status(self):
        pass

    def iter_content(self, size):
        yield self.data


class DriveTests(api.BankStatementTests):
    def setUp(self):
        super().setUp()
        with unit() as s:
            self.code = s.get(Company, s.get(Account,self.acc).company_id).code
        self.drive = FakeDrive([])
        self.enterContext(patch.dict(os.environ, {'BANK_DRIVE_FOLDERS':json.dumps({self.code:FOLDER}),
                                                  'GOOGLE_APPLICATION_CREDENTIALS':'test-only'}))
        self.enterContext(patch('app.bank_statement_drive._session',return_value=self.drive))

    def bind(self):
        draft = self.preview(self.source()).json()
        self.assertEqual(self.commit(draft['id']).status_code,200)

    def book(self, inn='300000001', number='20200000000000000001'):
        book = workbook()
        book.active['A3'] = f'Счет: {number} Synthetic Company ИНН: {inn}'
        return raw(book)

    def find(self):
        client, headers = self.payer
        response = client.get(PATH+'next',headers=headers)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()['statement']

    def prepare(self, item):
        client, headers = self.payer
        return client.post(PATH+'preview',headers=headers,
                           json={key:item[key] for key in ('account_id','token','digest')})

    def test_unknown_company_wrong_account_and_other_payee_never_reach_preview(self):
        self.drive.contents = [self.book()]
        self.assertIsNone(self.find())
        self.bind()
        self.drive.contents = [self.book(inn='300000002'), self.book(number='20200840000000000002'), b'invalid']
        self.assertIsNone(self.find())
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(BankStatementBatch)),1)

    def test_discovery_is_read_only_and_same_bytes_reuse_draft(self):
        self.bind()
        data = self.book()
        self.drive.contents = [self.book(inn='300000002'),data,data]
        with unit() as s:
            count = s.scalar(select(func.count()).select_from(Ledger))
        found = self.find()
        self.assertEqual(self.drive.downloads,2)
        self.assertEqual(found['account_id'],self.acc)
        self.assertEqual(found['closing'],'45.15')
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(BankStatementBatch)),1)
        opened = self.prepare(found)
        self.assertEqual(opened.status_code,200,opened.text)
        self.assertEqual(opened.json()['status'],'preview')
        self.assertEqual(self.prepare(found).json()['id'],opened.json()['id'])
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(Ledger)),count)
            self.assertEqual(s.scalar(select(func.count()).select_from(BankStatementBatch)),2)

    def test_replaced_file_and_changed_account_rejected(self):
        self.bind()
        self.drive.contents = [self.book()]
        found = self.find()
        self.assertEqual(self.prepare(dict(found,account_id=self.acc+1)).status_code,409)
        self.drive.contents = []
        self.assertEqual(self.prepare(found).status_code,409)
        with unit() as s:
            self.assertEqual(s.scalar(select(func.count()).select_from(BankStatementBatch)),1)

    def test_no_configuration_no_external_access(self):
        client, headers = self.payer
        with patch.dict(os.environ, {'BANK_DRIVE_FOLDERS':'{}'}), patch('app.bank_statement_drive._session') as remote:
            self.assertEqual(client.get(PATH+'next',headers=headers).status_code,409)
            remote.assert_not_called()


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(DriveTests(name) for name in loader.getTestCaseNames(DriveTests)
                              if name in vars(DriveTests))


def tearDownModule():
    api.tearDownModule()
