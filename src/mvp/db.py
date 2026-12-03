"""MVP 持久化层：企业需求档案、数据集、清洗报告、消费者分析、机会池、执行日志。

本地默认使用 SQLite（data/mvp.db）；部署环境可通过环境变量 MVP_DB_URL 切换
为 PostgreSQL（如 postgresql+psycopg://...）。SQLAlchemy 统一访问。
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from workflow.registry import get_all_nodes

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_DIR = os.environ.get("MVP_DATA_DIR", os.path.join(_PROJECT_ROOT, "data"))
DEFAULT_DB_URL = f"sqlite:///{os.path.join(DATA_DIR, 'mvp.db')}"


def _default_db_url() -> str:
    return os.environ.get("MVP_DB_URL", DEFAULT_DB_URL)


class Base(DeclarativeBase):
    pass


class CompanyProfile(Base):
    """N1 企业需求采集 → 企业需求档案"""

    __tablename__ = "company_profile"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, nullable=True, index=True)  # 企划项目数据空间（每项目一条档案）
    company_name = Column(String(255), default="")
    industry = Column(String(255), default="")
    main_products = Column(Text, default="")          # 现有产品（JSON 数组字符串或文本）
    target_market = Column(Text, default="")          # 目标市场
    target_consumers = Column(Text, default="")       # 目标消费者
    budget = Column(Text, default="")                 # 开发预算
    supply_chain = Column(Text, default="")           # 供应链条件
    channels = Column(Text, default="")               # 销售渠道
    constraints = Column(Text, default="")            # 约束条件
    info_gaps = Column(Text, default="[]")            # 信息缺口清单（JSON）
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "company_name": self.company_name,
            "industry": self.industry,
            "main_products": self.main_products,
            "target_market": self.target_market,
            "target_consumers": self.target_consumers,
            "budget": self.budget,
            "supply_chain": self.supply_chain,
            "channels": self.channels,
            "constraints": self.constraints,
            "info_gaps": json.loads(self.info_gaps or "[]"),
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class Dataset(Base):
    """N2 企业数据管理 → 上传数据集的元数据与清洗状态"""

    __tablename__ = "dataset"

    id = Column(Integer, primary_key=True, autoincrement=True)
    dataset_type = Column(String(50), default="")     # sales / cost / inventory / reviews
    file_name = Column(String(255), default="")
    source = Column(String(255), default="")          # 数据来源（如 企业电商后台导出）
    collect_time = Column(String(100), default="")    # 采集时间
    trusted_level = Column(String(20), default="A")   # 可信等级 A/B/C/D/待验证
    status = Column(String(20), default="uploaded")   # uploaded / cleaned / failed
    record_count = Column(Integer, default=0)
    columns = Column(Text, default="[]")              # 列名（JSON）
    file_path = Column(String(500), default="")       # 持久化文件路径
    cleaning_summary = Column(Text, default="{}")     # 清洗结果摘要（JSON）
    project_id = Column(Integer, default=None)        # 所属企划项目（数据空间），None=未分配
    is_active = Column(Boolean, default=True)         # 是否当前使用（False=停用，不参与分析）
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "dataset_type": self.dataset_type,
            "file_name": self.file_name,
            "source": self.source,
            "collect_time": self.collect_time,
            "trusted_level": self.trusted_level,
            "status": self.status,
            "record_count": self.record_count,
            "columns": json.loads(self.columns or "[]"),
            "cleaning_summary": json.loads(self.cleaning_summary or "{}"),
            "project_id": self.project_id,
            "is_active": bool(self.is_active),
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Project(Base):
    """企划项目/数据空间：一次商品企划任务对应一个独立项目。

    销售/成本/库存/评价等数据集必须绑定到具体项目；分析类模块只读取
    当前项目下 is_active=True 的数据，禁止跨项目/样例数据混用。
    """

    __tablename__ = "project"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), default="", unique=True)
    description = Column(String(500), default="")
    is_demo = Column(Boolean, default=False)          # True=系统演示项目（样例数据）
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "is_demo": bool(self.is_demo),
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class AppState(Base):
    """应用级键值状态（当前活动项目等）。"""

    __tablename__ = "app_state"

    key = Column(String(100), primary_key=True)
    value = Column(String(500), default="")

    @classmethod
    def get(cls, session, key: str, default: str = "") -> str:
        row = session.query(cls).filter(cls.key == key).first()
        return row.value if row else default

    @classmethod
    def set(cls, session, key: str, value: str) -> None:
        row = session.query(cls).filter(cls.key == key).first()
        if row is None:
            row = cls(key=key, value=value)
            session.add(row)
        else:
            row.value = value
        session.commit()


class CleaningReport(Base):
    """N4 数据清洗与验证 → 清洗报告"""

    __tablename__ = "cleaning_report"

    id = Column(Integer, primary_key=True, autoincrement=True)
    dataset_id = Column(Integer, default=0)
    missing_summary = Column(Text, default="{}")      # 缺失值检查（JSON）
    duplicate_count = Column(Integer, default=0)      # 重复数据
    anomaly_summary = Column(Text, default="{}")      # 异常值检查（JSON）
    quality_score = Column(Float, default=0.0)        # 数据质量评分 0-100
    trusted_level = Column(String(20), default="A")
    issues = Column(Text, default="[]")               # 问题清单（JSON）
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "dataset_id": self.dataset_id,
            "missing_summary": json.loads(self.missing_summary or "{}"),
            "duplicate_count": self.duplicate_count,
            "anomaly_summary": json.loads(self.anomaly_summary or "{}"),
            "quality_score": self.quality_score,
            "trusted_level": self.trusted_level,
            "issues": json.loads(self.issues or "[]"),
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class ConsumerAnalysis(Base):
    """N6 消费者需求洞察 → 分析结果"""

    __tablename__ = "consumer_analysis"

    id = Column(Integer, primary_key=True, autoincrement=True)
    dataset_id = Column(Integer, default=0)           # 使用的评价数据集
    project_id = Column(Integer, default=None)        # 所属企划项目
    review_count = Column(Integer, default=0)
    requirement_categories = Column(Text, default="[]")  # 需求分类（JSON）
    pain_points = Column(Text, default="[]")              # 痛点提取（JSON）
    scenarios = Column(Text, default="[]")                # 消费场景（JSON）
    attribute_sentiments = Column(Text, default="[]")     # 属性级情感（V2，JSON）
    analysis_metadata = Column(Text, default=None)        # 输入覆盖与逐证据语义复核；旧记录保持NULL
    model_used = Column(String(100), default="")
    status = Column(String(20), default="done")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "dataset_id": self.dataset_id,
            "project_id": self.project_id,
            "review_count": self.review_count,
            "requirement_categories": json.loads(self.requirement_categories or "[]"),
            "pain_points": json.loads(self.pain_points or "[]"),
            "scenarios": json.loads(self.scenarios or "[]"),
            "attribute_sentiments": json.loads(self.attribute_sentiments or "[]"),
            "analysis_metadata": json.loads(self.analysis_metadata or "{}"),
            "model_used": self.model_used,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Opportunity(Base):
    """N8/N9 商品机会发现与机会池 → 候选商品机会"""

    __tablename__ = "opportunity"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, default=None)        # 所属企划项目
    title = Column(String(255), default="")
    description = Column(Text, default="")
    target_consumers = Column(Text, default="")
    price_range = Column(Text, default="")
    source_dimensions = Column(Text, default="[]")    # 依据维度（JSON）
    evidence = Column(Text, default="[]")             # 证据链（JSON）
    opportunity_type = Column(String(20), default="")  # 新品/改款/延伸/服务（V2）
    structured = Column(Text, default="{}")            # V2 可解释推理完整字段（JSON）
    status = Column(String(20), default="open")       # open / selected / rejected
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict:
        d = {
            "id": self.id,
            "project_id": self.project_id,
            "title": self.title,
            "description": self.description,
            "target_consumers": self.target_consumers,
            "price_range": self.price_range,
            "source_dimensions": json.loads(self.source_dimensions or "[]"),
            "evidence": json.loads(self.evidence or "[]"),
            "opportunity_type": self.opportunity_type or "",
            "structured": json.loads(self.structured or "{}"),
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
        return d


class MarketDataset(Base):
    """市场数据（V1）：第三方/模拟市场数据集元数据。

    data_scope 固定 external；data_source 支持 蝉妈妈/飞瓜/抖音电商/淘宝/天猫/京东/
    小红书/行业报告/手工整理/模拟测试数据/其他。原始上传文件保留，标准化数据另存。
    """

    __tablename__ = "market_dataset"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, default=None, index=True)   # 所属企划项目
    dataset_name = Column(String(255), default="")
    data_source = Column(String(100), default="")            # 数据来源（蝉妈妈/飞瓜/.../模拟测试数据）
    data_scope = Column(String(20), default="external")      # 市场数据固定 external
    data_granularity = Column(String(50), default="")        # 商品市场数据/日销售趋势数据/类目市场数据/竞品数据
    file_name = Column(String(255), default="")
    source_file = Column(String(500), default="")            # 持久化原始文件路径（保留）
    record_count = Column(Integer, default=0)                # 标准化商品记录数
    product_count = Column(Integer, default=0)               # 去重商品数（按 SKU/商品ID）
    date_start = Column(String(50), default="")
    date_end = Column(String(50), default="")
    quality_score = Column(Float, default=0.0)
    quality_grade = Column(String(2), default="D")           # A/B/C/D（数据可分析程度）
    quality_report = Column(Text, default="{}")              # 数据质量报告（JSON）
    mapping_config = Column(Text, default="{}")              # 字段映射（原始列→标准列）
    unrecognized_columns = Column(Text, default="[]")        # 未识别字段
    is_estimated = Column(Boolean, default=True)             # 市场数据默认估算
    import_status = Column(String(20), default="processing") # processing/ready/warning/failed
    status = Column(String(20), default="ready")             # ready/warning/failed/archived
    sheet_summary = Column(Text, default="{}")               # 各工作表检测结果（含消费者评价提示）
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "dataset_name": self.dataset_name,
            "data_source": self.data_source,
            "data_scope": self.data_scope,
            "data_granularity": self.data_granularity,
            "file_name": self.file_name,
            "record_count": self.record_count,
            "product_count": self.product_count,
            "date_start": self.date_start,
            "date_end": self.date_end,
            "quality_score": self.quality_score,
            "quality_grade": self.quality_grade,
            "quality_report": json.loads(self.quality_report or "{}"),
            "mapping_config": json.loads(self.mapping_config or "{}"),
            "unrecognized_columns": json.loads(self.unrecognized_columns or "[]"),
            "is_estimated": bool(self.is_estimated),
            "import_status": self.import_status,
            "status": self.status,
            "sheet_summary": json.loads(self.sheet_summary or "{}"),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class MarketProduct(Base):
    """标准化市场商品数据（V1）：第三方/模拟市场单条商品记录。

    第三方平台销量/销售额等字段视为“市场估算数据”（is_estimated=true），
    不得标记为企业真实经营数据。原始行数据保留于 raw_data 供证据链追溯。
    """

    __tablename__ = "market_product"

    id = Column(Integer, primary_key=True, autoincrement=True)
    dataset_id = Column(Integer, default=0, index=True)
    project_id = Column(Integer, default=None, index=True)
    data_scope = Column(String(20), default="external")
    data_source = Column(String(100), default="")
    data_granularity = Column(String(50), default="")

    sku = Column(String(120), default="")
    product_id = Column(String(120), default="")
    product_name = Column(String(255), default="")
    category = Column(String(120), default="")
    sub_category = Column(String(120), default="")
    brand = Column(String(120), default="")
    shop_name = Column(String(120), default="")

    price = Column(Float, default=None)
    sales_volume = Column(Float, default=None)
    sales_30d = Column(Float, default=None)
    gmv = Column(Float, default=None)
    gmv_30d = Column(Float, default=None)
    views = Column(Float, default=None)
    views_30d = Column(Float, default=None)
    conversion_rate = Column(Float, default=None)
    conversion_rate_30d = Column(Float, default=None)
    live_sales = Column(Float, default=None)
    video_sales = Column(Float, default=None)
    product_card_sales = Column(Float, default=None)
    creator_count = Column(Float, default=None)
    video_count = Column(Float, default=None)
    live_count = Column(Float, default=None)
    commission_rate = Column(Float, default=None)
    positive_review_rate = Column(Float, default=None)
    listing_date = Column(String(50), default="")
    trend_30d = Column(Float, default=None)

    # 文创/服饰扩展字段（可选，缺失不阻塞导入）
    culture_theme = Column(String(120), default="")
    style = Column(String(120), default="")
    fit = Column(String(120), default="")
    material = Column(String(120), default="")
    color = Column(String(120), default="")
    design_element = Column(String(120), default="")
    target_audience = Column(String(120), default="")
    usage_scenario = Column(String(120), default="")

    source_file = Column(String(500), default="")
    source_sheet = Column(String(120), default="")
    source_row = Column(Integer, default=0)
    raw_data = Column(Text, default="{}")          # 原始行数据 JSON（证据链追溯）
    is_estimated = Column(Boolean, default=True)
    imported_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "dataset_id": self.dataset_id,
            "project_id": self.project_id,
            "data_scope": self.data_scope,
            "data_source": self.data_source,
            "data_granularity": self.data_granularity,
            "sku": self.sku,
            "product_id": self.product_id,
            "product_name": self.product_name,
            "category": self.category,
            "sub_category": self.sub_category,
            "brand": self.brand,
            "shop_name": self.shop_name,
            "price": self.price,
            "sales_volume": self.sales_volume,
            "sales_30d": self.sales_30d,
            "gmv": self.gmv,
            "gmv_30d": self.gmv_30d,
            "views": self.views,
            "views_30d": self.views_30d,
            "conversion_rate": self.conversion_rate,
            "conversion_rate_30d": self.conversion_rate_30d,
            "live_sales": self.live_sales,
            "video_sales": self.video_sales,
            "product_card_sales": self.product_card_sales,
            "creator_count": self.creator_count,
            "video_count": self.video_count,
            "live_count": self.live_count,
            "commission_rate": self.commission_rate,
            "positive_review_rate": self.positive_review_rate,
            "listing_date": self.listing_date,
            "trend_30d": self.trend_30d,
            "culture_theme": self.culture_theme,
            "style": self.style,
            "fit": self.fit,
            "material": self.material,
            "color": self.color,
            "design_element": self.design_element,
            "target_audience": self.target_audience,
            "usage_scenario": self.usage_scenario,
            "source_file": self.source_file,
            "source_sheet": self.source_sheet,
            "source_row": self.source_row,
            "raw_data": json.loads(self.raw_data or "{}"),
            "is_estimated": bool(self.is_estimated),
            "imported_at": self.imported_at.isoformat() if self.imported_at else None,
        }


class MarketDailyTrend(Base):
    """市场日销售趋势（V1）：按 SKU/日期拆分的时间序列。

    用于趋势分析、爆品识别、增长速度分析、销量波动分析、新品增长分析。
    """

    __tablename__ = "market_daily_trend"

    id = Column(Integer, primary_key=True, autoincrement=True)
    dataset_id = Column(Integer, default=0, index=True)
    project_id = Column(Integer, default=None, index=True)
    sku = Column(String(120), default="")
    product_id = Column(String(120), default="")
    date = Column(String(50), default="")
    sales_volume = Column(Float, default=None)
    gmv = Column(Float, default=None)
    views = Column(Float, default=None)
    conversion_rate = Column(Float, default=None)
    video_sales = Column(Float, default=None)
    live_sales = Column(Float, default=None)
    product_card_sales = Column(Float, default=None)
    creator_count = Column(Float, default=None)
    data_source = Column(String(100), default="")
    data_scope = Column(String(20), default="external")
    is_estimated = Column(Boolean, default=True)
    source_file = Column(String(500), default="")
    source_sheet = Column(String(120), default="")
    source_row = Column(Integer, default=0)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "dataset_id": self.dataset_id,
            "project_id": self.project_id,
            "sku": self.sku,
            "product_id": self.product_id,
            "date": self.date,
            "sales_volume": self.sales_volume,
            "gmv": self.gmv,
            "views": self.views,
            "conversion_rate": self.conversion_rate,
            "video_sales": self.video_sales,
            "live_sales": self.live_sales,
            "product_card_sales": self.product_card_sales,
            "creator_count": self.creator_count,
            "data_source": self.data_source,
            "data_scope": self.data_scope,
            "is_estimated": bool(self.is_estimated),
            "source_file": self.source_file,
            "source_sheet": self.source_sheet,
            "source_row": self.source_row,
        }


class ExecutionLog(Base):
    """节点执行日志（全节点通用）"""

    __tablename__ = "execution_log"

    id = Column(Integer, primary_key=True, autoincrement=True)
    node_id = Column(String(20), default="")
    node_name = Column(String(255), default="")
    status = Column(String(20), default="success")    # success / error / skipped / not_implemented
    message = Column(Text, default="")
    detail = Column(Text, default="")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "node_id": self.node_id,
            "node_name": self.node_name,
            "status": self.status,
            "message": self.message,
            "detail": self.detail,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


_engine = None
_SessionLocal: Optional[sessionmaker] = None
_SCHEMA_INIT_LOCK = threading.RLock()


def get_engine():
    global _engine
    if _engine is None:
        url = _default_db_url()
        connect_args = {}
        if url.startswith("sqlite"):
            connect_args = {"check_same_thread": False}
        _engine = create_engine(url, connect_args=connect_args, future=True)
    return _engine


def get_session() -> Session:
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)
    return _SessionLocal()


def init_db() -> None:
    with _SCHEMA_INIT_LOCK:
        os.makedirs(DATA_DIR, exist_ok=True)
        Base.metadata.create_all(get_engine())
        _migrate_schema()
        _ensure_default_projects()
        _migrate_legacy_datasets()
        _migrate_legacy_profiles()
        _relocate_legacy_paths()
        _relocate_run_paths()


def _migrate_schema() -> None:
    """老库升级：dataset 表补充 project_id / is_active 列（create_all 不会自动加列）。"""
    import sqlalchemy as sa

    eng = get_engine()
    try:
        insp = sa.inspect(eng)
    except Exception:
        return
    if "dataset" not in insp.get_table_names():
        return
    cols = [c["name"] for c in insp.get_columns("dataset")]
    with eng.begin() as conn:
        if "project_id" not in cols:
            conn.execute(sa.text("ALTER TABLE dataset ADD COLUMN project_id INTEGER"))
        if "is_active" not in cols:
            conn.execute(sa.text("ALTER TABLE dataset ADD COLUMN is_active BOOLEAN DEFAULT 1"))
    for table, col, coltype in [
        ("consumer_analysis", "project_id", "INTEGER"),
        ("consumer_analysis", "attribute_sentiments", "TEXT"),
        ("consumer_analysis", "analysis_metadata", "TEXT"),
        ("opportunity", "project_id", "INTEGER"),
        ("opportunity", "opportunity_type", "VARCHAR(20)"),
        ("opportunity", "structured", "TEXT"),
        ("company_profile", "project_id", "INTEGER"),
    ]:
        if table in insp.get_table_names():
            tcols = [c["name"] for c in insp.get_columns(table)]
            if col not in tcols:
                with eng.begin() as conn:
                    conn.execute(sa.text(f"ALTER TABLE {table} ADD COLUMN {col} {coltype}"))


DEMO_PROJECT_NAME = "系统演示项目"
MERCH_PROJECT_NAME = "企业选品工作区"


def _relocate_path(p: str) -> Optional[str]:
    """把历史绝对路径按 uploads/ 之后的相对片段重定位到当前 DATA_DIR。"""
    norm = p.replace("\\", "/")
    idx = norm.find("/uploads/")
    if idx < 0:
        return None
    rel = norm[idx + 1:]
    cand = os.path.join(DATA_DIR, *[seg for seg in rel.split("/") if seg])
    if os.path.exists(cand):
        return cand
    # 兜底：同名文件在 DATA_DIR/uploads 下唯一匹配
    base = os.path.basename(norm)
    hits = []
    for root, _dirs, files in os.walk(os.path.join(DATA_DIR, "uploads")):
        if base in files:
            hits.append(os.path.join(root, base))
            if len(hits) > 1:
                return None
    return hits[0] if hits else None


def _relocate_legacy_paths() -> None:
    """跨机器迁移自愈（幂等）。

    源码包内 SQLite 可能保留打包机器上的绝对路径（如 Coze 云端沙箱
    /Coze/Drive/...）。在本机路径不存在时，按 uploads/ 之后的相对片段
    重定位到当前数据目录，使历史数据集文件换机器后仍可读取。
    """
    from sqlalchemy import text

    eng = get_engine()
    fixes = []
    with eng.connect() as conn:
        for table, col in (("dataset", "file_path"), ("market_dataset", "source_file")):
            try:
                rows = conn.execute(text(f"SELECT id, {col} FROM {table}")).fetchall()
            except Exception:
                continue
            for rid, p in rows:
                if not p or os.path.exists(p):
                    continue
                new_path = _relocate_path(p)
                if new_path:
                    fixes.append((table, col, rid, new_path))
    if not fixes:
        return
    with eng.begin() as conn:
        for table, col, rid, new_path in fixes:
            conn.execute(
                text(f"UPDATE {table} SET {col} = :p WHERE id = :i"),
                {"p": new_path, "i": rid},
            )


def _relocate_run_paths() -> None:
    """研究任务路径跨机器自愈（幂等）。

    打包或迁移后 research_run 的 payload 仍可能保留制作机器上的绝对路径。当路径在本机不存在时，
    按运行目录名称之后的相对片段重定位到当前数据目录；仅改写目标确实存在
    的条目，不存在的路径原样保留，便于暴露真实的数据缺口。
    """
    import re

    from pathlib import Path  # noqa: PLC0415
    from sqlalchemy import text

    base = Path(os.environ.get("PROJECT_ARCHIVE_DIR") or (Path(DATA_DIR) / "projects"))
    eng = get_engine()
    updates = []
    with eng.connect() as conn:
        try:
            rows = conn.execute(text("SELECT id, payload FROM research_run")).fetchall()
        except Exception:
            return
        for rid, raw in rows:
            try:
                state = json.loads(raw) if isinstance(raw, str) else None
            except (TypeError, ValueError):
                continue
            if not isinstance(state, dict):
                continue
            rel = state.get("storage_relative_path")
            if not isinstance(rel, str) or not rel:
                continue
            root = (base / rel).resolve()
            folder = Path(rel).name

            def fix(value, _root=root, _folder=folder):
                if not isinstance(value, str) or not value:
                    return value
                if not re.match(r"^(?:[A-Za-z]:[\\/]|\\\\)", value):
                    return value
                try:
                    if os.path.exists(value):
                        return value
                except OSError:
                    return value
                norm = value.replace("/", "\\")
                idx = norm.rfind(_folder + "\\")
                if idx < 0:
                    return value
                candidate = _root
                for seg in [s for s in norm[idx + len(_folder) + 1:].split("\\") if s]:
                    candidate = candidate / seg
                return str(candidate) if candidate.exists() else value

            def walk(node):
                if isinstance(node, dict):
                    # results 与不可变快照逐键比对，不能改写其中路径。
                    return {key: (item if key == "results" else walk(item)) for key, item in node.items()}
                if isinstance(node, list):
                    return [walk(item) for item in node]
                return fix(node)

            moved = walk(state)
            if moved != state:
                updates.append((rid, json.dumps(moved, ensure_ascii=False)))
    if not updates:
        return
    with eng.begin() as conn:
        for rid, payload in updates:
            conn.execute(text("UPDATE research_run SET payload = :p WHERE id = :i"), {"p": payload, "i": rid})


def _ensure_default_projects() -> None:
    """Create empty workspaces for operations and optional simulation."""
    session = get_session()
    try:
        demo = session.query(Project).filter(Project.name == DEMO_PROJECT_NAME).first()
        if demo is None:
            demo = Project(name=DEMO_PROJECT_NAME, description="系统内置样例数据空间，与正式企划项目完全隔离", is_demo=True)
            session.add(demo)
        merch = session.query(Project).filter(Project.name == MERCH_PROJECT_NAME).first()
        if merch is None:
            merch = Project(name=MERCH_PROJECT_NAME, description="导入企业数据或接入采集服务后开始研究", is_demo=False)
            session.add(merch)
        session.commit()
        if AppState.get(session, "active_project_id", "") == "":
            session.refresh(merch)
            AppState.set(session, "active_project_id", str(merch.id))
    finally:
        session.close()


def _migrate_legacy_datasets() -> None:
    """Isolate unassigned legacy data until an operator moves it to a project."""
    session = get_session()
    try:
        orphan = session.query(Dataset).filter(Dataset.project_id.is_(None)).all()
        if not orphan:
            return
        demo = session.query(Project).filter(Project.is_demo.is_(True)).first()
        if demo is None:
            return
        for ds in orphan:
            ds.project_id, ds.is_active = demo.id, False
        # 历史分析/机会记录（项目隔离机制上线前的产物）统一归入演示项目，避免混入正式项目
        for model, rel in ((ConsumerAnalysis, "consumer_analysis"), (Opportunity, "opportunity")):
            try:
                orph_rows = session.query(model).filter(model.project_id.is_(None)).all()
                for r in orph_rows:
                    r.project_id = demo.id
            except Exception:
                pass  # 表或列不存在时跳过（迁移期）
        session.commit()
    finally:
        session.close()


def save_profile(data: dict, project_id: Optional[int] = None) -> CompanyProfile:
    """创建或更新企业需求档案（每企划项目一条，互不混用）。

    project_id 缺省取当前激活项目；无当前项目时回退全局单条（兼容旧调用）。
    """
    from mvp.services import project as project_svc
    if project_id is None:
        project_id = project_svc.get_active_project_id()
    session = get_session()
    try:
        q = session.query(CompanyProfile)
        if project_id is not None:
            q = q.filter(CompanyProfile.project_id == project_id)
        profile = q.order_by(CompanyProfile.id.desc()).first()
        if profile is None:
            profile = CompanyProfile(project_id=project_id)
            session.add(profile)
        profile.company_name = data.get("company_name", "")
        profile.industry = data.get("industry", "")
        profile.main_products = data.get("main_products", "")
        profile.target_market = data.get("target_market", "")
        profile.target_consumers = data.get("target_consumers", "")
        profile.budget = data.get("budget", "")
        profile.supply_chain = data.get("supply_chain", "")
        profile.channels = data.get("channels", "")
        profile.constraints = data.get("constraints", "")
        profile.info_gaps = json.dumps(data.get("info_gaps", []), ensure_ascii=False)
        session.commit()
        session.refresh(profile)
        return profile
    finally:
        session.close()


def get_profile(project_id: Optional[int] = None) -> Optional[CompanyProfile]:
    """当前项目企业档案；project_id 缺省取当前激活项目。"""
    from mvp.services import project as project_svc
    if project_id is None:
        project_id = project_svc.get_active_project_id()
    session = get_session()
    try:
        q = session.query(CompanyProfile)
        if project_id is not None:
            q = q.filter(CompanyProfile.project_id == project_id)
        return q.order_by(CompanyProfile.id.desc()).first()
    finally:
        session.close()


def add_dataset(**kwargs) -> Dataset:
    session = get_session()
    try:
        ds = Dataset(**kwargs)
        session.add(ds)
        session.commit()
        session.refresh(ds)
        return ds
    finally:
        session.close()


def get_dataset(dataset_id: int) -> Optional[Dataset]:
    session = get_session()
    try:
        return session.query(Dataset).filter(Dataset.id == dataset_id).first()
    finally:
        session.close()


def list_datasets(dataset_type: Optional[str] = None, project_id: Optional[int] = None, active_only: bool = False) -> list:
    session = get_session()
    try:
        q = session.query(Dataset).order_by(Dataset.id.desc())
        if dataset_type:
            q = q.filter(Dataset.dataset_type == dataset_type)
        if project_id is not None:
            q = q.filter(Dataset.project_id == project_id)
        if active_only:
            q = q.filter(Dataset.is_active.is_(True))
        return [d.to_dict() for d in q.all()]
    finally:
        session.close()


def update_dataset(dataset_id: int, **kwargs) -> Optional[Dataset]:
    session = get_session()
    try:
        ds = session.query(Dataset).filter(Dataset.id == dataset_id).first()
        if ds is None:
            return None
        for k, v in kwargs.items():
            setattr(ds, k, v)
        session.commit()
        session.refresh(ds)
        return ds
    finally:
        session.close()


def add_cleaning_report(**kwargs) -> CleaningReport:
    session = get_session()
    try:
        r = CleaningReport(**kwargs)
        session.add(r)
        session.commit()
        session.refresh(r)
        return r
    finally:
        session.close()


def get_latest_cleaning_report(dataset_id: int) -> Optional[CleaningReport]:
    session = get_session()
    try:
        return (
            session.query(CleaningReport)
            .filter(CleaningReport.dataset_id == dataset_id)
            .order_by(CleaningReport.id.desc())
            .first()
        )
    finally:
        session.close()


def add_consumer_analysis(**kwargs) -> ConsumerAnalysis:
    session = get_session()
    try:
        r = ConsumerAnalysis(**kwargs)
        session.add(r)
        session.commit()
        session.refresh(r)
        return r
    finally:
        session.close()


def get_latest_consumer_analysis(project_id: Optional[int] = None) -> Optional[ConsumerAnalysis]:
    session = get_session()
    try:
        q = session.query(ConsumerAnalysis).order_by(ConsumerAnalysis.id.desc())
        if project_id is not None:
            q = q.filter(ConsumerAnalysis.project_id == project_id)
        return q.first()
    finally:
        session.close()


def add_opportunity(**kwargs) -> Opportunity:
    session = get_session()
    try:
        r = Opportunity(**kwargs)
        session.add(r)
        session.commit()
        session.refresh(r)
        return r
    finally:
        session.close()


def list_opportunities(project_id: Optional[int] = None, status: Optional[str] = None) -> list:
    session = get_session()
    try:
        q = session.query(Opportunity).order_by(Opportunity.id.desc())
        if project_id is not None:
            q = q.filter(Opportunity.project_id == project_id)
        if status is not None:
            q = q.filter(Opportunity.status == status)
        return [o.to_dict() for o in q.all()]
    finally:
        session.close()


def get_opportunity(opportunity_id: int) -> Optional[Opportunity]:
    session = get_session()
    try:
        return session.query(Opportunity).filter(Opportunity.id == opportunity_id).first()
    finally:
        session.close()


def update_opportunity(opportunity_id: int, **kwargs) -> Optional[Opportunity]:
    session = get_session()
    try:
        o = session.query(Opportunity).filter(Opportunity.id == opportunity_id).first()
        if o is None:
            return None
        for k, v in kwargs.items():
            setattr(o, k, v)
        session.commit()
        session.refresh(o)
        return o
    finally:
        session.close()


def supersede_opportunities(project_id: Optional[int] = None, keep_status: str = "open", new_status: str = "superseded") -> int:
    """把项目下旧 open 候选标记为 superseded（新分析结果生成前归档旧批次）。返回更新条数。"""
    session = get_session()
    try:
        q = session.query(Opportunity).filter(Opportunity.status == keep_status)
        if project_id is not None:
            q = q.filter(Opportunity.project_id == project_id)
        rows = q.all()
        n = 0
        for o in rows:
            o.status = new_status
            n += 1
        session.commit()
        return n
    finally:
        session.close()


def add_execution_log(node_id: str, node_name: str, status: str, message: str = "", detail: str = "") -> ExecutionLog:
    session = get_session()
    try:
        r = ExecutionLog(node_id=node_id, node_name=node_name, status=status, message=message, detail=detail)
        session.add(r)
        session.commit()
        session.refresh(r)
        return r
    finally:
        session.close()


def list_execution_logs(limit: int = 100) -> list:
    session = get_session()
    try:
        return [
            r.to_dict()
            for r in session.query(ExecutionLog).order_by(ExecutionLog.id.desc()).limit(limit).all()
        ]
    finally:
        session.close()


# ───────────────────────── 企划项目 / 数据空间 ─────────────────────────

def add_project(name: str, description: str = "", is_demo: bool = False) -> Project:
    session = get_session()
    try:
        exists = session.query(Project).filter(Project.name == name).first()
        if exists:
            return exists
        p = Project(name=name, description=description, is_demo=is_demo)
        session.add(p)
        session.commit()
        session.refresh(p)
        return p
    finally:
        session.close()


def list_projects() -> list:
    session = get_session()
    try:
        projects = session.query(Project).order_by(Project.is_demo.desc(), Project.id.asc()).all()
        out = []
        for p in projects:
            d = p.to_dict()
            d["dataset_counts"] = {}
            for t in ("sales", "cost", "inventory", "reviews"):
                d["dataset_counts"][t] = (
                    session.query(Dataset)
                    .filter(Dataset.project_id == p.id, Dataset.is_active.is_(True), Dataset.dataset_type == t)
                    .count()
                )
            d["dataset_counts"]["market"] = market_dataset_count(p.id)
            out.append(d)
        return out
    finally:
        session.close()


def get_project(project_id: int) -> Optional[Project]:
    session = get_session()
    try:
        return session.query(Project).filter(Project.id == project_id).first()
    finally:
        session.close()


def get_active_project_id() -> Optional[int]:
    session = get_session()
    try:
        v = AppState.get(session, "active_project_id", "")
        return int(v) if v.isdigit() else None
    finally:
        session.close()


def set_active_project_id(project_id: int) -> None:
    session = get_session()
    try:
        AppState.set(session, "active_project_id", str(project_id))
    finally:
        session.close()


def get_active_project() -> Optional[Project]:
    pid = get_active_project_id()
    return get_project(pid) if pid is not None else None


def move_dataset(dataset_id: int, project_id: int) -> Optional[Dataset]:
    return update_dataset(dataset_id, project_id=project_id)


def set_dataset_active(dataset_id: int, is_active: bool) -> Optional[Dataset]:
    return update_dataset(dataset_id, is_active=bool(is_active))


def delete_dataset(dataset_id: int) -> bool:
    """删除数据集记录及其文件（含清洗报告、关联日志保留以便审计）。"""
    session = get_session()
    try:
        ds = session.query(Dataset).filter(Dataset.id == dataset_id).first()
        if ds is None:
            return False
        fpath = ds.file_path
        session.query(CleaningReport).filter(CleaningReport.dataset_id == dataset_id).delete()
        session.delete(ds)
        session.commit()
        if fpath and os.path.exists(fpath):
            try:
                os.remove(fpath)
            except OSError:
                pass
        return True
    finally:
        session.close()


def _migrate_legacy_profiles() -> None:
    """Attach legacy profiles to the demo workspace and initialize an empty profile."""
    session = get_session()
    try:
        demo = session.query(Project).filter(Project.is_demo.is_(True)).first()
        merch = session.query(Project).filter(Project.name == MERCH_PROJECT_NAME).first()
        if demo is None or merch is None:
            return
        legacy = session.query(CompanyProfile).filter(CompanyProfile.project_id.is_(None)).all()
        for pr in legacy:
            pr.project_id = demo.id
        exist = session.query(CompanyProfile).filter(CompanyProfile.project_id == merch.id).first()
        if exist is None:
            cp = CompanyProfile(
                project_id=merch.id,
                company_name="",
                industry="",
                main_products="",
                target_market="",
                target_consumers="",
                budget="",
                supply_chain="",
                channels="",
                constraints="",
                info_gaps="[]",
            )
            session.add(cp)
        session.commit()
    finally:
        session.close()


# ───────────────────────── 市场数据（V1） ─────────────────────────

def add_market_dataset(**kwargs) -> MarketDataset:
    session = get_session()
    try:
        row = MarketDataset(**kwargs)
        session.add(row)
        session.commit()
        session.refresh(row)
        return row
    finally:
        session.close()


def get_market_dataset(dataset_id: int) -> Optional[MarketDataset]:
    session = get_session()
    try:
        return session.query(MarketDataset).filter(MarketDataset.id == dataset_id).first()
    finally:
        session.close()


def list_market_datasets(project_id: Optional[int] = None, status: Optional[str] = None) -> list:
    session = get_session()
    try:
        q = session.query(MarketDataset).order_by(MarketDataset.id.desc())
        if project_id is not None:
            q = q.filter(MarketDataset.project_id == project_id)
        if status is not None:
            q = q.filter(MarketDataset.status == status)
        return [d.to_dict() for d in q.all()]
    finally:
        session.close()


def update_market_dataset(dataset_id: int, **kwargs) -> Optional[MarketDataset]:
    session = get_session()
    try:
        row = session.query(MarketDataset).filter(MarketDataset.id == dataset_id).first()
        if row is None:
            return None
        for k, v in kwargs.items():
            setattr(row, k, v)
        session.commit()
        session.refresh(row)
        return row
    finally:
        session.close()


def delete_market_dataset(dataset_id: int) -> bool:
    """删除市场数据集：级联删除商品/趋势明细，保留原始文件路径返回调用方清理。"""
    session = get_session()
    try:
        row = session.query(MarketDataset).filter(MarketDataset.id == dataset_id).first()
        if row is None:
            return False
        fpath = row.source_file
        session.query(MarketProduct).filter(MarketProduct.dataset_id == dataset_id).delete()
        session.query(MarketDailyTrend).filter(MarketDailyTrend.dataset_id == dataset_id).delete()
        session.delete(row)
        session.commit()
        return True
    finally:
        session.close()


def add_market_products(rows: list) -> int:
    session = get_session()
    try:
        for r in rows:
            session.add(MarketProduct(**r))
        session.commit()
        return len(rows)
    finally:
        session.close()


def add_market_trends(rows: list) -> int:
    session = get_session()
    try:
        for r in rows:
            session.add(MarketDailyTrend(**r))
        session.commit()
        return len(rows)
    finally:
        session.close()


def list_market_products(dataset_id: Optional[int] = None, project_id: Optional[int] = None, limit: int = 1000) -> list:
    session = get_session()
    try:
        q = session.query(MarketProduct)
        if dataset_id is not None:
            q = q.filter(MarketProduct.dataset_id == dataset_id)
        if project_id is not None:
            q = q.filter(MarketProduct.project_id == project_id)
        return [r.to_dict() for r in q.order_by(MarketProduct.id.asc()).limit(limit).all()]
    finally:
        session.close()


def list_market_trends(dataset_id: Optional[int] = None, project_id: Optional[int] = None, limit: int = 5000) -> list:
    session = get_session()
    try:
        q = session.query(MarketDailyTrend)
        if dataset_id is not None:
            q = q.filter(MarketDailyTrend.dataset_id == dataset_id)
        if project_id is not None:
            q = q.filter(MarketDailyTrend.project_id == project_id)
        return [r.to_dict() for r in q.order_by(MarketDailyTrend.date.asc()).limit(limit).all()]
    finally:
        session.close()


def latest_active_market_dataset(project_id: Optional[int] = None) -> Optional[MarketDataset]:
    """当前项目最近一条 ready/warning 市场数据集（分析默认来源）。"""
    pid = project_id if project_id is not None else get_active_project_id()
    session = get_session()
    try:
        q = (
            session.query(MarketDataset)
            .filter(MarketDataset.status.in_(["ready", "warning"]))
            .order_by(MarketDataset.id.desc())
        )
        if pid is not None:
            q = q.filter(MarketDataset.project_id == pid)
        return q.first()
    finally:
        session.close()


def market_dataset_count(project_id: Optional[int] = None) -> int:
    session = get_session()
    try:
        q = session.query(MarketDataset)
        if project_id is not None:
            q = q.filter(MarketDataset.project_id == project_id)
        return int(q.count())
    finally:
        session.close()


def market_product_count(project_id: Optional[int] = None) -> int:
    """当前项目市场商品总记录数（含所有数据集状态）。"""
    session = get_session()
    try:
        q = session.query(MarketProduct)
        if project_id is not None:
            q = q.filter(MarketProduct.project_id == project_id)
        return int(q.count())
    finally:
        session.close()
