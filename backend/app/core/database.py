"""平台唯一数据库连接池、Session 工厂、事务边界与 ORM Base 定义。"""
from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings


class Base(DeclarativeBase):
    """全平台唯一的 SQLAlchemy 2.x ORM 基类。"""


def build_engine(database_url: str | None = None):
    """创建配置好连接池参数的数据库引擎。"""
    url = database_url or settings.DATABASE_URL
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
        pool_recycle=settings.DB_POOL_RECYCLE,
    )


engine = build_engine()

SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


def get_db() -> Generator[Session, None, None]:
    """FastAPI 请求级数据库会话依赖。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def transaction_scope(db: Session) -> Generator[Session, None, None]:
    """显式事务边界上下文：正常退出自动 commit，异常自动 rollback。"""
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise


def check_database_ready(db: Session) -> bool:
    """执行轻量探活 SQL 验证数据库连通性。"""
    db.execute(text("SELECT 1"))
    return True
