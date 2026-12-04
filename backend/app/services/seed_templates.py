from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.entities import VideoTemplate


DEFAULT_TEMPLATES = [
    {
        "code": "douyin_hybrid_budget",
        "name": "抖音·极速省钱混剪爆款（默认推荐）",
        "platform": "douyin",
        "description": "12秒高转化结构：3秒静态爆款钩子开场 + 5秒核心 AI 动态演示 + 4秒卖点定格小黄车引导，单条仅约 ¥1.8~¥3.0。",
        "system_prompt": (
            "【抖音爆款带货结构】前3秒强视觉钩子抓停留；第2镜核心动态展示商品使用质感与核心卖点；"
            "第3镜高质感产品全景定格配强行动号召（引导点击小黄车）。严格锁定参考图中的商品外形、Logo和颜色。"
        ),
        "default_shot_count": 3,
        "default_render_strategy": "hybrid",
        "subtitle_style_json": {"color": "#FFE500", "safe_zone": "douyin_9_16"},
    },
    {
        "code": "tiktok_ugc_hybrid",
        "name": "TikTok·美区/跨境 UGC 省钱种草",
        "platform": "tiktok",
        "description": "English TikTok Shop conversion template: Scroll-stopper hook + 5s dynamic demo + clear CTA, optimized for TikTok safe zone.",
        "system_prompt": (
            "[TikTok Shop Viral UGC Structure] Shot 1: scroll-stopping aesthetic studio hook. "
            "Shot 2 (Hero AI Video): 5-second realistic dynamic product demonstration highlighting key texture and benefit. "
            "Shot 3: crisp product hero finish with clear call-to-action to tap the orange cart. Keep product geometry and brand label 100% faithful."
        ),
        "default_shot_count": 3,
        "default_render_strategy": "hybrid",
        "subtitle_style_json": {"color": "#FFFFFF", "safe_zone": "tiktok_9_16"},
    },
    {
        "code": "douyin_unboxing",
        "name": "抖音·开箱质感种草",
        "platform": "douyin",
        "description": "适合 3C 数码、美妆礼盒、高颜值小家电，突出开箱仪式感与微距材质细节。",
        "system_prompt": (
            "【开箱质感模板】镜头1：极简桌面精致包装与产品外观全景；镜头2：核心动态演示产品亮眼质感、光泽或开合体验；"
            "镜头3：居家/办公真实使用氛围定格。全程保持商品Logo清晰可读。"
        ),
        "default_shot_count": 3,
        "default_render_strategy": "hybrid",
        "subtitle_style_json": {"color": "#FFE500", "safe_zone": "douyin_9_16"},
    },
    {
        "code": "tiktok_pain_solution",
        "name": "TikTok·痛点解决对比型",
        "platform": "tiktok",
        "description": "适合家居清洁、收纳、美妆护肤、实用工具类目，突出使用前后反差感。",
        "system_prompt": (
            "[Problem-Solution E-commerce Structure] Shot 1: clean visual highlighting common user pain point with the product introduced as the hero fix. "
            "Shot 2 (Hero AI Video): smooth dynamic demonstration of the product solving the problem effortlessly. "
            "Shot 3: polished after-result showcase with strong TikTok Shop CTA."
        ),
        "default_shot_count": 3,
        "default_render_strategy": "hybrid",
        "subtitle_style_json": {"color": "#FFFFFF", "safe_zone": "tiktok_9_16"},
    },
    {
        "code": "flagship_all_ai",
        "name": "品牌旗舰·全 AI 动态质感大片",
        "platform": "universal",
        "description": "全部分镜均由 Omni Flash 1.2 生成并开启首尾帧连续复用，适合主力爆品主图视频与品牌广告。",
        "system_prompt": (
            "【品牌旗舰商业广告结构】采用电影级商业布光与连贯运镜，所有镜头通过首尾关键帧无缝衔接，展现高端产品材质、动态光影流转与品牌调性。"
        ),
        "default_shot_count": 3,
        "default_render_strategy": "all_ai",
        "subtitle_style_json": {"color": "#FFFFFF", "safe_zone": "universal_9_16"},
    },
]


async def seed_default_templates(db: AsyncSession) -> None:
    for tpl in DEFAULT_TEMPLATES:
        exists = await db.scalar(select(VideoTemplate).where(VideoTemplate.code == tpl["code"]))
        if not exists:
            db.add(VideoTemplate(**tpl))
    await db.commit()
