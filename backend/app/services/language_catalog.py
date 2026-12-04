"""多语种创作与配音统一配置目录（支持国内抖音中文 + 海外 TikTok 英语/韩语/德语/日语/马来语等 11 种语种）。

作为全链路唯一事实源，统一服务于：
1. 前端单品视频创作工作台（/create）语种选择与默认音色联动；
2. 分镜脚本生成（genai_provider.py）与音频时长估算（pipeline.py）；
3. Google Flow omni-1.2-flash 原生人声语言指令（gflow_provider.py）；
4. MiniMax Speech 2.6 (`language_boost`) / Google Gemini TTS / Edge-TTS 多引擎配音（ffmpeg_service.py）；
5. HyperFrames HTML 语言属性与安全区字幕渲染（hyperframes_service.py）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class LanguageSpec:
    code: str
    label: str
    native_name: str
    english_name: str
    region_hint: str
    native_audio_desc: str
    voice_desc: str
    minimax_language_boost: str
    default_edge_female: str
    default_edge_male: str
    edge_female_label: str
    edge_male_label: str
    script_length_hint: str
    is_space_delimited: bool
    is_tiktok_supported: bool = True


LANGUAGE_SPECS: tuple[LanguageSpec, ...] = (
    LanguageSpec(
        code="zh-CN",
        label="中文（普通话）",
        native_name="中文",
        english_name="Mandarin Chinese",
        region_hint="国内抖音",
        native_audio_desc="clear, natural Mandarin Chinese",
        voice_desc="清甜自然、亲切有感染力的中文带货口播声线",
        minimax_language_boost="Chinese",
        default_edge_female="zh-CN-XiaoxiaoNeural",
        default_edge_male="zh-CN-YunxiNeural",
        edge_female_label="晓晓 · 中文灵动女声 (免费)",
        edge_male_label="云希 · 中文沉稳男声 (免费)",
        script_length_hint="10~18 个汉字以内",
        is_space_delimited=False,
        is_tiktok_supported=False,
    ),
    LanguageSpec(
        code="en-US",
        label="英语（English）",
        native_name="English",
        english_name="English",
        region_hint="欧美 / 全球",
        native_audio_desc="natural, clear American English",
        voice_desc="clear bright friendly English e-commerce presenter voice",
        minimax_language_boost="English",
        default_edge_female="en-US-JennyNeural",
        default_edge_male="en-US-GuyNeural",
        edge_female_label="Jenny · English Female (Free)",
        edge_male_label="Guy · English Male (Free)",
        script_length_hint="8~15 English words",
        is_space_delimited=True,
    ),
    LanguageSpec(
        code="ko-KR",
        label="韩语（한국어）",
        native_name="한국어",
        english_name="Korean",
        region_hint="韩国 TikTok",
        native_audio_desc="natural, clear standard Korean (한국어)",
        voice_desc="clear bright friendly Korean female e-commerce presenter voice",
        minimax_language_boost="Korean",
        default_edge_female="ko-KR-SunHiNeural",
        default_edge_male="ko-KR-InJoonNeural",
        edge_female_label="SunHi · 韩语自然女声 한국어 (免费)",
        edge_male_label="InJoon · 韩语男声 한국어 (免费)",
        script_length_hint="12~24 Korean Hangul characters (한국어)",
        is_space_delimited=True,
    ),
    LanguageSpec(
        code="ja-JP",
        label="日语（日本語）",
        native_name="日本語",
        english_name="Japanese",
        region_hint="日本 TikTok",
        native_audio_desc="natural, clear standard Japanese (日本語)",
        voice_desc="clear bright friendly Japanese female e-commerce presenter voice",
        minimax_language_boost="Japanese",
        default_edge_female="ja-JP-NanamiNeural",
        default_edge_male="ja-JP-KeitaNeural",
        edge_female_label="Nanami · 日语甜美女声 日本語 (免费)",
        edge_male_label="Keita · 日语男声 日本語 (免费)",
        script_length_hint="14~28 Japanese characters (日本語)",
        is_space_delimited=False,
    ),
    LanguageSpec(
        code="de-DE",
        label="德语（Deutsch）",
        native_name="Deutsch",
        english_name="German",
        region_hint="德国 / 德语区",
        native_audio_desc="natural, clear standard German (Deutsch)",
        voice_desc="clear bright friendly German female e-commerce presenter voice",
        minimax_language_boost="German",
        default_edge_female="de-DE-KatjaNeural",
        default_edge_male="de-DE-ConradNeural",
        edge_female_label="Katja · 德语女声 Deutsch (免费)",
        edge_male_label="Conrad · 德语男声 Deutsch (免费)",
        script_length_hint="8~14 German words (Deutsch)",
        is_space_delimited=True,
    ),
    LanguageSpec(
        code="ms-MY",
        label="马来语（Bahasa Melayu）",
        native_name="Bahasa Melayu",
        english_name="Malay",
        region_hint="马来西亚 TikTok",
        native_audio_desc="natural, clear Malaysian Malay (Bahasa Melayu)",
        voice_desc="clear bright friendly Malay female e-commerce presenter voice",
        minimax_language_boost="Malay",
        default_edge_female="ms-MY-YasminNeural",
        default_edge_male="ms-MY-OsmanNeural",
        edge_female_label="Yasmin · 马来语女声 Bahasa Melayu (免费)",
        edge_male_label="Osman · 马来语男声 Bahasa Melayu (免费)",
        script_length_hint="8~15 Malay words (Bahasa Melayu)",
        is_space_delimited=True,
    ),
    LanguageSpec(
        code="th-TH",
        label="泰语（ภาษาไทย）",
        native_name="ภาษาไทย",
        english_name="Thai",
        region_hint="泰国 TikTok",
        native_audio_desc="natural, clear standard Thai (ภาษาไทย)",
        voice_desc="clear bright friendly Thai female e-commerce presenter voice",
        minimax_language_boost="Thai",
        default_edge_female="th-TH-PremwadeeNeural",
        default_edge_male="th-TH-NiwatNeural",
        edge_female_label="Premwadee · 泰语女声 ภาษาไทย (免费)",
        edge_male_label="Niwat · 泰语男声 ภาษาไทย (免费)",
        script_length_hint="concise natural Thai phrase for 3~5 seconds",
        is_space_delimited=False,
    ),
    LanguageSpec(
        code="vi-VN",
        label="越南语（Tiếng Việt）",
        native_name="Tiếng Việt",
        english_name="Vietnamese",
        region_hint="越南 TikTok",
        native_audio_desc="natural, clear Vietnamese (Tiếng Việt)",
        voice_desc="clear bright friendly Vietnamese female e-commerce presenter voice",
        minimax_language_boost="Vietnamese",
        default_edge_female="vi-VN-HoaiMyNeural",
        default_edge_male="vi-VN-NamMinhNeural",
        edge_female_label="HoaiMy · 越南语女声 Tiếng Việt (免费)",
        edge_male_label="NamMinh · 越南语男声 Tiếng Việt (免费)",
        script_length_hint="10~18 Vietnamese words (Tiếng Việt)",
        is_space_delimited=True,
    ),
    LanguageSpec(
        code="id-ID",
        label="印尼语（Bahasa Indonesia）",
        native_name="Bahasa Indonesia",
        english_name="Indonesian",
        region_hint="印尼 TikTok",
        native_audio_desc="natural, clear Indonesian (Bahasa Indonesia)",
        voice_desc="clear bright friendly Indonesian female e-commerce presenter voice",
        minimax_language_boost="Indonesian",
        default_edge_female="id-ID-GadisNeural",
        default_edge_male="id-ID-ArdiNeural",
        edge_female_label="Gadis · 印尼语女声 Bahasa Indonesia (免费)",
        edge_male_label="Ardi · 印尼语男声 Bahasa Indonesia (免费)",
        script_length_hint="8~15 Indonesian words (Bahasa Indonesia)",
        is_space_delimited=True,
    ),
    LanguageSpec(
        code="es-ES",
        label="西班牙语（Español）",
        native_name="Español",
        english_name="Spanish",
        region_hint="西班牙 / 拉美",
        native_audio_desc="natural, clear Spanish (Español)",
        voice_desc="clear bright friendly Spanish female e-commerce presenter voice",
        minimax_language_boost="Spanish",
        default_edge_female="es-ES-ElviraNeural",
        default_edge_male="es-ES-AlvaroNeural",
        edge_female_label="Elvira · 西班牙语女声 Español (免费)",
        edge_male_label="Alvaro · 西班牙语男声 Español (免费)",
        script_length_hint="8~15 Spanish words (Español)",
        is_space_delimited=True,
    ),
    LanguageSpec(
        code="fr-FR",
        label="法语（Français）",
        native_name="Français",
        english_name="French",
        region_hint="法国 / 法语区",
        native_audio_desc="natural, clear French (Français)",
        voice_desc="clear bright friendly French female e-commerce presenter voice",
        minimax_language_boost="French",
        default_edge_female="fr-FR-DeniseNeural",
        default_edge_male="fr-FR-HenriNeural",
        edge_female_label="Denise · 法语女声 Français (免费)",
        edge_male_label="Henri · 法语男声 Français (免费)",
        script_length_hint="8~15 French words (Français)",
        is_space_delimited=True,
    ),
)

_BY_CODE: dict[str, LanguageSpec] = {s.code.lower(): s for s in LANGUAGE_SPECS}
_BY_PREFIX: dict[str, LanguageSpec] = {}
for _s in LANGUAGE_SPECS:
    _BY_PREFIX.setdefault(_s.code.split("-")[0].lower(), _s)


def get_language_spec(language: str | None, platform: str | None = None) -> LanguageSpec:
    """根据语言代码（支持 zh-CN / ko / ko-KR / de / ja / ms 等）解析唯一 LanguageSpec。"""
    raw = (language or "").strip().lower().replace("_", "-")
    if raw in _BY_CODE:
        return _BY_CODE[raw]
    prefix = raw.split("-")[0] if raw else ""
    if prefix in _BY_PREFIX:
        return _BY_PREFIX[prefix]
    if (platform or "").strip().lower() == "tiktok":
        return _BY_CODE["en-us"]
    return _BY_CODE["zh-cn"]


def default_edge_voice_for_language(language: str | None, platform: str | None = None, gender: str = "female") -> str:
    spec = get_language_spec(language, platform=platform)
    return spec.default_edge_male if gender == "male" else spec.default_edge_female


def build_edge_voice_catalog() -> list[dict[str, Any]]:
    """返回覆盖全部支持语种的免费 Edge-TTS 音色目录（供 /api/drama/voices 与前端下拉使用）。"""
    items: list[dict[str, Any]] = [
        {"id": "zh-CN-XiaoxiaoNeural", "label": "晓晓 · 中文灵动女主声线 (免费)", "gender": "female", "language": "zh-CN"},
        {"id": "zh-CN-XiaoyiNeural", "label": "晓伊 · 中文甜美娇嗔女声 (免费)", "gender": "female", "language": "zh-CN"},
        {"id": "zh-CN-YunxiNeural", "label": "云希 · 中文沉稳男声 (免费)", "gender": "male", "language": "zh-CN"},
        {"id": "zh-CN-YunjianNeural", "label": "云健 · 中文带货旁白男声 (免费)", "gender": "male", "language": "zh-CN"},
    ]
    for spec in LANGUAGE_SPECS:
        if spec.code == "zh-CN":
            continue
        items.append(
            {
                "id": spec.default_edge_female,
                "label": spec.edge_female_label,
                "gender": "female",
                "language": spec.code,
            }
        )
        items.append(
            {
                "id": spec.default_edge_male,
                "label": spec.edge_male_label,
                "gender": "male",
                "language": spec.code,
            }
        )
    return items


def build_language_options_payload() -> list[dict[str, Any]]:
    return [
        {
            "code": s.code,
            "label": s.label,
            "native_name": s.native_name,
            "english_name": s.english_name,
            "region_hint": s.region_hint,
            "default_edge_voice": s.default_edge_female,
            "minimax_language_boost": s.minimax_language_boost,
            "is_tiktok_supported": s.is_tiktok_supported,
        }
        for s in LANGUAGE_SPECS
    ]


def build_mock_narrations_for_language(product_name: str, product_description: str, language: str | None) -> list[str]:
    """为 MOCK_AI_MODE 与自动化 TDD 提供地道的多语种分镜口播文案。"""
    spec = get_language_spec(language)
    code = spec.code
    if code == "zh-CN":
        short_sell = (product_description[:18] + "…") if len(product_description) > 18 else (product_description or "高颜值实用好物")
        return [
            f"刷到赚到！这款{product_name}真的太绝了",
            f"近距离看质感，{short_sell}，上手体验直接拉满",
            f"现在点击下方小黄车，把{product_name}带回家！",
        ]
    if code == "ko-KR":
        return [
            f"스크롤 멈추세요! 요즘 핫한 {product_name} 직접 써봤어요!",
            f"가까이서 보면 퀄리티가 달라요, 매일 쓰기 딱 편해요.",
            f"지금 아래 링크 눌러서 {product_name} 특가로 만나보세요!",
        ]
    if code == "ja-JP":
        return [
            f"ちょっと待って！話題の{product_name}、本当におすすめです！",
            f"細部までこだわりの使いやすさ、毎日がもっと快適になります。",
            f"今すぐ下のリンクから{product_name}をチェックしてね！",
        ]
    if code == "de-DE":
        return [
            f"Nicht weiterscrollen! Schau dir dieses {product_name} an!",
            f"Super praktisch im Alltag und extrem hochwertig verarbeitet.",
            f"Tippe jetzt auf den Link und sichere dir dein {product_name}!",
        ]
    if code == "ms-MY":
        return [
            f"Jangan scroll dulu! Tengok {product_name} yang tengah viral ni!",
            f"Memang senang guna dan sangat berkualiti untuk kegunaan harian.",
            f"Tekan beg kuning sekarang untuk dapatkan {product_name} hari ini!",
        ]
    if code == "th-TH":
        return [
            f"หยุดเลื่อนก่อน! มาดู {product_name} ตัวดังที่ทุกคนตามหากันค่ะ",
            f"ใช้งานง่ายมาก คุณภาพดีเกินราคา ตอบโจทย์ทุกวันเลยค่ะ",
            f"กดตะกร้าด้านล่างตอนนี้เลย รับโปรพิเศษสำหรับ {product_name}!",
        ]
    if code == "vi-VN":
        return [
            f"Đừng lướt qua! Xem ngay {product_name} đang cực hot này nhé!",
            f"Thiết kế tinh tế, dùng cực êm và tiện lợi mỗi ngày.",
            f"Bấm vào giỏ hàng bên dưới để chốt đơn {product_name} ngay hôm nay!",
        ]
    if code == "id-ID":
        return [
            f"Jangan di-scroll dulu! Lihat {product_name} yang lagi viral ini!",
            f"Praktis banget dipakai sehari-hari, kualitasnya beneran premium.",
            f"Klik keranjang kuning sekarang buat dapetin promo {product_name}!",
        ]
    if code == "es-ES":
        return [
            f"¡No sigas bajando! Mira este {product_name} que es tendencia.",
            f"Súper práctico y de gran calidad para tu rutina diaria.",
            f"¡Toca el enlace ahora y llévate tu {product_name} hoy!",
        ]
    if code == "fr-FR":
        return [
            f"Ne scrollez pas ! Découvrez ce {product_name} ultra pratique.",
            f"Une finition impeccable qui simplifie vraiment votre quotidien.",
            f"Cliquez sur le lien ci-dessous pour commander votre {product_name} !",
        ]
    return [
        f"Stop scrolling! Meet the viral {product_name}.",
        "Watch how effortlessly it upgrades your daily routine.",
        "Tap the link now for today's exclusive deal!",
    ]
