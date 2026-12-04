"""免版权免费音频素材指南与内置免费 SFX 音效库。

参考开源项目 claude-video-editing 精选的免版权 YouTube Audio Library 歌单与 Mixkit SFX 分类，
结合本地 FFmpeg 零成本程序化内置音效，实现开箱即用 ¥0 音效与规范化免费曲库管理。
"""

import asyncio
import subprocess
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import BgmTrack
from app.services.storage import get_storage

YOUTUBE_STUDIO_AUDIO_LIBRARY_URL = "https://studio.youtube.com/channel/UC/music"
MIXKIT_SFX_BASE_URL = "https://mixkit.co/free-sound-effects/"

SFX_MOOD_OPTIONS: list[dict[str, str]] = [
    {"mood_tag": "sfx_whoosh", "label": "转场呼啸 (Whoosh)", "usage": "分镜切换、闪回、标题滑入"},
    {"mood_tag": "sfx_ding", "label": "叮咚提示 (Ding/Chime)", "usage": "卖点弹出、高光揭晓、反转醒悟"},
    {"mood_tag": "sfx_pop", "label": "气泡弹跳 (Pop/Bubble)", "usage": "贴纸盖章、轻快互动、小黄车弹出"},
    {"mood_tag": "sfx_hit", "label": "重音冲击 (Impact/Boom)", "usage": "霸总冲突爆发、震惊定格、大标题砸入"},
    {"mood_tag": "sfx_click", "label": "清脆按键 (Click/Snap)", "usage": "开关机、产品演示、节奏卡点"},
]

# 精选 18 首 YouTube Audio Library 免署名（Attribution Not Required）纯音乐清单，按系统 5 大剧情情绪分类
YOUTUBE_ROYALTY_FREE_PLAYLIST: list[dict[str, Any]] = [
    # 1) warm_daily（日常温馨 / 通用种草）
    {
        "title": "Carefree Melody",
        "artist": "Twin Musicom / YouTube Audio Library",
        "mood_tag": "warm_daily",
        "mood_label": "日常温馨（通用种草）",
        "vibe": "轻快原声吉他 · 阳光生活感",
        "search_keyword": "Carefree",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    {
        "title": "Sunny Days",
        "artist": "Anno Domini Beats",
        "mood_tag": "warm_daily",
        "mood_label": "日常温馨（通用种草）",
        "vibe": "Lo-fi 暖调电钢 · 清晨日常",
        "search_keyword": "Sunny Days Anno Domini Beats",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    {
        "title": "Morning Mandolin",
        "artist": "Chris Haugen",
        "mood_tag": "warm_daily",
        "mood_label": "日常温馨（通用种草）",
        "vibe": "温暖木吉他 · 居家好物开箱",
        "search_keyword": "Morning Mandolin Chris Haugen",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    {
        "title": "Lofi Mallet",
        "artist": "Kwon",
        "mood_tag": "warm_daily",
        "mood_label": "日常温馨（通用种草）",
        "vibe": "柔和马林巴节拍 · 口播不抢人声",
        "search_keyword": "Lofi Mallet Kwon",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    # 2) romantic_sweet（浪漫甜宠 / 治愈结尾）
    {
        "title": "A Caring Friend",
        "artist": "Bad Snacks",
        "mood_tag": "romantic_sweet",
        "mood_label": "浪漫甜宠（情感回收结尾幕）",
        "vibe": "温柔钢琴与暖弦 · 雨夜治愈/甜宠",
        "search_keyword": "A Caring Friend Bad Snacks",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    {
        "title": "Distant Love",
        "artist": "Causmic",
        "mood_tag": "romantic_sweet",
        "mood_label": "浪漫甜宠（情感回收结尾幕）",
        "vibe": "梦幻慢节奏 R&B 纯音 · 暧昧心动",
        "search_keyword": "Distant Love Causmic",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    {
        "title": "Warm Memories",
        "artist": "Keys of Moon / YouTube Library",
        "mood_tag": "romantic_sweet",
        "mood_label": "浪漫甜宠（情感回收结尾幕）",
        "vibe": "电影感钢琴独奏 · 情感升华收尾",
        "search_keyword": "Warm Memories piano",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    {
        "title": "Rain Fuse",
        "artist": "French Fuse",
        "mood_tag": "romantic_sweet",
        "mood_label": "浪漫甜宠（情感回收结尾幕）",
        "vibe": "微醺爵士雨夜感 · 都市短剧绝配",
        "search_keyword": "Rain Fuse French Fuse",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    # 3) tech_upbeat（科技高燃 / 卖点狂轰）
    {
        "title": "Future Renounced",
        "artist": "JHS Pedals / YouTube Library",
        "mood_tag": "tech_upbeat",
        "mood_label": "科技高燃（神器卖点狂轰幕）",
        "vibe": "干净电子脉冲 · 3C/个护神器展示",
        "search_keyword": "Future tech upbeat",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    {
        "title": "Digital Ghosts",
        "artist": "Unicorn Heads",
        "mood_tag": "tech_upbeat",
        "mood_label": "科技高燃（神器卖点狂轰幕）",
        "vibe": "现代合成器律动 · 科技高级感",
        "search_keyword": "Digital Ghosts Unicorn Heads",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    {
        "title": "Positive Fuse",
        "artist": "French Fuse",
        "mood_tag": "tech_upbeat",
        "mood_label": "科技高燃（神器卖点狂轰幕）",
        "vibe": "利落卡点节奏 · 卖点快剪促单",
        "search_keyword": "Positive Fuse French Fuse",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    {
        "title": "Clean Break",
        "artist": "Rondo Brothers",
        "mood_tag": "tech_upbeat",
        "mood_label": "科技高燃（神器卖点狂轰幕）",
        "vibe": "清爽时尚节拍 · 现代电商主图",
        "search_keyword": "Clean Break Rondo Brothers",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    # 4) quirky_twist（俏皮反转 / 时代变了）
    {
        "title": "Sneaky Snitch",
        "artist": "Kevin MacLeod / YouTube Library",
        "mood_tag": "quirky_twist",
        "mood_label": "俏皮反转（时代变了反转幕）",
        "vibe": "经典拨弦喜剧 · 反转打脸名场面",
        "search_keyword": "Sneaky Pizzicato comedy",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    {
        "title": "Playful Cat",
        "artist": "Sir Cubworth",
        "mood_tag": "quirky_twist",
        "mood_label": "俏皮反转（时代变了反转幕）",
        "vibe": "古灵精怪木管拨弦 · 轻喜剧节奏",
        "search_keyword": "Sir Cubworth playful",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    {
        "title": "Bongo Madness",
        "artist": "Quincas Moreira",
        "mood_tag": "quirky_twist",
        "mood_label": "俏皮反转（时代变了反转幕）",
        "vibe": "欢脱打击乐 · 轻松幽默过渡",
        "search_keyword": "Bongo Madness Quincas Moreira",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    # 5) tense_comedy（紧张尴尬 / 痛点冲突）
    {
        "title": "Ticking Clock Tension",
        "artist": "Myuu / YouTube Audio Library",
        "mood_tag": "tense_comedy",
        "mood_label": "紧张尴尬（痛点煎熬幕）",
        "vibe": "滴答倒计时悬念 · 痛点煎熬拉满",
        "search_keyword": "Clock Tension",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    {
        "title": "Dark Tranquility",
        "artist": "Anno Domini Beats",
        "mood_tag": "tense_comedy",
        "mood_label": "紧张尴尬（痛点煎熬幕）",
        "vibe": "低沉悬疑铺底 · 霸总冷场对峙",
        "search_keyword": "Dark Tranquility Anno Domini Beats",
        "license": "YouTube Audio Library · 免署名可商用",
    },
    {
        "title": "Suspenseful Strings",
        "artist": "Sir Cubworth",
        "mood_tag": "tense_comedy",
        "mood_label": "紧张尴尬（痛点煎熬幕）",
        "vibe": "短促弦乐张力 · 冲突爆发前奏",
        "search_keyword": "Sir Cubworth suspense",
        "license": "YouTube Audio Library · 免署名可商用",
    },
]

# 精选 16 个 Mixkit 免版权商用 SFX 音效目录（对应 5 大剪辑高频音效）
MIXKIT_FREE_SFX_CATALOG: list[dict[str, Any]] = [
    {"name": "Fast Air Whoosh", "mood_tag": "sfx_whoosh", "category": "转场呼啸", "search_url": "https://mixkit.co/free-sound-effects/whoosh/", "use_case": "镜头硬切/快速推拉转场"},
    {"name": "Cinematic Whoosh Transition", "mood_tag": "sfx_whoosh", "category": "转场呼啸", "search_url": "https://mixkit.co/free-sound-effects/whoosh/", "use_case": "幕间大转场/时间跳跃"},
    {"name": "Swipe Air Swoosh", "mood_tag": "sfx_whoosh", "category": "转场呼啸", "search_url": "https://mixkit.co/free-sound-effects/swoosh/", "use_case": "字幕条滑入/对比画面切换"},
    {"name": "Light Wind Whoosh", "mood_tag": "sfx_whoosh", "category": "转场呼啸", "search_url": "https://mixkit.co/free-sound-effects/whoosh/", "use_case": "柔光回忆闪回"},
    {"name": "Positive Notification Ding", "mood_tag": "sfx_ding", "category": "叮咚提示", "search_url": "https://mixkit.co/free-sound-effects/bell/", "use_case": "核心卖点弹出/灵光一闪"},
    {"name": "Magic Sparkle Chime", "mood_tag": "sfx_ding", "category": "叮咚提示", "search_url": "https://mixkit.co/free-sound-effects/magic/", "use_case": "神器开箱高光/变美前后对比"},
    {"name": "Achievement Bell", "mood_tag": "sfx_ding", "category": "叮咚提示", "search_url": "https://mixkit.co/free-sound-effects/notification/", "use_case": "价格揭晓/优惠立减提示"},
    {"name": "Soft Glass Ping", "mood_tag": "sfx_ding", "category": "叮咚提示", "search_url": "https://mixkit.co/free-sound-effects/chime/", "use_case": "温柔提示/情感转折点"},
    {"name": "Bubble Pop Up", "mood_tag": "sfx_pop", "category": "气泡弹跳", "search_url": "https://mixkit.co/free-sound-effects/pop/", "use_case": "花字标签弹出/小黄车气泡"},
    {"name": "Cartoon Plop Pop", "mood_tag": "sfx_pop", "category": "气泡弹跳", "search_url": "https://mixkit.co/free-sound-effects/pop/", "use_case": "搞笑吐槽/表情包贴纸"},
    {"name": "UI Message Pop", "mood_tag": "sfx_pop", "category": "气泡弹跳", "search_url": "https://mixkit.co/free-sound-effects/click/", "use_case": "聊天框弹出/微信号弹窗"},
    {"name": "Cinematic Deep Impact", "mood_tag": "sfx_hit", "category": "重音冲击", "search_url": "https://mixkit.co/free-sound-effects/impact/", "use_case": "霸总冲突爆发/金句定格"},
    {"name": "Dramatic Boom Hit", "mood_tag": "sfx_hit", "category": "重音冲击", "search_url": "https://mixkit.co/free-sound-effects/cinematic/", "use_case": "痛点大字盖章砸入"},
    {"name": "Punchy Bass Drop", "mood_tag": "sfx_hit", "category": "重音冲击", "search_url": "https://mixkit.co/free-sound-effects/hit/", "use_case": "反转卡点重拍"},
    {"name": "Crisp Camera Shutter Click", "mood_tag": "sfx_click", "category": "清脆按键", "search_url": "https://mixkit.co/free-sound-effects/camera/", "use_case": "画面定格抓拍/对比展示"},
    {"name": "Modern Tech Button Click", "mood_tag": "sfx_click", "category": "清脆按键", "search_url": "https://mixkit.co/free-sound-effects/click/", "use_case": "电器开机/一键操作演示"},
]

# 本地 FFmpeg 零成本预置 5 个基础 SFX（开箱即用，无需外部下载）
BUILTIN_SFX_PRESETS: dict[str, dict[str, Any]] = {
    "sfx_whoosh": {
        "name": "内置SFX·转场呼啸 Whoosh",
        "duration_sec": 0.65,
        "ffmpeg_filter": (
            "anoisesrc=color=pink:duration=0.65:sample_rate=44100,"
            "bandpass=f=650:w=550,afade=t=in:st=0:d=0.18,afade=t=out:st=0.25:d=0.40,volume=1.1"
        ),
    },
    "sfx_ding": {
        "name": "内置SFX·高光叮咚 Ding",
        "duration_sec": 0.90,
        "ffmpeg_filter": (
            "aevalsrc='(0.45*sin(2*PI*1318.5*t)+0.30*sin(2*PI*1975.5*t)+0.15*sin(2*PI*2637*t))*exp(-4.5*t)':s=44100:d=0.90,"
            "afade=t=in:st=0:d=0.01,volume=0.85"
        ),
    },
    "sfx_pop": {
        "name": "内置SFX·气泡弹出 Pop",
        "duration_sec": 0.25,
        "ffmpeg_filter": (
            "aevalsrc='0.7*sin(2*PI*(240+900*t)*t)*exp(-18*t)':s=44100:d=0.25,"
            "afade=t=in:st=0:d=0.005,volume=0.9"
        ),
    },
    "sfx_hit": {
        "name": "内置SFX·重音冲击 Impact",
        "duration_sec": 0.85,
        "ffmpeg_filter": (
            "aevalsrc='(0.8*sin(2*PI*(110*exp(-4*t)+42)*t))*exp(-4.2*t)':s=44100:d=0.85,"
            "lowpass=f=320,afade=t=in:st=0:d=0.008,volume=1.0"
        ),
    },
    "sfx_click": {
        "name": "内置SFX·清脆按键 Click",
        "duration_sec": 0.16,
        "ffmpeg_filter": (
            "aevalsrc='0.65*sin(2*PI*2200*t)*exp(-42*t)+0.35*sin(2*PI*950*t)*exp(-30*t)':s=44100:d=0.16,"
            "volume=0.95"
        ),
    },
}


def get_free_audio_catalog() -> dict[str, Any]:
    """返回 YouTube Audio Library 免署名歌单与 Mixkit 免版权商用 SFX 推荐目录。"""
    return {
        "youtube_studio_url": YOUTUBE_STUDIO_AUDIO_LIBRARY_URL,
        "mixkit_sfx_url": MIXKIT_SFX_BASE_URL,
        "sfx_categories": SFX_MOOD_OPTIONS,
        "youtube_bgm_playlist": YOUTUBE_ROYALTY_FREE_PLAYLIST,
        "mixkit_sfx_catalog": MIXKIT_FREE_SFX_CATALOG,
        "workflow_tips": [
            "步骤 1：点击下方「打开 YouTube 免费音乐库」或「Mixkit 免费音效库」，直接下载 MP3/WAV 到本地（均免署名可商用）。",
            "步骤 2：回到本页，将下载好的多首音频一次性拖拽到「批量上传」区域，选好情绪或音效分类即可 ¥0 永久入库。",
            "步骤 3：成片混音时系统会自动按 EBU R128 测算人声与 BGM 响度差，动态锁定 BGM 位于人声下方 -24 dB，绝不抢台词。",
        ],
    }


def _generate_procedural_sfx_mp3(output_path: Path, filter_expr: str) -> None:
    """用本地 FFmpeg 免费合成基础 SFX 音效文件。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        filter_expr,
        "-ar",
        "44100",
        "-ac",
        "2",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "128k",
        str(output_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        fallback_wav = output_path.with_suffix(".wav")
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                filter_expr,
                "-ar",
                "44100",
                "-ac",
                "2",
                str(fallback_wav),
            ],
            capture_output=True,
            text=True,
        )
        if fallback_wav.exists():
            fallback_wav.replace(output_path)


async def seed_builtin_sfx_tracks(db: AsyncSession) -> None:
    """启动时自动预置 5 个常用内置免费 SFX 音效（¥0 开箱即用，幂等不重复写入）。"""
    existing = set(
        (
            await db.scalars(
                select(BgmTrack.mood_tag).where(BgmTrack.source_type == "sfx_builtin")
            )
        ).all()
    )
    storage = get_storage()
    added = False
    for mood_tag, cfg in BUILTIN_SFX_PRESETS.items():
        if mood_tag in existing:
            continue
        out_abs, out_rel = storage.allocate_path("bgm", "sfx_builtin", f"{mood_tag}.mp3")
        if not out_abs.exists():
            await asyncio.to_thread(_generate_procedural_sfx_mp3, out_abs, cfg["ffmpeg_filter"])
        if out_abs.exists():
            db.add(
                BgmTrack(
                    name=cfg["name"],
                    mood_tag=mood_tag,
                    source_type="sfx_builtin",
                    prompt="本地 FFmpeg 免费预置剪辑音效",
                    file_path=out_rel,
                    duration_sec=Decimal(f"{cfg['duration_sec']:.2f}"),
                    is_active=True,
                )
            )
            added = True
    if added:
        await db.commit()
