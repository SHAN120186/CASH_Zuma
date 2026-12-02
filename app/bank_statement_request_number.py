"""The request number key (CF-xxxxx) of a bank debit, 2.40.0.

A payment purpose that names exactly one approved request, with that request's
payee INN and amount, identifies the request even when the bank date differs
from the planned date. The bank date must not be earlier than the approval
date. This module only reads: callers keep every one-to-one, fingerprint,
duplicate and permission guard of the statement workflow.
"""
import re

from .services import local_date


REQUEST_ID = re.compile(r'(?<![A-Za-z0-9])CF-0*([1-9][0-9]*)(?![A-Za-z0-9])', re.I)
PREDATES_APPROVAL = 'Банк списал раньше утверждения заявки. Сопоставьте строку вручную.'
# Longer digit runs cannot be a request id; they still count as a number.
_MAX_DIGITS = 19


def request_numbers(purpose):
    """All request numbers in a payment purpose, as integers."""
    return {int(value) if len(value) <= _MAX_DIGITS else 0 for value in REQUEST_ID.findall(purpose or '')}


def names_request(line, req):
    """The debit names only this approved request and has its payee INN and amount."""
    # 2.44.0: a payment through the treasury names its payee in the purpose (imported here: no import cycle).
    from .bank_statement_line_group import pays_inn
    return bool(req.status == 'approved' and req.approved_at is not None and line.direction == 'out'
                and line.correspondent_inn and pays_inn(line, req.counterparty_inn)
                and req.amount == line.amount and request_numbers(line.purpose) == {req.id})


def number_matches(line, req):
    """The CF key: the request is named and the bank did not debit before approval."""
    return names_request(line, req) and line.date >= local_date(req.approved_at)


def named_before_approval(line, req):
    """Never a candidate, but it makes any other line for this request ambiguous."""
    return names_request(line, req) and line.date < local_date(req.approved_at)
