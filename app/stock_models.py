"""Склад и закупки: справочник товаров, серии, складские документы и заказы поставщикам.

Количество хранится целыми тысячными долями единицы, деньги — целыми сотыми долями валюты.
Остаток отдельно не хранится: это сумма движений серии. Складской документ не изменяется и не
удаляется, ошибку исправляет отдельный документ отмены.

С заявкой на оплату заказ связан только её номером, без внешнего ключа: «Закрыть без оплаты»
по-прежнему удаляет заявку полностью, а все правила денег остаются в разделе «Заявки».
"""
from sqlalchemy import (BigInteger, Boolean, Column, Date, DateTime, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint)
from .db import Base, now


class StockProduct(Base):
    """Карточка товара одной компании: название с формой и фасовкой плюс производитель.

    tracking: expiry — серии со сроком годности (лекарства, сырьё), lot — партии без срока (пряжа,
    упаковка), none — только количество.
    """
    __tablename__ = 'stock_products'
    __table_args__ = (UniqueConstraint('company_id', 'sku'),)
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    sku = Column(String(40), nullable=False)
    name = Column(String(200), nullable=False)
    manufacturer = Column(String(160), nullable=False, default='')
    unit = Column(String(10), nullable=False)
    minimum = Column(BigInteger, nullable=False, default=0)
    tracking = Column(String(8), nullable=False, default='expiry')
    archived = Column(Boolean, nullable=False, default=False)
    note = Column(String(400), nullable=False, default='')
    version = Column(Integer, nullable=False, default=1)
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime, nullable=False, default=now)
    __mapper_args__ = {'version_id_col': version}


class StockLot(Base):
    """Серия товара. У товара без учёта по сериям одна строка с пустой серией и без срока.

    На упаковке часто указан только месяц: тогда expires_on — первое число этого месяца и expiry_month
    включён. Последний день отпуска считает только stock_core.usable_until.
    Состояния: released (можно отпускать), quarantine (ждёт проверки качества), blocked (отпуск запрещён).
    """
    __tablename__ = 'stock_lots'
    __table_args__ = (UniqueConstraint('product_id', 'series'),)
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    product_id = Column(Integer, ForeignKey('stock_products.id'), nullable=False)
    series = Column(String(60), nullable=False, default='')
    expires_on = Column(Date, nullable=True)
    expiry_month = Column(Boolean, nullable=False, default=False)
    status = Column(String(12), nullable=False, default='released')
    status_note = Column(String(400), nullable=False, default='')
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, nullable=False, default=now)
    __mapper_args__ = {'version_id_col': version}


class PurchaseOrder(Base):
    """Заказ поставщику. Состояния: draft, confirmed, received, closed (с недопоставкой), cancelled."""
    __tablename__ = 'purchase_orders'
    __table_args__ = (UniqueConstraint('company_id', 'number'), UniqueConstraint('company_id', 'token'),
                      Index('ix_purchase_orders_company_status', 'company_id', 'status'))
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    number = Column(Integer, nullable=False)
    supplier = Column(String(160), nullable=False)
    supplier_inn = Column(String(20), nullable=False, default='')
    currency = Column(String(3), nullable=False)
    total = Column(BigInteger, nullable=False)
    order_date = Column(Date, nullable=False)
    expected_date = Column(Date, nullable=True)
    note = Column(Text, nullable=False, default='')
    status = Column(String(12), nullable=False, default='draft')
    # Причины отмены, закрытия с недопоставкой и возврата в работу: JSON-список, новые записи в конце.
    reasons = Column(Text, nullable=False, default='[]')
    token = Column(String(64), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime, nullable=False, default=now)
    # Меняется при каждой правке и приёмке: устаревшая карточка заказа не проходит проверку версии.
    updated_at = Column(DateTime, nullable=False, default=now)
    __mapper_args__ = {'version_id_col': version}


class PurchaseOrderLine(Base):
    __tablename__ = 'purchase_order_lines'
    __table_args__ = (UniqueConstraint('order_id', 'position'),
                      Index('ix_purchase_order_lines_product', 'product_id'))
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    order_id = Column(Integer, ForeignKey('purchase_orders.id'), nullable=False)
    position = Column(Integer, nullable=False)
    product_id = Column(Integer, ForeignKey('stock_products.id'), nullable=False)
    quantity = Column(BigInteger, nullable=False)
    price = Column(BigInteger, nullable=False)


class PurchasePayment(Base):
    """Заявка на оплату, созданная по заказу. Одна заявка относится только к одному заказу."""
    __tablename__ = 'purchase_payments'
    __table_args__ = (UniqueConstraint('company_id', 'request_id'),
                      Index('ix_purchase_payments_order', 'order_id'))
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    order_id = Column(Integer, ForeignKey('purchase_orders.id'), nullable=False)
    request_id = Column(Integer, nullable=False)
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime, nullable=False, default=now)


class StockDocument(Base):
    """Проведённый складской документ: receipt, issue, count или reversal."""
    __tablename__ = 'stock_documents'
    __table_args__ = (UniqueConstraint('company_id', 'number'), UniqueConstraint('company_id', 'token'),
                      UniqueConstraint('reversal_of'), Index('ix_stock_documents_order', 'order_id'))
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    number = Column(Integer, nullable=False)
    kind = Column(String(12), nullable=False)
    date = Column(Date, nullable=False)
    order_id = Column(Integer, ForeignKey('purchase_orders.id'), nullable=True)
    reversal_of = Column(Integer, ForeignKey('stock_documents.id'), nullable=True)
    # Поставщик прихода или получатель расхода.
    party = Column(String(160), nullable=False, default='')
    party_inn = Column(String(20), nullable=False, default='')
    # Накладная или счёт-фактура: номер и дата.
    reference = Column(String(60), nullable=False, default='')
    reference_date = Column(Date, nullable=True)
    cause = Column(String(12), nullable=False, default='')
    note = Column(Text, nullable=False, default='')
    token = Column(String(64), nullable=False)
    created_by = Column(Integer, ForeignKey('users.id'), nullable=False)
    created_at = Column(DateTime, nullable=False, default=now)


class StockMovement(Base):
    """Изменение остатка одной серии. counted — фактический остаток, только у пересчёта."""
    __tablename__ = 'stock_movements'
    __table_args__ = (Index('ix_stock_movements_lot', 'lot_id'),
                      Index('ix_stock_movements_document', 'document_id'),
                      Index('ix_stock_movements_product', 'product_id'),
                      Index('ix_stock_movements_order_line', 'order_line_id'))
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey('companies.id'), nullable=False)
    document_id = Column(Integer, ForeignKey('stock_documents.id'), nullable=False)
    product_id = Column(Integer, ForeignKey('stock_products.id'), nullable=False)
    lot_id = Column(Integer, ForeignKey('stock_lots.id'), nullable=False)
    order_line_id = Column(Integer, ForeignKey('purchase_order_lines.id'), nullable=True)
    quantity = Column(BigInteger, nullable=False)
    counted = Column(BigInteger, nullable=True)


# Порядок создания: сначала таблицы, на которые ссылаются остальные.
MODELS = (StockProduct, StockLot, PurchaseOrder, PurchaseOrderLine, PurchasePayment, StockDocument, StockMovement)
TABLES = tuple(cls.__table__ for cls in MODELS)
# Проведённые записи: исправляются только новым документом (company_scope.restrict_writes).
IMMUTABLE = (StockDocument, StockMovement)
