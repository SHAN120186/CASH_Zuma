from __future__ import annotations
import json
from decimal import Decimal, InvalidOperation
from datetime import date, datetime, timedelta, timezone
from sqlalchemy import select, func, or_, and_, case, cast, String, literal, union_all
from sqlalchemy.orm import aliased
from fastapi import HTTPException
from .company_scope import get_setting, setting_key
from .security import PERMS, pay_right, perms_of, company_role, has_role, act_with_right
from .db import Account, Category, Budget, PaymentRequest, Receipt, Ledger, Audit, Setting, RequestDocument, CashFunding, now
from . import clock

def today():return clock.today()
def amount(value, allow_zero=False):
    try:
        n=Decimal(str(value))
        if not n.is_finite() or n<0 or (n==0 and not allow_zero) or n>Decimal('100000000000000') or n!=n.quantize(Decimal('.01')):raise ValueError()
        return int(n*100)
    except (ValueError, InvalidOperation, TypeError):raise HTTPException(422,'Сумма должна быть положительной, не более 100 трлн, с максимум двумя знаками после запятой.')
def money(n):return format(Decimal(n)/100,'.2f')

def batch_funding_request_ids():
    """Funding envelopes transfer money; only their child requests are expenses."""
    return select(CashFunding.request_id).where(CashFunding.mode=='batch')

def ledger_deletion_registry(s):
    row=get_setting(s,'ledger_deletions')
    return json.loads(row.value) if row else {}

def deleted_ledger_ids(s):
    return {id for item in ledger_deletion_registry(s).values() for id in item['ids']}

def effective_cashflows(s):
    """Обороты без исправленных операций и компенсирующих записей сторно.

    Остатки по-прежнему считаются по полному журналу проводок.
    """
    reversed_ids=select(Ledger.reversal_of).where(Ledger.reversal_of.is_not(None))
    return select(Ledger).where(Ledger.reversal_of.is_(None),Ledger.id.not_in(reversed_ids))

def reversal_reference(s, account_id, ledger_id):
    """Allocate a free document number, including conflicts retained in history.

    Call inside the write transaction: its shared lock serializes allocation
    with manual operations and imports. The unique ledger constraint remains.
    """
    base=f'REV-{ledger_id}'
    used=set(s.scalars(select(Ledger.reference).where(
        Ledger.account_id==account_id,Ledger.reference.like(base+'%'))))
    reference=base;suffix=0
    while reference in used:
        suffix+=1;reference=f'{base}-{suffix}'
    return reference

def get(s,cls,id):
    value=s.get(cls,id)
    if not value:raise HTTPException(404,'Запись не найдена.')
    from .company_scope import check_object
    check_object(s, value)
    return value

def log(s,user,action,entity,id='',detail=''):
    """Запись журнала: пользователь, роль в компании, заменяемый при ВрИО, IP и серверное время."""
    acted=getattr(user,'_acted',None) if user else None
    role=acted[0] if acted else (company_role(user) or (user.role if user else None)) if user else None
    s.add(Audit(user_id=user.id if user else None,action=action,entity=entity,entity_id=str(id),detail=detail,
                ip=getattr(user,'_ip',None) if user else None,forwarded_for=getattr(user,'_forwarded',None) if user else None,
                role=role,acting_for_id=acted[1] if acted else None))
def _account_flow(a):
    """Signed change of account ``a`` by one ledger row, computed by the database.

    The same rule the row loop used: a row of the account adds an income and subtracts
    an expense or an outgoing transfer; a transfer to the account adds its amount (a row
    with both sides on the account nets to zero). Integers in minor units; the caller
    converts PostgreSQL's numeric sum with ``int``.
    """
    own=case((Ledger.account_id==a.id,case((Ledger.kind=='in',Ledger.amount),else_=-Ledger.amount)),else_=0)
    incoming=case((Ledger.to_account_id==a.id,Ledger.amount),else_=0)
    return own+incoming

def _account_rows(a):
    return or_(Ledger.account_id==a.id,Ledger.to_account_id==a.id)

def account_balance(s,a,upto=None):
    # 2.41.4: the database sums only this account's rows. Loading the whole company
    # ledger on every call made each statement posting reread every operation.
    # Pending changes are autoflushed before the query, as before.
    upto=upto or today()
    if upto<a.opening_date:return 0
    change=s.scalar(select(func.coalesce(func.sum(_account_flow(a)),0)).where(Ledger.date<=upto,_account_rows(a)))
    return a.opening+int(change or 0)

def batch_account_balances(s,accounts,upto=None):
    """Read-only balances from one company-scoped pass over the raw ledger.

    Preserve the scalar helper's opening-date, transfer and reversal semantics.
    Payment/write guards deliberately keep using ``account_balance``.
    """
    upto=upto or today()
    balances={a.id:(a.opening if a.opening_date<=upto else 0) for a in accounts}
    ids={a.id for a in accounts if a.opening_date<=upto}
    if not ids:return balances
    rows=s.execute(select(Ledger.account_id,Ledger.to_account_id,Ledger.kind,Ledger.amount).where(
        Ledger.date<=upto,or_(Ledger.account_id.in_(ids),Ledger.to_account_id.in_(ids))))
    for source,target,kind,value in rows:
        if source in ids:balances[source]+=value if kind=='in' else -value
        if target in ids:balances[target]+=value
    return balances

def day_start_balance(s,a,day):
    """Остаток на начало дня. Начальный остаток задан на начало дня ``opening_date``,
    поэтому счёт, открытый в этот день, начинает его с начального остатка, а счёт,
    открытый позже, в этот день равен нулю."""
    if day<a.opening_date:return 0
    return a.opening if day==a.opening_date else account_balance(s,a,day-timedelta(days=1))

def funds_state(s, account, as_of, exclude_request=None, *, include_bank_hold=True):
    """Posted money less approved reservations and unaccounted bank debits.

    The caller runs inside ``unit(write=True)`` for approval/payment paths.  That
    transaction serializes writers (Guard row on PostgreSQL, BEGIN IMMEDIATE on
    SQLite), so two approvals cannot reserve the same money concurrently.
    """
    if as_of < account.opening_date:
        raise HTTPException(422,'Дата раньше начала учёта выбранного счёта.')
    actual=account_balance(s,account,as_of)
    approved=s.scalars(select(PaymentRequest).where(
        PaymentRequest.account_id==account.id,
        PaymentRequest.id.not_in(batch_funding_request_ids()),
        PaymentRequest.status=='approved',
        PaymentRequest.due_date<=as_of,
    ))
    reserved=sum(r.amount for r in approved if r.id!=exclude_request)
    from .bank_statement_guard import pending_bank_debit_hold
    bank_hold=pending_bank_debit_hold(s,account,as_of) if include_bank_hold else 0
    return {'actual':actual,'reserved':reserved,'bank_pending_debits':bank_hold,'available':actual-reserved-bank_hold,
            'account_id':account.id,'currency':account.currency,'as_of':str(as_of)}

def enforce_available_funds(s, account, as_of, required, exclude_request=None, *, include_bank_hold=True):
    state=funds_state(s,account,as_of,exclude_request,include_bank_hold=include_bank_hold)
    if state['available']<required:
        if state['bank_pending_debits']:
            raise HTTPException(409,'Недостаточно доступных средств с учётом непроведённых списаний банковской выписки. Сверьте спорные строки.')
        raise HTTPException(409,
            f'Недостаточно доступных средств на счёте «{account.name}» на {as_of}: '
            f'{money(state["available"])} {account.currency}. Требуется {money(required)} {account.currency}. '
            f'Фактический остаток {money(state["actual"])}; резерв утверждённых заявок {money(state["reserved"])}.')
    return state

def enforce_reserved_funds(s, account, effective_on, required, exclude_request=None, check_dates=(), *, include_bank_hold=True):
    """Keep every future approved obligation funded after a new commitment/debit.

    Preserve the action's original date checks, then also check the dates of
    existing reservations from today (or the action's future date) onwards.
    Historical reservation dates are not replayed: money that has actually
    arrived since then can cover an outstanding obligation today. Expected
    receipts never enter ``funds_state``. The current request is excluded for
    both approval and payment, so its amount is required exactly once.

    Call inside ``unit(write=True)`` to serialize this check with the write.
    """
    future_start=max(today(),effective_on)
    dates={effective_on,future_start,*check_dates}
    q=select(PaymentRequest.due_date).where(
        PaymentRequest.account_id==account.id,
        PaymentRequest.id.not_in(batch_funding_request_ids()),
        PaymentRequest.status=='approved',
        PaymentRequest.due_date>=future_start,
    )
    if exclude_request is not None:q=q.where(PaymentRequest.id!=exclude_request)
    dates.update(s.scalars(q))
    for day in sorted(dates):
        enforce_available_funds(s,account,day,required,exclude_request,include_bank_hold=include_bank_hold)

def enforce_reservations_after_correction(s, account):
    """Validate reservations against already corrected balances, with no second debit.

    A correction with no outstanding approvals keeps the existing accounting
    rules, including a bank's overdraft setting. If a correction takes money
    promised to an approved request, the whole write rolls back; the finance
    team first returns the affected requests and then records the correction.
    """
    approved=s.scalar(select(PaymentRequest.id).where(
        PaymentRequest.account_id==account.id,PaymentRequest.status=='approved',
        PaymentRequest.id.not_in(batch_funding_request_ids())).limit(1))
    if approved is None:return
    try:enforce_reserved_funds(s,account,today(),0)
    except HTTPException as e:
        raise HTTPException(409,
            'Исправление не сохранено: утверждённые заявки остаются без покрытия. '
            'Верните непокрытые заявки финансовому директору, затем повторите исправление или сторно. '
            +str(e.detail))

def validate_running_balance(s,a):
    """Проверка на конец каждого дня, включая ввод задним числом."""
    if a.allow_overdraft and a.kind=='bank':return
    # 2.41.4: one grouped query over this account's rows instead of the whole company ledger.
    flows=s.execute(select(Ledger.date,func.sum(_account_flow(a))).where(_account_rows(a))
                    .group_by(Ledger.date).order_by(Ledger.date))
    bal=a.opening
    for d,change in flows:
        bal+=int(change or 0)
        if bal<0:raise HTTPException(409,f'Недостаточно средств на счёте «{a.name}» на {d}: {money(bal)} {a.currency}.')

def budget_state(s,category,month,currency,extra=0,exclude_request=None):
    b=s.scalar(select(Budget).where(Budget.category_id==category,Budget.month==month,Budget.currency==currency))
    # Неверный месяц не разбирается и даёт нули, как раньше: строка month не совпадает ни с одной датой.
    try:start,end=month_bounds(month)
    except ValueError:start=end=None
    spent=reserved=0
    if start is not None:
        # Суммы считает база: раньше каждый вызов загружал все проводки и все счета, а вызывается он на каждую строку списка.
        spent=int(s.scalar(select(func.coalesce(func.sum(Ledger.amount),0)).join(Account,Account.id==Ledger.account_id).where(
            Ledger.reversal_of.is_(None),Ledger.id.not_in(select(Ledger.reversal_of).where(Ledger.reversal_of.is_not(None))),
            Ledger.category_id==category,Ledger.kind=='out',Ledger.date>=start,Ledger.date<end,Account.currency==currency)) or 0)
        not_current=[] if exclude_request is None else [PaymentRequest.id!=exclude_request]
        reserved=int(s.scalar(select(func.coalesce(func.sum(PaymentRequest.amount),0)).join(Account,Account.id==PaymentRequest.account_id).where(
            PaymentRequest.category_id==category,PaymentRequest.status=='approved',PaymentRequest.id.not_in(batch_funding_request_ids()),
            PaymentRequest.due_date>=start,PaymentRequest.due_date<end,Account.currency==currency,*not_current)) or 0)
        fee_reserved=s.scalar(select(func.coalesce(func.sum(CashFunding.fee_amount),0)).join(PaymentRequest,PaymentRequest.id==CashFunding.request_id)
            .join(Account,Account.id==CashFunding.bank_account_id).where(
            CashFunding.fee_category_id==category,CashFunding.state=='unfunded',PaymentRequest.status=='approved',
            PaymentRequest.due_date>=start,PaymentRequest.due_date<end,Account.currency==currency,*not_current))
        reserved+=int(fee_reserved or 0)
    used=spent+reserved
    return {'id':b.id if b else None,'limit':b.amount if b else None,'mode':b.mode if b else 'soft',
            'spent':spent,'reserved':reserved,'used':used,'remaining':b.amount-used if b else None,
            'after':used+extra,'over':bool(b and used+extra>b.amount),'source':b.source if b else ''}

def budget_states(s,categories,month,currency):
    """Read the budget page in four scoped queries, without per-article reads.

    Write guards continue using budget_state in their own transaction. Nothing
    is cached across requests; fees and batch-funding exclusions match it.
    """
    ids=set(categories)
    if not ids:return {}
    try:start,end=month_bounds(month)
    except (ValueError,TypeError):raise HTTPException(422,'Некорректный месяц бюджета.')
    budgets={b.category_id:b for b in s.scalars(select(Budget).where(
        Budget.category_id.in_(ids),Budget.month==month,Budget.currency==currency))}
    spent=dict(s.execute(effective_cashflows(s).with_only_columns(Ledger.category_id,func.sum(Ledger.amount))
        .join(Account,Account.id==Ledger.account_id).where(Ledger.category_id.in_(ids),
            Ledger.kind=='out',Ledger.date>=start,Ledger.date<end,Account.currency==currency)
        .group_by(Ledger.category_id)).all())
    reserved=dict(s.execute(select(PaymentRequest.category_id,func.sum(PaymentRequest.amount))
        .join(Account,Account.id==PaymentRequest.account_id).where(PaymentRequest.category_id.in_(ids),
            PaymentRequest.status=='approved',PaymentRequest.due_date>=start,PaymentRequest.due_date<end,
            PaymentRequest.id.not_in(batch_funding_request_ids()),Account.currency==currency)
        .group_by(PaymentRequest.category_id)).all())
    fees=s.execute(select(CashFunding.fee_category_id,func.sum(CashFunding.fee_amount))
        .join(PaymentRequest,PaymentRequest.id==CashFunding.request_id)
        .join(Account,Account.id==CashFunding.bank_account_id).where(CashFunding.fee_category_id.in_(ids),
            CashFunding.state=='unfunded',PaymentRequest.status=='approved',
            PaymentRequest.due_date>=start,PaymentRequest.due_date<end,Account.currency==currency)
        .group_by(CashFunding.fee_category_id))
    for category,total in fees:reserved[category]=reserved.get(category,0)+int(total)
    result={}
    for category in ids:
        b=budgets.get(category);paid=int(spent.get(category,0));held=int(reserved.get(category,0));used=paid+held
        result[category]={'id':b.id if b else None,'limit':b.amount if b else None,'mode':b.mode if b else 'soft',
            'spent':paid,'reserved':held,'used':used,'remaining':b.amount-used if b else None,
            'after':used,'over':bool(b and used>b.amount),'source':b.source if b else ''}
    return result


def enforce_budget(s,category,dt,currency,n,note,exclude=None):
    b=budget_state(s,category,str(dt)[:7],currency,n,exclude)
    if b['over']:
        if b['mode']=='hard':raise HTTPException(409,'Жёсткий лимит превышен. Сначала пересмотрите утверждённый бюджет.')
        if len(note.strip())<10:raise HTTPException(409,'Превышен мягкий лимит. Укажите обоснование не короче 10 символов.')
    return b

def budget_json(b):
    return {k:(money(v) if v is not None else None) if k in {'limit','spent','reserved','used','remaining','after'} else v for k,v in b.items()}

def check_request_version(r,version):
    if version is None:raise HTTPException(428,'Обновите список заявок: для действия нужна версия документа.')
    if r.version!=version:raise HTTPException(409,'Заявка уже изменена другим пользователем. Обновите список и проверьте изменения.')

THRESHOLD_FIELDS={'UZS':'director_threshold_uzs','USD':'director_threshold_usd','EUR':'director_threshold_eur'}
# Existing bank clients retain the original required_documents list. Cash needs the indent only.
REQUIRED_DOCUMENTS=('internal','contract')
REQUIRED_DOCUMENTS_BY_CHANNEL={'bank':REQUIRED_DOCUMENTS,'cash':('internal',),'card':('internal',)}
REQUEST_DEPARTMENTS={'qc':'QC','ml':'ML','engineering':'Инженерный отдел (ИТО)',
                     'warehouse':'Склад','production':'Производство','office':'Общие закупки (офис)',
                     'facilities':'Хозяйственная часть'}
DOCUMENT_KINDS={'internal':'Внутренняя заявка / Индент','contract':'Договор / Счёт на оплату','other':'Прочие подтверждающие документы'}

def category_policy(c,currency):
    """Действующая политика статьи для валюты. Нет политики или порога валюты — директор всегда."""
    policy=getattr(c,'director_policy_'+currency.lower(),None) or c.director_policy or 'always'
    if policy=='skip' and not c.skip_allowed:policy='always'
    threshold=getattr(c,THRESHOLD_FIELDS[currency]) if policy=='threshold' else None
    if policy=='threshold' and threshold is None:policy='always'
    return policy,threshold

def snapshot_route(s,r,currency):
    """Снимок политики статьи при отправке: поздние правки справочника маршрут не меняют."""
    from .finance_author import snapshot_finance_author
    snapshot_finance_author(s,r)
    c=s.get(Category,r.category_id)
    r.route_policy,r.route_threshold=category_policy(c,currency)
    # The fee is part of the same funding decision. It may strengthen, never
    # weaken, the request article's approval route.
    from .cash_funding import funding_for
    funding=funding_for(s,r.id)
    if funding and funding.fee_amount:
        fee=get(s,Category,funding.fee_category_id)
        policy,threshold=category_policy(fee,currency)
        fee_basis=funding.gross_amount if funding.fee_category_id==r.category_id else funding.fee_amount
        if policy=='always' or (policy=='threshold' and fee_basis>threshold):
            r.route_policy='always';r.route_threshold=None
    r.route_at=now()

def requires_director(r):
    """Нужен ли директор по снимку. Заявки без снимка (до 2.13) — директор обязателен."""
    if bool(getattr(r,'finance_author',False)):return True
    if r.route_policy is None or r.route_policy=='always':return True
    if r.route_policy=='skip':return False
    return r.route_threshold is None or r.amount>r.route_threshold

def needs_director(s,r):return requires_director(r)

def finance_required(r):return not bool(getattr(r,'finance_author',False))

def approval_stage(r):
    if r.status!='pending':return None
    # Проверка реквизитов — этап маршрута 2.14.0. Заявка, отправленная раньше (без снимка политики),
    # проходит прежний маршрут: финансовый директор, затем директор (так же считают route_complete и оплата).
    if r.checked_by is None and (r.route_policy is not None or bool(r.finance_author)):return 'check'
    if finance_required(r) and r.finance_approved_by is None:return 'finance'
    return 'director'

def current_documents(s,request_id):
    """Действующие документы заявки: прежние версии и убранные файлы остаются в истории (active=False)."""
    return list(s.scalars(select(RequestDocument).where(RequestDocument.request_id==request_id,RequestDocument.active.is_(True))
                          .order_by(RequestDocument.id)))

def required_documents(s,r):
    # Always derive the policy from the real company-scoped account, never a supplied channel.
    account=get(s,Account,r.account_id)
    return REQUIRED_DOCUMENTS_BY_CHANNEL.get(account.kind,REQUIRED_DOCUMENTS)

def missing_documents(s,r):
    kinds={d.kind for d in current_documents(s,r.id)}
    return [k for k in required_documents(s,r) if k not in kinds]

def enforce_documents(s,r):
    missing=missing_documents(s,r)
    if missing:
        raise HTTPException(409,'Перед отправкой прикрепите: '+', '.join('«'+DOCUMENT_KINDS[k]+'»' for k in missing)+'. Черновик можно сохранить без файлов.')

def budget_card(s,category,month,currency,n=0,exclude_request=None,base_state=None):
    """Бюджет выбранной статьи на период: лимит, оплачено, резерв утверждённых заявок, доступно и остаток после заявки."""
    b=base_state if base_state is not None else budget_state(s,category,month,currency,0,exclude_request)
    if b['limit'] is None:
        return {'period':month,'currency':currency,'budget_set':False,'status':'no_budget','limit':None,'used':money(b['spent']),
                'reserved':money(b['reserved']),'available':None,'after':None,'mode':b['mode']}
    available=b['limit']-b['used'];after=available-n
    return {'period':month,'currency':currency,'budget_set':True,'limit':money(b['limit']),'used':money(b['spent']),
            'reserved':money(b['reserved']),'available':money(available),'after':money(after),
            'status':'ok' if after>=0 else b['mode'],'mode':b['mode']}

def overrun(b):
    """Превышение мягкого бюджета после учёта суммы, в копейках/тийинах."""
    return max(0,b['after']-b['limit']) if b['limit'] is not None else 0

def clear_approval(r,keep_check=False):
    """Любой возврат или правка снимает утверждение целиком, включая проверку бухгалтера."""
    r.approved_by=None;r.finance_approved_by=None;r.approved_at=None;r.approved_overrun=None
    # 2.43.0: дата оплаты от согласующего (pay_from) здесь не снимается: она равна плановой дате заявки и действует,
    # пока дату не изменит автор или администратор; следующий круг согласования подтверждает или меняет её.
    if not keep_check:r.checked_by=None;r.checked_at=None


def pay_wait(r,day=None):
    """2.43.0: дата, с которой откроется ручной «Факт оплаты», пока она не наступила; иначе None."""
    day=day or today()
    return r.pay_from if r.pay_from is not None and day<r.pay_from else None


PAY_WAIT_TEXT='Оплата по заявке откроется {date}: эту дату оплаты назначил согласующий. Перенести её может финансовый директор или директор.'

def local_date(moment):
    return moment.replace(tzinfo=timezone.utc).astimezone(clock.LOCAL_TZ).date()

def participants(r,include_check=True):
    return {x for x in (r.creator_id,r.last_editor_id,r.checked_by if include_check else None,r.finance_approved_by,r.approved_by) if x}

# Действия, после которых сотрудник считается участником заявки навсегда, даже если
# возврат или замена файла сняли согласования текущего круга.
PARTICIPANT_ACTIONS=('Создана заявка','Изменена заявка','Действие по заявке: submit','Действие по заявке: check',
                     'Действие по заявке: approve','Действие по заявке: reschedule','Действие по заявке: pay_date','Добавлен документ заявки',
                     'Новая версия документа заявки','Убран документ заявки')

# До 2.14.0 файлы заявки журналировались отдельно: entity='request_document', detail начинается с 'request=<id>;'.
LEGACY_DOCUMENT_ACTIONS=('Добавлен документ к заявке','Удалён документ из черновика заявки')

def request_journal(r_id):
    """Условие журнала одной заявки: её собственные записи и записи о её файлах до 2.14.0."""
    return or_(and_(Audit.entity=='request',Audit.entity_id==str(r_id)),
               and_(Audit.entity=='request_document',Audit.action.in_(LEGACY_DOCUMENT_ACTIONS),Audit.detail.like(f'request={r_id};%')))

def all_participants(s,r,include_check=True,*,batch=None):
    """Автор, редакторы, проверявшие и согласующие заявки во всех кругах согласования."""
    history=(batch or {}).get('participant_history',{}).get(r.id)
    if history is not None:
        return participants(r,include_check)|history['all' if include_check else 'without_check']
    actions=PARTICIPANT_ACTIONS if include_check else tuple(x for x in PARTICIPANT_ACTIONS if x!='Действие по заявке: check')
    past=s.scalars(select(Audit.user_id).where(request_journal(r.id),Audit.user_id.is_not(None),
                                              Audit.action.in_(actions+LEGACY_DOCUMENT_ACTIONS)))
    return participants(r,include_check)|set(past)

# Правки заявки и её файлов. После возврата на доработку круг согласования начинается заново.
EDIT_ACTIONS=('Изменена заявка','Действие по заявке: reschedule','Добавлен документ заявки','Новая версия документа заявки','Убран документ заявки')

def round_participants(s,r,*,batch=None):
    """Участники текущего круга: автор, последний редактор, проверявший и согласующие, а также все, кто
    правил заявку или её файлы после последнего возврата на доработку. Кто менял содержание — не согласует,
    даже если после него заявку правил кто-то ещё."""
    history=(batch or {}).get('participant_history',{}).get(r.id)
    if history is not None:return participants(r)|history['round']
    last_return=s.scalar(select(func.max(Audit.id)).where(request_journal(r.id),Audit.action=='Действие по заявке: return'))
    q=select(Audit.user_id).where(request_journal(r.id),Audit.user_id.is_not(None),Audit.action.in_(EDIT_ACTIONS))
    if last_return is not None:q=q.where(Audit.id>last_return)
    return participants(r)|set(s.scalars(q))

def route_complete(r):
    """Все нужные этапы пройдены: проверка (для заявок со снимком), финансовый директор и директор по снимку."""
    if finance_required(r) and r.finance_approved_by is None:return False
    if (r.route_policy is not None or bool(r.finance_author)) and r.checked_by is None:return False
    if bool(r.finance_author) and r.approved_by in (None,r.creator_id,r.last_editor_id,r.checked_by):return False
    return not requires_director(r) or (r.approved_by is not None and r.approved_by!=r.finance_approved_by)

def check_payer(s,u,req):
    """Плательщик по каналу; проверка реквизитов не запрещает банковскую оплату."""
    account=get(s,Account,req.account_id)
    if s.info.get('bank_auto_close')==req.id:
        # 2.47.0: the approval closes the request with the bank debit a confirmed statement already shows
        # (request_auto_close sets the flag for this request only, inside that step). It records what the bank
        # did; no payment decision is taken, so nobody acts as the payer here.
        return account
    right=pay_right(account)
    if right not in perms_of(u):
        raise HTTPException(403,'Оплату кассовой заявки проводит кассир.' if account.kind=='cash' else 'Оплату банковской заявки проводит расчётный бухгалтер.')
    # Проверка бухгалтером совместима с оплатой: авторство, правки и
    # финансовые согласования этого же сотрудника в прежних кругах остаются запретом.
    include_check=account.kind!='bank' and not has_role(u,'accountant')
    blocked=all_participants(s,req,include_check=include_check)
    if account.kind=='bank' and account.currency!='UZS':
        # Часть частичной оплаты валютной заявки наследует участников исходной заявки во всех кругах.
        from .treasury import split_parent_participants
        blocked|=split_parent_participants(s,req,include_check)
    if u.id in blocked:
        raise HTTPException(403,'Автор, редакторы и согласующие заявки (в том числе в прежних кругах согласования) не проводят её оплату.')
    act_with_right(u,right)
    return account

RETURN_HINT='Оплата не проведена. Верните заявку финансовому директору с комментарием.'

def month_bounds(month):
    start=date.fromisoformat(month+'-01')
    return start,(start.replace(day=28)+timedelta(days=4)).replace(day=1)

def accepted_overrun(s,category,month,currency):
    """Мягкое превышение статьи за месяц, которое согласующие уже приняли при утверждении.

    Учитываются утверждённые заявки со сроком в этом месяце и оплаченные заявки,
    оплата которых действительно пришлась на этот месяц."""
    start,end=month_bounds(month)
    base=select(func.max(PaymentRequest.approved_overrun)).join(Account,Account.id==PaymentRequest.account_id).where(
        PaymentRequest.id.not_in(batch_funding_request_ids()),
        PaymentRequest.category_id==category,Account.currency==currency,PaymentRequest.approved_overrun.is_not(None),
        PaymentRequest.due_date>=start,PaymentRequest.due_date<end)
    approved=s.scalar(base.where(PaymentRequest.status=='approved')) or 0
    paid=s.scalar(base.join(Ledger,Ledger.request_id==PaymentRequest.id).where(
        PaymentRequest.status.in_(['paid','deleted']),Ledger.date>=start,Ledger.date<end)) or 0
    return max(approved,paid)

def enforce_payment_budget(s,req,account,paid_on):
    """Бюджет при оплате: плательщик не может обойти его комментарием.

    Допускается только мягкое превышение статьи, которое согласующие приняли
    при утверждении заявок этого месяца, и только если заявка сама утверждалась
    на месяц оплаты."""
    month=str(paid_on)[:7];same_month=month==str(req.due_date)[:7]
    b=budget_state(s,req.category_id,month,account.currency,req.amount,req.id)
    if not b['over']:return b
    allowed=accepted_overrun(s,req.category_id,month,account.currency) if b['mode']=='soft' and same_month else 0
    if b['mode']=='hard' or overrun(b)>allowed:
        detail=f'Бюджет статьи на {month} превышен на {money(overrun(b)-allowed)} {account.currency} сверх утверждённого.'
        if b['mode']=='hard':
            detail+=' Лимит жёсткий: сначала нужно пересмотреть бюджет статьи на этот месяц.'
        elif not same_month:
            detail+=(f' Срок заявки {req.due_date}: финансовому директору нужно перенести срок на месяц оплаты;'
                     ' после переноса требуется повторное согласование по маршруту заявки.')
        raise HTTPException(409,f'{detail} {RETURN_HINT}')
    return b

def amount_label(n):
    """Сумма для текста: 5 000 000 или 5 000 000,50."""
    whole,cents=money(n).split('.')
    return f'{int(whole):,}'.replace(',',' ')+('' if cents=='00' else ','+cents)

def route_json(r,currency):
    """Маршрут по снимку: участвует ли директор и почему."""
    required=requires_director(r)
    if bool(r.finance_author):reason='Автор заявки — финансовый директор. После проверки бухгалтера заявку утверждает директор компании.'
    elif r.route_policy is None:reason='Директор утверждает заявку.'
    elif r.route_policy=='always':reason='Политика статьи: директор утверждает любую сумму.'
    elif r.route_policy=='skip':reason='Политика статьи: после финансового директора заявка готова к исполнению.'
    elif required:reason=f'Сумма выше порога статьи {amount_label(r.route_threshold)} {currency}: нужен директор.'
    else:reason=f'Сумма не выше порога статьи {amount_label(r.route_threshold)} {currency}: директор не участвует.'
    return {'policy':r.route_policy,'threshold':money(r.route_threshold) if r.route_threshold is not None else None,
            'at':str(r.route_at) if r.route_at else None,'director_required':required,
            'finance_required':finance_required(r),'finance_author':bool(r.finance_author),'reason':reason}

def backdated_flags(s,r):
    """Признаки «с датой задним числом» для списка заявок.

    late_created: заявка создана позже своей плановой даты (введена дата раньше дня создания);
    late_posted: оплата проведена позже даты фактической операции (разноска с датой раньше дня проведения).
    Дни считаются по часовому поясу Ташкента; проведение берётся из журнала «Оплата заявки»."""
    created = local_date(r.created_at) if r.created_at else None
    late_created = bool(created and r.due_date and r.due_date < created)
    late_posted = False
    if r.status == 'paid':
        row = s.scalar(select(Ledger).where(Ledger.request_id == r.id))
        entered = s.scalar(select(func.min(Audit.created_at)).where(Audit.entity == 'request', Audit.entity_id == str(r.id),
                                                                   Audit.action == 'Оплата заявки'))
        late_posted = bool(row and entered and row.date < local_date(entered))
    return late_created, late_posted

# 2.39.0: кто переводил заявку в валюту на проверке, не согласует её на этапах финансового директора и директора.
CURRENCY_PLAN_ACTION='Заявка переведена в валюту'
# 2.40.0: смена банка оплаты не правка заявки — её нет в PARTICIPANT_ACTIONS и EDIT_ACTIONS (request_payment_account).
PAYMENT_ACCOUNT_ACTION='Сменён банк оплаты'
# 2.48.0: «Сменить банк» получения наличных тоже не правка заявки и не сбрасывает срок ожидания этапа.
CASH_BANK_ACTION='Сменён банк получения наличных'

def converters_of(s,r):
    """Все, кто когда-либо переводил заявку в валюту (по журналу заявки)."""
    return converters_for(s,[r.id]).get(r.id,set())

def converters_for(s,ids):
    """То же для списка заявок одним запросом: {id заявки: {id пользователей}}."""
    if not ids:return {}
    result={}
    for entity_id,user_id in s.execute(select(Audit.entity_id,Audit.user_id).where(
            Audit.entity=='request',Audit.entity_id.in_([str(i) for i in ids]),Audit.action==CURRENCY_PLAN_ACTION,
            Audit.user_id.is_not(None))):
        result.setdefault(int(entity_id),set()).add(user_id)
    return result

def participant_journal(ids):
    """Exact request/legacy-document boundary shared by the two read paths."""
    actions=set(PARTICIPANT_ACTIONS+LEGACY_DOCUMENT_ACTIONS+EDIT_ACTIONS+('Действие по заявке: return','Оплата заявки',CURRENCY_PLAN_ACTION))
    journal=or_(and_(Audit.entity=='request',Audit.entity_id.in_([str(rid) for rid in ids])),
                and_(Audit.entity=='request_document',Audit.action.in_(LEGACY_DOCUMENT_ACTIONS),
                     or_(*(Audit.detail.like(f'request={rid};%') for rid in ids))))
    return and_(journal,Audit.action.in_(actions))


def request_list_evidence(s,requests):
    """Read only document presence, participants and paid dates in one round trip.

    These detached values are used for presentation, never as write guards.
    The document bytes and the full document/history metadata are not selected.
    """
    from types import SimpleNamespace
    ids=[r.id for r in requests]
    queries=[select(literal('audit'),Audit.id,Audit.entity,Audit.entity_id,Audit.action,Audit.user_id,Audit.created_at,
                    case((Audit.entity=='request_document',Audit.detail),else_='')).where(participant_journal(ids)),
             select(literal('document'),RequestDocument.id,literal('request'),cast(RequestDocument.request_id,String),
                    RequestDocument.kind,RequestDocument.created_by,RequestDocument.created_at,literal('')).where(
                    RequestDocument.request_id.in_(ids),RequestDocument.active.is_(True))]
    paid=[r.id for r in requests if r.status=='paid']
    if paid:
        queries.append(select(literal('payment'),Ledger.id,literal('request'),cast(Ledger.request_id,String),
            literal(''),literal(None),literal(None),cast(Ledger.date,String)).where(Ledger.request_id.in_(paid)))
    from .bank_statement_installments import add_part,part_query
    from .treasury_models import PaymentSplit
    queries.append(part_query(ids).with_only_columns(
        literal('part'),PaymentSplit.child_request_id,literal('request'),cast(PaymentSplit.parent_request_id,String),
        literal(''),literal(None),literal(None),cast(PaymentSplit.amount,String),maintain_column_froms=True))
    documents=[];journal=[];paid_dates={};parts={}
    for kind,identity,entity,entity_id,action,user_id,created_at,detail in s.execute(union_all(*queries)):
        if kind=='document':
            documents.append(SimpleNamespace(id=identity,request_id=int(entity_id),kind=action,active=True))
        elif kind=='payment':paid_dates.setdefault(int(entity_id),date.fromisoformat(detail))
        elif kind=='part':add_part(parts,int(entity_id),identity,int(detail))
        else:journal.append(SimpleNamespace(id=identity,entity=entity,entity_id=entity_id,action=action,
            user_id=user_id,created_at=created_at,detail=detail))
    return documents,journal,paid_dates,parts


def request_participant_history(s,ids,*,journal_rows=None):
    """One scoped journal read for this list response, never reused by write guards.

    Round boundaries use audit IDs, as the single-request checks do. Legacy
    document events belong only to the exact ``request=<id>;`` prefix.
    """
    ids=set(ids)
    if not ids:return {},{}
    from collections import defaultdict
    history={rid:{'all':set(),'without_check':set(),'round':set(),'converters':set()} for rid in ids}
    string_ids={str(rid):rid for rid in ids}
    prefixes={f'request={rid}':rid for rid in ids}
    actions=set(PARTICIPANT_ACTIONS+LEGACY_DOCUMENT_ACTIONS+EDIT_ACTIONS+('Действие по заявке: return','Оплата заявки',CURRENCY_PLAN_ACTION))
    journal=participant_journal(ids)
    rows=s.execute(select(Audit.id,Audit.entity,Audit.entity_id,Audit.action,Audit.user_id,Audit.created_at,
                          case((Audit.entity=='request_document',Audit.detail),else_='')).where(
                              journal)) if journal_rows is None else (
        (a.id,a.entity,a.entity_id,a.action,a.user_id,a.created_at,a.detail) for a in journal_rows if a.action in actions)
    returns={};edits=defaultdict(list);paid={}
    for aid,entity,entity_id,action,user_id,created_at,detail in rows:
        rid=string_ids.get(entity_id) if entity=='request' else prefixes.get((detail or '').partition(';')[0])
        if rid is None:continue
        if action=='Действие по заявке: return':returns[rid]=max(aid,returns.get(rid,aid))
        if entity=='request' and action=='Оплата заявки' and created_at is not None:
            paid[rid]=min(created_at,paid.get(rid,created_at))
        if user_id is None:continue
        if entity=='request' and action==CURRENCY_PLAN_ACTION:history[rid]['converters'].add(user_id)
        if action in PARTICIPANT_ACTIONS+LEGACY_DOCUMENT_ACTIONS:
            history[rid]['all'].add(user_id)
            if action!='Действие по заявке: check':history[rid]['without_check'].add(user_id)
        if action in EDIT_ACTIONS:edits[rid].append((aid,user_id))
    for rid,events in edits.items():
        history[rid]['round']={uid for aid,uid in events if rid not in returns or aid>returns[rid]}
    return history,paid


def request_budget_totals(s,category_ids,months):
    """One scoped aggregate result; never load the entire spending/reserve ledger.

    UNION ALL retains independent spent/reserved/fee totals, including budgets
    with no activity and activity without a budget, for every month/currency.
    No response or financial state is cached between HTTP requests.
    """
    from collections import defaultdict
    from types import SimpleNamespace
    start=min(month_bounds(m)[0] for m in months);end=max(month_bounds(m)[1] for m in months)
    lm=func.substr(cast(Ledger.date,String),1,7)
    rm=func.substr(cast(PaymentRequest.due_date,String),1,7)
    def columns(kind,category,month,value):
        return (literal(kind),category,month,Account.currency,func.sum(value),literal(0),literal(''),literal(''))
    spent=effective_cashflows(s).with_only_columns(*columns('spent',Ledger.category_id,lm,Ledger.amount))\
        .join(Account,Account.id==Ledger.account_id).where(Ledger.category_id.in_(category_ids),
            Ledger.kind=='out',Ledger.date>=start,Ledger.date<end).group_by(Ledger.category_id,lm,Account.currency)
    reserved=select(*columns('reserved',PaymentRequest.category_id,rm,PaymentRequest.amount))\
        .join(Account,Account.id==PaymentRequest.account_id).where(PaymentRequest.category_id.in_(category_ids),
            PaymentRequest.status=='approved',PaymentRequest.due_date>=start,PaymentRequest.due_date<end,
            PaymentRequest.id.not_in(batch_funding_request_ids())).group_by(PaymentRequest.category_id,rm,Account.currency)
    fees=select(*columns('reserved',CashFunding.fee_category_id,rm,CashFunding.fee_amount))\
        .join(PaymentRequest,PaymentRequest.id==CashFunding.request_id).join(Account,Account.id==CashFunding.bank_account_id)\
        .where(CashFunding.fee_category_id.in_(category_ids),CashFunding.state=='unfunded',PaymentRequest.status=='approved',
            PaymentRequest.due_date>=start,PaymentRequest.due_date<end).group_by(CashFunding.fee_category_id,rm,Account.currency)
    budgets=select(literal('budget'),Budget.category_id,Budget.month,Budget.currency,Budget.amount,Budget.id,Budget.mode,Budget.source)\
        .where(Budget.category_id.in_(category_ids),Budget.month.in_(months))
    result={'budgets':{},'spent':defaultdict(int),'reserved':defaultdict(int)}
    for kind,category,month,currency,total,bid,mode,source in s.execute(union_all(budgets,spent,reserved,fees)):
        key=(category,month,currency)
        if kind=='budget':result['budgets'][key]=SimpleNamespace(id=bid,amount=total,mode=mode,source=source)
        else:result[kind][key]+=int(total)
    return result


def request_reference_query(ids=None, *, department_key=None, hidden_card_key=None):
    """Scoped references, optionally used as the paginated list query itself.

    A missing/foreign category remains an error in request_batch, rather than
    silently removing the request from the list or changing its total.
    With ``hidden_card_key`` (2.40.0) column 7 is the request account's hidden
    card flag, so lists show «old bank» without one query per request; column 8
    (2.48.0) is the same flag of the cash plan's bank («Сменить банк»).
    """
    bank=aliased(Account);fee=aliased(Category)
    query=(select(PaymentRequest,Account,Category,CashFunding,bank,fee).select_from(PaymentRequest)
        .join(Account,Account.id==PaymentRequest.account_id).outerjoin(Category,Category.id==PaymentRequest.category_id)
        .outerjoin(CashFunding,CashFunding.request_id==PaymentRequest.id)
        .outerjoin(bank,bank.id==CashFunding.bank_account_id).outerjoin(fee,fee.id==CashFunding.fee_category_id))
    if ids is not None:query=query.where(PaymentRequest.id.in_(ids))
    if department_key is not None:
        query=query.add_columns(Setting).outerjoin(Setting,Setting.key==department_key)
        if hidden_card_key is not None:
            hidden=aliased(Setting,name='hidden_card')
            query=query.add_columns(hidden.value).outerjoin(hidden,and_(
                hidden.key==literal(hidden_card_key,String).concat(cast(Account.id,String)),hidden.value=='1'))
            funding_hidden=aliased(Setting,name='hidden_funding_card')
            query=query.add_columns(funding_hidden.value).outerjoin(funding_hidden,and_(
                funding_hidden.key==literal(hidden_card_key,String).concat(cast(bank.id,String)),funding_hidden.value=='1'))
    return query


def request_batch(s,requests,*,documents=None,journal_rows=None,references=None,parts=None,paid_dates=None):
    """Prefetch data used by request cards, within the current company scope."""
    from .department_catalog import catalog as department_catalog
    from collections import defaultdict
    ids=[r.id for r in requests]
    if not ids:return None
    from .request_payment_account import HIDDEN_CARD_KEY,hidden_card_ids
    if references is None:references=s.execute(request_reference_query(ids,department_key=setting_key(s,'departments'),
                                                                      hidden_card_key=setting_key(s,HIDDEN_CARD_KEY)))
    accounts={};categories={};fundings={};departments=None;hidden_accounts=None;hidden_funding_banks=None
    for reference in references:
        _,account,category,funding,bank_account,fee_category=reference[:6]
        if departments is None and len(reference)>6:
            from .department_catalog import from_row
            departments=from_row(reference[6])['items']
        if len(reference)>7:
            # Старый банк (2.40.0): признак скрытой карточки счёта заявки пришёл тем же запросом.
            if hidden_accounts is None:hidden_accounts=set()
            if account and account.kind=='bank' and reference[7]=='1':hidden_accounts.add(account.id)
        if len(reference)>8:
            # 2.48.0: the same flag of the cash plan's bank, for «Сменить банк» without a query per list.
            if hidden_funding_banks is None:hidden_funding_banks=set()
            if bank_account and bank_account.kind=='bank' and reference[8]=='1':hidden_funding_banks.add(bank_account.id)
        if account:accounts[account.id]=account
        if category:categories[category.id]=category
        if funding:fundings[funding.request_id]=funding
        if bank_account:accounts[bank_account.id]=bank_account
        if fee_category:categories[fee_category.id]=fee_category
    category_ids={r.category_id for r in requests}
    category_ids.update(f.fee_category_id for f in fundings.values())
    for r in requests:get(s,Account,r.account_id);get(s,Category,r.category_id)
    if hidden_accounts is None:hidden_accounts=hidden_card_ids(s,[accounts.get(r.account_id) for r in requests])
    months={str(r.due_date)[:7] for r in requests}
    totals=request_budget_totals(s,category_ids,months)
    docs=defaultdict(list)
    if documents is None and journal_rows is None:
        documents,journal_rows,paid_dates,parts=request_list_evidence(s,requests)
    elif parts is None:
        from .bank_statement_installments import request_parts
        parts=request_parts(s,ids)
    if documents is None:
        documents=s.scalars(select(RequestDocument).where(RequestDocument.request_id.in_(ids),RequestDocument.active.is_(True)).order_by(RequestDocument.id))
    for d in documents:
        if d.active:docs[d.request_id].append(d)
    paid=[r.id for r in requests if r.status=='paid']
    if paid_dates is None:
        paid_dates={}
        paid_to_read=paid
    else:paid_to_read=[]
    if paid_to_read:
        for rid,day in s.execute(select(Ledger.request_id,Ledger.date).where(Ledger.request_id.in_(paid_to_read))):
            paid_dates.setdefault(rid,day)
    participant_history,paid_audits=request_participant_history(s,ids,journal_rows=journal_rows)
    # 2.39.0: кто перевёл заявку в валюту на проверке — одним запросом на список, а не по заявке.
    extra={'hidden_funding_banks':hidden_funding_banks} if hidden_funding_banks is not None else {}
    return {**extra,'parts':parts,'accounts':accounts,'categories':categories,'fundings':fundings,'hidden_accounts':hidden_accounts,'participant_history':participant_history,'departments':departments if departments is not None else department_catalog(s)['items'],**totals,'documents':docs,'paid_dates':paid_dates,'paid_audits':paid_audits}


def batch_budget_state(batch,r,account,extra=0,exclude_request=None):
    key=(r.category_id,str(r.due_date)[:7],account.currency);b=batch['budgets'].get(key)
    spent=batch['spent'].get(key,0);reserved=batch['reserved'].get(key,0)
    funding=batch['fundings'].get(r.id)
    if exclude_request==r.id and r.status=='approved' and not (funding and funding.mode=='batch'):reserved-=r.amount
    if exclude_request==r.id and r.status=='approved' and funding and funding.state=='unfunded' and funding.fee_category_id==r.category_id:
        reserved-=funding.fee_amount
    used=spent+reserved
    return {'id':b.id if b else None,'limit':b.amount if b else None,'mode':b.mode if b else 'soft',
            'spent':spent,'reserved':reserved,'used':used,'remaining':b.amount-used if b else None,
            'after':used+extra,'over':bool(b and used+extra>b.amount),'source':b.source if b else ''}


def batch_backdated(batch,r):
    created=local_date(r.created_at) if r.created_at else None
    entered=batch['paid_audits'].get(r.id);day=batch['paid_dates'].get(r.id)
    return bool(created and r.due_date and r.due_date<created),bool(r.status=='paid' and day and entered and day<local_date(entered))


def request_json(s,r,accounts=None,categories=None,users=None,batch=None):
    from .director_limits import request_director_limit
    from .cash_funding import funding_for,funding_json
    funding=batch['fundings'].get(r.id) if batch is not None else funding_for(s,r.id)
    from .department_catalog import catalog as department_catalog
    department_items=batch['departments'] if batch is not None else department_catalog(s)['items']
    a=get(s,Account,r.account_id);c=get(s,Category,r.category_id)
    external_amount=0 if funding and funding.mode=='batch' else r.amount
    extra=external_amount if r.status in ('pending','draft') else 0
    b=batch_budget_state(batch,r,a,extra) if batch is not None else budget_state(s,c.id,str(r.due_date)[:7],a.currency,extra)
    docs=batch['documents'].get(r.id,[]) if batch is not None else current_documents(s,r.id)
    late_created,late_posted=(batch_backdated(batch,r) if batch is not None else backdated_flags(s,r))
    required=REQUIRED_DOCUMENTS_BY_CHANNEL.get(a.kind,REQUIRED_DOCUMENTS)
    present={d.kind for d in docs}
    card_base=batch_budget_state(batch,r,a,0,exclude_request=r.id) if batch is not None else None
    from .bank_statement_installments import request_parts,part_view
    parts = batch.get('parts',{}) if batch is not None else request_parts(s,[r.id])
    return {'id':r.id,'number':f'CF-{r.id:05d}','creator_id':r.creator_id,'category_id':c.id,'category':c.name,
            'installment':part_view(r,parts),
            'cash_funding':funding_json(s,funding,accounts=batch['accounts'] if batch else None,categories=batch['categories'] if batch else None),
            'account_id':a.id,'account':a.name,'account_kind':a.kind,'channel':a.kind,'currency':a.currency,'company_id':a.company_id,
            'counterparty':r.counterparty,'counterparty_inn':r.counterparty_inn,'amount':money(r.amount),'date':str(r.due_date),'status':r.status,'purpose':r.purpose,
            'version':r.version,'last_editor_id':r.last_editor_id,'priority':r.priority,
            'created_at':str(r.created_at),'backdated_created':late_created,'backdated_posted':late_posted,'checked_by':r.checked_by,'finance_approved_by':r.finance_approved_by,'approved_by':r.approved_by,
            'approved_on':str(local_date(r.approved_at)) if r.approved_at else None,
            'approval_stage':approval_stage(r),'route':route_json(r,a.currency),
            'director_limit':request_director_limit(s,r,a.currency,batch=batch),
            'documents':{k:sum(d.kind==k for d in docs) for k in DOCUMENT_KINDS},'missing_documents':[k for k in required if k not in present],
            'required_documents':list(required),
            'department':r.department or '','department_label':next((x['name_ru'] for x in department_items if x['code']==r.department),r.department or ''),
            'department_name_uz':next((x['name_uz'] for x in department_items if x['code']==r.department),''),
            'project':r.project,'decision_note':r.decision_note,
            'overdue':r.due_date<today() and r.status in ('pending','approved') and not (funding and funding.mode=='batch' and funding.state=='received'),
            # 2.43.0: дата оплаты от согласующего и признак «оплата ещё не открыта» (для кнопки плательщика).
            'pay_from':str(r.pay_from) if r.pay_from else None,
            'pay_wait':str(r.pay_from) if r.status=='approved' and pay_wait(r) is not None else None,
            'budget':budget_json(b),'budget_card':budget_card(s,c.id,str(r.due_date)[:7],a.currency,0 if r.status=='paid' else external_amount,r.id,base_state=card_base)}

def require_unused_conversion_document(s, account_ids, reference, day):
    """Проверяется под блокировкой записи как при конвертации, так и при вводе в журнал."""
    from .treasury_models import CurrencyConversion as Conversion
    if not reference or not account_ids:
        return
    match = or_(
        and_(Conversion.target_account_id.in_(account_ids), Conversion.credit_date == day,
             Conversion.credit_reference == reference),
        and_(Conversion.source_account_id.in_(account_ids), or_(
            and_(Conversion.block_date == day, Conversion.block_reference == reference),
            and_(Conversion.return_date == day, Conversion.return_reference == reference))),
    )
    if s.scalar(select(Conversion.id).where(match).limit(1)) is not None:
        raise HTTPException(409, 'Этот банковский документ уже учтён. Повторный денежный факт заблокирован.')
    from .treasury_models import FxConversion
    if s.scalar(select(FxConversion.id).where(FxConversion.state == 'done', FxConversion.date == day, FxConversion.reference == reference,
                                              or_(FxConversion.from_account_id.in_(account_ids), FxConversion.to_account_id.in_(account_ids)))
                .limit(1)) is not None:
        raise HTTPException(409, 'Этот банковский документ уже учтён конвертацией. Повторный денежный факт заблокирован.')


def post_ledger(s,u,data,*,bank_statement_fact=False,bank_statement_import=False,manual_payment=False,
                recognized_debit=None, executed_draft=False):
    a=get(s,Account,data.account_id)
    from .cash_funding import require_regular_account,funding_for
    require_regular_account(a)
    if a.archived:raise HTTPException(409,'Счёт в архиве. Сначала восстановите его.')
    if 'write' not in perms_of(u) and (data.kind!='out' or not data.request_id):
        # A private, server-only capability used exclusively by the confirmed,
        # signed, reconciled-subset statement processors. It is not an API input field.
        from .bank_statement_permissions import can_post_statement
        if not (bank_statement_import and 'pay_bank' in perms_of(u) and can_post_statement(u)
                and a.kind=='bank' and data.kind in ('in','out') and not data.request_id and not data.to_account_id):
            raise HTTPException(403,'Плательщик фиксирует только оплату утверждённой заявки: поступления, переводы и расход без заявки недоступны.')
    req=None
    if data.request_id:
        # Право и разделение обязанностей проверяются до любых сведений о заявке.
        req=get(s,PaymentRequest,data.request_id)
        check_payer(s,u,req)
        if manual_payment:
            # 2.40.0: списание по этой заявке уже учтено выпиской — его привязывают, а не платят второй раз.
            # Проверка идёт после прав плательщика: посторонний не узнаёт о журнале банка.
            from .payment_guards import refuse_posted_statement_debit
            refuse_posted_statement_debit(s,req)
            from .bank_statement_features import early_link_enabled
            if a.kind == 'bank' and early_link_enabled(a.company_id):
                from .bank_period_comparison import payment_document_rows
                if payment_document_rows(s, u, a, req, data.reference, data.date, include_amount_mismatch=True, require_access=True):
                    raise HTTPException(409, 'Номер документа есть в выписке. Сверьте дату, сумму и получателя; совпадение не доказывает повтор.')
        # Approval, actual
        # funds and duplicate-payment checks below remain authoritative.
    if data.date>today():raise HTTPException(422,'Будущий платёж — это заявка или ожидаемое поступление, а не факт.')
    if data.date<a.opening_date:raise HTTPException(422,'Операция раньше даты начального остатка счёта.')
    # 2.41.0: операции старого банка с даты переноса ведутся на новом банке; сторно и ранние даты не затронуты.
    from .bank_statement_identity import refuse_moved_source
    refuse_moved_source(s,a,data.date)
    n=amount(data.amount);kind=data.kind
    target=None
    if kind=='transfer':
        target=get(s,Account,data.to_account_id)
        require_regular_account(target)
        if target.archived:raise HTTPException(409,'Счёт-получатель в архиве.')
        refuse_moved_source(s,target,data.date)
        if target.company_id!=a.company_id:raise HTTPException(422,'Переводы между компаниями оформляются отдельными поступлением и выплатой.')
        if target.id==a.id or target.currency!=a.currency:raise HTTPException(422,'Для перевода нужны разные счета одной валюты. Конвертация в этой версии не поддерживается.')
        if data.date<target.opening_date:raise HTTPException(422,'Дата перевода раньше начального остатка счёта-получателя.')
    else:
        category=get(s,Category,data.category_id)
        # Служебные статьи конвертации ставят только этапы конвертации валютной заявки (импорт, выписка и ручной ввод — нет).
        if category.activity=='conversion':
            raise HTTPException(422,'Служебная статья конвертации валют ставится только этапами конвертации в валютной заявке.')
    bank_ids = [account.id for account in (a, target) if account is not None and account.kind == 'bank']
    require_unused_conversion_document(s, bank_ids, data.reference.strip(), data.date)
    rec=None
    if req:
        check_request_version(req,data.request_version)
        if req.status!='approved':raise HTTPException(409,'Оплатить можно только утверждённую заявку.')
        # 2.43.0: до назначенной согласующим даты ручной факт оплаты закрыт. Списание, которое банк уже провёл
        # (строка выписки), закрывает заявку и раньше: это свершившийся факт, а не решение плательщика.
        if not (bank_statement_fact or bank_statement_import or executed_draft) and pay_wait(req) is not None:
            raise HTTPException(409,PAY_WAIT_TEXT.format(date=req.pay_from.strftime('%d.%m.%Y')))
        funding=funding_for(s,req.id)
        if funding is not None:
            if funding.mode=='batch':
                raise HTTPException(409,'Документ получения наличных для группы не оплачивается как расход. Выберите отдельные утверждённые заявки для выдачи.')
            if funding.state!='received':raise HTTPException(409,'Сначала подтвердите получение наличных из банка в кассу.')
            if data.date<funding.receive_date:raise HTTPException(422,'Дата наличной оплаты не может быть раньше получения денег в кассу.')
        # Сумма, счёт (и его валюта), статья и получатель берутся из утверждённой заявки.
        if kind!='out' or data.to_account_id or data.receipt_id or req.account_id!=a.id or req.amount!=n or req.category_id!=data.category_id:
            raise HTTPException(409,'Оплата проводится ровно по утверждённой заявке: её счёт, валюта, статья и сумма целиком. Изменить их при оплате нельзя.')
        if data.counterparty and data.counterparty!=req.counterparty:
            raise HTTPException(409,'Получатель платежа берётся из утверждённой заявки и не может быть заменён.')
        # Маршрут проверяется по снимку политики статьи. Заявки без снимка (утверждённые до 2.13)
        # оплачиваются только с отдельным подтверждением директора, как раньше.
        if (finance_required(req) and req.finance_approved_by is None) or ((req.route_policy is not None or bool(req.finance_author)) and req.checked_by is None) or (bool(req.finance_author) and not route_complete(req)):
            raise HTTPException(409,f'Заявка не прошла все этапы согласования. {RETURN_HINT}')
        if requires_director(req) and (req.approved_by is None or req.approved_by==req.finance_approved_by):
            raise HTTPException(409,f'Заявка утверждена без отдельного подтверждения директора. {RETURN_HINT} После проверки её утвердит директор.')
        earliest=local_date(req.approved_at or req.created_at)
        if data.date<earliest and not (bank_statement_fact and recognized_debit is not None
                and recognized_debit.date == data.date and recognized_debit.account_id == a.id
                and recognized_debit.amount == n and data.reference == 'BANK-' + recognized_debit.fingerprint):
            raise HTTPException(422,f'Дата оплаты не может быть раньше утверждения заявки ({earliest}).')
    if data.receipt_id:
        rec=get(s,Receipt,data.receipt_id)
        if kind!='in' or rec.status!='expected' or rec.account_id!=a.id or rec.amount!=n or rec.category_id!=data.category_id:
            raise HTTPException(409,'Поступление уже закрыто или сумма/счёт не совпадают.')
    # An individually verified historical bank debit records an external fact.
    # A partial book balance cannot veto it or authorize another payment.
    if executed_draft and not (bank_statement_fact and req and recognized_debit is not None
            and kind == 'out' and recognized_debit.date == data.date < earliest
            and recognized_debit.account_id == a.id and recognized_debit.amount == n
            and data.reference == 'BANK-' + recognized_debit.fingerprint):
        raise HTTPException(409, 'Требуется подтверждённая выпиской платёжка.')
    if kind=='out' and req:
        enforce_payment_budget(s,req,a,data.date)
        # Неоплаченные заявки — прогноз, а не запрет оплачивать выбранную заявку.
        # Проверяем реальные деньги на её счёте, без ожидаемых поступлений.
        for day in ([] if executed_draft else sorted({data.date,today()})):
            actual=account_balance(s,a,day)
            if actual<n:
                if manual_payment and a.kind=='bank':
                    from .bank_period_comparison import payment_document_rows
                    bank_rows=payment_document_rows(s,u,a,req,data.reference,data.date)
                    if bank_rows:
                        raise HTTPException(409,'В выписке есть списание с этим номером и суммой. Проверьте банковскую дату и получателя. Для учёта оплаты требуется сверить движения счёта.')
                    raise HTTPException(409,
                        f'Недостаточно фактических средств по учёту на счёте «{a.name}» на {day}: '
                        f'{money(actual)} {a.currency}. Требуется {money(n)} {a.currency}. '
                        'Проверьте поступления и списания в сверке с банком; повторное согласование не требуется.')
                raise HTTPException(409,
                    f'Недостаточно фактических средств на счёте «{a.name}» на {day}: '
                    f'{money(actual)} {a.currency}. Требуется {money(n)} {a.currency}. '
                    'Оплата не проведена. Пополните счёт и повторите оплату; повторное согласование не требуется.')
    elif kind=='out':
        enforce_budget(s,data.category_id,data.date,a.currency,n,data.note)
        # Расход без заявки не забирает ни наступившие, ни будущие резервы.
        # 2.44.0: списание подтверждённой выписки уже ушло из банка. Резервы утверждённых заявок не могут запретить
        # записать этот факт: иначе строка останется непроведённой и остаток по учёту разойдётся с банком.
        if bank_statement_import:
            # Фактические деньги счёта по учёту по-прежнему обязательны (на дату списания и на сегодня).
            for day in sorted({data.date,today()}):
                actual=account_balance(s,a,day)
                if actual<n:
                    raise HTTPException(409,
                        f'Недостаточно фактических средств на счёте «{a.name}» на {day}: '
                        f'{money(actual)} {a.currency}. Требуется {money(n)} {a.currency}.')
        else:
            enforce_reserved_funds(s,a,data.date,n,include_bank_hold=not bank_statement_fact)
        if len(data.note.strip())<10:raise HTTPException(422,'Для расхода без заявки укажите основание не короче 10 символов.')
    elif kind=='transfer':
        # Перевод не уносит со счёта деньги, зарезервированные под утверждённые заявки.
        # Signed historical-statement resolution accounts for this same debit;
        # its pending hold must not be charged a second time. Public/manual
        # routes never receive this server-only capability.
        enforce_reserved_funds(s,a,data.date,n,include_bank_hold=not bank_statement_fact)
    manual=not (bank_statement_fact or bank_statement_import or executed_draft)
    if manual:
        # 2.44.0: движение банка, уже учтённое выпиской «На разбор», не записывается вручную второй раз незаметно.
        from .payment_guards import refuse_posted_statement_credit,refuse_statement_twin
        if rec:refuse_posted_statement_credit(s,rec)
        if not req:
            refuse_statement_twin(s,a,'in' if kind=='in' else 'out',n,data.date)
            if target is not None:refuse_statement_twin(s,target,'in',n,data.date)
    t=Ledger(account_id=a.id,to_account_id=target.id if target else None,category_id=data.category_id if kind!='transfer' else None,
             kind=kind,amount=n,date=data.date,counterparty=req.counterparty if req else data.counterparty,reference=data.reference.strip(),
             note=data.note,request_id=req.id if req else None,receipt_id=rec.id if rec else None,creator_id=u.id)
    s.add(t);s.flush()
    if not executed_draft:
        validate_running_balance(s,a)
    if target:validate_running_balance(s,target)
    if req:req.status='paid'
    if rec:rec.status='received'
    log(s,u,'Фактическая операция','ledger',t.id,f'{kind}: {money(n)} {a.currency}; документ: {data.reference}'+(f'; заявка CF-{req.id:05d}' if req else ''))
    if req:log(s,u,'Оплата заявки','request',req.id,f'операция {t.id}; {money(n)} {a.currency}; документ: {data.reference}')
    if manual:
        # 2.44.0: ручная операция внутри периода подтверждённой выписки меняет остаток по учёту на её конец: отметка
        # «ожидает сверки» этой и следующих выписок счёта пересчитывается сразу, а не при следующей загрузке.
        from .bank_statement_guard import refresh_after_manual
        refresh_after_manual(s,u,[x for x in (a,target) if x is not None],data.date)
    return t

def dashboard(s,currency,horizon=30):
    accounts=[a for a in s.scalars(select(Account)) if a.currency==currency]
    ids={a.id for a in accounts};start=today()
    account_balances=batch_account_balances(s,accounts,start)
    current=sum(account_balances.values())
    # Деньги в пути и сумы на блочном счёте под конвертацию — активы компании, но не к выдаче.
    in_transit=sum(max(account_balances[a.id],0) for a in accounts if a.kind in ('transit','block'))
    from .bank_statement_guard import read_pending_bank_debit_holds
    bank_holds=read_pending_bank_debit_holds(s,accounts,start)
    bank_hold=sum(bank_holds.values())
    account_balances={aid:value-bank_holds[aid] for aid,value in account_balances.items()}
    req=[r for r in s.scalars(select(PaymentRequest)) if r.account_id in ids]
    batch_ids=set(s.scalars(batch_funding_request_ids()))
    def external_amount(request):return 0 if request.id in batch_ids else request.amount
    receipt=[r for r in s.scalars(select(Receipt)) if r.account_id in ids and r.status=='expected']
    approved=[r for r in req if r.status=='approved']
    pending=[r for r in req if r.status=='pending']
    # A planned withdrawal has two eventual external costs: the cash issue
    # and its fee. Do not invent the internal transfer/cash receipt; include
    # only the fee in addition to the existing net request obligation.
    planned_ids=[r.id for r in approved+pending]
    funding_plans={f.request_id:f for f in s.scalars(select(CashFunding).where(
        CashFunding.request_id.in_(planned_ids),CashFunding.state=='unfunded'))} if planned_ids else {}
    def planned_fee(request):
        funding=funding_plans.get(request.id)
        return funding.fee_amount if funding and funding.bank_account_id in ids else 0
    def expense_event(request,kind):
        fee=planned_fee(request)
        event={'id':request.id,'kind':kind,'name':request.counterparty,'amount':money(external_amount(request)+fee),
               'overdue':request.due_date<start,'priority':request.priority}
        if fee:
            event.update({'cash_amount':money(external_amount(request)),'cash_funding_fee':money(fee),
                          'cash_funding_bank_account_id':funding_plans[request.id].bank_account_id})
        return event
    approved=[r for r in approved if external_amount(r) or planned_fee(r)]
    pending=[r for r in pending if external_amount(r) or planned_fee(r)]
    reserve=get_setting(s,'reserve_'+currency);reserve=int(reserve.value) if reserve else 0
    # Money withdrawn but not physically received is an asset, not spendable
    # cash. Do not invent an expected cash receipt or spend it in the forecast.
    account_balances={a.id:(0 if a.kind in ('transit','block') else account_balances[a.id]) for a in accounts}
    days=[];bal=current-bank_hold-in_transit;requested_bal=bal;requested_accounts=account_balances.copy()
    for i in range(horizon):
        day=start+timedelta(days=i)
        ins=[r for r in receipt if max(start,r.due_date)==day]
        outs=[r for r in approved if max(start,r.due_date)==day]
        waiting=[r for r in pending if max(start,r.due_date)==day]
        inc=sum(r.amount for r in ins);out=sum(external_amount(r)+planned_fee(r) for r in outs)
        opening=bal;requested_opening=requested_bal
        all_out=out+sum(external_amount(r)+planned_fee(r) for r in waiting)
        bal+=inc-out;requested_bal+=inc-all_out
        for r in ins:account_balances[r.account_id]+=r.amount
        for r in outs:
            account_balances[r.account_id]-=external_amount(r)
            if planned_fee(r):account_balances[funding_plans[r.id].bank_account_id]-=planned_fee(r)
        for r in ins:requested_accounts[r.account_id]+=r.amount
        for r in outs+waiting:
            requested_accounts[r.account_id]-=external_amount(r)
            if planned_fee(r):requested_accounts[funding_plans[r.id].bank_account_id]-=planned_fee(r)
        shortfalls=[{'account_id':a.id,'account':a.name,'balance':money(account_balances[a.id]),
                     'allow_overdraft':a.allow_overdraft} for a in accounts if account_balances[a.id]<0]
        requested_shortfalls=[{'account_id':a.id,'account':a.name,'balance':money(requested_accounts[a.id])} for a in accounts if requested_accounts[a.id]<0]
        days.append({'date':str(day),'opening':money(opening),'incoming':money(inc),'outgoing':money(out),'balance':money(bal),
                     'requested_opening':money(requested_opening),'requested_outgoing':money(all_out),'requested_balance':money(requested_bal),
                     'requested_risk':requested_bal<reserve or bool(requested_shortfalls),'requested_account_shortfalls':requested_shortfalls,
                     'risk':bal<reserve or bool(shortfalls),'reserve_risk':bal<reserve,'account_shortfalls':shortfalls,
                     'events':[{'id':r.id,'kind':'in','name':r.counterparty,'inn':r.inn,'note':r.note,'amount':money(r.amount),'overdue':r.due_date<start,
                                'date':str(r.due_date),'account_id':r.account_id,'category_id':r.category_id,'version':r.version} for r in ins]+
                     [expense_event(r,'out') for r in outs],
                     'pending_events':[expense_event(r,'pending') for r in waiting]})
    # Конвертация валют — обмен между своими счетами, а не доход и расход месяца.
    conversion_ids=set(s.scalars(select(Category.id).where(Category.activity=='conversion')))
    period=[t for t in s.scalars(effective_cashflows(s)) if t.account_id in ids and t.date.year==start.year and t.date.month==start.month
            and t.date<=start and t.category_id not in conversion_ids]
    # A refill of the cash desk repeats the money of its group of requests: it is counted beside them, never summed.
    refills=sum(r.status=='pending' and r.id in batch_ids for r in req)
    # Approved requests whose cash waits for somebody apart from the payments, whatever their date, as the bot counts them:
    # refills to withdraw or to receive, and requests whose withdrawal was cancelled (they can only be deleted).
    cash_ids={a.id for a in accounts if a.kind=='cash'}
    states={f.request_id:(f.mode,f.state) for f in s.scalars(select(CashFunding).where(
        CashFunding.cash_account_id.in_(cash_ids),CashFunding.state.in_(('unfunded','in_transit','cancelled'))))} if cash_ids else {}
    cash_tasks=[{'id':r.id,'number':f'CF-{r.id:05d}','state':states[r.id][1]} for r in sorted(req,key=lambda r:(r.due_date,r.id))
                if r.status=='approved' and r.id in states and (states[r.id][0]=='batch' or states[r.id][1]=='cancelled')]
    pending=[r for r in req if r.status=='pending' and r.id not in batch_ids]
    return {'currency':currency,'as_of':str(start),'account_count':len(accounts),'balance':money(current) if accounts else None,
            'bank_pending_debits':money(bank_hold),'in_transit_balance':money(in_transit),
            'spendable_balance':money(current-bank_hold-in_transit) if accounts else None,
            'reserve':money(reserve),'pending_count':len(pending),'pending_amount':money(sum(r.amount for r in pending)),'pending_refills':refills,'cash_tasks':cash_tasks,
            'incoming7':money(sum(r.amount for r in receipt if max(start,r.due_date)<start+timedelta(days=7))),
            'outgoing7':money(sum(external_amount(r)+planned_fee(r) for r in approved if max(start,r.due_date)<start+timedelta(days=7))),
            'fact_in':money(sum(t.amount for t in period if t.kind=='in')),'fact_out':money(sum(t.amount for t in period if t.kind=='out')),
            'overdue_count':sum(r.due_date<start for r in approved)+sum(r.due_date<start for r in receipt),
            'forecast':days,'forecast_has_events':bool(receipt or approved or pending),
            'scenario_note':'Сценарий «Все заявки» добавляет к утверждённым оплатам заявки на согласовании. Черновики, возвращённые, отменённые и отклонённые заявки исключены. Оба сценария включают ожидаемые поступления: они ещё не подтверждены банком. Только утверждённые заявки резервируют бюджет.',
            'note':'Прогноз на конец дня: текущие остатки + ожидаемые поступления − утверждённые неоплаченные заявки. Проверяется также нехватка на каждом счёте; переводы между счетами автоматически не предполагаются. Отрицательный остаток требует проверки даже при разрешённом овердрафте: его лимит не задан. Просрочка отнесена на сегодня. Порядок платежей внутри дня не учитывается. Модель и бюджеты повторно не добавляются.'}
