from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field


class ProductAssetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    asset_role: str
    original_filename: str
    local_path: str
    media_url: str = ""
    cloud_uri: str | None = None
    file_md5: str
    width: int
    height: int
    sort_order: int


class ProductCreate(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=255)
    category: str = Field(default="通用电商", max_length=64)
    description: str = Field(default="")
    brand_guidelines: str = Field(default="")
    client_id: int | None = None
    sync_to_kb: bool = False


class ProductUpdate(BaseModel):
    sku: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    category: str | None = Field(default=None, max_length=64)
    description: str | None = None
    brand_guidelines: str | None = None
    client_id: int | None = None
    sync_to_kb: bool = False


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    client_id: int | None = None
    client_name: str = ""
    sku: str
    name: str
    category: str
    description: str
    brand_guidelines: str
    created_at: datetime
    assets: list[ProductAssetOut] = Field(default_factory=list)


class TemplateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    platform: str
    description: str
    system_prompt: str
    default_shot_count: int
    default_render_strategy: str
    subtitle_style_json: dict
    is_active: bool


class VoiceConfig(BaseModel):
    enable_tts: bool = True
    tts_engine: str = Field(
        default="auto",
        pattern="^(auto|minimax_tts|gemini_tts|edge_tts)$",
        description="单品/图文工作台配音引擎：auto=跟随 .env / minimax_tts=MiniMax海螺 / gemini_tts=Google Gemini TTS / edge_tts=免费Edge-TTS",
    )
    video_provider: str = Field(
        default="auto",
        pattern="^(auto|gemini_omni|minimax_first|minimax_only|gflow_first|gflow_only)$",
        description="auto=跟随 .env DEFAULT_VIDEO_PROVIDER / gflow_first=Google Flow免费积分优先 / gflow_only=仅Google Flow / gemini_omni=Omni 1.2 Flash / minimax_first=MiniMax优先回退 / minimax_only=仅MiniMax",
    )
    audio_sync_mode: str = Field(
        default="native_audio",
        pattern="^(native_audio|tts_voiceover)$",
        description="native_audio=默认方案B(AI动态镜原生人声0ms对口型，静镜/无声镜自动补TTS) / tts_voiceover=全片统一TTS配音",
    )
    voice_name: str = "zh-CN-XiaoxiaoNeural"
    rate: str = "+5%"
    enable_subtitles: bool = True
    keep_native_sfx: bool = True
    bgm_volume: float = 0.18
    bgm_mode: str = Field(
        default="mood_auto",
        pattern="^(mood_auto|specific_track|none)$",
        description="单品工作台背景音乐模式：mood_auto=按情绪自动选曲+人声-24dB闪避 / specific_track=指定曲库音乐 / none=不加BGM",
    )
    bgm_mood: str = Field(
        default="tech_upbeat",
        pattern="^(tech_upbeat|warm_daily|romantic_sweet|quirky_twist|tense_comedy)$",
        description="单品工作台 BGM 情绪分类",
    )
    bgm_track_id: int | None = Field(default=None, description="指定单曲时的 BGM 曲库 ID")
    enable_sfx: bool = Field(default=True, description="是否自动在分镜转场/卖点弹出处混入 Mixkit/内置免费商用音效")
    sfx_preset: str = Field(
        default="auto",
        pattern="^(auto|subtle|punchy|none)$",
        description="剪辑音效卡点风格：auto=智能(转场Whoosh+卖点Ding+结尾Pop) / subtle=轻柔转场 / punchy=高燃强卡点 / none=关闭",
    )
    image_provider: str = Field(
        default="auto",
        pattern="^(auto|cliproxy_auto|cliproxy_gemini|cliproxy_gpt|gemini_nano|minimax_h3)$",
        description="图生图模型覆盖：auto=优先 CLIProxy（若已配置）/ cliproxy_gemini=CLIProxy gemini-3.1-flash-image / cliproxy_gpt=CLIProxy gpt-image-2 / gemini_nano=直连 Google Nano Banana 2.1 / minimax_h3=直连 MiniMax-H3-Image",
    )
    slide_count: int = Field(default=5, ge=3, le=10, description="图文视频页数（默认 5 张约 15 秒）")
    slide_duration_sec: int = Field(default=3, ge=2, le=8, description="图文视频每张停留秒数")
    transition_style: str = Field(
        default="fade",
        pattern="^(fade|slideleft|dissolve|cut)$",
        description="图文视频转场动效：fade=柔和淡入淡出 / slideleft=平滑左滑翻页 / dissolve=溶图过渡 / cut=直接切换",
    )
    visual_style: str = Field(
        default="cream_minimal",
        pattern="^(cream_minimal|studio_luxury|warm_home|tech_clean)$",
        description="图文介绍图画面风格：cream_minimal=极简奶油风 / studio_luxury=高级棚拍 / warm_home=温馨居家 / tech_clean=科技质感",
    )
    compose_engine: str = Field(
        default="hyperframes",
        pattern="^(hyperframes|ffmpeg)$",
        description="图文视频合成引擎：hyperframes=HyperFrames HTML/GSAP 动效渲染 + FFmpeg 自动质检 / ffmpeg=FFmpeg 极速直出 + FFmpeg 自动质检",
    )
    reference_video_url: str = Field(default="", description="用户上传的产品真实使用参考视频 URL（可选）")
    reference_video_usage: str = Field(default="", description="从参考视频多模态解析出的真实产品使用方式事实说明")
    presentation_mode: str = Field(
        default="product_showcase",
        pattern="^(product_showcase|female_host_ugc)$",
        description="单品视频呈现形式：product_showcase=纯商品展示 / female_host_ugc=女主播手持产品口播带货(A-Roll真人口播+B-Roll锁品特写)",
    )
    host_preset_id: str = Field(default="crisp_influencer", description="预设女主播形象 ID")
    host_portrait_path: str = Field(default="", description="锁定后的女主播定妆照本地路径")
    host_portrait_url: str = Field(default="", description="锁定后的女主播定妆照静态 URL")
    aroll_ai_video: bool = Field(default=True, description="女主播口播模式下是否将 A-Roll 女主播镜头渲染为 AI 动态视频")


class CostEstimateRequest(BaseModel):
    render_strategy: str = Field(default="hybrid", pattern="^(hybrid|all_ai|slideshow_only|hyperframes_ecom)$")
    resolution: str = Field(default="720p", pattern="^(720p|1080p|4k)$")
    billing_tier: str = Field(default="batch", pattern="^(batch|standard)$")
    shot_count: int = Field(default=3, ge=1, le=12)
    ai_video_seconds: int | None = Field(default=None, ge=0, le=60)
    task_count: int = Field(default=1, ge=1, le=1000)


class CostEstimateOut(BaseModel):
    task_count: int
    images_per_task: int
    ai_video_seconds_per_task: int
    static_seconds_per_task: int
    total_duration_per_task: int
    keyframe_cost_usd: float
    video_cost_usd: float
    script_cost_usd: float
    per_task_usd: float
    per_task_cny: float
    total_usd: float
    total_cny: float
    tier_label: str


class VideoTaskCreate(BaseModel):
    product_id: int
    template_id: int | None = None
    title: str = ""
    platform: str = Field(default="douyin", pattern="^(douyin|tiktok)$")
    language: str = Field(default="zh-CN")
    aspect_ratio: str = Field(default="9:16", pattern="^(9:16|16:9|1:1)$")
    resolution: str = Field(default="720p", pattern="^(720p|1080p|4k)$")
    billing_tier: str = Field(default="batch", pattern="^(batch|standard)$")
    render_strategy: str = Field(default="hyperframes_ecom", pattern="^(hybrid|all_ai|slideshow_only|hyperframes_ecom)$")
    require_frame_review: bool = True
    input_mode: str = Field(default="auto_script", pattern="^(auto_script|custom_script)$")
    user_script: str = ""
    voice_config: VoiceConfig = Field(default_factory=VoiceConfig)


class DramaCharacterOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: int | None = None
    name: str
    role_type: str
    gender: str
    age_range: str
    appearance_prompt: str
    portrait_path: str | None = None
    portrait_url: str | None = None
    voice_provider: str
    voice_id: str
    voice_style_prompt: str
    sample_audio_url: str | None = None
    subtitle_color: str
    is_reusable: bool


class DramaCharacterUpdate(BaseModel):
    name: str | None = None
    appearance_prompt: str | None = None
    voice_provider: str | None = Field(default=None, pattern="^(minimax_tts|gemini_tts|edge_tts)$")
    voice_id: str | None = None
    voice_style_prompt: str | None = None
    subtitle_color: str | None = None
    is_reusable: bool | None = None


class DramaLocationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: int | None = None
    name: str
    location_prompt: str
    reference_image_path: str | None = None
    reference_image_url: str | None = None
    is_reusable: bool


class ShotDialogueOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    shot_id: int
    line_order: int
    character_id: int | None = None
    speaker_name: str
    text: str
    emotion_tag: str
    audio_url: str | None = None
    audio_duration_sec: Decimal | None = None
    start_offset_sec: Decimal


class ShotDialogueUpdate(BaseModel):
    character_id: int | None = None
    speaker_name: str | None = None
    text: str | None = None
    emotion_tag: str | None = None


class DramaTaskCreate(BaseModel):
    product_id: int
    title: str = ""
    story_premise: str = Field(..., min_length=5, description="用户剧情描述或多幕大纲")
    platform: str = Field(default="douyin", pattern="^(douyin|tiktok)$")
    language: str = Field(default="zh-CN")
    aspect_ratio: str = Field(default="9:16", pattern="^(9:16|16:9|1:1)$")
    resolution: str = Field(default="720p", pattern="^(720p|1080p|4k)$")
    billing_tier: str = Field(default="batch", pattern="^(batch|standard)$")
    render_strategy: str = Field(default="all_ai", pattern="^(hybrid|all_ai)$")
    video_provider: str = Field(
        default="auto",
        pattern="^(auto|gemini_omni|minimax_first|minimax_only|gflow_first|gflow_only)$",
        description="视频生成模型：auto 跟随 .env 配置，或显式指定 gflow_first / gflow_only / gemini_omni / minimax_first / minimax_only",
    )
    tts_engine: str = Field(default="edge_tts", pattern="^(auto|minimax_tts|gemini_tts|edge_tts)$")
    bgm_mode: str = Field(default="none", pattern="^(mood_auto|single_track|none)$")
    enable_sfx: bool = Field(default=False, description="是否叠加额外转场与卖点音效（默认关闭，仅保留 Flow Omni 1.2 Flash 原生音画防串音）")
    sfx_preset: str = Field(default="none", pattern="^(auto|subtle|punchy|none)$")
    require_casting_review: bool = True
    require_frame_review: bool = True
    target_shot_count: int = Field(default=6, ge=3, le=14)
    reuse_character_ids: list[int] = Field(default_factory=list)
    reuse_location_ids: list[int] = Field(default_factory=list)


class BgmTrackOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    mood_tag: str
    source_type: str
    prompt: str
    file_path: str
    audio_url: str = ""
    duration_sec: Decimal
    is_active: bool
    created_at: datetime


class BgmGenerateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    mood_tag: str = Field(..., pattern="^(tense_comedy|quirky_twist|tech_upbeat|romantic_sweet|warm_daily)$")
    prompt: str = Field(default="", description="音乐风格提示词，留空则按情绪自动生成")


class CastingRedrawRequest(BaseModel):
    instruction: str = Field(default="")


class SkillSummaryOut(BaseModel):
    name: str
    title: str
    mode: str
    description: str
    triggers: list[str]
    default_config: dict
    reference_files: list[str]
    script_files: list[str]


class SkillDetailOut(SkillSummaryOut):
    instructions: str


class AgentRunCreate(BaseModel):
    user_prompt: str = Field(..., min_length=4, description="自然语言视频需求或故事剧本")
    product_id: int | None = None
    skill_name: str = Field(default="auto", description="auto 自动路由，或指定 Skill 名称")
    platform: str = Field(default="douyin", pattern="^(douyin|tiktok)$")
    language: str = Field(default="zh-CN")
    aspect_ratio: str = Field(default="9:16", pattern="^(9:16|16:9|1:1)$")
    resolution: str = Field(default="720p", pattern="^(720p|1080p|4k)$")
    render_strategy: str = Field(default="hybrid", pattern="^(hybrid|all_ai)$")
    video_provider: str = Field(
        default="auto",
        pattern="^(auto|gemini_omni|minimax_first|minimax_only|gflow_first|gflow_only)$",
        description="视频生成模型：auto 跟随 .env 配置，或显式指定 gflow_first / gflow_only / gemini_omni / minimax_first / minimax_only",
    )
    tts_engine: str = Field(default="auto", pattern="^(auto|minimax_tts|gemini_tts|edge_tts)$")
    bgm_mode: str = Field(default="mood_auto", pattern="^(mood_auto|single_track|none)$")
    require_casting_review: bool = True
    require_frame_review: bool = True
    auto_execute: bool = True


class AgentReferenceImageItem(BaseModel):
    rel_path: str = Field(..., min_length=1, description="后端本地存储相对路径")
    url: str = Field(default="", description="前端展示媒体 URL")
    label: str = Field(default="", max_length=128, description="图片标签/说明")
    kind: str = Field(default="product", pattern="^(product|company|logo|scene|other)$")


class AgentReferenceVideoItem(BaseModel):
    rel_path: str = Field(..., min_length=1)
    label: str = Field(default="", max_length=128)
    url: str = ""


class AgentSessionCreate(BaseModel):
    user_prompt: str = Field(default="", description="自然语言故事创意或产品/公司视频需求（若已上传图片或填写公司/产品名可简写）")
    skill_name: str = Field(default="auto", description="auto 自动路由，或指定 Skill")
    product_id: int | None = None
    company_name: str = Field(default="", max_length=128, description="公司/品牌名称（可选）")
    product_name: str = Field(default="", max_length=128, description="产品名称（可选）")
    reference_images: list[AgentReferenceImageItem] = Field(
        default_factory=list,
        description="直接上传的产品图/公司图/Logo参考图列表",
    )
    tts_engine: str = Field(default="auto", pattern="^(auto|minimax_tts|gemini_tts|edge_tts)$")
    reference_videos: list[AgentReferenceVideoItem] = Field(default_factory=list)


class AgentSessionReply(BaseModel):
    message: str = Field(default="", description="用户自由输入的修改意见或追加指令")
    answers: dict[str, str] = Field(default_factory=dict, description="用户对交互式选择确认卡的回答")
    reference_images: list[AgentReferenceImageItem] = Field(
        default_factory=list,
        description="会话中追加上传的产品/公司参考图",
    )
    sync: bool = Field(default=False, description="是否同步等待渲染完成（默认后台异步执行，测试可设 true）")
    reference_videos: list[AgentReferenceVideoItem] = Field(default_factory=list)


class ShotReworkRequest(BaseModel):
    segment_index: int = Field(..., ge=1, description="需要局部返工的分镜序号（从 1 开始）")
    rework_type: str = Field(
        ...,
        pattern="^(timing_trim|lip_sync|regenerate_action)$",
        description="timing_trim=时间偏移剪辑校正(¥0) / lip_sync=口型同步返工 / regenerate_action=动作错误单镜重生成",
    )
    lead_pause_sec: float | None = Field(default=None, ge=0.0, le=3.0, description="开场停顿/开口延迟（秒）")
    tail_pause_sec: float | None = Field(default=None, ge=0.1, le=3.0, description="句尾情绪留白（秒）")
    video_trim_start_sec: float | None = Field(default=None, ge=0.0, le=4.0, description="裁掉原始视频开头多余静帧（秒）")
    instruction: str = Field(default="", description="口型或动作返工的补充指导")
    sync: bool = Field(default=False, description="是否同步执行完成（测试可设 true）")


class SessionAssetEditRequest(BaseModel):
    asset_type: str = Field(..., pattern="^(character|location|first_frame)$")
    target_name: str = Field(default="", description="角色名或场景名（character/location 必填）")
    segment_index: int | None = Field(default=None, ge=1, description="分镜序号（first_frame 必填）")
    speaker: str | None = Field(default=None, description="可选：修改该镜说话人")
    character_names: list[str] | None = Field(default=None, description="可选：显式指定该镜出镜角色名单")
    instruction: str = Field(default="", description="修改提示词/重画意见")
    also_rerender_video: bool = Field(default=False, description="重画首帧后是否自动重生成该镜视频并重拼成片")
    sync: bool = Field(default=False)


class SessionRerenderAllRequest(BaseModel):
    sync: bool = Field(default=False)


class SessionAudioSyncModeRequest(BaseModel):
    audio_sync_mode: str = Field(
        default="native_audio",
        pattern="^(auto_lip_align|native_audio|tts_fixed)$",
        description="native_audio=默认方案B(保留视频原生人声0ms口型) / auto_lip_align=方案A(固定声线+VAD智能裁头微变速) / tts_fixed=手动固定时间轴",
    )
    sync: bool = Field(default=False)


class AgentRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_prompt: str
    selected_skill: str
    skill_mode: str
    product_id: int | None = None
    task_id: int | None = None
    status: str
    current_stage: str = "init"
    plan_json: dict
    consistency_audit_json: dict
    steps_trace_json: list
    messages_json: list = Field(default_factory=list)
    pending_questions_json: list = Field(default_factory=list)
    qa_report_json: dict
    created_at: datetime
    updated_at: datetime


class VideoShotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: int
    shot_index: int
    act_number: int = 1
    render_mode: str
    duration_sec: int
    ref_asset_ids_json: list[int]
    character_ids_json: list[int] = Field(default_factory=list)
    location_id: int | None = None
    include_product: bool = True
    bgm_mood: str = "warm_daily"
    overlay_badge_text: str = ""
    use_native_omni_dialogue: bool = False
    shot_audio_url: str | None = None
    shot_audio_duration_sec: Decimal | None = None
    scene_summary: str
    first_frame_prompt: str
    last_frame_prompt: str
    camera_motion_prompt: str
    audio_sfx_prompt: str
    narration_text: str
    reuse_prev_last_frame: bool
    first_frame_path: str | None = None
    last_frame_path: str | None = None
    first_frame_url: str | None = None
    last_frame_url: str | None = None
    clip_video_path: str | None = None
    clip_video_url: str | None = None
    status: str
    cost_usd: Decimal
    dialogues: list[ShotDialogueOut] = Field(default_factory=list)


class VideoShotUpdate(BaseModel):
    render_mode: str | None = Field(default=None, pattern="^(ai_video|static_ken_burns)$")
    duration_sec: int | None = Field(default=None, ge=2, le=15)
    scene_summary: str | None = None
    first_frame_prompt: str | None = None
    last_frame_prompt: str | None = None
    camera_motion_prompt: str | None = None
    audio_sfx_prompt: str | None = None
    narration_text: str | None = None
    reuse_prev_last_frame: bool | None = None
    ref_asset_ids_json: list[int] | None = None
    character_ids_json: list[int] | None = None
    include_product: bool | None = None
    bgm_mood: str | None = None
    overlay_badge_text: str | None = None
    use_native_omni_dialogue: bool | None = None


class FrameRedrawRequest(BaseModel):
    frame_type: str = Field(..., pattern="^(first|last)$")
    instruction: str = Field(default="", description="一句微调意见，如把商品 Logo 放大居中")


class BatchApproveRequest(BaseModel):
    task_ids: list[int] = Field(..., min_length=1)


class VideoTaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    batch_job_id: int | None = None
    product_id: int
    product_name: str = ""
    product_sku: str = ""
    product_main_image_url: str = ""
    template_id: int | None = None
    title: str
    platform: str
    language: str
    aspect_ratio: str
    resolution: str
    billing_tier: str
    render_strategy: str
    require_frame_review: bool
    require_casting_review: bool = True
    task_mode: str = "standard_ecom"
    source_workbench: str = "single_ecom"
    agent_run_id: int | None = None
    story_premise: str = ""
    tts_engine: str = "gemini_tts"
    bgm_mode: str = "mood_auto"
    input_mode: str
    user_script: str
    voice_config_json: dict
    status: str
    progress_pct: int
    progress_message: str
    retry_count: int
    error_message: str | None = None
    output_video_path: str | None = None
    output_video_url: str | None = None
    output_duration_sec: Decimal | None = None
    estimated_cost_usd: Decimal
    actual_cost_usd: Decimal
    created_at: datetime
    updated_at: datetime
    shots: list[VideoShotOut] = Field(default_factory=list)
    characters: list[DramaCharacterOut] = Field(default_factory=list)
    locations: list[DramaLocationOut] = Field(default_factory=list)


class BatchJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    batch_name: str
    source_type: str
    platform: str
    billing_tier: str
    resolution: str
    aspect_ratio: str
    render_strategy: str
    require_frame_review: bool
    budget_cap_usd: Decimal
    estimated_cost_usd: Decimal
    actual_cost_usd: Decimal
    total_tasks: int
    completed_tasks: int
    failed_tasks: int
    status: str
    created_at: datetime


class DashboardSummaryOut(BaseModel):
    today_cost_usd: float
    today_cost_cny: float
    month_cost_usd: float
    month_cost_cny: float
    total_tasks: int
    completed_tasks: int
    waiting_review_tasks: int
    running_tasks: int
    failed_tasks: int
    avg_cost_cny: float
    usd_to_cny_rate: float
    system_status: dict


class SmartEditUploadedMediaItem(BaseModel):
    rel_path: str
    url: str
    filename: str
    media_kind: str = Field(..., pattern="^(video|srt|logo|product_image)$")
    duration_sec: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    has_audio: bool = False


class SmartEditSegmentItem(BaseModel):
    seg_index: int = Field(..., ge=1)
    source_index: int = Field(default=0, ge=0, description="对应第几段导入原视频（从 0 开始）")
    source_in_sec: float = Field(..., ge=0.0)
    source_out_sec: float = Field(..., gt=0.0)
    section_label: str = Field(default="精选片段", max_length=64)
    spoken_script: str = Field(default="", description="该段口播台词或跟读字幕（支持 **关键词** 高亮）")
    broll_card_title: str = Field(default="", max_length=64, description="毛玻璃动效卖点卡主标题（留空则不出卡）")
    broll_card_subtitle: str = Field(default="", max_length=128, description="毛玻璃动效卖点卡副标题")
    card_side: str = Field(default="R", pattern="^(L|R)$", description="卡片停靠侧：L 左墙 / R 右墙")
    zoom_mode: str = Field(
        default="normal",
        pattern="^(normal|punch_in|ken_burns)$",
        description="景别模式：normal=100% / punch_in=114%推近遮跳剪 / ken_burns=缓推镜头",
    )
    sfx_cue: str = Field(default="auto", pattern="^(auto|ping|whoosh|click|pop|none)$")
    reason: str = Field(default="", description="剪辑师选段与包装理由")


class SmartEditJobCreate(BaseModel):
    product_id: int | None = None
    product_name: str = Field(..., min_length=1, max_length=255, description="产品名称")
    product_description: str = Field(..., min_length=2, description="产品核心描述与卖点")
    brand_name: str = Field(default="", max_length=128, description="品牌/公司名称（可选）")
    user_notes: str = Field(default="", description="补充剪辑要求或目标受众说明（可选）")
    platform: str = Field(default="douyin", pattern="^(douyin|tiktok|youtube)$")
    aspect_ratio: str = Field(default="9:16", pattern="^(9:16|16:9|1:1)$")
    resolution: str = Field(default="1080p", pattern="^(720p|1080p)$")
    audio_mode: str = Field(
        default="auto",
        pattern="^(auto|keep_original|ai_voiceover)$",
        description="auto=智能识别原片是否有清晰口播 / keep_original=保留原片真声去气口精剪 / ai_voiceover=AI撰写产品带货脚本并配音对齐",
    )
    tts_engine: str = Field(default="auto", pattern="^(auto|edge_tts|minimax_tts|gemini_tts)$")
    voice_name: str = Field(default="zh-CN-XiaoxiaoNeural")
    visual_theme: str = Field(
        default="claude_cyber",
        pattern="^(claude_cyber|douyin_punchy|cream_minimal|studio_luxury)$",
    )
    bgm_mode: str = Field(default="mood_auto", pattern="^(mood_auto|specific_track|none)$")
    bgm_track_id: int | None = None
    enable_sfx: bool = True
    target_duration_sec: int = Field(default=30, ge=8, le=600)
    source_video_rel_paths: list[str] = Field(..., min_length=1, description="已上传的原视频相对路径列表")
    srt_rel_path: str | None = None
    logo_rel_path: str | None = None
    product_image_rel_paths: list[str] = Field(default_factory=list)
    auto_render: bool = Field(
        default=False,
        description="是否在生成剪辑脚本后立即自动执行智能剪辑渲染成片（false 则停在脚本审阅阶段可微调）",
    )
    sync: bool = Field(default=False, description="是否同步等待执行完成（测试或极速模式可设 true）")


class SmartEditScriptUpdate(BaseModel):
    main_title: str | None = None
    alt_titles: list[str] | None = None
    summary_copy: str | None = None
    hashtags: list[str] | None = None
    audio_mode: str | None = Field(default=None, pattern="^(auto|keep_original|ai_voiceover)$")
    visual_theme: str | None = Field(
        default=None, pattern="^(claude_cyber|douyin_punchy|cream_minimal|studio_luxury)$"
    )
    bgm_mode: str | None = Field(default=None, pattern="^(mood_auto|specific_track|none)$")
    bgm_track_id: int | None = None
    enable_sfx: bool | None = None
    edl_segments: list[SmartEditSegmentItem] | None = None


class SmartEditFeedbackRequest(BaseModel):
    feedback: str = Field(..., min_length=2, description="带时间码或自然语言的剪辑修改意见，例如：删掉第2段，00:05卖点改成超静音")


class SmartEditRenderRequest(BaseModel):
    compose_engine: str = Field(default="auto", pattern="^(auto|hyperframes|ffmpeg)$")
    sync: bool = Field(default=False)


class SmartEditJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    product_id: int | None = None
    task_id: int | None = None
    product_name: str
    product_description: str
    brand_name: str = ""
    platform: str
    aspect_ratio: str
    resolution: str
    audio_mode: str
    tts_engine: str
    voice_name: str
    visual_theme: str
    bgm_mode: str
    bgm_track_id: int | None = None
    enable_sfx: bool
    target_duration_sec: int
    source_videos_json: list = Field(default_factory=list)
    srt_rel_path: str | None = None
    srt_url: str | None = None
    logo_rel_path: str | None = None
    logo_url: str | None = None
    product_image_rel_paths_json: list = Field(default_factory=list)
    product_image_urls: list[str] = Field(default_factory=list)
    analysis_json: dict = Field(default_factory=dict)
    script_plan_json: dict = Field(default_factory=dict)
    status: str
    progress_pct: int
    progress_message: str
    error_message: str | None = None
    source_total_duration_sec: Decimal | None = None
    rough_cut_path: str | None = None
    rough_cut_url: str | None = None
    output_video_path: str | None = None
    output_video_url: str | None = None
    output_duration_sec: Decimal | None = None
    deliverables_json: dict = Field(default_factory=dict)
    qc_report_json: dict = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime
