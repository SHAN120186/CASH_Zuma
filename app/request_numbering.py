"""Public request numbers. Internal IDs and all FK references stay unchanged."""
import re
from datetime import timezone

from sqlalchemy import inspect, select, text

from . import clock
from .db import Company, PaymentRequest, Setting


PREFIXES = {'UZGERMED': 'U', 'ZUMA': 'Z', 'FAZO': 'F', 'SAMO': 'S', 'UZYARN': 'UY'}
# C + immutable company id is reserved for future companies.
REGISTERED = re.compile(r'CF-[A-Z][A-Z0-9]*-[0-9]{4}-[0-9]{5,19}', re.I | re.ASCII)
LEGACY = re.compile(r'CF-0*([1-9][0-9]*)', re.I | re.ASCII)


def ensure_registration(bind):
    """Narrow additive upgrade, also when startup skips the general initializer."""
    with bind.begin() as conn:
        if 'registration_number' not in {col['name'] for col in inspect(conn).get_columns('payment_requests')}:
            guard = 'IF NOT EXISTS ' if conn.dialect.name == 'postgresql' else ''
            conn.execute(text('ALTER TABLE payment_requests ADD COLUMN ' + guard + 'registration_number VARCHAR(64)'))
        conn.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS ux_payment_request_registration '
                          'ON payment_requests (registration_number)'))


def registration(s, company_id):
    """Called only inside unit(True), holding the same write lock as next_request_id.

    The year is derived from the creation timestamp, even if midnight crosses
    during the transaction. A permanent deletion keeps just the sequence floor.
    """
    created_at = clock.utcnow()
    year = created_at.replace(tzinfo=timezone.utc).astimezone(clock.LOCAL_TZ).year
    code = s.get(Company, company_id).code
    prefix = PREFIXES.get(code, f'C{company_id}')
    key = f'request_counter:{company_id}:{year}'
    counter = s.get(Setting, key)
    if counter is None:
        counter = Setting(key=key, value='0')
        s.add(counter)
    value = int(counter.value) + 1
    counter.value = str(value)
    s.info.pop('request_number_index', None)
    return {'created_at': created_at, 'registration_number': f'CF-{prefix}-{year}-{value:05d}'}


def by_number(value):
    """SQL predicate, always used with the ordinary company and visibility filters."""
    value = value.strip().upper()
    if REGISTERED.fullmatch(value):
        return PaymentRequest.registration_number == value
    old = LEGACY.fullmatch(value)
    if old and len(old[1]) <= 19 and int(old[1]) < 2**63:
        return (PaymentRequest.registration_number.is_(None)) & (PaymentRequest.id == int(old[1]))
    return False


def number_index(s):
    """One company-scoped lookup per statement transaction, only if a CF is present."""
    scope = s.info.get('company_id')
    indexes = s.info.setdefault('request_number_index', {})
    if scope not in indexes:
        rows = s.execute(select(PaymentRequest.registration_number, PaymentRequest.id)
                         .where(PaymentRequest.registration_number.is_not(None)))
        by_label = dict(rows.all())
        indexes[scope] = by_label, frozenset(by_label.values())
    return indexes[scope]
