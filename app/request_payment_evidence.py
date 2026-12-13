"""Identify an already booked debit when the request omits the payee INN.

The exchange collects for a seller, and the Treasury collects customs fees.
These checks can only support a link to an existing entry, never a new debit.
"""
import hashlib
import io
import re
from contextlib import closing
from decimal import Decimal

from pypdf import PdfReader
from sqlalchemy import func, select

from .bank_statement_line_group import PLACEHOLDER_INN, TREASURY_INN, treasury_payee
from .cashflow_osv_parser import Book, MAX_FILE
from .db import Category, RequestDocument
from .requests_api import MAX_DOCUMENT
from .services import money

CONTRACT_NUMBER = re.compile(r'\b(?:дог(?:овор[ау]?)?|контракт[ау]?)\.?\s*№\s*(\d{4,24})(?![\w/-])', re.I)
CUSTOMS = re.compile(r'\b(?:тамож|божхон|bojxon|tamoj)', re.I)
XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def _seller_matches(section, name):
    # A hyphen in the PDF can split one word of the supplier's trading name.
    words = re.findall(r'[^\W_]+', name.casefold())[:3]
    if not words or len(''.join(words)) < 8:
        return False
    seller = section.partition('реквизиты продавца')[2]
    pattern = r'[\W_]*'.join(re.escape(ch) for ch in ''.join(words))
    return bool(re.search(r'\b' + pattern + r'\b', seller))


def _exchange_contract(raw, req, line, batch):
    """Verify the parties and the payment section separately, including the exchange's bank details."""
    numbers = CONTRACT_NUMBER.findall(line.purpose)
    if len(numbers) != 1 or not re.fullmatch(r'\d{5}', line.correspondent_mfo):
        return False
    page = PdfReader(io.BytesIO(raw)).pages[0]
    text = ' '.join((page.extract_text() or '').casefold().split())
    seller, _, rest = text.partition('реквизиты покупателя')
    buyer, _, rest = rest.partition('реквизиты для оплаты по сделке')
    payee, _, goods = rest.partition('предмет договора')
    if not buyer or not payee or not goods:
        return False
    number = re.search(r'договор купли\s*-\s*продажи №\s*_?(\d+)(?=\s|_|$)', seller)
    if not number or number[1] != numbers[0] or not _seller_matches(seller, req.counterparty):
        return False
    # An INN elsewhere (e.g. the buyer's) must never prove the beneficiary.
    for section, field in ((buyer, batch.owner_inn), (buyer, batch.account_number),
                           (payee, line.correspondent_inn), (payee, line.correspondent_account),
                           (payee, line.correspondent_mfo)):
        if not field or not re.search(r'(?<!\d)' + re.escape(field) + r'(?!\d)', section):
            return False
    amount = re.search(r'сумма договора.{0,180}?\s(\d+(?: \d{3})*[.,]\d{2}) сум\b', goods)
    return bool(amount and amount[1].replace(' ', '').replace(',', '.') == money(req.amount))


def _customs_calculation(raw, req):
    """Check the single-sheet customs register. Recompute its total from the cargo rows."""
    with closing(Book(raw)) as book:
        if len(book.sheets) != 1:
            return False
        cells = book.sheet(next(iter(book.sheets)))
    headers = {}
    for position, cell in cells.items():
        label = str(cell['value']).strip().casefold()
        if label in ('жами толов суммаси', 'товар', 'божхона номи'):
            if label in headers or cell['has_formula'] or cell['error']:
                return False
            headers[label] = position
    if len(headers) != 3:
        return False
    header, total_col = headers['жами толов суммаси']
    goods_row, goods_col = headers['товар']
    office_row, office_col = headers['божхона номи']
    if not header == goods_row == office_row:
        return False
    rows = sorted(row for (row, col), cell in cells.items()
                  if col == total_col and row > header and cell['value'] is not None)
    if len(rows) < 2 or rows != list(range(header + 1, rows[-1] + 1)):
        return False
    declared = re.findall(r'\b(\d+)\s*ta\s+yuk\b', req.purpose.casefold())
    if declared and declared != [str(len(rows) - 1)]:
        return False
    if any(row >= rows[-1] and col in (goods_col, office_col) and cell['value']
           for (row, col), cell in cells.items()):
        return False

    description = ' ' + ' '.join(re.findall(r'\w+', (req.counterparty + ' ' + req.purpose).casefold())) + ' '
    total = Decimal(0)
    for row in rows[:-1]:
        for col in (goods_col, office_col):
            cell = cells.get((row, col))
            if not cell:
                return False
            label = ' '.join(re.findall(r'\w+', str(cell['value'] or '').casefold()))
            if cell['has_formula'] or cell['error'] or len(label) < 3 or f' {label} ' not in description:
                return False
        charge = cells[row, total_col]
        amount = charge['value']
        if (charge['has_formula'] or charge['error'] or not isinstance(amount, Decimal)
                or not amount.is_finite() or not 0 < amount <= req.amount or amount.as_tuple().exponent < -2):
            return False
        total += amount
    summary = cells[rows[-1], total_col]
    first = cells[rows[0], total_col]['ref']
    last = cells[rows[-2], total_col]['ref']
    if summary['has_formula'] and summary['formula'] != f'SUM({first}:{last})':
        return False
    return not summary['error'] and summary['value'] == total and total * 100 == req.amount


def document_evidence(s, req, line, batch):
    """Return a verifiable audit reference, or no match for missing, ambiguous or unreadable documents."""
    if (batch.currency != 'UZS' or not re.fullmatch(r'\d{9}', line.correspondent_inn or '')
            or line.correspondent_inn == PLACEHOLDER_INN or not re.fullmatch(r'\d{20}', line.correspondent_account or '')):
        return None
    treasury = treasury_payee(line)
    if treasury:
        category = s.get(Category, req.category_id)
        if (line.correspondent_inn != TREASURY_INN or not line.correspondent_account.startswith('23402')
                or treasury in (PLACEHOLDER_INN, batch.owner_inn) or not line.purpose.startswith('09570~')
                or req.due_date != line.date or not CUSTOMS.search(line.purpose)
                or not CUSTOMS.search(req.purpose or '') or not category or not CUSTOMS.search(category.name)):
            return None
        kind, mime, size_limit = 'internal', XLSX, MAX_FILE
    elif CONTRACT_NUMBER.search(line.purpose or ''):
        kind, mime, size_limit = 'contract', 'application/pdf', MAX_DOCUMENT
    else:
        return None
    docs = s.execute(select(RequestDocument, func.length(RequestDocument.content)).where(
        RequestDocument.request_id == req.id, RequestDocument.active.is_(True),
        RequestDocument.kind == kind).limit(2)).all()
    if len(docs) != 1:
        return None
    doc, size = docs[0]
    if doc.mime != mime or not 0 < size <= size_limit or hashlib.sha256(doc.content).hexdigest() != doc.sha256:
        return None
    try:
        matches = (_customs_calculation(doc.content, req) if treasury
                   else _exchange_contract(doc.content, req, line, batch))
    except Exception:
        # A broken attachment cannot block the underlying approval.
        return None
    if matches:
        return {'proof': 'customs_calculation' if treasury else 'exchange_contract',
                'document_id': doc.id, 'document_sha256': doc.sha256}
    return None
