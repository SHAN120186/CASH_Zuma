"""Restore a real dump into an isolated database and verify financial row counts and sums."""
import sys,uuid,subprocess,hashlib
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from settings_loader import load_config
load_config()
import worker
import psycopg
from psycopg import sql
from deploy.credential_backup import credential_snapshot, credential_snapshots_match
url=worker.engine.url;name='zuma_restore_'+uuid.uuid4().hex[:12]
dump=worker.backup_postgres()
def connect(db):return psycopg.connect(host=url.host,port=url.port,user=url.username,password=url.password,dbname=db,autocommit=True,connect_timeout=10)
with connect('postgres') as admin:
    admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    try:
        env={**worker.pg_environment(),'PGDATABASE':name}
        subprocess.run([worker.pg_tool('pg_restore'),'--no-owner','--exit-on-error','--dbname',name,str(dump)],env=env,check=True,capture_output=True)
        with connect(url.database) as source,connect(name) as restored:
            assert credential_snapshots_match(credential_snapshot(source), credential_snapshot(restored)), 'Credential backup verification failed'
            # Stock and purchase tables appeared in 2.53.0: a database of an earlier version does not have them yet.
            stock=[table for table in ('stock_products','stock_lots','purchase_orders','purchase_order_lines','purchase_payments','stock_documents','stock_movements')
                   if source.execute('SELECT to_regclass(%s)',(table,)).fetchone()[0]]
            for table in ('users','company_users','accounts','ledger','categories','budgets','payment_requests','expected_receipts','model_versions','documents','companies','cash_plans','plan_notes','plan_import_batches','import_batches','settings',
                          'request_documents','calendar_days','delegations','audit_log',*stock):
                query=sql.SQL('SELECT count(*) FROM {}').format(sql.Identifier(table))
                # backup_postgres() records the finished dump in the journal, so that one entry is not in the copy.
                later=1 if table=='audit_log' else 0
                assert source.execute(query).fetchone()[0]==restored.execute(query).fetchone()[0]+later,table
            def documents_digest(connection,table):
                checksum=hashlib.sha256()
                query=sql.SQL('SELECT id,content FROM {} ORDER BY id').format(sql.Identifier(table))
                for ident,content in connection.execute(query):
                    checksum.update(str(ident).encode());checksum.update(content)
                return checksum.hexdigest()
            for table in ('documents','request_documents'):
                assert documents_digest(source,table)==documents_digest(restored,table),table+' contents'
            for table in ('cash_plans','plan_notes'):
                query=sql.SQL('SELECT to_jsonb(t) FROM {} t ORDER BY id').format(sql.Identifier(table))
                assert source.execute(query).fetchall()==restored.execute(query).fetchall(),table
            for table,field in [('accounts','opening'),('ledger','amount'),*(pair for pair in (('stock_movements','quantity'),('purchase_orders','total')) if pair[0] in stock)]:
                query=sql.SQL('SELECT COALESCE(SUM({}),0) FROM {}').format(sql.Identifier(field),sql.Identifier(table))
                assert source.execute(query).fetchone()==restored.execute(query).fetchone(),table
        print('RESTORE VERIFIED: financial counts and totals match; disposable restore database removed.')
    finally:admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))
