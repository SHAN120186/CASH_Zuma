"""Legacy and company/year request numbers in a bank debit.

A payment purpose that names exactly one approved request, with that request's
payee INN and amount, identifies the request even when the bank date differs
from the planned date. The bank date must not be earlier than the approval
date. This module only reads: callers keep every one-to-one, fingerprint,
duplicate and permission guard of the statement workflow.
"""
import re

from .services import local_date
from .request_numbering import LEGACY, number_index


REQUEST_ID = re.compile(r'(?<![A-Za-z0-9])CF-(?:[A-Z][A-Z0-9]*-[0-9]{4}-[0-9]+|[0-9]+)(?![A-Za-z0-9])', re.I | re.ASCII)
PREDATES_APPROVAL = 'Банк списал раньше утверждения заявки. Сопоставьте строку вручную.'
# Longer digit runs cannot be a request id; they still count as a number.
_MAX_DIGITS = 19


def request_labels(purpose):
    """Bank text may use historic shorthand CF-42. Registered labels are exact."""
    labels = set()
    for tag in REQUEST_ID.findall(purpose or ''):
        old = LEGACY.fullmatch(tag)
        if old:
            labels.add(f'CF-{int(old[1]):05d}' if len(old[1]) <= _MAX_DIGITS and int(old[1]) < 2**63 else 'CF-?')
        else:
            labels.add(tag.upper() if len(tag) <= 64 else 'CF-?')
    return labels


def request_numbers(purpose, s):
    """Resolve exact labels. An unknown or foreign marker blocks implicit matches.

    Zero never refers to a request. A registered request has no CF-id alias.
    """
    labels = request_labels(purpose)
    if not labels:
        return set()
    by_label, registered_ids = number_index(s)
    result = set()
    for label in labels:
        old = LEGACY.fullmatch(label)
        if old:
            rid = int(old[1])
            result.add(0 if rid in registered_ids else rid)
        else:
            result.add(by_label.get(label, 0))
    return result


def names_request(line, req):
    """The debit names only this approved request and has its payee INN and amount."""
    # 2.44.0: a payment through the treasury names its payee in the purpose (imported here: no import cycle).
    from .bank_statement_line_group import pays_inn
    return bool(req.status == 'approved' and req.approved_at is not None and line.direction == 'out'
                and line.correspondent_inn and pays_inn(line, req.counterparty_inn)
                and req.amount == line.amount and request_labels(line.purpose) == {req.number})


def number_matches(line, req):
    """The CF key: the request is named and the bank did not debit before approval."""
    return names_request(line, req) and line.date >= local_date(req.approved_at)


def named_before_approval(line, req):
    """Never a candidate, but it makes any other line for this request ambiguous."""
    return names_request(line, req) and line.date < local_date(req.approved_at)
