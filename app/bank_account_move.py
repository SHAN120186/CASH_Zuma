"""«Перенести операции на другой банк» (2.41.0, решение владельца 30.11.2026).

Выписки нового банка с даты переноса попали на старую (скрытую) карточку банка. Перенос переводит на новую
карточку всё, что с этой даты относится к старой: операции (только сторону старого счёта), подтверждённые и
удалённые выписки с их строками, документы, которые следуют за своими деньгами (оплаченные заявки,
полученные поступления, получения наличных, конвертации), и утверждённые неоплаченные заявки по правилам
2.40.0. Остаток старого банка на конец дня до даты переноса уходит одной внутренней операцией «Перенос остатка
на другой банк»; начальные остатки обоих счетов не меняются. Остаток нового банка на конец дня сверки
сравнивается с остатком банка, который вводит человек.

Это явное исключение владельца из правила «смена счёта операции — сторно и новая операция»: идентификаторы,
номера документов, статьи, суммы и даты операций сохраняются. Предпросмотр выполняет тот же перенос в точке
сохранения и откатывает её; подтверждение подписано и повторяет все проверки под общей блокировкой записи.
Деньги — в минимальных единицах; запись только через объекты ORM (версии и границы компании проверяются).

2.41.2 «без переноса остатка» (решение владельца): по выписке нового банка остаток на дату переноса другой, чем
остаток старого банка в учёте. Тогда операции переносятся без внутренней операции остатка: остаток старого банка
на конец дня перед датой переноса остаётся на старом банке и не меняется с этой даты. Режим подписан и записан
в запись о переносе; повторный перенос — только в том же режиме.

2.41.3 (решение владельца: автоматически). Выписка нового банка за месяц подтверждается до переноса; её строки,
повторяющие внесённое вручную на старом банке, остаются на проверке (app/bank_statement_other_card.py). Три отметки
переноса, подписанные вместе с ним: «Связать с выпиской нового банка» — перенесённые операции связываются со строками
подтверждённых выписок нового банка взаимно однозначно и получают дату банка (новых операций нет); «Привести начальный
остаток» — начальный остаток нового банка по его первой выписке с даты переноса, после чего строки, которые загрузка не
провела из-за другого остатка, проводятся по правилам загрузки ещё до переноса ручных операций; «Удалить черновики-копии»
— черновики старого банка с номером счёта выписок нового банка удаляются как администратором.

Проверка 2.41.3 (тот же выпуск): перевод, дата которого меняется по выписке нового банка, двигает деньги и на втором
счёте перевода, поэтому этот счёт проверяется так же, как два счёта переноса (новые отрицательные дни, резервы, сверка его
выписок), а перевод, вторую сторону которого уже учла подтверждённая выписка, связывается только той же датой. Строки,
которые держала только связанная теперь операция, получают понятную причину и показываются отдельно от «сопоставить
вручную». Подпись проверки с «Привести начальный остаток» покрывает и то, что проводит загрузка (оценку строк).

2.42.0 (ответы владельца 01.12.2026). Платёж через казначейство (корреспондент — единый счёт казначейства) повторяет
оплату заявки, если ИНН получателя в назначении равен ИНН заявки, а при ИНН-заглушке 000000000 — если номер документа банка
равен номеру документа операции (app/bank_statement_line_group.py). «Подтверждённые связи» (`links`) — то, что человек
сверил сам: одна строка банка за несколько операций, несколько строк за одну операцию, либо одна к одной; суммы равны до
тийина, а с «исправить сумму по банку» единственная операция получает сумму строк (у комиссии снятия наличных — и само
снятие). Эти строки не проводятся загрузкой при переносе, связываются первыми и подписаны вместе с проверкой.
"""
import hmac
import json
import threading
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from .bank_statement_guard import CREATED_BANK_STATUSES
from .bank_statement_line_group import group_binding, group_note, treasury_repeats
from .bank_statement_identity import bank_moves, confirmed_bank_binding, move_key
from .bank_statement_models import BankStatementBatch, BankStatementLine
from .bank_statement_request_number import request_numbers
from .db import Account, Audit, CashFunding, Category, Ledger, PaymentRequest, Receipt, Setting, now, unit
from .request_payment_account import (_account_json, _funds_json, _require_right, _review_statements, hidden_card_ids,
                                      move_approved, request_problems)
from .security import jwt_key, session_user
from .services import (account_balance, deleted_ledger_ids, enforce_reservations_after_correction, funds_state, get,
                       local_date, log, money, require_unused_conversion_document, today)

router = APIRouter()
POLICY = 'bank_move_v1'
MOVE_ACTION = 'Операции перенесены на другой банк'
CARRY_ACTION = 'Перенос остатка на другой банк'
BATCH_ACTION = 'Выписка перенесена на другой банк'
PAID_ACTION = 'Оплата перенесена на другой банк'
RECEIPT_ACTION = 'Поступление перенесено на другой банк'
CARRY_COUNTERPARTY = 'Перенос остатка на другой банк'
# 2.41.3: связь со строками выписки нового банка, дата банка, начальный остаток и черновики-копии.
LINK_ACTION = 'Связана строка выписки при переносе операций'
LINK_DATE_ACTION = 'Дата операции исправлена по выписке при переносе'
OPENING_ACTION = 'Изменён счёт / начальный остаток'
DRAFT_ACTION = 'Удалена банковская выписка'
# 2.42.0: подтверждённые человеком связи и исправление суммы по банку.
AMOUNT_ACTION = 'Сумма операции исправлена по выписке при переносе'
FUNDING_FEE_ACTION = 'Комиссия снятия наличных исправлена по выписке при переносе'
CONFIRMED_LIMIT = 50
LINK_WINDOW = 10
LIST_LIMIT = 200
RIGHT_MESSAGE = 'Перенести операции могут финансовый директор, директор или расчётный бухгалтер.'
SECTION_MESSAGE = 'Для переноса операций нужен доступ к разделам «Заявки» и «Операции» с правом изменения.'
CHANGED = 'Операции или счета изменились. Проверьте перенос заново.'
KEPT_BEFORE = ('Первый перенос операций этого банка проведён без переноса остатка. Повторный перенос — в том же режиме: '
               'отметьте «Не переносить остаток старого банка».')
CARRIED_BEFORE = ('Первый перенос операций этого банка проведён с переносом остатка. Повторный перенос — в том же режиме: '
                  'снимите отметку «Не переносить остаток старого банка».')
NOTHING = 'Переносить нечего: операций, выписок, заявок и остатка старого банка с этой даты нет.'
# 2.41.2: без переноса остатка остаток старого банка не считается тем, что переносится, и остаётся на нём.
NOTHING_KEEP = 'Переносить нечего: операций, выписок и заявок старого банка с этой даты нет. Его остаток остаётся на нём.'
# Блокеры, при которых пробный перенос не выполняется: данные нельзя честно переложить.
STRUCTURAL = frozenset({'straddle', 'draft_after_cutoff', 'self_transfer', 'cross_link', 'reference_collision',
                        'same_file', 'document_split', 'legacy_unfinished', 'target_opening_date', 'negative_carry',
                        'hidden_requests', 'target_opening_keep', 'confirmed_link', 'confirmed_link_flag'})
CHUNK = 500


class BankMoveIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    from_account_id: int = Field(ge=1)
    to_account_id: int = Field(ge=1)
    cutoff: date
    check_date: date
    bank_balance: str = Field(min_length=1, max_length=40)
    accept_old_statement_breaks: bool = False
    # 2.41.2: не переносить остаток старого банка — он остаётся на старом банке.
    keep_balance: bool = False
    # 2.41.3: связать перенесённые операции со строками подтверждённых выписок нового банка (с датой банка),
    # привести начальный остаток нового банка к выписке и удалить черновики-копии выписки на старом банке.
    link_statement: bool = False
    align_target_opening: bool = False
    delete_source_drafts: bool = False
    # 2.42.0: связи, которые человек сверил сам (только вместе с «Связать с выпиской нового банка»).
    links: list['ConfirmedLink'] = Field(default_factory=list, max_length=CONFIRMED_LIMIT)


class ConfirmedLink(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ledger_ids: list[StrictInt] = Field(min_length=1, max_length=10)
    line_ids: list[StrictInt] = Field(min_length=1, max_length=10)
    fix_amount: bool = False


BankMoveIn.model_rebuild()


class BankMoveCommit(BankMoveIn):
    token: str = Field(pattern=r'^[0-9a-f]{64}$')
    reason: str = Field(min_length=10, max_length=1000)
    confirm: bool


# ---------------------------------------------------------------- мелкие помощники

def _day(value):
    return f'{value:%d.%m.%Y}'


def _item(code, template, items=None, **params):
    """Блокер или предупреждение: код, русский шаблон с параметрами (для перевода в интерфейсе) и готовый текст."""
    params = {key: str(value) for key, value in params.items()}
    return {'code': code, 'template': template, 'params': params,
            'text': template.format(**params) if params else template, 'items': items or []}


def _bank_figure(value):
    raw = value.replace(' ', '').replace(' ', '').replace(' ', '').replace(',', '.')
    try:
        n = Decimal(raw)
        if not n.is_finite() or n != n.quantize(Decimal('.01')) or abs(n) > Decimal('100000000000000'):
            raise ValueError
        return int(n * 100)
    except (InvalidOperation, ValueError):
        raise HTTPException(422, 'Остаток по банку — число с не более чем двумя знаками после запятой.') from None


def _chunks(values):
    values = sorted(set(values))
    for start in range(0, len(values), CHUNK):
        yield values[start:start + CHUNK]


def _load(s, cls, column, values):
    result = []
    for part in _chunks(values):
        result.extend(s.scalars(select(cls).where(column.in_(part))))
    return result


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


def _sign(seal, posting=None):
    """The signed check: the plan's snapshot and, with «Привести начальный остаток», what the import rules post
    (`posting`, the digest of the evaluated lines; it depends on receipts, rules and other cards the snapshot omits)."""
    value = seal if posting is None else _digest([seal, posting])
    return hmac.new(jwt_key().encode(), value.encode(), sha256).hexdigest()


def _record_keeps_balance(s, company_id, source_id):
    """The mode of the first run of a move (2.41.2): True — the old balance stays on the old card.
    Records written by 2.41.0 have no mode: they carried the balance."""
    row = s.get(Setting, move_key(company_id, source_id))
    if row is None:
        return None
    try:
        return bool((json.loads(row.value) or {}).get('keep_balance'))
    except (TypeError, ValueError, AttributeError):
        return False


def _earlier_moved(s, source, target):
    """Operations and statements that earlier runs of this move put on the new bank (2.41.1).

    The move record keeps only the totals of each run; the ids are in the journal entry «Операции перенесены на другой
    банк» of every committed run. A repeat check does not count them as the new bank's own rows."""
    ledger_ids, batch_ids = set(), set()
    for detail in s.scalars(select(Audit.detail).where(Audit.company_id == source.company_id, Audit.action == MOVE_ACTION,
                                                       Audit.entity == 'account', Audit.entity_id == str(source.id))):
        try:
            data = json.loads(detail)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict) or (data.get('to') or {}).get('id') != target.id:
            continue
        ledger_ids.update(value for value in data.get('ledger_ids') or [] if isinstance(value, int))
        batch_ids.update(value for value in data.get('statement_ids') or [] if isinstance(value, int))
    return ledger_ids, batch_ids


def _effect(entry, account_id):
    value = 0
    if entry.account_id == account_id:
        value += entry.amount if entry.kind == 'in' else -entry.amount
    if entry.to_account_id == account_id:
        value += entry.amount
    return value


def _flows_of(rows, ids):
    flows = {account_id: defaultdict(int) for account_id in ids}
    for account_id, to_account_id, kind, amount, day in rows:
        if account_id in flows:
            flows[account_id][day] += amount if kind == 'in' else -amount
        if to_account_id in flows:
            flows[to_account_id][day] += amount
    return flows


def _flows(s, ids):
    """Signed daily flows of the two cards from one query (the same raw journal as account_balance)."""
    return _flows_of(s.execute(select(Ledger.account_id, Ledger.to_account_id, Ledger.kind, Ledger.amount, Ledger.date)
                               .where(or_(Ledger.account_id.in_(ids), Ledger.to_account_id.in_(ids)))), ids)


def _end_of_day(account, flows, days):
    """End-of-day balance on each day with account_balance semantics (0 before the opening date)."""
    items, running, index, result = sorted(flows.items()), account.opening, 0, {}
    for day in sorted(days):
        while index < len(items) and items[index][0] <= day:
            running += items[index][1]
            index += 1
        result[day] = 0 if day < account.opening_date else running
    return result


def _running(account, flows, days):
    """validate_running_balance semantics: the opening plus every flow up to the day, overdraft banks exempt."""
    if account.allow_overdraft and account.kind == 'bank':
        return {}
    items, running, index, result = sorted(flows.items()), account.opening, 0, {}
    for day in sorted(days):
        while index < len(items) and items[index][0] <= day:
            running += items[index][1]
            index += 1
        if running < 0:
            result[day] = running
    return result


def _day_start(account, flows, day):
    """day_start_balance semantics."""
    if day < account.opening_date:
        return 0
    if day == account.opening_date:
        return account.opening
    return _end_of_day(account, flows, [day - timedelta(days=1)])[day - timedelta(days=1)]


class _Journal:
    """End-of-day balances of the two cards from one flows query: account_balance and day_start_balance semantics.
    Statement checks read it instead of scanning the whole journal twice per statement under the write lock."""

    def __init__(self, accounts, flows, *, session=None, waiting=None):
        # `session` (2.45.0, «Закрыть оплаченные по выпискам»): also accept an opening explained by the lines
        # still waiting in earlier statements of the card; `waiting` is their WaitingIndex read once for every
        # statement. The bank move itself keeps the exact comparison.
        self.session, self.waiting = session, waiting
        self.accounts = {account.id: account for account in accounts}
        self.days, self.sums = {}, {}
        for account_id, by_day in flows.items():
            running, days, sums = 0, [], []
            for day, value in sorted(by_day.items()):
                running += value
                days.append(day)
                sums.append(running)
            self.days[account_id], self.sums[account_id] = days, sums

    def balance(self, account, day):
        if day < account.opening_date:
            return 0
        index = bisect_right(self.days[account.id], day)
        return account.opening + (self.sums[account.id][index - 1] if index else 0)

    def day_start(self, account, day):
        if day < account.opening_date:
            return 0
        return account.opening if day == account.opening_date else self.balance(account, day - timedelta(days=1))

    def __call__(self, batch, account):
        """(opening_matches, ledger_closing) exactly as _posting_summary computes them."""
        if account.id not in self.accounts:
            raise ValueError('The journal covers only the two cards of the move.')
        if self.session is not None:
            from .bank_statement_carry import opening_carry
            return (opening_carry(self.session, batch, account, book_opening=self.day_start(account, batch.period_from),
                                  waiting=None if self.waiting is None else self.waiting.before(batch, account)),
                    self.balance(account, batch.period_to))
        opening = bool(account.id == batch.account_id and batch.period_from >= account.opening_date
                       and self.day_start(account, batch.period_from) == batch.opening)
        return opening, self.balance(account, batch.period_to)


def _recon_tuple(batch, account, flows, summary):
    opening = bool(batch.period_from >= account.opening_date and _day_start(account, flows, batch.period_from) == batch.opening)
    complete = bool(summary['partial_allowed'] and summary['pending']['count'] == 0
                    and summary['ledger_closing'] == summary['bank_closing'])
    return {'opening_matches': opening, 'closing_matches': bool(summary['closing_matches']),
            'partial_allowed': bool(summary['partial_allowed']), 'complete': complete,
            'ledger_closing': summary['ledger_closing'], 'bank_closing': summary['bank_closing'],
            'pending': summary['pending']['count']}


def _pending(s, sets, lines_by_batch, *, upto=None):
    """Bank movements the ledger does not hold yet: one copy per (fingerprint, occurrence), accounted if any copy is.
    `sets` lists (statements, their card, the card's opening date or None)."""
    from .bank_statement_api import LINK_POSTING_STATUSES
    from .bank_statement_guard import accounted_line_ids
    groups = {}
    for batches, account, floor in sets:
        relevant_by_batch, owners = {}, defaultdict(set)
        for batch in batches:
            lines = lines_by_batch.get(batch.id, [])
            relevant = [line for line in lines if line.include_in_daily and not line.uncertain
                        and (upto is None or line.date <= upto) and (floor is None or line.date >= floor)]
            if relevant:
                relevant_by_batch[batch.id] = relevant
                for line in lines:
                    if line.ledger_id is not None:
                        owners[line.ledger_id, line.direction].add(batch.id)
        # accounted_line_ids counts ties within the lines it is given. Statements that share no ledger link are
        # checked together (same result, far fewer queries); statements sharing a link are checked one by one.
        shared = {batch_id for ids in owners.values() if len(ids) > 1 for batch_id in ids}
        checked = [batch for batch in batches if batch.id in relevant_by_batch and any(
            line.ledger_id is not None or line.status == 'cash_funding_matched' for line in relevant_by_batch[batch.id])]
        accounted, chunk = set(), []

        def flush():
            if chunk:
                accounted.update(accounted_line_ids(s, chunk, account))
                chunk.clear()

        for batch in checked:
            if batch.id in shared:
                accounted.update(accounted_line_ids(s, lines_by_batch[batch.id], account))
                continue
            chunk.extend(lines_by_batch[batch.id])
            if len(chunk) >= CHUNK:
                flush()
        flush()
        for batch in batches:
            for line in relevant_by_batch.get(batch.id, []):
                key = (line.fingerprint, line.occurrence)
                done = line.id in accounted or line.status in LINK_POSTING_STATUSES
                group = groups.setdefault(key, {'line': line, 'batch': batch, 'done': False})
                group['done'] = group['done'] or done
    return [(group['line'], group['batch']) for group in groups.values() if not group['done']]


def _other_bank_requests(s, source, debits):
    """{line id: approved requests on another bank of the company} that an unposted old-card debit seems to pay:
    the request named by the CF number in the purpose, or (without a number) the same amount and payee INN, not
    earlier than the approval. A move never transfers such a debit (it predates the cutoff), so the request is
    returned to the old bank and matched there."""
    if not debits:
        return {}
    named = {number for line in debits for number in request_numbers(line.purpose)}
    found = {}
    for column, values in ((PaymentRequest.amount, {line.amount for line in debits}), (PaymentRequest.id, named)):
        for part in _chunks(values):
            for req in s.scalars(select(PaymentRequest).join(Account, Account.id == PaymentRequest.account_id).where(
                    PaymentRequest.status == 'approved', PaymentRequest.account_id != source.id, Account.kind == 'bank',
                    Account.company_id == source.company_id, Account.currency == source.currency, column.in_(part))):
                found[req.id] = req
    result = {}
    for line in debits:
        numbers = request_numbers(line.purpose)
        if numbers:
            matches = [found[number] for number in sorted(numbers) if number in found]
        else:
            matches = [req for req in sorted(found.values(), key=lambda item: item.id)
                       if req.amount == line.amount and req.counterparty_inn and req.counterparty_inn == line.correspondent_inn
                       and req.approved_at is not None and line.date >= local_date(req.approved_at)]
        if matches:
            result[line.id] = matches
    return result


# ---------------------------------------------------------------- счета и права

def _accounts(s, data):
    source = get(s, Account, data.from_account_id)
    target = get(s, Account, data.to_account_id)
    hidden = hidden_card_ids(s, [source, target])
    if source.kind != 'bank':
        problem = 'Перенести операции можно только между банковскими счетами.'
    elif source.id not in hidden:
        problem = 'Сначала скройте карточку старого банка в «Банк и касса».'
    elif source.archived:
        problem = 'Старый банк в архиве.'
    elif target.id == source.id:
        problem = 'Выберите другой банковский счёт.'
    elif target.kind != 'bank':
        problem = 'Новый счёт должен быть банковским.'
    elif target.company_id != source.company_id:
        problem = 'Новый счёт принадлежит другой компании.'
    elif target.currency != source.currency:
        problem = 'Валюта нового счёта другая.'
    elif target.archived:
        problem = 'Новый счёт в архиве.'
    elif target.id in hidden:
        problem = 'Карточка нового счёта скрыта: выберите действующий банк.'
    else:
        problem = None
    if problem:
        raise HTTPException(409, problem)
    if not source.opening_date < data.cutoff <= today():
        raise HTTPException(422, 'Дата переноса — позже начала учёта старого банка и не позже сегодняшнего дня.')
    if not data.cutoff <= data.check_date <= today():
        raise HTTPException(422, 'День сверки остатка — не раньше даты переноса и не позже сегодняшнего дня.')
    for move in bank_moves(s, source.company_id):
        if move.source_id == target.id or move.target_id == source.id:
            raise HTTPException(409, 'Цепочки переносов не поддерживаются: один из счетов уже участвовал в переносе операций.')
        if move.source_id == source.id and (move.target_id != target.id or move.cutoff != data.cutoff):
            moved_to = s.get(Account, move.target_id)
            raise HTTPException(409, f'Операции этого банка уже перенесены на «{moved_to.name if moved_to else ""}» '
                                     f'с {_day(move.cutoff)}. Повторный перенос — только на тот же счёт и с той же даты.')
        if move.source_id == source.id and _record_keeps_balance(s, source.company_id, source.id) != data.keep_balance:
            raise HTTPException(409, CARRIED_BEFORE if data.keep_balance else KEPT_BEFORE)
    return source, target


# ---------------------------------------------------------------- 2.41.3: начальный остаток нового банка

def _opening_alignment(*, plan_rows, batches, moved_batches, source, target, cutoff, keep, carry, carry_date):
    """The new card's opening that makes its day-start balance on the cutoff equal to the bank opening of the earliest
    committed statement of the new card starting on or after the cutoff (its opening is the bank's at its first day).
    Allowed only while the new card has no ledger rows before the cutoff and no committed statement starting before it
    (that statement would stop reconciling). The opening date is kept. Read-only: the move recomputes the same value
    from the moved journal."""
    result = {'available': False, 'account': target.name, 'before': money(target.opening), 'after': None,
              'after_cents': None, 'statement_id': None, 'statement_date': None, 'statement_opening': None,
              'problem': None}
    starts = sorted([b for b in batches if b.status == 'committed' and b.source_ready and b.period_from >= cutoff
                     and (b.account_id == target.id or b in moved_batches)], key=lambda b: (b.period_from, b.id))
    early_rows = [row for row in plan_rows if target.id in (row.account_id, row.to_account_id) and row.date < cutoff]
    early_batches = [b for b in batches if b.account_id == target.id and b.status == 'committed' and b.period_from < cutoff]
    params = dict(account=target.name, cutoff=_day(cutoff))
    if not starts:
        result['problem'] = _item('opening_no_statement', 'Начальный остаток «{account}» не к чему привести: на новом банке '
                                  'нет подтверждённой выписки, начинающейся {cutoff} или позже.', **params)
    elif early_rows:
        result['problem'] = _item('opening_rows', 'Начальный остаток «{account}» не меняется: на новом банке есть операции '
                                  'до {cutoff}: {count}.', count=len(early_rows), **params)
    elif early_batches:
        result['problem'] = _item('opening_statements', 'Начальный остаток «{account}» не меняется: на новом банке есть '
                                  'подтверждённые выписки до {cutoff}: {count}, они перестали бы сходиться с учётом.',
                                  count=len(early_batches), **params)
    elif target.opening_date > cutoff:
        result['problem'] = _item('opening_late', 'Начальный остаток «{account}» не меняется: учёт нового банка начат '
                                  '{opening}, позже даты переноса {cutoff}.', opening=_day(target.opening_date), **params)
    else:
        first = starts[0].period_from
        if len({b.opening for b in starts if b.period_from == first}) > 1:
            result['problem'] = _item('opening_ambiguous', 'Выписки нового банка за {date} начинаются с разных остатков: '
                                      'начальный остаток «{account}» не к чему привести.', date=_day(first), **params)
        else:
            statement = starts[0]
            # A carry dated before the cutoff is part of the day-start balance on the cutoff.
            after = statement.opening - (carry if not keep and carry > 0 and carry_date < cutoff else 0)
            result.update(available=after != target.opening, after=money(after), after_cents=after,
                          statement_id=statement.id, statement_date=str(first), statement_opening=money(statement.opening))
    return result


# ---------------------------------------------------------------- план: только чтение

# ---------------------------------------------------------------- 2.42.0: подтверждённые человеком связи

def _side_after(row, source):
    """(kind, side of the new card) of a row of the old card once it is moved: the bank line it repeats has this side."""
    if row.kind in ('in', 'out'):
        return (row.kind, row.kind) if row.account_id == source.id else (None, None)
    if row.kind == 'transfer':
        if row.account_id == source.id:
            return 'transfer', 'out'
        if row.to_account_id == source.id:
            return 'transfer', 'in'
    return None, None


def _other_month(old, new, cutoff):
    return old != new and ((old.year, old.month) != (new.year, new.month) or new < cutoff)


def _confirmed(s, data, source, target, cutoff, rows, moving, batches, lines_by_batch):
    """The links a person confirmed (`data.links`), checked against the plan before anything changes.

    Each link: operations of the old card that move, and open lines of committed statements of the new card on the
    same side; one side holds one item; the sums are equal to the tiyin, or (`fix_amount`, a single operation) the
    operation takes the sum of its lines. Returns (groups, problems)."""
    from .bank_statement_other_card import linked_ledger_sides
    from .cash_funding import protected_ledger_ids
    if not data.links:
        return [], []
    problems = []

    def refuse(number, text, **params):
        # One template per code (the interface translates it); the reason itself is in the parameter, in Russian.
        problems.append(_item('confirmed_link', 'Подтверждённая связь {number}: {detail}', number=number,
                              detail=text.format(**params)))
    if not data.link_statement:
        problems.append(_item('confirmed_link_flag', 'Подтверждённые связи проводятся только вместе с отметкой «Связать '
                              'с выпиской нового банка».'))
        return [], problems
    by_id = {row.id: row for row in moving}
    reversed_ids = {row.reversal_of for row in rows if row.reversal_of}
    deleted = deleted_ledger_ids(s)
    open_lines = {}
    for batch in batches:
        if batch.account_id == target.id and batch.status == 'committed' and batch.source_ready:
            for line in lines_by_batch[batch.id]:
                open_lines[line.id] = (line, batch)
    wanted = [key for link in data.links for key in link.ledger_ids]
    linked = linked_ledger_sides(s, [key for key in wanted if key in by_id])
    protected = protected_ledger_ids(s)
    fees = {funding.fee_ledger_id: funding for funding in s.scalars(select(CashFunding).where(
        CashFunding.fee_ledger_id.in_([key for key in wanted if key in by_id] or [0])))}
    requests = {r.id: r for r in _load(s, PaymentRequest, PaymentRequest.id,
                                       [by_id[key].request_id for key in wanted if key in by_id and by_id[key].request_id])}
    taken = set(s.scalars(select(BankStatementLine.request_id).join(
        BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
        BankStatementBatch.status == 'committed', BankStatementLine.request_id.in_(list(requests) or [0]),
        BankStatementLine.status.in_(('auto_paid', 'paid_match', 'manual_paid', 'manual_match', 'historical_request_paid')))))
    seen_rows, seen_lines, groups = set(), set(), []
    for number, link in enumerate(data.links, 1):
        if len(set(link.ledger_ids)) != len(link.ledger_ids) or len(set(link.line_ids)) != len(link.line_ids) \
                or set(link.ledger_ids) & seen_rows or set(link.line_ids) & seen_lines:
            refuse(number, 'операция или строка указана дважды.')
            continue
        seen_rows.update(link.ledger_ids)
        seen_lines.update(link.line_ids)
        if len(link.ledger_ids) > 1 and len(link.line_ids) > 1:
            refuse(number, 'с одной стороны связи должна быть одна строка банка или одна операция.')
            continue
        if link.fix_amount and len(link.ledger_ids) != 1:
            refuse(number, 'исправить сумму по банку можно только у одной операции.')
            continue
        bad = [key for key in link.ledger_ids if key not in by_id or key in reversed_ids or by_id[key].reversal_of
               or key in deleted]
        if bad:
            refuse(number, 'операция № {ids} не переносится этим переносом или отменена.', ids=', '.join(map(str, bad)))
            continue
        missing = [key for key in link.line_ids if key not in open_lines]
        if missing:
            refuse(number, 'строки {ids} нет в подтверждённых выписках нового банка.', ids=', '.join(map(str, missing)))
            continue
        group_rows = [by_id[key] for key in link.ledger_ids]
        group_lines = [open_lines[key] for key in link.line_ids]
        busy = [line for line, _ in group_lines if not (
            line.date >= cutoff and line.include_in_daily and not line.uncertain and line.amount > 0
            and line.ledger_id is None and line.request_id is None
            and (line.status == 'review' or (line.status == 'reviewed' and line.classification in
                                             ('', 'unresolved', 'other', 'receipt', 'internal_transfer'))))]
        if busy:
            refuse(number, 'строка {lines} уже проведена, связана или не учитывается в остатке.',
                   lines=', '.join(str(line.line) for line in busy))
            continue
        if len({batch.id for _, batch in group_lines}) != 1 and len(group_lines) > 1:
            refuse(number, 'строки одной связи должны быть из одной выписки.')
            continue
        direction = group_lines[0][0].direction
        sides = [_side_after(row, source) for row in group_rows]
        if any(line.direction != direction for line, _ in group_lines) or any(side != direction for _, side in sides):
            refuse(number, 'строки и операции должны быть одного направления (списание или поступление).')
            continue
        if any((row.id, direction) in linked for row in group_rows):
            refuse(number, 'операция уже связана со строкой подтверждённой выписки.')
            continue
        unpaid = [row for row in group_rows if row.request_id and (
            requests.get(row.request_id) is None or requests[row.request_id].status != 'paid' or row.request_id in taken)]
        if unpaid:
            refuse(number, 'оплата заявки {numbers} не может быть связана: заявка не оплачена или уже связана с банком.',
                   numbers=', '.join(f'CF-{row.request_id:05d}' for row in unpaid))
            continue
        own = {row.request_id for row in group_rows if row.request_id}
        named = set().union(*(request_numbers(line.purpose) for line, _ in group_lines)) if direction == 'out' else set()
        if named and not named <= own:
            refuse(number, 'в назначении строки указан номер другой заявки.')
            continue
        amount = sum(line.amount for line, _ in group_lines)
        if not link.fix_amount and sum(row.amount for row in group_rows) != amount:
            refuse(number, 'сумма строк {lines} не равна сумме операций {rows}.', lines=money(amount),
                   rows=money(sum(row.amount for row in group_rows)))
            continue
        fix = None
        if link.fix_amount and group_rows[0].amount != amount:
            row = group_rows[0]
            if row.kind == 'transfer':
                refuse(number, 'сумму перевода № {id} так не исправить: она меняет и второй счёт перевода.', id=row.id)
                continue
            if row.id in protected and row.id not in fees:
                refuse(number, 'сумму операции № {id} исправляет её документ (снятие наличных, карта или конвертация).',
                       id=row.id)
                continue
            if row.id in fees and fees[row.id].state != 'received':
                # Until the cash is received the withdrawal is recalculated from its percent; a bank fee is not one.
                refuse(number, 'комиссию снятия наличных можно исправить по банку только после получения наличных в '
                               'кассе.')
                continue
            fix = {'ledger_id': row.id, 'old': row.amount, 'new': amount,
                   'funding_id': fees[row.id].id if row.id in fees else None}
        day = max(line.date for line, _ in group_lines)
        dates = {}
        for row in group_rows:
            # Withdrawal legs, card and conversion operations keep their day (their documents hold it); so does a
            # transfer (its other account would move with it). Such a link is stored as a group, which needs no
            # equal day; every bank day of the link must still be in the operation's month.
            bank_day = group_lines[0][0].date if len(group_lines) == 1 else day
            new = row.date if row.id in protected or row.kind == 'transfer' else bank_day
            if any(_other_month(row.date, line.date, cutoff) for line, _ in group_lines):
                new = next(line.date for line, _ in group_lines if _other_month(row.date, line.date, cutoff))
                refuse(number, 'операция № {id} от {date} и строка банка от {bank_date} в разных месяцах.', id=row.id,
                       date=_day(row.date), bank_date=_day(new))
                break
            dates[row.id] = new
        else:
            groups.append({'number': number, 'rows': group_rows, 'lines': group_lines, 'direction': direction,
                           'kind': sides[0][0], 'amount': amount, 'fix': fix, 'dates': dates})
    return groups, problems


def _confirmed_view(groups):
    return [{'number': group['number'], 'ledger_ids': [row.id for row in group['rows']],
             'line_ids': [line.id for line, _ in group['lines']], 'lines': [line.line for line, _ in group['lines']],
             'batch_id': group['lines'][0][1].id, 'amount': money(group['amount']),
             'amount_fix': {'ledger_id': group['fix']['ledger_id'], 'old': money(group['fix']['old']),
                            'new': money(group['fix']['new']), 'cash_funding_id': group['fix']['funding_id']}
             if group['fix'] else None} for group in groups]


def _plan(s, user, source, target, data):
    from .bank_statement_api import _ledger_edit_token
    from .bank_statement_cash_funding import binding as funding_binding
    from .cash_funding import protected_ledger_ids
    from .requests_api import can_view_request
    from .treasury_models import CurrencyConversion, FxConversion, RequestFxPlan
    cid, cutoff, check_date = source.company_id, data.cutoff, data.check_date
    keep = bool(data.keep_balance)
    bank = _bank_figure(data.bank_balance)
    ids = (source.id, target.id)
    blockers, warnings = [], []
    # Strong references for the whole request: the identity map is weak, and the company check of every moved row
    # would otherwise reload its article and accounts with one query per row at flush.
    references = [*s.scalars(select(Account)), *s.scalars(select(Category))]
    record_row = s.get(Setting, move_key(cid, source.id))
    record = json.loads(record_row.value) if record_row is not None else None
    runs = list((record or {}).get('runs') or [])
    carry_ids = {run.get('carry_ledger_id') for run in runs if run.get('carry_ledger_id')}

    # ---- операции
    rows = list(s.scalars(select(Ledger).where(or_(Ledger.account_id.in_(ids), Ledger.to_account_id.in_(ids)))
                          .order_by(Ledger.date, Ledger.id)))
    by_id = {row.id: row for row in rows}
    reversed_by = {row.reversal_of: row for row in rows if row.reversal_of}
    deleted = deleted_ledger_ids(s)

    def between(row):
        return {row.account_id, row.to_account_id} == {source.id, target.id}

    moving, kept = [], []
    for row in rows:
        if row.date < cutoff or source.id not in (row.account_id, row.to_account_id) or row.id in carry_ids:
            continue
        if between(row):
            partner = by_id.get(row.reversal_of) if row.reversal_of else reversed_by.get(row.id)
            if partner is not None and between(partner):
                kept.append(row)
            else:
                blockers.append(_item('self_transfer', 'Перевод между старым и новым банком (операция № {id} от {date}) '
                                      'стал бы переводом на тот же счёт. Удалите его (администратор) до переноса.',
                                      id=row.id, date=_day(row.date)))
            continue
        moving.append(row)
    moving_ids = {row.id for row in moving}
    remaining = [row for row in rows if row.id not in moving_ids and source.id in (row.account_id, row.to_account_id)]
    carry = source.opening + sum(_effect(row, source.id) for row in remaining)
    target_refs = {row.reference: row.id for row in rows if row.account_id == target.id and row.id not in moving_ids}
    for row in moving:
        if row.account_id == source.id and row.reference in target_refs:
            blockers.append(_item('reference_collision', 'На новом банке уже есть операция с документом «{reference}» '
                                  '(операция № {id}). Похоже на повторную загрузку: проверьте выписки нового банка.',
                                  reference=row.reference, id=target_refs[row.reference]))

    # ---- выписки
    batches = list(s.scalars(select(BankStatementBatch).where(BankStatementBatch.account_id.in_(ids))
                             .order_by(BankStatementBatch.period_from, BankStatementBatch.id)))
    lines_by_batch = defaultdict(list)
    for line in _load(s, BankStatementLine, BankStatementLine.batch_id, [b.id for b in batches]):
        lines_by_batch[line.batch_id].append(line)
    for lines in lines_by_batch.values():
        lines.sort(key=lambda line: (line.line, line.id))
    moved_batches, staying, source_other = [], [], []
    # 2.41.3: черновики старого банка с номером счёта подтверждённых выписок нового банка, доходящие до даты переноса, —
    # копии выписки нового банка. По отметке перенос удаляет их (как администратор: без операций), иначе они держат перенос.
    copy_numbers = {b.account_number for b in batches if b.account_id == target.id and b.status == 'committed'}
    copies, drafts_to_delete = [], []
    for batch in batches:
        if batch.account_id != source.id:
            continue
        period = dict(id=batch.id, start=_day(batch.period_from), end=_day(batch.period_to), cutoff=_day(cutoff))
        if batch.status == 'preview':
            if (batch.period_to >= cutoff and batch.account_number in copy_numbers
                    and not any(line.status in CREATED_BANK_STATUSES and line.ledger_id for line in lines_by_batch[batch.id])):
                copies.append(batch)
                if data.delete_source_drafts:
                    drafts_to_delete.append(batch)
                    continue
            source_other.append(batch)
            if batch.period_to >= cutoff:
                blockers.append(_item('draft_after_cutoff', 'Черновик выписки № {id} за {start} — {end} заходит на дату '
                                      'переноса. Подтвердите или удалите черновик.', **period))
        elif batch.period_from >= cutoff:
            moved_batches.append(batch)
        elif batch.period_to >= cutoff:
            source_other.append(batch)
            if batch.status == 'committed':
                blockers.append(_item('straddle', 'Выписка № {id} за {start} — {end} пересекает дату переноса {cutoff}. '
                                      'Её удаляет администратор; затем загрузите файлы до и после этой даты отдельно.',
                                      **period))
            else:
                warnings.append(_item('deleted_straddle', 'Удалённая выписка № {id} пересекает дату переноса и остаётся '
                                      'на старом банке.', id=batch.id))
        else:
            staying.append(batch)
    target_batches = [b for b in batches if b.account_id == target.id]
    target_files = {b.sha256: b.id for b in target_batches if b.status == 'committed'}
    for batch in moved_batches:
        if batch.status == 'committed' and batch.sha256 in target_files:
            blockers.append(_item('same_file', 'Файл выписки № {id} уже загружен на новый банк (выписка № {other}).',
                                  id=batch.id, other=target_files[batch.sha256]))

    def link_problem(line, batch, ledger_id):
        return _item('cross_link', 'Строка {line} выписки № {batch} связана с операцией № {ledger} по другую сторону даты '
                     'переноса. Сначала исправьте эту связь.', line=line.line, batch=batch.id, ledger=ledger_id)

    for batch in moved_batches:
        for line in lines_by_batch[batch.id]:
            if line.ledger_id is not None and line.ledger_id not in moving_ids:
                blockers.append(link_problem(line, batch, line.ledger_id))
            funding = funding_binding(line)
            # 2.42.0: a line group names all its operations only in its metadata.
            for ledger_id in [*(funding or {}).get('ledger_ids', []), *(group_binding(line) or {}).get('ledger_ids', [])]:
                if ledger_id not in moving_ids:
                    blockers.append(link_problem(line, batch, ledger_id))
    for batch in staying + source_other:
        for line in lines_by_batch[batch.id]:
            linked = [line.ledger_id] if line.ledger_id is not None else []
            linked += (funding_binding(line) or {}).get('ledger_ids', [])
            linked += [key for key in (group_binding(line) or {}).get('ledger_ids', []) if key not in linked]
            for ledger_id in linked:
                if ledger_id in moving_ids:
                    blockers.append(link_problem(line, batch, ledger_id))

    # ---- документы, которые следуют за своими деньгами
    covered, follow_fundings, follow_docs = set(), [], []

    def legs_on_source(values):
        return {value for value in values if value and value in by_id
                and source.id in (by_id[value].account_id, by_id[value].to_account_id)}

    def split(document, number):
        return _item('document_split', '{document} № {id} связан с операциями по обе стороны даты переноса. Сначала '
                     'завершите или отмените его.', document=document, id=number)

    unfunded = []
    for funding in s.scalars(select(CashFunding).where(CashFunding.bank_account_id == source.id)):
        legs = {value for value in (funding.transfer_ledger_id, funding.fee_ledger_id) if value}
        if legs & moving_ids and legs - moving_ids:
            blockers.append(split('Получение наличных', funding.id))
        elif legs & moving_ids:
            follow_fundings.append(funding)
            covered |= legs
        elif funding.state == 'unfunded':
            unfunded.append(funding)
    fx_rows = list(s.scalars(select(FxConversion).where(or_(FxConversion.from_account_id == source.id,
                                                            FxConversion.to_account_id == source.id))))
    legacy_rows = list(s.scalars(select(CurrencyConversion).where(or_(CurrencyConversion.source_account_id == source.id,
                                                                      CurrencyConversion.target_account_id == source.id))))

    def legacy_open(conversion):
        """Сумы прежней конвертации ещё на блочном счёте, а их возврат придёт на старый банк: перевод на блочный счёт был
        до даты переноса. План 2.37 без перевода денег не двигал (этапов блочного счёта больше нет) и перенос не держит;
        перевод с даты переноса переходит на новый банк вместе с конвертацией."""
        from .treasury import conversion_leftover
        if (conversion.source_account_id != source.id or conversion.state not in ('blocked', 'credited')
                or conversion.return_ledger_id is not None):
            return False
        block = by_id.get(conversion.block_ledger_id) if conversion.block_ledger_id else None
        if block is not None and block.date >= cutoff:
            return False
        return conversion_leftover(conversion, block) > 0

    for document, name, legs_of, fields in (
            *((fx, 'Конвертация', (fx.sell_ledger_id, fx.fee_ledger_id, fx.buy_ledger_id), ('from_account_id', 'to_account_id'))
              for fx in fx_rows),
            *((c, 'Прежняя конвертация', (c.block_ledger_id, c.sell_ledger_id, c.buy_ledger_id, c.fee_ledger_id, c.return_ledger_id),
               ('source_account_id', 'target_account_id')) for c in legacy_rows)):
        legs = legs_on_source(legs_of)
        if name == 'Прежняя конвертация' and legacy_open(document):
            blockers.append(_item('legacy_unfinished', 'Прежняя конвертация № {id} не завершена. Завершите или отмените её до '
                                  'переноса.', id=document.id))
        elif legs & moving_ids and legs - moving_ids:
            blockers.append(split(name, document.id))
        elif legs & moving_ids:
            follow_docs.append((document, [field for field in fields if getattr(document, field) == source.id]))
            covered |= legs
    protected = protected_ledger_ids(s)
    for row in moving:
        if row.id in protected and row.id not in covered:
            blockers.append(split('Документ операции', row.id))
    paid = [r for r in _load(s, PaymentRequest, PaymentRequest.id, [row.request_id for row in moving if row.request_id])
            if r.account_id == source.id]
    receipts = [r for r in _load(s, Receipt, Receipt.id, [row.receipt_id for row in moving if row.receipt_id])
                if r.account_id == source.id]

    # ---- непроведённые строки старых выписок
    ready_staying = [b for b in staying if b.status == 'committed' and b.source_ready]
    old_pending = _pending(s, [(ready_staying, source, source.opening_date)], lines_by_batch)
    elsewhere = _other_bank_requests(s, source, [line for line, _ in old_pending if line.direction == 'out'])
    for line, batch in old_pending:
        if line.direction != 'out':
            continue
        pending = dict(batch=batch.id, start=_day(batch.period_from), end=_day(batch.period_to), amount=money(line.amount),
                       currency=source.currency, date=_day(line.date))
        # «Закрыть оплаченные» and the move cannot close a debit of a request that already sits on another bank.
        shown = [r for r in elsewhere.get(line.id, []) if can_view_request(s, user, r)]
        if shown:
            blockers.append(_item('old_pending_request', 'В выписке старого банка № {batch} за {start} — {end} не учтено '
                                  'списание {amount} {currency} от {date} по заявке {number}, которая уже на другом банке. '
                                  'Перенос операций его не закроет: финансовый директор возвращает заявку на старый банк '
                                  'и сопоставляет её там.', number=', '.join(f'CF-{r.id:05d}' for r in shown), **pending))
        elif line.id in elsewhere:
            blockers.append(_item('old_pending_other_bank', 'В выписке старого банка № {batch} за {start} — {end} не учтено '
                                  'списание {amount} {currency} от {date}, похожее на оплату заявки другого банка компании. '
                                  'Перенос операций его не закроет: финансовый директор возвращает заявку на старый банк '
                                  'и сопоставляет её там.', **pending))
        else:
            blockers.append(_item('old_pending_debits', 'В выписке старого банка № {batch} за {start} — {end} не учтено '
                                  'списание {amount} {currency} от {date}. Закройте его до переноса: «Закрыть оплаченные '
                                  'по выпискам», сопоставление или распределение.', **pending))
    credits = [line for line, _ in old_pending if line.direction == 'in']
    if credits and keep:
        warnings.append(_item('pending_credits_keep', 'В выписках старого банка до {cutoff} не учтены поступления: {count} на '
                              '{amount} {currency}. Без переноса остатка их деньги остаются на старом банке.',
                              cutoff=_day(cutoff), count=len(credits), amount=money(sum(line.amount for line in credits)),
                              currency=source.currency))
    elif credits:
        warnings.append(_item('pending_credits', 'В выписках старого банка до {cutoff} не учтены поступления: {count} на '
                              '{amount} {currency}. После их проведения повторите перенос.', cutoff=_day(cutoff),
                              count=len(credits), amount=money(sum(line.amount for line in credits)), currency=source.currency))

    # ---- дата и сумма переноса остатка
    if keep:
        # 2.41.2: остаток остаётся на старом банке — правила даты переноса остатка не нужны, граница — дата переноса.
        carry_date, rule = cutoff, 'stays'
    elif runs:
        carry_date, rule = date.fromisoformat(runs[0]['carry_date']), 'repeat'
    elif any(b.status == 'committed' and b.source_ready and b.period_from == cutoff for b in moved_batches):
        carry_date, rule = cutoff - timedelta(days=1), 'batch_starts_on_cutoff'
    else:
        carry_date, rule = cutoff, 'keeps_october'
    if carry < 0 and not keep:
        blockers.append(_item('negative_carry', 'Остаток старого банка на конец {date} отрицательный: {amount} {currency}. '
                              'Перенос невозможен.', date=_day(cutoff - timedelta(days=1)), amount=money(carry),
                              currency=source.currency))
    if keep and target.opening_date > carry_date:
        blockers.append(_item('target_opening_keep', 'Учёт нового банка начат {opening}, а операции переносятся с {date}. '
                              'Перенесите дату начала учёта «{target}» в «Банк и касса» (директор или финансовый директор).',
                              opening=_day(target.opening_date), date=_day(carry_date), target=target.name))
    elif target.opening_date > carry_date:
        blockers.append(_item('target_opening_date', 'Учёт нового банка начат {opening}, а остаток переносится на {date}. '
                              'Перенесите дату начала учёта «{target}» в «Банк и касса» (директор или финансовый директор).',
                              opening=_day(target.opening_date), date=_day(carry_date), target=target.name))

    # ---- 2.41.3: выписки нового банка с даты переноса, начальный остаток и черновики-копии
    new_statements = sorted([b for b in batches if b.status == 'committed' and b.source_ready and b.period_to >= cutoff
                             and (b.account_id == target.id or b in moved_batches)],
                            key=lambda b: (b.period_from, b.id))
    day = cutoff
    for batch in new_statements:
        if batch.period_from > day:
            break
        day = max(day, batch.period_to + timedelta(days=1))
    covered = bool(new_statements) and day > check_date
    alignment = _opening_alignment(plan_rows=rows, batches=batches, moved_batches=moved_batches, source=source,
                                   target=target, cutoff=cutoff, keep=keep, carry=carry, carry_date=carry_date)
    if data.align_target_opening and alignment['problem']:
        blockers.append(alignment['problem'])
    options = {
        'link_statement': {'available': bool(new_statements), 'default': covered,
                           'statement_ids': [b.id for b in new_statements]},
        # The refusal itself (code, template, parameters) so the form can say why the opening cannot be aligned.
        'align_target_opening': {key: value for key, value in alignment.items() if key not in ('problem', 'after_cents')}
                                | {'problem': alignment['problem']['code'] if alignment['problem'] else None,
                                   'problem_item': alignment['problem']},
        'delete_source_drafts': {'available': bool(copies), 'count': len(copies),
                                 'drafts': [{'id': b.id, 'filename': b.filename, 'period_from': str(b.period_from),
                                             'period_to': str(b.period_to), 'lines': len(lines_by_batch[b.id])}
                                            for b in copies]},
    }

    # ---- 2.42.0: связи, которые человек сверил сам
    confirmed, problems = _confirmed(s, data, source, target, cutoff, rows, moving, batches, lines_by_batch)
    blockers += problems

    # ---- заявки и прочее, что остаётся на месте
    approved = list(s.scalars(select(PaymentRequest).where(PaymentRequest.account_id == source.id,
        PaymentRequest.status == 'approved').order_by(PaymentRequest.due_date, PaymentRequest.id)))
    hidden = [r for r in approved if not can_view_request(s, user, r)]
    if hidden:
        blockers.append(_item('hidden_requests', 'На старом банке есть утверждённые заявки, которые вам не видны: {count}. '
                              'Перенос проводит сотрудник, который видит все заявки.', count=len(hidden)))
    others = list(s.scalars(select(PaymentRequest).where(PaymentRequest.account_id == source.id,
        PaymentRequest.status.in_(('draft', 'pending', 'returned'))).order_by(PaymentRequest.id)))
    if others:
        warnings.append(_item('open_requests', 'На старом банке остались черновики, заявки на согласовании или на доработке: '
                              '{count}. Их счёт не меняется.', [f'CF-{r.id:05d}' for r in others if can_view_request(s, user, r)],
                              count=len(others)))
    expected = list(s.scalars(select(Receipt.id).where(Receipt.account_id == source.id, Receipt.status == 'expected')))
    if expected:
        warnings.append(_item('expected_receipts', 'На старом банке ожидаются поступления: {count}. Их счёт не меняется.',
                              count=len(expected)))
    if unfunded:
        warnings.append(_item('unfunded_fundings', 'Получение наличных через старый банк ещё не проведено: {count}. Его счёт '
                              'не меняется.', count=len(unfunded)))
    plans = list(s.scalars(select(RequestFxPlan.id).where(RequestFxPlan.from_account_id == source.id)))
    if plans:
        warnings.append(_item('fx_plans', 'Заявки, переведённые в валюту со счёта старого банка: {count}. Их сумовой счёт '
                              'не меняется.', count=len(plans)))
    # Повторная проверка: то, что прежние переносы этой пары уже переложили на новый банк, — не его собственные операции.
    earlier_rows, earlier_batches = _earlier_moved(s, source, target) if runs else (set(), set())
    own = [row for row in rows if row.date >= carry_date and target.id in (row.account_id, row.to_account_id)
           and row.id not in carry_ids and row.id not in earlier_rows and not between(row)]
    if own:
        warnings.append(_item('target_rows', 'На новом банке уже есть операции с {date}: {count}. Проверьте, что они не '
                              'повторяют операции старого банка.', date=_day(carry_date), count=len(own)))
    own_batches = [b for b in target_batches if b.status == 'committed' and b.period_to >= carry_date
                   and b.id not in earlier_batches]
    if own_batches:
        warnings.append(_item('target_batches', 'На новом банке уже есть подтверждённые выписки с {date}: {count}.',
                              date=_day(carry_date), count=len(own_batches)))

    # ---- остатки до переноса
    flows_before = _flows_of(((row.account_id, row.to_account_id, row.kind, row.amount, row.date) for row in rows), ids)
    for account in (source, target):
        for day, value in sorted(_running(account, flows_before[account.id], flows_before[account.id].keys()).items())[:3]:
            warnings.append(_item('negative_days', 'Остаток «{account}» уже отрицательный на {date}: {amount} {currency}.',
                                  account=account.name, date=_day(day), amount=money(value), currency=account.currency))
    as_of = max([today(), target.opening_date, *(r.due_date for r in approved)])
    funds_before = funds_state(s, target, as_of)

    # ---- номера банковских счетов, переходящие на новый банк
    committed_source = [b for b in batches if b.account_id == source.id and b.status == 'committed']
    numbers = sorted({b.account_number for b in committed_source} | set((record or {}).get('account_numbers') or []))
    moved_numbers = sorted({b.account_number for b in moved_batches if b.status == 'committed'})
    staying_numbers = {b.account_number for b in staying if b.status == 'committed'}

    # ---- подпись предпросмотра
    markers = sorted(s.scalars(select(Setting.key).where(or_(Setting.key.like(f'bsu:{cid}:{source.id}:%'),
                                                             Setting.key.like(f'bsu:{cid}:{target.id}:%')))))
    docs = sorted([[type(doc).__name__, doc.id, doc.version] for doc in
                   [*approved, *paid, *receipts, *follow_fundings, *(doc for doc, _ in follow_docs)]])
    snapshot = {
        'user': user.id, 'company': cid, 'policy': POLICY,
        'input': [source.id, target.id, str(cutoff), str(check_date), bank, bool(data.accept_old_statement_breaks), keep,
                  bool(data.link_statement), bool(data.align_target_opening), bool(data.delete_source_drafts),
                  [[link.ledger_ids, link.line_ids, link.fix_amount] for link in data.links]],
        'carry': [str(carry_date), carry],
        'accounts': [[a.id, a.opening, str(a.opening_date), a.archived, a.allow_overdraft] for a in (source, target)],
        'ledger': [[row.id, _ledger_edit_token(row)] for row in rows if row.date >= carry_date - timedelta(days=1)],
        'batches': [[b.id, b.account_id, b.status, str(b.period_from), str(b.period_to), b.sha256, len(lines_by_batch[b.id]),
                     _digest([[line.id, line.account_id, line.status, line.ledger_id, line.request_id]
                              for line in lines_by_batch[b.id]])] for b in batches],
        'documents': docs, 'markers': markers, 'deleted': _digest(sorted(deleted)),
        'record': record_row.value if record_row is not None else None,
    }
    seal = _digest(snapshot)
    token = _sign(seal)
    nothing = not moving and not moved_batches and not approved and (keep or carry == 0)
    by_kind = defaultdict(int)
    for row in moving:
        by_kind[row.kind] += 1
    unclassified = set(s.scalars(select(Category.id).where(Category.activity == 'unclassified')))
    view = {
        'from_account': {**_account_json(source), 'opening': money(source.opening), 'opening_date': str(source.opening_date)},
        'to_account': {**_account_json(target), 'opening': money(target.opening), 'opening_date': str(target.opening_date)},
        'cutoff': str(cutoff), 'check_date': str(check_date),
        'carry': {'date': str(carry_date), 'amount': money(carry), 'rule': rule if carry else 'none'},
        'keep_balance': keep,
        # 2.41.2: остаток старого банка, который остаётся на нём (только без переноса остатка).
        'balance_stays': _item('balance_stays', 'Остаток старого банка на конец {date} — {amount} {currency} — остаётся на '
                               '«{account}»: перенос остатка не проводится, с даты переноса старый банк показывает этот же '
                               'остаток.', date=_day(cutoff - timedelta(days=1)), amount=money(carry),
                               currency=source.currency, account=source.name) if keep else None,
        'repeat': {'runs': len(runs)} if runs else None,
        # 2.41.3: отметки формы, которые здесь применимы, и их итоги до проверки.
        'options': options, 'link_statement': bool(data.link_statement),
        # 2.42.0: подтверждённые человеком связи, как их поняла проверка.
        'confirmed_links': _confirmed_view(confirmed),
        'align_target_opening': bool(data.align_target_opening), 'delete_source_drafts': bool(data.delete_source_drafts),
        'moves': {
            'ledger': {'count': len(moving), 'by_kind': dict(by_kind),
                       'unallocated_debits': sum(1 for row in moving if row.kind == 'out' and row.category_id in unclassified),
                       'reversed_pairs': sum(1 for row in moving if row.reversal_of),
                       'deleted_pairs': len([row for row in moving if row.id in deleted]) // 2,
                       'first_date': str(moving[0].date) if moving else None,
                       'last_date': str(moving[-1].date) if moving else None},
            # Все выписки с даты переноса, как и в ответе подтверждения: и удалённые, и с несходящимися итогами файла.
            'statements': len(moved_batches),
            'paid_requests': [{'id': r.id, 'number': f'CF-{r.id:05d}', 'amount': money(r.amount), 'status': r.status}
                              for r in paid if can_view_request(s, user, r)],
            'receipts': [{'id': r.id, 'counterparty': r.counterparty, 'amount': money(r.amount)} for r in receipts],
            'cash_fundings': [f.id for f in follow_fundings],
            'conversions': [{'kind': type(doc).__name__, 'id': doc.id} for doc, _ in follow_docs],
        },
        'kept_in_place': [{'id': row.id, 'date': str(row.date), 'amount': money(row.amount), 'reference': row.reference}
                          for row in kept],
        'binding': {'numbers': numbers, 'moved_numbers': moved_numbers,
                    'handover_numbers': sorted(set(moved_numbers) & staying_numbers)},
        'funds_before': _funds_json(funds_before) if funds_before else None,
    }
    return {'source': source, 'target': target, 'data': data, 'bank': bank, 'cutoff': cutoff, 'check_date': check_date,
            'keep': keep,
            'record_row': record_row, 'record': record, 'runs': runs, 'carry_ids': carry_ids,
            'rows': rows, 'moving': moving, 'kept': kept, 'carry': carry, 'carry_date': carry_date,
            'batches': batches, 'lines': lines_by_batch, 'moved_batches': moved_batches, 'staying': staying,
            'paid': paid, 'receipts': receipts, 'follow_fundings': follow_fundings, 'follow_docs': follow_docs,
            'approved': approved, 'numbers': numbers, 'moved_numbers': moved_numbers, 'flows_before': flows_before,
            'as_of': as_of, 'funds_before': funds_before, 'blockers': blockers, 'warnings': warnings,
            'token': token, 'seal': seal, 'nothing': nothing, 'view': view, 'references': references, 'old_pending': old_pending,
            'owner_inn': next((b.owner_inn for b in committed_source if b.owner_inn), ''),
            'alignment': alignment, 'drafts_to_delete': drafts_to_delete, 'options': options,
            'target_opening': target.opening, 'confirmed': confirmed}


def _structural(plan):
    return any(item['code'] in STRUCTURAL for item in plan['blockers'])


def _compare_set(plan):
    """Committed, source-ready statements whose balances the move changes: the refresh_batches scope after the move."""
    source, target, since = plan['source'], plan['target'], plan['carry_date']
    moved = {b.id for b in plan['moved_batches']}
    result = []
    for batch in plan['batches']:
        if batch.status != 'committed' or not batch.source_ready or batch.period_to < since:
            continue
        if batch.account_id == target.id or batch.id in moved:
            result.append((batch, target))
        elif batch.account_id == source.id:
            result.append((batch, source))
    return result


def _before_reconciliation(s, plan):
    from .bank_statement_api import _line_data, _posting_summary
    journal = _Journal((plan['source'], plan['target']), plan['flows_before'])
    result = {}
    for batch, _ in _compare_set(plan):
        account = plan['source'] if batch.account_id == plan['source'].id else plan['target']
        lines = plan['lines'][batch.id]
        summary = _posting_summary(s, batch, lines, account, [_line_data(line) for line in lines], scope='result',
                                   balances=journal)
        result[batch.id] = _recon_tuple(batch, account, plan['flows_before'][account.id], summary)
    return result


def _carry_reference(s, source, target, day):
    base = f'MOVE-{source.id}-{target.id}-{day:%Y%m%d}'
    used = set(s.scalars(select(Ledger.reference).where(Ledger.account_id.in_((source.id, target.id)),
                                                        Ledger.reference.like(base + '%'))))
    reference, suffix = base, 0
    while reference in used:
        suffix += 1
        reference = f'{base}-{suffix}'
    return reference


# ---------------------------------------------------------------- 2.41.3: черновики, остаток и связь с выпиской

def _delete_drafts(s, user, plan, reason):
    """Copies of the new bank's statement uploaded as drafts on the old card: marked deleted the way the administrator
    deletes a draft (no ledger effect, the marker of a draft never exists but is cleared all the same)."""
    source, target, cutoff = plan['source'], plan['target'], plan['cutoff']
    result = []
    for batch in plan['drafts_to_delete']:
        lines = plan['lines'][batch.id]
        marker = s.get(Setting, f'bsu:{batch.company_id}:{batch.account_id}:{batch.id}')
        if marker is not None:
            s.delete(marker)
        batch.status = 'deleted'
        log(s, user, DRAFT_ACTION, 'bank_statement', batch.id, json.dumps({
            'reason': reason, 'removed_ledger_ids': [], 'preserved_linked': sum(1 for line in lines if line.ledger_id),
            'bank_move': {'from': source.id, 'to': target.id, 'cutoff': str(cutoff), 'copy_of_number': batch.account_number}},
            ensure_ascii=False))
        result.append({'id': batch.id, 'filename': batch.filename, 'period_from': str(batch.period_from),
                       'period_to': str(batch.period_to), 'lines': len(lines)})
    return result


def _align_opening(s, user, plan, reason):
    """The new card's opening so that its day-start balance on the cutoff equals the bank opening of its first statement
    from the cutoff (the new card has no ledger rows before the cutoff; a carry dated before it is counted). The opening
    date is kept; reservations are shown in the funds, not enforced. The move checks the day-start balance afterwards."""
    alignment, target, cutoff = plan['alignment'], plan['target'], plan['cutoff']
    if alignment['problem'] or alignment['after_cents'] is None or alignment['after_cents'] == target.opening:
        return None
    statement = next(b for b in plan['batches'] if b.id == alignment['statement_id'])
    before, after = target.opening, alignment['after_cents']

    def snapshot():
        return {'name': target.name, 'kind': target.kind, 'currency': target.currency, 'company_id': target.company_id,
                'opening': money(target.opening), 'opening_date': str(target.opening_date),
                'allow_overdraft': target.allow_overdraft}
    was = snapshot()
    target.opening = after
    log(s, user, OPENING_ACTION, 'account', target.id, json.dumps({
        'before': was, 'after': snapshot(), 'reason': reason,
        'bank_move': {'from': plan['source'].id, 'to': target.id, 'cutoff': str(cutoff), 'statement_id': statement.id,
                      'statement_opening': money(statement.opening)}}, ensure_ascii=False))
    return {'account_id': target.id, 'account': target.name, 'before': money(before), 'after': money(after),
            'statement_id': statement.id, 'statement_date': str(statement.period_from),
            'statement_opening': money(statement.opening)}


def _post_new_statements(s, user, plan, reason):
    """Once the new card's opening matches its statement, its committed statements from the cutoff are checked again by
    the import rules, as «Повторная проверка выписки» without request payments (those are closed by «Закрыть оплаченные
    по выпискам»): what the import could not post because the opening differed is posted now, all or nothing per
    statement. It runs before the manual operations leave the old card, so the lines repeating them stay on review
    (2.41.3) and are linked after the move.

    Returns (per statement: what was posted, by kind, with amounts; the digest of every evaluated line). The digest is
    part of the signed check: the evaluation reads receipts, category rules and other cards that the plan does not."""
    from .bank_statement_api import (FINAL_POSTING_STATUSES, LINK_POSTING_STATUSES, NEW_POSTING_STATUSES,
                                     _apply_reconciled, _evaluated, _fee_category, _fee_setting_key)
    target, cutoff = plan['target'], plan['cutoff']
    # 2.42.0: lines a person linked to moved operations are linked after the move, never posted here.
    held = {line.id: 'Строка связана человеком с операцией старого банка: она связывается переносом, не проводится.'
            for group in plan['confirmed'] for line, _ in group['lines']}
    try:
        setting = s.get(Setting, _fee_setting_key(s))
        fee_id = int(setting.value) if setting else None
        _fee_category(s, fee_id)
    except (ValueError, HTTPException):
        fee_id = None
    s.flush()
    result, sealed = [], []
    for batch in sorted((b for b in plan['batches'] if b.account_id == target.id and b.status == 'committed'
                         and b.source_ready and b.period_to >= cutoff), key=lambda b: (b.period_from, b.id)):
        lines = plan['lines'][batch.id]
        evaluated = _evaluated(s, batch, lines, target, user, fee_id, held=held)
        sealed.append([batch.id, evaluated['category_rules_revision'], evaluated['category_snapshot'],
                       evaluated['posting_summary']['partial_allowed'],
                       [[row['id'], row['status'], row.get('posting_state'), row.get('category_id'), row.get('category_source'),
                         row.get('receipt_id'), row.get('ledger_id'), row.get('request_id'), row.get('attach_receipt')]
                        for row in evaluated['rows']]])
        if not evaluated['posting_summary']['partial_allowed'] or not any(
                row['status'] in NEW_POSTING_STATUSES | LINK_POSTING_STATUSES for row in evaluated['rows']):
            continue
        before = {line.id: (line.status, line.ledger_id) for line in lines}
        _apply_reconciled(s, batch, lines, target, user, fee_id, evaluated, pay_requests=False)
        s.flush()
        changed = [line for line in lines if before[line.id] != (line.status, line.ledger_id)
                   and line.status in FINAL_POSTING_STATUSES]
        if not changed:
            continue
        created = [line for line in changed if line.status in CREATED_BANK_STATUSES]
        log(s, user, 'Повторно проверена банковская выписка', 'bank_statement', batch.id, json.dumps({
            'statuses': dict(Counter(line.status for line in lines)), 'reason': reason,
            'posted_line_ids': sorted(line.id for line in created),
            'bank_move': {'from': plan['source'].id, 'to': target.id, 'cutoff': str(cutoff)}}, ensure_ascii=False))
        kinds = Counter(line.status for line in created)
        result.append({'batch_id': batch.id, 'period_from': str(batch.period_from), 'period_to': str(batch.period_to),
                       'posted': len(created), 'linked': len(changed) - len(created),
                       'debits': sum(1 for line in created if line.direction == 'out'),
                       'credits': sum(1 for line in created if line.direction == 'in'),
                       'incomes': kinds['auto_income_posted'], 'expenses': kinds['auto_outgoing_posted'],
                       'fees': kinds['auto_fee_posted'], 'interest': kinds['auto_interest_posted'],
                       'credit_amount': money(sum(line.amount for line in created if line.direction == 'in')),
                       'debit_amount': money(sum(line.amount for line in created if line.direction == 'out'))})
    return result, _digest(sealed)


def _statement_states(s, account_ids, since):
    """{batch id: (batch, account, reconciliation)} of the committed statements of these accounts ending on or after
    `since`: the refresh_batches scope, read before a change."""
    from .bank_statement_api import _line_data, _posting_summary
    flows = _flows(s, list(account_ids))
    result = {}
    for batch in s.scalars(select(BankStatementBatch).where(
            BankStatementBatch.status == 'committed', BankStatementBatch.source_ready.is_(True),
            BankStatementBatch.account_id.in_(list(account_ids)), BankStatementBatch.period_to >= since)):
        account = get(s, Account, batch.account_id)
        lines = list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id == batch.id)))
        summary = _posting_summary(s, batch, lines, account, [_line_data(line) for line in lines], scope='result')
        result[batch.id] = (batch, account, _recon_tuple(batch, account, flows[account.id], summary))
    return result


def _check_counterparts(s, user, redated, before, since, fail):
    """A transfer that takes the bank date moves money on its other account too (cash, another card or bank). That
    account gets the checks of the two cards of the move: no new or deeper negative day (validate_running_balance
    semantics), its reservations, and no committed statement of it stops reconciling (its markers are refreshed).
    `redated` lists (row, old date, new date, other account id); `before` is _statement_states before the change."""
    from .bank_statement_guard import refresh_batches
    by_account = defaultdict(list)
    for row, old, new, account_id in redated:
        by_account[account_id].append((row, old, new))
    accounts = {account.id: account for account in _load(s, Account, Account.id, list(by_account))}
    flows = _flows(s, list(by_account))
    for account_id, items in sorted(by_account.items()):
        account, after = accounts[account_id], flows[account_id]
        was_flows = defaultdict(int, after)
        for row, old, new in items:
            effect = _effect(row, account_id)
            was_flows[old] += effect
            was_flows[new] -= effect
        days = set(after) | set(was_flows)
        was, now_negative = _running(account, was_flows, days), _running(account, after, days)
        for day, value in sorted(now_negative.items()):
            if day not in was or value < was[day]:
                fail(_item('running_balance', 'После переноса остаток «{account}» на {date} станет отрицательным: {amount} '
                           '{currency}.', [row.id for row, _, _ in items], account=account.name, date=_day(day),
                           amount=money(value), currency=account.currency))
                break
        try:
            enforce_reservations_after_correction(s, account)
        except HTTPException as exc:
            fail(_item('reservations', str(exc.detail)))
    statements = []
    for batch_id, summary in refresh_batches(s, user, set(by_account), since).items():
        batch, account, was = before.get(batch_id) or (s.get(BankStatementBatch, batch_id), None, None)
        account = account or accounts[batch.account_id]
        after = _recon_tuple(batch, account, flows[account.id], summary)
        statements.append({'id': batch.id, 'filename': batch.filename, 'period_from': str(batch.period_from),
                           'period_to': str(batch.period_to), 'status': batch.status, 'account_id': account.id,
                           'account_number': batch.account_number, 'lines': None, 'moved': False, 'before': was,
                           'after': after, 'acknowledged': False, 'counterpart': True})
        if was is not None and any(was[key] and not after[key]
                                   for key in ('opening_matches', 'closing_matches', 'partial_allowed', 'complete')):
            fail(_item('reconciliation', 'После переноса выписка № {id} за {start} — {end} перестанет сходиться с учётом.',
                       id=batch.id, start=_day(batch.period_from), end=_day(batch.period_to)))
    return statements


def _link_kind(row, target):
    """(kind, side of the new card) of a moved row: the bank line it repeats has this direction."""
    if row.kind in ('in', 'out'):
        return (row.kind, row.kind) if row.account_id == target.id else (None, None)
    if row.kind == 'transfer':
        if row.account_id == target.id:
            return 'transfer', 'out'
        if row.to_account_id == target.id:
            return 'transfer', 'in'
    return None, None


def _release_lines(s, user, batches, lines_by_batch, target, manual_lines, loose):
    """Lines of the new card's statements kept on review only because they repeated a manual row of another card that
    is now on this card and linked to another line (the guard of 2.41.3 no longer holds them): their reason says so —
    «Повторная проверка выписки» posts them; nothing is posted here. A line still held by a row of another card keeps
    its reason; a line a moved row may still repeat (`loose`: direction, amount and date of the moved rows left without
    a line) stays for a person."""
    from .bank_statement_other_card import RELEASED, WINDOW, is_hold_reason, manual_elsewhere
    result = []

    def repeats_loose(line):
        return any(side == line.direction and amount == line.amount and abs((day - line.date).days) <= WINDOW
                   for side, amount, day in loose)
    for batch in batches:
        waiting = [line for line in lines_by_batch[batch.id] if line.status in ('review', 'reviewed') and line.amount > 0
                   and line.ledger_id is None and line.request_id is None and line.include_in_daily and not line.uncertain]
        held = [line for line in waiting if line.status == 'review' and is_hold_reason(line.reason)
                and line.id not in manual_lines and not repeats_loose(line)]
        if not held:
            continue
        still = manual_elsewhere(s, target, waiting, user, owner_inn=batch.owner_inn)
        for line in held:
            if line.id in still:
                continue
            line.reason = RELEASED
            result.append({'line_id': line.id, 'batch_id': batch.id, 'line': line.line, 'date': str(line.date),
                           'direction': line.direction, 'amount': money(line.amount),
                           'document_number': line.document_number, 'counterparty': line.correspondent_name})
    return sorted(result, key=lambda item: (item['date'], item['line_id']))


def _apply_confirmed(s, user, plan, reason, fail):
    """2.42.0: link the groups a person confirmed. The operations take the bank date (a withdrawal leg, card or
    conversion operation keeps its day), a single operation may take the sum of its lines (`fix_amount`; the fee of a
    cash withdrawal changes the withdrawal with it), and every line points at the group's first operation and stores the
    whole group (app/bank_statement_line_group.py) unless it is one line for one operation. No operation is created."""
    from .requests_api import can_view_request
    source, target, cutoff = plan['source'], plan['target'], plan['cutoff']
    items, changed = [], 0
    statuses = {'in': ('income_matched', 'receipt'), 'transfer': ('manual_transfer_match', 'internal_transfer')}
    for group in plan['confirmed']:
        number, rows, lines, kind = group['number'], group['rows'], group['lines'], group['kind']
        # Step 0 of the move holds these lines; anything else that took them changes the check.
        taken = [line for line, _ in lines if line.ledger_id is not None or line.request_id is not None
                 or line.status not in ('review', 'reviewed')]
        if taken:
            fail(_item('confirmed_link', 'Подтверждённая связь {number}: {detail}', number=number,
                       detail=f'строка {", ".join(str(line.line) for line in taken)} уже проведена. Проверьте перенос заново.'))
            continue
        fix = group['fix']
        old_dates = {row.id: row.date for row in rows}
        if fix:
            row = rows[0]
            row.amount = fix['new']
            log(s, user, AMOUNT_ACTION, 'ledger', row.id, json.dumps({
                'old_amount': money(fix['old']), 'new_amount': money(fix['new']), 'currency': target.currency,
                'line_ids': [line.id for line, _ in lines], 'request_id': row.request_id, 'confirmed_link': number,
                'bank_move': {'from': source.id, 'to': target.id, 'cutoff': str(cutoff)}, 'reason': reason},
                ensure_ascii=False))
            if fix['funding_id']:
                funding = s.get(CashFunding, fix['funding_id'])
                before = {key: money(getattr(funding, key)) for key in ('gross_amount', 'fee_amount', 'net_amount')}
                before['fee_percent'] = funding.fee_percent
                funding.fee_amount = fix['new']
                funding.gross_amount = funding.net_amount + fix['new']
                # Shown on the card as before: a percent of the withdrawal, rounded; the amounts are the bank's.
                funding.fee_percent = str((Decimal(fix['new']) * 100 / Decimal(funding.gross_amount)).quantize(Decimal('0.01')))
                funding.version = (funding.version or 1) + 1
                after = {key: money(getattr(funding, key)) for key in ('gross_amount', 'fee_amount', 'net_amount')}
                after['fee_percent'] = funding.fee_percent
                log(s, user, FUNDING_FEE_ACTION, 'cash_funding', funding.id, json.dumps({
                    'before': before, 'after': after, 'fee_ledger_id': row.id,
                    'line_ids': [line.id for line, _ in lines], 'confirmed_link': number, 'reason': reason},
                    ensure_ascii=False))
        for row in rows:
            new = group['dates'][row.id]
            if row.date != new:
                log(s, user, LINK_DATE_ACTION, 'ledger', row.id, json.dumps({
                    'old_date': str(row.date), 'bank_date': str(new), 'line_ids': [line.id for line, _ in lines],
                    'confirmed_link': number, 'bank_move': {'from': source.id, 'to': target.id, 'cutoff': str(cutoff)},
                    'reason': reason}, ensure_ascii=False))
                row.date = new
                changed += 1
        anchor = min(rows, key=lambda row: row.id)
        grouped = len(rows) + len(lines) > 2 or any(row.date != line.date for row in rows for line, _ in lines)
        note = group_note([row.id for row in rows], [line.id for line, _ in lines], group['amount']) if grouped \
            else ('Перенос операций на другой банк: ' + reason)[:1000]
        for line, batch in lines:
            row = anchor if len(rows) > 1 else rows[0]
            if kind == 'out' and row.request_id:
                line.status, line.request_id, line.classification = 'manual_match', row.request_id, f'paid:{row.date}'
            elif kind == 'out':
                line.status = 'other_matched'
                line.classification = line.classification if line.classification not in ('', 'unresolved') else 'other'
            else:
                line.status, line.classification = statuses[kind]
            line.ledger_id, line.reason, line.review_note = row.id, '', note
            line.reviewed_by, line.reviewed_at = user.id, now()
            req = s.get(PaymentRequest, row.request_id) if row.request_id else None
            log(s, user, LINK_ACTION, 'bank_statement_line', line.id, json.dumps({
                'line_id': line.id, 'batch_id': batch.id, 'ledger_id': row.id, 'request_id': row.request_id,
                'amount': money(line.amount), 'currency': target.currency, 'bank_date': str(line.date),
                'document_number': line.document_number, 'bank_inn': line.correspondent_inn,
                'payee': line.correspondent_name, 'fingerprint': line.fingerprint, 'status': line.status, 'kind': kind,
                'basis': 'confirmed', 'confirmed_link': number,
                'group': {'ledger_ids': [item.id for item in rows], 'line_ids': [item.id for item, _ in lines],
                          'amount': money(group['amount'])} if grouped else None,
                'amount_fix': {'ledger_id': fix['ledger_id'], 'old': money(fix['old']), 'new': money(fix['new'])}
                if fix else None,
                'bank_move': {'from': source.id, 'to': target.id, 'cutoff': str(cutoff)}, 'reason': reason},
                ensure_ascii=False))
            items.append({'ledger_id': row.id, 'kind': kind, 'amount': money(line.amount),
                          'number': f'CF-{req.id:05d}' if req is not None and can_view_request(s, user, req) else None,
                          'reference': row.reference, 'old_date': str(old_dates[row.id]), 'new_date': str(row.date),
                          'line_id': line.id, 'old_amount': money(fix['old']) if fix else None,
                          'line': line.line, 'batch_id': batch.id, 'document_number': line.document_number,
                          'counterparty': line.correspondent_name, 'basis': 'confirmed', 'status': line.status,
                          'confirmed_link': number, 'group_ledger_ids': [item.id for item in rows] if grouped else None})
    s.flush()
    return items, changed


def _link_statement(s, user, plan, reason, fail):
    """Link every moved operation to the review line of a committed statement of the new card that it repeats.

    Candidates: the same direction and amount, the same INN when both sides have one (a transfer's INN is the
    company's own), at most 10 days apart, the CF number in the purpose naming no other request; operations of cash
    withdrawals and conversions only on the same day. One-to-one for all of them: a pair is linked only when each side
    is the other's single best candidate (CF number in the purpose, then the bank document number, then the same day,
    then the nearest day), repeatedly; anything with two equally good candidates stays for a person. A linked operation
    takes the bank date (within its month, not before the cutoff); the line takes the accounted status of the existing
    tools. Cash withdrawal groups are linked first by the existing rule. No ledger row is created."""
    from .bank_statement_cash_funding import CANDIDATE as FUNDING_CANDIDATE, classify_cash_funding, process_cash_funding
    from .bank_statement_incoming import opening_matches
    from .bank_statement_other_card import linked_ledger_sides, own_numbers
    from .bank_statement_request_number import request_numbers
    from .cash_funding import protected_ledger_ids
    from .requests_api import can_view_request
    source, target, cutoff = plan['source'], plan['target'], plan['cutoff']
    batches = [b for b in plan['batches'] if b.account_id == target.id and b.status == 'committed' and b.source_ready]
    s.flush()
    # 1. Cash withdrawal groups that moved with their operations: the existing exact rule and status.
    funding = []
    confirmed_lines = {line.id for group in plan['confirmed'] for line, _ in group['lines']}
    for batch in batches if plan['follow_fundings'] else ():
        # 2.42.0: the lines a person linked are linked by that link, not taken as a withdrawal here.
        lines = [line for line in plan['lines'][batch.id] if line.id not in confirmed_lines]
        opening_ok = opening_matches(s, batch, target)
        decisions = classify_cash_funding(s, batch, lines, target, user, opening_ok)
        if any(item['status'] == FUNDING_CANDIDATE for item in decisions.values()):
            process_cash_funding(s, batch, lines, target, user, opening_ok, decisions)
            funding += [line.id for line in lines if decisions.get(line.id, {}).get('status') == FUNDING_CANDIDATE]
    s.flush()
    # 2. 2.42.0: the links a person confirmed, before the automatic pairing (their rows and lines are taken).
    confirmed_items, confirmed_changed = _apply_confirmed(s, user, plan, reason, fail)
    confirmed_rows = {row.id for group in plan['confirmed'] for row in group['rows']}
    # 3. Every other moved operation.
    deleted = deleted_ledger_ids(s)
    reversed_ids = {row.reversal_of for row in plan['rows'] if row.reversal_of}
    moving = [row for row in plan['moving'] if row.reversal_of is None and row.id not in reversed_ids
              and row.id not in deleted and row.id not in confirmed_rows]
    linked = linked_ledger_sides(s, [row.id for row in moving])
    fixed = protected_ledger_ids(s)
    requests = {r.id: r for r in _load(s, PaymentRequest, PaymentRequest.id, [row.request_id for row in moving if row.request_id])}
    receipts = {r.id: r for r in _load(s, Receipt, Receipt.id, [row.receipt_id for row in moving if row.receipt_id])}
    numbers = own_numbers(s, target.company_id)
    taken = set(s.scalars(select(BankStatementLine.request_id).join(
        BankStatementBatch, BankStatementBatch.id == BankStatementLine.batch_id).where(
        BankStatementBatch.status == 'committed', BankStatementLine.request_id.in_(list(requests) or [0]),
        BankStatementLine.status.in_(('auto_paid', 'paid_match', 'manual_paid', 'manual_match', 'historical_request_paid')))))
    rows, unlinkable = {}, {}
    for row in moving:
        kind, side = _link_kind(row, target)
        if kind is None or (row.id, side) in linked:
            continue
        if kind == 'out' and row.request_id and (requests.get(row.request_id) is None
                                                  or requests[row.request_id].status != 'paid' or row.request_id in taken):
            unlinkable[row.id] = (row, kind, side)
            continue
        rows[row.id] = (row, kind, side)
    lines = {}
    for batch in batches:
        for line in plan['lines'][batch.id]:
            if (line.date >= cutoff and line.include_in_daily and not line.uncertain and line.amount > 0
                    and line.ledger_id is None and line.request_id is None
                    and (line.status == 'review' or (line.status == 'reviewed' and line.classification in
                                                     ('', 'unresolved', 'other', 'receipt', 'internal_transfer')))):
                lines[line.id] = (line, batch)
    by_amount = defaultdict(list)
    for line, batch in lines.values():
        by_amount[line.direction, line.amount].append((line, batch))
    pairs, back = defaultdict(dict), defaultdict(dict)

    def pinned(row, kind, side):
        """Cash withdrawals and conversions keep their day; so does a transfer whose other side a committed statement
        already accounts for (that bank's date is the row's date: another date would break that statement)."""
        return row.id in fixed or (kind == 'transfer' and (row.id, 'in' if side == 'out' else 'out') in linked)

    for row, kind, side in rows.values():
        pin = pinned(row, kind, side)
        for line, batch in by_amount.get((side, row.amount), []):
            gap = abs((line.date - row.date).days)
            if gap > LINK_WINDOW or (pin and gap):
                continue
            named = request_numbers(line.purpose)
            if named and named != {row.request_id}:
                continue
            classification = line.classification if line.status == 'reviewed' else ''
            if classification and classification not in {'out': ('unresolved', 'other'), 'in': ('unresolved', 'receipt'),
                                                          'transfer': ('unresolved', 'internal_transfer')}[kind]:
                continue
            if kind == 'transfer':
                own = (not line.correspondent_inn or line.correspondent_inn == batch.owner_inn
                       or line.correspondent_account in numbers)
                if not own:
                    continue
            else:
                inn = (requests[row.request_id].counterparty_inn if row.request_id
                       else receipts[row.receipt_id].inn if row.receipt_id and row.receipt_id in receipts else '') or ''
                # 2.42.0: a payment through the State Treasury names the payee only in its purpose.
                if inn and line.correspondent_inn and inn != line.correspondent_inn \
                        and not (kind == 'out' and treasury_repeats(line, inn, row.reference)):
                    continue
            score = (0 if named and named == {row.request_id} else 1,
                     0 if row.reference and row.reference.strip() == (line.document_number or '').strip() else 1, gap)
            pairs[row.id][line.id] = score
            back[line.id][row.id] = score
    # One-to-one, repeatedly: each side the other's single best remaining candidate.
    def best(options, still):
        remaining = {key: value for key, value in options.items() if key in still}
        if not remaining:
            return None
        top = min(remaining.values())
        winners = [key for key, value in remaining.items() if value == top]
        return winners[0] if len(winners) == 1 else None

    open_rows, open_lines, chosen = set(pairs), set(back), {}
    while True:
        found = []
        for row_id in sorted(open_rows):
            line_id = best(pairs[row_id], open_lines)
            if line_id is not None and best(back[line_id], open_rows) == row_id:
                found.append((row_id, line_id))
        if not found:
            break
        for row_id, line_id in found:
            chosen[row_id] = line_id
            open_rows.discard(row_id)
            open_lines.discard(line_id)
    statuses = {'in': ('income_matched', 'receipt'), 'transfer': ('manual_transfer_match', 'internal_transfer')}

    def other_month(old, new):
        return old != new and ((old.year, old.month) != (new.year, new.month) or new < cutoff)

    # A transfer that takes the bank date moves money on its other account too: that account's statements are read
    # before the change, for the checks after it.
    redated = []
    for row_id, line_id in chosen.items():
        row, kind, side = rows[row_id]
        line = lines[line_id][0]
        if kind == 'transfer' and row.date != line.date and not other_month(row.date, line.date):
            redated.append((row, row.date, line.date, row.to_account_id if side == 'out' else row.account_id))
    redated = [item for item in redated if item[3] not in (source.id, target.id)]
    since = min((min(old, new) for _, old, new, _ in redated), default=None)
    counter_before = _statement_states(s, {item[3] for item in redated}, since) if redated else {}
    items, changed, refused = [], 0, set()
    for row_id, line_id in sorted(chosen.items(), key=lambda pair: (lines[pair[1]][0].date, lines[pair[1]][0].line, pair[1])):
        row, kind, _ = rows[row_id]
        line, batch = lines[line_id]
        old = row.date
        if other_month(old, line.date):
            refused.add(row_id)
            fail(_item('link_month', 'Операция № {id} от {date} повторяет строку {line} выписки № {batch} от {bank_date}, '
                       'но дата банка в другом месяце: дату операции нужно исправить отдельно (администратор), затем '
                       'проверьте перенос заново.', [row.id], id=row.id, date=_day(old), line=line.line, batch=batch.id,
                       bank_date=_day(line.date)))
            continue
        req = requests.get(row.request_id) if row.request_id else None
        number = f'CF-{req.id:05d}' if req is not None and can_view_request(s, user, req) else None
        detail = {'line_id': line.id, 'batch_id': batch.id, 'request_id': row.request_id, 'ledger_id': row.id,
                  'amount': money(row.amount), 'currency': target.currency, 'old_date': str(old),
                  'bank_date': str(line.date), 'document_number': line.document_number, 'bank_inn': line.correspondent_inn,
                  'payee': line.correspondent_name, 'fingerprint': line.fingerprint,
                  'bank_move': {'from': source.id, 'to': target.id, 'cutoff': str(cutoff)}, 'reason': reason}
        if old != line.date:
            row.date = line.date
            changed += 1
            log(s, user, LINK_DATE_ACTION, 'ledger', row.id, json.dumps(detail, ensure_ascii=False))
        if kind == 'out' and row.request_id:
            line.status, line.request_id, line.classification = 'manual_match', row.request_id, f'paid:{row.date}'
        elif kind == 'out':
            line.status = 'other_matched'
            line.classification = line.classification if line.classification not in ('', 'unresolved') else 'other'
        else:
            line.status, line.classification = statuses[kind]
        line.ledger_id, line.reason = row.id, ''
        line.review_note = ('Перенос операций на другой банк: ' + reason)[:1000]
        line.reviewed_by, line.reviewed_at = user.id, now()
        basis = 'cf_number' if pairs[row_id][line_id][0] == 0 else 'document' if pairs[row_id][line_id][1] == 0 else 'date'
        log(s, user, LINK_ACTION, 'bank_statement_line', line.id, json.dumps(
            {**detail, 'status': line.status, 'kind': kind, 'basis': basis}, ensure_ascii=False))
        items.append({'ledger_id': row.id, 'kind': kind, 'amount': money(row.amount), 'number': number,
                      'reference': row.reference, 'old_date': str(old), 'new_date': str(line.date), 'line_id': line.id,
                      'line': line.line, 'batch_id': batch.id, 'document_number': line.document_number,
                      'counterparty': line.correspondent_name, 'basis': basis, 'status': line.status})
    last = max((b.period_to for b in batches), default=None)

    def row_item(row, kind, why):
        req = requests.get(row.request_id) if row.request_id else None
        return {'ledger_id': row.id, 'kind': kind, 'amount': money(row.amount), 'date': str(row.date),
                'reference': row.reference, 'counterparty': row.counterparty,
                'number': f'CF-{req.id:05d}' if req is not None and can_view_request(s, user, req) else None,
                'candidates': len(pairs.get(row.id, {})), 'reason': why}
    unlinked_rows = []
    for row_id, (row, kind, _) in sorted(rows.items(), key=lambda pair: (pair[1][0].date, pair[0])):
        if row_id in chosen and row_id not in refused:
            continue
        if pairs.get(row_id):
            unlinked_rows.append(row_item(row, kind, 'month' if row_id in refused else 'ambiguous'))
        elif last is not None and row.date <= last:
            unlinked_rows.append(row_item(row, kind, 'no_line'))
    for row_id, (row, kind, _) in sorted(unlinkable.items()):
        unlinked_rows.append(row_item(row, kind, 'request'))
    done = {line_id for row_id, line_id in chosen.items() if row_id not in refused}
    done |= {line.id for group in plan['confirmed'] for line, _ in group['lines']}
    items = confirmed_items + items
    changed += confirmed_changed
    # A line is for a person only while a moved row it may repeat is still not linked; a line whose candidates are all
    # linked to other lines repeats nothing of the move.
    open_rows = {row_id for row_id in rows if row_id not in chosen or row_id in refused}
    manual_lines = {line_id for line_id, options in back.items()
                    if line_id not in done and any(row_id in open_rows for row_id in options)}
    unlinked_lines = [{'line_id': line.id, 'batch_id': batch.id, 'line': line.line, 'date': str(line.date),
                       'direction': line.direction, 'amount': money(line.amount), 'document_number': line.document_number,
                       'counterparty': line.correspondent_name, 'candidates': len(back[line_id])}
                      for line_id, (line, batch) in sorted(lines.items(), key=lambda pair: (pair[1][0].date, pair[0]))
                      if line_id in manual_lines]
    s.flush()
    # Moved rows left without a line still may repeat a held line: such a line is not released.
    loose = [(side, row.amount, row.date) for row_id, (row, _, side) in rows.items() if row_id in open_rows]
    loose += [(side, row.amount, row.date) for row, _, side in unlinkable.values()]
    released = _release_lines(s, user, batches, plan['lines'], target, manual_lines, loose)
    other_statements = _check_counterparts(s, user, redated, counter_before, since, fail) if redated else []
    s.flush()
    return {'count': len(items), 'dates_changed': changed, 'funding': funding, 'items': items[:LIST_LIMIT],
            'unlinked_rows': unlinked_rows[:LIST_LIMIT], 'unlinked_lines': unlinked_lines[:LIST_LIMIT],
            'released_lines': released[:LIST_LIMIT],
            'manual': sum(1 for item in unlinked_rows if item['reason'] == 'ambiguous')
                      + sum(1 for item in unlinked_lines),
            'totals': {'unlinked_rows': len(unlinked_rows), 'unlinked_lines': len(unlinked_lines),
                       'released_lines': len(released)},
            'line_ids': sorted(done), 'released_line_ids': sorted(item['line_id'] for item in released),
            'ledger_ids': sorted({row_id for row_id in chosen if row_id not in refused} | confirmed_rows),
            'confirmed': len(plan['confirmed']), 'statements': other_statements}


# ---------------------------------------------------------------- перенос: один код для пробы и подтверждения

def _apply(s, user, plan, reason, *, strict, seal=None):
    """The move, for the dry run (strict=False: blockers are collected) and the commit (strict: the first refuses).
    `seal(posting)`, given by the commit, checks the signed check once the import rules have evaluated the new card's
    statements (step 0), before anything else is decided."""
    from .bank_statement_guard import refresh_batches
    source, target, cutoff, check_date = plan['source'], plan['target'], plan['cutoff'], plan['check_date']
    carry_date, carry, bank, keep = plan['carry_date'], plan['carry'], plan['bank'], plan['keep']
    ids = (source.id, target.id)
    blockers = []

    def fail(item):
        if strict:
            raise HTTPException(409, item['text'])
        blockers.append(item)

    before = _before_reconciliation(s, plan)
    acknowledged = set()
    if carry and not keep and carry_date == cutoff - timedelta(days=1):
        conflicts = [b for b, _ in _compare_set(plan) if b.account_id == source.id and b.period_to == carry_date
                     and before.get(b.id, {}).get('closing_matches')]
        if conflicts and not plan['data'].accept_old_statement_breaks:
            fail(_item('carry_conflict', 'Выписка старого банка № {id} заканчивается {date} — в день переноса остатка. '
                       'Если продолжить, она перестанет сходиться с учётом (карточка скрыта, оплат с неё нет). Отметьте '
                       'согласие или загрузите выписки так, чтобы первая выписка нового периода начиналась позже {cutoff}.',
                       [b.id for b in conflicts], id=', '.join(str(b.id) for b in conflicts), date=_day(carry_date),
                       cutoff=_day(cutoff)))
        acknowledged = {b.id for b in conflicts}

    # 0. 2.41.3: черновики-копии выписки нового банка на старом банке удаляются (как администратор: без операций);
    # начальный остаток нового банка приводится к его выписке, и её строки, которые загрузка не провела из-за другого
    # начального остатка, проводятся по правилам загрузки — пока ручные операции ещё на старом банке (их повторы остаются
    # на проверке и связываются после переноса). Иначе новый банк получил бы ручные списания без поступлений банка.
    deleted_drafts = _delete_drafts(s, user, plan, reason)
    opening_change = _align_opening(s, user, plan, reason) if plan['data'].align_target_opening else None
    reposted, posting = _post_new_statements(s, user, plan, reason) if opening_change else ([], None)
    if seal is not None:
        seal(posting)
    if opening_change or reposted:
        s.flush()
    flows_base = _flows(s, ids) if opening_change or reposted else plan['flows_before']

    # 1. Запись о переносе — до проверки привязки номеров банковских счетов.
    run = {'at': now().isoformat(timespec='seconds'), 'by': user.id, 'carry_date': str(carry_date), 'carry_ledger_id': None,
           'carry_amount': money(0 if keep else carry), 'ledger': len(plan['moving']), 'statements': len(plan['moved_batches'])}
    if keep:
        run['kept_amount'] = money(carry)
    run.update(link_statement=bool(plan['data'].link_statement), align_target_opening=bool(plan['data'].align_target_opening),
               delete_source_drafts=bool(plan['data'].delete_source_drafts),
               deleted_draft_ids=[item['id'] for item in deleted_drafts])
    record = {'version': 1, 'source_id': source.id, 'target_id': target.id, 'cutoff': str(cutoff),
              'account_numbers': plan['numbers'], 'moved_numbers': plan['moved_numbers'],
              'owner_inn': plan['owner_inn'], 'keep_balance': keep, 'runs': [*plan['runs'], run]}
    setting = plan['record_row']
    if setting is None:
        setting = Setting(key=move_key(source.company_id, source.id), value='')
        s.add(setting)

    def save_record():
        setting.value = json.dumps(record, ensure_ascii=False, sort_keys=True)

    save_record()
    # 2. Отметки «требует сверки» переносимых выписок хранятся по ключу старого счёта.
    for batch in plan['moved_batches']:
        marker = s.get(Setting, f'bsu:{batch.company_id}:{batch.account_id}:{batch.id}')
        if marker is not None:
            s.delete(marker)
    # 2.42.0: шаг 0 мог провести строку выписки нового банка с тем же номером документа, что у переносимой операции
    # (например, операция внесена из черновика той же выписки): номер документа на карточке должен быть один.
    moving_refs = {row.reference: row for row in plan['moving'] if row.account_id == source.id}
    if moving_refs:
        s.flush()
        clash = s.execute(select(Ledger.id, Ledger.reference).where(
            Ledger.account_id == target.id, Ledger.reference.in_(sorted(moving_refs)),
            Ledger.id.not_in([row.id for row in plan['moving']] or [0])).order_by(Ledger.id)).first()
        if clash is not None:
            raise HTTPException(409, f'Операция № {moving_refs[clash.reference].id} старого банка и операция № {clash.id} '
                                     f'нового банка — с одним номером документа «{clash.reference[:40]}»: похоже, одна '
                                     f'и та же оплата учтена дважды. Перенос не проведён; разберите эту пару.')
    # 3. Переназначение через объекты ORM: версии документов и границы компании проверяются при записи.
    for row in plan['moving']:
        if row.account_id == source.id:
            row.account_id = target.id
        if row.to_account_id == source.id:
            row.to_account_id = target.id
    lines_moved = 0
    for batch in plan['moved_batches']:
        batch.account_id = target.id
        for line in plan['lines'][batch.id]:
            line.account_id = target.id
            lines_moved += 1
    for r in plan['paid']:
        r.account_id = target.id
    for receipt in plan['receipts']:
        receipt.account_id = target.id
    for funding in plan['follow_fundings']:
        funding.bank_account_id = target.id
    for document, fields in plan['follow_docs']:
        for field in fields:
            setattr(document, field, target.id)
    s.flush()

    # 4. Утверждённые неоплаченные заявки — по правилам 2.40.0, после переноса операций.
    hints = {}
    problems = request_problems(s, plan['approved'], source, target, hints)
    for r in plan['approved']:
        if problems[r.id]:
            fail(_item('request', 'Заявка {number} не переносится: {reasons}', [r.id], number=f'CF-{r.id:05d}',
                       reasons=' '.join(problems[r.id])) | {'reasons': problems[r.id]})
    movable = [r for r in plan['approved'] if not problems[r.id]]
    versions = move_approved(s, user, movable, source, target, reason,
                             {'with_operations': True, 'cutoff': str(cutoff)}) if movable else {}

    # 5. Остаток старого банка — одной внутренней операцией, без изменения начальных остатков
    # (2.41.2: без переноса остатка операция не создаётся, остаток остаётся на старом банке).
    entry = None
    if carry > 0 and not keep:
        reference = _carry_reference(s, source, target, carry_date)
        require_unused_conversion_document(s, [source.id, target.id], reference, carry_date)
        entry = Ledger(account_id=source.id, to_account_id=target.id, kind='transfer', category_id=None, amount=carry,
                       date=carry_date, counterparty=CARRY_COUNTERPARTY, reference=reference, note=reason, creator_id=user.id)
        s.add(entry)
        s.flush()
        run['carry_ledger_id'] = entry.id
        save_record()

    # 6a. Остатки по дням: старый банк — ноль с даты переноса остатка, новый — сумма двух прежних.
    # 2.41.2 без переноса остатка: старый банк с даты переноса держит свой остаток на конец предыдущего дня,
    # новый — свой прежний остаток плюс движение старого банка с этой даты.
    # 2.41.3: «до» здесь — после шага 0 (тот же начальный остаток и проведённые строки выписки нового банка).
    flows_before, flows_after = plan['flows_before'], _flows(s, ids)
    days = {carry_date - timedelta(days=1), carry_date, cutoff, check_date}
    for flows in (flows_before, flows_base, flows_after):
        for account_id in ids:
            days.update(flows[account_id].keys())
    original = {source.id: source, target.id: SimpleNamespace(opening=plan['target_opening'], opening_date=target.opening_date,
                                                              allow_overdraft=target.allow_overdraft, kind=target.kind)}
    series = {}
    for stage, flows, view in (('base', flows_base, None), ('after', flows_after, None), ('before', flows_before, original)):
        for account in (source, target):
            series[stage, account.id] = _end_of_day(view[account.id] if view else account, flows[account.id], days)
    kept = series['base', source.id][cutoff - timedelta(days=1)] if keep else 0
    for day in sorted(days):
        b_source, b_target = series['base', source.id][day], series['base', target.id][day]
        a_source, a_target = series['after', source.id][day], series['after', target.id][day]
        if day >= carry_date:
            ok = a_source == kept and a_target == b_target + b_source - kept
        else:
            ok = (a_source, a_target) == (b_source, b_target)
        if not ok or a_source + a_target != b_source + b_target:
            fail(_item('series', 'Проверка остатков по дням не сошлась на {date}. Перенос не проведён.', date=_day(day)))
            break
    # 6a+. 2.41.3: связь перенесённых операций со строками подтверждённых выписок нового банка (дата операции — дата
    # банка). Связь новых операций не создаёт.
    links = _link_statement(s, user, plan, reason, fail) if plan['data'].link_statement else None
    if opening_change:
        from .services import day_start_balance
        s.flush()
        if day_start_balance(s, target, cutoff) != next(b.opening for b in plan['batches']
                                                        if b.id == opening_change['statement_id']):
            fail(_item('series', 'Проверка остатков по дням не сошлась на {date}. Перенос не проведён.', date=_day(cutoff)))
    run.update(opening=opening_change, links=links['count'] if links else 0,
               dates_changed=links['dates_changed'] if links else 0,
               posted_lines=sum(item['posted'] for item in reposted))
    save_record()
    if links:
        s.flush()
        flows_after = _flows(s, ids)
        for account_id in ids:
            days.update(flows_after[account_id].keys())
    # 6b. Новых или более глубоких отрицательных дней нет (до переноса — с прежним начальным остатком нового банка).
    for account in (source, target):
        was = _running(original[account.id], flows_before[account.id], days)
        now_negative = _running(account, flows_after[account.id], days)
        for day, value in sorted(now_negative.items()):
            if day not in was or value < was[day]:
                fail(_item('running_balance', 'После переноса остаток «{account}» на {date} станет отрицательным: {amount} '
                           '{currency}.', account=account.name, date=_day(day), amount=money(value), currency=account.currency))
                break
    # 6c. Резервы старого счёта (утверждённых заявок на нём не остаётся).
    try:
        enforce_reservations_after_correction(s, source)
    except HTTPException as exc:
        fail(_item('reservations', str(exc.detail)))
    # 6d. Номера банковских счетов: новая карточка держит свой номер и номера старого банка с даты переноса.
    # Проверяются перенесённые номера на новой карточке и номера оставшихся выписок старой.
    checks = {}
    moved = {b.id for b in plan['moved_batches']}
    for batch in plan['batches']:
        if batch.status != 'committed':
            continue
        account = target if batch.id in moved else source if batch.account_id == source.id else None
        if account is None:
            continue
        key = (account.id, batch.account_number, batch.owner_inn)
        low, high = checks.get(key, (batch.period_from, batch.period_to))
        checks[key] = (min(low, batch.period_from), max(high, batch.period_to))
    for (account_id, number, inn), period in sorted(checks.items()):
        # The widest period is the strictest: the old card ends before the cutoff, the new one starts on it.
        account = target if account_id == target.id else source
        try:
            confirmed_bank_binding(s, account, number, inn, period=period)
        except HTTPException as exc:
            fail(_item('binding', 'Выписки счёта {number} не могут быть на «{account}»: {detail}', number=number,
                       account=account.name, detail=exc.detail))
    # 6e. Сверка выписок: ни одна сходившаяся выписка не перестаёт сходиться.
    summaries = refresh_batches(s, user, set(ids), carry_date, balances=_Journal((source, target), flows_after))
    # 2.45.0: the move compares statements by the exact rule (book == bank at the opening). A statement with nothing
    # pending that the exact rule rejects may still be explained by lines waiting in earlier statements of its card:
    # its mark keeps the note «ждёт только строк прошлых выписок» (display only).
    carried = {batch_id for batch_id, summary in summaries.items()
               if not summary['partial_allowed'] and summary['pending']['count'] == 0}
    if carried:
        refresh_batches(s, user, set(ids), carry_date, only=carried)
    statements = []
    by_batch = {b.id: b for b in plan['batches']}
    for batch_id, summary in summaries.items():
        batch = by_batch.get(batch_id) or s.get(BankStatementBatch, batch_id)
        account = target if batch.account_id == target.id else source
        after = _recon_tuple(batch, account, flows_after[account.id], summary)
        was = before.get(batch_id)
        regressed = was is not None and any(was[key] and not after[key]
                                            for key in ('opening_matches', 'closing_matches', 'partial_allowed', 'complete'))
        statements.append({'id': batch.id, 'filename': batch.filename, 'period_from': str(batch.period_from),
                           'period_to': str(batch.period_to), 'status': batch.status, 'account_id': account.id,
                           'account_number': batch.account_number, 'lines': len(plan['lines'].get(batch.id, [])),
                           'moved': batch.id in {b.id for b in plan['moved_batches']}, 'before': was, 'after': after,
                           'acknowledged': batch.id in acknowledged})
        if regressed and batch.id not in acknowledged:
            fail(_item('reconciliation', 'После переноса выписка № {id} за {start} — {end} перестанет сходиться с учётом.',
                       id=batch.id, start=_day(batch.period_from), end=_day(batch.period_to)))
    # Statements of the other accounts of transfers that took the bank date (checked in the link step).
    statements += (links or {}).get('statements') or []
    # 6f. Остаток нового банка на конец дня сверки против остатка банка.
    ledger = account_balance(s, target, check_date)
    # Непроведённые строки выписок нового банка и оставшихся выписок старого (их деньги придут повторным переносом).
    # Строки старого банка до даты переноса связаны только с операциями до неё: перенос их не меняет, они проверены в плане.
    target_batches = [b for b in plan['batches'] if b.account_id == target.id and b.status == 'committed' and b.source_ready]
    pending = _pending(s, [(target_batches, target, target.opening_date)], plan['lines'], upto=check_date)
    seen = {(line.fingerprint, line.occurrence) for line, _ in pending}
    # 2.41.2: без переноса остатка деньги этих строк остаются на старом банке и в остаток нового банка не входят.
    old_pending = [line for line, _ in plan['old_pending']
                   if (line.fingerprint, line.occurrence) not in seen] if not keep else []
    pending += [(line, None) for line in old_pending]
    net = sum(line.amount if line.direction == 'in' else -line.amount for line, _ in pending)
    values = defaultdict(set)
    statement_ids = []
    for batch in target_batches:
        if (batch.balance_matches and batch.declared_totals_match is True
                and batch.period_from <= check_date <= batch.period_to):
            value = batch.opening + sum(line.amount if line.direction == 'in' else -line.amount
                                        for line in plan['lines'][batch.id] if line.date <= check_date)
            values[batch.account_number].add(value)
            statement_ids.append(batch.id)
    ambiguous = any(len(found) > 1 for found in values.values())
    statement = sum(next(iter(found)) for found in values.values()) if values and not ambiguous else None
    if ambiguous:
        plan['warnings'].append(_item('statement_ambiguous', 'Выписки нового банка показывают разные остатки на {date}: '
                                      '{values}.', date=_day(check_date),
                                      values='; '.join(f'{number}: ' + ', '.join(money(v) for v in sorted(found))
                                                       for number, found in sorted(values.items()))))
    if ledger + net != bank:
        fail(_item('bank_check', 'Остаток по учёту нового банка на конец {date} с учётом непроведённых строк выписок — '
                   '{expected} {currency}, а по банку — {bank} {currency}. Разница {difference} {currency}.',
                   date=_day(check_date), expected=money(ledger + net), bank=money(bank),
                   difference=money(bank - ledger - net), currency=target.currency))
    if statement is not None and statement != bank:
        fail(_item('statement_check', 'Остаток по выписке нового банка на конец {date} — {statement} {currency}, а введено '
                   '{bank} {currency}.', date=_day(check_date), statement=money(statement), bank=money(bank),
                   currency=target.currency))
    bank_check = {'date': str(check_date), 'bank': money(bank), 'ledger': money(ledger),
                  'pending': {'count': len(pending), 'net': money(net), 'old_card': {'count': len(old_pending),
                              'net': money(sum(l.amount if l.direction == 'in' else -l.amount for l in old_pending))}},
                  'statement': money(statement) if statement is not None else None, 'statement_batch_ids': statement_ids,
                  'difference': money(bank - ledger - net), 'matches': ledger + net == bank and statement in (None, bank),
                  'ledger_equals_bank': ledger == bank}
    funds_after = funds_state(s, target, plan['as_of'])
    balances = {
        'source': {'end_before_cutoff': money(series['before', source.id][cutoff - timedelta(days=1)]),
                   'after_from_carry_date': money(series['after', source.id][carry_date])},
        'target': {'check_before': money(series['before', target.id][check_date]), 'check_after': money(ledger),
                   'today_before': money(_end_of_day(original[target.id], flows_before[target.id], [today()])[today()]),
                   'today_after': money(_end_of_day(target, flows_after[target.id], [today()])[today()])}}

    # 7. Журнал: итог и по каждому документу; участником согласования перенос никого не делает.
    moved_ledger = sorted(row.id for row in plan['moving'])
    detail = {'from': _account_json(source), 'to': _account_json(target), 'cutoff': str(cutoff),
              'mode': 'keep_balance' if keep else 'carry_balance', 'keep_balance': keep,
              'carry': {'date': str(carry_date), 'amount': money(0 if keep else carry), 'ledger_id': entry.id if entry else None},
              'kept_balance': {'account_id': source.id, 'amount': money(carry), 'currency': source.currency,
                               'date': str(cutoff - timedelta(days=1))} if keep else None,
              'ledger_ids': moved_ledger, 'statement_ids': [b.id for b in plan['moved_batches']], 'lines': lines_moved,
              'paid_request_ids': [r.id for r in plan['paid']], 'approved_request_ids': sorted(versions),
              'receipt_ids': [r.id for r in plan['receipts']], 'cash_funding_ids': [f.id for f in plan['follow_fundings']],
              'conversions': [[type(doc).__name__, doc.id] for doc, _ in plan['follow_docs']],
              'kept_in_place': [row.id for row in plan['kept']], 'balances': balances, 'bank_check': bank_check,
              'account_numbers': plan['numbers'], 'acknowledged_statements': sorted(acknowledged), 'reason': reason,
              # 2.41.3: отметки и их итоги.
              'link_statement': bool(plan['data'].link_statement),
              'align_target_opening': bool(plan['data'].align_target_opening),
              'delete_source_drafts': bool(plan['data'].delete_source_drafts),
              'links': {'count': links['count'], 'dates_changed': links['dates_changed'], 'line_ids': links['line_ids'],
                        'ledger_ids': links['ledger_ids'], 'cash_funding_line_ids': links['funding'],
                        'released_line_ids': links['released_line_ids'], 'unlinked': links['totals'],
                        'other_statement_ids': [item['id'] for item in links['statements']]} if links else None,
              'opening_change': opening_change, 'deleted_draft_ids': [item['id'] for item in deleted_drafts],
              'posted_statements': reposted}
    log(s, user, MOVE_ACTION, 'account', source.id, json.dumps(detail, ensure_ascii=False))
    if entry is not None:
        log(s, user, CARRY_ACTION, 'ledger', entry.id, json.dumps({'from': source.id, 'to': target.id, 'amount': money(carry),
            'currency': source.currency, 'date': str(carry_date), 'reference': entry.reference, 'reason': reason},
            ensure_ascii=False))
    for batch in plan['moved_batches']:
        log(s, user, BATCH_ACTION, 'bank_statement', batch.id, json.dumps({'from': source.id, 'to': target.id,
            'cutoff': str(cutoff), 'lines': len(plan['lines'][batch.id]), 'reason': reason}, ensure_ascii=False))
    for r in plan['paid']:
        log(s, user, PAID_ACTION, 'request', r.id, json.dumps({'from': _account_json(source), 'to': _account_json(target),
            'ledger_ids': [row.id for row in plan['moving'] if row.request_id == r.id], 'reason': reason}, ensure_ascii=False))
    for receipt in plan['receipts']:
        log(s, user, RECEIPT_ACTION, 'receipt', receipt.id, json.dumps({'from': source.id, 'to': target.id,
            'reason': reason}, ensure_ascii=False))
    s.flush()
    return {'blockers': blockers, 'statements': statements, 'balances': balances, 'bank_check': bank_check,
            'funds_after': _funds_json(funds_after) if funds_after else None, 'carry_ledger_id': entry.id if entry else None,
            'carry_reference': entry.reference if entry else None, 'lines': lines_moved,
            'approved_requests': [{'id': r.id, 'number': f'CF-{r.id:05d}', 'amount': money(r.amount), 'due_date': str(r.due_date),
                                   'link_ledger_ids': hints.get(r.id, [])} for r in movable],
            'review_statements': _review_statements(s, target),
            'links': {key: value for key, value in links.items()
                      if key not in ('line_ids', 'ledger_ids', 'released_line_ids', 'statements')} if links else None,
            'opening_change': opening_change, 'deleted_drafts': deleted_drafts, 'posted': reposted, 'posting': posting}


def _response(plan, result):
    view = plan['view']
    blockers = plan['blockers'] + (result['blockers'] if result else [])
    can_commit = bool(not blockers and result is not None and not plan['nothing'])
    # 2.41.3: what «Привести начальный остаток» posts by the import rules — new operations, shown before the move.
    posted = result['posted'] if result else []
    payload = {**{key: value for key, value in view.items() if key != 'funds_before'},
               'warnings': plan['warnings'], 'blockers': blockers, 'nothing': plan['nothing'],
               'checked': result is not None, 'can_commit': can_commit,
               'token': _sign(plan['seal'], result['posting']) if can_commit else None,
               'new_expenses': sum(item['debits'] for item in posted),
               'new_incomes': sum(item['credits'] for item in posted),
               'funds': {'before': view['funds_before'], 'after': result['funds_after'] if result else None}}
    if result:
        payload['moves'] = {**view['moves'], 'approved_requests': result['approved_requests'], 'lines': result['lines']}
        payload.update(statements=result['statements'], balances=result['balances'], bank_check=result['bank_check'],
                       review_statements=result['review_statements'], links=result['links'],
                       opening_change=result['opening_change'], deleted_drafts=result['deleted_drafts'],
                       posted=result['posted'])
    return payload


# 2.41.5: the latest check and the latest move of each user in each company, kept in this process only. On the hosted
# server a month statement can take longer to check or move than a client or proxy waits for the answer; the work still
# finishes (and a move still commits), and «Последний результат» reads its answer here instead of losing it. A restart
# forgets it; the commit re-verifies the signed check against the current data, so an old answer can never move anything.
_LAST = {}
_LAST_LOCK = threading.Lock()


def _remember(key, kind, data, reply=None, error=None):
    if key[0] is None:
        return
    entry = {'at': now().isoformat(), 'input': data.model_dump(mode='json', exclude={'token', 'reason', 'confirm'})}
    entry.update({'reply': reply} if error is None else {'error': {'status': error.status_code, 'detail': error.detail}})
    with _LAST_LOCK:
        _LAST.setdefault(key, {})[kind] = entry


@router.post('/api/ledger/bank-move/preview')
def preview(data: BankMoveIn, request: Request):
    """Пробный перенос: тот же код в точке сохранения, затем откат. Ничего не сохраняется."""
    key = [None, None]
    try:
        with unit(True) as s:
            user, _ = session_user(s, request)
            _require_right(user, RIGHT_MESSAGE, SECTION_MESSAGE)
            key = [user.id, s.info.get('company_id')]
            source, target = _accounts(s, data)
            plan = _plan(s, user, source, target, data)
            result = None
            if not _structural(plan):
                savepoint = s.begin_nested()
                try:
                    result = _apply(s, user, plan, 'Предпросмотр переноса операций', strict=False)
                except HTTPException as exc:
                    plan['blockers'].append(_item('dry_run', str(exc.detail)))
                except IntegrityError:
                    # 2.42.0: a duplicate the checks above did not name is a refusal of the check, not a server error.
                    plan['blockers'].append(_item('dry_run_database', 'Пробный перенос остановлен базой данных: повтор '
                                                  'номера документа или связи. Перенос невозможен, пока повтор не разобран.'))
                finally:
                    savepoint.rollback()
            reply = _response(plan, result)
    except HTTPException as exc:
        _remember(tuple(key), 'preview', data, error=exc)
        raise
    except Exception as exc:
        # 2.42.0: a failure of the server itself is remembered too, so a cut answer is never mistaken for «still running».
        _remember(tuple(key), 'preview', data, error=HTTPException(500, f'Сбой на сервере: {type(exc).__name__}.'))
        raise
    _remember(tuple(key), 'preview', data, reply)
    return reply


@router.post('/api/ledger/bank-move/commit')
def commit(data: BankMoveCommit, request: Request):
    if data.confirm is not True:
        raise HTTPException(422, 'Подтвердите перенос операций.')
    key = [None, None]
    try:
        reply = _commit(data, request, key)
    except HTTPException as exc:
        _remember(tuple(key), 'commit', data, error=exc)
        raise
    except Exception as exc:
        _remember(tuple(key), 'commit', data, error=HTTPException(500, f'Сбой на сервере: {type(exc).__name__}. '
                                                                       'Перенос не проведён.'))
        raise
    # Remembered only after the transaction has committed.
    _remember(tuple(key), 'commit', data, reply)
    return reply


def _commit(data, request, key):
    with unit(True) as s:
        user, _ = session_user(s, request)
        _require_right(user, RIGHT_MESSAGE, SECTION_MESSAGE)
        key[:] = [user.id, s.info.get('company_id')]
        source, target = _accounts(s, data)
        plan = _plan(s, user, source, target, data)
        # Without the opening alignment nothing is posted: the snapshot is the whole check. With it, the signature also
        # covers the evaluation of the lines the import rules post; it is checked as soon as that is known (step 0 of the
        # move, in this transaction: a mismatch rolls everything back). A check signed for this snapshot had no blockers.
        def refuse():
            if plan['blockers']:
                raise HTTPException(409, plan['blockers'][0]['text'])
            if plan['nothing']:
                raise HTTPException(409, NOTHING_KEEP if plan['keep'] else NOTHING)

        def seal(posting):
            if not hmac.compare_digest(data.token, _sign(plan['seal'], posting)):
                raise HTTPException(409, CHANGED)
            refuse()
        if not data.align_target_opening:
            seal(None)
        elif _structural(plan):
            raise HTTPException(409, CHANGED)
        result = _apply(s, user, plan, data.reason, strict=True, seal=seal)
        view = plan['view']
        return {'moved': {'ledger': len(plan['moving']), 'statements': len(plan['moved_batches']), 'lines': result['lines'],
                          'paid_requests': len(plan['paid']), 'approved_requests': len(result['approved_requests']),
                          'receipts': len(plan['receipts'])},
                'from_account': view['from_account'], 'to_account': view['to_account'], 'carry': view['carry'],
                'keep_balance': plan['keep'], 'balance_stays': view['balance_stays'],
                'carry_ledger_id': result['carry_ledger_id'], 'balances': result['balances'],
                'bank_check': result['bank_check'], 'funds': {'before': view['funds_before'], 'after': result['funds_after']},
                'approved_requests': result['approved_requests'], 'review_statements': result['review_statements'],
                'links': result['links'], 'opening_change': result['opening_change'],
                'deleted_drafts': result['deleted_drafts'], 'posted': result['posted'],
                'new_expenses': sum(item['debits'] for item in result['posted']),
                'new_incomes': sum(item['credits'] for item in result['posted']), 'next_step': 'close_paid'}


@router.get('/api/ledger/bank-move/last')
def last(request: Request):
    """The latest check and move of this user in this company in this process (2.41.5), with their input and time."""
    with unit() as s:
        user, _ = session_user(s, request)
        _require_right(user, RIGHT_MESSAGE, SECTION_MESSAGE)
        key = (user.id, s.info.get('company_id'))
    with _LAST_LOCK:
        entry = dict(_LAST.get(key, {}))
    return {'preview': entry.get('preview'), 'commit': entry.get('commit')}


@router.get('/api/ledger/bank-move/records')
def records(request: Request):
    """Проведённые переносы компании: показать «уже перенесено» и подставить повторный перенос."""
    with unit() as s:
        user, _ = session_user(s, request)
        _require_right(user, RIGHT_MESSAGE, SECTION_MESSAGE)
        items = []
        for move in bank_moves(s, s.info.get('company_id')):
            source, target = s.get(Account, move.source_id), s.get(Account, move.target_id)
            if source is None or target is None:
                continue
            data = json.loads(s.get(Setting, move_key(source.company_id, source.id)).value)
            items.append({'from_account': _account_json(source), 'to_account': _account_json(target),
                          'cutoff': str(move.cutoff), 'account_numbers': sorted(move.numbers),
                          'keep_balance': bool(data.get('keep_balance')),
                          'runs': [{key: run.get(key) for key in ('at', 'carry_date', 'carry_amount', 'carry_ledger_id',
                                                                  'kept_amount', 'links', 'dates_changed', 'opening',
                                                                  'deleted_draft_ids')}
                                   for run in data.get('runs') or []]})
        return {'items': items}
