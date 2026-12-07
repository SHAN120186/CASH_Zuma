"""Archive-only schema preparation; never connects to production."""
import os
import tempfile
import threading
import unittest
from pathlib import Path
from sqlalchemy import create_engine, inspect, text
from app.bot_archive_storage import prepare_archive_storage
from app.db import ReportArchive


class ArchiveStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_engine('sqlite:///' + str(Path(self.tmp.name) / 'test.sqlite3'))
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            conn.execute(text('CREATE TABLE companies (id INTEGER PRIMARY KEY)'))
            conn.execute(text('CREATE TABLE users (id INTEGER PRIMARY KEY)'))
            conn.execute(text('INSERT INTO companies (id) VALUES (1)'))
            conn.execute(text('INSERT INTO users (id) VALUES (1)'))

    def test_missing_existing_and_partial_tables_are_idempotent(self):
        ReportArchive.__table__.create(self.engine)
        with self.engine.begin() as conn:
            conn.execute(text("INSERT INTO report_archives (id, company_id, title, period_start, period_end, request_key, version, status, created_by, uploaded_at) VALUES (1,1,'synthetic','2026-01-01','2026-01-02','test-key',1,'draft',1,'2026-01-02')"))
        prepare_archive_storage(self.engine)
        prepare_archive_storage(self.engine)
        with self.engine.connect() as conn:
            self.assertTrue(inspect(conn).has_table('report_archive_files'))
            self.assertEqual(conn.execute(text('SELECT title FROM report_archives WHERE id=1')).scalar_one(), 'synthetic')

    def test_incompatible_existing_schema_is_left_untouched(self):
        with self.engine.begin() as conn:
            conn.execute(text('CREATE TABLE report_archives (id INTEGER PRIMARY KEY, title TEXT)'))
            conn.execute(text("INSERT INTO report_archives (id,title) VALUES (1,'preserve')"))
        with self.assertRaises(RuntimeError): prepare_archive_storage(self.engine)
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(text('SELECT title FROM report_archives')).scalar_one(), 'preserve')
            self.assertFalse(inspect(conn).has_table('report_archive_files'))

    def test_incorrect_foreign_key_is_rejected_without_touching_tables(self):
        ReportArchive.__table__.create(self.engine)
        with self.engine.begin() as conn:
            conn.execute(text('''CREATE TABLE report_archive_files (
                id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id),
                archive_id INTEGER NOT NULL REFERENCES companies(id), format VARCHAR(4) NOT NULL,
                filename VARCHAR(220) NOT NULL, mime VARCHAR(100) NOT NULL, sha256 VARCHAR(64) NOT NULL,
                size INTEGER NOT NULL, content BLOB NOT NULL, created_at DATETIME NOT NULL,
                UNIQUE (archive_id,format))'''))
        with self.assertRaisesRegex(RuntimeError, 'foreign keys'): prepare_archive_storage(self.engine)
        with self.engine.connect() as conn:
            fks = inspect(conn).get_foreign_keys('report_archive_files')
            self.assertTrue(any(f['constrained_columns'] == ['archive_id'] and f['referred_table'] == 'companies' for f in fks))

    def test_partial_unique_index_is_not_a_complete_idempotency_guard(self):
        with self.engine.begin() as conn:
            conn.execute(text('''CREATE TABLE report_archives (
                id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id),
                title VARCHAR(160) NOT NULL, period_start DATE NOT NULL, period_end DATE NOT NULL,
                request_key VARCHAR(36) NOT NULL, version INTEGER NOT NULL, status VARCHAR(10) NOT NULL,
                created_by INTEGER NOT NULL REFERENCES users(id), uploaded_at DATETIME NOT NULL,
                UNIQUE (company_id,version))'''))
            conn.execute(text("CREATE UNIQUE INDEX partial_archive_key ON report_archives (company_id,request_key) WHERE status='ready'"))
        with self.assertRaisesRegex(RuntimeError, 'uniqueness'): prepare_archive_storage(self.engine)
        with self.engine.connect() as conn:
            self.assertFalse(inspect(conn).has_table('report_archive_files'))

    def test_unique_index_cannot_replace_table_constraint(self):
        with self.engine.begin() as conn:
            conn.execute(text('''CREATE TABLE report_archives (
                id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id),
                title VARCHAR(160) NOT NULL, period_start DATE NOT NULL, period_end DATE NOT NULL,
                request_key VARCHAR(36) NOT NULL, version INTEGER NOT NULL, status VARCHAR(10) NOT NULL,
                created_by INTEGER NOT NULL REFERENCES users(id), uploaded_at DATETIME NOT NULL,
                UNIQUE (company_id,version))'''))
            conn.execute(text('CREATE UNIQUE INDEX archive_key_index ON report_archives (company_id,request_key)'))
        with self.assertRaisesRegex(RuntimeError, 'uniqueness'): prepare_archive_storage(self.engine)
        with self.engine.connect() as conn:
            self.assertFalse(inspect(conn).has_table('report_archive_files'))

    def test_sqlite_ddl_is_rolled_back_if_second_creation_fails(self):
        from unittest.mock import patch
        from app.bot_archive_storage import TABLES
        with patch.object(TABLES[1], 'create', side_effect=RuntimeError('synthetic failure')):
            with self.assertRaises(RuntimeError): prepare_archive_storage(self.engine)
        with self.engine.connect() as conn:
            self.assertFalse(inspect(conn).has_table('report_archives'))
            self.assertFalse(inspect(conn).has_table('report_archive_files'))

    def test_archive_failure_returns_503_without_leaking_database_errors(self):
        from unittest.mock import patch
        from fastapi import FastAPI, HTTPException
        from app.bot_archive_storage import ensure_archive_storage
        app = FastAPI()
        with patch('app.bot_archive_storage.prepare_archive_storage', side_effect=RuntimeError('secret synthetic error')):
            with self.assertRaises(HTTPException) as caught: ensure_archive_storage(app)
        self.assertEqual(caught.exception.status_code, 503)
        self.assertNotIn('secret', caught.exception.detail)
        self.assertFalse(getattr(app.state, 'bot_archive_storage_ready', False))


class PostgresArchiveStorageTests(unittest.TestCase):
    def test_concurrent_first_startup_creates_only_archive_tables(self):
        url = os.getenv('TEST_STORAGE_DATABASE_URL')
        if not url: self.skipTest('requires a new isolated PostgreSQL test database')
        from sqlalchemy.engine import make_url
        if not (make_url(url).database or '').startswith('zuma_test_'):
            raise RuntimeError('Test database must start with zuma_test_')
        engine = create_engine(url, pool_size=4)
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(text('CREATE TABLE companies (id INTEGER PRIMARY KEY)'))
            conn.execute(text('CREATE TABLE users (id INTEGER PRIMARY KEY)'))
            conn.execute(text('INSERT INTO companies (id) VALUES (1)'))
            conn.execute(text('INSERT INTO users (id) VALUES (1)'))
        barrier = threading.Barrier(2); errors = []
        def run():
            try:
                barrier.wait(timeout=10); prepare_archive_storage(engine)
            except Exception as exc: errors.append(exc)
        workers = [threading.Thread(target=run) for _ in range(2)]
        for worker in workers: worker.start()
        for worker in workers: worker.join(timeout=30)
        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        with engine.connect() as conn:
            self.assertEqual(set(inspect(conn).get_table_names()), {'companies', 'users', 'report_archives', 'report_archive_files'})
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO report_archives (id, company_id, title, period_start, period_end, request_key, version, status, created_by, uploaded_at) VALUES (1,1,'synthetic','2026-01-01','2026-01-02','test-key',1,'draft',1,'2026-01-02')"))
        prepare_archive_storage(engine)
        with engine.connect() as conn:
            self.assertEqual(conn.execute(text('SELECT title FROM report_archives WHERE id=1')).scalar_one(), 'synthetic')
        # A failed concurrent index can remain present but invalid in PostgreSQL.
        # It must not be treated as the table's idempotency constraint.
        with engine.begin() as conn:
            unique = inspect(conn).get_unique_constraints('report_archives')
            name = next(c['name'] for c in unique if tuple(c['column_names']) == ('company_id', 'request_key'))
            quoted = conn.dialect.identifier_preparer.quote(name)
            conn.exec_driver_sql(f'ALTER TABLE report_archives DROP CONSTRAINT {quoted}')
            conn.execute(text("INSERT INTO report_archives (id, company_id, title, period_start, period_end, request_key, version, status, created_by, uploaded_at) VALUES (2,1,'duplicate','2026-01-01','2026-01-02','test-key',2,'draft',1,'2026-01-02')"))
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
            from sqlalchemy.exc import IntegrityError
            with self.assertRaises(IntegrityError):
                conn.exec_driver_sql('CREATE UNIQUE INDEX CONCURRENTLY invalid_archive_key ON report_archives (company_id,request_key)')
            valid = conn.execute(text("SELECT indisvalid FROM pg_index WHERE indexrelid='invalid_archive_key'::regclass")).scalar_one()
            self.assertFalse(valid)
        with self.assertRaisesRegex(RuntimeError, 'uniqueness'): prepare_archive_storage(engine)
        with engine.connect() as conn:
            self.assertEqual(conn.execute(text('SELECT count(*) FROM report_archives')).scalar_one(), 2)
