"""Conservative recognition of bank-statement receipts.

Preview never creates financial entries.  The caller must acquire ``unit(True)``
and obtain a fresh, explicit operator confirmation before calling ``process``.
All database queries are company-scoped by the authenticated session.
"""
from collections import Counter
import json
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import or_, select

from .bank_statement_models import BankStatementBatch, BankStatementLine
from .category_catalog import catalog
from .clock import today
from .db import Category, Ledger, Receipt
from .bank_statement_permissions import can_post_statement
from .bank_statement_category_rules import RULE_METADATA, load_rules, resolve_rule
from .security import perms_of
from .services import day_start_balance, deleted_ledger_ids, log, money, post_ledger


def opening_matches(s, batch, account):
    """The bank opening is comparable only after this account existed.

    2.45.0: it equals the book, or differs from it exactly by the lines still waiting in earlier confirmed
    statements of the card (bank_statement_carry.opening_carry)."""
    from .bank_statement_carry import opening_carry
    return opening_carry(s, batch, account) is not None


def _active_income_categories(s):
    return {item.id: item for item, retired in catalog(s, include_retired=True)
            if not retired and item.type == 'income'}


def _normal_name(value):
    return ' '.join((value or '').casefold().split())


def _key(line):
    return (line.account_id, line.date, line.amount, line.correspondent_inn)


CREDIT_STATUSES = ('review', 'reviewed', 'income_candidate', 'income_matched_candidate')


def classify_incoming(s, batch, lines, account, user, income_category_id=None, unallocated=False, *, rule_context=None):
    """Return a non-mutating decision for each eligible incoming line.

    Both existing manual ledger rows and already accepted bank lines are
    considered before allowing a new entry.  A matching amount alone never
    authorizes linkage or a second posting.  ``income_category_id`` is an
    explicit selection by this operator, never a company-wide inferred rule.
    """
    decisions = {}
    allowed = can_post_statement(user)
    active_categories = _active_income_categories(s)
    if income_category_id is not None and income_category_id not in active_categories:
        raise HTTPException(422, 'Выберите действующую статью поступлений выбранной компании.')
    if (account.id != batch.account_id or account.company_id != batch.company_id or account.archived
            or account.kind != 'bank' or account.currency != batch.currency):
        raise HTTPException(409, 'Счёт или валюта изменились. Проверьте выписку.')
    opening_ok = opening_matches(s, batch, account)
    rule_context = rule_context if rule_context is not None else load_rules(s, account.company_id)
    rows = [line for line in lines if line.direction == 'in' and line.status in CREDIT_STATUSES]
    current_ids = {line.id for line in lines}
    candidate_ids = {line.id for line in rows}
    bank_rows = list(s.scalars(select(BankStatementLine).join(BankStatementBatch,
        BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status == 'committed', BankStatementLine.account_id == account.id,
            BankStatementLine.batch_id != batch.id, BankStatementLine.direction == 'in')))
    # The other lines of THIS statement are read below (`rest`), the same way for the first confirmation and for a
    # recheck of a confirmed statement: its still open lines are never «prior» ones.
    prior_bank_rows = ([line for line in bank_rows if line.id not in current_ids]
                       + [line for line in lines if line.direction == 'in' and line.id not in candidate_ids])
    relevant_bank_rows = rows + prior_bank_rows
    bank_counts = Counter(_key(line) for line in relevant_bank_rows if line.correspondent_inn)
    document_counts = Counter((line.account_id, line.date, line.document_number)
                              for line in relevant_bank_rows if line.document_number)
    # The same document of the same day in ANOTHER statement may be this movement after a bank correction.
    foreign_documents = {(line.account_id, line.date, line.document_number)
                         for line in relevant_bank_rows if line.document_number and line.batch_id != batch.id}
    receipts = list(s.scalars(select(Receipt).where(Receipt.account_id == account.id,
                                                   Receipt.status.in_(('expected', 'received')))))
    ledger = list(s.scalars(select(Ledger).where(or_(Ledger.account_id == account.id,
                                                     Ledger.to_account_id == account.id))))
    reversed_ids = {entry.reversal_of for entry in ledger if entry.reversal_of is not None}
    linked_ids = set(s.scalars(select(BankStatementLine.ledger_id).join(BankStatementBatch,
        BankStatementBatch.id == BankStatementLine.batch_id).where(
            BankStatementBatch.status == 'committed', BankStatementLine.ledger_id.is_not(None),
            BankStatementLine.id.not_in(current_ids))))
    # 2.42.0: every operation of a confirmed line group is linked, not only the one its lines point at.
    from .bank_statement_line_group import grouped_operations
    linked_ids |= grouped_operations(s, account.id, 'in')[0]
    from .bank_statement_suspense import DOCUMENT, NO_INN, OWN_IN, PLAN_NEAR, TWIN_IN, released_ids
    released = released_ids(ledger)
    # 2.44.0: the classifier sees every credit of the statement, also when a confirmation passes only the lines it
    # posts: the same counters and the same proofs as the check the person signed.
    seen = {line.id for line in relevant_bank_rows}
    rest = [line for line in s.scalars(select(BankStatementLine).where(
        BankStatementLine.batch_id == batch.id, BankStatementLine.direction == 'in')) if line.id not in seen] if rows else []
    # Counters cover the whole statement. A line of the statement that is still open is NOT a «prior» line (in the
    # full check it is one of `rows`): only the lines already decided or posted are.
    open_rest = [line for line in rest if line.status in CREDIT_STATUSES and line.ledger_id is None]
    prior_bank_rows = prior_bank_rows + [line for line in rest if line not in open_rest]
    bank_counts.update(_key(line) for line in rest if line.correspondent_inn)
    document_counts.update((line.account_id, line.date, line.document_number) for line in rest if line.document_number)
    # Receipts of this card no statement line accounts for: for a credit the program cannot name, one of them with
    # the same amount on a neighbouring day may be this very movement recorded by hand.
    from .bank_statement_other_card import WINDOW, linked_ledger_sides
    amounts = {line.amount for line in rows}
    gone = deleted_ledger_ids(s)
    loose = [e for e in ledger if e.amount in amounts and e.reversal_of is None and e.id not in reversed_ids
             and e.id not in released and e.id not in gone
             and ((e.account_id == account.id and e.kind == 'in') or (e.to_account_id == account.id and e.kind == 'transfer'))]
    explained = {key for key, side in linked_ledger_sides(s, [e.id for e in loose]) if side == 'in'} if loose else set()
    explained |= {line.ledger_id for line in list(lines) + rest if line.ledger_id is not None}
    loose = [e for e in loose if e.id not in explained]
    # One receipt recorded by hand holds one line: the nearest by date among the open credits of the statement.
    from .bank_statement_other_card import decided
    twin_held = set()
    open_credits = rows + open_rest
    for e in sorted(loose, key=lambda item: (item.date, item.id)):
        near = [line for line in open_credits if line.id not in twin_held and line.amount == e.amount
                and line.date != e.date and abs((e.date - line.date).days) <= WINDOW]
        if near:
            twin_held.add(min(near, key=lambda line: (abs((e.date - line.date).days), line.line, line.id)).id)

    for line in rows:
        result = {'status': 'review', 'reason': '', 'category_id': None, 'receipt_id': None, 'ledger_id': None}
        decisions[line.id] = result
        # 2.44.0: a doubt about WHAT the receipt is no longer keeps it on review: the money is in the bank, so it is
        # posted «На разбор» (the article «Не распределено») with this hint. A doubt of double counting still does,
        # and so does every doubt about an expected receipt: nothing attaches a plan to a posted line afterwards.
        hint = ''
        if (not batch.source_ready or line.batch_id != batch.id or line.company_id != batch.company_id
                or line.account_id != account.id):
            result['reason'] = 'Данные выписки или счёта требуют проверки.'; continue
        if line.uncertain:
            result['reason'] = 'Возможный повтор выписки требует проверки.'; continue
        if line.classification not in ('', 'unresolved', 'receipt'):
            result['reason'] = 'Ранее выбрана другая классификация операции.'; continue
        if not allowed:
            result['reason'] = 'Для проведения поступления нужно право записи операций.'; continue
        if not opening_ok:
            result['reason'] = 'Начальный остаток выписки не совпадает с остатком счёта сайта.'; continue
        if line.date < account.opening_date or line.date > today():
            result['reason'] = 'Дата поступления вне допустимого периода счёта.'; continue
        if (line.account_id, line.date, line.document_number) in foreign_documents:
            result['reason'] = 'Номер документа повторяется: нужна проверка поступления.'; continue
        if not batch.owner_inn or not line.correspondent_inn:
            hint = NO_INN
        elif line.correspondent_inn == batch.owner_inn:
            hint = OWN_IN
        # A bank correction may change amount or INN and therefore the full
        # fingerprint. Reusing a document on the same date is ambiguous even
        # where the other fields differ; never assume it is an additional event.
        # Every line of one validated statement is still a separate bank movement: it is posted «На разбор».
        elif not line.document_number or document_counts[(line.account_id,line.date,line.document_number)] != 1:
            hint = DOCUMENT
        # A plan of the same payer and amount, expected or closed within a week: a person compares the line with it.
        near_plan = any(r.inn == line.correspondent_inn and r.amount == line.amount
                        and (r.status == 'expected' or abs((r.due_date-line.date).days) <= 7) for r in receipts if r.inn)
        # A plan or a line without an INN cannot be compared by payer: any expected plan of the same amount (or one
        # closed within a week) is enough for the wait — the twin of the debit rule about requests without an INN.
        loose_plan = any(r.amount == line.amount and (not r.inn or not line.correspondent_inn)
                         and (r.status == 'expected' or abs((r.due_date-line.date).days) <= 7) for r in receipts)
        if hint and (near_plan or loose_plan):
            result['reason'] = PLAN_NEAR; continue

        plans = [r for r in receipts if r.inn and r.inn == line.correspondent_inn
                 and r.amount == line.amount and r.due_date == line.date]
        if len(plans) > 1:
            result['reason'] = 'Несколько планов поступления совпадают с выпиской.'; continue
        receipt = plans[0] if plans and not hint else None
        # Distinct documents in a validated statement are separate movements,
        # even if the same customer sends equal amounts on the same day. But a
        # single expected plan cannot be assigned to two such movements.
        if receipt and bank_counts[_key(line)] != 1:
            result['reason'] = 'Несколько строк выписки похожи на один план поступления.'; continue
        prior_similar = [other for other in prior_bank_rows if _key(other) == _key(line)]
        if any(other.status not in ('auto_income_posted', 'income_matched') or not other.ledger_id
               for other in prior_similar):
            result['reason'] = 'Похожее поступление из прошлой выписки требует проверки.'; continue
        # An otherwise matching plan on a different date could be a late or
        # early receipt. Posting as unallocated would leave a false forecast.
        if not receipt and near_plan:
            result['reason'] = 'Похожий план поступления имеет другую дату: нужна проверка.'; continue
        if hint and line.id in twin_held and not decided(line):
            result['reason'] = TWIN_IN; continue
        if any(e.account_id == account.id and e.kind == 'in' and e.reference == line.document_number
               and (e.date != line.date or e.amount != line.amount) for e in ledger):
            result['reason'] = 'Номер документа уже есть в журнале с другими реквизитами.'; continue
        # A manual incoming or a transfer on the same account/day/amount may be
        # this bank event even when its document reference was entered differently.
        linked_to_different_document = {other.ledger_id for other in prior_bank_rows
            if other.ledger_id and other.status in ('auto_income_posted', 'income_matched')
            and other.date == line.date and other.amount == line.amount
            and other.document_number != line.document_number}
        existing = [e for e in ledger if e.id not in linked_to_different_document and e.id not in released
                    and e.date == line.date and e.amount == line.amount
                    and ((e.account_id == account.id and e.kind == 'in')
                         or (e.to_account_id == account.id and e.kind == 'transfer'))]
        if existing:
            if len(existing) != 1:
                result['reason'] = 'Найдены похожие операции: возможен повтор.'; continue
            entry = existing[0]
            same_reference = entry.reference in (line.document_number, 'BANK-' + line.fingerprint)
            same_receipt = bool(receipt and entry.receipt_id == receipt.id and receipt.status == 'received')
            same_name = _normal_name(entry.counterparty) == _normal_name(line.correspondent_name)
            attach_receipt = bool(receipt and receipt.status == 'expected' and entry.receipt_id is None
                and entry.category_id == receipt.category_id and same_reference and same_name
                and not any(e.receipt_id == receipt.id for e in ledger))
            if receipt and not (same_receipt or attach_receipt):
                result['reason'] = 'План и существующую операцию нужно сверить вручную.'; continue
            if (entry.kind == 'in' and entry.id not in reversed_ids and not entry.reversal_of
                    and entry.id not in linked_ids and (same_receipt or (same_reference and same_name))):
                result.update(status='income_matched_candidate', ledger_id=entry.id,
                              receipt_id=receipt.id if attach_receipt else entry.receipt_id,
                              category_id=entry.category_id, attach_receipt=attach_receipt)
            else:
                result['reason'] = 'Похожая операция уже есть в журнале или была отменена.'
            continue
        if receipt and receipt.status != 'expected':
            result['reason'] = 'План уже закрыт или отменён: проверьте операцию.'; continue
        # A manually entered bank transaction can have a mistaken ledger date.
        # Treat the same document or a nearby same-party amount as ambiguous.
        # An operation another bank line with another document is proved to be (or a cancelled automatic row)
        # is not this receipt recorded on a mistaken day.
        proven_other = {other.ledger_id for other in prior_bank_rows
                        if other.ledger_id and other.status in ('auto_income_posted', 'income_matched')
                        and other.document_number != line.document_number}
        if any(e.account_id == account.id and e.kind == 'in' and e.amount == line.amount
               and e.id not in released and e.id not in proven_other
               and e.date != line.date and (e.reference == line.document_number
                    or (abs((e.date-line.date).days) <= 7
                        and _normal_name(e.counterparty) == _normal_name(line.correspondent_name)))
               for e in ledger):
            result['reason'] = 'Похожая операция на другую дату требует проверки.'; continue
        if any(e.reference == 'BANK-' + line.fingerprint and e.account_id == account.id for e in ledger):
            result['reason'] = 'Номер банковской операции уже занят и требует проверки.'; continue
        category_id = receipt.category_id if receipt else income_category_id
        if hint:
            # «На разбор» is always the technical article: neither a plan nor a rule decides for the person.
            result['suspense_hint'] = hint
            placeholder = category_id is not None and active_categories[category_id].activity == 'unclassified'
            if category_id is None and unallocated:
                result.update(status='income_candidate', category_source='unclassified')
            elif placeholder:
                result.update(status='income_candidate', category_id=category_id)
            else:
                result['reason'] = 'Для поступления не выбрана действующая статья.'
            continue
        if not receipt and (category_id is None or active_categories[category_id].activity == 'unclassified'):
            rule = resolve_rule(rule_context, line, account)
            result.update(rule)
            if rule['category_rule_status'] == 'matched':
                result.update(status='income_candidate')
                continue
        if category_id is None and not receipt and unallocated:
            result.update(status='income_candidate', category_source='unclassified')
            continue
        if category_id not in active_categories:
            result['reason'] = 'Для поступления не выбрана действующая статья.'; continue
        result.update(status='income_candidate', category_id=category_id,
                      receipt_id=receipt.id if receipt else None)
    # 2.41.3: an income or own transfer recorded by hand on another bank card of the company (same amount, ±10 days,
    # not linked to any statement) is not posted a second time; a link to this card's own row is kept.
    # The pairing with manual rows is one to one among the open credits (review included); the stored reason is 'stored'.
    held = [line for line in rows if decisions[line.id]['status'] in ('income_candidate', 'review')]
    if held:
        from .bank_statement_other_card import batch_lines, manual_elsewhere
        others = batch_lines(s, batch, 'in', CREDIT_STATUSES, decisions)
        found = manual_elsewhere(s, account, held + others, user, owner_inn=batch.owner_inn)
        for line in held:
            if line.id in found:
                decisions[line.id] = {'status': 'review', 'reason': found[line.id]['reason'], 'category_id': None,
                                      'receipt_id': None, 'ledger_id': None, 'other_card': True,
                                      'other_card_reason': found[line.id]['stored']}
    # One pre-existing transaction cannot satisfy two different bank lines.
    ledger_counts = Counter(item['ledger_id'] for item in decisions.values()
                            if item['ledger_id'] is not None)
    for item in decisions.values():
        if item['ledger_id'] is not None and ledger_counts[item['ledger_id']] > 1:
            item.update(status='review', reason='Несколько строк подходят к одной операции.',
                        category_id=None, receipt_id=None, ledger_id=None)
    return decisions


def approved_decision_matches(decision, approved, candidate_statuses, placeholder_source=None, placeholder_id=None):
    """A confirmation never authorizes a newly discovered or different candidate."""
    if not approved or approved.get('status') not in candidate_statuses:
        return False
    if decision.get('status') != approved.get('status'):
        return False
    # The hint of a «На разбор» posting may change between the check and the confirmation (an earlier line of the
    # same confirmation paid the request it pointed at): the decision to post is the same, the fresh hint is stored.
    if any(decision.get(key) != approved.get(key) for key in ('ledger_id','receipt_id','attach_receipt')):
        return False
    if decision.get('category_source') == 'bank_rule' or any(key in approved for key in RULE_METADATA):
        if any(decision.get(key) != approved.get(key) for key in RULE_METADATA):
            return False
    if decision.get('category_id') != approved.get('category_id'):
        if not (approved.get('category_id') is None and approved.get('category_source') == placeholder_source
                and placeholder_source is not None and placeholder_id is not None
                and decision.get('category_id') == placeholder_id):
            return False
    return True


def process_incoming(s, batch, lines, account, user, income_category_id=None, approved=None):
    """Recheck and apply receipts under the caller's serialized write guard."""
    decisions = classify_incoming(s, batch, lines, account, user, income_category_id)
    placeholder = s.get(Category, income_category_id) if income_category_id is not None else None
    placeholder_id = (placeholder.id if placeholder and placeholder.company_id == batch.company_id
                      and placeholder.type == 'income' and placeholder.activity == 'unclassified' else None)
    if not can_post_statement(user) or ('write' not in perms_of(user) and approved is None):
        return {'review': len(decisions)}
    counts = Counter()
    for line in sorted((l for l in lines if l.id in decisions), key=lambda l: (l.date, l.line, l.id)):
        decision = decisions[line.id]
        status = decision['status']
        if approved is not None and not approved_decision_matches(decision,approved.get(line.id),
                ('income_candidate','income_matched_candidate'),'unclassified',placeholder_id):
            line.status='review'; line.reason='Предпросмотр изменился: проверьте операцию заново.'
            counts['review']+=1
            continue
        if status == 'income_matched_candidate':
            if decision.get('attach_receipt'):
                entry = s.get(Ledger, decision['ledger_id'])
                receipt = s.get(Receipt, decision['receipt_id'])
                entry.receipt_id = receipt.id
                receipt.status = 'received'
                log(s, user, 'Связано поступление с выпиской', 'receipt', receipt.id,
                    f'операция {entry.id}; строка выписки {line.id}')
            line.ledger_id = decision['ledger_id']
            line.classification = 'receipt'
            line.status = 'income_matched'
            line.reason = ''
            log(s, user, 'Связана выписка с операцией', 'bank_statement_line', line.id,
                f'операция {line.ledger_id}')
        elif status == 'income_candidate':
            try:
                with s.begin_nested():
                    data = SimpleNamespace(account_id=account.id, to_account_id=None,
                        category_id=decision['category_id'], kind='in', amount=money(line.amount),
                        date=line.date, counterparty=line.correspondent_name[:160],
                        reference='BANK-' + line.fingerprint,
                        note='Банковская выписка, документ ' + line.document_number,
                        request_id=None, request_version=None, receipt_id=decision['receipt_id'])
                    entry = post_ledger(s, user, data, bank_statement_import=True)
                    line.ledger_id = entry.id
                    line.classification = 'receipt'
                    line.status = 'auto_income_posted'
                    line.reason = decision.get('suspense_hint') or ''
                    if decision.get('category_source') == 'bank_rule':
                        log(s, user, 'Применено правило статьи банковской выписки', 'bank_statement_line', line.id,
                            json.dumps({'rule_ids': decision['category_rule_ids'],
                                'rule_revision': decision['category_rule_revision'], 'category_id': entry.category_id,
                                'ledger_id': entry.id, 'direction': 'in'}, ensure_ascii=False))
            except HTTPException as exc:
                line.status = 'review'; line.reason = str(exc.detail)[:160]
        else:
            line.status = 'review'; line.reason = decision['reason']
        counts[line.status] += 1
    return dict(counts)
