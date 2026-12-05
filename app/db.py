"""数据库连接与 Session。连接串来自 DATABASE_URL，池参数按私有化部署的默认口径给。"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import MetaData, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


_engine = None
_session_factory = None


def get_engine():
    """惰性建引擎：测试会先改环境变量再导入，避免 import 期定死连接串。"""
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_engine(
            settings.database_url,
            pool_size=5,
            max_overflow=5,
            pool_pre_ping=True,
            pool_recycle=1800,
            future=True,
        )

        @event.listens_for(_engine, "connect")
        def _set_timeouts(dbapi_conn, _record):  # pragma: no cover - 由集成测试间接覆盖
            # 单条语句超时，防止导入/列表接口被慢查询拖死整个工作台
            with dbapi_conn.cursor() as cur:
                cur.execute(f"SET statement_timeout = {int(get_settings().statement_timeout_ms)}")
                cur.execute("SET lock_timeout = 5000")

    return _engine


def get_session_factory():
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False, future=True)
    return _session_factory


def get_session() -> Iterator[Session]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def ping(session: Session) -> bool:
    return session.execute(text("SELECT 1")).scalar_one() == 1
