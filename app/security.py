import hashlib, hmac, secrets, os, base64
import bcrypt, jwt
from datetime import datetime, timezone
from datetime import timedelta
from fastapi import HTTPException, Request
from sqlalchemy import select, delete
from .db import User, LoginSession, LoginAttempt, now, DATA

ROLES = {'admin':'Администратор холдинга', 'founder':'Учредитель', 'director':'Директор', 'finance':'Финансовый директор',
         'cashier':'Кассир', 'accountant':'Расчётный бухгалтер', 'employee':'Заявитель', 'auditor':'Аудитор',
         'operator':'Сотрудник / оператор', 'investor':'Инвестор / управленец',
         'material_accountant':'Материальный бухгалтер', 'procurement':'Отдел закупок', 'sales':'Отдел продаж'}
# Роли холдинга действуют во всех компаниях; остальные роли назначаются на пару
# «пользователь × компания» (company_users.role).
HOLDING_ROLES = ('admin', 'founder')
COMPANY_ROLES = tuple(r for r in ROLES if r not in HOLDING_ROLES)
PERMS = {
 # Администратор холдинга: компании, пользователи, назначения, справочники, аудит.
 # Полный рабочий доступ во всех компаниях. Самосогласование остаётся запрещено.
 'admin': {'view','ledger','export','download','users','catalog','audit','approval_policy','counterparties','receipt_edit','receipt_delete','request_edit','request_delete'},
 # Учредитель: все компании только для чтения.
 'founder': {'view','ledger','export','download','audit'},
 'director': {'view','ledger','export','download','request','write','approve','budget','plan','import','schedule','catalog','audit','approval_policy','request_edit','request_delete','counterparties','receipt_edit','receipt_delete'},
 'cashier': {'request','ledger','pay_cash'},
 'finance': {'view','ledger','export','request','write','approve','budget','plan','import','schedule','request_edit','request_delete'},
 # Расчётный бухгалтер создаёт и проверяет заявки, оплачивает банк и кассу.
 'accountant': {'ledger','pay_bank','pay_cash','request_check','request'},
 'employee': {'request'},
 'auditor': {'view','ledger','export','audit'},
 'operator': {'view','ledger','export','download','request','write','plan','import','schedule'},
 'investor': {'view','ledger','export','download'},
 # Материальный бухгалтер: только чтение журнала операций и документов к ним. Отдельного
 # материального (складского) учёта в продукте нет; остальные разделы — после согласования.
 'material_accountant': {'ledger'},
 # Закупки: свои заявки, календарь, правка плановых поступлений и контрагентов;
 # фактические операции, финансовые отчёты и файлы им недоступны.
 'procurement': {'request','calendar','counterparties','receipt_edit'},
 # Продажи видят обзор/календарь и вводят только ожидаемые поступления.
 # Это не общий просмотр финансовых разделов и не право проводить операции.
 'sales': {'overview','receipts','receipt_edit','receipt_delete'},
}

# Viewing the compact home page does not grant financial or calendar access.
# Company scoping still gives employees rights only after an explicit assignment.
for rights in PERMS.values():
    rights.add('home_view')

# Holding admin operates across all companies without separate financial assignments.
PERMS['admin'] |= set().union(*(rights for role,rights in PERMS.items() if role != 'founder'))
# Holding administrators manage and audit; company staff execute the workflow.
ADMIN_WORKFLOW_RIGHTS=frozenset({'approve','request_check','pay_bank','pay_cash'})
PERMS['admin']-=ADMIN_WORKFLOW_RIGHTS

# Просмотр отчётов (export) и выдача файлов (download) проверяются отдельно.
# Замещение не отменяет запрет скачивания для собственной роли сотрудника.
NO_DOWNLOAD_ROLES = frozenset({'finance', 'accountant', 'cashier', 'auditor',
                              'material_accountant', 'procurement', 'employee', 'sales'})

# Paying an approved request is a separate right per channel: the bank account
# is paid by the settlement accountant, the cash desk by the accountant or cashier. The
# general right to write never pays a request.
# A corporate card is paid and controlled by the settlement accountant; the
# conversion block account is visible to the same bank payer.
PAY_RIGHTS = {'bank': 'pay_bank', 'cash': 'pay_cash', 'card': 'pay_bank', 'block': 'pay_bank'}


def pay_right(account):
    return PAY_RIGHTS['cash' if account.kind == 'cash' else 'bank']


def payment_channels(permissions):
    """Account kinds the permissions can pay."""
    return {kind for kind, right in PAY_RIGHTS.items() if right in permissions}


def scope_user(user, assigned, acting=(), member=True):
    """Роль и права пользователя в выбранной компании.

    Учредитель всегда только читает. Администратор управляет и наблюдает во всех
    компаниях, но назначение и ВрИО не дают ему проверку, согласование или оплату. Сотрудник работает только
    по явной роли назначения; без неё прав в компании нет.
    ``acting`` — действующие замещения (ВрИО) в этой компании: их роли добавляют права,
    а собственная роль пользователя не меняется. ``member`` оставлен для совместимости вызовов."""
    if user.role == 'founder':
        role = None
        acting = ()
    elif user.role == 'admin':
        role = assigned if assigned in COMPANY_ROLES else None
    else:
        # Для сотрудника действует только явное назначение в выбранной компании.
        # Поле users.role хранится для совместимости и не расширяет область доступа.
        role = assigned if assigned in COMPANY_ROLES else None
    if user.role not in HOLDING_ROLES and role == 'sales':
        acting = ()
    permissions = set(PERMS.get(user.role, set())) if user.role in HOLDING_ROLES else set()
    if role:
        permissions |= PERMS[role]
    delegated = {}
    for d in acting:
        if d['role'] in COMPANY_ROLES and d['role'] != role and d['role'] not in delegated:
            delegated[d['role']] = d
            permissions |= PERMS[d['role']]
    if user.role not in HOLDING_ROLES and (role or user.role) in NO_DOWNLOAD_ROLES:
        permissions.discard('download')
    if user.role=='admin':permissions-=ADMIN_WORKFLOW_RIGHTS
    user._company_role = role
    user._acting = delegated
    user._acted = None
    user._permissions = frozenset(permissions)
    # Права роли и замещения до разовых разрешений разделов (section_access): по ним видны остатки казначейства.
    user._role_permissions = frozenset(permissions)


def has_role(user, role):
    """Собственная роль в компании или действующее замещение этой роли."""
    return user.role == 'admin' or company_role(user) == role or role in getattr(user, '_acting', {})


def act_as(user, role):
    """Отмечает роль, в которой выполняется действие: для аудита ВрИО хранит заменяемого."""
    if user.role == 'admin':
        user._acted = ('admin', None)
    elif company_role(user) == role:
        user._acted = (role, None)
    elif role in getattr(user, '_acting', {}):
        user._acted = (role, user._acting[role]['replaced_user_id'])
    return has_role(user, role)


def act_with_right(user, right):
    """Отмечает роль, которая дала право: собственная роль в компании, замещение (ВрИО)
    или роль холдинга. Журнал записывает именно её и заменяемого сотрудника."""
    if user.role=='admin' and right in ADMIN_WORKFLOW_RIGHTS:return False
    own = company_role(user)
    if own and right in PERMS[own]:
        return act_as(user, own)
    for role in getattr(user, '_acting', {}):
        if right in PERMS[role]:
            return act_as(user, role)
    if user.role in HOLDING_ROLES and right in PERMS.get(user.role, set()):
        user._acted = (user.role, None)
        return True
    return right in perms_of(user)


def perms_of(user):
    """Права в выбранной компании; до выбора компании — права собственной роли."""
    permissions=getattr(user,'_permissions',PERMS.get(user.role,set()))
    return frozenset(permissions)-ADMIN_WORKFLOW_RIGHTS if user.role=='admin' else frozenset(permissions)


def role_perms(user):
    """Права роли и замещения в компании без разрешений, которые добавляет настройка разделов."""
    value = getattr(user, '_role_permissions', None)
    return perms_of(user) if value is None else value


def require_permission(user, permission):
    """Require one right, or one of the explicitly listed equivalent rights."""
    rights = (permission,) if isinstance(permission, str) else permission
    right = next((r for r in rights if r in perms_of(user)), None)
    if right is None:
        raise HTTPException(403, 'У вашей роли нет прав на это действие.')
    act_with_right(user, right)
    return right


def company_role(user):
    """Роль в выбранной компании, по которой работают этапы согласования и оплаты."""
    if hasattr(user, '_company_role'):
        return user._company_role
    return None if user.role in HOLDING_ROLES else user.role


def can_attach_document(user, entry):
    """Call only after the entry has been restricted to the selected company."""
    permissions = perms_of(user)
    return 'write' in permissions or (
        bool(payment_channels(permissions)) and entry.creator_id == user.id and entry.request_id is not None
    )

_file_keys={}

def jwt_key():
    configured=os.getenv('JWT_SECRET','')
    if configured:
        if len(configured)<32:raise RuntimeError('JWT_SECRET must be at least 32 characters')
        return configured
    # Файл читается один раз за процесс: ключ подписи вызывается на каждый запрос.
    path=DATA/'jwt.secret'
    if path not in _file_keys:
        if not path.exists():
            try:
                # Ключ подписи сессий читает только владелец процесса: другие пользователи компьютера его не видят.
                fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                with os.fdopen(fd,'w',encoding='ascii') as f:f.write(secrets.token_urlsafe(48))
            except FileExistsError:pass
        _file_keys[path]=path.read_text(encoding='ascii').strip()
    return _file_keys[path]

def issue_token(user_id):
    stamp=datetime.now(timezone.utc)
    return jwt.encode({'sub':str(user_id),'jti':secrets.token_urlsafe(24),'iat':stamp,'exp':stamp+timedelta(minutes=60),'iss':'zuma-treasury','aud':'zuma-api'},jwt_key(),algorithm='HS256')
def digest(s): return hashlib.sha256(s.encode()).hexdigest()
def hash_password(password):
    if not 12 <= len(password) <= 128:
        raise ValueError('Пароль должен содержать от 12 до 128 символов.')
    if password.lower() in {'password1234','123456789012','qwerty1234567'} or len(set(password))<6:
        raise ValueError('Выберите более сложный пароль.')
    if password.isdigit() or password.isalpha():
        raise ValueError('Пароль должен содержать буквы и цифры или другие символы.')
    # SHA-256 prehash avoids bcrypt's 72-byte truncation for long/Unicode passwords.
    value=base64.b64encode(hashlib.sha256(password.encode()).digest())
    return 'bcrypt_sha256$'+bcrypt.hashpw(value,bcrypt.gensalt(rounds=12)).decode()
# Проверка для отсутствующего пользователя занимает столько же времени, сколько для существующего.
DUMMY_HASH=hash_password('Dummy-'+secrets.token_urlsafe(24))

def verify_password(password, encoded):
    try:
        if encoded.startswith('bcrypt_sha256$'):
            value=base64.b64encode(hashlib.sha256(password.encode()).digest())
            return bcrypt.checkpw(value,encoded.split('$',1)[1].encode())
        method, n, salt, expected=encoded.split('$')
        actual=hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), int(n)).hex()
        return method=='pbkdf2_sha256' and hmac.compare_digest(actual,expected)
    except (ValueError, TypeError): return False


def temporary_hash(password):
    """Only a one-way hash and its UTC login deadline are persisted."""
    deadline = (now() + timedelta(hours=24)).strftime('%Y%m%d%H%M%S')
    return f'issued${deadline}${hash_password(password)}'


def verify_login_password(password, user):
    encoded = user.password_hash
    if encoded.startswith('issued$'):
        _, _, value = encoded.partition('$')
        deadline, _, encoded = value.partition('$')
        if (not user.must_change_password or len(deadline) != 14 or not deadline.isdigit()
                or deadline <= now().strftime('%Y%m%d%H%M%S') or not encoded.startswith('bcrypt_sha256$')):
            encoded = None
    elif encoded.startswith('spent$'):
        encoded = None
    if not encoded:
        verify_password(password, DUMMY_HASH)
        return False
    return verify_password(password, encoded)


def consume_temporary_password(user):
    """Called under the login write lock, in the transaction creating the restricted session."""
    if user.password_hash.startswith('issued$'):
        user.password_hash = 'spent$' + user.password_hash.split('$', 2)[2]


def current_password_matches(password, user):
    """A consumed credential may only confirm a change within the restricted session."""
    encoded = user.password_hash
    if user.must_change_password and encoded.startswith('spent$'):
        encoded = encoded.removeprefix('spent$')
    return verify_password(password, encoded)


def session_user(s, request: Request, permission=None):
    bearer=request.headers.get('Authorization','')
    token=bearer[7:] if bearer.startswith('Bearer ') else request.cookies.get('zuma_session','')
    try:
        claims=jwt.decode(token,jwt_key(),algorithms=['HS256'],issuer='zuma-treasury',audience='zuma-api',options={'require':['sub','exp','iat','jti']})
    except jwt.PyJWTError:raise HTTPException(401,'Сессия завершена. Войдите снова.')
    pair=s.execute(select(LoginSession,User).outerjoin(User,User.id==LoginSession.user_id)
                   .where(LoginSession.token_hash==digest(token))).first() if token else None
    session,user=pair if pair else (None,None)
    if not session or session.expires_at <= now():
        raise HTTPException(401, 'Сессия завершена. Войдите снова.')
    if not user or not user.active: raise HTTPException(401,'Учётная запись отключена.')
    if claims['sub']!=str(user.id):raise HTTPException(401,'Неверный токен.')
    request.state.user_id=user.id
    # Адрес клиента для журнала: на Render — последнее значение X-Forwarded-For (client_ip);
    # исходный заголовок прокси хранится отдельно и не проверяется.
    user._ip=client_ip(request)
    user._forwarded=(request.headers.get('X-Forwarded-For') or '')[:200] or None
    # Временный пароль открывает только смену пароля, выход и сведения о себе.
    if user.must_change_password and request.url.path not in ('/api/me','/api/logout','/api/password'):
        raise HTTPException(403,'Смените временный пароль: до этого остальные разделы недоступны.')
    if not bearer.startswith('Bearer ') and request.method not in ('GET','HEAD'):
        if not hmac.compare_digest(request.headers.get('X-CSRF-Token','').encode('utf-8','surrogateescape'), session.csrf.encode()):
            raise HTTPException(403, 'Защитный токен не совпадает. Обновите страницу.')
    from .company_scope import activate
    section_policy=activate(s, request, user)
    from .section_access import apply
    apply(s,user,request,policy=section_policy)
    # Права проверяются после выбора компании: роль назначается отдельно в каждой.
    if permission:require_permission(user,permission)
    return user,session

def client_ip(request):
    """Адрес клиента. На Render все запросы приходят от его прокси, а настоящий адрес
    прокси дописывает последним в X-Forwarded-For; значения левее мог подставить клиент."""
    peer=request.client.host if request.client else 'local'
    if os.getenv('UZGERMED_HOSTING')=='render':
        forwarded=[x.strip() for x in request.headers.get('X-Forwarded-For','').split(',') if x.strip()]
        if forwarded:return forwarded[-1][:64]
    return peer

# Пороги за 10 минут: один адрес и логин — 8 ошибок; один адрес по разным логинам — 30;
# один логин с разных адресов — 50 (высокий порог, чтобы чужие ошибки не блокировали сотрудника).
LOGIN_LIMITS=(8,30,50)

def login_keys(request, username):
    ip=client_ip(request);name=username.lower()
    return [digest('login-user-ip:'+name+'|'+ip),digest('login-ip:'+ip),digest('login-user:'+name)]
def login_limited(s,keys):
    return any((a:=s.get(LoginAttempt,k)) and a.count>=limit and a.since>now()-timedelta(minutes=10) for k,limit in zip(keys,LOGIN_LIMITS))
def record_failure(s,keys):
    for k in keys:
        a=s.get(LoginAttempt,k)
        if not a:
            s.add(LoginAttempt(key=k,count=1,since=now()))
        elif a.since<now()-timedelta(minutes=10):a.count=1;a.since=now()
        else:a.count+=1

def role_label(holding, role):
    if holding and role:return f'{ROLES[holding]} · {ROLES[role]}'
    return ROLES.get(holding or role,'Без роли в компании')


def user_json(user):
    """Текущий пользователь: роль и права в выбранной компании, включая замещения (ВрИО)."""
    holding = user.role if user.role in HOLDING_ROLES else None
    role = company_role(user)
    acting = [{'role':r,'role_label':ROLES[r],'replaced_user_id':d['replaced_user_id'],'replaced_name':d.get('replaced_name',''),
               'ends_on':d.get('ends_on')} for r,d in getattr(user,'_acting',{}).items()]
    label = role_label(holding,role) if (holding or role) else 'Без роли в компании'
    if acting:label += ''.join(' · ВрИО '+a['role_label'] for a in acting)
    return {'id':user.id,'username':user.username,'name':user.name,'role':role or user.role,
            'holding_role':holding,'company_role':role,'role_label':label,'acting':acting,
            'roles':sorted({x for x in [role,*[a['role'] for a in acting]] if x}),
            'permissions':sorted(perms_of(user)),'sections':getattr(user,'_sections',None),
            'active':user.active,'must_change_password':bool(user.must_change_password)}


def member_json(user, assigned):
    """Сотрудник в списке выбранной компании с его ролью именно в этой компании."""
    holding = user.role if user.role in HOLDING_ROLES else None
    if user.role == 'founder':role = None
    elif holding:role = assigned if assigned in COMPANY_ROLES else None
    else:role = assigned if assigned in COMPANY_ROLES else None
    return {'id':user.id,'username':user.username,'name':user.name,'role':role or user.role,
            'holding_role':holding,'company_role':role,'role_label':role_label(holding,role),'active':user.active}
