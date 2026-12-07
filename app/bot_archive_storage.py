"""Add only the two private archive tables; never alter an existing schema."""
import logging
from sqlalchemy import inspect, text
from .db import ReportArchive, ReportArchiveFile, engine

TABLES = (ReportArchive.__table__, ReportArchiveFile.__table__)
UNIQUE = {
    'report_archives': {('company_id', 'request_key'), ('company_id', 'version')},
    'report_archive_files': {('archive_id', 'format')},
}
FOREIGN = {
    'report_archives': {(('company_id',), 'companies', ('id',)), (('created_by',), 'users', ('id',))},
    'report_archive_files': {(('company_id',), 'companies', ('id',)), (('archive_id',), 'report_archives', ('id',))},
}


def _validate_existing(conn, table):
    info = inspect(conn)
    if not info.has_table(table.name):
        return
    columns = {c['name']: c for c in info.get_columns(table.name)}
    if not {c.name for c in table.columns} <= columns.keys():
        raise RuntimeError('Incompatible archive table columns')
    for expected in table.columns:
        actual = columns[expected.name]
        if expected.type._type_affinity is not actual['type']._type_affinity:
            raise RuntimeError('Incompatible archive column type')
        if not expected.nullable and not expected.primary_key and actual.get('nullable', True):
            raise RuntimeError('Incompatible archive column nullability')
    pk = tuple(info.get_pk_constraint(table.name).get('constrained_columns') or ())
    if pk != ('id',):
        raise RuntimeError('Incompatible archive primary key')
    unique = {tuple(x['column_names']) for x in info.get_unique_constraints(table.name)}
    unique |= {tuple(x['column_names']) for x in info.get_indexes(table.name)
               if x.get('unique') and (x.get('dialect_options') or {}).get('postgresql_where') is None
               and (x.get('dialect_options') or {}).get('sqlite_where') is None}
    if not UNIQUE[table.name] <= unique:
        raise RuntimeError('Incompatible archive uniqueness constraints')
    foreign = {(tuple(x['constrained_columns']), x['referred_table'], tuple(x['referred_columns']))
               for x in info.get_foreign_keys(table.name)
               if x.get('referred_schema') in (None, info.default_schema_name)}
    if not FOREIGN[table.name] <= foreign:
        raise RuntimeError('Incompatible archive foreign keys')


def prepare_archive_storage(bind=engine):
    """Create missing tables transactionally, leaving existing rows untouched."""
    with bind.begin() as conn:
        if conn.dialect.name == 'postgresql':
            conn.execute(text('SELECT pg_advisory_xact_lock(7312847)'))
        elif conn.dialect.name == 'sqlite':
            conn.exec_driver_sql('BEGIN IMMEDIATE')
        for table in TABLES:
            _validate_existing(conn, table)
        for table in TABLES:
            table.create(conn, checkfirst=True)
        for table in TABLES:
            _validate_existing(conn, table)


def ensure_archive_storage(app):
    if getattr(app.state, 'bot_archive_storage_ready', False):
        return
    try:
        prepare_archive_storage()
    except Exception as exc:
        # Do not expose DB errors, data, connection details or block the site.
        logging.warning('Bot archive storage unavailable: %s', type(exc).__name__)
        from fastapi import HTTPException
        raise HTTPException(503, 'Архив временно недоступен. Попробуйте позже.') from exc
    app.state.bot_archive_storage_ready = True
