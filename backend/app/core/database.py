from collections.abc import AsyncGenerator
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        settings = get_settings()
        url = settings.async_database_url
        kwargs: dict = {"echo": False, "future": True}
        if url.startswith("mysql+"):
            kwargs.update(
                pool_pre_ping=True,
                pool_recycle=3600,
                pool_size=10,
                max_overflow=20,
            )
        _engine = create_async_engine(url, **kwargs)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return _session_factory


def reset_engine() -> None:
    """仅供测试重置连接池使用。"""
    global _engine, _session_factory
    _engine = None
    _session_factory = None


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    factory = get_session_factory()
    async with factory() as session:
        yield session


async def init_db() -> None:
    """启动时按需自动建表，并为既有表幂等增量补齐剧情视频所需字段。"""
    from sqlalchemy import inspect, text
    from app.models import entities  # noqa: F401

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

        # 幂等补齐增量列（兼容已有 MySQL 库数据不丢失）
        def _upgrade_columns(sync_conn):
            insp = inspect(sync_conn)
            task_cols = {c["name"] for c in insp.get_columns("aiv_video_tasks")}
            task_alters = [
                ("task_mode", "VARCHAR(32) NOT NULL DEFAULT 'standard_ecom'"),
                ("story_premise", "TEXT"),
                ("tts_engine", "VARCHAR(32) NOT NULL DEFAULT 'gemini_tts'"),
                ("bgm_mode", "VARCHAR(32) NOT NULL DEFAULT 'mood_auto'"),
                ("require_casting_review", "BOOLEAN NOT NULL DEFAULT 1"),
            ]
            for col_name, col_ddl in task_alters:
                if col_name not in task_cols:
                    sync_conn.execute(text(f"ALTER TABLE aiv_video_tasks ADD COLUMN {col_name} {col_ddl}"))

            shot_cols = {c["name"] for c in insp.get_columns("aiv_video_shots")}
            shot_alters = [
                ("act_number", "INTEGER NOT NULL DEFAULT 1"),
                ("character_ids_json", "JSON"),
                ("location_id", "BIGINT NULL"),
                ("include_product", "BOOLEAN NOT NULL DEFAULT 1"),
                ("bgm_mood", "VARCHAR(32) NOT NULL DEFAULT 'warm_daily'"),
                ("overlay_badge_text", "VARCHAR(255) NOT NULL DEFAULT ''"),
                ("use_native_omni_dialogue", "BOOLEAN NOT NULL DEFAULT 0"),
                ("shot_audio_path", "VARCHAR(512) NULL"),
                ("shot_audio_duration_sec", "NUMERIC(6,2) NULL"),
            ]
            for col_name, col_ddl in shot_alters:
                if col_name not in shot_cols:
                    sync_conn.execute(text(f"ALTER TABLE aiv_video_shots ADD COLUMN {col_name} {col_ddl}"))

            if "aiv_agent_runs" in insp.get_table_names():
                run_cols = {c["name"] for c in insp.get_columns("aiv_agent_runs")}
                run_alters = [
                    ("current_stage", "VARCHAR(48) NOT NULL DEFAULT 'init'"),
                    ("messages_json", "JSON"),
                    ("pending_questions_json", "JSON"),
                ]
                for col_name, col_ddl in run_alters:
                    if col_name not in run_cols:
                        sync_conn.execute(text(f"ALTER TABLE aiv_agent_runs ADD COLUMN {col_name} {col_ddl}"))

            if "aiv_a2a_tasks" in insp.get_table_names():
                a2a_cols = {c["name"] for c in insp.get_columns("aiv_a2a_tasks")}
                if "smart_edit_job_id" not in a2a_cols:
                    sync_conn.execute(text("ALTER TABLE aiv_a2a_tasks ADD COLUMN smart_edit_job_id BIGINT NULL"))

            if "aiv_products" in insp.get_table_names():
                prod_cols = {c["name"] for c in insp.get_columns("aiv_products")}
                if "client_id" not in prod_cols:
                    sync_conn.execute(text("ALTER TABLE aiv_products ADD COLUMN client_id BIGINT NULL"))

        await conn.run_sync(_upgrade_columns)
