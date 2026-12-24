from __future__ import annotations
import logging as _logging
import os
import re as _re
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from sqlalchemy import (create_engine, event, Column, Integer, BigInteger, String,
                        Text, Boolean, ForeignKey, Date, DateTime, UniqueConstraint, select, LargeBinary)
from sqlalchemy.orm import declarative_base, Session, deferred

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.getenv('DATA_DIR', str(ROOT / 'data'))).resolve()
DATA.mkdir(parents=True, exist_ok=True)
DB_URL = os.getenv('DATABASE_URL', 'sqlite:///' + str(DATA / 'cashflow.sqlite3'))
SQLITE = DB_URL.startswith('sqlite:')
engine = create_engine(
    DB_URL,
    connect_args={'check_same_thread': False, 'timeout': 30} if SQLITE else {'connect_timeout': 5},
    pool_pre_ping=True,
)
if SQLITE:
    @event.listens_for(engine, 'connect')
    def configure_sqlite(connection, _):
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute('PRAGMA busy_timeout=30000')
Base = declarative_base()
def now():
    from .clock import utcnow
    return utcnow()

class Guard(Base):
    __tablename__ = 'write_guard'
    id = Column(Integer, primary_key=True)
    value = Column(Integer, nullable=False, default=0)

class Role(Base):
    __tablename__ = 'roles'
    id = Column(Integer, primary_key=True)
    name = Column(String(20), unique=True, nullable=False)

class User(Base):
    __tablename__ = 'users'
    id = Column(Integer, primary_key=True)
    username = Column(String(80), unique=True, nullable=False)
    name = Column(String(160), nullable=False)
    password_hash = Column(Text, nullable=False)
    role = Column(String(20), nullable=False)
    role_id = Column(Integer, ForeignKey('roles.id'), nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=now, nullable=False)
    # Временный пароль (создание, сброс, восстановление): до смены работает только смена пароля.
    must_change_password = Column(Boolean, nullable=False, default=False)

class UserCredential(Base):
    """Recoverable credentials are encrypted separately from login hashes.

    Ciphertext is never read by the ordinary user registry. The encryption key
    belongs to the deployment environment, not to this database.
    """
    __tablename__ = 'user_credentials'
    user_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    ciphertext = deferred(Column(LargeBinary, nullable=False))
    hash_fingerprint = Column(String(64), nullable=False)
    key_id = Column(String(16), nullable=False)
    updated_by = Column(Integer, ForeignKey('users.id'), nullable=True)
    updated_at = Column(DateTime, default=now, nullable=False)

class CompanyUser(Base):
    __tablename__ = 'company_users'
    company_id = Column(Integer, ForeignKey('companies.id'), primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'), primary_key=True)
    # Роль пользователя в этой компании; пусто — действует его прежняя роль.
    role = Column(String(20), nullable=True)

class LoginSession(Base):
    __tablename__ = 'sessions'
    token_hash = Column(String(64), primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    csrf = Column(String(100), nullable=False)
    expires_at = Column(DateTime, nullable=False)

class LoginAttempt(Base):
    __tablename__ = 'login_attempts'
    key = Column(String(64), primary_key=True)
    count = Column(Integer, nullable=False, default=0)
    since = Column(DateTime, nullable=False, default=now)

class Category(Base):
    __tablename__ = 'categories'
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=True)
    id = Column(Integer, primary_key=True)
    name = Column(String(160), nullable=False)
    code = Column(String(40), nullable=True)
    __table_args__ = (UniqueConstraint('company_id','name'),)
    activity = Column(String(20), nullable=False, default='operating')
    type = Column(String(12), nullable=False, default='outcome')
    cost_group = Column(String(12), nullable=False, default='other')
    # Участие директора в заявках статьи: always / threshold / skip. Пусто — always.
    director_policy = Column(String(10), nullable=True)
    # Валютное переопределение; NULL наследует прежнюю общую политику.
    director_policy_uzs = Column(String(10), nullable=True)
    director_policy_usd = Column(String(10), nullable=True)
    director_policy_eur = Column(String(10), nullable=True)
    # Пороги в сотых долях валюты; пусто для валюты — директор утверждает любую сумму.
    director_threshold_uzs = Column(BigInteger, nullable=True)
    director_threshold_usd = Column(BigInteger, nullable=True)
    director_threshold_eur = Column(BigInteger, nullable=True)
    # Верхняя сумма окончательного согласования; NULL — без лимита, 0 — запрет.
    director_limit_uzs = Column(BigInteger, nullable=True)
    director_limit_usd = Column(BigInteger, nullable=True)
    director_limit_eur = Column(BigInteger, nullable=True)
    director_limit_changed_at = Column(DateTime, nullable=True)
    director_limit_changed_by = Column(Integer, ForeignKey('users.id'), nullable=True)
    director_policy_changed_at = Column(DateTime, nullable=True)
    director_policy_changed_by = Column(Integer, ForeignKey('users.id'), nullable=True)
    # Утверждённый перечень регулярных статей, для которых разрешён skip.
    skip_allowed = Column(Boolean, nullable=False, default=False)

class Company(Base):
    __tablename__ = 'companies'
    id = Column(Integer, primary_key=True)
    code = Column(String(40), unique=True, nullable=False)
    name = Column(String(160), unique=True, nullable=False)
    active = Column(Boolean, nullable=False, default=True)

class CashPlan(Base):
    __tablename__ = 'cash_plans'
    id = Column(Integer, primary_key=True)
    month = Column(String(7), nullable=False)
    currency = Column(String(3), nullable=False)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    scenario = Column(String(1), nullable=False, default='A')
    opening = Column(BigInteger, nullable=True)
    payload = Column(Text, nullable=False, default='{}')
    version = Column(Integer, nullable=False, default=1)
    __table_args__ = (UniqueConstraint('company_id','month','currency','scenario'),)

class PlanNote(Base):
    __tablename__ = 'plan_notes'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    month = Column(String(7), nullable=False)
    currency = Column(String(3), nullable=False)
    scenario = Column(String(1), nullable=False)
    indicator = Column(String(80), nullable=False)
    note = Column(Text, nullable=False, default='')
    updated_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    updated_at = Column(DateTime, nullable=False, default=now)
    __table_args__ = (UniqueConstraint('company_id','month','currency','scenario','indicator'),)

class Counterparty(Base):
    __tablename__ = 'counterparties'
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=True)
    id = Column(Integer, primary_key=True)
    name = Column(String(160), nullable=False)
    inn = Column(String(20), nullable=False, default='')
    note = Column(String(240), nullable=False, default='')

class Account(Base):
    __tablename__ = 'accounts'
    id = Column(Integer, primary_key=True)
    name = Column(String(160), nullable=False)
    __table_args__ = (UniqueConstraint('company_id','name'),)
    kind = Column(String(12), nullable=False) # bank / cash
    currency = Column(String(3), nullable=False)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    opening = Column(BigInteger, nullable=False) # сотые доли валюты; не float
    opening_date = Column(Date, nullable=False) # начало дня
    allow_overdraft = Column(Boolean, nullable=False, default=False)
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)

    archived = Column(Boolean, nullable=False, default=False)

@event.listens_for(Account,'before_insert')
def default_account_company(mapper,connection,target):
    # Compatibility for internal jobs; API always sends an explicit company.
    if target.company_id is None:
        target.company_id=connection.scalar(select(Company.id).where(Company.code=='UZGERMED'))

class Budget(Base):
    __tablename__ = 'budgets'
    id = Column(Integer, primary_key=True)
    category_id = Column(Integer, ForeignKey('categories.id'), nullable=False)
    month = Column(String(7), nullable=False)
    currency = Column(String(3), nullable=False)
    amount = Column(BigInteger, nullable=False)
    mode = Column(String(4), nullable=False, default='soft')
    source = Column(String(240), nullable=False, default='Введён вручную')
    __table_args__ = (UniqueConstraint('category_id','month','currency'),)

class PaymentRequest(Base):
    __tablename__ = 'payment_requests'
    id = Column(Integer, primary_key=True)
    creator_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    category_id = Column(Integer, ForeignKey('categories.id'), nullable=False)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    counterparty = Column(String(160), nullable=False)
    counterparty_inn = Column(String(20), nullable=False, default='')
    purpose = Column(Text, nullable=False)
    project = Column(String(120), nullable=False, default='')
    department = Column(String(30), nullable=False, default='')
    amount = Column(BigInteger, nullable=False)
    due_date = Column(Date, nullable=False)
    status = Column(String(20), nullable=False, default='pending')
    decision_note = Column(Text, nullable=False, default='')
    approved_by = Column(Integer, ForeignKey('users.id'), nullable=True)
    finance_approved_by = Column(Integer, ForeignKey('users.id'), nullable=True)
    version = Column(Integer, nullable=False, default=1)
    last_editor_id = Column(Integer, ForeignKey('users.id'), nullable=True)
    priority = Column(String(12), nullable=False, default='normal')
    created_at = Column(DateTime, nullable=False, default=now)
    # Final approval: its time bounds the payment date, and the soft-budget
    # overrun the approvers accepted (minor units) is all a payer may pay into.
    approved_at = Column(DateTime, nullable=True)
    approved_overrun = Column(BigInteger, nullable=True)
    # Проверка реквизитов и комплектности расчётным бухгалтером.
    checked_by = Column(Integer, ForeignKey('users.id'), nullable=True)
    checked_at = Column(DateTime, nullable=True)
    # Снимок политики статьи на момент отправки: маршрут не меняется от поздних правок справочника.
    route_policy = Column(String(10), nullable=True)
    route_threshold = Column(BigInteger, nullable=True)
    route_at = Column(DateTime, nullable=True)
    # None marks old rows awaiting a safe, one-time author-role snapshot.
    finance_author = Column(Boolean, nullable=True, default=None)
    # 2.43.0: дата оплаты, которую назначил согласующий (финансовый директор или директор) при утверждении или
    # переносе без нового согласования. До неё ручной «Факт оплаты» закрыт; None — без ограничения, как раньше.
    pay_from = Column(Date, nullable=True)
    __mapper_args__ = {'version_id_col': version}

class Receipt(Base):
    __tablename__ = 'expected_receipts'
    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    category_id = Column(Integer, ForeignKey('categories.id'), nullable=False)
    counterparty = Column(String(160), nullable=False)
    inn = Column(String(20), nullable=False, default='')
    version = Column(Integer, nullable=False, default=1)
    amount = Column(BigInteger, nullable=False)
    due_date = Column(Date, nullable=False)
    note = Column(Text, nullable=False, default='')
    creator_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    status = Column(String(20), nullable=False, default='expected')
    __mapper_args__ = {'version_id_col': version}

class CashFunding(Base):
    """One immutable funding plan and its completed bank/cash facts per request.

    Only the eventual cash issue carries Ledger.request_id. Funding transfers
    and the fee have independent IDs, so they never close or duplicate a request.
    All monetary values use minor currency units, like the ordinary Ledger.
    """
    __tablename__ = 'request_cash_fundings'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    request_id = Column(Integer, ForeignKey('payment_requests.id'), nullable=False, unique=True)
    mode = Column(String(12), nullable=False, default='single', server_default='single')
    source = Column(String(16), nullable=False, default='bank', server_default='bank')
    intermediary_name = Column(String(160), nullable=False, default='', server_default='')
    intermediary_inn = Column(String(20), nullable=False, default='', server_default='')
    bank_account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    cash_account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    transit_account_id = Column(Integer, ForeignKey('accounts.id'), nullable=True)
    gross_amount = Column(BigInteger, nullable=False)
    fee_percent = Column(String(20), nullable=False)
    fee_amount = Column(BigInteger, nullable=False)
    net_amount = Column(BigInteger, nullable=False)
    fee_category_id = Column(Integer, ForeignKey('categories.id'), nullable=False)
    approved_fee_overrun = Column(BigInteger, nullable=True)
    approved_fee_month = Column(String(7), nullable=True)
    state = Column(String(20), nullable=False, default='unfunded')
    version = Column(Integer, nullable=False, default=1)
    withdraw_date = Column(Date, nullable=True)
    receive_date = Column(Date, nullable=True)
    withdraw_reference = Column(String(120), nullable=False, default='')
    receive_reference = Column(String(120), nullable=False, default='')
    transfer_ledger_id = Column(Integer, ForeignKey('ledger.id'), nullable=True, unique=True)
    fee_ledger_id = Column(Integer, ForeignKey('ledger.id'), nullable=True, unique=True)
    receipt_ledger_id = Column(Integer, ForeignKey('ledger.id'), nullable=True, unique=True)
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime, nullable=False, default=now)
    __mapper_args__ = {'version_id_col': version}

class CashFundingPaymentGroup(Base):
    """Immutable receipt of one atomic cash issue; never another net expense."""
    __tablename__ = 'cash_funding_payment_groups'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    funding_id = Column(Integer, ForeignKey('request_cash_fundings.id'), nullable=False)
    key = Column(String(80), nullable=False)
    payload_hash = Column(String(64), nullable=False)
    total_amount = Column(BigInteger, nullable=False)
    remaining_amount = Column(BigInteger, nullable=False)
    cash_balance = Column(BigInteger, nullable=False)
    funding_version = Column(Integer, nullable=False)
    request_version = Column(Integer, nullable=False)
    date = Column(Date, nullable=False)
    reference = Column(String(120), nullable=False)
    note = Column(Text, nullable=False, default='')
    creator_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime, nullable=False, default=now)
    __table_args__ = (UniqueConstraint('company_id','key'),)

class CashFundingPaymentItem(Base):
    __tablename__ = 'cash_funding_payment_items'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    group_id = Column(Integer, ForeignKey('cash_funding_payment_groups.id'), nullable=False)
    request_id = Column(Integer, ForeignKey('payment_requests.id'), nullable=False, unique=True)
    ledger_id = Column(Integer, ForeignKey('ledger.id'), nullable=False, unique=True)
    amount = Column(BigInteger, nullable=False)

class Ledger(Base):
    __tablename__ = 'ledger'
    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey('accounts.id'), nullable=False)
    to_account_id = Column(Integer, ForeignKey('accounts.id'), nullable=True)
    category_id = Column(Integer, ForeignKey('categories.id'), nullable=True)
    kind = Column(String(12), nullable=False) # in / out / transfer
    amount = Column(BigInteger, nullable=False)
    date = Column(Date, nullable=False)
    counterparty = Column(String(160), nullable=False, default='')
    reference = Column(String(160), nullable=False)
    note = Column(Text, nullable=False, default='')
    request_id = Column(Integer, ForeignKey('payment_requests.id'), nullable=True, unique=True)
    receipt_id = Column(Integer, ForeignKey('expected_receipts.id'), nullable=True, unique=True)
    reversal_of = Column(Integer, ForeignKey('ledger.id'), nullable=True, unique=True)
    creator_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime, nullable=False, default=now)
    __table_args__ = (UniqueConstraint('account_id','reference'),)

class ModelVersion(Base):
    __tablename__ = 'model_versions'
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=True)
    id = Column(Integer, primary_key=True)
    sha256 = Column(String(64), nullable=False, unique=True)
    filename = Column(String(220), nullable=False)
    imported_at = Column(DateTime, nullable=False, default=now)
    source = Column(String(240), nullable=False)
    snapshot = Column(Text, nullable=False)

class IfrsRatingSource(Base):
    """Private Drive rating snapshot, independent of PNL/balance source selection."""
    __tablename__ = 'ifrs_rating_sources'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    filename = Column(String(220), nullable=False)
    sha256 = Column(String(64), nullable=False)
    size = Column(BigInteger, nullable=False)
    created_at = Column(DateTime, default=now, nullable=False)
    content = deferred(Column(LargeBinary, nullable=False))
    __table_args__ = (UniqueConstraint('company_id', 'sha256'),)


class FinancialStatementSource(Base):
    """Immutable private workbook and review snapshot; never posted accounting data."""
    __tablename__ = 'financial_statement_sources'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    filename = Column(String(220), nullable=False)
    sha256 = Column(String(64), nullable=False)
    size = Column(BigInteger, nullable=False)
    created_at = Column(DateTime, default=now, nullable=False)
    snapshot = Column(Text, nullable=False)
    content = deferred(Column(LargeBinary, nullable=False))
    __table_args__ = (UniqueConstraint('company_id', 'sha256'),)

class ReportArchive(Base):
    """Private immutable pair of prepared PDF/XLSX reports; never a financial ledger."""
    __tablename__ = 'report_archives'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    title = Column(String(160), nullable=False)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    request_key = Column(String(36), nullable=False)
    version = Column(Integer, nullable=False)
    status = Column(String(10), nullable=False, default='draft')
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    uploaded_at = Column(DateTime, nullable=False, default=now)
    __table_args__ = (UniqueConstraint('company_id', 'request_key'),
                      UniqueConstraint('company_id', 'version'))

class ReportArchiveFile(Base):
    """Bytes survive ephemeral hosting restarts and are only served after authorization."""
    __tablename__ = 'report_archive_files'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    archive_id = Column(Integer, ForeignKey('report_archives.id'), nullable=False)
    format = Column(String(4), nullable=False)
    filename = Column(String(220), nullable=False)
    mime = Column(String(100), nullable=False)
    sha256 = Column(String(64), nullable=False)
    size = Column(Integer, nullable=False)
    content = deferred(Column(LargeBinary, nullable=False))
    created_at = Column(DateTime, nullable=False, default=now)
    __table_args__ = (UniqueConstraint('archive_id', 'format'),)

class BusinessProject(Base):
    """A company-owned folder of inputs and its reproducible generation state."""
    __tablename__ = 'business_projects'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    title = Column(String(160), nullable=False)
    request_key = Column(String(36), nullable=False)
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    revision = Column(Integer, nullable=False, default=0)
    status = Column(String(20), nullable=False, default='draft')
    inputs_json = Column(Text, nullable=False, default='{}')
    extraction_json = Column(Text, nullable=False, default='{}')
    current_fingerprint = Column(String(64), nullable=False, default='')
    created_at = Column(DateTime, nullable=False, default=now)
    updated_at = Column(DateTime, nullable=False, default=now)
    __table_args__ = (UniqueConstraint('company_id', 'request_key'),)

class BusinessSourceFile(Base):
    __tablename__ = 'business_source_files'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    project_id = Column(Integer, ForeignKey('business_projects.id'), nullable=False)
    relative_path = Column(String(500), nullable=False)
    filename = Column(String(220), nullable=False)
    sha256 = Column(String(64), nullable=False)
    size = Column(Integer, nullable=False)
    content = deferred(Column(LargeBinary, nullable=False))
    uploaded_at = Column(DateTime, nullable=False, default=now)
    __table_args__ = (UniqueConstraint('project_id', 'relative_path'),)

class BusinessTemplate(Base):
    """Private immutable Excel/Word pair, reusable by its author in one company."""
    __tablename__ = 'business_templates'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    title = Column(String(160), nullable=False)
    request_key = Column(String(36), nullable=False)
    xlsx_name = Column(String(220), nullable=False)
    xlsx_sha256 = Column(String(64), nullable=False)
    xlsx_size = Column(Integer, nullable=False)
    xlsx_content = deferred(Column(LargeBinary, nullable=False))
    docx_name = Column(String(220), nullable=False)
    docx_sha256 = Column(String(64), nullable=False)
    docx_size = Column(Integer, nullable=False)
    docx_content = deferred(Column(LargeBinary, nullable=False))
    created_at = Column(DateTime, nullable=False, default=now)
    __table_args__ = (UniqueConstraint('company_id', 'request_key'),)

class BusinessGeneration(Base):
    """Immutable calculated inputs/results and two archive pairs for each revision."""
    __tablename__ = 'business_generations'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    project_id = Column(Integer, ForeignKey('business_projects.id'), nullable=False)
    revision = Column(Integer, nullable=False)
    fingerprint = Column(String(64), nullable=False)
    inputs_json = Column(Text, nullable=False)
    result_json = Column(Text, nullable=False)
    source_manifest_json = Column(Text, nullable=False)
    business_archive_id = Column(Integer, ForeignKey('report_archives.id'), nullable=False)
    teo_archive_id = Column(Integer, ForeignKey('report_archives.id'), nullable=False)
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime, nullable=False, default=now)
    __table_args__ = (UniqueConstraint('project_id', 'fingerprint'),)

class Audit(Base):
    __tablename__ = 'audit_log'
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=True)
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=True)
    action = Column(String(80), nullable=False)
    entity = Column(String(50), nullable=False)
    entity_id = Column(String(80), nullable=False, default='')
    detail = Column(Text, nullable=False, default='')
    created_at = Column(DateTime, nullable=False, default=now)
    # Адрес клиента по соединению; заголовок прокси сохраняется отдельно и не проверяется.
    ip = Column(String(64), nullable=True)
    forwarded_for = Column(String(200), nullable=True)
    # Роль, в которой выполнено действие, и заменяемый сотрудник при ВрИО.
    role = Column(String(20), nullable=True)
    acting_for_id = Column(Integer, ForeignKey('users.id'), nullable=True)

class Setting(Base):
    __tablename__ = 'settings'
    key = Column(String(60), primary_key=True)
    value = Column(Text, nullable=False)

@event.listens_for(User,'before_insert')
@event.listens_for(User,'before_update')
def sync_role_reference(mapper,connection,target):
    target.role_id=connection.scalar(select(Role.id).where(Role.name==target.role))
    if target.role_id is None:raise ValueError('Unknown role')

class Document(Base):
    __tablename__ = 'documents'
    id = Column(Integer, primary_key=True)
    ledger_id = Column(Integer, ForeignKey('ledger.id'), nullable=False)
    filename = Column(String(220), nullable=False)
    mime = Column(String(100), nullable=False)
    storage_key = Column(String(80), unique=True, nullable=False)
    sha256 = Column(String(64), nullable=False)
    content = deferred(Column(LargeBinary, nullable=False))
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime, default=now, nullable=False)

class RequestDocument(Base):
    """Вложение заявки: внутренняя заявка, договор / счёт или прочий документ.
    Новая версия обязательного документа заменяет прежнюю (active=False), прежняя остаётся в истории."""
    __tablename__ = 'request_documents'
    id = Column(Integer, primary_key=True)
    request_id = Column(Integer, ForeignKey('payment_requests.id'), nullable=False)
    kind = Column(String(20), nullable=False)  # internal / contract / other
    filename = Column(String(220), nullable=False)
    mime = Column(String(100), nullable=False)
    storage_key = Column(String(80), unique=True, nullable=False)
    sha256 = Column(String(64), nullable=False)
    content = deferred(Column(LargeBinary, nullable=False))
    version = Column(Integer, nullable=False, default=1)
    active = Column(Boolean, nullable=False, default=True)
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime, default=now, nullable=False)

class CalendarDay(Base):
    """Исключения из недели Пн–Пт для всего холдинга: праздник или рабочий выходной."""
    __tablename__ = 'calendar_days'
    day = Column(Date, primary_key=True)
    kind = Column(String(10), nullable=False)  # holiday / workday
    name = Column(String(160), nullable=False, default='')
    created_by = Column(Integer, ForeignKey('users.id'), nullable=True)
    created_at = Column(DateTime, default=now, nullable=False)

class Delegation(Base):
    """Временное замещение (ВрИО): сотрудник под своим логином получает роль в компании на срок."""
    __tablename__ = 'delegations'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    replaced_user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    role = Column(String(20), nullable=False)
    starts_on = Column(Date, nullable=False)
    ends_on = Column(Date, nullable=False)
    reason = Column(Text, nullable=False, default='')
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime, default=now, nullable=False)
    revoked_at = Column(DateTime, nullable=True)
    revoked_by = Column(Integer, ForeignKey('users.id'), nullable=True)

class ImportBatch(Base):
    __tablename__ = 'import_batches'
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=True)
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    filename = Column(String(220), nullable=False)
    digest = Column(String(64), nullable=False)
    payload = Column(Text, nullable=False)
    status = Column(String(20), default='preview', nullable=False)
    created_at = Column(DateTime, default=now, nullable=False)

class BudgetImportBatch(Base):
    __tablename__ = 'budget_import_batches'
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    month = Column(String(7), nullable=False)
    currency = Column(String(3), nullable=False)
    filename = Column(String(220), nullable=False)
    payload = Column(Text, nullable=False)
    status = Column(String(20), default='preview', nullable=False)
    created_at = Column(DateTime, default=now, nullable=False)

class PlanImportBatch(Base):
    __tablename__ = 'plan_import_batches'
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    filename = Column(String(220), nullable=False)
    digest = Column(String(64), nullable=False)
    year = Column(Integer, nullable=False)
    month_from = Column(Integer, nullable=False)
    month_to = Column(Integer, nullable=False)
    payload = Column(Text, nullable=False)
    status = Column(String(20), default='preview', nullable=False)
    created_at = Column(DateTime, default=now, nullable=False)

class CashFlowOsvSource(Base):
    """Immutable account-5110 report source, separate from operational Ledger."""
    __tablename__ = 'cashflow_osv_sources'
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime, default=now, nullable=False)
    fingerprint = Column(String(64), nullable=False)
    filename = Column(String(220), nullable=False)
    template_filename = Column(String(220), nullable=True)
    currency = Column(String(3), nullable=False)
    scale = Column(Integer, nullable=False)
    summary = Column(Text, nullable=False)
    snapshot = deferred(Column(Text, nullable=False))
    bank_content = deferred(Column(LargeBinary, nullable=False))
    template_content = deferred(Column(LargeBinary, nullable=True))
    __table_args__ = (UniqueConstraint('company_id','fingerprint'),)

class CashFlowOsvPreview(Base):
    __tablename__ = 'cashflow_osv_previews'
    id = Column(String(48), primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime, default=now, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    version = Column(Integer, nullable=False, default=1)
    base_source_id = Column(Integer, ForeignKey('cashflow_osv_sources.id'), nullable=True)
    source_id = Column(Integer, ForeignKey('cashflow_osv_sources.id'), nullable=True)
    filename = Column(String(220), nullable=False)
    template_filename = Column(String(220), nullable=True)
    snapshot = deferred(Column(Text, nullable=False))
    bank_content = deferred(Column(LargeBinary, nullable=False))
    template_content = deferred(Column(LargeBinary, nullable=True))

class ReportSchedule(Base):
    __tablename__ = 'report_schedules'
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=True)
    id = Column(Integer, primary_key=True)
    recipient = Column(String(254), nullable=False)
    currency = Column(String(3), nullable=False)
    hour = Column(Integer, nullable=False, default=9)
    enabled = Column(Boolean, nullable=False, default=False)
    last_sent = Column(Date, nullable=True)
    last_attempt = Column(Date, nullable=True)
    last_error = Column(String(300), nullable=False, default='')
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)

class TelegramLink(Base):
    """Telegram account that receives this user's personal reminders."""
    __tablename__ = 'telegram_links'
    user_id = Column(Integer, ForeignKey('users.id'), primary_key=True)
    telegram_user_id = Column(BigInteger, unique=True, nullable=False)
    linked_at = Column(DateTime, nullable=False, default=now)

class TelegramLinkCode(Base):
    """One-time link code; only its hash is stored and a user holds at most one."""
    __tablename__ = 'telegram_link_codes'
    code_hash = Column(String(64), primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, unique=True)
    expires_at = Column(DateTime, nullable=False)

class TelegramGroup(Base):
    """Telegram group connected to the morning summary from Telegram by a holding administrator.
    Groups fixed in BOT_REPORT_GROUPS take precedence; a row under such a chat id is removed at startup.
    The row also goes when ``added_by`` is disabled or stops being a holding administrator."""
    __tablename__ = 'telegram_groups'
    chat_id = Column(BigInteger, primary_key=True, autoincrement=False)  # negative: a group, never a person
    title = Column(String(255), nullable=False, default='')
    companies = Column(Text, nullable=False)  # comma-separated upper-case company codes
    added_by = Column(Integer, ForeignKey('users.id'), nullable=True)
    added_at = Column(DateTime, nullable=False, default=now)

class TelegramGroupCode(Base):
    """Single-use group registration, bound to a chat and company. Only the hash is stored.
    Reissuing for the chat replaces its pending code; it does not change an existing group."""
    __tablename__ = 'telegram_group_codes'
    code_hash = Column(String(64), primary_key=True)
    chat_id = Column(BigInteger, unique=True, nullable=False)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    issued_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    expires_at = Column(DateTime, nullable=False)

@contextmanager
def unit(write=False):
    """Сериализация записей: лимит/остаток проверяются и меняются атомарно."""
    with Session(engine, expire_on_commit=False) as s:
        try:
            if write:
                if SQLITE: s.connection().exec_driver_sql('BEGIN IMMEDIATE')
                else: s.execute(select(Guard).where(Guard.id == 1).with_for_update()).scalar_one()
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise

# Индексы под горячие запросы бюджета, заявок и документов. Только добавляются; IF NOT EXISTS одинаков в SQLite и PostgreSQL.
PERFORMANCE_INDEXES = [
    'CREATE INDEX IF NOT EXISTS ix_ledger_category_date ON ledger (category_id, date)',
    'CREATE INDEX IF NOT EXISTS ix_ledger_reversal_of ON ledger (reversal_of)',
    'CREATE INDEX IF NOT EXISTS ix_payment_requests_category_status ON payment_requests (category_id, status, due_date)',
    'CREATE INDEX IF NOT EXISTS ix_request_cash_fundings_fee_state ON request_cash_fundings (fee_category_id, state)',
    'CREATE INDEX IF NOT EXISTS ix_request_documents_request_active ON request_documents (request_id, active)',
    # Выписки и переводы: строки пакета, строки счёта за дни, связь с операцией, пакеты счёта по статусу, входящие переводы.
    'CREATE INDEX IF NOT EXISTS ix_bank_statement_lines_batch ON bank_statement_lines (batch_id)',
    'CREATE INDEX IF NOT EXISTS ix_bank_statement_lines_account_date ON bank_statement_lines (account_id, date)',
    'CREATE INDEX IF NOT EXISTS ix_bank_statement_lines_ledger ON bank_statement_lines (ledger_id)',
    'CREATE INDEX IF NOT EXISTS ix_bank_statement_batches_account_status ON bank_statement_batches (account_id, status)',
    'CREATE INDEX IF NOT EXISTS ix_ledger_to_account ON ledger (to_account_id)',
    # Журнал по записи: участники заявок. Бот спрашивает их каждую минуту, без индекса читался весь журнал.
    'CREATE INDEX IF NOT EXISTS ix_audit_log_entity ON audit_log (entity, entity_id)',
]

def _index_table(ddl):
    return _re.search(r' ON (\w+) \(', ddl).group(1)

def _index_name(ddl):
    return ddl.split(' ON ')[0].rsplit(' ', 1)[-1]

def _existing_indexes(engine):
    """Names of indexes already on the indexed tables; empty when the catalogue cannot be read."""
    from sqlalchemy import inspect
    try:
        with engine.connect() as conn:
            schema = inspect(conn)
            tables = {_index_table(ddl) for ddl in PERFORMANCE_INDEXES} & set(schema.get_table_names())
            return {index['name'] for table in sorted(tables) for index in schema.get_indexes(table)}
    except Exception:
        return set()

def ensure_performance_indexes(engine):
    """Additive indexes for a database that skips initialize(); one failure never stops start-up."""
    from sqlalchemy import text
    log = _logging.getLogger(__name__)
    # CREATE INDEX IF NOT EXISTS still locks the table on PostgreSQL: skip indexes that are already there.
    existing = _existing_indexes(engine)
    for ddl in PERFORMANCE_INDEXES:
        if _index_name(ddl) in existing:continue
        try:
            with engine.begin() as conn:
                # A long transaction holding the table must not hang start-up: give up after 3 s.
                if engine.dialect.name == 'postgresql':conn.execute(text("SET LOCAL lock_timeout = '3s'"))
                conn.execute(text(ddl))
        except Exception as exc:
            reason = (str(getattr(exc, 'orig', None) or exc).splitlines() or [''])[0][:200]
            log.warning('Performance index skipped: %s (%s: %s)', _index_name(ddl), type(exc).__name__, reason)

def initialize():
    Base.metadata.create_all(engine)
    # Additive migration of the pilot schema. Existing financial rows are kept.
    from sqlalchemy import inspect, text
    with engine.begin() as conn:
        # Bank statement tables exist only when their models were imported (the site, not every script).
        present = set(inspect(conn).get_table_names())
        for ddl in PERFORMANCE_INDEXES:
            if _index_table(ddl) in present:conn.execute(text(ddl))
    with engine.begin() as conn:
        if not SQLITE:conn.execute(text('SELECT pg_advisory_xact_lock(7312801)'))
        schema = inspect(conn)
        if schema.has_table('bank_statement_batches') and 'draft_selection' not in {
            column['name'] for column in schema.get_columns('bank_statement_batches')
        }:
            conn.execute(text('ALTER TABLE bank_statement_batches ADD COLUMN draft_selection JSON'))
        columns={c['name'] for c in inspect(conn).get_columns('users')}
        if 'role_id' not in columns:conn.execute(text('ALTER TABLE users ADD COLUMN role_id INTEGER REFERENCES roles(id)'))
        if 'must_change_password' not in columns:conn.execute(text('ALTER TABLE users ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT FALSE'))
        # Постоянные пароли: снимаем только требование смены, не меняя хеши,
        # логины, назначения, Telegram или действующие сеансы.
        conn.execute(text('UPDATE users SET must_change_password=FALSE WHERE active=TRUE AND must_change_password=TRUE'))
        receipt_columns={c['name'] for c in inspect(conn).get_columns('expected_receipts')}
        if 'inn' not in receipt_columns:conn.execute(text("ALTER TABLE expected_receipts ADD COLUMN inn VARCHAR(20) NOT NULL DEFAULT ''"))
        if 'version' not in receipt_columns:conn.execute(text('ALTER TABLE expected_receipts ADD COLUMN version INTEGER NOT NULL DEFAULT 1'))
        funding_columns={c['name'] for c in inspect(conn).get_columns('request_cash_fundings')}
        for name, definition in [('source', "VARCHAR(16) NOT NULL DEFAULT 'bank'"), ('intermediary_name', "VARCHAR(160) NOT NULL DEFAULT ''"), ('intermediary_inn', "VARCHAR(20) NOT NULL DEFAULT ''")]:
            if name not in funding_columns:conn.execute(text(f'ALTER TABLE request_cash_fundings ADD COLUMN {name} {definition}'))
        if 'mode' not in funding_columns:
            conn.execute(text("ALTER TABLE request_cash_fundings ADD COLUMN mode VARCHAR(12) NOT NULL DEFAULT 'single'"))
        columns={c['name'] for c in inspect(conn).get_columns('categories')}
        if 'code' not in columns:conn.execute(text('ALTER TABLE categories ADD COLUMN code VARCHAR(40)'))
        if 'cost_group' not in columns:conn.execute(text("ALTER TABLE categories ADD COLUMN cost_group VARCHAR(12) NOT NULL DEFAULT 'other'"))
        if 'type' not in columns:
            conn.execute(text("ALTER TABLE categories ADD COLUMN type VARCHAR(12) NOT NULL DEFAULT 'outcome'"))
            conn.execute(text("UPDATE categories SET type='income' WHERE name IN ('Поступления от покупателей','Получение кредита')"))
        for name,definition in [('director_policy','VARCHAR(10)'),('director_policy_uzs','VARCHAR(10)'),
                                ('director_policy_usd','VARCHAR(10)'),('director_policy_eur','VARCHAR(10)'),
                                ('director_threshold_uzs','BIGINT'),('director_threshold_usd','BIGINT'),
                                ('director_threshold_eur','BIGINT'),('director_policy_changed_at','TIMESTAMP'),
                                ('director_limit_uzs','BIGINT'),('director_limit_usd','BIGINT'),('director_limit_eur','BIGINT'),
                                ('director_limit_changed_at','TIMESTAMP'),('director_limit_changed_by','INTEGER REFERENCES users(id)'),
                                ('director_policy_changed_by','INTEGER REFERENCES users(id)'),('skip_allowed','BOOLEAN NOT NULL DEFAULT FALSE')]:
            if name not in columns:conn.execute(text(f'ALTER TABLE categories ADD COLUMN {name} {definition}'))
        if 'last_attempt' not in {c['name'] for c in inspect(conn).get_columns('report_schedules')}:
            conn.execute(text('ALTER TABLE report_schedules ADD COLUMN last_attempt DATE'))
        columns={c['name'] for c in inspect(conn).get_columns('payment_requests')}
        if 'finance_approved_by' not in columns:conn.execute(text('ALTER TABLE payment_requests ADD COLUMN finance_approved_by INTEGER REFERENCES users(id)'))
        if 'archived' not in {c['name'] for c in inspect(conn).get_columns('accounts')}:
            conn.execute(text('ALTER TABLE accounts ADD COLUMN archived BOOLEAN NOT NULL DEFAULT FALSE'))
        # Company/scenario migration keeps every existing row under UZGERMED/A.
        conn.execute(text("INSERT INTO companies (code,name,active) SELECT 'UNASSIGNED','Не распределено',TRUE WHERE NOT EXISTS (SELECT 1 FROM companies WHERE code='UNASSIGNED')"))
        conn.execute(text("INSERT INTO companies (code,name,active) SELECT 'UZGERMED','UZGERMED',TRUE WHERE NOT EXISTS (SELECT 1 FROM companies WHERE code='UZGERMED')"))
        conn.execute(text("INSERT INTO companies (code,name,active) SELECT 'ZUMA','Zuma',TRUE WHERE NOT EXISTS (SELECT 1 FROM companies WHERE code='ZUMA')"))
        # Legacy rows are not attributed to a legal entity without evidence.
        default_company=conn.execute(text("SELECT id FROM companies WHERE code='UNASSIGNED'")).scalar_one()
        account_columns={c['name'] for c in inspect(conn).get_columns('accounts')}
        if 'company_id' not in account_columns:
            conn.execute(text('ALTER TABLE accounts ADD COLUMN company_id INTEGER REFERENCES companies(id)'))
        conn.execute(text('UPDATE accounts SET company_id=:id WHERE company_id IS NULL'),{'id':default_company})
        plan_columns={c['name'] for c in inspect(conn).get_columns('cash_plans')}
        if 'company_id' not in plan_columns:
            conn.execute(text('ALTER TABLE cash_plans ADD COLUMN company_id INTEGER REFERENCES companies(id)'))
        if 'scenario' not in plan_columns:
            conn.execute(text("ALTER TABLE cash_plans ADD COLUMN scenario VARCHAR(1) NOT NULL DEFAULT 'A'"))
        conn.execute(text('UPDATE cash_plans SET company_id=:id WHERE company_id IS NULL'),{'id':default_company})
        if not SQLITE:
            conn.execute(text('ALTER TABLE accounts ALTER COLUMN company_id SET NOT NULL'))
            conn.execute(text('ALTER TABLE cash_plans ALTER COLUMN company_id SET NOT NULL'))
            conn.execute(text('ALTER TABLE cash_plans DROP CONSTRAINT IF EXISTS cash_plans_month_currency_key'))
            conn.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS ux_cash_plan_scope ON cash_plans(company_id,month,currency,scenario)'))
        for name,definition in [('version','INTEGER NOT NULL DEFAULT 1'),('last_editor_id','INTEGER REFERENCES users(id)'),('priority',"VARCHAR(12) NOT NULL DEFAULT 'normal'"),
                                ('approved_at','TIMESTAMP'),('approved_overrun','BIGINT'),('checked_by','INTEGER REFERENCES users(id)'),
                                ('checked_at','TIMESTAMP'),('route_policy','VARCHAR(10)'),('route_threshold','BIGINT'),('route_at','TIMESTAMP'),
                                ('finance_author','BOOLEAN'),('pay_from','DATE'),
                                ('department',"VARCHAR(30) NOT NULL DEFAULT ''"),('counterparty_inn',"VARCHAR(20) NOT NULL DEFAULT ''")]:
            if name not in columns:conn.execute(text(f'ALTER TABLE payment_requests ADD COLUMN {name} {definition}'))
        audit_columns={c['name'] for c in inspect(conn).get_columns('audit_log')}
        for name,definition in [('ip','VARCHAR(64)'),('forwarded_for','VARCHAR(200)'),('role','VARCHAR(20)'),('acting_for_id','INTEGER REFERENCES users(id)')]:
            if name not in audit_columns:conn.execute(text(f'ALTER TABLE audit_log ADD COLUMN {name} {definition}'))
        membership_columns={c['name'] for c in inspect(conn).get_columns('company_users')}
        if 'role' not in membership_columns:conn.execute(text('ALTER TABLE company_users ADD COLUMN role VARCHAR(20)'))
    from .company_scope import migrate_columns, migrate_counterparty_names, migrate_data
    migrate_columns(engine)
    migrate_counterparty_names(engine)
    with engine.begin() as conn:conn.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS ux_category_code ON categories(company_id,code)'))
    with Session(engine) as s:
        from .security import ROLES
        for name in ROLES:
            if not s.scalar(select(Role).where(Role.name==name)):s.add(Role(name=name))
        s.flush()
        roles={r.name:r.id for r in s.scalars(select(Role))}
        for u in s.scalars(select(User)):u.role_id=roles[u.role]
        if not s.get(Guard, 1): s.add(Guard(id=1))
        if not s.scalar(select(Category.id).limit(1)):
            for name, activity in [
                ('Поступления от покупателей','operating'),('Закупка сырья','operating'),
                ('Упаковка и материалы','operating'),('Оплата труда','operating'),
                ('Налоги','operating'),('Коммунальные услуги','operating'),('Логистика','operating'),('Маркетинг','operating'),
                ('Прочие операционные расходы','operating'),('Оборудование','investing'),
                ('Получение кредита','financing'),('Погашение основного долга','financing'),
                ('Проценты по кредитам','financing'),('Дивиденды','financing')]:
                s.add(Category(company_id=s.scalar(select(Company.id).where(Company.code=='UZGERMED')), name=name, activity=activity,type='income' if name in ('Поступления от покупателей','Получение кредита') else 'outcome'))
        s.commit()

    migrate_data(engine)
    # Роль в компании назначает только администратор. Прежняя автоматическая подстановка
    # роли в пустые связи при каждом запуске убрана: она возвращала снятый доступ и
    # открывала сотрудникам все компании из старой миграции. Пустая связь доступа не даёт.
    from .workflow_setup import migrate_workflow
    migrate_workflow(engine)
    from .director_thresholds import migrate_director_thresholds
    migrate_director_thresholds(engine)
    from .finance_author import migrate_finance_authors
    migrate_finance_authors(engine)
    from .company_expansion import migrate_company_expansion
    migrate_company_expansion(engine)
