"""Conservative posting of confirmed bank debits without an identified article.

This module never makes a bank payment.  The calling statement workflow must
obtain an explicit preview confirmation, hold ``unit(True)``, and reconcile the
whole bank statement including its closing balance before committing entries.
"""
from collections import Counter
import json
import re
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import or_, select

from .bank_statement_incoming import opening_matches, approved_decision_matches
from .bank_statement_models import BankStatementBatch, BankStatementLine
from .category_catalog import catalog
from .clock import today
from .db import Account, Ledger, PaymentRequest
from .bank_statement_permissions import can_post_statement
from .bank_statement_category_rules import load_rules, resolve_rule
from .security import perms_of
from .services import budget_state, deleted_ledger_ids, local_date, log, money, post_ledger
from .bank_statement_unallocated import ensure_category
from .bank_statement_line_group import pays_inn
from . import bank_statement_features as feature_flags
from .bank_statement_suspense import DOCUMENT, FEE, NO_INN, NO_RULE_HINTS, OWN_OUT, REQUEST, TWIN_OUT, released_ids


REQUEST_NUMBER = re.compile(r'(?<![A-Za-z0-9])CF-0*[1-9][0-9]*(?![A-Za-z0-9])', re.I)
# Broad signals are intentionally held for an accountant rather than silently
# turning a bank charge, loan interest or corporate-card transfer into an
# ordinary external expense.  The statement's full text is preserved.
POSSIBLE_FEE = re.compile(
    r'комис|\bswift\b|процент|начисленн\w*\s*%+|банковск\w*\s+(?:услуг|обслуж)|'
    r'хизмат\w*\s*(?:банк|банка)|банк\w*\s*(?:хизмат|услуг)|'
    r'расч[её]тно[-\s]кассов\w*|обслуживан\w*\s+(?:сч[её]т|банк)|'
    r'удержан\w*\s+(?:банком|за\s+услуг)|\bbank\s+(?:fee|charge|service)', re.I)
POSSIBLE_TRANSFER = re.compile(
    r'внутренн\w*\s+перевод|между\s+своими|собственн\w*\s+сч[её]т|'
    r'перевод\w*\s+(?:на|между)\s+(?:сво[йею]|собственн)|'
    r'корпоративн\w*.{0,20}карт|корп\.?\s*(?:пл\.?\s*)?карт|'
    r'(?:карт|card).{0,24}(?:корпоративн|корп\.)|'
    r'\bown\s+(?:account|transfer)\b|ўз\s+(?:ҳисоб|хисоб)', re.I)


def _name(value):
    return ' '.join((value or '').casefold().split())


def _key(line):
    return (line.account_id, line.date, line.amount, line.correspondent_inn)


def _active_unclassified_expense(s):
    return {item.id: item for item, retired in catalog(s, include_retired=True)
            if not retired and item.type == 'outcome' and item.activity == 'unclassified'}


DEBIT_STATUSES = ('review', 'reviewed', 'outgoing_candidate')


def classify_unallocated_out(s, batch, lines, account, user, outgoing_category_id=None,
                              unallocated=False, *, rule_context=None, installments=False):
    """Return non-mutating decisions for potentially independent bank debits.

    With ``unallocated=True``, candidates can be previewed without creating the
    system category; the confirmation must pass its real, company-scoped ID.
    """
    allowed = can_post_statement(user)
    categories = _active_unclassified_expense(s)
    if outgoing_category_id is not None and outgoing_category_id not in categories:
        raise HTTPException(422, 'Выберите действующую статью нераспределённых расходов этой компании.')
    if (account.id != batch.account_id or account.company_id != batch.company_id or account.archived
            or account.kind != 'bank' or account.currency != batch.currency):
        raise HTTPException(409, 'Счёт или валюта изменились. Проверьте выписку.')
    opening_ok = opening_matches(s, batch, account)
    rule_context = rule_context if rule_context is not None else load_rules(s, account.company_id)
    rows = [line for line in lines if line.direction == 'out' and line.status in DEBIT_STATUSES]
    current_ids = {line.id for line in lines}
    candidate_ids = {line.id for line in rows}
    previous = list(s.scalars(select(BankStatementLine).join(BankStatementBatch,
        BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status == 'committed', BankStatementLine.account_id == account.id,
            BankStatementLine.batch_id != batch.id, BankStatementLine.direction == 'out')))
    # The other lines of THIS statement are read below (`rest`), the same way for the first confirmation and for a
    # recheck of a confirmed statement: its still open lines are never «prior» ones.
    prior_rows = ([line for line in previous if line.id not in current_ids]
                  + [line for line in lines if line.direction == 'out' and line.id not in candidate_ids])
    bank_rows = rows + prior_rows
    documents = Counter((line.account_id, line.date, line.document_number)
                        for line in bank_rows if line.document_number)
    # The same document of the same day in ANOTHER statement may be this movement after a bank correction.
    foreign_documents = {(line.account_id, line.date, line.document_number)
                         for line in bank_rows if line.document_number and line.batch_id != batch.id}
    requests = list(s.scalars(select(PaymentRequest).where(PaymentRequest.account_id == account.id)))
    # 2.40.0: заявка могла остаться на старом банке компании, а платёж прошёл через этот счёт.
    other_bank_requests = list(s.scalars(select(PaymentRequest).join(Account, Account.id == PaymentRequest.account_id).where(
        Account.company_id == account.company_id, Account.kind == 'bank', Account.currency == account.currency,
        PaymentRequest.account_id != account.id,
        PaymentRequest.status.in_(('draft', 'pending', 'approved', 'returned', 'paid')),
        PaymentRequest.counterparty_inn != '').order_by(PaymentRequest.id)))
    # Оплаченная на другом банке заявка не мешает, только если её оплата подтверждена строкой выписки своего банка:
    # иначе её могли ошибочно оплатить «Фактом оплаты» не с того банка, а настоящее списание — вот эта строка.
    paid_ids = [req.id for req in other_bank_requests if req.status == 'paid']
    proven_paid = set(s.scalars(select(BankStatementLine.request_id).join(
        BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status == 'committed', BankStatementLine.request_id.in_(paid_ids),
            BankStatementLine.status.in_(('auto_paid', 'paid_match', 'manual_paid', 'manual_match', 'historical_request_paid'))))) if paid_ids else set()
    other_bank_requests = [req for req in other_bank_requests if req.status != 'paid' or req.id not in proven_paid]
    from .request_payment_account import hidden_card_ids
    hidden_banks = hidden_card_ids(s, list(s.scalars(select(Account).where(
        Account.id.in_({req.account_id for req in other_bank_requests}))))) if other_bank_requests else set()

    def other_bank_reason(req):
        from .requests_api import can_view_request
        readable = (getattr(user, '_sections', None) or {}).get('requests') != 'hidden' and can_view_request(s, user, req)
        label = f'CF-{req.id:05d} ' if readable else ''
        if req.status == 'approved' and req.account_id in hidden_banks:
            return f'Похожая заявка {label}на старом банке: смените банк оплаты заявки или сопоставьте строку.'
        return f'Похожая заявка {label}на другом банковском счёте той же компании: проверьте, каким банком она оплачена.'
    ledger = list(s.scalars(select(Ledger).where(or_(Ledger.account_id == account.id,
                                                     Ledger.to_account_id == account.id))))
    ledger_by_id = {entry.id: entry for entry in ledger}
    reversed_ids = {entry.reversal_of for entry in ledger if entry.reversal_of is not None}
    deleted_ids = deleted_ledger_ids(s)
    known_accounts = {item.account_number for item in s.scalars(select(BankStatementBatch).where(
        BankStatementBatch.status == 'committed', BankStatementBatch.company_id == batch.company_id))}
    known_accounts.add(batch.account_number)
    # 2.41.3: G1 also covers every operation recorded by hand on another bank card (not only a request there): the
    # payment, transfer or other debit of the same amount (and payee INN) within ±10 days, not linked to any statement.
    # The pairing with manual rows (one to one) sees every open debit of the statement, also when only some are given.
    from .bank_statement_other_card import batch_lines, manual_elsewhere
    candidate_rows = rows + batch_lines(s, batch, 'out', DEBIT_STATUSES, candidate_ids) if rows else rows
    elsewhere = manual_elsewhere(s, account, candidate_rows, user, owner_inn=batch.owner_inn, numbers=known_accounts)
    decisions = {}
    posted_statuses = {'auto_outgoing_posted','other_matched','auto_paid','paid_match','manual_paid',
                       'manual_match','auto_fee_posted','fee_matched','auto_interest_posted','interest_matched','historical_request_paid'}

    def already_paid_by_another_bank_document(req, line):
        """Ignore a historical request only with a proved, active bank link."""
        if req.status != 'paid':
            return False
        for other in prior_rows:
            entry=ledger_by_id.get(other.ledger_id)
            if (other.document_number != line.document_number and other.include_in_daily and not other.uncertain
                    and other.status in ('auto_paid','paid_match','manual_paid','manual_match','historical_request_paid')
                    and entry and entry.request_id == req.id and entry.id not in reversed_ids
                    and entry.id not in deleted_ids and entry.reversal_of is None
                    and entry.account_id == account.id and entry.kind == 'out'
                    and entry.amount == req.amount == other.amount and entry.date == other.date):
                return True
        return False

    released = released_ids(ledger)
    # 2.44.0: the classifier sees every debit of the statement, also when a confirmation passes only the lines it
    # posts: the same document counters and the same proofs as the check the person signed.
    seen = {line.id for line in bank_rows}
    rest = [line for line in s.scalars(select(BankStatementLine).where(
        BankStatementLine.batch_id == batch.id, BankStatementLine.direction == 'out')) if line.id not in seen] if rows else []
    # Document numbers are counted over the whole statement. A line of the statement that is still open is NOT a
    # «prior» line (in the full check it is one of `rows`): only the lines already decided or posted are.
    open_rest = [line for line in rest if line.status in DEBIT_STATUSES and line.ledger_id is None]
    prior_rows = prior_rows + [line for line in rest if line not in open_rest]
    documents.update((line.account_id, line.date, line.document_number) for line in rest if line.document_number)
    # A paid request is proved by the bank also when a confirmed line group accounts for its payment (2.42.0).
    from .bank_statement_line_group import grouped_operations
    grouped_requests = grouped_operations(s)[1]
    # Requests the purposes name by number, whatever their account, payee and amount.
    # request_numbers() trims a long digit series to 0: such a «number» names no request and never reaches the query
    # (PostgreSQL refuses an integer above 2**31-1).
    from .bank_statement_request_number import request_numbers
    named_ids = {key for line in rows for key in request_numbers(line.purpose) if 0 < key < 2**31}
    named_requests = {req.id: req for req in s.scalars(select(PaymentRequest).join(
        Account, Account.id == PaymentRequest.account_id).where(
            Account.company_id == account.company_id, PaymentRequest.id.in_(sorted(named_ids))))} if named_ids else {}
    # Requests the link «Заявки, уже оплаченные банком» refuses (currency plan, conversion, split, cash funding…).
    from .bank_statement_request_links import _blocked_requests
    unlinkable = _blocked_requests(s, sorted({req.id for req in requests} | set(named_requests)))
    parts = {}
    if installments:
        from .bank_statement_installments import plan_parts
        parts = plan_parts(s, batch, account, user, lines, previous, named_requests)
    named_paid = [key for key, req in named_requests.items() if req.status == 'paid']
    named_proven = set(s.scalars(select(BankStatementLine.request_id).join(
        BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status == 'committed', BankStatementLine.request_id.in_(named_paid),
            BankStatementLine.status.in_(('auto_paid', 'paid_match', 'manual_paid', 'manual_match', 'historical_request_paid'))))) \
        if named_paid else set()
    named_proven |= grouped_requests
    # Operations of this card no statement line accounts for: for a line the program cannot name, one of them with
    # the same amount on a neighbouring day may be this very movement recorded by hand (a transfer, a conversion,
    # a cash withdrawal, a payment). The same doubt the other-card guard has within ±10 days.
    from .bank_statement_other_card import WINDOW, linked_ledger_sides
    amounts = {line.amount for line in rows}
    loose = [entry for entry in ledger if entry.account_id == account.id and entry.kind in ('out', 'transfer')
             and entry.amount in amounts and entry.reversal_of is None and entry.id not in reversed_ids
             and entry.id not in deleted_ids and entry.id not in released]
    explained = {key for key, side in linked_ledger_sides(s, [entry.id for entry in loose]) if side == 'out'} if loose else set()
    explained |= {line.ledger_id for line in list(lines) + rest if line.ledger_id is not None}
    loose = [entry for entry in loose if entry.id not in explained]
    # One operation recorded by hand holds one line: the nearest by date among the open debits of the statement.
    from .bank_statement_other_card import decided
    twin_held = set()
    open_debits = rows + open_rest
    for entry in sorted(loose, key=lambda item: (item.date, item.id)):
        near = [line for line in open_debits if line.id not in twin_held and line.amount == entry.amount
                and line.date != entry.date and abs((entry.date - line.date).days) <= WINDOW]
        if near:
            twin_held.add(min(near, key=lambda line: (abs((entry.date - line.date).days), line.line, line.id)).id)
    # «Наличные через банк» recorded on a neighbouring day: the bank may show the withdrawal and its fee as ONE debit.
    from .db import CashFunding
    funded = [item for item in s.scalars(select(CashFunding).where(CashFunding.bank_account_id == account.id,
              CashFunding.withdraw_date.is_not(None)))] if rows else []
    # Only a withdrawal whose bank leg no statement line accounts for yet can be this debit.
    legs = {item.id: next((entry for entry in ledger if entry.account_id == account.id and entry.kind == 'transfer'
                           and entry.date == item.withdraw_date and entry.amount == item.net_amount
                           and entry.reversal_of is None and entry.id not in reversed_ids and entry.id not in deleted_ids), None)
            for item in funded}
    leg_links = {key for key, side in linked_ledger_sides(s, [leg.id for leg in legs.values() if leg is not None])
                 if side == 'out'} if any(leg is not None for leg in legs.values()) else set()
    funded = [item for item in funded if legs[item.id] is not None and legs[item.id].id not in leg_links]

    def linkable(req, line):
        """The request can be closed with this debit later by «Заявки, уже оплаченные банком»: approved at a known date
        with early linking enabled if later; on this account, the same payee and amount, nothing the link refuses."""
        return (req.status == 'approved' and req.approved_at is not None and (local_date(req.approved_at) <= line.date or (feature_flags.early_link_enabled(batch.company_id) and line.date < local_date(req.approved_at)))
                and req.account_id == account.id and req.amount == line.amount and bool(req.counterparty_inn)
                and pays_inn(line, req.counterparty_inn) and req.id not in unlinkable)

    for line in rows:
        result = {'status':'review','reason':'','category_id':None,'ledger_id':None}
        decisions[line.id] = result
        # 2.44.0: a doubt about WHAT the debit is no longer keeps it on review: the money left the bank, so the debit is
        # posted «На разбор» (the article «Не распределено») with this hint. A doubt of double counting still does,
        # and so does a debit that looks like a request the existing tools could not close without a second expense.
        hint = ''
        if (not batch.source_ready or line.batch_id != batch.id or line.company_id != batch.company_id
                or line.account_id != account.id):
            result['reason'] = 'Данные выписки или счёта требуют проверки.'; continue
        if line.uncertain:
            result['reason'] = 'Возможный повтор выписки требует проверки.'; continue
        # A person's own answer («внутренний перевод», «поступление»…) waits for the link it asks for.
        if line.classification not in ('','unresolved','other'):
            result['reason'] = 'Выбранное назначение операции требует проверки.'; continue
        if line.id in elsewhere:
            result.update(reason=elsewhere[line.id]['reason'], other_card=True,
                          other_card_reason=elsewhere[line.id]['stored']); continue
        if not allowed:
            result['reason'] = 'Для проведения списания нужно право записи операций.'; continue
        if not opening_ok:
            result['reason'] = 'Начальный остаток выписки не совпадает с остатком счёта сайта.'; continue
        if line.date < account.opening_date or line.date > today() or line.amount <= 0:
            result['reason'] = 'Дата или сумма списания требует проверки.'; continue
        if not batch.owner_inn or not line.correspondent_inn:
            hint = NO_INN
        elif (line.correspondent_inn == batch.owner_inn or
                line.correspondent_account in known_accounts or POSSIBLE_TRANSFER.search(line.purpose or '')):
            hint = OWN_OUT
        elif POSSIBLE_FEE.search((line.purpose or '')+' '+(line.correspondent_name or '')):
            hint = FEE
        if (line.account_id,line.date,line.document_number) in foreign_documents:
            result['reason'] = 'Номер документа повторяется или не заполнен.'; continue
        if not hint and (not line.document_number or not line.correspondent_name
                         or documents[(line.account_id,line.date,line.document_number)] != 1):
            # Every line of one validated statement is a separate bank movement, whatever its document number.
            hint = DOCUMENT
        # Requests the purpose names by number. A named request that is paid without a bank line proving it may be
        # this very debit; one the link could not accept afterwards waits for a person, as before 2.44.0.
        numbers = request_numbers(line.purpose)
        named = [named_requests.get(key) for key in sorted(numbers)]
        part = parts.get(line.id) if not hint else None
        if not part and (line.request_id or any(req is None or (req.status == 'paid' and req.id not in named_proven)
                                  or (req.status != 'paid' and not linkable(req, line)) for req in named)):
            result['reason'] = 'Возможно списание по заявке: требуется проверка.'; continue
        if any(req.status != 'paid' for req in named):
            hint = REQUEST
        # A request can be overdue by months. Do not defeat the approval flow by
        # treating a same-account/INN/amount request as an unrelated debit just
        # because its planned date is outside an arbitrary time window.
        similar = [req for req in requests if req.amount == line.amount
                   and not (part and req.id == part['request_id'])
                   and (not req.counterparty_inn or not line.correspondent_inn or pays_inn(line, req.counterparty_inn))
                   and req.id not in grouped_requests and not already_paid_by_another_bank_document(req,line)]
        # A similar request keeps the line on review, as before 2.44.0, whenever the debit could not be linked to it
        # afterwards without a second expense: it is paid without a bank line proving the payment (this debit may be
        # that payment), not approved yet or approved after the bank date (the link refuses an earlier debit), has
        # no INN, or is one the link refuses (currency plan, conversion, split, cash funding).
        if (part and similar) or any(not linkable(req, line) for req in similar):
            result['reason'] = 'Похожая заявка требует проверки перед списанием.'; continue
        if similar:
            hint = REQUEST
        # A request of another bank of the company with the same payee and amount: a person decides which bank paid.
        other = next((req for req in other_bank_requests if req.amount == line.amount
                      and pays_inn(line, req.counterparty_inn) and req.status == 'paid'), None) \
            or next((req for req in other_bank_requests if req.amount == line.amount
                     and pays_inn(line, req.counterparty_inn)), None)
        if other is not None:
            result['reason'] = other_bank_reason(other); continue
        if hint and not decided(line):
            if line.id in twin_held:
                result['reason'] = TWIN_OUT; continue
            if any(abs((item.withdraw_date - line.date).days) <= WINDOW and item.withdraw_date != line.date
                   and line.amount in (item.gross_amount, item.net_amount, item.fee_amount) for item in funded):
                result['reason'] = TWIN_OUT; continue
        similar = [other for other in prior_rows if _key(other) == _key(line)]
        def proven_prior(other):
            entry=ledger_by_id.get(other.ledger_id)
            return bool(other.status in posted_statuses and entry and entry.id not in reversed_ids
                and entry.id not in deleted_ids and entry.reversal_of is None and entry.account_id == account.id
                and entry.kind in ('out','transfer') and entry.date == other.date and entry.amount == other.amount)
        if any(not proven_prior(other) for other in similar):
            result['reason'] = 'Похожее списание из прошлой выписки требует проверки.'; continue
        if any(entry.account_id == account.id and entry.reference == line.document_number
               and (entry.date != line.date or entry.amount != line.amount) for entry in ledger):
            result['reason'] = 'Номер документа уже есть в журнале с другими реквизитами.'; continue
        # Existing same-day amounts may already be manually recorded.  Ignore
        # only entries proven linked to a distinct bank document.
        linked_other = {other.ledger_id for other in prior_rows if proven_prior(other)
            and other.date == line.date
            and other.amount == line.amount and other.document_number != line.document_number}
        existing = [entry for entry in ledger if entry.id not in linked_other and entry.id not in released
                    and entry.account_id == account.id and entry.date == line.date
                    and entry.amount == line.amount and entry.kind in ('out','transfer')]
        if existing:
            result['reason'] = 'Похожая операция уже есть в журнале или была отменена.'; continue
        # An operation another bank line with another document is proved to be (or a cancelled automatic row)
        # is not this movement recorded on a mistaken day.
        proven_other = {other.ledger_id for other in prior_rows if proven_prior(other)
                        and other.document_number != line.document_number}
        if any(entry.account_id == account.id and entry.kind in ('out','transfer')
               and entry.id not in released and entry.id not in proven_other
               and entry.amount == line.amount and entry.date != line.date
               and (entry.reference == line.document_number or
                    (abs((entry.date-line.date).days) <= 7
                     and _name(entry.counterparty) == _name(line.correspondent_name))) for entry in ledger):
            result['reason'] = 'Похожая операция на другую дату требует проверки.'; continue
        if any(entry.account_id == account.id and entry.reference == 'BANK-' + line.fingerprint for entry in ledger):
            result['reason'] = 'Номер банковской операции уже занят и требует проверки.'; continue
        if part:
            result.update(status='auto_pay_candidate', **part)
            continue
        if hint:
            result['suspense_hint'] = hint
        # A line posted «На разбор» keeps «Не распределено»: a rule never decides for the person (and only that
        # article can be linked to a request later).
        rule = (resolve_rule(rule_context, line, account) if hint not in NO_RULE_HINTS
                else {'category_rule_status': 'none'})
        result.update({key: value for key, value in rule.items() if hint not in NO_RULE_HINTS})
        if rule['category_rule_status'] == 'matched':
            key = (rule['category_id'], str(line.date)[:7], account.currency)
            budgets = rule_context.setdefault('budget_snapshot', {})
            if key not in budgets:
                budgets[key] = budget_state(s, *key)
            budget = budgets[key]
            result.update(status='outgoing_candidate', category_rule_budget_over=bool(
                budget['limit'] is not None and budget['used'] + line.amount > budget['limit']))
            continue
        if outgoing_category_id is None and unallocated:
            result.update(status='outgoing_candidate',category_source='unclassified_out');continue
        if outgoing_category_id not in categories:
            result['reason'] = 'Для списания не выбрана действующая статья.'; continue
        result.update(status='outgoing_candidate',category_id=outgoing_category_id)
    return decisions


def process_unallocated_out(s, batch, lines, account, user, outgoing_category_id=None, approved=None):
    """Recheck and post under the caller's write guard and outer savepoint."""
    decisions=classify_unallocated_out(s,batch,lines,account,user,outgoing_category_id)
    if not can_post_statement(user) or ('write' not in perms_of(user) and approved is None):
        return {'review':len(decisions)}
    counts=Counter()
    for line in sorted((item for item in lines if item.id in decisions),key=lambda item:(item.date,item.line,item.id)):
        result=decisions[line.id]
        if approved is not None and not approved_decision_matches(result,approved.get(line.id),
                ('outgoing_candidate',),'unclassified_out',outgoing_category_id):
            line.status='review';line.reason='Предпросмотр изменился: проверьте операцию заново.'
            counts['review']+=1
            continue
        if result['status'] == 'outgoing_candidate':
            try:
                with s.begin_nested():
                    actual_category = result['category_id']
                    budget = None
                    if result.get('category_source') == 'bank_rule':
                        # A generated bank note is not a human soft-budget
                        # approval. Recheck after each earlier row was posted.
                        budget = budget_state(s, actual_category, str(line.date)[:7], account.currency, line.amount)
                        if budget['over']:
                            actual_category = ensure_category(s, 'out')
                    data=SimpleNamespace(account_id=account.id,to_account_id=None,
                        category_id=actual_category,kind='out',amount=money(line.amount),date=line.date,
                        counterparty=line.correspondent_name[:160],reference='BANK-'+line.fingerprint,
                        note='Банковская выписка, документ '+line.document_number+'; контрагент: '+line.correspondent_name,
                        request_id=None,request_version=None,receipt_id=None)
                    entry=post_ledger(s,user,data,bank_statement_import=True)
                    line.ledger_id=entry.id;line.status='auto_outgoing_posted';line.classification='other'
                    # Shown to the person who sorts «На разбор»; a line posted to an article by a rule needs no hint.
                    line.reason=(result.get('suspense_hint') or '') if entry.category_id in _active_unclassified_expense(s) else ''
                    if result.get('category_source') == 'bank_rule':
                        log(s, user, 'Применено правило статьи банковской выписки', 'bank_statement_line', line.id,
                            json.dumps({'rule_ids': result['category_rule_ids'],
                                'rule_revision': result['category_rule_revision'], 'intended_category_id': result['category_id'],
                                'intended_category_name': result.get('category_name', ''),
                                'category_id': entry.category_id, 'ledger_id': entry.id, 'direction': 'out',
                                'fallback': 'budget_overrun' if budget['over'] else None,
                                'fallback_reason': ('Превышен бюджет статьи правила: факт учтён в «Не распределено».'
                                    if budget['over'] else ''), 'budget_mode': budget['mode'],
                                'budget_limit': budget['limit'], 'budget_used': budget['used'], 'amount': line.amount}, ensure_ascii=False))
            except HTTPException as exc:
                line.status='review';line.reason=str(exc.detail)[:160]
        else:
            line.status='review';line.reason=result['reason']
        counts[line.status]+=1
    return dict(counts)
