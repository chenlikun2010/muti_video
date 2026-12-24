from functools import lru_cache
from pathlib import Path
from urllib.parse import quote_plus
from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT_DIR = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """系统全局配置，优先读取项目根目录 .env 文件。"""

    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # MySQL 数据库连接（默认使用用户自有 MySQL 连接）
    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3306
    mysql_user: str = "root"
    mysql_password: str = ""
    mysql_database: str = "ai_video_factory"
    database_url: str | None = None
    auto_create_tables: bool = True

    # 媒体引擎路由优先级：
    # - minimax_only ：仅使用 MiniMax 海螺（图片 + 视频 + 语音 + 配乐），不调 Google（谷歌无额度时推荐）
    # - minimax_first：优先 MiniMax 海螺，额度不足/失败自动回退 Google
    # - gemini_only  ：仅使用 Google Gemini
    media_provider_priority: str = "minimax_only"
    # 全站三大工作台（/agent、/drama、/create）默认视频生成模型与配音引擎（通过 .env 一行切换）：
    # - 谷歌暂无额度时：DEFAULT_VIDEO_PROVIDER=minimax_only, DEFAULT_TTS_ENGINE=minimax_tts
    # - 谷歌恢复额度后：DEFAULT_VIDEO_PROVIDER=gemini_omni（原生人声 0ms 对口型）
    default_video_provider: str = "minimax_only"
    default_tts_engine: str = "minimax_tts"
    minimax_api_key: str = ""
    minimax_api_base: str = "https://api.minimaxi.com"
    minimax_image_model: str = "MiniMax-H3-Image"
    minimax_image_edit_model: str = "MiniMax-H3-Image"
    minimax_video_model: str = "MiniMax-Hailuo-2.3"
    minimax_fl2v_video_model: str = "MiniMax-Hailuo-02"
    minimax_speech_model: str = "speech-2.6-hd"
    minimax_music_model: str = "music-2.5"

    # CLIProxy 本地代理优先剧本分镜 & 文生图 / 图生图引擎（默认走 Gemini 文本与生图模型）
    prefer_cliproxy_script: bool = True
    cliproxy_script_model: str = "gemini-4-neon-medium"
    tiktok_cliproxy_script_model: str = ""
    cliproxy_fallback_script_model: str = "gemini-3.5-flash-lite"
    prefer_cliproxy_image: bool = True
    cliproxy_api_base: str = ""
    cliproxy_api_key: str = ""
    cliproxy_image_model: str = "gemini-3.1-flash-image"
    cliproxy_fallback_image_model: str = "gemini-nano-banana-3"

    # Google Flow CLI (gflow-cli) 免费积分视频生成配置（本地 Chrome 会话，严格串行防风控）
    gflow_bin_path: str = ""
    gflow_cooldown_sec: float = 8.0
    gflow_timeout_sec: int = 480
    gflow_model: str = ""

    # Google GenAI（Day 1: AI Studio API Key / Day 2: Vertex AI）
    disable_ai_studio_fallback: bool = False
    gemini_enterprise: bool = False
    gemini_api_key: str = ""
    gcp_project_id: str = ""
    gcp_location: str = "us-central1"
    gcs_bucket_name: str = ""

    gemini_script_model: str = "gemini-3.5-flash-lite"
    gemini_image_model: str = "gemini-nano-banana-2.1"
    gemini_video_model: str = "gemini-omni-1.2-flash"
    gemini_tts_model: str = "gemini-3.8-flash-lite-tts"
    gemini_music_model: str = "lyria-3-clip-preview"
    mock_ai_mode: bool = False

    # 本地存储与服务
    storage_backend: str = "local"
    local_storage_dir: str = str(ROOT_DIR / "storage")
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Worker 并发与默认风控
    worker_concurrency: int = 2
    worker_poll_interval_sec: float = 2.0
    usd_to_cny_rate: float = 7.2
    default_budget_cap_usd: float = 10.0
    default_platform: str = "douyin"
    default_aspect_ratio: str = "9:16"
    default_resolution: str = "720p"
    default_render_strategy: str = "hybrid"
    default_billing_tier: str = "batch"
    default_require_frame_review: bool = True

    # Google A2A (Agent-to-Agent) 对外协议配置（供 Grok Bot 及外部 Agent 接入四大工作台）
    a2a_enabled: bool = True
    a2a_public_base_url: str = ""
    a2a_web_base_url: str = ""
    # 逗号分隔的 API Key，支持 "grok-bot:sk-xxx,partner:sk-yyy" 或直接 "sk-xxx"；留空时为本地免鉴权开发模式
    a2a_api_keys: str = ""
    a2a_default_auto_approve: bool = True
    a2a_allow_private_urls: bool = False
    a2a_max_tasks_per_hour: int = 30
    a2a_webhook_timeout_sec: float = 12.0

    # Mac mini 边端安全授权（Apple 硬件指纹 + Ed25519 License + 心跳）与云端统一 API 代理网关
    # - disabled: 本地开发默认关闭强制拦截（仍可查看 /api/license/status 与硬件指纹）
    # - enforced: 客户 Mac mini 生产托管模式（未授权/换机克隆/吊销/超离线宽限期时锁定新建 AI 任务，仅保留历史成片只读）
    license_enforcement_mode: str = "disabled"
    license_file_path: str = str(ROOT_DIR / "license.lic")
    license_public_key_b64: str = ""
    license_heartbeat_url: str = ""
    license_heartbeat_interval_sec: int = 900
    license_offline_grace_hours: int = 72

    # 云端统一 API 代理网关自身配置（仅部署在己方云服务器，严禁下发到客户 Mac mini）
    gateway_admin_secret: str = ""
    gateway_signing_secret: str = ""
    gateway_token_ttl_sec: int = 1800
    gateway_state_file: str = str(ROOT_DIR / "storage" / "gateway_state.json")

    # 统一登录与多客户隔离配置
    # - required: 默认强制走云端 API 登录鉴权，未登录或账号/节点被吊销一律拦截
    # - optional: 仅用于离线联调或单模块隔离测试
    auth_enforcement_mode: str = "required"
    auth_jwt_secret: str = "aivf-local-dev-jwt-secret-change-in-prod"
    auth_token_ttl_hours: int = 24
    default_admin_username: str = "admin"
    default_admin_password: str = "admin123"

    # Tencent WeKnora 无头 BFF 集成配置（WeKnora 仅内网运行，用户永不直接登录 WeKnora 页面）
    weknora_base_url: str = ""
    weknora_api_key: str = ""
    weknora_default_embedding_model_id: str = ""

    @property
    def async_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        user = quote_plus(self.mysql_user)
        pwd = quote_plus(self.mysql_password)
        return (
            f"mysql+aiomysql://{user}:{pwd}@{self.mysql_host}:{self.mysql_port}"
            f"/{self.mysql_database}?charset=utf8mb4"
        )

    @property
    def sync_database_url(self) -> str:
        url = self.async_database_url
        return url.replace("mysql+aiomysql://", "mysql+pymysql://").replace(
            "sqlite+aiosqlite://", "sqlite://"
        )

    @property
    def storage_root(self) -> Path:
        p = Path(self.local_storage_dir)
        if not p.is_absolute():
            p = (ROOT_DIR / p).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def a2a_api_key_map(self) -> dict[str, str]:
        """解析 A2A_API_KEYS，返回 {token: caller_name}。"""
        mapping: dict[str, str] = {}
        raw = (self.a2a_api_keys or "").strip()
        if not raw:
            return mapping
        for item in raw.split(","):
            entry = item.strip()
            if not entry:
                continue
            if ":" in entry:
                caller, token = entry.split(":", 1)
                caller, token = caller.strip() or "a2a-client", token.strip()
            else:
                caller, token = "grok-bot", entry
            if token:
                mapping[token] = caller
        return mapping

    def resolve_video_provider(self, requested: str | None = None) -> str:
        """统一解析视频生成模型：未传或传 auto 时严格以 .env 的 DEFAULT_VIDEO_PROVIDER 为准。"""
        valid = ("gemini_omni", "minimax_first", "minimax_only", "gflow_first", "gflow_only")
        val = (requested or "").strip().lower()
        if val in valid:
            return val
        cfg = (self.default_video_provider or "").strip().lower()
        if cfg in valid:
            return cfg
        prio = (self.media_provider_priority or "").strip().lower()
        if prio == "minimax_only":
            return "minimax_only"
        if prio == "gemini_only":
            return "gemini_omni"
        return "minimax_first"

    def resolve_tts_engine(self, requested: str | None = None) -> str:
        """统一解析默认配音引擎：未传或传 auto 时严格以 .env 的 DEFAULT_TTS_ENGINE 为准。"""
        val = (requested or "").strip().lower()
        if val in ("minimax_tts", "gemini_tts", "edge_tts"):
            return val
        cfg = (self.default_tts_engine or "").strip().lower()
        if cfg in ("minimax_tts", "gemini_tts", "edge_tts"):
            return cfg
        return "minimax_tts"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
