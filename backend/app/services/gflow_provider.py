"""Google Flow CLI (gflow-cli) 免费积分视频生成适配层。

核心工程护栏：
1. 严格进程级串行互斥锁（asyncio.Lock）+ 调用冷却间隔，防止多 Worker 并发拉起 Chrome 触发 Google 风控；
2. 精确映射 gflow-cli v0.106+ 参数：--initial-frame / --end-frame / --aspect / --out-file / --json；
3. 错误精准分级（GFlowAuthError 登录过期 vs GFlowQuotaError 积分不足），供 gflow_first 自动平滑回退 MiniMax；
4. 只读状态缓存探测（不消耗积分、未登录时不弹出浏览器），供前端提示用户执行 `gflow auth login --browser chrome`。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from app.core.config import ROOT_DIR, get_settings

logger = logging.getLogger(__name__)

_GFLOW_SERIAL_LOCK = asyncio.Lock()
_GFLOW_LAST_CALL_TS: float = 0.0
_STATUS_CACHE: tuple[float, dict[str, Any]] | None = None
_PROJECT_IDS_CACHE: tuple[float, list[str]] | None = None


def _list_reusable_gflow_project_ids(gflow_bin: Path, ttl_sec: float = 300.0, limit: int = 4) -> list[str]:
    """
    自动从 `gflow data list projects` 读取最近有效的 Google Flow Project ID 列表。
    跳过 flow.google.com 首页新建项目按钮（规避 Google 前端改版导致的 ui-selector-drift exit=23），
    并在偶发某项目页面加载慢时支持自动轮换下一项目重试。
    """
    global _PROJECT_IDS_CACHE
    now = time.monotonic()
    if _PROJECT_IDS_CACHE and (now - _PROJECT_IDS_CACHE[0]) < ttl_sec:
        return list(_PROJECT_IDS_CACHE[1])
    pids: list[str] = []
    try:
        res = subprocess.run(
            [str(gflow_bin), "data", "list", "projects"],
            capture_output=True,
            text=True,
            timeout=8,
            env=_gflow_env(),
        )
        for line in (res.stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            obj = json.loads(line)
            pid = str(obj.get("project_id") or "").strip()
            if pid and pid not in pids:
                pids.append(pid)
                if len(pids) >= limit:
                    break
    except Exception:
        pass
    if pids:
        _PROJECT_IDS_CACHE = (now, pids)
    return pids


def _resolve_reusable_gflow_project_id(gflow_bin: Path, ttl_sec: float = 300.0) -> str:
    """兼容旧调用，返回最近一条可复用的 Google Flow Project ID。"""
    pids = _list_reusable_gflow_project_ids(gflow_bin, ttl_sec=ttl_sec, limit=4)
    return pids[0] if pids else ""


class GFlowAPIError(RuntimeError):
    """Google Flow CLI 通用调用异常。"""


class GFlowAuthError(GFlowAPIError):
    """Google Flow 登录态缺失或已过期（需用户在本地执行 gflow auth login --browser chrome）。"""


class GFlowQuotaError(GFlowAPIError):
    """Google Flow 账号积分不足或触发限流。"""


def resolve_gflow_bin() -> Path | None:
    """定位本地已安装的 gflow CLI 可执行文件（注意不 resolve() sys.executable，避免穿透 venv 软链）。"""
    settings = get_settings()
    custom = (settings.gflow_bin_path or "").strip()
    if custom:
        p = Path(custom).expanduser()
        if p.exists():
            return p
    for candidate in (
        Path(sys.executable).parent / "gflow",
        ROOT_DIR / "backend" / ".venv" / "bin" / "gflow",
    ):
        if candidate.exists():
            return candidate
    which_bin = shutil.which("gflow")
    return Path(which_bin) if which_bin else None


def _gflow_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GFLOW_CLI_TELEMETRY"] = "0"
    env.setdefault("NO_COLOR", "1")
    return env


def get_gflow_status_cached(ttl_sec: float = 45.0) -> dict[str, Any]:
    """只读探测本地 gflow 安装与登录 profile 状态（带内存缓存，零积分消耗，不启动浏览器）。
    若云端无本地 gflow-cli 但当前客户已有在线 Mac mini WSS 轻节点，则直接返回边端就绪状态。
    """
    global _STATUS_CACHE
    from app.services.edge_rpc_hub import edge_rpc_hub

    gflow_bin = resolve_gflow_bin()
    edge_sess = edge_rpc_hub.resolve_session()
    if not gflow_bin and edge_sess is not None:
        reported = edge_sess.gflow_status
        if isinstance(reported, dict):
            return {
                "installed": bool(reported.get("installed", True)),
                "auth_ok": bool(reported.get("auth_ok", False)),
                "bin_path": "edge_wss_mac_mini",
                "machine_id": edge_sess.machine_id,
                "active_profile": str(reported.get("active_profile") or ""),
                "active_account": str(reported.get("active_account") or ""),
                "credits": reported.get("credits"),
                "profiles": reported.get("profiles") or [],
                "message": str(reported.get("message") or "已连接客户本地轻节点"),
            }
        return {
            "installed": True,
            "auth_ok": True,
            "bin_path": "edge_wss_mac_mini",
            "machine_id": edge_sess.machine_id,
            "message": "已通过 WSS 边端通道连接客户 Mac mini 轻节点执行 Google Flow (gflow-cli)",
        }

    now = time.monotonic()
    if _STATUS_CACHE and (now - _STATUS_CACHE[0]) < ttl_sec:
        return dict(_STATUS_CACHE[1])

    if not gflow_bin:
        result = {
            "installed": False,
            "auth_ok": False,
            "bin_path": "",
            "message": "未检测到 gflow-cli，请安装后执行 gflow auth login --browser chrome",
        }
        _STATUS_CACHE = (now, result)
        return dict(result)

    try:
        res = subprocess.run(
            [str(gflow_bin), "auth", "list"],
            capture_output=True,
            text=True,
            timeout=10,
            env=_gflow_env(),
        )
        out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        low = out.lower()
        no_profile = (
            res.returncode != 0
            or "no profile" in low
            or "no saved" in low
            or "0 profile" in low
            or "not logged" in low
            or not out
        )
        if no_profile:
            result = {
                "installed": True,
                "auth_ok": False,
                "bin_path": str(gflow_bin),
                "message": "gflow-cli 已安装，待本地终端执行 gflow auth login --browser chrome 完成登录",
            }
        else:
            result = {
                "installed": True,
                "auth_ok": True,
                "bin_path": str(gflow_bin),
                "message": "gflow-cli 已就绪且检测到已保存的 Google Flow 登录会话",
            }
    except Exception as exc:
        result = {
            "installed": True,
            "auth_ok": False,
            "bin_path": str(gflow_bin),
            "message": f"gflow 状态检测异常: {str(exc)[:120]}",
        }

    _STATUS_CACHE = (now, result)
    return dict(result)


_GFLOW_AUDIO_CLAUSE_RE = re.compile(
    r"(?:Sound design|Ambient sound|Audio|Voice timbre|Speaking timing|OFF-SCREEN STUDIO VOICEOVER[^.]*)\s*:[^.\n]*\.?",
    flags=re.IGNORECASE,
)
_GFLOW_VOICE_WORDS_RE = re.compile(
    r"\b(?:clear\s+sweet\s+voice|cheerful\s+voice|sweet\s+voice|warm\s+voice|voiceover|voice|speaking|spoken|"
    r"conversational|dialogue|narration|singing|music|tune|lyrics|audio\s+track)\b",
    flags=re.IGNORECASE,
)


_GFLOW_UNSAFE_ACTING_RE = re.compile(
    r"\b(?:bleeding|blood|bloody|cut\s+flesh|wound|wounded|injury|injured|gore|stab|knife|blade)\b",
    flags=re.IGNORECASE,
)

_TENSE_NEGATIVE_EMOTION_MARKERS = (
    "pain", "wince", "wincing", "hurt", "tense", "tension", "frustrat", "angry", "anger",
    "annoy", "shock", "startl", "upset", "sad", "skeptic", "awkward", "exhaust", "tired",
    "frown", "flinch", "grimace", "defensive", "nervous", "uncomfort", "discomfort", "pinch",
    "痛", "疼", "崩溃", "生气", "皱眉", "惊", "抗拒", "委屈", "尴尬", "紧张", "控诉", "剪到", "受罪", "烦躁", "痛苦",
)


def _is_tense_or_negative_emotion(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in _TENSE_NEGATIVE_EMOTION_MARKERS)


def _sanitize_drama_safe_visual_text(text: str) -> str:
    """保留真实剧情动作与紧张/吃痛/崩溃情绪，但替换易触发安全审核误杀的血腥字眼。"""
    txt = (text or "").strip()
    txt = _GFLOW_AUDIO_CLAUSE_RE.sub(" ", txt)
    txt = _GFLOW_VOICE_WORDS_RE.sub(" ", txt)
    txt = _GFLOW_UNSAFE_ACTING_RE.sub("sudden uncomfortable flinch", txt)
    txt = re.sub(r"流血|出血|剪到肉|割伤|鲜血", "吃痛缩手", txt)
    txt = re.sub(r"\s{2,}", " ", txt).strip(" .;,")
    return txt


def _sanitize_gflow_visual_prompt(
    prompt: str,
    *,
    is_drama: bool = False,
    emotion_tag: str = "",
    is_product_only: bool = False,
    product_lock_prompt: str = "",
) -> str:
    """
    清洗传入 Google Flow (Veo) 的纯视觉提示词：
    - 去除易触发 PUBLIC_ERROR_AUDIO_FILTERED 的音频词；
    - 剧情短剧模式下严禁注入电商“微笑”词，并按真实情绪施加防违和微笑护栏；
    - 纯商品静物镜头强制禁止生烟/雾气/人物幻觉；
    - 含产品展示镜头注入刚体产品外形锁（绝不被截断）。
    """
    txt = _sanitize_drama_safe_visual_text(prompt)
    prod_lock = _sanitize_drama_safe_visual_text(product_lock_prompt)
    if is_product_only:
        if not txt:
            txt = "Smooth slow tabletop commercial camera push-in showcasing the solid electronic personal-care gadget"
        if "no smoke" not in txt.lower():
            txt = (
                f"{txt}. Keep the solid electronic gadget completely dry, intact, and stationary on the surface; "
                "STRICTLY NO smoke, NO steam, NO mist, NO vapor, NO people, NO morphing."
            )
    elif is_drama:
        if not txt:
            txt = "Smooth cinematic narrative shot strictly transitioning between the opening frame and ending frame"
        if _is_tense_or_negative_emotion(f"{txt} {emotion_tag}"):
            txt = (
                f"{txt}. Match the authentic tense, startled, or uncomfortable expressions shown in the frames; "
                "STRICTLY NO smiling, NO laughing, NO cheerful or romantic gaze."
            )
    elif not txt:
        txt = "Smooth gentle commercial showcase camera movement holding the exact product steady in soft natural daylight"
    if prod_lock:
        txt = f"{txt[:700]}. RIGID PRODUCT LOCK: {prod_lock[:600]}."
    if "pure visual cinematography" not in txt.lower():
        txt = f"{txt} Quiet natural room stillness, pure visual cinematography."
    return txt[:1600]


_GFLOW_PG_SAFE_VISUAL_MAP = (
    (re.compile(r"\b(?:silk\s+)?(?:pajamas|pyjamas|sleepwear|nightgown|lingerie)\b", re.IGNORECASE), "cozy casual home loungewear"),
    (re.compile(r"\b(?:king\s+|master\s+)?(?:bed|bedroom|mattress|bedsheet|bedsheets|sheets)\b", re.IGNORECASE), "warm cozy home sofa and living room"),
    (re.compile(r"\b(?:nail\s+clipper|nail\s+clippers|scissors|razor|blade|knife|sharp\s+metal|sharp)\b", re.IGNORECASE), "small handheld grooming tool"),
    (re.compile(r"\b(?:bleeding|blood|bloody|cut\s+flesh|wound|wounded|injury|injured|gore|stab|pinching\s+flesh|hurt\s+finger|painful)\b", re.IGNORECASE), "surprised uncomfortable reaction"),
    (re.compile(r"睡衣|卧室|床上|床单", re.IGNORECASE), "居家休闲服与温馨客厅"),
    (re.compile(r"剪到我肉了|剪到肉|流血|出血|割伤|鲜血|伤人", re.IGNORECASE), "不小心夹到手了"),
)


def _pg_sanitize_text_for_omni_retry(text: str) -> str:
    """将易触发 omni-1.2-flash 安全审核误杀的卧室/睡衣/锋利工具/受伤字眼柔和转译，同时保留真实情绪与核心台词含义。"""
    out = (text or "").strip()
    for pat, repl in _GFLOW_PG_SAFE_VISUAL_MAP:
        out = pat.sub(repl, out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out


def _build_gflow_native_audio_prompt(
    visual_prompt: str,
    spoken_line: str,
    language: str = "zh-CN",
    *,
    is_drama: bool = False,
    emotion_tag: str = "",
    is_voiceover: bool = False,
    is_product_only: bool = False,
    pg_safe: bool = False,
    product_lock_prompt: str = "",
) -> str:
    """
    为 Google Flow (`omni-1.2-flash`) 构建「全程原生人声 + 0ms 对口型 / 原生旁白」干净提示词：
    - 剥离易触发 PUBLIC_ERROR_AUDIO_FILTERED 的背景音乐/BGM/杂项音效词；
    - 旁白/纯商品展示镜（is_voiceover=True 或 is_product_only=True）：明确要求画外音播报，严禁凭空切出说话人脸或商品冒烟；
    - 剧情角色镜（is_drama=True）：严格按首尾帧动作与真实情绪演戏，严禁硬编码“微笑看镜头”；
    - 含产品展示镜头注入独立 `product_lock_prompt` 刚体外形硬锁（永不被前文截断）；
    - pg_safe=True 时对卧室/睡衣/尖锐器物等安全误杀敏感词做温和转译，确保仍在 `omni-1.2-flash` 上保留原生人声出片！
    """
    raw_vis = _pg_sanitize_text_for_omni_retry(visual_prompt) if pg_safe else visual_prompt
    base_vis = _sanitize_drama_safe_visual_text(raw_vis)
    raw_prod_lock = _pg_sanitize_text_for_omni_retry(product_lock_prompt) if pg_safe else product_lock_prompt
    clean_prod_lock = _sanitize_drama_safe_visual_text(raw_prod_lock)
    prod_lock_clause = (
        f" RIGID PRODUCT IDENTITY LOCK: {clean_prod_lock[:520]}."
        if clean_prod_lock
        else ""
    )
    from app.services.language_catalog import get_language_spec

    lang_label = get_language_spec(language).native_audio_desc
    raw_line = _pg_sanitize_text_for_omni_retry(spoken_line) if pg_safe else spoken_line
    clean_line = re.sub(r'["“”\n\r]+', " ", (raw_line or "").strip())

    if is_voiceover or is_product_only:
        if not base_vis:
            base_vis = "Smooth slow commercial camera push-in showcasing the exact solid product from the opening frame to the ending frame"
        prod_guard = (
            " Keep the solid electronic personal-care gadget completely intact, dry, and exact in shape/color; "
            "STRICTLY NO smoke, NO steam, NO mist, NO vapor, NO morphing, and NEVER invent or cut to a talking face."
            if is_product_only
            else " Keep the camera 100% locked on the exact product demonstration and hands shown in the opening and ending frames; NEVER cut to an unrequested talking head."
        )
        if clean_line:
            emo_clean = _sanitize_drama_safe_visual_text(emotion_tag) or "clear energetic commercial"
            out = (
                f"{base_vis[:560]}.{prod_guard}{prod_lock_clause} "
                f"OFF-SCREEN STUDIO VOICEOVER ONLY: a clear off-screen narrator speaks smoothly in {lang_label} with {emo_clean} tone: "
                f'"{clean_line}". '
                "Clean quiet studio room acoustics, natural human narration only."
            )
            return out[:1600]
        return f"{base_vis[:640]}.{prod_guard}{prod_lock_clause} Quiet natural studio ambience.".strip()[:1600]

    if is_drama:
        if not base_vis:
            base_vis = "Cinematic narrative shot strictly transitioning from the opening frame to the ending frame, preserving exact character identities, outfits, and room layout"
        emo_clean = _sanitize_drama_safe_visual_text(
            _pg_sanitize_text_for_omni_retry(emotion_tag) if pg_safe else emotion_tag
        ) or "authentic dramatic"
        tense_guard = (
            " STRICTLY match the tense, startled, or uncomfortable expressions in the opening and ending frames — NO smiling, NO laughing, NO cheerful warmth."
            if _is_tense_or_negative_emotion(f"{visual_prompt} {emotion_tag} {spoken_line}")
            else " Preserve the exact authentic facial expressions and body language shown in the opening and ending frames."
        )
        if clean_line:
            out = (
                f"{base_vis[:560]}.{tense_guard}{prod_lock_clause} "
                f"The speaking character acts naturally with exact synchronized lip movement and {emo_clean} emotion, speaking clearly in {lang_label}: "
                f'"{clean_line}". '
                "Clean quiet indoor room acoustics, natural human dialogue only."
            )
            return out[:1600]
        return f"{base_vis[:640]}.{tense_guard}{prod_lock_clause} Quiet natural indoor ambience.".strip()[:1600]

    if not base_vis:
        base_vis = "Medium shot of the presenter holding the exact product naturally near chest height, warm friendly smile, smooth subtle camera push-in"
    out = (
        f"{base_vis[:560]}.{prod_lock_clause} "
        f"The presenter looks warmly at the camera with natural matching lip movement and speaks clearly in {lang_label}: "
        f'"{clean_line}". '
        "Clean quiet indoor room acoustics, clear solo human speech only."
    )
    return out[:1600]


def _build_ultra_safe_silent_prompt(
    has_end_frame: bool,
    *,
    visual_prompt: str = "",
    is_drama: bool = False,
    emotion_tag: str = "",
    is_product_only: bool = False,
) -> str:
    """
    构建跨模型/过滤降级后的纯静音安全视觉提示词：
    - 绝不向剧情短剧或纯商品特写注入违和的“warm relaxed smile”（彻底修复任务 #26 痛呼镜男女主傻笑的缺陷）；
    - 完整保留剧情动作脉络与真实情绪约束（如痛呼/惊吓/崩溃镜严禁微笑），同时确保 PG-safe 稳定通过 Veo 审核。
    """
    if is_product_only:
        bridge = (
            "Smooth slow cinematic camera push-in connecting the opening frame to the ending frame"
            if has_end_frame
            else "Smooth slow cinematic camera push-in from the opening frame"
        )
        return (
            f"{bridge}, keeping the solid electric personal-care device completely intact, dry, and stationary on the surface in crisp warm lighting. "
            "STRICTLY NO smoke, NO steam, NO mist, NO vapor, NO fire, NO people, NO shape morphing. "
            "Quiet natural studio stillness, pure visual cinematography."
        )

    if is_drama:
        clean_vis = _sanitize_drama_safe_visual_text(visual_prompt)
        tense = _is_tense_or_negative_emotion(f"{clean_vis} {emotion_tag}")
        bridge = (
            "Smooth cinematic narrative shot strictly transitioning from the opening frame to the ending frame, "
            "preserving exact character identities, clothing, lighting, and room layout"
            if has_end_frame
            else "Smooth cinematic narrative shot continuing directly from the opening frame, "
            "preserving exact character identities, clothing, lighting, and room layout"
        )
        action_part = f" Action progression: {clean_vis[:480]}." if clean_vis else ""
        if tense:
            mood_part = (
                " Maintain authentic serious, tense, startled, or uncomfortable facial expressions and reactive body language matching the opening and ending frames. "
                "STRICTLY NO smiling, NO laughing, NO warm romantic gaze."
            )
        else:
            mood_part = (
                " Preserve the exact natural facial expressions and authentic emotional shift shown between the opening and ending frames."
            )
        return (
            f"{bridge}.{action_part}{mood_part} "
            "Quiet natural indoor stillness, pure visual cinematography."
        )[:1200]

    if has_end_frame:
        return (
            "Smooth gentle natural camera push-in smoothly connecting the opening frame to the ending frame, "
            "closed-mouth warm relaxed smile with strictly NO talking and NO lip movement, "
            "subtle posture motion holding the exact product steady in natural daylight. "
            "Quiet natural daylight stillness, pure visual cinematography."
        )
    return (
        "Smooth gentle natural camera push-in from the opening frame, closed-mouth warm relaxed smile "
        "with strictly NO talking and NO lip movement, "
        "subtle calm head nod holding the exact product steady in soft natural daylight. "
        "Quiet natural daylight stillness, pure visual cinematography."
    )


def _fetch_latest_gflow_error_detail(gflow_bin: Path) -> str:
    """当 gflow CLI --json 仅返回 ': null' 时，读取本地 gflow 目录最近一条失败记录还原真实报错（如 PUBLIC_ERROR_AUDIO_FILTERED）。"""
    try:
        res = subprocess.run(
            [str(gflow_bin), "data", "list", "errors"],
            capture_output=True,
            text=True,
            timeout=8,
            env=_gflow_env(),
        )
        first_line = next((ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip().startswith("{")), "")
        if not first_line:
            return ""
        obj = json.loads(first_line)
        err_type = str(obj.get("error_type") or "").strip()
        err_detail = str(obj.get("error_detail") or "").strip()
        return f"{err_type}: {err_detail}".strip(": ")
    except Exception:
        return ""


def _extract_gflow_json_error(stdout_txt: str) -> str:
    """从 gflow --json 的输出中精准提取 error_message / failure_reasons，避免尾部截断丢失真实错误码。"""
    j_start = (stdout_txt or "").find("{")
    if j_start == -1:
        return ""
    try:
        obj = json.loads(stdout_txt[j_start:])
        if not isinstance(obj, dict):
            return ""
        parts: list[str] = []
        em = str(obj.get("error_message") or obj.get("error_detail") or "").strip()
        if em:
            parts.append(em)
        reasons = obj.get("failure_reasons") or []
        if isinstance(reasons, list) and reasons:
            parts.append(", ".join(str(r) for r in reasons if r))
        op_id = str(obj.get("operation_id") or "").strip()
        if op_id and parts:
            parts.append(f"op={op_id}")
        return " | ".join(parts).strip()
    except Exception:
        return ""


def _is_visual_unsafe_error(err_text: str) -> bool:
    low = (err_text or "").lower()
    return any(
        k in low
        for k in (
            "unsafe_generation",
            "public_error_unsafe",
            "prominent_people_filter",
            "prohibited_content",
            "prohibited",
            "policy_violation",
        )
    )


def _is_audio_filtered_error(err_text: str) -> bool:
    low = (err_text or "").lower()
    return any(k in low for k in ("audio_filtered", "public_error_audio", "speech_filtered"))


def _is_waf_or_transient_error(err_text: str, returncode: int = 1) -> bool:
    if returncode in (6, 10, 23, 28):
        return True
    low = (err_text or "").lower()
    return any(
        k in low
        for k in (
            "waf-rejection",
            "waf rejection",
            "unusual_activity",
            "public_error_unusual_activity",
            "http 403",
            "grpc 7",
            "media-download",
            "mediadownloaderror",
            "wire-format",
            "migrated host",
            "error_unhandled",
            "<playwright>",
            "_flow_bootstrap",
            "accountbootstrap",
            "unexpectederror",
            "unexpected error",
            "target closed",
            "browser has been closed",
            "connection reset",
            "econnreset",
            "ui-selector-drift",
            "did not become visible",
            "timeout",
            "timed out",
            '"next_action": "retry"',
            '"next_action":"retry"',
        )
    )


def _is_retryable_gflow_audio_or_gen_error(err_text: str, returncode: int = 1) -> bool:
    if _is_waf_or_transient_error(err_text, returncode):
        return True
    low = (err_text or "").lower()
    return any(
        k in low
        for k in (
            "audio_filtered",
            "public_error_audio",
            "unsafe_generation",
            "public_error_unsafe",
            "prominent_people_filter",
            "prohibited",
            "flow failed the generation",
            "generation-failed",
            "code 3",
            "safety",
            ": null",
        )
    )


def _is_retryable_gflow_ui_error(err_text: str, returncode: int) -> bool:
    low = (err_text or "").lower()
    return returncode in (23, 28) or any(
        k in low
        for k in (
            "ui-selector-drift",
            "did not become visible",
            "timeout",
            "timed out",
            "navigation",
            "target closed",
        )
    )


def _classify_gflow_error(stderr_and_stdout: str, returncode: int, op_label: str = "视频") -> GFlowAPIError:
    low = (stderr_and_stdout or "").lower()
    if any(
        k in low
        for k in (
            "not logged in",
            "no profile",
            "auth login",
            "session expired",
            "unauthenticated",
            "sign in",
            "captcha",
            "recaptcha",
        )
    ):
        return GFlowAuthError(
            "Google Flow 未登录或会话已失效，请在本地终端运行 `gflow auth login --browser chrome` 后重试。"
            f" (detail: {stderr_and_stdout[-240:]})"
        )
    if any(
        k in low
        for k in (
            "insufficient credit",
            "out of credit",
            "not enough credit",
            "quota",
            "rate limit",
            "429",
            "max-credits",
            "credit cap",
        )
    ):
        return GFlowQuotaError(
            f"Google Flow 账号积分不足或触发频控 (exit={returncode}): {stderr_and_stdout[-240:]}"
        )
    if any(
        k in low
        for k in (
            "_bootstrap_and_resolve_locale",
            "_flow_bootstrap",
            "accountbootstrap",
        )
    ):
        return GFlowAPIError(
            "Google Flow 本地 Playwright 初始化连接 labs.google 超时或会话失效（通常是本机代理节点卡顿/断流，或 Flow 登录态过期）。"
            "请先切换稳定的代理节点测试访问 https://labs.google/fx/tools/flow，"
            "必要时在终端执行 `gflow auth login --profile klcandchen` 刷新会话后再点击「重试」（已完成镜头会自动断点续跑）。"
            f" (detail: {stderr_and_stdout[-220:]})"
        )
    return GFlowAPIError(f"Google Flow {op_label}生成失败 (exit={returncode}): {stderr_and_stdout[-350:]}")


class GFlowProvider:
    """基于本地 gflow-cli 驱动 Google Flow 生成免费/订阅积分 Veo 视频（严格串行锁）。"""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.last_clip_has_native_audio: bool = False

    async def generate_video(
        self,
        first_frame_path: Path,
        last_frame_path: Path | None,
        prompt: str,
        duration_sec: int,
        aspect_ratio: str,
        output_video_path: Path,
        prefer_native_audio: bool = False,
        spoken_line: str = "",
        language: str = "zh-CN",
        prefer_omni_model: bool = False,
        is_drama: bool = False,
        emotion_tag: str = "",
        is_product_only: bool = False,
        is_voiceover: bool = False,
        strict_omni_only: bool = False,
        product_lock_prompt: str = "",
    ) -> str:
        """
        调用 `gflow video i2v` 生成视频，返回实际使用的模型名（如 omni-1.2-flash / veo-lite）。
        - 当 prefer_native_audio=True 且提供 spoken_line 时（支持出镜对白与画外旁白 is_voiceover=True）：
          优先使用 `omni-1.2-flash` 原生人声直出；
          若偶发触发 PUBLIC_ERROR_UNSAFE_GENERATION / PUBLIC_ERROR_AUDIO_FILTERED：
          1) **先留在 `omni-1.2-flash` 上用 PG-safe 温和转译词保留原生人声重试（双帧 → 仅首帧）**，尽最大努力保证全片画风与原声完全一致；
          2) 仅在 `strict_omni_only=False` 且 Omni 全部重试均受阻时，才降级到 `veo-lite` / `veo-fast` 纯视觉模式；
             当 `strict_omni_only=True`（产品剧情短剧全程纯 Omni 原声模式）时，严禁混用 `veo-lite` 无声片破坏音画统一！
        """
        global _GFLOW_LAST_CALL_TS
        self.last_clip_has_native_audio = False

        if not first_frame_path or not first_frame_path.exists():
            raise GFlowAPIError(f"首帧参考图不存在: {first_frame_path}")

        output_video_path.parent.mkdir(parents=True, exist_ok=True)
        gflow_aspect = "16:9" if aspect_ratio == "16:9" else "9:16"
        has_end_frame = bool(last_frame_path and last_frame_path.exists())
        drama_mode = bool(is_drama or prefer_omni_model)
        want_native = bool(prefer_native_audio and (spoken_line or "").strip())
        primary_prompt = (
            _build_gflow_native_audio_prompt(
                prompt,
                spoken_line,
                language,
                is_drama=drama_mode,
                emotion_tag=emotion_tag,
                is_voiceover=is_voiceover,
                is_product_only=is_product_only,
                pg_safe=False,
                product_lock_prompt=product_lock_prompt,
            )
            if want_native
            else _sanitize_gflow_visual_prompt(
                prompt,
                is_drama=drama_mode,
                emotion_tag=emotion_tag,
                is_product_only=is_product_only,
                product_lock_prompt=product_lock_prompt,
            )
        )
        pg_safe_native_prompt = (
            _build_gflow_native_audio_prompt(
                prompt,
                spoken_line,
                language,
                is_drama=drama_mode,
                emotion_tag=emotion_tag,
                is_voiceover=is_voiceover,
                is_product_only=is_product_only,
                pg_safe=True,
                product_lock_prompt=product_lock_prompt,
            )
            if want_native
            else ""
        )
        pg_safe_single_frame_native_prompt = (
            _build_gflow_native_audio_prompt(
                prompt,
                spoken_line,
                language,
                is_drama=drama_mode,
                emotion_tag=emotion_tag,
                is_voiceover=is_voiceover,
                is_product_only=is_product_only,
                pg_safe=True,
                product_lock_prompt=product_lock_prompt,
            )
            if want_native
            else ""
        )

        # 优先路由到当前客户在线的 Mac mini 轻节点执行本机 gflow-cli（使用客户独立 Google One 会员与海外代理）
        from app.services.edge_rpc_hub import EdgeRPCError, edge_rpc_hub

        if edge_rpc_hub.has_online_session():
            import base64
            from app.services.cliproxy_provider import _prepare_ref_image_bytes

            ff_bytes, _ = _prepare_ref_image_bytes(first_frame_path)
            lf_b64 = ""
            if has_end_frame and last_frame_path is not None:
                lf_bytes, _ = _prepare_ref_image_bytes(last_frame_path)
                lf_b64 = base64.b64encode(lf_bytes).decode("ascii")

            primary_model = (
                "omni-1.2-flash"
                if (want_native or drama_mode)
                else (getattr(self.settings, "gflow_model", None) or "veo-lite").strip()
            )
            fallback_model = "" if strict_omni_only else ("veo-lite" if primary_model != "veo-lite" else "veo-fast")
            # 允许多任务在客户单台 Mac mini 的 _gflow_lock 上串行排队（单镜自身执行超时仍由 payload.timeout_sec 严格约束）
            edge_timeout = max(1200.0, float(self.settings.gflow_timeout_sec or 300) * 3.0)
            b64_ff = base64.b64encode(ff_bytes).decode("ascii")
            # 云端逐次受控尝试，遇到 WAF / 限流 / 未登录 / 配额错误立即止损，绝不在边端 1 秒内连发 3 次触发风控加剧
            # 注意：若降级到无原生人声的 fallback_model（att_native=False），必须切换为闭嘴静音提示词，
            # 严禁把包含台词/lip-sync 的 prompt 传给无声模型（否则画面乱张嘴 + 后期 TTS 会导致口型与声音严重错位）！
            edge_silent_prompt = _build_ultra_safe_silent_prompt(
                False,
                visual_prompt=prompt,
                is_drama=drama_mode,
                emotion_tag=emotion_tag,
                is_product_only=is_product_only,
            )
            cloud_attempts: list[tuple[str, str, str, bool]] = [(primary_prompt, primary_model, lf_b64, want_native)]
            if pg_safe_native_prompt and pg_safe_native_prompt != primary_prompt:
                cloud_attempts.append((pg_safe_native_prompt, primary_model, "", want_native))
            if fallback_model and fallback_model != primary_model:
                cloud_attempts.append((edge_silent_prompt, fallback_model, "", False))

            res: dict[str, Any] = {}
            last_edge_exc: EdgeRPCError | None = None
            for att_idx, (att_prompt, att_model, att_lf, att_native) in enumerate(cloud_attempts):
                try:
                    res = await edge_rpc_hub.call_edge_failover(
                        "gflow_generate_video",
                        {
                            "prompt": att_prompt,
                            "pg_safe_prompt": "",
                            "aspect_ratio": gflow_aspect,
                            "model": att_model,
                            "fallback_model": "",
                            "want_native_audio": att_native,
                            "strict_omni_only": strict_omni_only,
                            "first_frame_b64": b64_ff,
                            "last_frame_b64": att_lf,
                            "timeout_sec": int(self.settings.gflow_timeout_sec or 300),
                        },
                        timeout_sec=edge_timeout,
                    )
                    last_edge_exc = None
                    break
                except EdgeRPCError as exc:
                    last_edge_exc = exc
                    low_e = str(exc).lower()
                    # WAF 风控、未登录、积分不足、断连或超时均不可通过换提示词解决，立即停止重试保护账号
                    if any(
                        k in low_e
                        for k in (
                            "waf",
                            "unusual_activity",
                            "gflow_auth_error",
                            "auth login",
                            "no profile",
                            "gflow_quota_error",
                            "insufficient credits",
                            "连接已断开",
                            "超时",
                            "无在线",
                        )
                    ) or att_idx + 1 >= len(cloud_attempts):
                        break

            if last_edge_exc is not None:
                msg = str(last_edge_exc)
                low_m = msg.lower()
                if "gflow_auth_error" in low_m or "auth login" in low_m or "登录" in msg:
                    raise GFlowAuthError(msg) from last_edge_exc
                if "gflow_quota_error" in low_m or "积分不足" in msg or "quota" in low_m:
                    raise GFlowQuotaError(msg) from last_edge_exc
                raise GFlowAPIError(f"客户 Mac mini 执行 Google Flow 生视频失败: {msg}") from last_edge_exc

            err_kind = str(res.get("error_kind") or "")
            if err_kind == "auth":
                raise GFlowAuthError(str(res.get("error") or "客户 Mac mini Google Flow 登录已过期"))
            if err_kind == "quota":
                raise GFlowQuotaError(str(res.get("error") or "客户 Mac mini Google Flow 积分不足"))

            artifact_rel = str(res.get("artifact_rel_path") or "").strip()
            video_b64 = str(res.get("video_b64") or "").strip()
            if artifact_rel:
                src_path = (self.settings.storage_root / artifact_rel).resolve()
                if not src_path.exists():
                    raise GFlowAPIError(f"边端上传的 Google Flow 视频产物缺失: {artifact_rel}")
                shutil.copy2(src_path, output_video_path)
            elif video_b64:
                output_video_path.write_bytes(base64.b64decode(video_b64))
            else:
                raise GFlowAPIError("客户 Mac mini 未返回 Google Flow 视频产物")

            self.last_clip_has_native_audio = bool(res.get("has_native_audio", want_native))
            actual_model = str(res.get("model") or primary_model)
            logger.info(
                "Google Flow (Edge Mac mini) 生视频成功: model=%s native_audio=%s bytes=%d",
                actual_model,
                self.last_clip_has_native_audio,
                output_video_path.stat().st_size,
            )
            return actual_model

        gflow_bin = resolve_gflow_bin()
        if not gflow_bin:
            raise GFlowAPIError("未找到本地 gflow CLI 可执行文件，且当前客户无在线 Mac mini 轻节点")
        fallback_silent_prompt = _build_ultra_safe_silent_prompt(
            has_end_frame,
            visual_prompt=prompt,
            is_drama=drama_mode,
            emotion_tag=emotion_tag,
            is_product_only=is_product_only,
        )
        configured_model = (self.settings.gflow_model or "").strip()

        primary_model = configured_model or ("omni-1.2-flash" if (want_native or prefer_omni_model or strict_omni_only) else "")
        fallback_model = "omni-1.2-flash"

        reusable_pids = await asyncio.to_thread(_list_reusable_gflow_project_ids, gflow_bin)

        def _build_cmd(p_text: str, model_arg: str, pid_choice: str, use_end_frame: bool) -> list[str]:
            c: list[str] = [
                str(gflow_bin),
                "video",
                "i2v",
                "--initial-frame",
                str(first_frame_path.resolve()),
            ]
            if use_end_frame and has_end_frame and last_frame_path:
                c.extend(["--end-frame", str(last_frame_path.resolve())])
            c.extend(["--aspect", gflow_aspect])
            if pid_choice:
                c.extend(["--project", pid_choice])
            if model_arg:
                c.extend(["--model", model_arg])
            c.extend(["--out-file", str(output_video_path.resolve()), "--json", p_text])
            return c

        cooldown = max(0.0, float(self.settings.gflow_cooldown_sec or 3.5))
        timeout_sec = max(60, int(self.settings.gflow_timeout_sec or 300))

        single_frame_safe_prompt = _build_ultra_safe_silent_prompt(
            False,
            visual_prompt="",
            is_drama=drama_mode,
            emotion_tag=emotion_tag,
            is_product_only=is_product_only,
        )

        stdout_txt = ""
        combined = ""
        used_native_attempt = False
        used_model_arg = primary_model
        async with _GFLOW_SERIAL_LOCK:
            # Google Flow 内部完整容错梯队（Omni 原声优先保真，绝不轻易降级成无声 Veo 导致多轨音画混乱）：
            # 1) 优先 omni-1.2-flash（原生中文对白/旁白 0ms 对口型 + 统一影调）；
            #    若遇 WAF 403 / Playwright 瞬时异常 / 下载失败，退避换项目同档重试一次，不丢当前模型与原生音频；
            # 2) 若 omni-1.2-flash 遇 PUBLIC_ERROR_UNSAFE_GENERATION / PUBLIC_ERROR_AUDIO_FILTERED：
            #    先留在 omni-1.2-flash 上用 PG-safe 温和转译词保留原生人声重试（双帧 → 仅首帧）！
            # 3) 若 strict_omni_only=True（产品剧情短剧全程纯 Omni 原声模式）：再补一次 omni-1.2-flash 纯画面极简重试，严禁切到 veo-lite 混音；
            #    若 strict_omni_only=False：再跨模型依次切 veo-lite -> veo-fast -> veo-fast（仅首帧）。
            attempt_queue: list[tuple[str, bool, str, bool, str]] = [
                (primary_prompt, want_native, primary_model, has_end_frame, "primary"),
            ]
            queued_keys: set[tuple[str, bool, bool, str]] = {
                (primary_model or "veo-lite", want_native, has_end_frame, "primary")
            }
            waf_retries_used: set[int] = set()
            attempt_idx = 0
            project_cursor = 0

            def _enqueue_unique(p_txt: str, nat: bool, mdl: str, use_ef: bool, tag: str) -> None:
                key = (mdl or "veo-lite", nat, use_ef, tag)
                if key not in queued_keys:
                    queued_keys.add(key)
                    attempt_queue.append((p_txt, nat, mdl, use_ef, tag))

            while attempt_idx < len(attempt_queue):
                p_text, is_native_try, model_arg, use_end_frame, stage_tag = attempt_queue[attempt_idx]
                if _GFLOW_LAST_CALL_TS > 0 and cooldown > 0:
                    elapsed = time.monotonic() - _GFLOW_LAST_CALL_TS
                    if elapsed < cooldown:
                        await asyncio.sleep(cooldown - elapsed)

                pid_choice = reusable_pids[project_cursor % len(reusable_pids)] if reusable_pids else ""
                project_cursor += 1
                logger.info(
                    "启动 Google Flow CLI 串行视频生成(尝试 %d/%d, tag=%s, native_audio=%s): aspect=%s has_end_frame=%s model=%s project=%s",
                    attempt_idx + 1,
                    max(len(attempt_queue), 2),
                    stage_tag,
                    is_native_try,
                    gflow_aspect,
                    use_end_frame,
                    model_arg or "veo-lite(default)",
                    pid_choice[:8] if pid_choice else "new",
                )
                timed_out_attempt = False
                try:
                    proc = await asyncio.create_subprocess_exec(
                        *_build_cmd(p_text, model_arg, pid_choice, use_end_frame),
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=_gflow_env(),
                    )
                    try:
                        raw_out, raw_err = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.communicate()
                        timed_out_attempt = True
                        raw_out, raw_err = b"", f"Google Flow 视频生成超时（>{timeout_sec}s）".encode("utf-8")
                finally:
                    _GFLOW_LAST_CALL_TS = time.monotonic()

                stdout_txt = (raw_out or b"").decode("utf-8", errors="ignore").strip()
                stderr_txt = (raw_err or b"").decode("utf-8", errors="ignore").strip()
                json_err = _extract_gflow_json_error(stdout_txt)
                combined = json_err or f"{stdout_txt}\n{stderr_txt}".strip()
                rc = 28 if timed_out_attempt else (proc.returncode if proc.returncode is not None else 1)

                if not timed_out_attempt and rc == 0:
                    used_native_attempt = is_native_try
                    used_model_arg = model_arg
                    break

                if not timed_out_attempt and not json_err and (not combined or ": null" in combined or combined.strip() in ("null", "{}")):
                    catalog_detail = await asyncio.to_thread(_fetch_latest_gflow_error_detail, gflow_bin)
                    if catalog_detail:
                        combined = catalog_detail

                err_obj = _classify_gflow_error(combined, rc)
                if (
                    not isinstance(err_obj, (GFlowAuthError, GFlowQuotaError))
                    and _is_retryable_gflow_audio_or_gen_error(combined, rc)
                ):
                    # Case A：WAF 403 / Playwright bootstrap 瞬时崩溃 / 媒体下载或超时 -> 充裕退避冷却后换项目同档重试一次，不丢当前模型与原生音频
                    if _is_waf_or_transient_error(combined, rc) and attempt_idx not in waf_retries_used:
                        waf_retries_used.add(attempt_idx)
                        backoff_s = min(12.0, max(cooldown, 8.0)) if cooldown > 0 else 0.0
                        logger.warning(
                            "Google Flow 遇瞬时 Playwright/WAF/慢网受阻 (%s)，退避 %.1fs 后切换项目重试当前档 (%s)...",
                            combined[:180],
                            backoff_s,
                            model_arg or "veo-lite",
                        )
                        if backoff_s > 0:
                            await asyncio.sleep(backoff_s)
                        continue

                    # Case B：内容安全或音频过滤误杀
                    if want_native and pg_safe_native_prompt:
                        # 优先留在 omni-1.2-flash 上用 PG-safe 温和词保留原生人声重试（先双帧，再仅首帧），不轻言放弃原生对口型！
                        _enqueue_unique(pg_safe_native_prompt, True, "omni-1.2-flash", has_end_frame, "omni_pg_native")
                        if has_end_frame and pg_safe_single_frame_native_prompt:
                            _enqueue_unique(pg_safe_single_frame_native_prompt, True, "omni-1.2-flash", False, "omni_pg_native_single")

                    if strict_omni_only:
                        # 全程纯 Omni 原声模式：若本来就需要原生人声，绝不再白跑第 4/5 次无声纯视觉重试（既无声音又浪费浏览器启动时间，交给外层自动重绘得体首帧后再调有声 Omni！）；
                        # 仅当本镜原本就是无台词空镜（not want_native）时才补极简画面重试。
                        if not want_native:
                            _enqueue_unique(fallback_silent_prompt, False, "omni-1.2-flash", has_end_frame, "omni_safe_visual")
                            if has_end_frame:
                                _enqueue_unique(single_frame_safe_prompt, False, "omni-1.2-flash", False, "omni_safe_visual_single")
                    elif _is_visual_unsafe_error(combined) or _is_audio_filtered_error(combined):
                        _enqueue_unique(fallback_silent_prompt, False, "veo-lite", has_end_frame, "veo_lite_safe")
                        _enqueue_unique(fallback_silent_prompt, False, "veo-fast", has_end_frame, "veo_fast_safe")
                        if has_end_frame:
                            _enqueue_unique(single_frame_safe_prompt, False, "veo-fast", False, "veo_fast_single")
                    else:
                        if (model_arg or "") != fallback_model or is_native_try:
                            _enqueue_unique(fallback_silent_prompt, False, fallback_model, has_end_frame, "omni_safe_visual")
                        _enqueue_unique(fallback_silent_prompt, False, "veo-lite", has_end_frame, "veo_lite_safe")
                        _enqueue_unique(fallback_silent_prompt, False, "veo-fast", has_end_frame, "veo_fast_safe")
                        if has_end_frame:
                            _enqueue_unique(single_frame_safe_prompt, False, "veo-fast", False, "veo_fast_single")

                    if attempt_idx + 1 < len(attempt_queue):
                        next_item = attempt_queue[attempt_idx + 1]
                        next_model = next_item[2] or "veo-lite"
                        next_ef = next_item[3]
                        next_nat = next_item[1]
                        logger.warning(
                            "Google Flow 第 %d 次生成受阻 (%s)，自动切换 %s (%s · %s) 重试...",
                            attempt_idx + 1,
                            combined[:220],
                            next_model,
                            "首尾帧" if next_ef else "仅首帧",
                            "保留原生人声" if next_nat else "纯视觉",
                        )
                        attempt_idx += 1
                        continue
                raise err_obj

        # 解析 JSON 输出（如果 gflow 写入了其他路径则拷贝到 output_video_path）
        parsed: dict[str, Any] = {}
        j_start = stdout_txt.find("{")
        if j_start != -1:
            try:
                parsed = json.loads(stdout_txt[j_start:])
            except Exception:
                parsed = {}

        if not output_video_path.exists() or output_video_path.stat().st_size < 4096:
            alt_path = parsed.get("output_path") or parsed.get("file") or parsed.get("path")
            if alt_path and Path(str(alt_path)).exists():
                shutil.copyfile(Path(str(alt_path)), output_video_path)

        if not output_video_path.exists() or output_video_path.stat().st_size < 4096:
            raise GFlowAPIError(f"Google Flow 执行返回 0 但未生成有效 MP4 文件: {combined[-300:]}")

        self.last_clip_has_native_audio = used_native_attempt
        model_name = str(
            (parsed.get("request") or {}).get("model")
            or parsed.get("model")
            or used_model_arg
            or "veo-lite"
        )
        logger.info(
            "Google Flow 视频生成成功: model=%s native_audio=%s bytes=%d",
            model_name,
            self.last_clip_has_native_audio,
            output_video_path.stat().st_size,
        )
        return model_name

    async def generate_image(
        self,
        prompt: str,
        ref_image_paths: list[Path] | None = None,
        aspect_ratio: str = "9:16",
        base_frame_path: Path | None = None,
        model: str = "nano2.1",
    ) -> tuple[bytes, str]:
        """
        调用 `gflow image t2i` / `gflow image i2i` 使用 Google Flow 免费积分生成高质量商业图片（Nano Banana 2.1，最多 10 张参考图融合）。
        完全不消耗 Google AI Studio API 余额，且共享进程级串行锁防风控。
        返回：(jpeg_bytes, actual_model_name)
        """
        global _GFLOW_LAST_CALL_TS
        from app.services.cliproxy_provider import _normalize_to_jpeg, _prepare_ref_image_bytes

        # 去重保持精确参考图编号顺序（base_frame_path 优先作为 Image 1，上限 10 张与 nano2.1 对齐）
        ordered_refs: list[Path] = []
        seen: set[str] = set()
        if base_frame_path and base_frame_path.exists():
            key = str(base_frame_path.resolve())
            seen.add(key)
            ordered_refs.append(base_frame_path)
        for p in (ref_image_paths or []):
            if p and p.exists():
                key = str(p.resolve())
                if key not in seen:
                    seen.add(key)
                    ordered_refs.append(p)
            if len(ordered_refs) >= 10:
                break

        ar = (aspect_ratio or "9:16").strip()
        gflow_aspect = ar if ar in ("9:16", "16:9", "1:1", "4:3", "3:4") else "9:16"
        clean_prompt = (prompt or "High-end commercial cinematic still photograph").strip()
        if len(clean_prompt) > 2400:
            clean_prompt = clean_prompt[:2400]
        img_model = (model or "nano2.1").strip()

        # 优先路由到当前客户在线的 Mac mini 轻节点执行本机 gflow-cli 生图
        from app.services.edge_rpc_hub import EdgeRPCError, edge_rpc_hub

        if edge_rpc_hub.has_online_session():
            import base64

            refs_b64: list[str] = []
            for rp in ordered_refs:
                rb, _ = _prepare_ref_image_bytes(rp)
                refs_b64.append(base64.b64encode(rb).decode("ascii"))
            edge_timeout = max(900.0, float(self.settings.gflow_timeout_sec or 300) * 2.5)
            try:
                res = await edge_rpc_hub.call_edge_failover(
                    "gflow_generate_image",
                    {
                        "prompt": clean_prompt,
                        "aspect_ratio": gflow_aspect,
                        "model": img_model,
                        "refs_b64": refs_b64,
                        "timeout_sec": int(self.settings.gflow_timeout_sec or 300),
                    },
                    timeout_sec=edge_timeout,
                )
            except EdgeRPCError as exc:
                msg = str(exc)
                low_m = msg.lower()
                if "gflow_auth_error" in low_m or "auth login" in low_m or "登录" in msg:
                    raise GFlowAuthError(msg) from exc
                if "gflow_quota_error" in low_m or "积分不足" in msg or "quota" in low_m:
                    raise GFlowQuotaError(msg) from exc
                raise GFlowAPIError(f"客户 Mac mini 执行 Google Flow 生图失败: {msg}") from exc

            artifact_rel = str(res.get("artifact_rel_path") or "").strip()
            image_b64 = str(res.get("image_b64") or "").strip()
            if artifact_rel:
                src_path = (self.settings.storage_root / artifact_rel).resolve()
                if not src_path.exists():
                    raise GFlowAPIError(f"边端上传的 Google Flow 图片产物缺失: {artifact_rel}")
                raw_img = src_path.read_bytes()
            elif image_b64:
                raw_img = base64.b64decode(image_b64)
            else:
                raise GFlowAPIError("客户 Mac mini 未返回 Google Flow 图片产物")

            jpeg_bytes = _normalize_to_jpeg(raw_img, aspect_ratio=gflow_aspect)
            actual_model = str(res.get("model") or img_model)
            logger.info("Google Flow (Edge Mac mini) 生图成功: model=%s bytes=%d", actual_model, len(jpeg_bytes))
            return jpeg_bytes, actual_model

        gflow_bin = resolve_gflow_bin()
        if not gflow_bin:
            raise GFlowAPIError("未找到本地 gflow CLI 可执行文件，且当前客户无在线 Mac mini 轻节点")

        cooldown = max(0.0, float(self.settings.gflow_cooldown_sec or 3.5))
        timeout_sec = max(60, int(self.settings.gflow_timeout_sec or 300))

        reusable_pids = await asyncio.to_thread(_list_reusable_gflow_project_ids, gflow_bin)
        max_attempts = 4

        with tempfile.TemporaryDirectory(prefix="gflow_img_") as tmp_dir:
            out_file = Path(tmp_dir) / "generated.jpg"
            subcmd = "i2i" if ordered_refs else "t2i"

            def _build_img_cmd(pid_choice: str, active_refs: list[Path]) -> list[str]:
                c: list[str] = [
                    str(gflow_bin),
                    "image",
                    "i2i" if active_refs else "t2i",
                    "--model",
                    img_model,
                    "--aspect",
                    gflow_aspect,
                    "--out-file",
                    str(out_file),
                    "--json",
                ]
                if pid_choice:
                    c.extend(["--project", pid_choice])
                for rp in active_refs:
                    c.extend(["--ref", str(rp.resolve())])
                c.append(clean_prompt)
                return c

            stdout_txt = ""
            combined = ""
            async with _GFLOW_SERIAL_LOCK:
                for attempt_idx in range(max_attempts):
                    if _GFLOW_LAST_CALL_TS > 0 and cooldown > 0:
                        elapsed = time.monotonic() - _GFLOW_LAST_CALL_TS
                        if elapsed < cooldown:
                            await asyncio.sleep(cooldown - elapsed)

                    pid_choice = reusable_pids[attempt_idx % len(reusable_pids)] if reusable_pids else ""
                    # 若前两次多图上传均遇瞬时 exit=10 / 超时，第 3 次起自动精简至核心 ≤4 张参考图降低上传压力
                    active_refs = ordered_refs[:4] if (attempt_idx >= 2 and len(ordered_refs) > 4) else ordered_refs
                    cmd = _build_img_cmd(pid_choice, active_refs)
                    logger.info(
                        "启动 Google Flow CLI 串行生图 (%s, 尝试 %d/%d): model=%s aspect=%s refs=%d project=%s",
                        "i2i" if active_refs else "t2i",
                        attempt_idx + 1,
                        max_attempts,
                        img_model,
                        gflow_aspect,
                        len(active_refs),
                        pid_choice[:8] if pid_choice else "new",
                    )
                    timed_out_img = False
                    try:
                        proc = await asyncio.create_subprocess_exec(
                            *cmd,
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.PIPE,
                            env=_gflow_env(),
                        )
                        try:
                            raw_out, raw_err = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
                        except asyncio.TimeoutError:
                            proc.kill()
                            await proc.communicate()
                            timed_out_img = True
                            raw_out, raw_err = b"", f"Google Flow 生图超时（>{timeout_sec}s）".encode("utf-8")
                    finally:
                        _GFLOW_LAST_CALL_TS = time.monotonic()

                    stdout_txt = (raw_out or b"").decode("utf-8", errors="ignore").strip()
                    stderr_txt = (raw_err or b"").decode("utf-8", errors="ignore").strip()
                    json_err = _extract_gflow_json_error(stdout_txt)
                    combined = json_err or f"{stdout_txt}\n{stderr_txt}".strip()
                    rc = 28 if timed_out_img else (proc.returncode if proc.returncode is not None else 1)

                    if not timed_out_img and rc == 0:
                        break

                    if not timed_out_img and not json_err and (not combined or combined.strip() in (": null", "null", "{}")):
                        catalog_detail = await asyncio.to_thread(_fetch_latest_gflow_error_detail, gflow_bin)
                        if catalog_detail:
                            combined = catalog_detail

                    err_obj = _classify_gflow_error(combined, rc, op_label="图片")
                    if (
                        attempt_idx < max_attempts - 1
                        and not isinstance(err_obj, (GFlowAuthError, GFlowQuotaError))
                        and (
                            _is_waf_or_transient_error(combined, rc)
                            or _is_retryable_gflow_ui_error(combined, rc)
                            or rc in (1, 6, 10, 23, 28)
                        )
                    ):
                        wait_s = 3.0 + attempt_idx * 2.0
                        logger.warning(
                            "Google Flow 生图遇到瞬时受阻/可重试错误 (exit=%s, detail=%s)，%.1f 秒后轮换项目重试 (%d/%d)...",
                            rc,
                            combined[:180],
                            wait_s,
                            attempt_idx + 2,
                            max_attempts,
                        )
                        await asyncio.sleep(wait_s)
                        continue
                    raise err_obj

            parsed: dict[str, Any] = {}
            j_start = stdout_txt.find("{")
            if j_start != -1:
                try:
                    parsed = json.loads(stdout_txt[j_start:])
                except Exception:
                    parsed = {}

            resolved_img: Path | None = out_file if (out_file.exists() and out_file.stat().st_size > 1024) else None
            if resolved_img is None:
                candidates: list[Any] = [
                    parsed.get("local_path"),
                    parsed.get("output_path"),
                    parsed.get("file"),
                    parsed.get("path"),
                ]
                for item in (parsed.get("files") or parsed.get("images") or parsed.get("outputs") or []):
                    if isinstance(item, str):
                        candidates.append(item)
                    elif isinstance(item, dict):
                        candidates.append(item.get("local_path") or item.get("path") or item.get("file"))
                for c in candidates:
                    if c and Path(str(c)).exists() and Path(str(c)).stat().st_size > 1024:
                        resolved_img = Path(str(c))
                        break

            if resolved_img is None:
                raise GFlowAPIError(f"Google Flow 生图返回 0 但未找到输出图片文件: {combined[-300:]}")

            raw_bytes = resolved_img.read_bytes()
            jpeg_bytes = _normalize_to_jpeg(raw_bytes, aspect_ratio=gflow_aspect)
            actual_model = str(
                (parsed.get("request") or {}).get("model")
                or parsed.get("model")
                or img_model
            )
            logger.info(
                "Google Flow 生图成功: mode=%s model=%s refs=%d bytes=%d",
                subcmd,
                actual_model,
                len(ordered_refs),
                len(jpeg_bytes),
            )
            return jpeg_bytes, actual_model
