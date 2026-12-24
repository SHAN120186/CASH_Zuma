"""Индексы, кэш статических файлов Vite, журнал медленных запросов и /build.json. Отдельная временная БД."""
import os,sys,tempfile,unittest,json,re,itertools,threading
from contextlib import contextmanager
from pathlib import Path
from unittest import mock
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
TMP=tempfile.TemporaryDirectory()
os.environ['DATA_DIR']=TMP.name
os.environ['ALLOWED_HOSTS']='testserver,localhost,127.0.0.1'
os.environ['COOKIE_SECURE']='0'
os.environ['PUBLIC_ORIGIN']=''
os.environ.pop('DATABASE_URL',None)
os.environ.pop('UZGERMED_EXISTING_DATABASE',None)
os.environ.pop('SLOW_REQUEST_MS',None)
from fastapi.testclient import TestClient
from sqlalchemy import select, inspect, text, event
from app import main
from app.main import app
from app.db import *
from app.db import _index_table
from app.bank_statement_models import BankStatementLine
from app.security import hash_password
PASSWORD='OnlyForTemporaryTests_9841!'
NEW_INDEXES={'ix_bank_statement_lines_batch':('bank_statement_lines',['batch_id']),
             'ix_bank_statement_lines_account_date':('bank_statement_lines',['account_id','date']),
             'ix_bank_statement_lines_ledger':('bank_statement_lines',['ledger_id']),
             'ix_bank_statement_batches_account_status':('bank_statement_batches',['account_id','status']),
             'ix_ledger_to_account':('ledger',['to_account_id']),
             'ix_audit_log_entity':('audit_log',['entity','entity_id'])}
ASSETS=ROOT/'app'/'static'/'erp'/'assets'

def tearDownModule():
    engine.dispose()
    TMP.cleanup()

def indexes():
    found={}
    with engine.connect() as conn:
        schema=inspect(conn)
        for table in ('bank_statement_lines','bank_statement_batches','ledger','audit_log'):
            for index in schema.get_indexes(table):found[index['name']]=(table,index['column_names'])
    return found

class FakeConnection:
    def __init__(self,log,fail):self.log,self.fail=log,fail
    def execute(self,statement):
        sql=str(statement);self.log.append(sql)
        if self.fail and self.fail in sql:raise RuntimeError('lock timeout')

class FakeEngine:
    """Records the statements of each transaction without a PostgreSQL server."""
    def __init__(self,fail=None):
        self.dialect=type('Dialect',(),{'name':'postgresql'})();self.transactions=[];self.fail=fail
    @contextmanager
    def begin(self):
        log=[];self.transactions.append(log)
        yield FakeConnection(log,self.fail)

class IndexTests(unittest.TestCase):
    def setUp(self):
        Base.metadata.drop_all(engine)
    def test_new_indexes_exist_after_startup(self):
        with mock.patch.dict(os.environ,{},clear=False):
            os.environ.pop('UZGERMED_EXISTING_DATABASE',None)
            with TestClient(app) as client:self.assertEqual(client.get('/health').status_code,200)
        found=indexes()
        for name,expected in NEW_INDEXES.items():self.assertEqual(found.get(name),expected,name)
        # Earlier indexes and the unique ledger reference stay as they were.
        self.assertIn('ix_ledger_category_date',found);self.assertIn('ix_ledger_reversal_of',found)
    def test_new_indexes_do_not_repeat_an_existing_one(self):
        initialize()
        with engine.connect() as conn:
            schema=inspect(conn)
            for name,(table,columns) in NEW_INDEXES.items():
                others=[i for i in schema.get_indexes(table) if i['name']!=name]
                others+=[{'column_names':u['column_names']} for u in schema.get_unique_constraints(table)]
                for other in others:
                    self.assertNotEqual(other['column_names'][:len(columns)],columns,(name,other))
    def test_initialize_skips_bank_indexes_when_their_tables_are_absent(self):
        # Scripts that import only app.db (worker, manage, render_start) never had the bank tables created by initialize().
        bank_tables=[Base.metadata.tables['bank_statement_lines'],Base.metadata.tables['bank_statement_batches']]
        Base.metadata.drop_all(engine)
        original=Base.metadata.create_all
        def without_bank(bind,**kw):
            tables=[t for t in Base.metadata.sorted_tables if t not in bank_tables]
            return original(bind,tables=tables,**kw)
        with mock.patch.object(Base.metadata,'create_all',side_effect=without_bank):initialize()
        with engine.connect() as conn:
            names=set(inspect(conn).get_table_names())
            self.assertNotIn('bank_statement_lines',names)
            self.assertIn('ix_ledger_to_account',{i['name'] for i in inspect(conn).get_indexes('ledger')})
    def test_ensure_is_idempotent_and_swallows_a_failing_index(self):
        initialize()
        with self.assertNoLogs('app.db','WARNING'):
            ensure_performance_indexes(engine);ensure_performance_indexes(engine)
        self.assertTrue(set(NEW_INDEXES)<=set(indexes()))
        with engine.begin() as conn:
            conn.execute(text('DROP INDEX ix_bank_statement_lines_batch'))
            conn.execute(text('DROP INDEX ix_ledger_to_account'))
        broken='CREATE INDEX IF NOT EXISTS ix_broken ON no_such_table (x)'
        patched=[PERFORMANCE_INDEXES[0],broken]+[d for d in PERFORMANCE_INDEXES[1:]]
        with mock.patch('app.db.PERFORMANCE_INDEXES',patched):
            with self.assertLogs('app.db','WARNING') as logs:ensure_performance_indexes(engine)
        self.assertEqual(len(logs.records),1)
        self.assertIn('ix_broken',logs.output[0])
        found=indexes()
        self.assertIn('ix_bank_statement_lines_batch',found);self.assertIn('ix_ledger_to_account',found)
    def test_existing_indexes_are_not_created_again(self):
        initialize();ensure_performance_indexes(engine)
        statements=[]
        def capture(conn,cursor,statement,parameters,context,executemany):statements.append(statement)
        event.listen(engine,'before_cursor_execute',capture)
        try:ensure_performance_indexes(engine)
        finally:event.remove(engine,'before_cursor_execute',capture)
        self.assertFalse([s for s in statements if 'CREATE INDEX' in s.upper()],statements)
        with engine.begin() as conn:conn.execute(text('DROP INDEX ix_ledger_to_account'))
        statements.clear();event.listen(engine,'before_cursor_execute',capture)
        try:ensure_performance_indexes(engine)
        finally:event.remove(engine,'before_cursor_execute',capture)
        self.assertEqual([s for s in statements if 'CREATE INDEX' in s.upper()],['CREATE INDEX IF NOT EXISTS ix_ledger_to_account ON ledger (to_account_id)'])
    def test_postgresql_sets_lock_timeout_in_each_transaction(self):
        fake=FakeEngine(fail='ix_bank_statement_lines_ledger')
        with self.assertLogs('app.db','WARNING') as logs:ensure_performance_indexes(fake)
        self.assertEqual(len(fake.transactions),len(PERFORMANCE_INDEXES))
        for log,ddl in zip(fake.transactions,PERFORMANCE_INDEXES):
            self.assertEqual(log,["SET LOCAL lock_timeout = '3s'",ddl])
        self.assertEqual(len(logs.records),1);self.assertIn('ix_bank_statement_lines_ledger',logs.output[0])
    def test_index_table_names(self):
        self.assertEqual({_index_table(d) for d in PERFORMANCE_INDEXES},
                         {'ledger','payment_requests','request_cash_fundings','request_documents','bank_statement_lines','bank_statement_batches','audit_log'})
    def test_batch_lines_query_uses_the_batch_index(self):
        initialize()
        query=select(BankStatementLine).where(BankStatementLine.batch_id==7).order_by(BankStatementLine.line)
        sql=str(query.compile(engine,compile_kwargs={'literal_binds':True}))
        with engine.connect() as conn:
            plan=' '.join(str(row[-1]) for row in conn.exec_driver_sql('EXPLAIN QUERY PLAN '+sql))
        self.assertIn('ix_bank_statement_lines_batch',plan)
        account_day=select(BankStatementLine.id).where(BankStatementLine.account_id==3,BankStatementLine.date=='2026-12-01')
        sql=str(account_day.compile(engine,compile_kwargs={'literal_binds':True}))
        with engine.connect() as conn:
            plan=' '.join(str(row[-1]) for row in conn.exec_driver_sql('EXPLAIN QUERY PLAN '+sql))
        self.assertIn('ix_bank_statement_lines_account_date',plan)

class LifespanTests(unittest.TestCase):
    def setUp(self):
        Base.metadata.drop_all(engine);initialize()
    def test_existing_database_adds_indexes_without_initialize(self):
        with mock.patch.dict(os.environ,{'UZGERMED_EXISTING_DATABASE':'1'}),\
             mock.patch('app.main.ensure_performance_indexes') as ensure,mock.patch('app.main.initialize') as init:
            with TestClient(app) as client:self.assertEqual(client.get('/health').status_code,200)
        ensure.assert_called_once_with(engine);init.assert_not_called()
    def test_new_database_still_initializes(self):
        os.environ.pop('UZGERMED_EXISTING_DATABASE',None)
        with mock.patch('app.main.ensure_performance_indexes') as ensure,mock.patch('app.main.initialize') as init:
            with TestClient(app):pass
        init.assert_called_once_with();ensure.assert_not_called()
    def test_existing_database_start_survives_index_failure(self):
        with mock.patch.dict(os.environ,{'UZGERMED_EXISTING_DATABASE':'1'}),\
             mock.patch('app.db.PERFORMANCE_INDEXES',['CREATE INDEX IF NOT EXISTS ix_broken ON no_such_table (x)']):
            with self.assertLogs('app.db','WARNING'):
                with TestClient(app) as client:self.assertEqual(client.get('/health').status_code,200)

class CacheHeaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Base.metadata.drop_all(engine);initialize()
        cls.client=TestClient(app)
    @classmethod
    def tearDownClass(cls):cls.client.close()
    def test_hashed_asset_is_immutable(self):
        asset=sorted(p.name for p in ASSETS.iterdir() if p.is_file())[0]
        r=self.client.get('/static/erp/assets/'+asset)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers['cache-control'],'public, max-age=31536000, immutable')
        self.assertEqual(r.headers['x-content-type-options'],'nosniff')
        r=self.client.head('/static/erp/assets/'+asset)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers['cache-control'],'public, max-age=31536000, immutable')
    def test_missing_asset_and_other_pages_are_not_cached(self):
        r=self.client.get('/static/erp/assets/missing-0000.js')
        self.assertEqual(r.status_code,404);self.assertNotIn('cache-control',r.headers)
        self.assertEqual(self.client.get('/').headers['cache-control'],'no-store')
        self.assertEqual(self.client.get('/version.json').headers['cache-control'],'no-store')
        self.assertEqual(self.client.get('/build.json').headers['cache-control'],'no-store')
        self.assertEqual(self.client.get('/api/me').headers['cache-control'],'no-store')
        other=self.client.get('/static/erp/index.html')
        self.assertEqual(other.status_code,200);self.assertNotIn('cache-control',other.headers)
    def test_non_get_asset_request_is_not_marked(self):
        asset=sorted(p.name for p in ASSETS.iterdir() if p.is_file())[0]
        r=self.client.options('/static/erp/assets/'+asset)
        self.assertNotEqual(r.headers.get('cache-control'),'public, max-age=31536000, immutable')

class SlowLogTests(unittest.TestCase):
    def setUp(self):
        Base.metadata.drop_all(engine);initialize()
        with unit(True) as s:
            admin=User(username='admin',name='Test Admin',role='admin',password_hash=hash_password(PASSWORD));s.add(admin);s.flush()
            for c in s.scalars(select(Company).where(Company.code!='UNASSIGNED')):s.add(CompanyUser(company_id=c.id,user_id=admin.id,role='finance'))
        self.client=TestClient(app)
        r=self.client.post('/api/login',json={'username':'admin','password':PASSWORD});self.assertEqual(r.status_code,200,r.text)
    def tearDown(self):
        self.client.close();os.environ.pop('SLOW_REQUEST_MS',None)
    def test_slow_request_logs_route_template_and_sql_count(self):
        os.environ['SLOW_REQUEST_MS']='0.001'
        with self.assertLogs('cash_zuma.slow','WARNING') as logs:
            r=self.client.get('/api/requests/987654/cash-funding?note=private-text')
        self.assertEqual(len(logs.records),1,logs.output)
        message=logs.records[0].getMessage()
        self.assertRegex(message,r'^slow request GET /api/requests/\{id\}/cash-funding '+str(r.status_code)+r' \d+ ms sql=[1-9]\d*$')
        for secret in ('987654','private-text','admin','?'):self.assertNotIn(secret,message)
        self.assertNotIn('server-timing',r.headers)
    def test_fast_request_is_not_logged_at_default_threshold(self):
        os.environ.pop('SLOW_REQUEST_MS',None)
        ticks=itertools.count(0.0,0.005)
        with mock.patch('app.main.perf_counter',side_effect=lambda:next(ticks)),self.assertNoLogs('cash_zuma.slow'):
            self.assertEqual(self.client.get('/api/me').status_code,200)
        ticks=itertools.count(0.0,1.5)
        with mock.patch('app.main.perf_counter',side_effect=lambda:next(ticks)),self.assertLogs('cash_zuma.slow') as logs:
            self.assertEqual(self.client.get('/api/me').status_code,200)
        self.assertRegex(logs.records[0].getMessage(),r'^slow request GET /api/me 200 1500 ms sql=[1-9]\d*$')
    def test_threshold_values(self):
        cases={'':1000.0,'0':1000.0,'abc':1000.0,'250':250.0,'off':None,'OFF':None,'-1':None}
        for raw,expected in cases.items():
            os.environ['SLOW_REQUEST_MS']=raw
            self.assertEqual(main.slow_request_ms(),expected,raw)
        os.environ['SLOW_REQUEST_MS']='off'
        ticks=itertools.count(0.0,100.0)
        with mock.patch('app.main.perf_counter',side_effect=lambda:next(ticks)),self.assertNoLogs('cash_zuma.slow'):
            self.client.get('/api/me')
    def test_health_and_static_are_not_timed(self):
        os.environ['SLOW_REQUEST_MS']='0.001'
        with self.assertNoLogs('cash_zuma.slow'):
            self.client.get('/health');self.client.get('/static/erp/index.html');self.client.get('/static/erp/assets/missing.js')
    def test_unmatched_route_is_not_named_by_its_url(self):
        os.environ['SLOW_REQUEST_MS']='0.001'
        with self.assertLogs('cash_zuma.slow') as logs:
            self.assertEqual(self.client.get('/api/no-such-thing-4242').status_code,404)
        self.assertEqual(logs.records[0].getMessage().split()[3],'unmatched')
        self.assertNotIn('4242',logs.output[0])
    def test_counter_does_not_leak_between_concurrent_requests_or_outside_them(self):
        os.environ['SLOW_REQUEST_MS']='0.001'
        with self.assertLogs('cash_zuma.slow') as logs:self.client.get('/api/me')
        single=int(logs.records[0].getMessage().rsplit('sql=',1)[1])
        # Outside a request the listener has no counter and does nothing.
        self.assertIsNone(main.SQL_COUNT.get())
        with unit() as s:s.execute(select(1))
        cookie=self.client.cookies.get('zuma_session')
        results=[];barrier=threading.Barrier(6)
        def run():
            client=TestClient(app,cookies={'zuma_session':cookie})
            barrier.wait();results.append(client.get('/api/me').status_code);client.close()
        with self.assertLogs('cash_zuma.slow') as logs:
            threads=[threading.Thread(target=run) for _ in range(6)]
            for t in threads:t.start()
            for t in threads:t.join()
        self.assertEqual(results,[200]*6)
        counts=[int(r.getMessage().rsplit('sql=',1)[1]) for r in logs.records]
        self.assertEqual(counts,[single]*6)
    def test_size_limit_and_origin_checks_unchanged(self):
        r=self.client.post('/api/logout',content=b'x'*70000,headers={'content-type':'application/json'})
        self.assertEqual(r.status_code,413);self.assertEqual(r.json(),{'detail':'Неверный размер запроса.'})
        r=self.client.post('/api/logout',json={},headers={'origin':'https://evil.example'})
        self.assertEqual(r.status_code,403);self.assertEqual(r.json(),{'detail':'Запрос с другого сайта запрещён.'})

class BuildInfoTests(unittest.TestCase):
    def test_build_json_is_unchanged_and_read_once(self):
        main.release_version_text.cache_clear()
        client=TestClient(app)
        release=json.loads((ROOT/'release.json').read_text(encoding='utf-8'))
        os.environ.pop('RENDER_GIT_COMMIT',None)
        for _ in range(3):
            r=client.get('/build.json')
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.json(),{'version':release['version'],'commit':''})
            self.assertEqual(r.headers['cache-control'],'no-store')
        info=main.release_version_text.cache_info()
        self.assertEqual((info.misses,info.hits),(1,2))
        with mock.patch.dict(os.environ,{'RENDER_GIT_COMMIT':'abc123'}):
            self.assertEqual(client.get('/build.json').json(),{'version':release['version'],'commit':'abc123'})
        client.close()
    def test_new_year_look_can_be_switched_off_for_everyone(self):
        client=TestClient(app)
        with mock.patch.dict(os.environ,{'NEW_YEAR_THEME':' OFF '}):
            self.assertIs(client.get('/build.json').json()['new_year'],False)
        for value in ('','on'):
            with mock.patch.dict(os.environ,{'NEW_YEAR_THEME':value}):
                self.assertNotIn('new_year',client.get('/build.json').json())
        client.close()

if __name__=='__main__':unittest.main(verbosity=2)
