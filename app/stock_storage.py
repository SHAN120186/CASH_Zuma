"""Add only the stock and purchase tables; never alter an existing schema.

The live database skips initialize(), so the new tables are created here in one
transaction. A failure leaves the rest of the site working: only the two new
sections answer 503 and try again on the next request.
"""
import logging
from fastapi import HTTPException, Request
from sqlalchemy import UniqueConstraint, inspect, text
from .db import engine, unit
from .security import session_user
from .stock_models import TABLES

LOCK = 7312861


def _expected(table):
    """Uniqueness and references declared by the model, in the inspector's form."""
    unique = {tuple(c.name for c in item.columns) for item in table.constraints if isinstance(item, UniqueConstraint)}
    foreign = {((key.parent.name,), key.column.table.name, (key.column.name,)) for key in table.foreign_keys}
    return unique, foreign


def _validate_existing(conn, table):
    info = inspect(conn)
    if not info.has_table(table.name):
        return
    columns = {c['name']: c for c in info.get_columns(table.name)}
    if not {c.name for c in table.columns} <= columns.keys():
        raise RuntimeError('Incompatible stock table columns')
    for expected in table.columns:
        actual = columns[expected.name]
        if expected.type._type_affinity is not actual['type']._type_affinity:
            raise RuntimeError('Incompatible stock column type')
        if not expected.nullable and not expected.primary_key and actual.get('nullable', True):
            raise RuntimeError('Incompatible stock column nullability')
    if tuple(info.get_pk_constraint(table.name).get('constrained_columns') or ()) != ('id',):
        raise RuntimeError('Incompatible stock primary key')
    unique, foreign = _expected(table)
    # Only table-level UNIQUE constraints count: an index may be partial or left invalid.
    if not unique <= {tuple(x['column_names']) for x in info.get_unique_constraints(table.name)}:
        raise RuntimeError('Incompatible stock uniqueness constraints')
    found = {(tuple(x['constrained_columns']), x['referred_table'], tuple(x['referred_columns']))
             for x in info.get_foreign_keys(table.name)
             if x.get('referred_schema') in (None, info.default_schema_name)}
    if not foreign <= found:
        raise RuntimeError('Incompatible stock foreign keys')


def prepare_stock_storage(bind=engine):
    """Create missing tables transactionally, leaving existing rows untouched."""
    with bind.begin() as conn:
        if conn.dialect.name == 'postgresql':
            # New references briefly lock users and companies: give up quickly instead of holding up payments.
            conn.execute(text("SET LOCAL lock_timeout = '3s'"))
            conn.execute(text(f'SELECT pg_advisory_xact_lock({LOCK})'))
        elif conn.dialect.name == 'sqlite':
            conn.exec_driver_sql('BEGIN IMMEDIATE')
        for table in TABLES:
            _validate_existing(conn, table)
        for table in TABLES:
            table.create(conn, checkfirst=True)
        for table in TABLES:
            _validate_existing(conn, table)


def ensure_stock_storage(app):
    if getattr(app.state, 'stock_storage_ready', False):
        return
    try:
        prepare_stock_storage()
    except Exception as exc:
        # Do not expose DB errors, data or connection details, and do not block the site.
        logging.warning('Stock storage unavailable: %s', type(exc).__name__)
        raise HTTPException(503, 'Склад и закупки временно недоступны. Попробуйте позже.') from exc
    app.state.stock_storage_ready = True


def stock_ready(request: Request):
    """Dependency of both sections. Tables are created only for a signed-in employee."""
    if getattr(request.app.state, 'stock_storage_ready', False):
        return
    with unit() as s:
        session_user(s, request)
    ensure_stock_storage(request.app)
