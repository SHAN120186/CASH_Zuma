"""Protected API for the Cash Zuma Telegram bot, the user's Telegram link and the holding
administrators' list of summary groups on the site.

The bot authenticates as a service (HTTP Basic, BOT_CLIENT_ID / BOT_CLIENT_SECRET).
Its sessions are deliberately unscoped: company rules are applied explicitly here,
from the group allow-list (BOT_REPORT_GROUPS and groups a holding administrator
connected from Telegram) or from each responsible user's own company access.
The bot never receives rows it would have to filter itself.
Contract: Cash_Zuma_Bot/API_CONTRACT_RU.md.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from datetime import date, datetime, time, timedelta, timezone

from fastapi import APIRouter, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, insert, or_, select

from .company_scope import SERVICE_CODE
from .db import (Account, Audit, Budget, CashFunding, Category, Company, CompanyUser, Delegation, Ledger, LoginAttempt, PaymentRequest,
                 Setting, TelegramGroup, TelegramGroupCode, TelegramLink, TelegramLinkCode, User, now, unit)
from .security import COMPANY_ROLES, PERMS, client_ip, digest, login_limited, pay_right, record_failure, session_user
from .services import (account_balance, all_participants, approval_stage, budget_state, day_start_balance, effective_cashflows, funds_state, log,
                       money, participants, round_participants, route_complete)
from .services import today as tashkent_today

router = APIRouter()

CURRENCY_ORDER = {'UZS': 0, 'USD': 1, 'EUR': 2}
STAGE_LABELS = {'check': 'Проверка реквизитов расчётным бухгалтером',
                'finance': 'Проверка финансовым директором', 'director': 'Утверждение директором',
                'bank_payment': 'Оплата расчётным бухгалтером', 'cash_payment': 'Выдача кассиром'}
CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # no 0/O, 1/I: codes are retyped by hand
CODE_TTL = timedelta(minutes=10)
WORKDAY_START = time(8, 0)
TASHKENT_OFFSET = timedelta(hours=5)  # UTC+5 all year, as in services.today()
DIGIT_RUN = re.compile(r'\d(?:[\d \-./_\u2013]*\d)?(?:,\d{2}(?!\d))?')
AMOUNT = re.compile(r'\d+[.,]\d{2}')
GROUP_ENTRY = re.compile(r'^\s*(-\d{5,})\s*:\s*([A-Za-z0-9_.,\s-]+?)\s*$')


# ---------------------------------------------------------------- helpers

def mask_digits(text, limit=None):
    """Hide account/card numbers (9+ digits, any common separators) but keep amounts like 150000000.00.

    The bot applies the same rule in bot/security.py redact_free_text."""
    def mask(match):
        run = match.group(0)
        digits = re.sub(r'\D', '', run)
        return run if len(digits) < 9 or AMOUNT.fullmatch(run) else '••' + digits[-4:]
    text = DIGIT_RUN.sub(mask, ' '.join(str(text or '').split()))
    if limit and len(text) > limit:
        text = text[:limit - 1].rstrip() + '…'
    return text


def utc_iso(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if value else None


def audit(company_ids, action, entity_id, detail, user_id=None):
    """Bot calls are recorded once per affected company so each company journal shows them.
    ``user_id`` is the site user behind a Telegram button; Telegram ids are never logged."""
    with unit(True) as s:
        for company_id in company_ids or [None]:
            s.add(Audit(company_id=company_id, user_id=user_id, action=action, entity='bot',
                        entity_id=str(entity_id), detail=detail))


def bot_username():
    name = os.getenv('TELEGRAM_BOT_USERNAME', '').strip().lstrip('@')
    return name if re.fullmatch(r'[A-Za-z0-9_]{5,32}', name) else None


def config_groups():
    """BOT_REPORT_GROUPS: "-1001234567890:UZGERMED; -100…:ZUMA" → {chat_id: {codes}}.
    Preserve ambiguous legacy entries here so they cannot fall back to another stored binding;
    group_scope refuses them before any financial data is returned.
    """
    groups = {}
    for part in os.getenv('BOT_REPORT_GROUPS', '').split(';'):
        if not part.strip():
            continue
        match = GROUP_ENTRY.match(part)
        if not match:
            logging.warning('BOT_REPORT_GROUPS: skipped a malformed entry')
            continue
        codes = {c.strip().upper() for c in match.group(2).split(',') if c.strip()}
        if codes:
            groups[int(match.group(1))] = codes
    return groups


def stored_codes(row):
    return {c for c in row.companies.split(',') if c}


def report_groups(s):
    """Every group allowed to receive the morning summary:
    {chat_id: {'companies': {codes}, 'source': 'config' | 'site', 'title': str}}.

    Groups connected from Telegram live in telegram_groups; BOT_REPORT_GROUPS wins for its chat ids
    (a stored row under such an id is removed at startup, see drop_shadowed_groups)."""
    # A stored group counts only while the holding administrator who connected it could still
    # manage it (active admin). Rows left without one — changed directly in the database, restored
    # from a backup, inserted by hand — get no summary and are removed at startup.
    owners = select(User.id).where(User.active.is_(True), User.role == 'admin')
    groups = {g.chat_id: {'companies': stored_codes(g), 'source': 'site', 'title': g.title}
              for g in s.scalars(select(TelegramGroup).where(TelegramGroup.added_by.in_(owners)))}
    for chat_id, codes in config_groups().items():
        title = groups[chat_id]['title'] if chat_id in groups else ''
        groups[chat_id] = {'companies': codes, 'source': 'config', 'title': title}
    return groups


def group_scope(s, chat_id, group):
    """(codes, scope_id): the active companies the group may receive now and a fingerprint of them.

    The bot stores the fingerprint with a summary snapshot and compares it with the current one
    before every part it sends again after a failure or a restart; a different or missing value
    means the rights changed and the stored parts must not go out. It is derived from the current
    company list, not stored, so it also moves when a company is switched off or the group is
    replaced by BOT_REPORT_GROUPS. The chat id is part of it: equal company lists in two groups
    never share a fingerprint."""
    # One group belongs to one company. Check the original binding before filtering inactive
    # companies: an old combined group must not silently become valid when one is disabled.
    if len(group['companies']) != 1 or SERVICE_CODE in group['companies']:
        return [], None
    active = active_codes(s)
    codes = sorted(active[c].code for c in group['companies'] if c in active)
    if not codes:
        return [], None
    scope_id = hashlib.sha256((f'{chat_id}|' + ','.join(c.upper() for c in codes)).encode()).hexdigest()[:16]
    return codes, scope_id


def journal_path(path):
    """Request path for the audit journal: a Telegram user id in it is personal data."""
    return '/api/bot/v1/telegram-users/{telegram_user_id}' if path.startswith('/api/bot/v1/telegram-users/') else path


def authenticate_bot(request):
    client_id = os.getenv('BOT_CLIENT_ID', '').strip()
    secret = os.getenv('BOT_CLIENT_SECRET', '').strip()
    if not client_id or len(secret) < 32:
        raise HTTPException(503, 'API бота на сайте не настроен.')
    user, password = '', ''
    header = request.headers.get('Authorization', '')
    if header.startswith('Basic '):
        try:
            user, _, password = base64.b64decode(header[6:], validate=True).decode('utf-8').partition(':')
        except (binascii.Error, UnicodeDecodeError):
            pass
    # Both comparisons always run so the response time does not reveal which part matched.
    same_id = hmac.compare_digest(user.encode(), client_id.encode())
    same_secret = hmac.compare_digest(password.encode(), secret.encode())
    # Wrong keys are throttled per client address like /api/login (8 failures in 10 minutes),
    # and the journal records the first refusal of a window only: an anonymous caller must not
    # be able to grow the journal or guess the secret without limit.
    keys = [digest('bot-ip:' + client_ip(request))]
    with unit(True) as s:
        if login_limited(s, keys):
            raise HTTPException(429, 'Слишком много попыток. Повторите через 10 минут.')
        if not (same_id and same_secret):
            record_failure(s, keys)
            first = s.get(LoginAttempt, keys[0]).count == 1
    if not (same_id and same_secret):
        if first:
            audit(None, 'Бот: отказ в доступе', '', journal_path(request.url.path))
        raise HTTPException(401, 'Неверный ключ бота.', headers={'WWW-Authenticate': 'Basic realm="cash-zuma-bot"'})
    # Технический журнал HTTP ведётся для вошедших пользователей и для бота с верным ключом.
    request.state.bot = True


def currency_key(currency):
    return CURRENCY_ORDER.get(currency, len(CURRENCY_ORDER)), currency


def day_start(s, account, day):
    """Balance at the start of ``day``; opening balances are set for the start of opening_date."""
    if day == account.opening_date:
        return account.opening
    return account_balance(s, account, day - timedelta(days=1))


def request_number(r):
    return f'CF-{r.id:05d}'


def bot_account_kind(kind):
    """The deployed bot accepts only bank/cash; preserve transit, card and block additively."""
    if kind=='transit':return {'kind':'cash','source_kind':'transit'}
    if kind in ('card','block'):return {'kind':'bank','source_kind':kind}
    return {'kind':kind}


def funding_stage_label(funding,fallback):
    if funding and funding.state=='unfunded':return 'Снятие наличных из банка'
    if funding and funding.state=='in_transit':return 'Получение наличных в кассу'
    # Nobody can pay, withdraw or close it any more: the card on the site offers only to delete it.
    if funding and funding.state=='cancelled':return 'Снятие наличных отменено, удалите заявку на сайте'
    return fallback


def request_purpose(r, funding, categories):
    return 'Пополнение кассы для группы заявок' if funding and funding.mode=='batch' else categories.get(r.category_id, '')


def transit_report_warnings(s,companies,accounts,as_of):
    result=[]
    for account in accounts.values():
        if account.kind!='transit' or account.company_id not in companies:continue
        balance=account_balance(s,account,as_of)
        if balance<=0:continue
        company=companies[account.company_id]
        result.append({'company':mask_digits(company.name,80),'company_code':company.code,
                       'message':f'Деньги в пути: {money(balance)} {account.currency}. Недоступны для выдачи до получения кассой.'})
    return result


# ---------------------------------------------------------------- morning summary

@router.get('/api/bot/v1/morning-summary')
def morning_summary(request: Request, chat_id: int, report_date: date, today: date = Query()):
    authenticate_bot(request)
    if today > tashkent_today() or report_date != today - timedelta(days=1):
        raise HTTPException(422, 'Сводка строится на сегодня по Ташкенту за предыдущий календарный день.')
    with unit() as s:
        group = report_groups(s).get(chat_id)
        codes, scope_id = group_scope(s, chat_id, group) if group else ([], None)
    if not codes:
        audit(None, 'Бот: группа не разрешена', chat_id, f'Сводка за {report_date} не выдана')
        raise HTTPException(403, 'Группа не разрешена для утренней сводки.')
    with unit() as s:
        # Re-read the binding with the data. Never use an earlier group's company with the
        # current scope fingerprint if an administrator changed settings between reads.
        group = report_groups(s).get(chat_id)
        codes, scope_id = group_scope(s, chat_id, group) if group else ([], None)
        if not codes:
            raise HTTPException(403, 'Для группы не подключена одна активная компания.')
        companies = {c.id: c for c in s.scalars(select(Company).where(Company.active.is_(True)))
                     if c.code.upper() in codes}
        if not companies:
            raise HTTPException(403, 'Для группы не найдено активных компаний.')
        scope_codes = codes
        name = {cid: c.name for cid, c in companies.items()}
        all_accounts = {a.id: a for a in s.scalars(select(Account).where(Account.company_id.in_(list(companies))))}
        # An account opened after ``today`` does not exist yet. An archived account holds no money now,
        # but one archived today may still have held some at the start of the day.
        open_accounts = [a for a in all_accounts.values() if a.opening_date <= today
                         and (not a.archived or day_start(s, a, today) != 0)]
        categories = {c.id: c.name for c in s.scalars(select(Category).where(Category.company_id.in_(list(companies))))}

        balances = None
        if open_accounts:
            ordered = sorted(open_accounts, key=lambda a: (name[a.company_id], a.kind, currency_key(a.currency), a.name))
            balances = [{'company': name[a.company_id], **bot_account_kind(a.kind), 'name': mask_digits(a.name, 80),
                         'account_tail': '', 'currency': a.currency, 'amount': money(day_start(s, a, today))}
                        for a in ordered]

        totals = {'in': {}, 'out': {}}
        # Конвертация валют, как и перевод, — обмен между своими счетами, а не приход и расход.
        conversion_ids = set(s.scalars(select(Category.id).where(Category.company_id.in_(list(companies)),
                                                                 Category.activity == 'conversion')))
        conversion = {}
        for t in s.scalars(effective_cashflows(s).where(Ledger.date == report_date)):
            a = all_accounts.get(t.account_id)
            if a is None or t.kind not in totals:
                continue  # other companies; transfers move money inside the company
            # Карта и блочный счёт входят в совместимую строку bank той же компании и валюты.
            key = (name[a.company_id], bot_account_kind(a.kind)['kind'], a.currency)
            if t.category_id in conversion_ids:
                conversion[key] = conversion.get(key, 0) + (t.amount if t.kind == 'in' else -t.amount)
                continue
            totals[t.kind][key] = totals[t.kind].get(key, 0) + t.amount

        def movements(kind):
            rows = sorted((totals[kind] if kind in totals else conversion).items(),
                          key=lambda item: (item[0][0], item[0][1], currency_key(item[0][2])))
            return [{'company': c, **bot_account_kind(k), 'currency': cur, 'amount': money(v)} for (c, k, cur), v in rows] or None

        # A refill of the cash desk is no payment of its own, but its approval waits for a person like any other.
        requests = list(s.scalars(select(PaymentRequest).where(
            PaymentRequest.account_id.in_(list(all_accounts)),
            or_(PaymentRequest.status == 'pending',
                PaymentRequest.id.not_in(select(CashFunding.request_id).where(CashFunding.mode=='batch'))),
            PaymentRequest.status.in_(['approved', 'pending'])).order_by(PaymentRequest.due_date, PaymentRequest.id)))
        fundings={f.request_id:f for f in s.scalars(select(CashFunding).where(CashFunding.company_id.in_(list(companies))))}

        def request_line(r, label):
            a = all_accounts[r.account_id]
            return {'number': request_number(r), 'company': name[a.company_id], 'currency': a.currency,
                    'amount': money(r.amount), 'purpose': request_purpose(r, fundings.get(r.id), categories),
                    'stage_label':funding_stage_label(fundings.get(r.id),label) if r.status=='approved' else label}

        due = [r for r in requests if r.status == 'approved' and r.due_date <= today]
        marks = decision_marks(s, companies, all_accounts, [r for r in requests if r.status == 'pending'] + due, fundings)
        payments = [request_line(r, f'Просрочено с {r.due_date:%d.%m.%Y}' if r.due_date < today else '') for r in due]
        for r, line in zip(due, payments):
            if r.id in marks:
                line['stage_label'] = ' — '.join(filter(None, (line['stage_label'], 'сейчас некому провести оплату')))
        who = {None: '', 'can_decide': ' — сейчас некому решить', 'decided_by': ' — решает ВрИО'}
        pending = [request_line(r, STAGE_LABELS[approval_stage(r)] + who[next(iter(marks.get(r.id, ())), None)])
                   for r in requests if r.status == 'pending']

        warnings = transit_report_warnings(s,companies,all_accounts,today)
        available = {}
        for a in sorted(open_accounts, key=lambda a: (name[a.company_id], currency_key(a.currency), a.name)):
            state = funds_state(s, a, today)
            key = (a.company_id, a.currency)
            available[key] = available.get(key, 0) + (0 if a.kind in ('transit','block') else state['available'])
            if state['available'] < 0:
                label = mask_digits(a.name, 80)
                if state.get('bank_pending_debits'):
                    message = (f'{label}: доступно {money(state["available"])} {a.currency}; '
                               f'непроведённые списания банка {money(state["bank_pending_debits"])} {a.currency}')
                elif state['reserved']:
                    message = (f'{label}: не хватает {money(-state["available"])} {a.currency} '
                               f'на утверждённые платежи по {today:%d.%m.%Y}')
                else:
                    message = f'{label}: отрицательный остаток {money(state["actual"])} {a.currency}'
                warnings.append({'company': name[a.company_id], 'message': message})
        for (cid, currency), value in sorted(available.items(), key=lambda item: (name[item[0][0]], currency_key(item[0][1]))):
            reserve = s.get(Setting, f'company:{cid}:reserve_{currency}')
            if reserve and int(reserve.value) > 0 and value < int(reserve.value):
                warnings.append({'company': name[cid], 'message':
                                 f'Доступно {money(value)} {currency} — ниже минимального резерва {money(int(reserve.value))} {currency}'})
        month = str(today)[:7]
        for b in s.scalars(select(Budget).where(Budget.month == month, Budget.category_id.in_(list(categories)))
                           .order_by(Budget.category_id, Budget.currency)):
            state = budget_state(s, b.category_id, month, b.currency)
            if state['over']:
                category = s.get(Category, b.category_id)
                warnings.append({'company': name[category.company_id], 'message':
                                 f'Бюджет «{category.name}» за {today:%m.%Y} превышен на '
                                 f'{money(state["used"] - state["limit"])} {b.currency}'})

        result = {'chat_id': chat_id, 'report_date': str(report_date), 'today': str(today),
                  'companies': scope_codes, 'scope_id': scope_id, 'balances': balances, 'income': movements('in'), 'expense': movements('out'),
                  'payments_today': payments, 'pending_approvals': pending, 'warnings': warnings}
        # Сальдо конвертации валют за день (покупка +, продажа −): поле есть только в такие дни.
        if conversion:
            result['conversion'] = movements('conversion')
        # Names are editable. The bot verifies a stable code on every financial row before
        # sending it, while displaying the company's current name unchanged.
        for section in ('balances', 'income', 'expense', 'conversion', 'payments_today', 'pending_approvals', 'warnings'):
            for row in result.get(section) or []:
                row['company_code'] = scope_codes[0]
    audit(list(companies), 'Бот: утренняя сводка', chat_id, f'Группа {chat_id}; сводка за {report_date:%d.%m.%Y}')
    return result


# ---------------------------------------------------------------- daily reports


def begin_report_snapshot(s):
    """A consistent read without taking the financial write lock."""
    if s.get_bind().dialect.name == 'postgresql':
        s.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
    elif s.get_bind().dialect.name == 'sqlite':
        s.connection().exec_driver_sql('BEGIN')


def statement_report_warnings(s, companies, accounts, report_date):
    """Latest confirmed file per account; bank totals never augment ledger totals."""
    from .bank_statement_models import BankStatementBatch, BankStatementLine
    from .bank_statement_guard import accounted_line_ids
    result, seen = [], set()
    batches = s.scalars(select(BankStatementBatch).where(
        BankStatementBatch.company_id.in_(list(companies)),
        BankStatementBatch.account_id.in_(list(accounts)),
        BankStatementBatch.status == 'committed',
        BankStatementBatch.period_to <= report_date,
    ).order_by(BankStatementBatch.period_to.desc(), BankStatementBatch.id.desc()))
    for batch in batches:
        account = accounts[batch.account_id]
        if account.id in seen or account.archived or account.company_id != batch.company_id or account.currency != batch.currency:
            continue
        seen.add(account.id)
        lines = list(s.scalars(select(BankStatementLine).where(
            BankStatementLine.batch_id == batch.id,
            BankStatementLine.company_id == batch.company_id,
            BankStatementLine.account_id == account.id)))
        accounted = accounted_line_ids(s, lines, account)
        pending = [line for line in lines if line.id not in accounted]
        credit = sum(line.amount for line in pending if line.direction == 'in')
        debit = sum(line.amount for line in pending if line.direction == 'out')
        closing = account_balance(s, account, batch.period_to)
        totals_match = (sum(line.amount for line in lines if line.direction == 'in') == batch.credit_total
                        and sum(line.amount for line in lines if line.direction == 'out') == batch.debit_total)
        # 2.45.0: «сверено» is said only when the bank opening EQUALS the book (not merely explained by lines still
        # waiting in earlier statements) — the same answer as before in every state.
        from .bank_statement_carry import opening_carry
        full = (totals_match and batch.source_ready and opening_carry(s, batch, account) == 0 and not pending and closing == batch.closing)
        common = {'company': mask_digits(companies[batch.company_id].name, 80),
                  'company_code': companies[batch.company_id].code}
        messages = [
            f'Сверка выписки №{batch.id} · {mask_digits(account.name, 80)} · {batch.currency} · период с {batch.period_from:%d.%m.%Y} по {batch.period_to:%d.%m.%Y}',
            f'Итоги файла за весь период: начало {money(batch.opening)}; приход {money(batch.credit_total)}; расход {money(batch.debit_total)}; конец {money(batch.closing)} {batch.currency}.',
            f'Состояние: {"сверено" if full else "требует проверки"}. Учтено строк: {len(accounted)} из {len(lines)}. Остаток сайта на конец периода: {money(closing)} {batch.currency}.',
            f'Не учтено / на проверке: приход {money(credit)}; расход {money(debit)} {batch.currency}. Итоги выписки не прибавляются к операциям сайта.',
        ]
        result.extend({**common, 'message': message} for message in messages)
    return result


def daily_summary_payload(s, chat_id, report_date, companies, codes, scope_id, current_day, user_id=None):
    """Posted figures for one date and an explicitly current open request list."""
    names = {cid: mask_digits(c.name, 80) for cid, c in companies.items()}
    accounts = {a.id: a for a in s.scalars(select(Account).where(Account.company_id.in_(list(companies))))}
    categories = {c.id: c.name for c in s.scalars(select(Category).where(Category.company_id.in_(list(companies))))}
    conversion_ids = set(s.scalars(select(Category.id).where(Category.company_id.in_(list(companies)), Category.activity == 'conversion')))
    postings = list(s.scalars(effective_cashflows(s).where(
        Ledger.date == report_date, Ledger.account_id.in_(list(accounts))).order_by(Ledger.id)))
    active_ids = {t.account_id for t in postings} | {t.to_account_id for t in postings if t.to_account_id}
    ordered = sorted((a for a in accounts.values() if a.opening_date <= report_date),
                     key=lambda a: (names[a.company_id], a.kind, currency_key(a.currency), a.name, a.id))
    balances, opening_balances = [], []
    for a in ordered:
        closing = account_balance(s, a, report_date)
        opening = day_start_balance(s, a, report_date)
        if a.archived and not (closing or opening or a.id in active_ids):
            continue
        common = {'company': names[a.company_id], 'company_code': companies[a.company_id].code,
                  **bot_account_kind(a.kind), 'name': mask_digits(a.name, 80), 'account_tail': '', 'currency': a.currency}
        balances.append({**common, 'amount': money(closing)})
        opening_balances.append({**common, 'amount': money(opening)})

    totals = {'in': {}, 'out': {}}
    conversion = {}
    operations = []
    for t in postings:
        a = accounts[t.account_id]
        target = accounts.get(t.to_account_id)
        if t.kind == 'transfer' and (target is None or target.company_id != a.company_id or target.currency != a.currency):
            raise HTTPException(409, 'Для перевода не подтверждены счета одной компании и валюты.')
        if t.kind in totals:
            # Карта и блочный счёт входят в совместимую строку bank той же компании и валюты.
            key = (a.company_id, bot_account_kind(a.kind)['kind'], a.currency)
            if t.category_id in conversion_ids:
                conversion[key] = conversion.get(key, 0) + (t.amount if t.kind == 'in' else -t.amount)
            else:
                totals[t.kind][key] = totals[t.kind].get(key, 0) + t.amount
        operations.append({'company': names[a.company_id], 'company_code': companies[a.company_id].code,
                           'number': mask_digits(t.reference, 80) or f'CF-OP-{t.id}', 'kind': t.kind,
                           'currency': a.currency, 'amount': money(t.amount),
                           'account_name': mask_digits(a.name, 80),
                           'to_account_name': mask_digits(target.name, 80) if target else '',
                           'purpose': mask_digits(' · '.join(x for x in (categories.get(t.category_id, ''), t.note) if x), 200),
                           'date': str(t.date),
                           # 2.52.1: a conversion leg says so itself, so the bot never guesses by its name.
                           # Only on those legs: other operations, and the revision of days without
                           # a conversion, stay exactly as before.
                           **({'conversion': True} if t.kind in totals and t.category_id in conversion_ids else {})})

    def movements(kind):
        rows = sorted((totals[kind] if kind in totals else conversion).items(),
                      key=lambda item: (names[item[0][0]], item[0][1], currency_key(item[0][2])))
        return [{'company': names[cid], 'company_code': companies[cid].code, **bot_account_kind(k),
                 'currency': cur, 'amount': money(value)} for (cid, k, cur), value in rows]

    open_requests = []
    fundings={f.request_id:f for f in s.scalars(select(CashFunding).where(CashFunding.company_id.in_(list(companies))))}
    # A request that refills the cash desk for a group of requests is not an expense of its own, but people still
    # decide, withdraw and receive it on the site: it leaves this list when the cash is in the desk, as there.
    open_rows = list(s.scalars(select(PaymentRequest).where(
        PaymentRequest.account_id.in_(list(accounts)), PaymentRequest.status.in_(['pending', 'approved']),
        PaymentRequest.id.not_in(select(CashFunding.request_id).where(CashFunding.mode=='batch', CashFunding.state=='received')))
                       .order_by(PaymentRequest.due_date, PaymentRequest.id)))
    marks = decision_marks(s, companies, accounts, open_rows, fundings)
    for r in open_rows:
        a = accounts[r.account_id]
        label = STAGE_LABELS[approval_stage(r)] if r.status == 'pending' else (
            f'Просрочено с {r.due_date:%d.%m.%Y}' if r.due_date < current_day else 'Ожидает оплаты')
        funding=fundings.get(r.id)
        if r.status=='approved':label=funding_stage_label(funding,label)
        open_requests.append({'number': request_number(r), 'company': names[a.company_id],
                              'company_code': companies[a.company_id].code, 'currency': a.currency,
                              'amount': money(r.amount), 'purpose': mask_digits(request_purpose(r, funding, categories), 200),
                              'stage_label': label, 'status': r.status, 'due_date': str(r.due_date),
                              # Only such requests carry a mark, and the revision below does not see it.
                              **marks.get(r.id, {})})

    result = {'chat_id': chat_id, 'report_date': str(report_date), 'generated_at': utc_iso(now()),
              'companies': codes, 'scope_id': scope_id, 'balances': balances, 'opening_balances': opening_balances,
              'income': movements('in'), 'expense': movements('out'), 'operations': operations,
              'open_requests': open_requests, 'open_requests_as_of': str(current_day),
              'warnings': statement_report_warnings(s, companies, accounts, report_date)+transit_report_warnings(s,companies,accounts,report_date)}
    if user_id is not None:
        result['user_id'] = user_id
    # Конвертация валют: сальдо обмена по компании и валюте (покупка +, продажа −). Поле есть только в такие дни,
    # поэтому ревизия прежних сводок не меняется: начало + приход − расход + конвертация = конец дня.
    if conversion:
        result['conversion'] = movements('conversion')
    # Recipient routing and access have their own scope checks. A group upgrade
    # or another authorised recipient must not look like a financial correction.
    financial_fields = ('report_date', 'companies', 'balances', 'opening_balances', 'income', 'expense',
                        'operations', 'open_requests', 'open_requests_as_of', 'warnings') + (('conversion',) if conversion else ())
    revision_payload = {key: result[key] for key in financial_fields}
    # Who may decide is no change of money or of a request: appointing a deputy after 20:00 must not send the
    # whole evening report again. The bot adds the marks to the token of its own pages.
    revision_payload['open_requests'] = [{k: v for k, v in row.items() if k not in ('can_decide', 'decided_by')} for row in open_requests]
    result['revision'] = hashlib.sha256(json.dumps(revision_payload, ensure_ascii=False, sort_keys=True,
                                                  separators=(',', ':')).encode('utf-8')).hexdigest()
    return result


@router.get('/api/bot/v1/group-daily-summary')
def group_daily_summary(request: Request, chat_id: int, report_date: date):
    """Daily figures for the group's one active company; keeps the morning API unchanged."""
    authenticate_bot(request)
    current_day = tashkent_today()
    if report_date > current_day:
        raise HTTPException(422, 'Будущая дата отчёта запрещена.')
    with unit() as s:
        group = report_groups(s).get(chat_id)
        codes, _ = group_scope(s, chat_id, group) if group else ([], None)
    if not codes:
        audit(None, 'Бот: группа не разрешена', chat_id, f'Дневной отчёт за {report_date} не выдан')
        raise HTTPException(403, 'Группа не разрешена для дневного отчёта.')
    with unit() as s:
        begin_report_snapshot(s)
        # Resolve the binding again with the financial data: it may have changed
        # since the first check, and its fingerprint must describe these rows.
        group = report_groups(s).get(chat_id)
        codes, scope_id = group_scope(s, chat_id, group) if group else ([], None)
        if not codes:
            raise HTTPException(403, 'Для группы не подключена одна активная компания.')
        companies = {c.id: c for c in s.scalars(select(Company).where(Company.active.is_(True)))
                     if c.code.upper() in codes}
        if not companies:
            raise HTTPException(403, 'Для группы не найдено активной компании.')
        result = daily_summary_payload(s, chat_id, report_date, companies, codes, scope_id, current_day)
    audit(list(companies), 'Бот: дневной отчёт группы', chat_id, f'Группа {chat_id}; отчёт за {report_date:%d.%m.%Y}')
    return result


@router.get('/api/bot/v1/group-statement-reconciliation')
def group_statement_reconciliation(request: Request, chat_id: int, report_date: date):
    """Confirmed statements for one company and one bank day; this endpoint never posts money."""
    from .bank_statement_models import BankStatementBatch, BankStatementLine
    from .bank_statement_expenses import expense_annotations
    from .bank_statement_interest import PRINCIPAL, exact_loan_interest
    from .bank_statement_cash_funding import (MATCHED as CASH_FUNDING_MATCHED,
        _CASH as CASH_WITHDRAWAL_TEXT, accounted_funding_line_ids, binding as cash_funding_binding)

    authenticate_bot(request)
    if report_date >= tashkent_today():
        raise HTTPException(422, 'Сверка доступна за прошедший день.')
    with unit() as s:
        begin_report_snapshot(s)
        group = report_groups(s).get(chat_id)
        codes, scope_id = group_scope(s, chat_id, group) if group else ([], None)
        if not codes:
            raise HTTPException(403, 'Для группы не подключена одна активная компания.')
        codes = [code.upper() for code in codes]
        company = next((c for c in s.scalars(select(Company).where(Company.active.is_(True)))
                        if c.code.upper() == codes[0]), None)
        if company is None:
            raise HTTPException(403, 'Компания группы недоступна.')
        # No archive timestamp exists: include archived accounts opened by the
        # report date so coverage never falsely claims a complete bank history.
        accounts = list(s.scalars(select(Account).where(Account.company_id == company.id,
            Account.kind == 'bank', Account.opening_date <= report_date).order_by(Account.id)))
        batches = list(s.scalars(select(BankStatementBatch).where(
            BankStatementBatch.company_id == company.id, BankStatementBatch.status == 'committed',
            BankStatementBatch.period_from <= report_date, BankStatementBatch.period_to >= report_date)))
        # Use the real active administrator who connected the group for the same
        # request visibility checks as the site's statement screen. Configuration-only
        # groups have no such actor: do not guess one or expand their access.
        binding = s.get(TelegramGroup, chat_id) if group['source'] == 'site' else None
        actor = s.get(User, binding.added_by) if binding else None
        if actor is not None and (not actor.active or actor.role != 'admin'):
            actor = None
        periods, missing, expenses = [], [], []
        bank_debits = {}
        conflicted = False
        covered = 0
        # 2.41.0: from the cutoff the old card's statements live on the new card; the old card is not «missing».
        from .bank_statement_identity import bank_moves
        moved = {move.source_id: move.cutoff for move in bank_moves(s, company.id)}
        accounts = [account for account in accounts if not (account.id in moved and report_date >= moved[account.id])]
        for account in accounts:
            matches = [b for b in batches if b.account_id == account.id and b.currency == account.currency]
            name = mask_digits(account.name, 80)
            if not matches:
                missing.append({'company_code': codes[0], 'account_name': name, 'currency': account.currency})
                continue
            covered += 1
            if len(matches) != 1:
                conflicted = True
                continue  # overlapping files: never double count or guess which is authoritative
            batch = matches[0]
            if not batch.source_ready or not batch.balance_matches or batch.declared_totals_match is False:
                conflicted = True
                continue  # a confirmed but structurally inconsistent file needs human review
            periods.append({'company_code': codes[0], 'account_name': name, 'currency': account.currency,
                            'period_from': str(batch.period_from), 'period_to': str(batch.period_to)})
            lines = list(s.scalars(select(BankStatementLine).where(
                BankStatementLine.batch_id == batch.id, BankStatementLine.company_id == company.id,
                BankStatementLine.account_id == account.id, BankStatementLine.date == report_date,
                BankStatementLine.direction == 'out').order_by(BankStatementLine.line)))
            bank_debits[account.id] = lines
            # Annotation considers the entire file, including duplicate fingerprints.
            all_lines = list(s.scalars(select(BankStatementLine).where(
                BankStatementLine.batch_id == batch.id, BankStatementLine.company_id == company.id,
                BankStatementLine.account_id == account.id)))
            annotations = expense_annotations(s, batch, all_lines, actor) if actor else {}
            valid_funding = accounted_funding_line_ids(s, all_lines, account) if actor else set()
            candidate_requests = list(s.scalars(select(PaymentRequest).where(
                PaymentRequest.account_id == account.id,
                PaymentRequest.status.in_(['pending', 'approved', 'paid']))))
            for line in lines:
                annotation = annotations.get(line.id, {})
                kind = annotation.get('expense_kind', 'unresolved')
                common = {'company_code': codes[0], 'currency': account.currency,
                    'number': mask_digits(line.document_number, 80),
                    'counterparty': mask_digits(line.correspondent_name, 120),
                    'purpose': mask_digits(line.purpose, 200)}
                if line.status == CASH_FUNDING_MATCHED:
                    # One source row may cover both the cash transfer and its fee.
                    # Revalidate linked ledger facts and never count an uncertain or
                    # duplicate row. Metadata is accepted only after that check.
                    duplicate = annotation.get('expense_reason') == 'duplicate_or_overlap' or line.uncertain
                    funding = cash_funding_binding(line) if line.id in valid_funding and not duplicate else None
                    if funding is None:
                        expenses.append({**common, 'kind': 'unresolved', 'amount': money(line.amount), 'countable': False})
                    elif funding['component'] == 'gross':
                        expenses.append({**common, 'kind': 'internal_transfer', 'amount': funding['net_amount'], 'countable': True})
                        if funding['fee_amount'] != '0.00':
                            expenses.append({**common, 'kind': 'bank_fee', 'amount': funding['fee_amount'], 'countable': True})
                    else:
                        expenses.append({**common, 'kind': 'bank_fee' if funding['component'] == 'fee' else 'internal_transfer',
                                         'amount': money(line.amount), 'countable': True})
                    continue
                # A different amount may be a partial or combined payment.
                if kind == 'no_request' and any(
                        (r.counterparty_inn and r.counterparty_inn == line.correspondent_inn) or
                        (r.counterparty and r.counterparty.casefold().strip() == line.correspondent_name.casefold().strip())
                        for r in candidate_requests):
                    kind = 'unresolved'
                if kind == 'no_request' and CASH_WITHDRAWAL_TEXT.search(line.purpose or ''):
                    # Cash movement can be an internal funding transfer; a
                    # description alone does not prove an external payment.
                    kind = 'unresolved'
                # A broad text match cannot prove that a combined debt and
                # interest payment is a pure bank charge.
                if kind == 'bank_interest' and (PRINCIPAL.search(line.purpose or '') or
                        not exact_loan_interest(batch, line)):
                    kind = 'unresolved'
                if kind == 'bank_fee' and annotation.get('expense_evidence') == 'explicit_bank_fee':
                    kind = 'unresolved'  # broad description alone is not confirmed commission
                expenses.append({**common, 'kind': kind, 'amount': money(line.amount),
                    'countable': annotation.get('expense_reason') != 'duplicate_or_overlap' and not line.uncertain})
        # A currently open request with any historical ledger link is ambiguous:
        # a reversal or correction must not be presented as a definite balance.
        # Cash and archived accounts can have overdue requests too; the bank
        # statement coverage calculation above uses active bank accounts only.
        request_accounts = {a.id: a for a in s.scalars(select(Account).where(Account.company_id == company.id))}
        account_ids = list(request_accounts)
        unpaid = []
        for item in s.scalars(select(PaymentRequest).where(PaymentRequest.account_id.in_(account_ids),
                PaymentRequest.due_date == report_date, PaymentRequest.status.in_(['pending', 'approved']),
                PaymentRequest.id.not_in(select(CashFunding.request_id).where(CashFunding.mode=='batch')))
                .order_by(PaymentRequest.id)):
            account = request_accounts[item.account_id]
            has_link = s.scalar(select(Ledger.id).where(Ledger.request_id == item.id).limit(1)) is not None
            # A bank debit can indicate a full or partial payment that has not
            # yet been posted on the site.  Never label it definitely unpaid.
            possible_debit = any(
                (item.counterparty_inn and line.correspondent_inn == item.counterparty_inn) or
                (item.counterparty and line.correspondent_name.casefold().strip() == item.counterparty.casefold().strip()) or
                (not item.counterparty_inn and line.amount == item.amount)
                for line in bank_debits.get(account.id, []))
            # Bank evidence is unavailable for cash and for accounts without
            # an accepted statement covering this day; absence is not proof.
            uncertain = has_link or possible_debit or account.id not in bank_debits
            unpaid.append({'company_code': codes[0], 'number': request_number(item), 'amount': None if uncertain else money(item.amount),
                'request_amount': money(item.amount),
                'currency': account.currency, 'status': 'needs_review' if uncertain else item.status,
                'due_date': str(item.due_date)})
        state = 'needs_review' if conflicted or (covered and actor is None) else ('confirmed' if covered else 'missing')
        generated = utc_iso(now())
        result = {'chat_id': chat_id, 'report_date': str(report_date), 'company_code': codes[0],
            'company_name': mask_digits(company.name, 80), 'companies': codes, 'scope_id': scope_id,
            'statement_state': state, 'coverage': 'partial' if missing else 'all',
            'statement_periods': periods, 'missing_accounts': missing, 'expenses': expenses,
            'unpaid_requests': unpaid}
        result['revision'] = hashlib.sha256(json.dumps(result, ensure_ascii=False, sort_keys=True,
            separators=(',', ':')).encode('utf-8')).hexdigest()
        result['generated_at'] = generated
        result['unpaid_as_of'] = generated
        return result


def director_report_companies(s, user):
    """Only an explicit, active company director can request a private report.

    General export rights, holding administrator rights and temporary delegation
    do not grant this access. Every private endpoint and /access use this helper.
    """
    if user is None or not user.active or user.must_change_password:
        return []
    from .requests_api import member_role
    return [c for c in s.scalars(select(Company).where(Company.active.is_(True), Company.code != SERVICE_CODE)
                                .order_by(Company.code, Company.id)) if member_role(s, c.id, user) == 'director']


@router.get('/api/bot/v1/director-report-companies')
def list_director_report_companies(request: Request, telegram_user_id: int = Query(gt=0, lt=2**53)):
    authenticate_bot(request)
    with unit() as s:
        user = linked_user(s, telegram_user_id)
        if user is None or user.must_change_password:
            return {'linked': False, 'user_id': None, 'companies': []}
        return {'linked': True, 'user_id': user.id,
                'companies': [{'id': c.id, 'code': c.code, 'name': mask_digits(c.name, 80)}
                              for c in director_report_companies(s, user)]}


@router.get('/api/bot/v1/director-daily-summary')
def director_daily_summary(request: Request, report_date: date,
                           telegram_user_id: int = Query(gt=0, lt=2**53), company_id: int = Query(gt=0)):
    authenticate_bot(request)
    current_day = tashkent_today()
    if report_date > current_day:
        raise HTTPException(422, 'Будущая дата отчёта запрещена.')
    with unit() as s:
        begin_report_snapshot(s)
        user = linked_user(s, telegram_user_id)
        eligible = {c.id: c for c in director_report_companies(s, user)}
        company = eligible.get(company_id)
        if company is None:
            raise HTTPException(403, 'Личный финансовый отчёт доступен только действующему директору этой компании.')
        code = company.code
        scope_id = hashlib.sha256(f'director-report:{telegram_user_id}|{user.id}|{company.id}|{code.upper()}|director'.encode()).hexdigest()[:16]
        result = daily_summary_payload(s, telegram_user_id, report_date, {company.id: company}, [code], scope_id,
                                       current_day, user_id=user.id)
    audit([company_id], 'Бот: личный отчёт директора', user.id, f'Отчёт за {report_date:%d.%m.%Y}', user_id=user.id)
    return result


# ---------------------------------------------------------------- pending requests

def company_role_of(user, company, members):
    """The user's role in this company, by the same rule as security.scope_user and
    company_scope.available_companies: the founder only reads; everybody else, holding
    administrators included, acts only through a role explicitly assigned in this company
    (users.role never widens access), and staff never in the service company."""
    assigned = members.get(company.id, {})
    if user.role == 'founder':
        return None
    if user.role != 'admin' and company.code == SERVICE_CODE:
        return None
    role = assigned.get(user.id)
    if role not in COMPANY_ROLES:
        return None
    return role if can_open(user, company, members) else None


def can_open(user, company, members):
    """Whether the site lets the user select this company at all (company_scope.available_companies):
    a holding administrator any active company, a founder none for acting, staff exactly the one
    business company of their single valid assignment. Assignments in several companies suspend
    access until an administrator decides (access.staff_company_ids), so no reminder goes out either."""
    if user.role == 'founder':
        return False
    if user.role == 'admin':
        return True
    if company.code == SERVICE_CODE:
        return False
    mine = [cid for cid, people in members.get('_valid', {}).items() if user.id in people]
    return mine == [company.id]


def roles_in(user, company, members, acting):
    """Роли, в которых пользователь может действовать в компании: своя роль (company_role_of) и
    действующие замещения (ВрИО) в этой компании, как в security.scope_user. Учредитель не действует.
    Замещение считается только там, куда сотрудник может войти на сайте: назначение ВрИО проверяет
    это при создании (requests_api.add_delegation), но потом сотрудника могли назначить во вторую
    компанию или убрать из этой, и сайт закрывает ему доступ раньше, чем истекает срок ВрИО."""
    if user.role=='admin':return {'admin'}
    own = company_role_of(user, company, members)
    roles = {own} if own else set()
    if own == 'sales' and user.role not in ('admin', 'founder'):
        return roles
    if can_open(user, company, members):
        roles |= acting.get((company.id, user.id), set())
    return roles


STAGE_ROLE = {'check': 'accountant', 'finance': 'finance', 'director': 'director'}


def responsible(r, account, company, users, members, acting=None, past=None, funding=None):
    """Stage of an actionable request and the people who can act on it now (app/main.py decide,
    services.check_payer). Nobody else is reminded: a reminder must lead to a possible action.
    Pending requests: accountant check, finance, then the director only when the route snapshot
    requires one; nobody acts twice in one request and nobody who edited it or its files in this round
    (``past`` = services.round_participants; at the finance and director stages also everyone who converted
    the request to currency, 2.39.0). Payment: only when every required stage is done, never by
    its author, editors or financial approvers in any round. A bank or corporate-card checker may pay
    (``past`` = services.all_participants with include_check=False for bank and card payments)."""
    acting = acting or {}
    if r.status == 'pending':
        stage = approval_stage(r)
        role = STAGE_ROLE[stage]
        fits = lambda roles: role in roles
        excluded = participants(r) | (past or set())
    elif r.status == 'approved':
        if not route_complete(r):
            return None, []
        if funding and funding.mode=='batch' and funding.state=='received':
            return None, []  # funding envelope has no independent cash expense
        # The payment channel decides the payer: bank - settlement accountant, cash - cashier.
        if funding and funding.state=='unfunded':
            right='pay_bank';stage='bank_payment'
            excluded=participants(r,include_check=False)|(past or set())
        elif funding and funding.state=='in_transit':
            right='pay_cash';stage='cash_payment';excluded=set()
        elif funding is None or funding.state=='received':
            right = pay_right(account)
            stage = 'cash_payment' if account.kind == 'cash' else 'bank_payment'
            excluded = participants(r, include_check=account.kind not in ('bank', 'card')) | (past or set())
        else:return None,[]
        fits = lambda roles: any(right in PERMS.get(x, ()) for x in roles)
    else:
        return None, []
    return stage, [u for u in users if u.id not in excluded and fits(roles_in(u, company, members, acting))]


def can_work_in(s,user,company,members,acting,*sections):
    """Match the HTTP guard of the personal section settings without mutating a shared bot user."""
    if user.role=='admin':return False
    if user.role=='founder':return False
    from .section_access import defaults,stored
    permissions=set().union(*(PERMS.get(role,set()) for role in roles_in(user,company,members,acting)))
    modes=defaults(permissions)
    for section,mode in stored(s,company.id,user.id).get('sections',{}).items():
        if mode!='default':modes[section]=mode
    return all(modes.get(section)=='edit' for section in sections)


def company_members(s):
    """Assignments of every company: {company: {user: role}}; ``_valid`` keeps the real business ones,
    because a person assigned to several companies works in none (can_open)."""
    business=set(s.scalars(select(Company.id).where(Company.code != SERVICE_CODE)))
    members = {}
    for m in s.scalars(select(CompanyUser)):
        members.setdefault(m.company_id, {})[m.user_id] = m.role
        if m.role in COMPANY_ROLES and m.company_id in business:
            members.setdefault('_valid', {}).setdefault(m.company_id, set()).add(m.user_id)
    return members


def decision_marks(s, companies, accounts, requests, fundings=None):
    """Open requests that the employee of their stage cannot move on, by the rule the site applies to its own button:
    the only director wrote or edited the request, already approved it as acting finance director, lost access to
    «Заявки», or there is no such employee. {id: {'can_decide': False}} when nobody can decide it now,
    {id: {'decided_by': 'acting'}} when only a temporary deputy (ВрИО) can. «Директор — 38» in the group is wrong
    for both: the director has nothing to press. Whoever must change a temporary password still counts: they do it
    themselves at the next sign-in.
    An approved request is marked {'can_decide': False} when nobody can pay it, withdraw or receive its cash: the only
    accountant wrote it, for example (services.check_payer, cash_funding._authorized)."""
    from .services import request_participant_history
    pending = [r for r in requests if r.status == 'pending']
    approved = [r for r in requests if r.status == 'approved']
    if not pending and not approved:
        return {}
    users = list(s.scalars(select(User).where(User.active.is_(True)).order_by(User.id)))
    members, acting = company_members(s), acting_roles(s)
    # Only people who can move a request on in some role, once per company: hundreds of requests are checked against them.
    rights = {'request_check', 'approve', 'pay_bank', 'pay_cash'}
    staff = {company.id: [u for u in users if any(rights & PERMS.get(role, set()) for role in roles_in(u, company, members, acting))]
             for company in companies.values()}
    history = {}
    for start in range(0, len(pending) + len(approved), 200):
        history.update(request_participant_history(s, [r.id for r in (pending + approved)[start:start + 200]])[0])
    able, result = {}, {}

    def works(u, company, *sections):
        key = (u.id, company.id, sections)
        if key not in able:
            able[key] = can_work_in(s, u, company, members, acting, 'requests', *sections)
        return able[key]

    for r in pending:
        account = accounts[r.account_id]
        company = companies[account.company_id]
        past = round_participants(s, r, batch={'participant_history': history})
        if approval_stage(r) != 'check':
            past = set(past) | history[r.id]['converters']
        stage, people = responsible(r, account, company, staff[company.id], members, acting, past)
        people = [u for u in people if works(u, company)]
        if not people:
            result[r.id] = {'can_decide': False}
        elif not any(STAGE_ROLE[stage] in roles_in(u, company, members, {}) for u in people):
            result[r.id] = {'decided_by': 'acting'}
    for r in approved:
        funding = (fundings or {}).get(r.id)
        if funding and funding.state not in ('unfunded', 'in_transit', 'received'):
            continue  # a cancelled withdrawal is only deleted: its own label says so
        account = accounts[r.account_id]
        company = companies[account.company_id]
        from_desk = account.kind == 'cash' and (funding is None or funding.state == 'received')
        past = history[r.id]
        stage, people = responsible(r, account, company, staff[company.id], members, acting, past['all' if from_desk else 'without_check'], funding)
        if stage and from_desk:
            # The accountant who only checked the request may also pay it from the desk; reminders go to another person.
            took_part = participants(r, include_check=False) | past['without_check']
            people += [u for u in staff[company.id] if u.id not in took_part and 'accountant' in roles_in(u, company, members, acting)]
        if not any(works(u, company, 'ledger') for u in people):  # every payment is posted to «Операции»
            result[r.id] = {'can_decide': False}
    return result


def acting_roles(s):
    """Действующие замещения (ВрИО) на сегодня: (компания, пользователь) -> роли.
    Критерий тот же, что у сайта (access.delegation_in_force): заменяемый активен и держит эту роль,
    заместитель допущен в компанию. Запись, оставшаяся после правки мимо сайта или восстановления
    из копии, напоминаний не даёт."""
    from .access import delegation_in_force
    current = tashkent_today()
    acting = {}
    for d in s.scalars(select(Delegation).where(Delegation.revoked_at.is_(None), Delegation.starts_on <= current,
                                                Delegation.ends_on >= current)):
        if d.role in COMPANY_ROLES and delegation_in_force(s, d, current):
            acting.setdefault((d.company_id, d.user_id), set()).add(d.role)
    return acting


def pending_items(s, user_id=None, company_id=None):
    """Requests waiting for an action, one row per responsible person with a linked Telegram,
    ordered by request. With ``user_id`` only that person's rows, chosen by the same rules."""
    origin = os.getenv('PUBLIC_ORIGIN', '').rstrip('/')
    url = origin + '/#requests' if origin.startswith('https://') else ''
    people_query = select(User).where(User.active.is_(True))
    if user_id is not None:
        people_query = people_query.where(User.id == user_id)
    users = list(s.scalars(people_query.order_by(User.id)))
    if not users:
        return []
    company_query = select(Company).where(Company.active.is_(True))
    if company_id is not None:
        company_query = company_query.where(Company.id == company_id)
    companies = {c.id: c for c in s.scalars(company_query)}
    accounts = {a.id: a for a in s.scalars(select(Account).where(Account.company_id.in_(list(companies))))}
    categories = {c.id: c.name for c in s.scalars(select(Category))}
    fundings={f.request_id:f for f in s.scalars(select(CashFunding).where(CashFunding.company_id.in_(list(companies))))}
    links = {link.user_id: link.telegram_user_id for link in s.scalars(select(TelegramLink))}
    members, acting = company_members(s), acting_roles(s)
    able = {}  # one read of the section settings per person and company, not per request
    # Every change of a request (creation, edit, decision, payment reversal) is audited
    # with entity='request'; the latest one is when it entered its current stage.
    entered = {}
    # 2.40.0 и 2.48.0: смена банка оплаты или банка получения наличных не меняет этап заявки и не сбрасывает срок ожидания.
    # Перенос даты согласующим (2.43.0) тоже: после него директору приходило «🆕 Заявка ждёт вашего действия» о его же переносе.
    from .services import CASH_BANK_ACTION, PAYMENT_ACCOUNT_ACTION
    for entity_id, stamp in s.execute(select(Audit.entity_id, func.max(Audit.created_at))
                                      .where(Audit.entity == 'request',
                                             Audit.action.not_in((PAYMENT_ACCOUNT_ACTION, CASH_BANK_ACTION,
                                                                  'Действие по заявке: pay_date')))
                                      .group_by(Audit.entity_id)):
        if str(entity_id).isdigit():
            entered[int(entity_id)] = stamp

    items = []
    current = tashkent_today()
    open_requests = list(s.scalars(select(PaymentRequest).where(PaymentRequest.status.in_(['pending', 'approved']),
                                                               PaymentRequest.account_id.in_(list(accounts))).order_by(PaymentRequest.id)))
    # 2.39.0: кто переводил заявку в валюту, не согласует её — одним запросом на всех, а не по заявке.
    from .services import converters_for
    converters = converters_for(s, [r.id for r in open_requests if r.status == 'pending' and approval_stage(r) != 'check'])
    for r in open_requests:
        if r.status == 'approved' and r.due_date > current:
            continue  # payment is due later; the payer is reminded from the due date
        account = accounts.get(r.account_id)
        company = companies.get(account.company_id) if account else None
        if company is None:
            continue
        funding=fundings.get(r.id)
        include_check=not(funding and funding.state=='unfunded') and account.kind not in ('bank','card')
        past = all_participants(s, r, include_check=include_check) if r.status == 'approved' else round_participants(s, r)
        if r.id in converters:
            past = set(past) | converters[r.id]
        stage, people = responsible(r, account, company, users, members, acting, past,funding)
        # The site refuses an action in a section that is hidden or only for looking: no reminder about it either.
        # Every payment is posted to «Операции», a corporate card too.
        sections=('requests','ledger') if r.status=='approved' else ('requests',)
        for u in people:
            if (u.id,company.id,sections) not in able:able[(u.id,company.id,sections)]=can_work_in(s,u,company,members,acting,*sections)
        people=[u for u in people if able[(u.id,company.id,sections)]]
        since = entered.get(r.id, r.created_at)
        if r.status == 'approved':
            # Payment waits from the start of the working day it is due, not from the approval.
            since = max(since, datetime.combine(r.due_date, WORKDAY_START) - TASHKENT_OFFSET)
        purpose = mask_digits(f'{categories.get(r.category_id, "")}: {r.purpose}', 200)
        if funding and r.status=='approved' and funding.state=='unfunded':
            # User text was masked above. These trusted calculated amounts
            # must remain readable and must not be masked a second time.
            purpose=(f'Банк {money(funding.gross_amount)} {account.currency}; наличными {money(funding.net_amount)}; '
                     f'комиссия {money(funding.fee_amount)}. '+purpose)
            if len(purpose)>200:purpose=purpose[:199].rstrip()+'…'
        for u in people:
            if u.id not in links:
                continue  # nobody to write to; linking is up to the user
            items.append({'request_id': r.id, 'number': request_number(r), 'status': r.status,
                          'stage': stage, 'stage_label':funding_stage_label(funding,STAGE_LABELS[stage]) if r.status=='approved' else STAGE_LABELS[stage],
                          'assignee_user_id': u.id, 'assignee_telegram_id': links[u.id],
                          'stage_entered_at': utc_iso(since),
                          'company': company.name, 'company_code': company.code, 'amount': money(r.amount), 'currency': account.currency,
                          'purpose': purpose, 'url': url,
                          **({'funding_gross_amount':money(funding.gross_amount),'funding_fee_amount':money(funding.fee_amount),
                              'funding_state':funding.state} if funding else {})})
    return items


@router.get('/api/bot/v1/pending-requests')
def pending_requests(request: Request):
    authenticate_bot(request)
    with unit() as s:
        # A resume between the two reads must not make both the live list and
        # the paused snapshot disappear from the bot's complete-list response.
        # Establish one read snapshot before any query, without a write lock.
        if s.get_bind().dialect.name == 'sqlite':
            s.connection().exec_driver_sql('BEGIN')
        else:
            s.connection(execution_options={'isolation_level':'REPEATABLE READ'})
        items = pending_items(s)
        # Keep paused reminder identities in the legacy complete-list contract:
        # missing identities would cause the deployed bot to remove old reminders.
        # Values are redacted on suspension; /access still refuses delivery.
        inactive = list(s.scalars(select(Company).where(Company.active.is_(False),Company.code!=SERVICE_CODE)))
        for company in inactive:
            row=s.get(Setting,f'inactive_reminder_snapshot:{company.id}')
            if row:
                items.extend(json.loads(row.value))
    audit(None, 'Бот: заявки для напоминаний', '', f'Строк: {len(items)}')
    return {'items': items}


# ---------------------------------------------------------------- Telegram user (private chat buttons)

def linked_user(s, telegram_user_id):
    """The active site user this Telegram account is linked to, or None."""
    link = s.scalar(select(TelegramLink).where(TelegramLink.telegram_user_id == telegram_user_id))
    user = s.get(User, link.user_id) if link else None
    return user if user is not None and user.active else None


@router.get('/api/bot/v1/telegram-users/{telegram_user_id}')
def telegram_user(request: Request, telegram_user_id: int = Path(gt=0, lt=2**53)):
    """«📋 Мои заявки» / «👤 Моя привязка»: who pressed the button and what waits for them."""
    authenticate_bot(request)
    with unit() as s:
        user = linked_user(s, telegram_user_id)
        if user is None:
            result = {'linked': False, 'user_id': None, 'name': None, 'is_admin': False, 'items': []}
        else:
            result = {'linked': True, 'user_id': user.id, 'name': user.name, 'is_admin': user.role == 'admin',
                      'items': pending_items(s, user.id)}
    if result['linked']:
        audit(None, 'Бот: заявки пользователя', result['user_id'], f'Строк: {len(result["items"])}',
              user_id=result['user_id'])
    else:
        audit(None, 'Бот: заявки пользователя', '', 'Telegram не привязан к активному пользователю')
    return result


@router.get('/api/bot/v1/access')
def access_check(request: Request, chat_id: int | None = Query(default=None, gt=-2**63, lt=0),
                 telegram_user_id: int | None = Query(default=None, gt=0, lt=2**53)):
    """Lightweight rights check before the bot re-sends stored parts of a message (a long summary,
    a list of requests). The bot compares ``companies`` with the ones the message was built for and
    drops the parts whose company is no longer allowed. No journal row: this call is frequent and
    changes nothing. Both parameters are optional but at least one is required."""
    authenticate_bot(request)
    if chat_id is None and telegram_user_id is None:
        raise HTTPException(422, 'Укажите chat_id группы или telegram_user_id.')
    result = {'checked_at': utc_iso(now()), 'group': None, 'user': None}
    with unit() as s:
        if chat_id is not None:
            # The same scope as the summary and the group list carry: a stored group left without
            # active companies is not allowed, and scope_id lets the bot compare with its snapshot.
            group = report_groups(s).get(chat_id)
            codes, scope_id = group_scope(s, chat_id, group) if group else ([], None)
            result['group'] = {'chat_id': chat_id, 'allowed': bool(codes), 'companies': codes, 'scope_id': scope_id}
        if telegram_user_id is not None:
            user = linked_user(s, telegram_user_id)
            if user is None:
                result['user'] = {'linked': False, 'user_id': None, 'is_admin': False, 'companies': [], 'director_companies': []}
            else:
                from . import access
                if user.role in ('admin', 'founder'):
                    codes = sorted(c.code for c in access.business_companies(s).values())
                else:
                    companies = access.business_companies(s)
                    codes = sorted(companies[i].code for i in access.staff_company_ids(s, user))
                result['user'] = {'linked': True, 'user_id': user.id, 'is_admin': user.role == 'admin', 'companies': codes,
                                  'director_companies': [c.code for c in director_report_companies(s, user)]}
    return result


# ---------------------------------------------------------------- summary groups connected from Telegram

class GroupCodeIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    chat_id: int = Field(gt=-2**63, lt=0)
    company_code: str = Field(min_length=1, max_length=40)


class GroupRegisterIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    code: str = Field(max_length=128)
    chat_id: int = Field(gt=-2**63, lt=0)
    title: str = Field(default='', max_length=255)
    telegram_user_id: int = Field(gt=0, lt=2**53)


GROUP_CODE_REFUSAL = 'Код регистрации не найден, истёк или не подходит для этой группы.'


def group_code_hash(code):
    return digest('telegram-group-registration:' + code.strip().upper())


def check_registration_scope(s, chat_id, company_code):
    """Never replace server settings or switch a connected group to a different company.
    Called under the write guard on both issuance and consumption, so a concurrent change
    cannot widen the group scope between the two steps."""
    if chat_id in config_groups():
        raise HTTPException(409, 'Эта группа задана в настройках сервера (BOT_REPORT_GROUPS).')
    group = report_groups(s).get(chat_id)
    if group is not None and group['companies'] != {company_code}:
        raise HTTPException(409, 'Группа уже подключена к другой компании. Сначала отключите её на сайте.')


@router.post('/api/admin/telegram-group-codes')
def issue_group_registration_code(data: GroupCodeIn, request: Request):
    """A site administrator authorizes one group and one company for ten minutes.
    No personal Telegram link is needed; the plaintext code is returned only here."""
    with unit(True) as s:
        user, _ = session_user(s, request, 'users')
        require_holding_admin(user)
        company = chosen_companies(s, [data.company_code])[0]
        check_registration_scope(s, data.chat_id, company.code)
        code = ''.join(secrets.choice(CODE_ALPHABET) for _ in range(20))
        expires_at = now() + CODE_TTL
        s.execute(delete(TelegramGroupCode).where(TelegramGroupCode.chat_id == data.chat_id))
        s.add(TelegramGroupCode(code_hash=group_code_hash(code), chat_id=data.chat_id,
                               company_id=company.id, issued_by=user.id, expires_at=expires_at))
        journal_group(s, {company.code}, 'Выдан код регистрации Telegram-группы', data.chat_id,
                      'Одноразовый код выдан на 10 минут', user.id)
        return {'code': code, 'chat_id': data.chat_id, 'company_code': company.code,
                'company_name': company.name, 'expires_at': utc_iso(expires_at)}


@router.post('/api/bot/v1/report-groups/register')
def register_report_group(data: GroupRegisterIn, request: Request):
    """Consume an authorization from the site. The authenticated bot verifies that the
    Telegram actor is an administrator/owner of this chat; that actor need not have a site
    account or personal Telegram link. The site authority belongs to the code issuer."""
    authenticate_bot(request)
    code = data.code.upper()
    if not re.fullmatch('[' + CODE_ALPHABET + ']{20}', code):
        raise HTTPException(403, GROUP_CODE_REFUSAL)
    with unit(True) as s:
        pending = s.get(TelegramGroupCode, group_code_hash(code))
        if pending is None or pending.expires_at <= now() or pending.chat_id != data.chat_id:
            raise HTTPException(403, GROUP_CODE_REFUSAL)
        issuer = s.get(User, pending.issued_by)
        company = s.get(Company, pending.company_id)
        if (issuer is None or not issuer.active or issuer.role != 'admin' or issuer.must_change_password
                or company is None or not company.active or company.code.upper() == SERVICE_CODE):
            raise HTTPException(403, GROUP_CODE_REFUSAL)
        check_registration_scope(s, data.chat_id, company.code)
        # A forwarded code must not be copied into the stored title or audit text.
        title = re.sub(re.escape(code), '[код скрыт]', data.title, flags=re.IGNORECASE)
        title = mask_digits(title, 255)
        row = s.get(TelegramGroup, data.chat_id)
        if row is None:
            row = TelegramGroup(chat_id=data.chat_id, title=title, companies=company.code,
                                added_by=issuer.id, added_at=now())
            s.add(row)
        else:
            row.title, row.companies = title, company.code
            row.added_by, row.added_at = issuer.id, now()
        s.delete(pending)
        journal_group(s, {company.code}, 'Telegram-группа зарегистрирована', data.chat_id,
                      'Подключена одноразовым кодом; компания: ' + company.code, issuer.id)
        return {'registered': True, 'chat_id': data.chat_id,
                'companies': [company.code], 'company_names': [company.name]}

class GroupIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    chat_id: int = Field(gt=-2**63, lt=2**63)
    title: str = Field(default='', max_length=255)
    companies: list[str] = Field(min_length=1, max_length=1)
    telegram_user_id: int = Field(gt=0, lt=2**53)


class GroupRemoveIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    chat_id: int = Field(gt=-2**63, lt=2**63)
    telegram_user_id: int = Field(gt=0, lt=2**53)


def require_group(chat_id):
    if chat_id >= 0:
        raise HTTPException(422, 'Сводку можно подключить только к группе Telegram: её ID отрицательный.')


def active_codes(s):
    """Upper-case code → active company."""
    return {c.code.upper(): c for c in s.scalars(select(Company).where(Company.active.is_(True)))}


def group_state(s, chat_id, user):
    """GET /report-groups/{chat_id} as seen by ``user``, the site user who pressed the button (or None)."""
    group = report_groups(s).get(chat_id)
    active = active_codes(s)
    codes, _ = group_scope(s, chat_id, group) if group else ([], None)
    can_manage = user is not None and user.role == 'admin' and (group is None or group['source'] != 'config')
    choices = []
    if can_manage:
        choices = [{'code': c.code, 'name': c.name} for c in sorted(active.values(), key=lambda c: (c.name, c.code))
                   if c.code.upper() != SERVICE_CODE]
    return {'chat_id': chat_id, 'connected': group is not None, 'source': group['source'] if group else None,
            'companies': codes,
            'can_manage': can_manage, 'choices': choices}


REFUSALS = {403: 'Настраивать сводку может только администратор холдинга с привязанным Telegram.',
            409: 'Эта группа задана в настройках сайта (BOT_REPORT_GROUPS) и из Telegram не меняется.'}


def group_manager(s, chat_id, telegram_user_id):
    """(user, refusal): refusal is None when this person may change the group, else (status, reason)."""
    user = linked_user(s, telegram_user_id)
    if user is None:
        return None, (403, 'Telegram не привязан к активному пользователю')
    if user.role != 'admin':
        return user, (403, 'Не администратор холдинга')
    if chat_id in config_groups():
        return user, (409, 'Группа задана в BOT_REPORT_GROUPS')
    return user, None


def check_manager(chat_id, telegram_user_id):
    """Refusals are audited here, outside the write transaction (audit() opens its own)."""
    with unit() as s:
        user, refusal = group_manager(s, chat_id, telegram_user_id)
    if refusal:
        audit(None, 'Бот: отказ в настройке группы', chat_id, refusal[1], user_id=user.id if user else None)
        raise HTTPException(refusal[0], REFUSALS[refusal[0]])


def locked_manager(s, chat_id, telegram_user_id):
    """The same check again under the write lock, in case access changed a moment ago."""
    user, refusal = group_manager(s, chat_id, telegram_user_id)
    if refusal:
        raise HTTPException(refusal[0], REFUSALS[refusal[0]])
    return user


def chosen_companies(s, codes):
    """Validated selection → active companies in the requested order."""
    if len(codes) != 1:
        raise HTTPException(422, 'Для одной Telegram-группы выберите ровно одну компанию.')
    active, known, chosen = active_codes(s), {c.code.upper() for c in s.scalars(select(Company))}, []
    for raw in codes:
        code = raw.strip().upper()
        label = mask_digits(raw, 40) or '(пусто)'
        if code == SERVICE_CODE:
            raise HTTPException(422, 'Служебное пространство «Не распределено» нельзя подключить к сводке.')
        if code not in known:
            raise HTTPException(422, f'Компания «{label}» не найдена.')
        if code not in active:
            raise HTTPException(422, f'Компания «{label}» отключена.')
        if active[code] in chosen:
            raise HTTPException(422, f'Компания «{label}» указана дважды.')
        chosen.append(active[code])
    return chosen


def group_detail(title, chat_id, codes, before=None):
    """Audit text: the group and its companies, never its members."""
    text = (f'Группа «{title}» ({chat_id})' if title else f'Группа {chat_id}') + '; компании: ' + ', '.join(sorted(codes))
    if before is not None:
        text += '; было: ' + (', '.join(sorted(before)) or '—')
    return text


def company_ids(s, codes):
    """Ids of these companies, inactive ones included, so each company journal shows the change."""
    wanted = {c.upper() for c in codes}
    return sorted(c.id for c in s.scalars(select(Company)) if c.code.upper() in wanted)


def journal_group(s, codes, action, chat_id, detail, user_id=None):
    """One audit row per company of the group, inside the caller's transaction.

    A plain INSERT on purpose: the change concerns every company of the group, while a browser
    session (e.g. editing a user) is scoped to the selected company and company_scope refuses
    ORM rows of the other companies."""
    s.execute(insert(Audit.__table__), [
        {'company_id': company_id, 'user_id': user_id, 'action': action, 'entity': 'telegram_group',
         'entity_id': str(chat_id), 'detail': detail}
        for company_id in company_ids(s, codes) or [None]])


def drop_group(s, row, action, user_id=None, reason=''):
    """Delete a stored group and record it in the journal of each of its companies."""
    chat_id, codes = row.chat_id, stored_codes(row)
    detail = group_detail(row.title, chat_id, codes) + (f'; {reason}' if reason else '')
    s.delete(row)
    journal_group(s, codes, action, chat_id, detail, user_id)


def drop_groups_of(s, user, actor):
    """A group connected from Telegram lives only while the holding administrator who connected
    it could still manage it: called whenever a user's role or active flag changes (main.edit_user)."""
    if user.active and user.role == 'admin':
        return 0
    reason = 'отключён' if not user.active else 'больше не администратор холдинга'
    rows = list(s.scalars(select(TelegramGroup).where(TelegramGroup.added_by == user.id)
                          .order_by(TelegramGroup.chat_id)))
    for row in rows:
        drop_group(s, row, 'Telegram-группа отключена', actor.id if actor else None,
                   f'автоматически: подключивший её {user.name} {reason}')
    return len(rows)


def drop_shadowed_groups():
    """Startup: a stored group whose chat id is now fixed in BOT_REPORT_GROUPS is removed, so that
    deleting the entry later cannot bring back the old, possibly wider company list. Idempotent."""
    configured = list(config_groups())
    if not configured:
        return 0
    shadowed = select(TelegramGroup).where(TelegramGroup.chat_id.in_(configured)).order_by(TelegramGroup.chat_id)
    with unit() as s:
        if s.scalar(shadowed.limit(1)) is None:
            return 0
    with unit(True) as s:
        rows = list(s.scalars(shadowed))
        for row in rows:
            drop_group(s, row, 'Telegram-группа заменена настройкой сервера', None,
                       'группа задана в BOT_REPORT_GROUPS')
    if rows:
        logging.warning('BOT_REPORT_GROUPS: removed %d Telegram group(s) connected from Telegram under the same id', len(rows))
    return len(rows)


def drop_orphan_groups():
    """Startup: remove stored groups whose connecting administrator is gone, disabled or no longer a
    holding administrator (report_groups already ignores them). Idempotent."""
    owners = select(User.id).where(User.active.is_(True), User.role == 'admin')
    orphans = (select(TelegramGroup).where(or_(TelegramGroup.added_by.is_(None), TelegramGroup.added_by.not_in(owners)))
               .order_by(TelegramGroup.chat_id))
    with unit() as s:
        if s.scalar(orphans.limit(1)) is None:
            return 0
    with unit(True) as s:
        rows = list(s.scalars(orphans))
        for row in rows:
            drop_group(s, row, 'Telegram-группа отключена', None,
                       'автоматически: у группы нет действующего администратора холдинга, который её подключил')
    if rows:
        logging.warning('Telegram groups: removed %d group(s) without an active connecting administrator', len(rows))
    return len(rows)


@router.get('/api/bot/v1/report-groups')
def list_report_groups(request: Request):
    """Every connected group with its active companies: the bot sends the morning summary by this list."""
    authenticate_bot(request)
    items = []
    with unit() as s:
        for chat_id, group in sorted(report_groups(s).items()):
            codes, scope_id = group_scope(s, chat_id, group)
            if codes:
                items.append({'chat_id': chat_id, 'title': group['title'], 'companies': codes,
                              'source': group['source'], 'scope_id': scope_id})
    audit(None, 'Бот: группы сводки', '', f'Групп: {len(items)}')
    return {'items': items}


@router.get('/api/bot/v1/report-groups/{chat_id}/scope')
def report_group_scope(request: Request, chat_id: int):
    """What the group may receive right now: the bot asks before every part of a stored summary it
    sends again (after a refusal, a lost answer or a restart) and stops when the answer differs from
    the scope stored with the snapshot. A group that is no longer allowed — removed, its companies
    switched off, the administrator who connected it disabled or demoted — answers 200 with
    allowed=false, so the bot can tell "not allowed any more" (stop, record) from "could not check"
    (a 5xx or no connection: postpone the financial message)."""
    authenticate_bot(request)
    require_group(chat_id)
    with unit() as s:
        group = report_groups(s).get(chat_id)
        codes, scope_id = group_scope(s, chat_id, group) if group else ([], None)
    if not codes:
        audit(None, 'Бот: группа не разрешена', chat_id, 'Проверка области доступа перед отправкой сохранённой сводки')
        return {'chat_id': chat_id, 'allowed': False, 'companies': [], 'scope_id': None, 'source': None}
    return {'chat_id': chat_id, 'allowed': True, 'companies': codes, 'scope_id': scope_id, 'source': group['source']}


@router.get('/api/bot/v1/report-groups/{chat_id}')
def get_report_group(request: Request, chat_id: int, telegram_user_id: int = Query(gt=0, lt=2**53)):
    authenticate_bot(request)
    require_group(chat_id)
    with unit() as s:
        user = linked_user(s, telegram_user_id)
        result = group_state(s, chat_id, user)
    audit(None, 'Бот: настройки группы', chat_id, 'Подключена' if result['connected'] else 'Не подключена',
          user_id=user.id if user else None)
    return result


@router.post('/api/bot/v1/report-groups')
def save_report_group(data: GroupIn, request: Request):
    """Connect one company or update its group; changing the company needs an explicit disconnect."""
    authenticate_bot(request)
    require_group(data.chat_id)
    check_manager(data.chat_id, data.telegram_user_id)
    title = ' '.join(data.title.split())
    with unit(True) as s:
        user = locked_manager(s, data.chat_id, data.telegram_user_id)
        codes = [c.code.upper() for c in chosen_companies(s, data.companies)]
        row = s.get(TelegramGroup, data.chat_id)
        if row is not None and stored_codes(row) != set(codes):
            raise HTTPException(422, 'Группа уже закреплена за другой компанией. '
                                'Сначала отключите её на сайте и создайте новый код регистрации.')
        if row is None:
            before, owner = None, user.id
            row = TelegramGroup(chat_id=data.chat_id, title=title, companies=','.join(codes), added_by=user.id, added_at=now())
            s.add(row)
            action, affected = 'Telegram-группа подключена', set(codes)
        else:
            before, owner = stored_codes(row), row.added_by
            row.title = title or row.title
            row.companies = ','.join(codes)
            # The group now depends on this administrator: another admin can take a group over.
            row.added_by = user.id
            action, affected = 'Telegram-группа изменена', before | set(codes)
        detail = group_detail(row.title, data.chat_id, codes, before)
        if owner != user.id:
            detail += f'; теперь группа закреплена за {user.name}'
        journal_group(s, affected, action, data.chat_id, detail, user.id)
        s.flush()
        return group_state(s, data.chat_id, user)


@router.post('/api/bot/v1/report-groups/remove')
def remove_report_group(data: GroupRemoveIn, request: Request):
    """Stop the morning summary for a group connected from Telegram."""
    authenticate_bot(request)
    require_group(data.chat_id)
    check_manager(data.chat_id, data.telegram_user_id)
    with unit(True) as s:
        user = locked_manager(s, data.chat_id, data.telegram_user_id)
        row = s.get(TelegramGroup, data.chat_id)
        if row is None:
            s.add(Audit(user_id=user.id, action='Бот: отключение группы', entity='telegram_group',
                        entity_id=str(data.chat_id), detail='Группа не была подключена'))
            return {'removed': False}
        drop_group(s, row, 'Telegram-группа отключена', user.id)
        return {'removed': True}


class MigrateIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    from_chat_id: int = Field(gt=-2**63, lt=0)
    to_chat_id: int = Field(gt=-2**63, lt=0)


@router.post('/api/bot/v1/report-groups/migrate')
def migrate_report_group(data: MigrateIn, request: Request):
    """Telegram turned a basic group into a supergroup and gave it a new id: the connection moves
    with its companies, title, author and date."""
    authenticate_bot(request)
    old_id, new_id = data.from_chat_id, data.to_chat_id
    if old_id == new_id:
        raise HTTPException(422, 'Старый и новый ID группы совпадают.')
    pair = f'Группа {old_id} → {new_id}'
    if old_id in config_groups() or new_id in config_groups():
        audit(None, 'Бот: перенос группы отклонён', new_id, pair + ': задана в BOT_REPORT_GROUPS')
        raise HTTPException(409, 'Группа задана в настройках сервера (BOT_REPORT_GROUPS) и из Telegram не меняется.')
    with unit(True) as s:
        old = s.get(TelegramGroup, old_id)
        taken = old is not None and s.get(TelegramGroup, new_id) is not None
        if old is not None and not taken:
            codes, title = stored_codes(old), old.title
            moved = TelegramGroup(chat_id=new_id, title=title, companies=old.companies,
                                  added_by=old.added_by, added_at=old.added_at)
            s.delete(old)
            s.flush()
            s.add(moved)
            journal_group(s, codes, 'Telegram-группа перенесена', new_id,
                          group_detail(title, new_id, codes) + f'; стала супергруппой, прежний ID {old_id}')
    if old is None:
        audit(None, 'Бот: перенос группы', new_id, pair + ': старая группа не была подключена кнопкой')
        return {'migrated': False}
    if taken:
        audit(None, 'Бот: перенос группы отклонён', new_id, pair + ': новая группа уже подключена')
        raise HTTPException(409, 'Новая группа уже подключена к сводке.')
    return {'migrated': True}


# ---------------------------------------------------------------- summary groups on the site («Пользователи»)

def require_holding_admin(user):
    if user.role != 'admin':
        raise HTTPException(403, 'Telegram-группы сводки видит и отключает только администратор холдинга.')


@router.get('/api/telegram-groups')
def site_report_groups(request: Request):
    """Every group that receives the morning summary, for the holding administrators on the site.
    The list is holding-wide whatever company is selected on the page."""
    with unit() as s:
        user, _ = session_user(s, request)
        require_holding_admin(user)
        companies = {c.code.upper(): c for c in s.scalars(select(Company))}
        stored = {g.chat_id: g for g in s.scalars(select(TelegramGroup))}
        names = {u.id: u.name for u in s.scalars(select(User).execution_options(company_unscoped=True))}
        items = []
        for chat_id, group in report_groups(s).items():
            row = stored.get(chat_id) if group['source'] == 'site' else None
            listed = [{'code': companies[c].code, 'name': companies[c].name, 'active': companies[c].active}
                      if c in companies else {'code': c, 'name': c, 'active': False} for c in group['companies']]
            items.append({'chat_id': chat_id, 'title': group['title'], 'source': group['source'],
                          'companies': sorted(listed, key=lambda c: (c['name'].casefold(), c['code'])),
                          'added_by': names.get(row.added_by) if row else None,
                          'added_at': utc_iso(row.added_at) if row else None,
                          'can_remove': row is not None})
    items.sort(key=lambda g: (not g['title'], g['title'].casefold(), g['chat_id']))  # untitled last
    return {'items': items}


@router.delete('/api/telegram-groups/{chat_id}')
def site_remove_report_group(request: Request, chat_id: int = Path(gt=-2**63, lt=0)):
    """Disconnect a group connected from Telegram, e.g. one whose chat no longer exists."""
    with unit(True) as s:
        user, _ = session_user(s, request)
        require_holding_admin(user)
        if chat_id in config_groups():
            raise HTTPException(409, 'Эта группа задана в настройках сервера (BOT_REPORT_GROUPS); '
                                     'отключить её может только технический администратор.')
        row = s.get(TelegramGroup, chat_id)
        if row is None:
            return {'removed': False}
        drop_group(s, row, 'Telegram-группа отключена', user.id, 'отключена на сайте')
        return {'removed': True}


# ---------------------------------------------------------------- Telegram link

class LinkIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    code: str = Field(min_length=6, max_length=16, pattern=r'^[A-Za-z0-9]+$')
    telegram_user_id: int = Field(gt=0, lt=2**53)


def code_hash(code):
    return digest('telegram-link:' + code.strip().upper())


@router.post('/api/bot/v1/telegram-links')
def confirm_telegram_link(data: LinkIn, request: Request):
    authenticate_bot(request)
    with unit(True) as s:
        row = s.get(TelegramLinkCode, code_hash(data.code))
        user = s.get(User, row.user_id) if row and row.expires_at > now() else None
        if user is None or not user.active:
            raise HTTPException(404, 'Код не найден или устарел.')
        other = s.scalar(select(TelegramLink).where(TelegramLink.telegram_user_id == data.telegram_user_id))
        if other and other.user_id != user.id:
            raise HTTPException(409, 'Этот Telegram уже привязан к другому пользователю.')
        s.delete(row)
        link = s.get(TelegramLink, user.id)
        if link is None:
            s.add(TelegramLink(user_id=user.id, telegram_user_id=data.telegram_user_id, linked_at=now()))
        else:
            link.telegram_user_id = data.telegram_user_id
            link.linked_at = now()
        log(s, user, 'Привязан Telegram', 'user', user.id, 'Подтверждено ботом одноразовым кодом')
        return {'user_id': user.id, 'name': user.name}


class RevokeIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    code: str = Field(min_length=6, max_length=16, pattern=r'^[A-Za-z0-9]+$')


@router.post('/api/bot/v1/telegram-links/revoke')
def revoke_telegram_link_code(data: RevokeIn, request: Request):
    """The bot saw this code in a group chat: other members have seen it, so it must stop working."""
    authenticate_bot(request)
    with unit(True) as s:
        row = s.get(TelegramLinkCode, code_hash(data.code))
        if row is None:
            return {'revoked': False}
        s.delete(row)
        if row.expires_at <= now():
            return {'revoked': False}  # nothing active to cancel: the stale row is only cleaned up
        s.add(Audit(user_id=row.user_id, action='Код привязки Telegram отменён', entity='user',
                    entity_id=str(row.user_id), detail='Код был отправлен в группу'))
        return {'revoked': True}


def revoke_telegram(s, user_id):
    """Remove a user's Telegram link and pending codes, e.g. together with their sessions."""
    s.execute(delete(TelegramLinkCode).where(TelegramLinkCode.user_id == user_id))
    s.execute(delete(TelegramGroupCode).where(TelegramGroupCode.issued_by == user_id))
    return s.execute(delete(TelegramLink).where(TelegramLink.user_id == user_id)).rowcount > 0


@router.get('/api/telegram')
def telegram_status(request: Request):
    with unit() as s:
        user, _ = session_user(s, request)
        link = s.get(TelegramLink, user.id)
        return {'linked': link is not None, 'linked_at': utc_iso(link.linked_at) if link else None,
                'telegram_id_tail': str(link.telegram_user_id)[-4:] if link else None,
                'bot_username': bot_username()}


@router.post('/api/telegram/code')
def telegram_code(request: Request):
    code = ''.join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    with unit(True) as s:
        user, _ = session_user(s, request)
        # A new code cancels the previous one; the code itself is never stored or logged.
        s.execute(delete(TelegramLinkCode).where(TelegramLinkCode.user_id == user.id))
        s.add(TelegramLinkCode(code_hash=code_hash(code), user_id=user.id, expires_at=now() + CODE_TTL))
        log(s, user, 'Выдан код привязки Telegram', 'user', user.id)
    name = bot_username()
    return {'code': code, 'expires_in': int(CODE_TTL.total_seconds()),
            'deep_link': f'https://t.me/{name}?start={code}' if name else None}


@router.delete('/api/telegram')
def telegram_unlink(request: Request):
    with unit(True) as s:
        user, _ = session_user(s, request)
        if revoke_telegram(s, user.id):
            log(s, user, 'Отвязан Telegram', 'user', user.id)
    return {'ok': True}
