from datetime import datetime
from decimal import Decimal
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.core.database import Base


# 兼容 MySQL BIGINT 与 SQLite 测试主键自增
PKType = BigInteger().with_variant(Integer, "sqlite")


class Product(Base):
    """商品基础信息表（aiv_products）。"""

    __tablename__ = "aiv_products"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    client_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_clients.id", ondelete="SET NULL"), nullable=True, index=True
    )
    sku: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(64), default="通用电商", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    brand_guidelines: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )



    assets: Mapped[list["ProductAsset"]] = relationship(
        back_populates="product",
        cascade="all, delete-orphan",
        order_by="ProductAsset.sort_order",
    )
    tasks: Mapped[list["VideoTask"]] = relationship(back_populates="product")


class ProductAsset(Base):
    """商品参考图资产表（最多支持 14 图融合锁品）。"""

    __tablename__ = "aiv_product_assets"
    __table_args__ = (
        Index("idx_asset_product_sort", "product_id", "sort_order"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("aiv_products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # 角色：main(主图), angle(多角度), logo(Logo/包装特写), detail(材质细节), model(模特), scene(场景参考)
    asset_role: Mapped[str] = mapped_column(String(32), default="main", nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    local_path: Mapped[str] = mapped_column(String(512), nullable=False)
    cloud_uri: Mapped[str | None] = mapped_column(String(512), nullable=True)
    gemini_file_uri: Mapped[str | None] = mapped_column(String(512), nullable=True)
    gemini_file_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    file_md5: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    width: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    height: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    product: Mapped["Product"] = relationship(back_populates="assets")


class VideoTemplate(Base):
    """电商分镜模板表（固定前缀利于 Day 2 Implicit Caching）。"""

    __tablename__ = "aiv_video_templates"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    platform: Mapped[str] = mapped_column(String(32), default="douyin", nullable=False)  # douyin / tiktok / universal
    description: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    default_shot_count: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    default_render_strategy: Mapped[str] = mapped_column(String(32), default="hybrid", nullable=False)
    subtitle_style_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)


class BatchJob(Base):
    """批量生产批次表（含预算熔断器）。"""

    __tablename__ = "aiv_batch_jobs"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    batch_name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), default="single", nullable=False)  # single / csv_import
    platform: Mapped[str] = mapped_column(String(32), default="douyin", nullable=False)  # douyin / tiktok
    billing_tier: Mapped[str] = mapped_column(String(32), default="batch", nullable=False)  # batch / standard
    resolution: Mapped[str] = mapped_column(String(16), default="720p", nullable=False)  # 720p / 1080p / 4k
    aspect_ratio: Mapped[str] = mapped_column(String(16), default="9:16", nullable=False)  # 9:16 / 16:9 / 1:1
    render_strategy: Mapped[str] = mapped_column(String(32), default="hybrid", nullable=False)  # hybrid / all_ai
    require_frame_review: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    budget_cap_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4), default=Decimal("10.0000"), nullable=False)
    estimated_cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4), default=Decimal("0.0000"), nullable=False)
    actual_cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4), default=Decimal("0.0000"), nullable=False)
    total_tasks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completed_tasks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_tasks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # 状态：RUNNING / PAUSED_BUDGET / COMPLETED / PARTIAL_FAILED
    status: Mapped[str] = mapped_column(String(32), default="RUNNING", nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )



    tasks: Mapped[list["VideoTask"]] = relationship(back_populates="batch_job")


class VideoTask(Base):
    """单条视频任务表（兼作 MySQL 持久化任务队列）。"""

    __tablename__ = "aiv_video_tasks"
    __table_args__ = (
        Index("idx_task_queue_poll", "status", "priority", "created_at"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    batch_job_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_batch_jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("aiv_products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    template_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_video_templates.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    platform: Mapped[str] = mapped_column(String(32), default="douyin", nullable=False)
    language: Mapped[str] = mapped_column(String(16), default="zh-CN", nullable=False)
    aspect_ratio: Mapped[str] = mapped_column(String(16), default="9:16", nullable=False)
    resolution: Mapped[str] = mapped_column(String(16), default="720p", nullable=False)
    billing_tier: Mapped[str] = mapped_column(String(32), default="batch", nullable=False)
    render_strategy: Mapped[str] = mapped_column(String(32), default="hybrid", nullable=False)
    require_frame_review: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    input_mode: Mapped[str] = mapped_column(String(32), default="auto_script", nullable=False)  # auto_script / custom_script
    task_mode: Mapped[str] = mapped_column(String(32), default="standard_ecom", nullable=False)  # standard_ecom / drama_story
    story_premise: Mapped[str] = mapped_column(Text, default="", nullable=False)
    tts_engine: Mapped[str] = mapped_column(String(32), default="gemini_tts", nullable=False)  # gemini_tts / edge_tts
    bgm_mode: Mapped[str] = mapped_column(String(32), default="mood_auto", nullable=False)  # mood_auto / single_track / none
    require_casting_review: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    user_script: Mapped[str] = mapped_column(Text, default="", nullable=False)
    voice_config_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    # 状态机：PENDING -> SCRIPTING -> KEYFRAME_GEN -> WAIT_REVIEW -> VIDEO_GEN -> POST_PROCESS -> COMPLETED / FAILED / CANCELLED
    status: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False, index=True)
    progress_pct: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    progress_message: Mapped[str] = mapped_column(String(255), default="排队等待中", nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    locked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    output_video_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    output_duration_sec: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    estimated_cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4), default=Decimal("0.0000"), nullable=False)
    actual_cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4), default=Decimal("0.0000"), nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )



    batch_job: Mapped["BatchJob | None"] = relationship(back_populates="tasks")
    product: Mapped["Product"] = relationship(back_populates="tasks")
    shots: Mapped[list["VideoShot"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="VideoShot.shot_index",
    )
    characters: Mapped[list["DramaCharacter"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="DramaCharacter.id",
    )
    locations: Mapped[list["DramaLocation"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="DramaLocation.id",
    )


class VideoShot(Base):
    """分镜明细表（首尾帧锁定、连续复用与单镜断点续传）。"""

    __tablename__ = "aiv_video_shots"
    __table_args__ = (
        Index("idx_shot_task_index", "task_id", "shot_index"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("aiv_video_tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    shot_index: Mapped[int] = mapped_column(Integer, nullable=False)
    act_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # 渲染模式：ai_video (Omni Flash 动态) / static_ken_burns (FFmpeg 省钱静态运镜)
    render_mode: Mapped[str] = mapped_column(String(32), default="static_ken_burns", nullable=False)
    duration_sec: Mapped[int] = mapped_column(Integer, default=4, nullable=False)
    ref_asset_ids_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    character_ids_json: Mapped[list | None] = mapped_column(JSON, default=list, nullable=True)
    location_id: Mapped[int | None] = mapped_column(PKType, nullable=True)
    include_product: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    bgm_mood: Mapped[str] = mapped_column(String(32), default="warm_daily", nullable=False)
    overlay_badge_text: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    use_native_omni_dialogue: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    shot_audio_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    shot_audio_duration_sec: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)

    scene_summary: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    first_frame_prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    last_frame_prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    camera_motion_prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    audio_sfx_prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    narration_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    reuse_prev_last_frame: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    first_frame_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    last_frame_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    first_frame_cloud_uri: Mapped[str | None] = mapped_column(String(512), nullable=True)
    last_frame_cloud_uri: Mapped[str | None] = mapped_column(String(512), nullable=True)
    clip_video_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    external_batch_job_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # 状态：PENDING / FRAME_READY / CLIP_READY / FAILED
    status: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4), default=Decimal("0.0000"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )



    task: Mapped["VideoTask"] = relationship(back_populates="shots")
    dialogues: Mapped[list["ShotDialogue"]] = relationship(
        back_populates="shot",
        cascade="all, delete-orphan",
        order_by="ShotDialogue.line_order",
    )


class DramaCharacter(Base):
    """剧情角色定妆与专属声线表（支持全局演员库跨商品复用）。"""

    __tablename__ = "aiv_drama_characters"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    task_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_video_tasks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    role_type: Mapped[str] = mapped_column(String(32), default="protagonist", nullable=False)  # protagonist / partner / supporting / narrator
    gender: Mapped[str] = mapped_column(String(16), default="female", nullable=False)  # male / female / neutral
    age_range: Mapped[str] = mapped_column(String(32), default="25-32岁", nullable=False)
    appearance_prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    portrait_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    voice_provider: Mapped[str] = mapped_column(String(32), default="gemini_tts", nullable=False)  # gemini_tts / edge_tts
    voice_id: Mapped[str] = mapped_column(String(64), default="Kore", nullable=False)
    voice_style_prompt: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    sample_audio_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    subtitle_color: Mapped[str] = mapped_column(String(16), default="#FFE500", nullable=False)
    is_reusable: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    task: Mapped["VideoTask | None"] = relationship(back_populates="characters")


class DramaLocation(Base):
    """剧情固定场景定景表（锁死卧室/客厅等反复出现场景）。"""

    __tablename__ = "aiv_drama_locations"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    task_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_video_tasks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    location_prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    reference_image_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    is_reusable: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    task: Mapped["VideoTask | None"] = relationship(back_populates="locations")


class ShotDialogue(Base):
    """分镜对白轴表（Audio-First 音画精准同步核心）。"""

    __tablename__ = "aiv_shot_dialogues"
    __table_args__ = (
        Index("idx_dialogue_shot_order", "shot_id", "line_order"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    shot_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("aiv_video_shots.id", ondelete="CASCADE"), nullable=False, index=True
    )
    line_order: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    character_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_drama_characters.id", ondelete="SET NULL"), nullable=True
    )
    speaker_name: Mapped[str] = mapped_column(String(64), default="旁白", nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    emotion_tag: Mapped[str] = mapped_column(String(128), default="自然生动", nullable=False)
    audio_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    audio_duration_sec: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    start_offset_sec: Mapped[Decimal] = mapped_column(Numeric(6, 2), default=Decimal("0.00"), nullable=False)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 6), default=Decimal("0.000000"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    shot: Mapped["VideoShot"] = relationship(back_populates="dialogues")


class BgmTrack(Base):
    """免版权情绪背景音乐库表（支持本地上传 + Lyria 3.5 一次生成永久复用）。"""

    __tablename__ = "aiv_bgm_tracks"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # 情绪：tense_comedy / quirky_twist / tech_upbeat / romantic_sweet / warm_daily
    mood_tag: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), default="builtin", nullable=False)  # builtin / user_upload / lyria_ai
    prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    file_path: Mapped[str] = mapped_column(String(512), nullable=False)
    duration_sec: Mapped[Decimal] = mapped_column(Numeric(6, 2), default=Decimal("30.00"), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)


class AgentRun(Base):
    """Skill-Driven Video Agent 执行轨迹与交付前 QA 质检审计表。"""

    __tablename__ = "aiv_agent_runs"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    user_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    selected_skill: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    skill_mode: Mapped[str] = mapped_column(String(32), default="drama_story", nullable=False)
    product_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_products.id", ondelete="SET NULL"), nullable=True
    )
    task_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_video_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(32), default="RUNNING", nullable=False)  # PLANNED / WAITING_CONFIRM / RENDERING / RUNNING / COMPLETED / FAILED
    current_stage: Mapped[str] = mapped_column(String(48), default="init", nullable=False)
    plan_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    consistency_audit_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    steps_trace_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    messages_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    pending_questions_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    qa_report_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )




class ApiUsageLog(Base):
    """API 调用与费用审计表（支撑费用看板与预算熔断）。"""

    __tablename__ = "aiv_api_usage_logs"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    task_id: Mapped[int | None] = mapped_column(PKType, index=True, nullable=True)
    shot_id: Mapped[int | None] = mapped_column(PKType, nullable=True)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)  # script / keyframe / video
    model_id: Mapped[str] = mapped_column(String(64), nullable=False)
    billing_tier: Mapped[str] = mapped_column(String(16), default="standard", nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 6), default=Decimal("0.000000"), nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    http_status: Mapped[int] = mapped_column(Integer, default=200, nullable=False)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)


class A2ATaskBinding(Base):
    """Google A2A 协议任务映射表：将外部 Agent（如 Grok Bot）的 taskId/contextId 映射至内部 VideoTask / AgentRun。"""

    __tablename__ = "aiv_a2a_tasks"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    a2a_task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    context_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    skill_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    caller_name: Mapped[str] = mapped_column(String(64), default="grok-bot", nullable=False)
    video_task_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_video_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    agent_run_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_agent_runs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    smart_edit_job_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_smart_edit_jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    push_webhook_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    push_token: Mapped[str | None] = mapped_column(String(256), nullable=True)
    last_notified_state: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    request_payload_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    history_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )




class SmartEditJob(Base):
    """素材智能剪辑与产品脚本包装任务表（基于 claude-video-editing 规范）。"""

    __tablename__ = "aiv_smart_edit_jobs"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    product_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    task_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_video_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_name: Mapped[str] = mapped_column(String(255), nullable=False)
    product_description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    brand_name: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    platform: Mapped[str] = mapped_column(String(32), default="douyin", nullable=False)  # douyin / tiktok / youtube
    aspect_ratio: Mapped[str] = mapped_column(String(16), default="9:16", nullable=False)  # 9:16 / 16:9 / 1:1
    resolution: Mapped[str] = mapped_column(String(16), default="1080p", nullable=False)  # 720p / 1080p
    audio_mode: Mapped[str] = mapped_column(String(32), default="auto", nullable=False)  # auto / keep_original / ai_voiceover
    tts_engine: Mapped[str] = mapped_column(String(32), default="auto", nullable=False)
    voice_name: Mapped[str] = mapped_column(String(64), default="zh-CN-XiaoxiaoNeural", nullable=False)
    visual_theme: Mapped[str] = mapped_column(String(32), default="claude_cyber", nullable=False)
    bgm_mode: Mapped[str] = mapped_column(String(32), default="mood_auto", nullable=False)
    bgm_track_id: Mapped[int | None] = mapped_column(PKType, nullable=True)
    enable_sfx: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    target_duration_sec: Mapped[int] = mapped_column(Integer, default=30, nullable=False)

    source_videos_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    srt_rel_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    logo_rel_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    product_image_rel_paths_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)

    analysis_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    script_plan_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    # 状态：ANALYZING / SCRIPT_READY / RENDERING / COMPLETED / FAILED
    status: Mapped[str] = mapped_column(String(32), default="ANALYZING", nullable=False, index=True)
    progress_pct: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    progress_message: Mapped[str] = mapped_column(String(255), default="准备解析导入视频...", nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    source_total_duration_sec: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    rough_cut_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    output_video_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    output_duration_sec: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    deliverables_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    qc_report_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ClientProfile(Base):
    """出海客户档案与知识库绑定表（1 客户 = 1 独立知识库，严禁跨客户串台）。"""

    __tablename__ = "aiv_clients"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    brand_name: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    # 类目：general / beauty_personal_care / supplements / baby_maternity / apparel / electronics
    product_category: Mapped[str] = mapped_column(String(64), default="general", nullable=False)
    target_markets_json: Mapped[list] = mapped_column(JSON, default=lambda: ["US"], nullable=False)
    default_languages_json: Mapped[list] = mapped_column(JSON, default=lambda: ["en-US"], nullable=False)
    # 知识库引擎：builtin_mysql（零 Docker 即开即用）/ weknora（无头对接 Tencent WeKnora）
    kb_provider: Mapped[str] = mapped_column(String(32), default="builtin_mysql", nullable=False)
    weknora_kb_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    weknora_base_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    weknora_api_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    compliance_rules_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    brand_style_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )

    stores: Mapped[list["ClientStore"]] = relationship(
        back_populates="client",
        cascade="all, delete-orphan",
        order_by="ClientStore.id",
    )


class ClientStore(Base):
    """出海客户名下多店铺防关联档案表（支持单客户多 TK 店 + 多亚马逊店物理/逻辑隔离）。"""

    __tablename__ = "aiv_stores"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("aiv_clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    store_name: Mapped[str] = mapped_column(String(128), nullable=False)
    platform: Mapped[str] = mapped_column(String(32), default="tiktok_us", nullable=False)  # tiktok_us / amazon_us / tiktok_global
    region: Mapped[str] = mapped_column(String(16), default="US", nullable=False)
    proxy_profile_tag: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    daily_post_limit: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    client: Mapped["ClientProfile"] = relationship(back_populates="stores")


class ClientKbDoc(Base):
    """客户知识库文档与全局共享美区风控政策库文档表（client_id 为 NULL 表示全局共享风控库）。"""

    __tablename__ = "aiv_client_kb_docs"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    client_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_clients.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # 分类：us_tk_policy / product_truth / brand_compliance / market_research / ad_creative_feedback
    category: Mapped[str] = mapped_column(String(48), default="product_truth", nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    content_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), default="manual_note", nullable=False)
    weknora_doc_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tags_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    is_shared: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )


class UserAccount(Base):
    """统一登录账号表（支持内部代运营管理员与客户独立隔离账号，一套登录态访问全部工作台与知识库）。"""

    __tablename__ = "aiv_users"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="client_user", nullable=False)  # admin / client_user
    client_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_clients.id", ondelete="SET NULL"), nullable=True, index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)


class EdgeNode(Base):
    """客户 Mac mini 轻量边端执行节点表（与客户一一物理绑定，零平台源码部署）。"""

    __tablename__ = "aiv_edge_nodes"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    machine_id: Mapped[str] = mapped_column(String(96), unique=True, nullable=False, index=True)
    client_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("aiv_clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    node_name: Mapped[str] = mapped_column(String(128), default="客户 Mac mini 节点", nullable=False)
    hw_model: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    # 状态：online / offline / revoked
    status: Mapped[str] = mapped_column(String(32), default="offline", nullable=False, index=True)
    revoked_reason: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    # 能力标签：render_video / gflow / hyperframes / store_publish / local_vault
    capabilities_json: Mapped[list] = mapped_column(
        JSON, default=lambda: ["render_video", "store_publish", "local_vault"], nullable=False
    )
    # 存储策略：local_only（私有素材/成片仅留客户Mac mini硬盘）/ sync_preview（同步回传预览成片到中心平台）
    local_storage_policy: Mapped[str] = mapped_column(String(32), default="local_only", nullable=False)
    vault_root_hint: Mapped[str] = mapped_column(String(255), default="~/AIVF_ClientVault", nullable=False)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )


class EdgeJob(Base):
    """按 client_id 严格隔离的 Mac mini 边端执行任务队列（本地渲染 / 防关联发帖 / 私有存储）。"""

    __tablename__ = "aiv_edge_jobs"
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

    id: Mapped[int] = mapped_column(PKType, primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("aiv_clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    node_machine_id: Mapped[str | None] = mapped_column(String(96), nullable=True, index=True)
    # 任务类型：render_video（本地算力渲染）/ store_publish（多店铺防关联发布）/ local_vault_archive（本机私有归档）
    job_type: Mapped[str] = mapped_column(String(32), default="render_video", nullable=False, index=True)
    video_task_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_video_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    store_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("aiv_stores.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    # 状态：PENDING / CLAIMED / RUNNING / COMPLETED / FAILED / CANCELED
    status: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False, index=True)
    progress_pct: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    progress_message: Mapped[str] = mapped_column(String(255), default="等待客户 Mac mini 轻节点认领...", nullable=False)
    local_output_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    local_output_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    preview_video_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    publish_receipt_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )
