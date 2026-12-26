from __future__ import annotations
import os, json, re, secrets, csv, io, logging
from pathlib import Path
from datetime import date, timedelta
import datetime as dt
from typing import Literal, Optional
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import lru_cache, wraps
from time import perf_counter, sleep
from fastapi import Depends, FastAPI, Request, Response, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy import select, delete, func, or_, and_, cast, String, case, event
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm.exc import StaleDataError
from .db import *
from .category_catalog import catalog as category_catalog
from .security import *
from .services import *
from .company_scope import available_companies, setting_key, get_setting, active_delegations
from . import access, credential_vault
from .model_import import import_snapshot, MAX_SIZE
from .bot_api import drop_groups_of, drop_orphan_groups, drop_shadowed_groups, revoke_telegram
from .workdays import enforce_lead_time, due_minimums
from .requests_api import request_view, can_view_request, MAX_DOCUMENT
from .bank_statement_guard import CREATED_BANK_STATUSES
from .bank_statement_parser import MAX_BYTES as MAX_STATEMENT_BYTES
from .cash_funding import CashFundingIn, expense_amount
from .treasury import CardPlanIn

SECURE=os.getenv('COOKIE_SECURE','0')=='1'
ALLOWED=[x.strip() for x in os.getenv('ALLOWED_HOSTS','127.0.0.1,localhost,testserver').split(',') if x.strip()]
PUBLIC_ORIGIN=os.getenv('PUBLIC_ORIGIN','').rstrip('/')

@asynccontextmanager
async def lifespan(app):
    if os.getenv('UZGERMED_EXISTING_DATABASE') != '1':
        initialize()
        # A stored Telegram group under a chat id fixed in BOT_REPORT_GROUPS must not outlive the entry.
        drop_shadowed_groups()
        drop_orphan_groups()
    else:
        # The existing database skips initialize(); new indexes are still added, never blocking start-up.
        ensure_performance_indexes(engine)
    from .bot_archive_storage import ensure_archive_storage
    try:
        ensure_archive_storage(app)
    except Exception:
        # Archive storage may be unavailable without preventing the whole site starting.
        pass
    from .stock_storage import ensure_stock_storage
    try:
        ensure_stock_storage(app)
    except Exception:
        # The same for the stock tables: only these two sections answer 503 until they can be created.
        pass
    yield
app=FastAPI(title='UZGERMED Treasury',version='2.31.0',docs_url=None,redoc_url=None,openapi_url=None,lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware,allowed_hosts=ALLOWED)
app.mount('/static',StaticFiles(directory=ROOT/'app'/'static'),name='static')

SLOW_LOG=logging.getLogger('cash_zuma.slow')
class SqlCount:
    __slots__=('n',)
    def __init__(self):self.n=0
# One counter per request; worker threads receive a copy of the context, so they increment the same object.
SQL_COUNT:ContextVar[Optional[SqlCount]]=ContextVar('sql_count',default=None)
@event.listens_for(engine,'before_cursor_execute')
def count_sql(conn,cursor,statement,parameters,context,executemany):
    counter=SQL_COUNT.get()
    if counter is not None:counter.n+=1
def slow_request_ms():
    """SLOW_REQUEST_MS: порог журнала медленных запросов, по умолчанию 1000 мс; 'off' или отрицательное значение отключают."""
    raw=os.getenv('SLOW_REQUEST_MS','').strip().lower()
    if raw=='off':return None
    try:value=float(raw)
    except ValueError:return 1000.0
    if value<0:return None
    return value if value>0 else 1000.0

@app.middleware('http')
async def safety(request,call_next):
    if request.method not in ('GET','HEAD','OPTIONS'):
        try:length=int(request.headers.get('content-length','0' if request.method=='DELETE' else '-1'))
        except ValueError:length=-1
        limit=MAX_SIZE if request.url.path=='/api/model/upload' else 5*1024*1024 if request.url.path in ('/api/import/preview','/api/plan-import/preview') or request.url.path.endswith('/document') or '/documents' in request.url.path else 65536
        if request.url.path=='/api/cashflow-osv/preview':limit=24*1024*1024
        if request.url.path=='/api/budgets/import/preview':limit=15*1024*1024
        if request.url.path in ('/api/bank-statements/preview','/api/bank-statements/compare-period') and request.method=='POST':
            limit=MAX_STATEMENT_BYTES
            if length<0:return JSONResponse({'detail':'Не удалось определить размер файла выписки.'},status_code=413)
            if length>limit:return JSONResponse({'detail':'Файл больше 5 МБ.'},status_code=413)
        if request.method=='PUT' and re.fullmatch(r'/api/bank-statements/[0-9]+/draft-selection', request.url.path):limit=256*1024
        if request.url.path=='/api/counterparties/replace' and request.method=='POST':limit=5*1024*1024
        if request.method == 'POST' and re.fullmatch(r'/api/(?:requests/[0-9]+/documents|ledger/[0-9]+/document)', request.url.path):
            limit = MAX_DOCUMENT
        if length<0 or length>limit:return JSONResponse({'detail':'Неверный размер запроса.'},status_code=413)
        origin=request.headers.get('origin')
        expected=PUBLIC_ORIGIN or str(request.base_url).rstrip('/')
        if origin and origin!=expected:return JSONResponse({'detail':'Запрос с другого сайта запрещён.'},status_code=403)
    path=request.url.path
    timed=path!='/health' and not path.startswith('/static/')
    if timed:
        counter=SqlCount();token=SQL_COUNT.set(counter);started=perf_counter()
        try:response=await call_next(request)
        finally:SQL_COUNT.reset(token)
        elapsed=(perf_counter()-started)*1000
        threshold=slow_request_ms()
        if threshold is not None and elapsed>=threshold:
            # Only the route template: no query string, body, user or headers in the log.
            route=getattr(request.scope.get('route'),'path',None) or 'unmatched'
            SLOW_LOG.warning('slow request %s %s %s %d ms sql=%d',request.method,route,response.status_code,int(elapsed),counter.n)
    else:response=await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['X-Frame-Options']='DENY'
    response.headers['Referrer-Policy']='same-origin'
    response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
    if SECURE:response.headers['Strict-Transport-Security']='max-age=31536000'
    if request.url.path.startswith('/api') or request.url.path in ('/','/version.json','/build.json'):response.headers['Cache-Control']='no-store'
    elif request.method in ('GET','HEAD') and response.status_code==200 and request.url.path.startswith('/static/erp/assets/'):
        # Vite names these files by content hash: a new build gets new names, so the old ones never change.
        response.headers['Cache-Control']='public, max-age=31536000, immutable'
    return response

@app.exception_handler(RequestValidationError)
async def invalid_input(request,exc):
    # Ответ проверки полей не возвращает введённые значения: тело могло содержать пароль.
    errors=[{k:v for k,v in e.items() if k not in ('input','ctx','url')} for e in exc.errors()]
    return JSONResponse({'detail':jsonable_encoder(errors)},status_code=422)
@app.exception_handler(IntegrityError)
async def duplicate(request,exc):
    return JSONResponse({'detail':'Дубликат или связанная запись: такой документ/пользователь уже существует. Повторная оплата заблокирована.'},status_code=409)
@app.exception_handler(StaleDataError)
async def stale_document(request,exc):
    return JSONResponse({'detail':'Документ изменён другим пользователем. Обновите данные и повторно проверьте действие.'},status_code=409)
def database_failure(exc):
    driver_error = exc.orig
    code = getattr(driver_error, 'sqlstate', None)
    state = code if isinstance(code, str) and re.fullmatch(r'[A-Z0-9]{5}', code) else None
    message = str(driver_error).lower()
    category = 'operational'
    for label, signals in (
        ('dns', ('could not translate host name', 'getaddrinfo')),
        ('authentication', ('password authentication failed', 'authentication failed')),
        ('timeout', ('timeout expired', 'timed out')),
        ('closed_connection', ('connection is closed', 'closed the connection unexpectedly', 'eof detected')),
        ('tls', ('certificate verify failed', 'ssl error', 'tls error')),
        ('connection_refused', ('connection refused',)),
    ):
        if any(signal in message for signal in signals):
            category = label
            break
    return state, category


def retry_requests_read(handler):
    @wraps(handler)
    def read(*args, **kwargs):
        # Give a waking compute time to accept connections, while bounding read retries.
        for delay in (0.25, 0.75, 5, 15):
            try:
                return handler(*args, **kwargs)
            except OperationalError as exc:
                state, category = database_failure(exc)
                transient = exc.connection_invalidated or (
                    state is not None and (state.startswith('08') or state in {'57P01', '57P02', '57P03'})
                ) or (state is None and category in {'timeout', 'closed_connection', 'connection_refused', 'dns'})
                if not transient or category == 'authentication':
                    raise
                logging.warning('Retrying requests read: sqlstate=%s category=%s invalidated=%s',
                                state or '-', category, exc.connection_invalidated)
                sleep(delay)
        return handler(*args, **kwargs)
    return read


@app.exception_handler(OperationalError)
async def busy(request,exc):
    state, category = database_failure(exc)
    route = getattr(request.scope.get('route'), 'path', 'unknown')
    logging.error('Database operation failed: method=%s route=%s sqlstate=%s category=%s invalidated=%s',
                  request.method, route, state or '-', category, exc.connection_invalidated)
    return JSONResponse({'detail':'База данных временно недоступна. Повторите запрос; не создавайте дубликат документа.'},status_code=503)
@app.get('/')
def index():return FileResponse(ROOT/'app'/'static'/'erp'/'index.html')
@app.get('/legacy')
def legacy():return FileResponse(ROOT/'app'/'static'/'index.html')
@app.get('/health')
def health():return {'status':'ok'}

@app.get('/ready')
def ready():
    with unit() as s:
        if s.get(Guard,1) is None:
            raise HTTPException(503,'База данных ещё не подготовлена.')
    return {'status':'ok','database':'ok'}

@app.get('/version.json')
def release_version():return FileResponse(ROOT/'release.json',media_type='application/json')

@app.get('/build.json')
def build_info():
    """Опубликованная версия и коммит: Render передаёт SHA сборки в RENDER_GIT_COMMIT (публичный репозиторий, секретов нет)."""
    info={'version':release_version_text(),'commit':os.getenv('RENDER_GIT_COMMIT','')}
    # NEW_YEAR_THEME=off убирает новогоднее оформление у всех без новой публикации: страницы спрашивают этот адрес раз в минуту.
    if os.getenv('NEW_YEAR_THEME','').strip().lower()=='off':info['new_year']=False
    return info
@lru_cache(maxsize=1)
def release_version_text():
    # release.json does not change while the process runs; read it once instead of on every poll.
    return json.loads((ROOT/'release.json').read_text(encoding='utf-8')).get('version','')

class Input(BaseModel):model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
class LoginIn(Input):
    username:str=Field(min_length=1,max_length=80)
    password:str=Field(min_length=1,max_length=128)
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=False)
class UserIn(Input):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=False)
    username:str=Field(pattern=r'^[a-zA-Z0-9_.-]{3,80}$')
    name:str=Field(min_length=2,max_length=160)
    password:str=Field(min_length=12,max_length=128)
    role:Literal['admin','founder','director','finance','accountant','employee','auditor','cashier','operator','investor','material_accountant','procurement','sales']
class UserEdit(Input):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=False)
    role:Literal['admin','founder','director','finance','accountant','employee','auditor','cashier','operator','investor','material_accountant','procurement','sales']
    active:bool
    password:str=Field(default='',max_length=128)
class PasswordIn(Input):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=False)
    old_password:str=Field(min_length=1,max_length=128)
    new_password:str=Field(min_length=12,max_length=128)
class AccountIn(Input):
    name:str=Field(min_length=2,max_length=160)
    kind:Literal['bank','cash','card']
    currency:Literal['UZS','USD','EUR']
    opening:str
    opening_date:date
    allow_overdraft:bool=False
    company_id:Optional[int]=None
class CategoryIn(Input):
    name:str=Field(min_length=2,max_length=160)
    activity:Literal['operating','investing','financing']='operating'
    type:Literal['income','outcome']='outcome'
class CardVisibilityIn(Input):
    hidden:bool
class AccountEdit(AccountIn):
    reason:str=Field(min_length=10,max_length=1000)
class BudgetIn(Input):
    category_id:int
    month:str=Field(pattern=r'^20\d{2}-(0[1-9]|1[0-2])$')
    currency:Literal['UZS','USD','EUR']
    amount:Optional[str]=None
    mode:Literal['soft','hard']='soft'
    cost_group:Optional[Literal['fixed','variable','other']]=None
    source:str=Field(default='Введён вручную',max_length=240)
    reason:str=Field(min_length=10,max_length=1000)
class RequestIn(Input):
    # Обязательные поля формы: компания, канал и валюта сверяются со счётом списания.
    company_id:int
    account_id:int
    channel:Literal['bank','cash','card']
    currency:Literal['UZS','USD','EUR']
    category_id:int
    counterparty:str=Field(min_length=2,max_length=160)
    counterparty_inn:str=Field(default='',max_length=20,pattern=r'^\d*$')
    amount:str
    date:date
    purpose:str=Field(min_length=5,max_length=3000)
    project:str=Field(default='',max_length=120)
    department:str=Field(default='',max_length=30)
    priority:Literal['normal','high','urgent']
    status:Literal['draft','pending']='draft'
    cash_funding:Optional[CashFundingIn]=None
    # Канал «Корпоративная карта»: процент и статья комиссии; остаток карты фиксирует сервер.
    card:Optional[CardPlanIn]=None
class RequestEdit(RequestIn):
    version:int=Field(ge=1)
    reason:str=Field(min_length=10,max_length=1000)
class DecisionIn(Input):
    # 'reject', 'cancel' и 'stop' остаются в схеме, чтобы старые клиенты получили понятный ответ.
    action:Literal['approve','check','submit','reschedule','return','return_finance','close','reject','cancel','stop']
    version:Optional[int]=Field(default=None,ge=1)
    note:str=Field(default='',max_length=2000)
    date:Optional[dt.date]=None
class ReceiptIn(Input):
    account_id:int
    category_id:int
    counterparty:str=Field(min_length=2,max_length=160)
    inn:str=Field(default='',max_length=20,pattern=r'^\d*$')
    version:Optional[int]=None
    amount:str
    date:date
    note:str=Field(default='',max_length=2000)
class LedgerIn(Input):
    account_id:int
    to_account_id:Optional[int]=None
    category_id:Optional[int]=None
    kind:Literal['in','out','transfer']
    amount:str
    date:date
    counterparty:str=Field(default='',max_length=160)
    reference:str=Field(min_length=2,max_length=160)
    note:str=Field(default='',max_length=3000)
    request_id:Optional[int]=None
    request_version:Optional[int]=Field(default=None,ge=1)
    receipt_id:Optional[int]=None
class ReverseIn(Input):
    reason:str=Field(min_length=10,max_length=1000)
class ReserveIn(Input):
    currency:Literal['UZS','USD','EUR']
    amount:str

class ArchiveIn(Input):
    archived:bool
    reason:str=Field(min_length=10,max_length=1000)

class ResetPasswordIn(Input):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=False)
    password:str=Field(min_length=12,max_length=128)

@app.post('/api/login')
def login(body:LoginIn,request:Request,response:Response):
    error=None
    with unit(True) as s:
        username=body.username.strip().lower();keys=login_keys(request,username)
        if login_limited(s,keys):error=HTTPException(429,'Слишком много попыток. Повторите через 10 минут.')
        else:
            user=s.scalar(select(User).where(User.username==username,User.active==True).execution_options(company_unscoped=True))
            # Стоимость проверки одинакова и для отсутствующего или архивного пользователя.
            if not user:verify_password(body.password,DUMMY_HASH)
            if not user or not verify_password(body.password,user.password_hash):
                record_failure(s,keys);error=HTTPException(401,'Неверный логин или пароль.')
            else:
                s.execute(delete(LoginAttempt).where(LoginAttempt.key.in_([keys[0],keys[2]])))
                s.execute(delete(LoginSession).where(LoginSession.expires_at<now()))
                token=issue_token(user.id);csrf=secrets.token_urlsafe(32)
                if not user.password_hash.startswith('bcrypt_sha256$'):
                    # Старый хеш заменяется; пароль, не проходящий нынешние правила, нужно сменить.
                    try:
                        user.password_hash=hash_password(body.password)
                        credential_vault.store(s,user,body.password,user.id)
                    except ValueError:user.must_change_password=True
                access.scope_home(s,user)
                s.add(LoginSession(token_hash=digest(token),user_id=user.id,csrf=csrf,expires_at=now()+timedelta(hours=1)))
                user._ip=client_ip(request) if request.client else None
                user._forwarded=(request.headers.get('X-Forwarded-For') or '')[:200] or None
                log(s,user,'Вход в систему','user',user.id)
                result={'user':user_json(user),'csrf':csrf,'access_token':token,'token_type':'bearer','expires_in':3600}
    if error:raise error
    response.set_cookie('zuma_session',token,httponly=True,secure=SECURE,samesite='strict',max_age=3600,path='/')
    return result

@app.get('/api/me')
def me(request:Request):
    with unit() as s:
        user,session=session_user(s,request);access.scope_home(s,user)
        return {'user':user_json(user),'csrf':session.csrf,'today':str(today())}
@app.post('/api/logout')
def logout(request:Request,response:Response):
    with unit(True) as s:
        user,session=session_user(s,request);s.delete(session);log(s,user,'Выход','user',user.id)
    response.delete_cookie('zuma_session',path='/');return {'ok':True}
@app.post('/api/password')
def change_password(data:PasswordIn,request:Request):
    error=None
    with unit(True) as s:
        user,session=session_user(s,request);key=[digest('password-user:'+str(user.id))]
        # Подбор текущего пароля из открытого сеанса ограничен так же, как вход.
        if login_limited(s,key):raise HTTPException(429,'Слишком много попыток. Повторите через 10 минут.')
        if not verify_password(data.old_password,user.password_hash):record_failure(s,key);error=HTTPException(403,'Текущий пароль неверен.')
    if error:raise error
    with unit(True) as s:
        user,session=session_user(s,request)
        if verify_password(data.new_password,user.password_hash):raise HTTPException(422,'Новый пароль должен отличаться от текущего.')
        try:user.password_hash=hash_password(data.new_password)
        except ValueError as e:raise HTTPException(422,str(e))
        credential_vault.store(s,user,data.new_password,user.id)
        forced=user.must_change_password;user.must_change_password=False
        s.execute(delete(LoginSession).where(LoginSession.user_id==user.id));revoke_telegram(s,user.id)
        log(s,user,'Временный пароль заменён; сессии отозваны' if forced else 'Изменён пароль; сессии отозваны','user',user.id)
    return {'ok':True}

@app.get('/api/companies')
def company_choices(request:Request):
    with unit() as s:
        user,session=session_user(s,request);access.scope_home(s,user)
        return {'companies':[{'id':c.id,'code':c.code,'name':c.name,'active':c.active} for c in available_companies(s,user,include_inactive=True)],'user':user_json(user),'csrf':session.csrf}

def hidden_bank_cards(s, accounts):
    from .request_payment_account import hidden_card_ids
    return hidden_card_ids(s, accounts)


@app.get('/api/bootstrap')
def bootstrap(request:Request):
    with unit() as s:
        user,session=session_user(s,request)
        companies=[{'id':x.id,'code':x.code,'name':x.name} for x in available_companies(s,user)]
        from .bank_statement_guard import unreconciled_account_split
        pending,waiting=unreconciled_account_split(s) if company_role(user)!='sales' and {'view','ledger','pay_bank'}&perms_of(user) else ({},{})
        accounts=list(s.scalars(select(Account).where(Account.archived==False).order_by(Account.name)))
        hidden=hidden_bank_cards(s, accounts)
        a=[{'id':a.id,'name':a.name,'kind':a.kind,'currency':a.currency,'company_id':a.company_id,'opening_date':str(a.opening_date),'hidden_from_list':a.id in hidden,'unreconciled_statements':pending.get(a.id,0),'unreconciled_earlier_only':waiting.get(a.id,0)} for a in accounts]
        categories=select(Category).order_by(Category.id)
        if company_role(user)=='sales' and user.role not in HOLDING_ROLES:
            categories=categories.where(Category.type=='income')
        allowed_category_ids={c.id for c in s.scalars(categories)}
        c=[{'id':c.id,'name':c.name,'activity':c.activity,'type':c.type,'retired':retired} for c,retired in category_catalog(s,include_retired=True) if c.id in allowed_category_ids]
        # Реестр и разрешённые пользователи планов получают справочник своей компании.
        cp=[{'id':x.id,'name':x.name,'inn':x.inn} for x in s.scalars(select(Counterparty).order_by(Counterparty.name).limit(1000))] if {'view','ledger','receipts','counterparties'}&perms_of(user) else []
        from .department_catalog import catalog as department_catalog
        return {'department_catalog':department_catalog(s),'accounts':a,'companies':companies,'categories':c,'counterparties':cp,'roles':ROLES,'today':str(today()),
                'due_minimums':due_minimums(s,today()),'user':user_json(user),'csrf':session.csrf}

def remember_counterparty(s,name,inn=''):
    """Справочник пополняется автоматически при вводе документов."""
    name=(name or '').strip()
    if len(name)<2 or len(name)>160:return
    existing=select(Counterparty.id).where(or_(Counterparty.name==name, Counterparty.inn==inn) if inn else Counterparty.name==name)
    if not s.scalar(existing):s.add(Counterparty(name=name,inn=inn))

@app.get('/api/dashboard')
def get_dashboard(request:Request,currency:Literal['UZS','USD','EUR']='UZS',days:int=30,month:Optional[str]=None):
    if days not in (7,30,90):raise HTTPException(422,'Период: 7, 30 или 90 дней.')
    with unit() as s:
        user, _ = session_user(s, request, ('view', 'overview', 'calendar'))
        if month is None:
            return dashboard(s, currency, days)
        current = today()
        try:
            if not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', month):
                raise ValueError
            first = date.fromisoformat(month + '-01')
            last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        except (ValueError, OverflowError):
            raise HTTPException(422, 'Укажите месяц в формате ГГГГ-ММ.') from None
        if last < current:
            response = {'history_only': True, 'month': month}
            permissions = perms_of(user)
            if 'ledger' not in permissions:
                return response
            channels = payment_channels(permissions)
            accounts = list(s.scalars(select(Account).where(Account.currency == currency)))
            if 'view' not in permissions and channels:
                accounts = [account for account in accounts if account.kind in channels]
            ids = {account.id for account in accounts}
            balance = sum(batch_account_balances(s, accounts, first-timedelta(days=1)).values())
            openings = {}
            for account in accounts:
                if first <= account.opening_date <= last:
                    openings[account.opening_date] = openings.get(account.opening_date, 0) + account.opening
            changes = {}
            income = expense = 0
            if ids:
                opening_dates = {account.id: account.opening_date for account in accounts}
                excluded = deleted_ledger_ids(s)
                turnover = effective_cashflows(s).with_only_columns(Ledger.kind, func.sum(Ledger.amount)).where(
                    Ledger.account_id.in_(ids), Ledger.date.between(first, last),
                    Ledger.kind.in_(('in', 'out')), Ledger.id.not_in(excluded),
                ).group_by(Ledger.kind)
                totals = dict(s.execute(turnover).all())
                income, expense = totals.get('in', 0), totals.get('out', 0)

                # Daily balances follow the actual journal, including the dates of reversals.
                movements = s.execute(select(Ledger.date, Ledger.account_id, Ledger.to_account_id,
                                             Ledger.kind, Ledger.amount).where(
                    Ledger.date.between(first, last),
                    or_(Ledger.account_id.in_(ids), Ledger.to_account_id.in_(ids)),
                ))
                for day, source, target, kind, amount in movements:
                    change = 0
                    if source in ids and day >= opening_dates[source]:
                        change += amount if kind == 'in' else -amount
                    if target in ids and day >= opening_dates[target]:
                        change += amount
                    changes[day] = changes.get(day, 0) + change
            opening_by_day = {}
            closing_by_day = {}
            day = first
            while day <= last:
                balance += openings.get(day, 0)
                opening_by_day[str(day)] = money(balance)
                balance += changes.get(day, 0)
                closing_by_day[str(day)] = money(balance)
                day += timedelta(days=1)
            response.update(
                opening_by_day=opening_by_day,
                closing_by_day=closing_by_day,
                month_totals={'opening': opening_by_day[str(first)], 'income': money(income),
                              'expense': money(expense), 'closing': closing_by_day[str(last)]},
            )
            return response
        horizon = (last-current).days+1
        if horizon > 400:
            raise HTTPException(422, 'Прогноз доступен не более чем на 12 месяцев вперёд.')
        return dashboard(s, currency, horizon)

@app.get('/api/accounts')
def accounts(request:Request,archived:bool=False,include_statement_balance:bool=False):
    with unit() as s:
        user,_=session_user(s,request,'view')
        from .bank_statement_guard import unreconciled_account_split, read_pending_bank_debit_holds
        marker_counts,waiting=unreconciled_account_split(s)
        pending=marker_counts if company_role(user)!='sales' else {}
        if not pending:waiting={}
        result=[]
        accounts=list(s.scalars(select(Account).where(Account.archived==archived).order_by(Account.id)))
        balances=batch_account_balances(s,accounts)
        holds=read_pending_bank_debit_holds(s,accounts,marker_counts=marker_counts)
        hidden=hidden_bank_cards(s, accounts)
        sources=account_statement_balances(s,user,accounts,today()) if include_statement_balance else {}
        for a in accounts:
            balance=balances[a.id];hold=holds[a.id]
            result.append({'id':a.id,'name':a.name,'kind':a.kind,'currency':a.currency,'company_id':a.company_id,'opening':money(a.opening),
                 'balance':money(balance),'opening_date':str(a.opening_date),'allow_overdraft':a.allow_overdraft,'archived':a.archived,
                 'hidden_from_list':a.id in hidden,
                 **({'statement_balance':sources.get(a.id)} if include_statement_balance else {}),
                 'unreconciled_statements':pending.get(a.id,0),'unreconciled_earlier_only':waiting.get(a.id,0),
                 'bank_pending_debits':money(hold),'spendable_balance':money(balance-hold)})
        return result

@app.post('/api/accounts/{id}/card-visibility')
def set_account_card_visibility(id:int,data:CardVisibilityIn,request:Request):
    with unit(True) as s:
        user,_=session_user(s,request,'write')
        account=get(s,Account,id)
        if account.kind!='bank' or account.archived:
            raise HTTPException(409,'Изменить видимость можно только у действующего банковского счёта.')
        from .request_payment_account import HIDDEN_CARD_KEY
        key=setting_key(s,f'{HIDDEN_CARD_KEY}{id}')
        setting=s.get(Setting,key)
        if data.hidden and setting is None:
            s.add(Setting(key=key,value='1'))
        elif not data.hidden and setting is not None:
            s.delete(setting)
        else:
            return {'hidden':data.hidden}
        log(s,user,'Карточка счёта скрыта' if data.hidden else 'Карточка счёта снова видна','account',id,account.name)
        return {'hidden':data.hidden}

@app.post('/api/accounts/{id}/archive')
def archive_account(id:int,data:ArchiveIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,'users');a=get(s,Account,id)
        from .cash_funding import require_regular_account
        require_regular_account(a)
        if 'write' not in perms_of(u):raise HTTPException(403,'Архивировать счёт может администратор с назначением «Директор», «Финансовый директор» или «Сотрудник / оператор» в этой компании.')
        if data.archived:
            if s.scalar(select(CashFunding.id).join(PaymentRequest,PaymentRequest.id==CashFunding.request_id).where(
                or_(CashFunding.bank_account_id==id,CashFunding.cash_account_id==id),
                PaymentRequest.status.in_(['draft','pending','approved','returned']))):
                raise HTTPException(409,'Сначала завершите или закройте заявки с получением наличных через этот счёт.')
            if account_balance(s,a)!=0:raise HTTPException(409,'Сначала перенесите остаток: архивировать можно счёт с нулевым балансом.')
            if s.scalar(select(PaymentRequest.id).where(PaymentRequest.account_id==id,PaymentRequest.status.in_(['draft','pending','approved','returned'])).limit(1)) or s.scalar(select(Receipt.id).where(Receipt.account_id==id,Receipt.status=='expected').limit(1)):
                raise HTTPException(409,'Сначала закройте или перенесите незавершённые заявки и поступления.')
        a.archived=data.archived
        log(s,u,'Счёт в архиве' if data.archived else 'Счёт восстановлен','account',id,data.reason)
        return {'ok':True}

@app.post('/api/accounts')
def add_account(data:AccountIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,'write')
        if data.opening_date>today():raise HTTPException(422,'Начальный остаток не может быть задан будущей датой.')
        if data.kind=='cash' and data.allow_overdraft:raise HTTPException(422,'Для кассы отрицательный остаток запрещён.')
        if data.kind=='card' and data.allow_overdraft:raise HTTPException(422,'Для корпоративной карты отрицательный остаток запрещён.')
        company_id=data.company_id or s.info['company_id']
        get(s,Company,company_id)
        a=Account(name=data.name,kind=data.kind,currency=data.currency,company_id=company_id,opening=amount(data.opening,True),opening_date=data.opening_date,allow_overdraft=data.allow_overdraft,created_by=u.id)
        s.add(a);s.flush();log(s,u,'Создан счёт / касса','account',a.id,f'{a.name}; {money(a.opening)} {a.currency}; начало дня {a.opening_date}')
        return {'id':a.id}
@app.post('/api/accounts/{id}')
def edit_account(id:int,data:AccountEdit,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,'write');a=get(s,Account,id)
        from .cash_funding import require_regular_account
        require_regular_account(a)
        if a.archived:raise HTTPException(409,'Сначала восстановите счёт из архива.')
        if data.opening_date>today():raise HTTPException(422,'Начальный остаток не может быть задан будущей датой.')
        if data.kind=='cash' and data.allow_overdraft:raise HTTPException(422,'Для кассы отрицательный остаток запрещён.')
        if data.kind=='card' and data.allow_overdraft:raise HTTPException(422,'Для корпоративной карты отрицательный остаток запрещён.')
        entries=list(s.scalars(select(Ledger).where((Ledger.account_id==id)|(Ledger.to_account_id==id))))
        requests=list(s.scalars(select(PaymentRequest).where(PaymentRequest.account_id==id)))
        receipts=list(s.scalars(select(Receipt).where(Receipt.account_id==id)))
        if data.currency!=a.currency and (entries or requests or receipts):
            raise HTTPException(409,'Валюту нельзя менять после создания операций, заявок или ожидаемых поступлений. Создайте отдельный счёт в нужной валюте.')
        if data.kind!=a.kind and (entries or requests or receipts):
            raise HTTPException(409,'Тип счёта (банк или касса) нельзя менять после создания операций, заявок или поступлений: от него зависит, кто проводит оплату.')
        dates=[t.date for t in entries]+[r.due_date for r in requests]+[r.due_date for r in receipts]
        if dates and data.opening_date>min(dates):raise HTTPException(409,'Дата начала учёта не может быть позже существующих операций, заявок или поступлений.')
        def snapshot():return {'name':a.name,'kind':a.kind,'currency':a.currency,'company_id':a.company_id,'opening':money(a.opening),'opening_date':str(a.opening_date),'allow_overdraft':a.allow_overdraft}
        before=snapshot();old_opening=a.opening
        if data.company_id is not None:get(s,Company,data.company_id);a.company_id=data.company_id
        a.name=data.name;a.kind=data.kind;a.currency=data.currency;a.opening=amount(data.opening,True)
        a.opening_date=data.opening_date;a.allow_overdraft=data.allow_overdraft
        s.flush();validate_running_balance(s,a)
        if a.opening<old_opening:enforce_reservations_after_correction(s,a)
        if (a.kind,a.company_id)!=(before['kind'],before['company_id']):
            for r in requests:
                if r.status in ('pending','approved'):log(s,u,'Изменён счёт заявки','request',r.id,f'{before["kind"]} → {a.kind}')
        log(s,u,'Изменён счёт / начальный остаток','account',id,json.dumps({'before':before,'after':snapshot(),'reason':data.reason},ensure_ascii=False))
        return {'id':id,'balance':money(account_balance(s,a))}

@app.post('/api/categories')
def add_category(data:CategoryIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,'catalog');c=Category(**data.model_dump())
        from .director_limits import apply_default_director_limit
        apply_default_director_limit(c)
        s.add(c);s.flush();log(s,u,'Создана статья','category',c.id,c.name);return {'id':c.id}

@app.put('/api/categories/{id}')
def edit_category(id:int,data:CategoryIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,'catalog');c=get(s,Category,id)
        from .bank_statement_unallocated import category_id as unallocated_category_id
        if id in (unallocated_category_id(s),unallocated_category_id(s,'out')):raise HTTPException(409,'Назначьте статью отдельной операции; системную статью менять нельзя.')
        if c.activity=='conversion':raise HTTPException(409,'Служебную статью конвертации валют не меняют: её ведут этапы конвертации.')
        old={'name':c.name,'activity':c.activity,'type':c.type}
        c.name=data.name;c.activity=data.activity;c.type=data.type
        log(s,u,'Изменена статья','category',id,json.dumps({'before':old,'after':data.model_dump()},ensure_ascii=False))
        return {'id':id}

@app.get('/api/budgets')
def budgets(request:Request,month:str='',currency:Literal['UZS','USD','EUR']='UZS'):
    month=month or str(today())[:7]
    with unit() as s:
        session_user(s,request,'view')
        categories=[c for c,_ in category_catalog(s) if c.type=='outcome' and c.activity not in ('unclassified','conversion')]
        states=budget_states(s,(c.id for c in categories),month,currency)
        return [dict(category_id=c.id,category=article_name(c),code=article_code(c),cost_group=c.cost_group,month=month,currency=currency,**budget_json(states[c.id])) for c in categories]
@app.post('/api/budgets')
def save_budget(data:BudgetIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,'budget');c=get(s,Category,data.category_id)
        if c.activity in ('unclassified','conversion'):raise HTTPException(422,'Нераспределённые операции и конвертация валют не являются бюджетной статьёй.')
        if data.cost_group is not None and data.cost_group!=c.cost_group:
            log(s,u,'Изменена группа затрат','category',c.id,json.dumps({'before':c.cost_group,'after':data.cost_group,'reason':data.reason},ensure_ascii=False))
            c.cost_group=data.cost_group
        b=s.scalar(select(Budget).where(Budget.category_id==data.category_id,Budget.month==data.month,Budget.currency==data.currency))
        if data.amount is None:return {'id':b.id if b else None}
        old={'amount':money(b.amount),'mode':b.mode} if b else None
        if not b:b=Budget(category_id=data.category_id,month=data.month,currency=data.currency);s.add(b)
        b.amount=amount(data.amount,True);b.mode=data.mode;b.source=data.source;s.flush()
        log(s,u,'Изменён бюджет','budget',b.id,json.dumps({'before':old,'after':{'amount':money(b.amount),'mode':b.mode},'reason':data.reason},ensure_ascii=False))
        return {'id':b.id}
@app.post('/api/reserve')
def save_reserve(data:ReserveIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,'budget');n=amount(data.amount,True);key=setting_key(s,'reserve_'+data.currency)
        row=s.get(Setting,key)
        if not row:row=Setting(key=key);s.add(row)
        row.value=str(n);log(s,u,'Изменён минимальный резерв','setting',key,money(n));return {'ok':True}

def request_amount_filter(value: str) -> int | None:
    """Parse the displayed amount exactly, including pasted groups of thousands."""
    value=value.strip().replace('\u00a0',' ').replace('\u202f',' ')
    if not value:
        return None
    message='Введите сумму от 0 до 100 трлн, не более двух знаков после запятой.'
    if not re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?: [0-9]{3})+)(?:[.,][0-9]{1,2})?',value):
        raise HTTPException(422,message)
    try:
        return amount(value.replace(' ','').replace(',','.'),allow_zero=True)
    except HTTPException as exc:
        if exc.status_code!=422:
            raise
        raise HTTPException(422,message) from exc


@app.get('/api/requests')
@retry_requests_read
def requests_list(request:Request,date_from:Optional[date]=None,date_to:Optional[date]=None,
                  currency:Optional[Literal['UZS','USD','EUR']]=None,q:str='',state:str='',
                  page:int=Query(1,ge=1),page_size:int=Query(10,ge=1,le=100),paginated:bool=False,
                  archive:Literal['all','active','archived']='all',amount_filter:str=Query('',alias='amount'),
                  amount_digits:str=''):
    with unit() as s:
        u,_=session_user(s,request)
        perms=perms_of(u);channels=payment_channels(perms);checker='request_check' in perms
        if not ({'request','view'} & perms or channels or checker):raise HTTPException(403,'Недостаточно прав для просмотра заявок.')
        if date_from and date_to and date_from>date_to:raise HTTPException(422,'Начало периода позже окончания.')
        from .request_payment_account import HIDDEN_CARD_KEY
        from .treasury_models import PaymentSplit
        query=request_reference_query(department_key=setting_key(s,'departments'),hidden_card_key=setting_key(s,HIDDEN_CARD_KEY)).where(PaymentRequest.status!='deleted')
        if 'view' not in perms:
            # Граница та же, что у карточки заявки: свои заявки, заявки к оплате своего канала
            # и очередь проверки расчётного бухгалтера — по правам, включая замещение.
            visible=[]
            if 'request' in perms:visible.append(PaymentRequest.creator_id==u.id)
            if channels:visible.append(and_(PaymentRequest.status.in_(['approved','paid']),Account.kind.in_(sorted(channels))))
            if 'pay_bank' in perms:visible.append(and_(PaymentRequest.status.in_(['approved','paid']),PaymentRequest.id.in_(select(CashFunding.request_id))))
            if checker:visible.append(or_(PaymentRequest.status=='pending',PaymentRequest.checked_by==u.id))
            query=query.where(or_(*visible))
        if currency:query=query.where(Account.currency==currency)
        # Presentation archive only: payment rights, reserves and bot queues are unchanged.
        if archive!='all':
            # Show the business request once. Individual bank legs remain
            # accessible from the ledger and the original request history.
            query=query.where(or_(Account.currency!='UZS',
                                  PaymentRequest.id.not_in(select(PaymentSplit.child_request_id))))
            cutoff=now()-timedelta(days=1)
            # Read closure times once for this company. A correlated aggregate
            # rescanned the entire journal for each closed request before paging.
            cancel_actions=('Действие по заявке: cancel','Действие по заявке: close')
            reject_action='Действие по заявке: reject'
            closures=select(Audit.entity_id.label('request_id'),
                func.max(case((Audit.action.in_(cancel_actions),Audit.created_at))).label('cancelled_at'),
                func.max(case((Audit.action==reject_action,Audit.created_at))).label('rejected_at')
            ).where(Audit.company_id==s.info['company_id'],Audit.entity=='request',
                    Audit.action.in_((*cancel_actions,reject_action)))\
             .group_by(Audit.entity_id).subquery('request_closures')
            query=query.outerjoin(closures,closures.c.request_id==cast(PaymentRequest.id,String))
            closed_at=case((PaymentRequest.status=='cancelled',closures.c.cancelled_at),
                           (PaymentRequest.status=='rejected',closures.c.rejected_at))
            archived=or_(
                PaymentRequest.status=='paid',
                PaymentRequest.id.in_(select(CashFunding.request_id).where(CashFunding.mode=='batch',CashFunding.state=='received')),
                and_(PaymentRequest.status.in_(['cancelled','rejected']),closed_at<=cutoff))
            query=query.where(func.coalesce(archived,False) if archive=='archived' else ~func.coalesce(archived,False))
        if date_from:query=query.where(PaymentRequest.due_date>=date_from)
        if date_to:query=query.where(PaymentRequest.due_date<=date_to)
        if state:query=query.where(PaymentRequest.status==state)
        target=request_amount_filter(amount_filter)
        if amount_digits and (target is not None or not re.fullmatch(r'[0-9]{2,15}',amount_digits)):
            raise HTTPException(422,'Для поиска по части суммы введите от 2 до 15 цифр без точной суммы.')
        if target is not None or amount_digits:
            shown=PaymentRequest.amount
            if archive!='active' and state in ('','paid') and currency in (None,'UZS'):
                # The list shows the remaining amount until final payment, then the
                # original total. Match the same live UZS parts as part_view.
                from .bank_statement_installments import paid_parts_query
                parts=(paid_parts_query().with_only_columns(
                           PaymentSplit.parent_request_id,func.sum(PaymentSplit.amount).label('paid'))
                       .where(PaymentSplit.company_id==s.info['company_id'])
                       .group_by(PaymentSplit.parent_request_id).subquery())
                query=query.outerjoin(parts,and_(PaymentRequest.status=='paid',PaymentRequest.id==parts.c.parent_request_id))
                shown=shown+func.coalesce(parts.c.paid,0)
            if amount_digits:
                # PostgreSQL SUM(bigint) is numeric. Divide integers without rounding
                # on both databases and never join digits across the decimal point.
                minor=cast(shown,BigInteger)
                matches_amount=cast(minor//100,String).contains(amount_digits)
                if len(amount_digits)==2:
                    fraction=minor%100==int(amount_digits)
                    # The list hides .00 for UZS, but displays it for USD and EUR.
                    if amount_digits=='00':
                        fraction=and_(Account.currency!='UZS',fraction)
                    matches_amount=or_(matches_amount,fraction)
                query=query.where(matches_amount)
            else:
                query=query.where(shown==target)
        q=q.strip()
        if q:
            matches=[PaymentRequest.counterparty.ilike('%'+q+'%'),PaymentRequest.purpose.ilike('%'+q+'%'),Account.name.ilike('%'+q+'%')]
            number=re.fullmatch(r'(?:CF-)?([0-9]+)',q,re.IGNORECASE)
            if number:
                digits=number.group(1).lstrip('0') or '0'
                # Bound the ID before converting/binding arbitrary search input to SQL.
                if len(digits)<19 or (len(digits)==19 and digits<='9223372036854775807'):
                    matches.append(PaymentRequest.id==int(digits))
            query=query.where(or_(*matches))
        ordered=query.order_by(PaymentRequest.due_date.asc(),PaymentRequest.id.asc())
        if paginated:
            page_rows=s.execute(ordered.add_columns(func.count().over()).offset((page-1)*page_size).limit(page_size)).all()
            requests=[row[0] for row in page_rows]
            # An empty later page still reports the real filtered total.
            total=page_rows[0][-1] if page_rows else (s.scalar(select(func.count()).select_from(query.subquery())) if page>1 else 0)
        else:
            page_rows=s.execute(ordered.limit(500)).all()
            requests=[row[0] for row in page_rows]
        from .services import request_batch
        batch=request_batch(s,requests,references=[row[:9] for row in page_rows])
        items=[request_view(s,u,r,batch=batch) for r in requests]
        return {'items':items,'total':total,'page':page,'page_size':page_size} if paginated else items
@app.get('/api/budget-check')
def budget_check(request:Request,account_id:int,category_id:int,value:str=Query(alias='amount'),day:date=Query(alias='date')):
    """Бюджет выбранной статьи в форме заявки: лимит, оплачено, резерв, доступно и остаток после заявки.
    Остатки счетов и бюджеты других статей не раскрываются."""
    with unit() as s:
        session_user(s,request,'request');a=get(s,Account,account_id);c=get(s,Category,category_id)
        if c.type!='outcome':raise HTTPException(422,'Бюджет показывается для расходной статьи.')
        return budget_card(s,c.id,str(day)[:7],a.currency,amount(value))

def request_target(s,data,current_account_id=None):
    """Счёт определяет компанию, канал оплаты и валюту заявки: значения формы должны с ним совпадать."""
    if data.company_id!=s.info['company_id']:raise HTTPException(409,'Компания заявки не совпадает с выбранной. Обновите раздел.')
    a=get(s,Account,data.account_id);c=get(s,Category,data.category_id)
    if a.archived:raise HTTPException(409,'Счёт в архиве.')
    if a.kind=='bank' and a.id!=current_account_id:
        # 2.40.0: старый банк (карточка скрыта) не выбирается для новой заявки; заявка, уже стоящая на нём, его сохраняет.
        from .request_payment_account import card_hidden
        if card_hidden(s,a):raise HTTPException(409,'Карточка этого банковского счёта скрыта: выберите действующий банк.')
    if a.kind!=data.channel:raise HTTPException(422,'Канал оплаты не совпадает со счётом: банковская заявка оплачивается с банковского счёта, кассовая — из кассы.')
    if a.currency!=data.currency:raise HTTPException(422,'Валюта заявки не совпадает с валютой счёта списания.')
    if c.type!='outcome':raise HTTPException(422,'Для заявки на оплату выберите расходную статью.')
    if c.activity=='conversion':raise HTTPException(422,'Служебная статья конвертации валют не выбирается в заявке.')
    if data.date<a.opening_date:raise HTTPException(422,'Дата раньше начала учёта выбранного счёта.')
    enforce_lead_time(s,data.priority,data.date,today())
    return a,c

def set_pay_date(r,account,day):
    """2.43.0: дата оплаты от согласующего. Она же плановая дата заявки; до неё ручной «Факт оплаты» закрыт."""
    if day<account.opening_date:raise HTTPException(422,'Дата раньше начала учёта счёта.')
    if day<today():raise HTTPException(422,'Дата оплаты не может быть прошедшей.')
    r.due_date=day;r.pay_from=day

def request_state(r):
    return {'status':r.status,'stage':approval_stage(r),'date':str(r.due_date),'version':r.version,'checked_by':r.checked_by,
            'finance_approved_by':r.finance_approved_by,'approved_by':r.approved_by,'department':r.department or '',
            'pay_from':str(r.pay_from) if r.pay_from else None}

def create_request(s,u,data):
    """Черновик заявки внутри открытой записи: из формы «Заявок» или по заказу поставщику."""
    a,c=request_target(s,data);n=amount(data.amount)
    from .department_catalog import validate as validate_department
    validate_department(s,data.department)
    if data.status=='pending':
        message='Сначала сохраните черновик и приложите «Внутренняя заявка / Индент», затем отправьте заявку.' if a.kind in ('cash','card') else 'Сначала сохраните черновик и приложите «Внутренняя заявка / Индент» и «Договор / Счёт на оплату», затем отправьте заявку.'
        raise HTTPException(422,message)
    from .finance_author import new_finance_author
    from .request_retention import next_request_id
    r=PaymentRequest(id=next_request_id(s),creator_id=u.id,last_editor_id=u.id,category_id=c.id,account_id=a.id,counterparty=data.counterparty,counterparty_inn=data.counterparty_inn,amount=n,due_date=data.date,purpose=data.purpose,project=data.project,department=data.department,status='draft',priority=data.priority,
                     finance_author=new_finance_author(u))
    remember_counterparty(s,data.counterparty,data.counterparty_inn)
    s.add(r);s.flush()
    from .cash_funding import save_plan
    save_plan(s,u,r,data.cash_funding)
    log(s,u,'Создана заявка','request',r.id,json.dumps({'status':r.status,'version':r.version,'amount':money(n),'currency':a.currency,
        'category':c.name,'channel':a.kind,'date':str(r.due_date),'priority':r.priority,'department':r.department},ensure_ascii=False))
    from .treasury import after_request_saved
    after_request_saved(s,u,r,data.card,provided='card' in data.model_fields_set)
    return request_view(s,u,r)

@app.post('/api/requests')
def add_request(data:RequestIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,'request')
        return create_request(s,u,data)

from .stock_core import Id
from .stock_storage import stock_ready
@app.post('/api/purchases/orders/{id}/request',dependencies=[Depends(stock_ready)])
def add_order_request(id:Id,data:RequestIn,request:Request):
    """Заявка и её связь с заказом поставщику сохраняются вместе: потерянный ответ не оставит заявку без заказа."""
    from .purchases_api import attach_request, order_to_pay
    with unit(True) as s:
        u,_=session_user(s,request,'request')
        order=order_to_pay(s,u,id,data)
        view=create_request(s,u,data)
        attach_request(s,u,order,view['id'])
        return view

class RequestDeleteIn(Input):
    version:int=Field(ge=1)
    reason:str=Field(min_length=10,max_length=1000)

@app.post('/api/requests/{id}/delete')
def delete_request(id:int,data:RequestDeleteIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,'request_delete')
        r=get(s,PaymentRequest,id)
        if r.status=='deleted':raise HTTPException(404,'Запись не найдена.')
        check_request_version(r,data.version)
        from .cash_funding import require_settled_cash_receipt
        require_settled_cash_receipt(s,r)
        from .treasury import require_settled_conversions
        require_settled_conversions(s,r)
        before=request_json(s,r)
        entries=list(s.scalars(select(Ledger).where(Ledger.request_id==r.id)))
        documents=list(s.scalars(select(RequestDocument).where(RequestDocument.request_id==r.id)))
        # Keep immutable IDs, payment links and private document history for audit.
        # A deleted request no longer reserves funds or appears in active lists.
        log(s,u,'Удалена заявка','request',r.id,json.dumps({'before':before,'reason':data.reason,
            'preserved_ledger_ids':[e.id for e in entries],
            'documents':[{'id':d.id,'filename':d.filename,'sha256':d.sha256} for d in documents]},ensure_ascii=False))
        r.status='deleted'
        return {'deleted':True,'preserved_payments':len(entries)}

@app.put('/api/requests/{id}')
def edit_request(id:int,data:RequestEdit,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,('request','request_edit'));r=get(s,PaymentRequest,id)
        if not can_view_request(s,u,r):raise HTTPException(404,'Запись не найдена.')
        if r.creator_id!=u.id and 'request_edit' not in perms_of(u):raise HTTPException(403,'Редактировать может автор или финансовый руководитель.')
        check_request_version(r,data.version)
        from .cash_funding import require_unfunded,save_plan
        require_unfunded(s,r)
        if r.status=='rejected':raise HTTPException(409,'Отклонённая заявка хранится только для чтения. Создайте новую заявку.')
        if r.status not in ('draft','pending','returned'):raise HTTPException(409,'Редактирование доступно до утверждения. Утверждённую заявку сначала верните на доработку.')
        if r.creator_id!=u.id:act_with_right(u,'request_edit')
        a,c=request_target(s,data,r.account_id);n=amount(data.amount)
        before=request_json(s,r)
        party_changed = r.counterparty.strip()!=data.counterparty.strip()
        # Legacy clients omit INN: retain it only while the beneficiary stays the same.
        if 'counterparty_inn' in data.model_fields_set:r.counterparty_inn=data.counterparty_inn
        elif party_changed:r.counterparty_inn=''
        was_pending=r.status=='pending';route_changed=r.category_id!=c.id or get(s,Account,r.account_id).currency!=a.currency
        for key in ('account_id','category_id','counterparty','purpose','project','priority'):setattr(r,key,getattr(data,key))
        # Additive field: older clients that omit it must not erase an existing department.
        if 'department' in data.model_fields_set:
            from .department_catalog import validate as validate_department
            validate_department(s,data.department,r.department)
            r.department=data.department
        # 2.43.0: новая плановая дата от автора снимает дату оплаты, назначенную согласующим.
        if data.date!=r.due_date:r.pay_from=None
        r.amount=n;r.due_date=data.date;clear_approval(r);r.last_editor_id=u.id;r.decision_note=data.reason;r.status=data.status
        save_plan(s,u,r,data.cash_funding,provided='cash_funding' in data.model_fields_set)
        from .treasury import after_request_saved
        after_request_saved(s,u,r,data.card,provided='card' in data.model_fields_set)
        s.flush()
        if data.status=='pending':
            enforce_documents(s,r)
            if expense_amount(s,r):enforce_budget(s,r.category_id,r.due_date,a.currency,expense_amount(s,r),data.purpose,r.id)
            from .cash_funding import fee_budget
            fee_budget(s,r,data.purpose)
            if not was_pending or route_changed:snapshot_route(s,r,a.currency)
            elif r.route_policy is not None:
                # Правка отправленной заявки не ослабляет маршрут: из сохранённого снимка и текущей
                # политики статьи действует более строгий. Заявка без снимка (до 2.13) остаётся с директором.
                kept=(r.route_policy,r.route_threshold,r.route_at);stored=requires_director(r)
                snapshot_route(s,r,a.currency)
                if stored or not requires_director(r):r.route_policy,r.route_threshold,r.route_at=kept
            from .treasury_plan import keep_director
            keep_director(s,r)
        if party_changed:remember_counterparty(s,data.counterparty,r.counterparty_inn)
        s.flush()
        log(s,u,'Изменена заявка','request',r.id,json.dumps({'before':before,'after':request_json(s,r),'reason':data.reason,'version':r.version},ensure_ascii=False))
        return request_view(s,u,r)

def ensure_new_participant(s,u,r):
    """Автор и редакторы не согласуют свою заявку; один человек не проходит два этапа, в том числе по ВрИО."""
    if u.id in (r.creator_id,r.last_editor_id):raise HTTPException(403,'Автор и последний редактор не могут согласовать свою заявку, включая администратора. Нужен другой согласующий.')
    if u.id in round_participants(s,r):raise HTTPException(403,'Кто правил заявку или её файлы либо уже прошёл один из этапов, её не согласует: нужен другой согласующий.')

@app.post('/api/requests/{id}/decision')
def decide(id:int,data:DecisionIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request);r=get(s,PaymentRequest,id);a=get(s,Account,r.account_id)
        if data.action=='reject':raise HTTPException(422,'Отклонение больше не используется. Верните заявку на доработку с комментарием.')
        if data.action in ('cancel','stop'):raise HTTPException(422,'Такого действия нет: заявку возвращают на доработку или закрывают без оплаты с комментарием.')
        perms=perms_of(u)
        if data.action=='return_finance':
            # Плательщик канала, которому не хватило денег или бюджета при оплате.
            if not act_with_right(u,pay_right(a)):raise HTTPException(403,'Вернуть финансовому директору может плательщик этой заявки.')
        elif not ({'request','approve','request_check'} & perms):raise HTTPException(403,'Недостаточно прав.')
        if not can_view_request(s,u,r):raise HTTPException(404,'Запись не найдена.')
        # Без прав согласующего, проверяющего или финансового руководителя — только свои заявки.
        own_only=not ({'approve','request_edit','request_check'} & perms)
        if own_only and r.creator_id!=u.id and data.action!='return_finance':raise HTTPException(403,'Доступны только собственные заявки.')
        check_request_version(r,data.version)
        stage=approval_stage(r);before=request_state(r);note=data.note.strip();action_name=data.action
        if r.status=='approved' and data.action in ('return','return_finance','close','reschedule'):
            from .bank_statement_installments import require_no_open_parts
            require_no_open_parts(s,r)
        from .cash_funding import require_unfunded,require_settled_cash_receipt
        if data.action=='close':
            require_settled_cash_receipt(s,r)
            from .treasury import require_settled_conversions
            require_settled_conversions(s,r)
        elif data.action in ('return','return_finance','reschedule','submit'):require_unfunded(s,r)
        if data.action in ('return','reject'):
            # Заявка на доработке или отклонённая не видна плательщику: сумы на блочном счёте остались бы без этапов банка.
            from .treasury import require_block_settled
            require_block_settled(s,r)
        if data.action=='submit':
            if r.status not in ('draft','returned') or (r.creator_id!=u.id and 'request_edit' not in perms):raise HTTPException(403,'Отправить можно свой черновик или возвращённую заявку.')
            act_with_right(u,'request' if r.creator_id==u.id else 'request_edit')
            enforce_lead_time(s,r.priority,r.due_date,today());enforce_documents(s,r)
            if expense_amount(s,r):enforce_budget(s,r.category_id,r.due_date,a.currency,expense_amount(s,r),r.purpose,r.id)
            from .cash_funding import fee_budget
            fee_budget(s,r,r.purpose)
            clear_approval(r);r.status='pending';snapshot_route(s,r,a.currency)
            from .treasury_plan import keep_director
            keep_director(s,r)
        elif data.action=='check':
            if 'request_check' not in perms:raise HTTPException(403,'Реквизиты и комплектность проверяет расчётный бухгалтер компании.')
            ensure_new_participant(s,u,r)
            if stage!='check':raise HTTPException(409,'Заявка не ожидает проверки расчётного бухгалтера.')
            if not act_as(u,'accountant'):raise HTTPException(403,'Реквизиты и комплектность проверяет расчётный бухгалтер компании.')
            enforce_documents(s,r)
            from .cash_funding import fee_budget
            fee_budget(s,r,check_only=True)
            b=budget_state(s,r.category_id,str(r.due_date)[:7],a.currency,expense_amount(s,r),r.id)
            if expense_amount(s,r) and b['over'] and b['mode']=='hard':raise HTTPException(409,'Жёсткий лимит статьи превышен. Верните заявку на доработку или дождитесь пересмотра бюджета.')
            r.checked_by=u.id;r.checked_at=now()
        elif data.action=='approve':
            if 'approve' not in perms:raise HTTPException(403,'Недостаточно прав для согласования.')
            if u.id in (r.creator_id,r.last_editor_id):ensure_new_participant(s,u,r)
            if r.status!='pending':raise HTTPException(409,'Заявка уже обработана или не отправлена на согласование.')
            if stage=='check':raise HTTPException(409,'Сначала реквизиты и комплектность проверяет расчётный бухгалтер.')
            if not act_as(u,'finance' if stage=='finance' else 'director'):
                raise HTTPException(403,'Сначала требуется проверка финансового директора компании.' if stage=='finance' else 'Требуется отдельное подтверждение директора компании.')
            ensure_new_participant(s,u,r)
            from .services import converters_of
            if u.id in converters_of(s,r):raise HTTPException(403,'Кто перевёл заявку в валюту, её не согласует: нужен другой согласующий.')
            if data.date is not None:
                # 2.43.0: согласующий утверждает заявку с новой датой оплаты; бюджет ниже проверяется уже на её месяц.
                set_pay_date(r,a,data.date)
            b=(enforce_budget(s,r.category_id,r.due_date,a.currency,expense_amount(s,r),note,r.id) if expense_amount(s,r)
               else budget_state(s,r.category_id,str(r.due_date)[:7],a.currency,0,r.id))
            from .cash_funding import fee_budget
            fee_budget(s,r,note,final=stage=='director' or not requires_director(r))
            if stage=='finance':r.finance_approved_by=u.id
            else:r.approved_by=u.id
            # Директор участвует по снимку политики статьи; последний нужный этап завершает согласование.
            if stage=='director' or not requires_director(r):
                # Согласование подтверждает обязательство, а не наличие денег.
                # Фактическое покрытие проверяется атомарно при оплате.
                r.status='approved';r.approved_at=now();r.approved_overrun=max(r.approved_overrun or 0,overrun(b))
        elif data.action=='return':
            if not (('approve' in perms and act_with_right(u,'approve')) or ('request_check' in perms and act_as(u,'accountant'))):raise HTTPException(403,'Недостаточно прав для возврата.')
            if r.status not in ('pending','approved'):raise HTTPException(409,'Вернуть можно заявку на согласовании или утверждённую заявку.')
            if 'approve' not in perms and stage!='check':raise HTTPException(403,'Расчётный бухгалтер возвращает заявку на этапе проверки реквизитов.')
            if len(note)<10:raise HTTPException(422,'Укажите причину возврата не короче 10 символов.')
            r.status='returned';clear_approval(r)
        elif data.action=='return_finance':
            if r.status!='approved':raise HTTPException(409,'Вернуть финансовому директору можно только утверждённую неоплаченную заявку.')
            if len(note)<10:raise HTTPException(422,'Укажите причину возврата не короче 10 символов: чего не хватает для оплаты.')
            r.status='pending';clear_approval(r,keep_check=True)
        elif data.action=='close':
            if not ((r.creator_id==u.id and 'request' in perms) or ('approve' in perms and not own_only)):raise HTTPException(403,'Закрыть без оплаты может автор заявки, финансовый директор или директор.')
            act_with_right(u,'request' if r.creator_id==u.id and 'request' in perms else 'approve')
            if r.status=='rejected':raise HTTPException(409,'Отклонённая заявка хранится только для чтения.')
            if r.status not in ('draft','pending','approved','returned'):raise HTTPException(409,'Оплаченную или уже закрытую заявку закрыть нельзя.')
            if len(note)<10:raise HTTPException(422,'Укажите причину закрытия не короче 10 символов.')
            from .request_retention import permanently_delete_unpaid_request
            return permanently_delete_unpaid_request(s,u,r)
        elif data.action=='reschedule':
            if 'request_edit' not in perms or r.status not in ('pending','approved'):raise HTTPException(403,'Перенос недоступен.')
            act_with_right(u,'request_edit')
            if not data.date or len(note)<10:raise HTTPException(422,'Нужны новая дата и причина не короче 10 символов.')
            if data.date<a.opening_date:raise HTTPException(422,'Дата раньше начала учёта счёта.')
            if ('approve' in perms and (has_role(u,'finance') or has_role(u,'director')) and u.role!='admin'
                    and u.id not in (r.creator_id,r.last_editor_id)):
                # 2.43.0 (решение владельца 01.12.2026): финансовый директор и директор переносят дату оплаты без
                # нового согласования — заявка остаётся в своём статусе, отметки согласования сохраняются. Свою заявку
                # (автор или последний редактор) согласующий так не переносит: она идёт прежним путём, на согласование.
                month=str(r.due_date)[:7]
                set_pay_date(r,a,data.date)
                if r.status=='approved' and str(r.due_date)[:7]!=month:
                    # Другой месяц — другой бюджет: превышение там никто не принимал, поэтому перенос без нового
                    # согласования возможен только в месяц, где бюджета статьи хватает.
                    if expense_amount(s,r):
                        b=budget_state(s,r.category_id,str(r.due_date)[:7],a.currency,expense_amount(s,r),r.id)
                        if b['over']:raise HTTPException(409,f'Бюджет статьи на {str(r.due_date)[:7]} превышен: перенос на этот месяц без нового согласования невозможен. Пересмотрите бюджет, либо плательщик возвращает заявку финансовому директору и она утверждается заново с новой датой.')
                    r.approved_overrun=0
                    from .cash_funding import fee_budget,funding_for
                    funding=funding_for(s,r.id)
                    if funding is not None and funding.fee_amount:
                        # Комиссия снятия наличных: превышение её статьи в новом месяце тоже никто не принимал.
                        bank=get(s,Account,funding.bank_account_id)
                        extra=funding.fee_amount+(expense_amount(s,r) if funding.fee_category_id==r.category_id else 0)
                        if budget_state(s,funding.fee_category_id,str(r.due_date)[:7],bank.currency,extra,r.id)['over']:
                            raise HTTPException(409,f'Бюджет статьи на {str(r.due_date)[:7]} превышен: перенос на этот месяц без нового согласования невозможен. Пересмотрите бюджет, либо плательщик возвращает заявку финансовому директору и она утверждается заново с новой датой.')
                    fee_budget(s,r,note,final=True)
                action_name='pay_date'
            else:
                enforce_lead_time(s,r.priority,data.date,today())
                r.due_date=data.date;r.pay_from=None;r.status='pending';clear_approval(r,keep_check=True);r.last_editor_id=u.id
        r.decision_note=data.note
        s.flush()
        detail={'before':before,'after':request_state(r),'reason':data.note}
        if data.action=='submit':detail['route']=route_json(r,a.currency)
        # 2.43.0: перенос даты оплаты согласующим — не правка заявки: отдельная запись журнала (он остаётся согласующим).
        log(s,u,'Действие по заявке: '+action_name,'request',r.id,json.dumps(detail,ensure_ascii=False))
        if data.action=='approve' and r.status=='approved':
            # 2.47.0: банк уже оплатил эту заявку по подтверждённой выписке — заявка закрывается сразу, датой банка.
            from .request_auto_close import auto_close_by_statement
            if auto_close_by_statement(s,u,r):s.flush()
        return request_view(s,u,r)

@app.get('/api/receipts')
def get_receipts(request:Request):
    with unit() as s:
        user,_=session_user(s,request,('view','overview','calendar'))
        result=[]
        for r in s.scalars(select(Receipt).where(Receipt.status!='cancelled').order_by(Receipt.id.desc()).limit(500)):
            a=get(s,Account,r.account_id)
            result.append({'id':r.id,'account_id':a.id,'account':a.name,'currency':a.currency,'category_id':r.category_id,
                'counterparty':r.counterparty,'inn':r.inn,'version':r.version,'amount':money(r.amount),'date':str(r.due_date),'note':r.note,'status':r.status,
                'can_edit':r.status=='expected' and 'receipt_edit' in perms_of(user),
                'can_delete':r.status=='expected' and 'receipt_delete' in perms_of(user)})
        return result
@app.post('/api/receipts')
def add_receipt(data:ReceiptIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,('schedule','receipts'));a=get(s,Account,data.account_id);category=get(s,Category,data.category_id)
        from .cash_funding import require_regular_account
        require_regular_account(a)
        if category.activity in ('unclassified','conversion'):raise HTTPException(422,'Для плана выберите обычную статью поступлений.')
        if 'schedule' not in perms_of(u) and category.type!='income':
            raise HTTPException(422,'Для плана поступления выберите доходную статью.')
        if a.archived:raise HTTPException(409,'Счёт в архиве.')
        if data.date<a.opening_date:raise HTTPException(422,'Дата раньше начала учёта счёта.')
        r=Receipt(account_id=a.id,category_id=data.category_id,counterparty=data.counterparty,inn=data.inn,amount=amount(data.amount),due_date=data.date,note=data.note,creator_id=u.id)
        remember_counterparty(s,data.counterparty,data.inn)
        s.add(r);s.flush();log(s,u,'План поступления','receipt',r.id,data.counterparty);return {'id':r.id}

@app.put('/api/receipts/{id}')
def edit_receipt(id:int,data:ReceiptIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,'receipt_edit');r=get(s,Receipt,id)
        if r.status!='expected':raise HTTPException(409,'Полученное поступление нельзя изменить как план.')
        if data.version!=r.version:raise HTTPException(409,'План поступления изменён. Обновите данные и повторите правку.')
        a=get(s,Account,data.account_id);c=get(s,Category,data.category_id)
        from .cash_funding import require_regular_account
        require_regular_account(a)
        if c.activity in ('unclassified','conversion'):raise HTTPException(422,'Для плана выберите обычную статью поступлений.')
        if c.type!='income':raise HTTPException(422,'Для плана поступления выберите доходную статью.')
        if a.archived:raise HTTPException(409,'Счёт в архиве.')
        if data.date<a.opening_date:raise HTTPException(422,'Дата раньше начала учёта счёта.')
        before={'amount':money(r.amount),'counterparty':r.counterparty,'inn':r.inn,'date':str(r.due_date),'note':r.note}
        party_changed=(r.counterparty.strip(),r.inn)!=(data.counterparty.strip(),data.inn)
        for key in ('account_id','category_id','counterparty','inn','note'):setattr(r,key,getattr(data,key))
        r.amount=amount(data.amount);r.due_date=data.date
        if party_changed:remember_counterparty(s,data.counterparty,data.inn)
        s.flush();log(s,u,'Изменён план поступления','receipt',r.id,json.dumps({'before':before,'after':data.model_dump(mode='json')},ensure_ascii=False))
        return {'id':r.id,'version':r.version}

@app.delete('/api/receipts/{id}')
def delete_receipt(id:int,request:Request,version:int=Query(ge=1)):
    with unit(True) as s:
        u,_=session_user(s,request,'receipt_delete');r=get(s,Receipt,id)
        if r.status!='expected' or s.scalar(select(Ledger.id).where(Ledger.receipt_id==id).limit(1)):
            raise HTTPException(409,'Удалить можно только ожидаемое поступление.')
        if version!=r.version:raise HTTPException(409,'План поступления изменён. Обновите данные и повторите правку.')
        before={'account_id':r.account_id,'category_id':r.category_id,'amount':money(r.amount),
                'counterparty':r.counterparty,'inn':r.inn,'date':str(r.due_date),'note':r.note,'version':r.version}
        # Remove only the forecast; keep the original record and its author for audit.
        r.status='cancelled';s.flush()
        log(s,u,'Удалён план поступления','receipt',r.id,json.dumps(before,ensure_ascii=False))
        return {'id':r.id,'version':r.version,'status':r.status}

@app.get('/api/ledger')
def ledger_list(request:Request,include_deleted:bool=False,date_from:Optional[date]=None,date_to:Optional[date]=None,currency:Optional[Literal['UZS','USD','EUR']]=None,q:str='',page:int=Query(1,ge=1),page_size:int=Query(10,ge=1,le=100),paginated:bool=False,kind:Optional[Literal['in','out','transfer','flow']]=None,effective_only:bool=False):
    with unit() as s:
        u,_=session_user(s,request,'ledger')
        if include_deleted and u.role!='admin':raise HTTPException(403,'Удалённые операции доступны администратору холдинга.')
        deleted_ids=deleted_ledger_ids(s)
        from .cash_funding import protected_ledger_ids
        from .treasury import conversion_leg_ids
        funding_legs=protected_ledger_ids(s);conversion_legs=conversion_leg_ids(s)
        if date_from and date_to and date_from>date_to:raise HTTPException(422,'Начало периода позже окончания.')
        query = effective_cashflows(s) if effective_only else select(Ledger)
        query = query.join(Account,Account.id==Ledger.account_id).outerjoin(Category,Category.id==Ledger.category_id)
        if not include_deleted:query=query.where(Ledger.id.not_in(deleted_ids))
        # Плательщик без просмотра реестра видит операции только своего канала: кассир — кассу, бухгалтер — банк.
        channels=payment_channels(perms_of(u))
        if 'view' not in perms_of(u) and channels:
            # Перевод хранится на счёте-источнике: пополнение кассы с банка тоже движение кассы.
            from sqlalchemy.orm import aliased
            target=aliased(Account)
            query=query.outerjoin(target,target.id==Ledger.to_account_id).where(or_(Account.kind.in_(sorted(channels)),target.kind.in_(sorted(channels))))
        if currency:query=query.where(Account.currency==currency)
        if kind == 'flow': query = query.where(Ledger.kind.in_(('in', 'out')))
        elif kind: query = query.where(Ledger.kind == kind)
        if date_from:query=query.where(Ledger.date>=date_from)
        if date_to:query=query.where(Ledger.date<=date_to)
        if q:query=query.where(or_(Ledger.counterparty.ilike('%'+q+'%'),Ledger.reference.ilike('%'+q+'%'),Ledger.note.ilike('%'+q+'%'),Account.name.ilike('%'+q+'%'),Category.name.ilike('%'+q+'%')))
        total=s.scalar(select(func.count()).select_from(query.subquery()))
        query=query.order_by(Ledger.date.desc(),Ledger.id.desc())
        entries=list(s.scalars(query.offset((page-1)*page_size).limit(page_size) if paginated else query.limit(500)))
        page_ids={t.id for t in entries}
        account_ids={id for t in entries for id in (t.account_id,t.to_account_id) if id is not None}
        category_ids={t.category_id for t in entries if t.category_id is not None}
        acc={a.id:a for a in s.scalars(select(Account).where(Account.id.in_(account_ids)))} if account_ids else {}
        cats={c.id:c.name for c in s.scalars(select(Category).where(Category.id.in_(category_ids)))} if category_ids else {}
        # A reversal outside this page/date/search still protects its original.
        # Keep the same raw-ledger/company semantics, including deleted reversals.
        reversed_ids=set(s.scalars(select(Ledger.reversal_of).where(Ledger.reversal_of.in_(page_ids)))) if page_ids else set()
        items=[{'id':t.id,'date':str(t.date),'kind':t.kind,'account_id':t.account_id,'account':acc[t.account_id].name,
                 'to_account':acc[t.to_account_id].name if t.to_account_id else '', 'currency':acc[t.account_id].currency,
                 'category':cats.get(t.category_id,'Внутренний перевод'),'amount':money(t.amount),'counterparty':t.counterparty,
                 'reference':t.reference,'note':t.note,'request_id':t.request_id,'receipt_id':t.receipt_id,
                 'can_attach_document':can_attach_document(u,t),
                 'category_id':t.category_id,'to_account_id':t.to_account_id,
                 'cash_funding_protected':t.id in funding_legs,'conversion_leg':t.id in conversion_legs,'can_reverse':(t.id not in funding_legs or t.id in conversion_legs) and not t.reversal_of and t.id not in reversed_ids,
                 'edit_token':ledger_edit_token(t),'deleted':t.id in deleted_ids,'can_delete':u.role=='admin' and t.id not in deleted_ids and t.id not in funding_legs,
                 'can_edit':u.role=='admin' and t.id not in deleted_ids and not t.reversal_of and t.id not in reversed_ids and t.id not in funding_legs,
                 'reversal_of':t.reversal_of,'reversed':t.id in reversed_ids} for t in entries]
        return {'items':items,'total':total,'page':page,'page_size':page_size} if paginated else items
@app.post('/api/ledger')
def add_ledger(data:LedgerIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request)
        if not ('write' in perms_of(u) or payment_channels(perms_of(u))):raise HTTPException(403,'У вашей роли нет прав на это действие.')
        # Оплату заявки отмечает проверка плательщика; прочие операции идут по праву записи (в том числе ВрИО).
        if not data.request_id and 'write' in perms_of(u):act_with_right(u,'write')
        if data.request_id:
            linked=get(s,PaymentRequest,data.request_id)
            if get(s,Account,linked.account_id).kind=='card':
                raise HTTPException(409,'Оплата корпоративной картой проводится в карточке заявки: там учитываются комиссия и остаток карты.')
        if data.category_id and get(s,Category,data.category_id).activity=='conversion':
            raise HTTPException(422,'Служебная статья конвертации валют ставится только этапами конвертации в валютной заявке.')
        t=post_ledger(s,u,data,manual_payment=True)
        if not data.request_id and not data.receipt_id:remember_counterparty(s,data.counterparty)
        return {'id':t.id}
def ledger_edit_token(entry):
    import hashlib
    return hashlib.sha256(json.dumps({k:str(getattr(entry,k)) for k in ('account_id','to_account_id','category_id','kind','amount','date','counterparty','reference','note','request_id','receipt_id','reversal_of')},sort_keys=True).encode()).hexdigest()

class LedgerEditIn(LedgerIn):
    expected:str=Field(min_length=64,max_length=64)
    reason:str=Field(min_length=10,max_length=1000)

@app.put('/api/ledger/{id}')
def edit_ledger(id:int,data:LedgerEditIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,'write')
        if u.role!='admin':raise HTTPException(403,'Операции редактирует администратор холдинга.')
        old=get(s,Ledger,id)
        from .cash_funding import require_independent_ledger
        require_independent_ledger(s,old)
        if any(get(s,Account,x).archived for x in (old.account_id,old.to_account_id) if x):raise HTTPException(409,'Счёт в архиве. Сначала восстановите его.')
        if ledger_edit_token(old)!=data.expected:raise HTTPException(409,'Операция уже изменена. Обновите данные.')
        if old.reversal_of or s.scalar(select(Ledger.id).where(Ledger.reversal_of==id)):raise HTTPException(409,'Операция уже сторнирована.')
        before={k:str(getattr(old,k)) for k in ('account_id','to_account_id','category_id','kind','amount','date','counterparty','reference','note')}
        fields=('account_id','to_account_id','category_id','kind','date','counterparty')
        if data.category_id and get(s,Category,data.category_id).activity=='conversion':
            raise HTTPException(422,'Служебная статья конвертации валют ставится только этапами конвертации в валютной заявке.')
        same=amount(data.amount)==old.amount and all(getattr(data,k)==getattr(old,k) for k in fields)
        if data.request_id!=old.request_id or data.receipt_id!=old.receipt_id:raise HTTPException(422,'Связь операции с документом менять нельзя.')
        if same:
            if old.reference != data.reference:
                require_unused_conversion_document(s, [x for x in (old.account_id, old.to_account_id) if x],
                                                   data.reference.strip(), old.date)
            old.reference=data.reference;old.note=data.note
            log(s,u,'Изменены реквизиты операции','ledger',id,json.dumps({'before':before,'reason':data.reason},ensure_ascii=False))
            return {'id':old.id}
        # 2.44.0: исправление нетронутой автоматической записи выписки «Не распределено» не оставляет её строку
        # мёртвой: исправленная операция остаётся этим же движением банка (например, перевод на свой счёт) и строка
        # связывается с ней, иначе строка возвращается на проверку. Строка с повтором в другой выписке — отказ.
        from .bank_statement_suspense import relinked,suspense_line
        waiting=suspense_line(s,old)
        if old.request_id or old.receipt_id:raise HTTPException(409,'Связанный платёж исправляется через сторно и исходный документ. Реквизиты можно изменить без изменения суммы.')
        # Correct an independent actual movement atomically: inverse + new movement.
        # The old amount, its attachments and audit trail remain inspectable.
        inverse=Ledger(account_id=old.to_account_id if old.kind=='transfer' else old.account_id,
            to_account_id=old.account_id if old.kind=='transfer' else None,category_id=old.category_id,
            kind={'in':'out','out':'in','transfer':'transfer'}[old.kind],amount=old.amount,date=old.date,
            counterparty=old.counterparty,reference=reversal_reference(s,old.to_account_id if old.kind=='transfer' else old.account_id,old.id),
            note=data.reason,reversal_of=old.id,creator_id=u.id)
        s.add(inverse);s.flush()
        replacement_data=data
        if data.account_id==old.account_id and data.reference==old.reference:
            replacement_data=data.model_copy(update={'reference':f'CORR-{old.id}-{data.expected[:12]}'})
        replacement=post_ledger(s,u,replacement_data);s.flush()
        if waiting is not None:relinked(s,u,waiting,old,replacement,inverse,data.reason)
        for account_id in {old.account_id,old.to_account_id,data.account_id,data.to_account_id}-{None}:
            account=get(s,Account,account_id);validate_running_balance(s,account);enforce_reservations_after_correction(s,account)
        log(s,u,'Исправлена операция','ledger',id,json.dumps({'before':before,'replacement_id':replacement.id,'reason':data.reason},ensure_ascii=False))
        return {'id':replacement.id}

def reverse_ledger_entry(s,u,t,reason,allow_archived=False,*,defer_balance_checks=False,skip_reservations=False):
    id=t.id
    from .cash_funding import require_independent_ledger
    require_independent_ledger(s,t)
    if not allow_archived and any(get(s,Account,x).archived for x in (t.account_id,t.to_account_id) if x):raise HTTPException(409,'Счёт в архиве. Сначала восстановите его.')
    if t.reversal_of or s.scalar(select(Ledger.id).where(Ledger.reversal_of==id)):raise HTTPException(409,'Сторнирование уже выполнено или это запись сторно.')
    inverse_account=t.to_account_id if t.kind=='transfer' else t.account_id
    inv=Ledger(account_id=inverse_account,to_account_id=t.account_id if t.kind=='transfer' else None,
               kind={'in':'out','out':'in','transfer':'transfer'}[t.kind],amount=t.amount,date=t.date,
               category_id=t.category_id,counterparty=t.counterparty,reference=reversal_reference(s,inverse_account,t.id),note=reason,reversal_of=t.id,creator_id=u.id)
    s.add(inv)
    # Освобождаем уникальную связь оплаты, но сохраняем историю в журнале.
    if t.request_id:
        linked=get(s,PaymentRequest,t.request_id)
        from .bank_statement_historical_requests import historical_original_status
        original_status=historical_original_status(s,t)
        from .bank_statement_installments import undo_part
        undo_part(s,u,linked,t)
        if linked.status!='deleted':linked.status=original_status or 'approved'
        log(s,u,'Отмена оплаты заявки','request',t.request_id,f'Сторно операции {id}');t.request_id=None
    if t.receipt_id:
        get(s,Receipt,t.receipt_id).status='expected';log(s,u,'Отмена поступления','receipt',t.receipt_id,f'Сторно операции {id}');t.receipt_id=None
    s.flush()
    if not defer_balance_checks:
        validate_running_balance(s,get(s,Account,t.account_id))
        if t.to_account_id:validate_running_balance(s,get(s,Account,t.to_account_id))
        from .bank_statement_guard import refresh_reconciliation_after_reversal
        refresh_reconciliation_after_reversal(s,u,t)
    # The inverse entry is already included in the actual balance. Check
    # only the account losing money, with required=0, to avoid a second debit.
    # skip_reservations (2.44.0): возврат на проверку автоматического поступления выписки — оно снова «ждёт», как
    # до проведения, и резервы утверждённых заявок этому не мешают.
    if not defer_balance_checks and not skip_reservations and t.kind in ('in','transfer'):
        reduced_account=t.to_account_id if t.kind=='transfer' else t.account_id
        enforce_reservations_after_correction(s,get(s,Account,reduced_account))
    log(s,u,'Сторно операции (исходная дата)','ledger',id,reason)
    return inv

@app.post('/api/ledger/{id}/reverse')
def reverse(id:int,data:ReverseIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,'write')
        own=company_role(u)
        if not (act_as(u,own) if own in ('finance','director') else (act_as(u,'finance') or act_as(u,'director'))):
            raise HTTPException(403,'Сторно выполняет финансовый директор или директор компании.')
        t=get(s,Ledger,id)
        # Сторно любой операции конвертации отменяет конвертацию целиком: сумы, комиссию и валюту.
        from .treasury import cancel_conversion,conversion_by_ledger
        conversion=conversion_by_ledger(s,t.id)
        if conversion is not None:
            return {'id':cancel_conversion(s,u,conversion,data.reason,t.id).id}
        # 2.44.0: сторно нетронутой автоматической записи выписки «Не распределено» возвращает её строку на проверку
        # (то же, что «Вернуть на проверку»), иначе строка осталась бы и не проведённой, и не видимой в списках.
        from .bank_statement_suspense import returned,suspense_line
        waiting=suspense_line(s,t)
        inv=reverse_ledger_entry(s,u,t,data.reason)
        if waiting is not None:returned(s,u,waiting,t,inv,data.reason)
        return {'id':inv.id}

class LedgerDeleteIn(ReverseIn):
    expected:str=Field(min_length=64,max_length=64)

@app.delete('/api/ledger/{id}')
def delete_ledger(id:int,data:LedgerDeleteIn,request:Request):
    with unit(True) as s:
        u,_=session_user(s,request,'write')
        if u.role!='admin':raise HTTPException(403,'Операции удаляет администратор холдинга.')
        clicked=get(s,Ledger,id)
        from .cash_funding import require_independent_ledger
        require_independent_ledger(s,clicked)
        if ledger_edit_token(clicked)!=data.expected:raise HTTPException(409,'Операция уже изменена. Обновите данные.')
        registry=ledger_deletion_registry(s)
        t=get(s,Ledger,clicked.reversal_of) if clicked.reversal_of else clicked
        # Через сторно нельзя удалить защищённую операцию документа (конвертация, получение наличных).
        if t.id!=clicked.id:require_independent_ledger(s,t)
        if str(t.id) in registry:raise HTTPException(409,'Операция уже удалена.')
        before={k:str(getattr(t,k)) for k in ('account_id','to_account_id','category_id','kind','amount','date','counterparty','reference','note','request_id','receipt_id')}
        inv=s.scalar(select(Ledger).where(Ledger.reversal_of==t.id))
        if inv is None:
            from .bank_statement_suspense import returned,suspense_line
            waiting=suspense_line(s,t)
            inv=reverse_ledger_entry(s,u,t,data.reason,allow_archived=True)
            if waiting is not None:returned(s,u,waiting,t,inv,data.reason)
        entry={'ids':[t.id,inv.id],'reason':data.reason,'deleted_by':u.id,'deleted_at':str(now()),'before':before}
        registry[str(t.id)]=entry
        row=get_setting(s,'ledger_deletions')
        if row:row.value=json.dumps(registry,ensure_ascii=False)
        else:s.add(Setting(key=setting_key(s,'ledger_deletions'),value=json.dumps(registry,ensure_ascii=False)))
        log(s,u,'Удалена операция','ledger',t.id,json.dumps(entry,ensure_ascii=False))
        return {'id':t.id,'deleted':True,'ids':entry['ids']}

# Statement deletion is a separate, holding-administrator-only operation.
# The original statement and both sides of the reversals remain as audit data.
class BankStatementDeleteIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    confirm:bool
    reason:str=Field(min_length=10,max_length=1000)
    expected:str=Field(pattern=r'^[0-9a-f]{64}$')

def _statement_delete_snapshot(s,batch):
    import hashlib
    from .bank_statement_models import BankStatementBatch, BankStatementLine
    owned_statuses=CREATED_BANK_STATUSES
    lines=list(s.scalars(select(BankStatementLine).where(BankStatementLine.batch_id==batch.id).order_by(BankStatementLine.id)))
    owned={line.ledger_id for line in lines if line.status in owned_statuses and line.ledger_id}
    ledger={entry.id:entry for entry in s.scalars(select(Ledger).where(Ledger.id.in_(owned)))} if owned else {}
    registry=ledger_deletion_registry(s)
    reversals={entry.reversal_of:entry.id for entry in s.scalars(select(Ledger).where(Ledger.reversal_of.in_(owned)))} if owned else {}
    request_ids={entry.request_id for entry in ledger.values() if entry.request_id}
    receipt_ids={entry.receipt_id for entry in ledger.values() if entry.receipt_id}
    requests={str(item.id):{'status':item.status,'version':item.version} for item in s.scalars(select(PaymentRequest).where(PaymentRequest.id.in_(request_ids)))} if request_ids else {}
    receipts={str(item.id):{'status':item.status,'version':item.version} for item in s.scalars(select(Receipt).where(Receipt.id.in_(receipt_ids)))} if receipt_ids else {}
    guard=s.get(Setting,f'bsu:{batch.company_id}:{batch.account_id}:{batch.id}')
    account=get(s,Account,batch.account_id)
    links=list(s.execute(select(BankStatementLine.id,BankStatementLine.ledger_id).join(BankStatementBatch,
        BankStatementBatch.id==BankStatementLine.batch_id).where(BankStatementBatch.status=='committed',
        BankStatementBatch.id!=batch.id,BankStatementLine.ledger_id.in_(owned)))) if owned else []
    # Snapshot every other statement whose balance could change; the transaction
    # compares its actual opening/closing after reversal before allowing delete.
    affected_accounts={batch.account_id}
    affected_accounts.update(entry.to_account_id for entry in ledger.values() if entry.to_account_id)
    later=list(s.scalars(select(BankStatementBatch).where(BankStatementBatch.status=='committed',
        BankStatementBatch.id!=batch.id,BankStatementBatch.account_id.in_(affected_accounts),
        BankStatementBatch.period_to>=batch.period_from).order_by(BankStatementBatch.id))) if batch.status=='committed' else []
    payload={'batch':{'id':batch.id,'company_id':batch.company_id,'account_id':batch.account_id,'status':batch.status,
        'sha256':batch.sha256,'period_from':str(batch.period_from),'period_to':str(batch.period_to)},
        'lines':[{k:str(getattr(line,k)) for k in ('id','status','ledger_id','request_id','fingerprint','date','amount','direction','classification','include_in_daily')} for line in lines],
        'ledgers':{str(id):ledger_edit_token(entry) for id,entry in ledger.items()},
        'reversals':reversals,'deleted':{str(id):registry.get(str(id)) for id in owned if str(id) in registry},
        'requests':requests,'receipts':receipts,'guard':guard.value if guard else None,
        'account':{'opening':account.opening,'opening_date':str(account.opening_date),'currency':account.currency,
            'archived':account.archived,'balance':account_balance(s,account)},
        'affected_accounts':{str(item.id):{'opening':item.opening,'opening_date':str(item.opening_date),
            'currency':item.currency,'archived':item.archived,'balance':account_balance(s,item)}
            for item in s.scalars(select(Account).where(Account.id.in_(affected_accounts)))},
        'external_links':sorted((int(a),int(b)) for a,b in links),
        'dependent_statements':[(other.id,str(other.period_from),str(other.period_to)) for other in later]}
    token=hashlib.sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return lines,ledger,registry,reversals,links,later,token

@app.get('/api/bank-statements/admin/batches')
def statement_admin_batches(request:Request):
    from .bank_statement_models import BankStatementBatch, BankStatementLine
    with unit() as s:
        u,_=session_user(s,request,'write')
        if u.role!='admin':raise HTTPException(403,'Выписки удаляет только администратор холдинга.')
        batches=list(s.execute(select(BankStatementBatch,Account).join(Account,Account.id==BankStatementBatch.account_id)
            .where(BankStatementBatch.status.in_(('preview','committed'))).order_by(BankStatementBatch.id.desc())))
        items=[]
        owned_statuses=CREATED_BANK_STATUSES
        # Read only the fields required for counts, in one query for the whole
        # company. The expensive signed state is built when an admin opens one row.
        grouped={}
        for batch_id,status,ledger_id in s.execute(select(BankStatementLine.batch_id,BankStatementLine.status,BankStatementLine.ledger_id)
            .join(BankStatementBatch,BankStatementBatch.id==BankStatementLine.batch_id)
            .where(BankStatementBatch.status.in_(('preview','committed')),BankStatementLine.ledger_id.is_not(None))):
            owned_ids,linked_ids=grouped.setdefault(batch_id,(set(),set()))
            (owned_ids if status in owned_statuses else linked_ids).add(ledger_id)
        for batch,account in batches:
            owned_ids,linked_ids=grouped.get(batch.id,(set(),set()))
            items.append({'id':batch.id,'filename':batch.filename,'status':batch.status,'account_name':account.name,
                'currency':batch.currency,'period_from':str(batch.period_from),'period_to':str(batch.period_to),
                'operation_count':len(owned_ids),'linked_count':len(linked_ids-owned_ids)})
        return {'items':items}

@app.get('/api/bank-statements/{id}/delete-preview')
def statement_admin_delete_preview(id:int,request:Request):
    from .bank_statement_models import BankStatementBatch
    with unit() as s:
        u,_=session_user(s,request,'write')
        if u.role!='admin':raise HTTPException(403,'Выписки удаляет только администратор холдинга.')
        batch=get(s,BankStatementBatch,id)
        if batch.status not in ('preview','committed'):raise HTTPException(409,'Выписка уже удалена или недоступна.')
        account=get(s,Account,batch.account_id)
        lines,ledger,registry,reversals,links,later,token=_statement_delete_snapshot(s,batch)
        owned={line.ledger_id for line in lines if line.status in CREATED_BANK_STATUSES and line.ledger_id}
        linked={line.ledger_id for line in lines if line.ledger_id and line.ledger_id not in owned}
        return {'id':batch.id,'filename':batch.filename,'status':batch.status,'account_name':account.name,'currency':batch.currency,
            'period_from':str(batch.period_from),'period_to':str(batch.period_to),'operation_count':len(owned),
            'linked_count':len(linked),'delete_token':token}

@app.post('/api/bank-statements/{id}/delete')
def statement_admin_delete(id:int,data:BankStatementDeleteIn,request:Request):
    from .bank_statement_models import BankStatementBatch
    if not data.confirm or len(data.reason.strip())<10:
        raise HTTPException(422,'Подтвердите удаление и укажите причину (не менее 10 символов).')
    with unit(True) as s:
        u,_=session_user(s,request,'write')
        if u.role!='admin':raise HTTPException(403,'Выписки удаляет только администратор холдинга.')
        batch=get(s,BankStatementBatch,id)
        if batch.status not in ('preview','committed'):raise HTTPException(409,'Выписка уже удалена или недоступна.')
        lines,ledger,registry,reversals,links,later,token=_statement_delete_snapshot(s,batch)
        if not secrets.compare_digest(token,data.expected):raise HTTPException(409,'Выписка или её операции изменились. Обновите список.')
        if links:raise HTTPException(409,'Операция связана с другой выпиской. Сначала проверьте эту связь.')
        account=get(s,Account,batch.account_id)
        other_balances={other.id:(day_start_balance(s,get(s,Account,other.account_id),other.period_from),
            account_balance(s,get(s,Account,other.account_id),other.period_to)) for other in later}
        # 2.45.0: a later statement may have been posted because lines of THIS statement, still waiting, explain its
        # opening. Without them its difference with the book would have no explanation: delete the later one first.
        from .bank_statement_carry import earlier_waiting
        def explained_by_waiting(other):
            # Does the bank opening of `other` equal the book plus the net of the lines waiting before it? (Also when
            # a debit and a receipt of the same sum wait and the difference is zero; an empty set has the net zero.)
            other_account=get(s,Account,other.account_id)
            if not other.source_ready or other.period_from<other_account.opening_date:return False
            gap=other.opening-day_start_balance(s,other_account,other.period_from)
            return gap==earlier_waiting(s,other,other_account)['net']
        explained={other.id:explained_by_waiting(other) for other in later}
        owned_lines=[line for line in lines if line.status in CREATED_BANK_STATUSES]
        for line in owned_lines:
            entry=ledger.get(line.ledger_id)
            matching_kind=bool(entry and (entry.kind==line.direction or
                line.status=='historical_transfer_posted' and line.direction=='out' and entry.kind=='transfer'
                and entry.to_account_id and entry.to_account_id!=batch.account_id))
            if not entry or entry.account_id!=batch.account_id or entry.date!=line.date or entry.amount!=line.amount or entry.reference!='BANK-'+line.fingerprint or not matching_kind:
                raise HTTPException(409,'Созданная выпиской операция изменилась. Проверьте её вручную.')
            if entry.id in reversals and str(entry.id) not in registry:
                raise HTTPException(409,'Операция уже сторнирована или исправлена. Проверьте её вручную перед удалением выписки.')
        # Reverse the whole statement before validating its final financial state.
        # Its own pending debits must not survive as artificial reservation holds.
        removed=[]
        try:
            # Reverse final payments before their parts. Otherwise the parent
            # is still closed when a part tries to restore the unpaid reserve.
            from .bank_statement_installments import request_parts
            parts=request_parts(s,[e.request_id for e in ledger.values() if e.request_id])
            for entry in sorted(ledger.values(),key=lambda e:(e.kind not in ('out','transfer'),
                    'parent' in parts.get(e.request_id,{}),e.date,e.id)):
                if str(entry.id) in registry:continue
                before={k:str(getattr(entry,k)) for k in ('account_id','to_account_id','category_id','kind','amount','date','counterparty','reference','note','request_id','receipt_id')}
                inverse=reverse_ledger_entry(s,u,entry,data.reason.strip(),allow_archived=True,defer_balance_checks=True)
                info={'ids':[entry.id,inverse.id],'reason':data.reason.strip(),'deleted_by':u.id,'deleted_at':str(now()),'before':before,'bank_statement_id':batch.id}
                registry[str(entry.id)]=info;removed.append(entry.id)
                log(s,u,'Удалена операция из выписки','ledger',entry.id,json.dumps(info,ensure_ascii=False))
            marker=s.get(Setting,f'bsu:{batch.company_id}:{batch.account_id}:{batch.id}')
            if marker:s.delete(marker)
            batch.status='deleted'
            s.flush()
            from .bank_statement_guard import refresh_reconciliation_after_reversal
            changed=[entry for entry in ledger.values() if entry.id in removed]
            for entry in changed:
                refresh_reconciliation_after_reversal(s,u,entry)
            affected={aid for entry in changed for aid in (entry.account_id,entry.to_account_id) if aid}
            for account_id in sorted(affected):
                final_account=get(s,Account,account_id)
                try:
                    validate_running_balance(s,final_account)
                    enforce_reservations_after_correction(s,final_account)
                except HTTPException as exc:
                    raise HTTPException(409,f'Счёт «{final_account.name}» ({final_account.currency}): '+str(exc.detail))
            for other in later:
                other_account=get(s,Account,other.account_id)
                if other_balances[other.id]!=(day_start_balance(s,other_account,other.period_from),account_balance(s,other_account,other.period_to)):
                    raise HTTPException(409,'Изменится остаток другой подтверждённой выписки. Сначала удалите её или сверьте с бухгалтером.')
                if explained.get(other.id) and not explained_by_waiting(other):
                    raise HTTPException(409,f'Строки этой выписки, ждущие проверки, объясняют начальный остаток выписки № {other.id}. Сначала удалите её.')
        except HTTPException as exc:
            raise HTTPException(409,'Выписка не удалена: после отмены её операций нарушится остаток, резерв или связанная заявка. '+str(exc.detail))
        row=get_setting(s,'ledger_deletions')
        if row:row.value=json.dumps(registry,ensure_ascii=False)
        elif removed:s.add(Setting(key=setting_key(s,'ledger_deletions'),value=json.dumps(registry,ensure_ascii=False)))
        log(s,u,'Удалена банковская выписка','bank_statement',batch.id,json.dumps({'reason':data.reason.strip(),
            'removed_ledger_ids':removed,'preserved_linked':sum(1 for line in lines if line.ledger_id and line.ledger_id not in ledger)},ensure_ascii=False))
        return {'deleted':True,'removed_operations':len(removed)}

@app.get('/api/report')
def operational_report(request:Request,year:int=2026,currency:Literal['UZS','USD','EUR']='UZS',company_id:int|None=None,scenario:Literal['A','B','V']='A',as_of:date|None=None):
    if not 2000<=year<=2100:raise HTTPException(422,'Некорректный год.')
    if as_of and (as_of.year!=year or as_of>today()):raise HTTPException(422,'Дата отчёта должна быть в выбранном году и не позже сегодня.')
    with unit() as s:
        session_user(s,request,'view')
        company_id=company_id or s.info['company_id']
        get(s,Company,company_id)
        from .cash_report import report
        return report(s,year,currency,company_id,scenario,as_of)

@app.get('/api/group-report')
def group_report(request:Request,company_id:int,currency:Literal['UZS','USD','EUR']='UZS',scenario:Literal['A','B','V']='A',month:str=Query(pattern=r'^20\d{2}-(0[1-9]|1[0-2])$'),day:date|None=None):
    """Read-only Telegram-ready preview. Sending is deliberately outside the product."""
    with unit() as s:
        session_user(s,request,'view');company=get(s,Company,company_id)
        y,m=map(int,month.split('-'));start=date(y,m,1);end=date(y+1,1,1) if m==12 else date(y,m+1,1);day=day or today()
        if not start<=day<end or day>today():raise HTTPException(422,'День должен входить в выбранный месяц и быть не позже сегодня.')
        accounts=list(s.scalars(select(Account).where(Account.company_id==company_id,Account.currency==currency)))
        aids={a.id for a in accounts}
        entries=[t for t in s.scalars(effective_cashflows(s).where(Ledger.date>=start,Ledger.date<=day)) if t.account_id in aids and t.kind!='transfer']
        # Конвертация валют — обмен между своими счетами: не приход и не расход, но меняет остаток дня.
        conversion_ids=set(s.scalars(select(Category.id).where(Category.company_id==company_id,Category.activity=='conversion')))
        conversion_day=sum((t.amount if t.kind=='in' else -t.amount) for t in entries if t.category_id in conversion_ids and t.date==day)
        entries=[t for t in entries if t.category_id not in conversion_ids]
        from .cash_report import expense_plan_summary
        plan=expense_plan_summary(s,month,currency,company_id,scenario,day)
        bank_ids={a.id for a in accounts if a.kind=='bank'}
        income_mtd=sum(t.amount for t in entries if t.kind=='in' and t.account_id in bank_ids)
        last_income=max((t.date for t in entries if t.kind=='in' and t.account_id in bank_ids),default=None)
        expense_plan=plan['known'];remaining=None;coverage=None
        # Счёт, открытый позже дня отчёта, в этот день ещё не существует и даёт ноль, а не ошибку.
        opened=[a for a in accounts if a.opening_date<=day]
        opening=sum(day_start_balance(s,a,day) for a in opened)
        income_day=sum(t.amount for t in entries if t.kind=='in' and t.date==day)
        expense_day=sum(t.amount for t in entries if t.kind=='out' and t.date==day)
        closing=opening+income_day-expense_day+conversion_day
        states=[funds_state(s,a,day) for a in opened]
        reserved=sum(state['reserved'] for state in states)
        bank_hold=sum(state['bank_pending_debits'] for state in states)
        # Reserve only the additional fee: the net cash request is already in
        # `reserved`. Historical reports stop planning it on the withdrawal day,
        # when the posted fee has already reduced the asset balance.
        funding_fee_reserved=sum(s.scalars(select(CashFunding.fee_amount).join(
            PaymentRequest,CashFunding.request_id==PaymentRequest.id).where(
            CashFunding.company_id==company_id,
            CashFunding.bank_account_id.in_([a.id for a in opened if a.kind=='bank']),
            PaymentRequest.account_id.in_([a.id for a in opened]),
            PaymentRequest.status=='approved',PaymentRequest.due_date<=day,
            or_(CashFunding.withdraw_date.is_(None),CashFunding.withdraw_date>day))))
        # Money in transit remains part of the company's assets, but cannot
        # cover a cash issue before its physical receipt. Use this report's
        # historical cut-off, not today's balance, and never release funds
        # merely because a damaged technical account has a negative balance.
        in_transit=sum(max(state['actual'],0) for a,state in zip(opened,states) if a.kind=='transit')
        # Сумы на блочном счёте ждут конвертации или возврата: это не «деньги в пути» кассы.
        on_block=sum(max(state['actual'],0) for a,state in zip(opened,states) if a.kind=='block')
        available=closing-reserved-funding_fee_reserved-bank_hold-in_transit-on_block
        if not plan['complete']:
            if plan['defined_rows']:
                plan_line=(f'План расходов: частично задано {money(expense_plan)} {currency}; '
                           f'незаполненные расходные строки: {plan["missing_rows"]}. '
                           'Полный план и покрытие не определены.')
            else:plan_line=f'План расходов: данных нет; незаполненные расходные строки: {plan["missing_rows"]}.'
            plan_line+=f' Банковские поступления MTD: {money(income_mtd)} {currency}'
        elif expense_plan:
            remaining=max(0,expense_plan-income_mtd);coverage=income_mtd*100/expense_plan
            plan_line=f'План расходов: {money(expense_plan)} {currency}; банковские поступления MTD: {money(income_mtd)}; до покрытия плана: {money(remaining)}; покрытие {coverage:.1f}%'
        else:
            remaining=0
            plan_line=(f'План расходов: {money(0)} {currency}; банковские поступления MTD: {money(income_mtd)}; '
                       'покрытие не требуется: план выплат равен нулю.')
        last_line='нет' if last_income is None else last_income.strftime('%d.%m.%Y')
        day_label=day.strftime('%d.%m.%Y')
        transit_note=f'; деньги в пути {money(in_transit)} (недоступны к выдаче)' if in_transit else ''
        if on_block:transit_note+=f'; на блочном счёте под конвертацию {money(on_block)} (недоступно к оплате)'
        funding_fee_note=f'; резерв комиссии {money(funding_fee_reserved)}' if funding_fee_reserved else ''
        conversion_note=f'; конвертация {money(conversion_day)}' if conversion_day else ''
        text='\n'.join([f'{company.name} · {month} · сценарий {scenario}',plan_line,f'Последнее банковское поступление: {last_line}',
            f'{day_label}: начало дня {money(opening)}; приход {money(income_day)}; расход {money(expense_day)}{conversion_note}; конец дня {money(closing)}; резерв {money(reserved)}{funding_fee_note}{transit_note}; доступно {money(available)} {currency}'])
        return {'text':text,'company':company.name,'month':month,'day':str(day),'currency':currency,'scenario':scenario,
            'expense_plan':money(expense_plan),'bank_income_mtd':money(income_mtd),'last_bank_income':str(last_income) if last_income else None,
            'expense_plan_complete':plan['complete'],'expense_plan_defined_rows':plan['defined_rows'],'expense_plan_missing_rows':plan['missing_rows'],
            'expense_plan_total':money(plan['total']) if plan['total'] is not None else None,
            'expense_plan_remaining':money(remaining) if remaining is not None else None,'expense_plan_coverage_percent':coverage,
            'opening':money(opening),'income_day':money(income_day),'expense_day':money(expense_day),'conversion_day':money(conversion_day),'closing':money(closing),'reserved':money(reserved),
            'bank_pending_debits':money(bank_hold),'in_transit_balance':money(in_transit),'block_balance':money(on_block),
            'funding_fee_reserved':money(funding_fee_reserved),'available':money(available)}

@app.get('/api/export/ledger.csv')
def export_ledger(request:Request):
    with unit() as s:
        u,_=session_user(s,request,'export');require_permission(u,'download');out=io.StringIO();w=csv.writer(out,delimiter=';');w.writerow(['ID','Дата','Тип','Счёт','Валюта','Сумма','Контрагент','Документ','Комментарий'])
        def safe(x):
            v=str(x or '');return "'"+v if v[:1] in ('=','+','-','@','\t','\r') else v
        for t in s.scalars(select(Ledger).where(Ledger.id.not_in(deleted_ledger_ids(s))).order_by(Ledger.date,Ledger.id)):
            a=s.get(Account,t.account_id)
            w.writerow([t.id,t.date,t.kind,safe(a.name),a.currency,money(t.amount),safe(t.counterparty),safe(t.reference),safe(t.note)])
        return Response(content=('\ufeff'+out.getvalue()).encode('utf-8'),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="cashflow_ledger.csv"'})

@app.get('/api/model')
def model(request:Request,version:int=0):
    with unit() as s:
        session_user(s,request,'view')
        versions=list(s.scalars(select(ModelVersion).order_by(ModelVersion.id.desc())))
        rec=s.get(ModelVersion,version) if version else (versions[0] if versions else None)
        return {'versions':[{'id':r.id,'name':r.filename,'imported_at':str(r.imported_at),'source':r.source,'sha256':r.sha256} for r in versions],
                'selected':rec.id if rec else None,'snapshot':json.loads(rec.snapshot) if rec else None,
                'drive_configured':False,'can_import':False}
@app.post('/api/model/upload')
async def model_upload(request:Request):
    with unit() as s:session_user(s,request,'import')
    raise HTTPException(410,'Импорт финансовых моделей Excel отключён. Сохранённые отчёты доступны без пересчёта исходника.')
@app.post('/api/model/drive-sync')
def model_drive_sync(request:Request):
    with unit() as s:session_user(s,request,'import')
    raise HTTPException(410,'Импорт финансовых моделей Excel отключён. Сохранённые отчёты доступны без пересчёта исходника.')

@app.get('/api/users')
def users(request:Request):
    with unit() as s:
        session_user(s,request,'users')
        cid=s.info['company_id']
        members={m.user_id:m.role for m in s.scalars(select(CompanyUser).where(CompanyUser.company_id==cid))}
        rows=[]
        for u in s.scalars(select(User).where(User.active==True).order_by(User.id)):
            row=member_json(u,members.get(u.id))
            if u.id not in members and u.role not in HOLDING_ROLES:
                # В компании только по замещению: своей роли здесь нет.
                acting=[ROLES[d.role] for d in active_delegations(s,u.id,cid)]
                row.update(company_role=None,role_label='ВрИО · '+', '.join(acting) if acting else 'Без роли в компании',substitute=True)
            rows.append(row)
        return rows

class CompanyUserIn(Input):
    username:str=Field(min_length=3,max_length=80)
    # Роль в выбранной компании; для администратора холдинга это отдельное финансовое назначение.
    role:Optional[Literal['director','finance','accountant','employee','auditor','cashier','operator','investor','material_accountant','procurement','sales']]=None

@app.post('/api/company-users')
def grant_company_access(data:CompanyUserIn,request:Request):
    with unit(True) as s:
        admin,_=session_user(s,request,'users')
        u=s.scalar(select(User).where(User.username==data.username.strip().lower()).execution_options(company_unscoped=True))
        if not u:raise HTTPException(404,'Логин не найден. Создайте нового пользователя.')
        if u.role=='founder':raise HTTPException(409,'Учредитель видит все компании только для чтения; назначение не требуется.')
        if u.id==admin.id and data.role:raise HTTPException(409,'Роль в компании себе не назначают: её выдаёт другой администратор.')
        if u.role=='admin' and not data.role:raise HTTPException(422,'Администратору холдинга в компании назначается роль, например «Финансовый директор».')
        if not data.role:raise HTTPException(422,'Выберите роль сотрудника в этой компании.')
        # Сотрудник относится к одной компании: назначение переносит доступ и отзывает прежний.
        access.assign(s,admin,u,s.info['company_id'],data.role,'Назначение по логину в выбранной компании',request)
        return {'ok':True}

@app.delete('/api/company-users/{id}')
def revoke_company_access(id:int,request:Request):
    with unit(True) as s:
        admin,_=session_user(s,request,'users');u=access.unscoped_user(s,id)
        # Отзывать нечего, если назначения в выбранной компании нет: иначе сеансы сотрудника другой
        # компании обрывались бы, а журнал получал запись без изменения доступа.
        if not s.get(CompanyUser,(s.info['company_id'],u.id)):raise HTTPException(404,'У пользователя нет назначения в выбранной компании.')
        # Администратор холдинга видит компанию и без назначения: снимается только его финансовая роль.
        access.unassign(s,admin,u,s.info['company_id'],'Отзыв доступа в выбранной компании',request)
        return {'ok':True}

@app.post('/api/users')
def add_user(data:UserIn,request:Request):
    with unit(True) as s:
        admin,_=session_user(s,request,'users')
        try:pw=hash_password(data.password)
        except ValueError as e:raise HTTPException(422,str(e))
        if s.scalar(select(User.id).where(User.username==data.username.lower()).execution_options(company_unscoped=True)):raise HTTPException(409,'Такой логин уже занят.')
        # Пароль, заданный администратором, временный: при первом входе его нужно сменить.
        u=User(username=data.username.lower(),name=data.name,password_hash=pw,role=data.role,role_id=s.scalar(select(Role.id).where(Role.name==data.role)),must_change_password=True);s.add(u);s.flush()
        credential_vault.store(s,u,data.password,admin.id)
        # Пользователь холдинга видит компании по своей роли; сотруднику нужна роль в выбранной компании.
        if data.role not in HOLDING_ROLES:access.business_company(s,s.info['company_id']);s.add(CompanyUser(company_id=s.info['company_id'],user_id=u.id,role=data.role));s.flush()
        access.record(s,admin,'Создан пользователь',u,None,'Создание в выбранной компании',None,request)
        return member_json(u,None if data.role in HOLDING_ROLES else data.role)
@app.post('/api/users/{id}')
def edit_user(id:int,data:UserEdit,request:Request):
    with unit(True) as s:
        admin,_=session_user(s,request,'users');u=access.unscoped_user(s,id)
        if u.id==admin.id and (not data.active or data.role!='admin'):raise HTTPException(409,'Нельзя отключить себя или убрать собственные права администратора.')
        if u.id==admin.id and data.password:raise HTTPException(409,'Собственный пароль меняется в профиле, а не сбросом администратора.')
        cid=s.info['company_id']
        # Прежняя форма «Управлять» работает по тем же правилам, что и центр администрирования.
        if not u.active:raise HTTPException(409,'Учётная запись в архиве: восстановите её в центре администрирования с новым назначением.')
        if not data.active:
            access.archive(s,admin,u,'Отключение через форму «Управлять»',request)
            return member_json(u,None)
        if data.role!=u.role and (data.role in HOLDING_ROLES or u.role in HOLDING_ROLES):
            # Смена статуса холдинга начинается с чистого листа: прежние роли в компаниях снимаются.
            access.set_holding(s,admin,u,data.role if data.role in HOLDING_ROLES else None,'Смена статуса через форму «Управлять»',cid,data.role,request)
        elif data.role not in HOLDING_ROLES:
            current=[m for m in access.valid_assignments(s,u)]
            if not (len(current)==1 and current[0].company_id==cid and current[0].role==data.role):
                # Сотрудник работает в одной компании: новое назначение отзывает прежние.
                access.assign(s,admin,u,cid,data.role,'Назначение через форму «Управлять»',request)
        if data.password:
            try:u.password_hash=hash_password(data.password)
            except ValueError as e:raise HTTPException(422,str(e))
            credential_vault.store(s,u,data.password,admin.id)
            u.must_change_password=True
            access.revoke_links_and_sessions(s,u,admin)
            log(s,admin,'Сброшен пароль; сессии отозваны','user',id,'временный пароль задан администратором')
        m=s.get(CompanyUser,(cid,u.id))
        return member_json(u,m.role if m else None)

@app.post('/api/users/{id}/password')
def reset_user_password(id:int,data:ResetPasswordIn,request:Request):
    with unit(True) as s:
        admin,_=session_user(s,request,'users');u=access.unscoped_user(s,id)
        if u.id==admin.id:raise HTTPException(409,'Собственный пароль меняется в профиле, а не сбросом администратора.')
        if not u.active:raise HTTPException(409,'Учётная запись в архиве: восстановите её с новым назначением.')
        try:u.password_hash=hash_password(data.password)
        except ValueError as e:raise HTTPException(422,str(e))
        credential_vault.store(s,u,data.password,admin.id)
        u.must_change_password=True
        access.revoke_links_and_sessions(s,u,admin)
        log(s,admin,'Сброшен пароль; сессии отозваны','user',id)
        return {'ok':True}
@app.get('/api/audit')
def audit(request:Request):
    with unit() as s:
        u,_=session_user(s,request,'audit')
        # Имена всех сотрудников, включая архивных и переведённых в другую компанию.
        names={u.id:u.name for u in s.scalars(select(User).execution_options(company_unscoped=True))}
        return [{'id':a.id,'date':str(a.created_at)+' UTC','user':names.get(a.user_id,'Система'),'action':a.action,
                'entity':a.entity,'entity_id':a.entity_id,'detail':a.detail,'ip':a.ip,'forwarded_for':a.forwarded_for,
                'role':ROLES.get(a.role,a.role or ''),'acting_for':names.get(a.acting_for_id) if a.acting_for_id else None}
                for a in s.scalars(select(Audit).order_by(Audit.id.desc()).limit(200))]

from .erp import router as erp_router
app.include_router(erp_router)

from .review_api import router as review_router
app.include_router(review_router)

from .plan_import import router as plan_import_router
app.include_router(plan_import_router)
from .cashflow_osv import router as cashflow_osv_router
app.include_router(cashflow_osv_router)

from .admin_api import router as admin_router
app.include_router(admin_router)

from .bot_api import router as bot_router
app.include_router(bot_router)
from .bot_report_archives import router as bot_report_archives_router
app.include_router(bot_report_archives_router)

from .requests_api import router as requests_router
app.include_router(requests_router)
from .request_payment_account import router as request_payment_account_router
app.include_router(request_payment_account_router)
from .bank_account_move import router as bank_account_move_router
app.include_router(bank_account_move_router)
from .cash_funding import router as cash_funding_router
from .cash_funding_payments import router as cash_funding_payments_router
app.include_router(cash_funding_payments_router)
app.include_router(cash_funding_router)

from .counterparties_api import router as counterparties_router
app.include_router(counterparties_router)

from .counterparty_replace_api import router as counterparty_replace_router
app.include_router(counterparty_replace_router)

from .stock_api import router as stock_router
app.include_router(stock_router)
from .purchases_api import router as purchases_router
app.include_router(purchases_router)

from .bank_statement_category_rules import router as bank_statement_category_rules_router
app.include_router(bank_statement_category_rules_router)
from .bank_statement_api import router as bank_statement_router
from .bank_period_comparison import account_statement_balances, router as bank_period_router
from .bank_period_coverage import router as bank_period_coverage_router
from .daily_reconciliation import router as daily_reconciliation_router
app.include_router(daily_reconciliation_router)
app.include_router(bank_period_router)
app.include_router(bank_period_coverage_router)
app.include_router(bank_statement_router)
from .bank_statement_rule_allocation import router as bank_statement_rule_allocation_router
app.include_router(bank_statement_rule_allocation_router)
from .bank_statement_suspense import router as bank_statement_suspense_router
app.include_router(bank_statement_suspense_router)
from .bank_statement_extend import router as bank_statement_extend_router
app.include_router(bank_statement_extend_router)
from .bank_statement_request_links import router as bank_statement_request_links_router
app.include_router(bank_statement_request_links_router)
from .bank_statement_close_paid import router as bank_statement_close_paid_router
app.include_router(bank_statement_close_paid_router)
from .bank_statement_duplicates import router as bank_statement_duplicates_router
app.include_router(bank_statement_duplicates_router)
from .bank_statement_transfers import router as bank_statement_transfers_router
app.include_router(bank_statement_transfers_router)
from .bank_statement_historical_transfers import router as historical_bank_transfers_router
app.include_router(historical_bank_transfers_router)
from .bank_statement_historical_requests import router as historical_bank_requests_router
from .bank_payment_date import router as bank_payment_date_router
app.include_router(bank_payment_date_router)
app.include_router(historical_bank_requests_router)
from .bank_statement_distinct_income import router as distinct_bank_income_router
app.include_router(distinct_bank_income_router)
from .request_bank_matches import router as request_bank_matches_router
app.include_router(request_bank_matches_router)

from .department_catalog import router as department_router
app.include_router(department_router)

from .budget_import import router as budget_import_router, article_code, article_name
app.include_router(budget_import_router)

from .treasury import router as treasury_router
app.include_router(treasury_router)
from .treasury_legacy import router as treasury_legacy_router
app.include_router(treasury_legacy_router)
from .treasury_plan import router as treasury_plan_router
app.include_router(treasury_plan_router)
from .cash_funding_bank import router as cash_funding_bank_router
app.include_router(cash_funding_bank_router)
