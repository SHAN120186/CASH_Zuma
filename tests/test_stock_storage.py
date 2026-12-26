"""Stock and purchase tables are added safely to an existing database. Synthetic data only.

The checks are built from TABLES, so a new table or column is covered without editing this file."""
import os
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import tests.test_site as base  # isolates DATA_DIR and DATABASE_URL before app.db is imported
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Column, ForeignKey, Integer, LargeBinary, MetaData, Table, UniqueConstraint, create_engine, inspect, text
from app import stock_storage as storage
from app.db import engine
from app.main import app

TABLES = storage.TABLES
NAMES = {t.name for t in TABLES}
PARENTS = {fk.column.table.name for t in TABLES for fk in t.foreign_keys} - NAMES


def names(bind):
    with bind.connect() as conn:
        return set(inspect(conn).get_table_names())


def uniques(table):
    return [tuple(u.columns.keys()) for u in table.constraints if isinstance(u, UniqueConstraint)]


def damaged(table, *, drop=None, retype=None, nullable=None, without=None, relink=None):
    """The same table with one difference from the model."""
    meta = MetaData()
    for name in {fk.column.table.name for fk in table.foreign_keys} | {'users', 'companies'}:
        if name != table.name:
            Table(name, meta, Column('id', Integer, primary_key=True))
    def target(column, fk):
        if column.name != relink: return fk.target_fullname
        return 'users.id' if fk.column.table.name != 'users' else 'companies.id'
    columns = [Column(c.name, LargeBinary() if c.name == retype else c.type, *(ForeignKey(target(c, fk)) for fk in c.foreign_keys),
                      primary_key=c.primary_key, nullable=True if c.name == nullable else c.nullable) for c in table.columns if c.name != drop]
    return Table(table.name, meta, *columns, *(UniqueConstraint(*u) for u in uniques(table) if u != without and drop not in u))


def damages(table):
    plain = [c for c in table.columns if not c.primary_key and not c.foreign_keys]
    yield 'columns', dict(drop=plain[-1].name)
    yield 'type', dict(retype=next(c.name for c in plain if not any(c.name in u for u in uniques(table))))
    yield 'nullability', dict(nullable=next(c.name for c in table.columns if not c.primary_key and not c.nullable))
    yield from (('uniqueness', dict(without=u)) for u in uniques(table))
    yield from (('foreign keys', dict(relink=c.name)) for c in table.columns if c.foreign_keys)


class StorageRules:
    """The same rules for SQLite and PostgreSQL. self.engine sees only the parent tables."""
    def prepare_parents(self):
        with self.engine.begin() as conn:
            for name in sorted(PARENTS):
                conn.execute(text(f'CREATE TABLE {name} (id INTEGER PRIMARY KEY)'))
                conn.execute(text(f'INSERT INTO {name} (id) VALUES (1)'))

    def test_every_partial_state_is_completed_and_repeated_start_changes_nothing(self):
        for count in range(len(TABLES) + 1):
            with self.subTest(existing=count):
                for table in TABLES[:count]: table.create(self.engine)
                storage.prepare_stock_storage(self.engine); storage.prepare_stock_storage(self.engine)
                self.assertEqual(names(self.engine), NAMES | PARENTS)
                with self.engine.connect() as conn:
                    for table in TABLES:
                        self.assertLessEqual({i.name for i in table.indexes}, {i['name'] for i in inspect(conn).get_indexes(table.name)})
                for table in reversed(TABLES): table.drop(self.engine)

    def test_existing_rows_stay(self):
        TABLES[0].create(self.engine)
        with self.engine.begin() as conn:
            values = {c.name: 1 for c in TABLES[0].columns if c.foreign_keys}
            values |= {c.name: 'synthetic' for c in TABLES[0].columns if not c.nullable and c.default is None and not c.foreign_keys and not c.primary_key}
            conn.execute(TABLES[0].insert().values(**values))
            before = conn.execute(TABLES[0].select()).all()
        storage.prepare_stock_storage(self.engine)
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(TABLES[0].select()).all(), before); self.assertEqual(len(before), 1)

    def test_an_incompatible_table_is_refused_and_nothing_is_created(self):
        for index, table in enumerate(TABLES):
            for reason, change in damages(table):
                with self.subTest(table=table.name, **change):
                    for earlier in TABLES[:index]: earlier.create(self.engine)
                    broken = damaged(table, **change); broken.create(self.engine)
                    before = names(self.engine)
                    with self.assertRaisesRegex(RuntimeError, reason): storage.prepare_stock_storage(self.engine)
                    self.assertEqual(names(self.engine), before)
                    broken.drop(self.engine)
                    for earlier in reversed(TABLES[:index]): earlier.drop(self.engine)

    def test_a_failure_in_the_middle_rolls_everything_back(self):
        with patch.object(TABLES[-1], 'create', side_effect=RuntimeError('synthetic failure')):
            with self.assertRaisesRegex(RuntimeError, 'synthetic'): storage.prepare_stock_storage(self.engine)
        self.assertEqual(names(self.engine), PARENTS)


class SqliteStorageTests(StorageRules, unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.engine = create_engine('sqlite:///' + str(Path(tmp.name) / 'test.sqlite3')); self.addCleanup(self.engine.dispose)
        self.prepare_parents()

    def test_a_failure_is_503_without_details(self):
        site = FastAPI()
        with patch('app.stock_storage.prepare_stock_storage', side_effect=RuntimeError('secret synthetic error')):
            with self.assertLogs(level='WARNING') as logs, self.assertRaises(HTTPException) as caught: storage.ensure_stock_storage(site)
        self.assertEqual(caught.exception.status_code, 503)
        self.assertNotIn('secret', caught.exception.detail + ''.join(logs.output))
        self.assertFalse(getattr(site.state, 'stock_storage_ready', False))


@unittest.skipUnless(os.getenv('TEST_DATABASE_URL'), 'requires the isolated PostgreSQL test database')
class PostgresStorageTests(StorageRules, unittest.TestCase):
    """Each test owns a temporary schema, so the ordinary TEST_DATABASE_URL of the CI job is enough."""
    def setUp(self):
        schema = 'stock_' + uuid.uuid4().hex
        with engine.begin() as conn: conn.execute(text(f'CREATE SCHEMA {schema}'))
        def drop():
            with engine.begin() as conn: conn.execute(text(f'DROP SCHEMA {schema} CASCADE'))
        self.addCleanup(drop)
        self.engine = create_engine(engine.url, pool_size=4, connect_args={'options': f'-csearch_path={schema}'})
        self.addCleanup(self.engine.dispose); self.prepare_parents()

    def test_two_first_starts_at_once(self):
        gate = threading.Barrier(2); errors = []
        def run():
            try: gate.wait(timeout=10); storage.prepare_stock_storage(self.engine)
            except Exception as exc: errors.append(exc)
        workers = [threading.Thread(target=run) for _ in range(2)]
        for w in workers: w.start()
        for w in workers: w.join(timeout=30)
        self.assertEqual(errors, []); self.assertEqual(names(self.engine), NAMES | PARENTS)

    def test_a_busy_table_never_blocks_the_start_for_long(self):
        errors = []
        def run():
            try: storage.prepare_stock_storage(self.engine)
            except Exception as exc: errors.append(str(exc))
        worker = threading.Thread(target=run)
        with self.engine.connect() as busy:
            busy.execute(text('UPDATE users SET id=id')); worker.start(); worker.join(timeout=10)
            waiting = worker.is_alive(); busy.rollback()
        worker.join(timeout=30)
        self.assertFalse(waiting, 'the start waits without a limit'); self.assertIn('lock timeout', errors[0])
        storage.prepare_stock_storage(self.engine); self.assertEqual(names(self.engine), NAMES | PARENTS)


class ExistingDatabaseTests(base.SiteTests):
    """UZGERMED_EXISTING_DATABASE=1: initialize() is skipped and only the missing tables are added."""
    def setUp(self):
        super().setUp()
        app.state.stock_storage_ready = False
        self.addCleanup(setattr, app.state, 'stock_storage_ready', False)
        with engine.begin() as conn:
            for table in reversed(TABLES): table.drop(conn)

    def start(self):
        with patch.dict(os.environ, {'UZGERMED_EXISTING_DATABASE': '1'}), patch('app.main.initialize') as init:
            with TestClient(app) as client: self.assertEqual(client.get('/health').status_code, 200)
        init.assert_not_called()

    def test_the_start_adds_only_the_new_tables(self):
        rid = self.request('600').json()['id']; before = names(engine); self.assertFalse(before & NAMES)
        self.start()
        self.assertEqual(names(engine) - before, NAMES); self.assertEqual(self.row(rid)['amount'], '600.00')

    def test_payments_work_while_stock_is_unavailable_and_the_first_use_retries(self):
        with patch('app.stock_storage.prepare_stock_storage', side_effect=RuntimeError('synthetic')), self.assertLogs(level='WARNING'):
            self.start()
            self.assertEqual(self.client.get('/api/stock/products', headers=self.h).status_code, 503)
            for path in ('/api/bootstrap', '/api/requests', '/api/ledger'):
                self.assertEqual(self.client.get(path, headers=self.h).status_code, 200, path)
            r = self.request('600'); self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(names(engine) & NAMES)
        r = self.client.get('/api/stock/products', headers=self.h); self.assertEqual(r.status_code, 200, r.text)
        self.assertLessEqual(NAMES, names(engine))


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(c) for c in (SqliteStorageTests, PostgresStorageTests))
    # Only the own checks: the inherited SiteTests run in tests/test_site.py.
    suite.addTests(ExistingDatabaseTests(n) for n in ExistingDatabaseTests.__dict__ if n.startswith('test_'))
    return suite


def tearDownModule(): base.tearDownModule()


if __name__ == '__main__': unittest.main()
