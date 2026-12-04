"""美区 TikTok Shop 平台风控政策共享知识库（2026 年 12 月版）与创作前 6 道合规预检引擎。

基于用户提供的《TikTok Shop 美区平台风控政策整理（截至 2026 年 12 月）》提炼，提供：
1. `seed_us_tiktok_risk_policy_kb(db)`：幂等预装 6 份结构化美区风控共享文档（`client_id=NULL, is_shared=True`）；
2. `run_us_tiktok_compliance_preflight(...)`：创作前/发布前 6 大美区红线实时预检（药用/功效声明、禁限售成分、
   母婴童模禁令、Buyer PII/站外引流、SNAD 货不对板夸大、客户自定义违禁词 + 类目法定免责声明提示）。
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import ClientKbDoc

US_TIKTOK_SHARED_POLICY_DOCS: list[dict[str, Any]] = [
    {
        "title": "【美区风控 1/6】AHR 账户健康分（0-1000分 / 180天滚动）与 SPS / CHR 评分红线",
        "tags": ["US_TK", "AHR", "SPS", "CHR", "评分体系"],
        "content_text": (
            "1. AHR（账户健康分，2026年7月1日全面生效）：0-1000分连续曲线，起步200分，按180天滚动窗口计算（扣分挂半年，不再90天清零）。\n"
            "2. 四档处置节点：150分（停新建Listing与大促7天）-> 100分（延长14天+削减直播流量+移出Shop Tab）-> 50分（28天）-> 0分（永久停用与资金冻结）。\n"
            "3. 加扣分高度不对称：每200单最多+4分（周上限20分），而单次产品合规/侵权扣分可迅速击穿150分红线。\n"
            "4. SPS（店铺表现分 0-5分）：低于3.0将终止联盟计划并拉长结算周期至31天。\n"
            "5. CHR（创作者健康分 0-1000分）：90天内同类违规累计6次即封禁电商权限并冻结佣金（美区联盟贡献60%-70% GMV）。"
        ),
    },
    {
        "title": "【美区风控 2/6】禁限售商品、美妆个护与保健品药用声明红线（§7.1–7.3）",
        "tags": ["US_TK", "禁限售", "药用声明", "FDA", "美妆", "保健品", "母婴"],
        "content_text": (
            "1. 禁止药物和药用功效声明（§7.2）：任何宣称可诊断、治愈、缓解、治疗或预防疾病的文案（cure/treat/heal/prevent disease、漂白皮肤 skin bleaching、防脱发精华 cure hair loss、去屑治疗 anti-dandruff treatment）将被视为未批药物直接拦截或下架。\n"
            "2. 保健品/膳食补充剂（§7.3）：须完成资质预审+类目报备，满足 FDA 设施注册、cGMP（21 CFR Part 111），标签与宣传须附带 FDA 免责声明，严禁含咖啡因/麻黄碱/DHEA等成分。\n"
            "3. 母婴用品禁令（§7.1）：严禁婴儿维生素、磨牙珠串/琥珀出牙嚼器、配重襁褓/同睡枕/床保险杠，且严禁在画面中使用儿童模特展示商品。\n"
            "4. 禁售清单商品（含电子烟/尼古丁/酒精/侵权仿品）无法通过申诉上架。"
        ),
    },
    {
        "title": "【美区风控 3/6】买家个人身份信息（Buyer PII）与严禁站外引流红线（§4.4）",
        "tags": ["US_TK", "Buyer_PII", "站外引流", "封店红线"],
        "content_text": (
            "1. 严禁在视频口播、字幕、贴纸、商品详情或沟通中出现个人联系方式（电话、邮箱、WhatsApp、Telegram、Instagram、独立站 URL）或引导买家跳转站外交易。\n"
            "2. 严禁索取买家 PII（除已授权订单履约外），交易完成且退货期结束后须立即删除或匿名化。\n"
            "3. 触碰 Buyer PII 或站外引流红线将面临店铺暂停经营乃至永久关店。"
        ),
    },
    {
        "title": "【美区风控 4/6】货不对板（SNAD）与过度精修防资金冻结规范（§8.3 / §10.2）",
        "tags": ["US_TK", "SNAD", "货不对板", "锁品", "资金扣留"],
        "content_text": (
            "1. 货不对板（SNAD）与服装/个护过度精修导致实物与宣传严重不符，是触发关停店铺与资金扣留90/180天的高发重灾区。\n"
            "2. 所有 AI 图文与短视频必须开启刚体锁品（严禁 AI 变形、夸大尺寸/材质或虚构不存在的配件/特效）。\n"
            "3. 严禁使用 100% guaranteed / instant miracle 等绝对化虚假承诺文案。"
        ),
    },
    {
        "title": "【美区风控 5/6】多店铺/多账号防关联隔离与每日发布频控（§4.3 / §9.1–9.3 / §10.1–10.2）",
        "tags": ["US_TK", "防关联", "多店铺", "二审", "AI语音限制"],
        "content_text": (
            "1. 平台穿透式识别联系信息、支付银行、运营人员、设备/IP、高度雷同的商品图片和描述；任一账号违规可连带封禁全部关联店铺与达人号。\n"
            "2. 代运营多客户/多店铺必须做到：1客户=1台独立 Mac mini 物理隔离，同一客户下多 TK/亚马逊店按店铺独立绑定静态住宅 IP、独立主播形象、独立脚本变体与每日发布上限。\n"
            "3. 直播规范（§10.1）：2026年5月起直播严禁使用 AI 生成语音、预录音频和电台式脚本播报，数字人画面占比不得超50%。"
        ),
    },
    {
        "title": "【美区风控 6/6】违规申诉时限（30天/15天/12-72h）与三步 POA 证据清单（§5.1–5.4）",
        "tags": ["US_TK", "申诉", "POA", "证据清单"],
        "content_text": (
            "1. 申诉时限：每项违规最多2次申诉（首次30天内，二次15天内）；未立即处置类违规须在12-72小时内快速申诉或整改。\n"
            "2. 证据清单：物流误判备 UPS/FedEx 盖章揽收清单；商品资质备 COA 质检证/进货发票/FDA 注册凭证；知识产权备品牌授权书与六面外观对比图。\n"
            "3. 纠正行动计划（POA）三步结构：客观原因 -> 已采取的补救措施 -> 根治未来的预防方案（如切官方 FBT 仓或上线 AI 预检门禁）。"
        ),
    },
]

_MEDICAL_CLAIM_PATTERNS = [
    r"\b(?:cure|cures|cured|curing)\b",
    r"\b(?:treat|treats|treated|treating)\s+(?:disease|acne|eczema|psoriasis|arthritis|pain|dandruff|infection|cancer|diabetes)\b",
    r"\b(?:prevent|prevents|preventing)\s+(?:disease|cancer|infection|hair\s+loss|aging|alzheimer)\b",
    r"\b(?:diagnose|heal|heals|medical\s+grade\s+cure|clinically\s+proven\s+to\s+cure)\b",
    r"\b(?:skin\s+bleach(?:ing)?|bleach(?:es)?\s+skin|whiten(?:s)?\s+skin\s+permanently)\b",
    r"\b(?:anti[- ]?dandruff\s+treatment|stops?\s+hair\s+loss|regrows?\s+hair)\b",
    r"(?:根治|治愈|治疗疾病|预防疾病|药用功效|漂白皮肤|永久美白|防脱发神效|去屑治疗|消炎杀菌治)",
]

_PROHIBITED_ITEM_PATTERNS = [
    r"\b(?:ephedra|ephedrine|dhea|nicotine|vape|e[- ]?cigarette|tobacco|weighted\s+swaddle|amber\s+teething|crib\s+bumper)\b",
    r"(?:电子烟|尼古丁|麻黄碱|琥珀出牙嚼器|配重襁褓|同睡枕|床保险杠|仿品|高仿|A货)",
]

_CHILD_MODEL_PATTERNS = [
    r"\b(?:baby\s+model|child\s+model|toddler\s+modeling|kid\s+wearing|infant\s+posing)\b",
    r"(?:儿童模特|童模|婴儿模特|宝宝试穿模特)",
]

_OFFPLATFORM_PII_PATTERNS = [
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
    r"\b(?:whatsapp|telegram|wechat|weixin|instagram|insta\s+dm|dm\s+me\s+on|link\s+in\s+bio\s+to\s+buy\s+off|off[- ]?platform)\b",
    r"(?:https?://|www\.)\S+",
    r"\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b",
    r"(?:加微信|私信加V|联系邮箱|独立站下单|站外下单|手机号|电话联系)",
]

_SNAD_EXAGGERATION_PATTERNS = [
    r"\b(?:100%\s+guaranteed|instant\s+miracle|works\s+in\s+1\s+second|never\s+breaks|zero\s+side\s+effects)\b",
    r"(?:100%保证|一秒见效|永久有效|绝对第一|全网最低|永不损坏)",
]


async def seed_us_tiktok_risk_policy_kb(db: AsyncSession) -> int:
    """幂等预装美区 TikTok 平台风控共享知识库文档，返回新增条数。"""
    existing_titles = set(
        (
            await db.scalars(
                select(ClientKbDoc.title).where(ClientKbDoc.is_shared.is_(True), ClientKbDoc.category == "us_tk_policy")
            )
        ).all()
    )
    added = 0
    for item in US_TIKTOK_SHARED_POLICY_DOCS:
        if item["title"] in existing_titles:
            continue
        db.add(
            ClientKbDoc(
                client_id=None,
                category="us_tk_policy",
                title=item["title"],
                content_text=item["content_text"],
                source_type="builtin_seed",
                tags_json=list(item["tags"]),
                is_shared=True,
            )
        )
        added += 1
    if added > 0:
        await db.commit()
    return added


def _find_matches(text: str, patterns: list[str]) -> list[str]:
    hits: list[str] = []
    for pat in patterns:
        for m in re.finditer(pat, text, flags=re.I):
            val = m.group(0).strip()
            if val and val not in hits:
                hits.append(val)
    return hits


def run_us_tiktok_compliance_preflight(
    text: str,
    *,
    product_name: str = "",
    product_category: str = "general",
    client_rules: dict[str, Any] | None = None,
    is_live_stream: bool = False,
) -> dict[str, Any]:
    """
    执行美区 TikTok Shop 创作前/发布前 6 道风控红线预检：
    - 返回 passed, risk_level, score, violations, required_disclaimers, sanitized_suggestion。
    """
    combined = f"{product_name}\n{text or ''}".strip()
    cat = (product_category or "general").strip().lower()
    rules = client_rules or {}
    violations: list[dict[str, Any]] = []
    disclaimers: list[str] = []
    deduction = 0

    # Gate 1: 药用与功效红线 (§7.2)
    med_hits = _find_matches(combined, _MEDICAL_CLAIM_PATTERNS)
    if med_hits:
        deduction += 40
        violations.append(
            {
                "rule_code": "US_TK_MEDICAL_CLAIM",
                "section_ref": "§7.2 禁止药物与药用声明",
                "severity": "blocked",
                "matched_terms": med_hits,
                "message": "命中美区药用/疾病治疗或皮肤漂白等高危功效词，极易触发商品下架与 AHR 重扣分。",
                "fix_suggestion": "改为日常护理与体验描述（如 supports daily comfort / helps maintain clean appearance），严禁出现 cure/treat/prevent/bleach 等词。",
            }
        )

    # Gate 2: 禁售商品与保健品禁用成分 (§7.1 / §7.3)
    prohib_hits = _find_matches(combined, _PROHIBITED_ITEM_PATTERNS)
    if cat == "supplements" and re.search(r"\b(?:caffeine)\b|咖啡因", combined, flags=re.I):
        prohib_hits.append("caffeine/咖啡因(保健品类目禁用)")
    if prohib_hits:
        deduction += 50
        violations.append(
            {
                "rule_code": "US_TK_PROHIBITED_ITEM",
                "section_ref": "§7.1 / §7.3 禁售商品与禁用成分",
                "severity": "blocked",
                "matched_terms": prohib_hits,
                "message": "命中美区禁售商品或保健品禁用成分清单（明确列入禁售清单者无法申诉上架）。",
                "fix_suggestion": "请核实 SKU 合规资质并删除违禁成分/商品描述后再制作视频。",
            }
        )

    # Gate 3: 母婴类目禁止儿童模特出镜 (§7.1)
    child_hits = _find_matches(combined, _CHILD_MODEL_PATTERNS)
    if child_hits or (cat == "baby_maternity" and re.search(r"\b(?:baby|child|kid)\b", combined, flags=re.I) and "model" in combined.lower()):
        deduction += 35
        violations.append(
            {
                "rule_code": "US_TK_BABY_CHILD_MODEL",
                "section_ref": "§7.1 母婴用品禁用儿童模特",
                "severity": "high",
                "matched_terms": child_hits or ["baby/child model"],
                "message": "美区母婴类目禁止使用儿童模特展示商品。",
                "fix_suggestion": "改为纯产品特写或成人手部演示构图，移除儿童出镜描述。",
            }
        )

    # Gate 4: Buyer PII 与站外引流红线 (§4.4)
    pii_hits = _find_matches(combined, _OFFPLATFORM_PII_PATTERNS)
    if pii_hits:
        deduction += 50
        violations.append(
            {
                "rule_code": "US_TK_BUYER_PII_OFFPLATFORM",
                "section_ref": "§4.4 买家 PII 与站外引流红线",
                "severity": "blocked",
                "matched_terms": pii_hits,
                "message": "检测到联系方式、站外社交账号或外部网址，触碰 Buyer PII/引流红线可能导致店铺暂停或永久关店。",
                "fix_suggestion": "删除所有电话/邮箱/WhatsApp/外链 URL，统一改为引导点击 TikTok Shop 黄车（Tap the yellow cart below）。",
            }
        )

    # Gate 5: 货不对板（SNAD）与绝对化夸大承诺 (§8.3 / §10.2)
    snad_hits = _find_matches(combined, _SNAD_EXAGGERATION_PATTERNS)
    if snad_hits:
        deduction += 20
        violations.append(
            {
                "rule_code": "US_TK_SNAD_EXAGGERATION",
                "section_ref": "§8.3 / §10.2 货不对板与夸大宣传",
                "severity": "medium",
                "matched_terms": snad_hits,
                "message": "存在绝对化/奇迹承诺词，易引发买家 SNAD 投诉及 90/180 天资金扣留。",
                "fix_suggestion": "改为客观实拍体验描述，并保持系统刚体锁品开启，确保画面与实物 100% 一致。",
            }
        )

    # Gate 6: 客户自定义违禁词 + 直播 AI 语音提醒 (§10.1) + 类目免责声明 (§7.3)
    custom_words = [str(w).strip() for w in (rules.get("forbidden_words") or []) if str(w).strip()]
    custom_hits = [w for w in custom_words if w.lower() in combined.lower()]
    if custom_hits:
        deduction += 25
        violations.append(
            {
                "rule_code": "US_TK_CLIENT_CUSTOM_FORBIDDEN",
                "section_ref": "客户专属合规禁用词",
                "severity": "high",
                "matched_terms": custom_hits,
                "message": "命中该客户自定义品牌/合规禁用词清单。",
                "fix_suggestion": f"请替换或删除禁用词：{', '.join(custom_hits)}。",
            }
        )

    if is_live_stream:
        deduction += 30
        violations.append(
            {
                "rule_code": "US_TK_LIVE_AI_VOICE_BAN",
                "section_ref": "§10.1 高品质直播要求（2026年5月生效）",
                "severity": "blocked",
                "matched_terms": ["live_stream_ai_voice"],
                "message": "美区直播禁止使用 AI 生成语音、预录音频或超 50% 数字人画面。",
                "fix_suggestion": "直播间必须由真人主播原声出镜，AI 视频仅用于短视频种草与商品主图展示。",
            }
        )

    if cat == "supplements":
        disclaimers.append(
            "These statements have not been evaluated by the FDA. This product is not intended to diagnose, treat, cure, or prevent any disease."
        )
    elif cat == "beauty_personal_care":
        disclaimers.append("Results may vary by individual. Ensure full ingredient & physical packaging label match listing.")
    elif cat == "apparel":
        disclaimers.append("Keep exact fabric texture, color and fit true to physical garment to prevent SNAD returns.")
    elif cat == "automotive_care":
        disclaimers.append(
            "For automotive cleaning & care sprays/coatings: verify US hazmat/aerosol SDS & DOT shipping compliance, avoid exaggerated permanent scratch-removal claims, and test on an inconspicuous area first."
        )
    elif cat == "pet_supplies":
        disclaimers.append(
            "Avoid veterinary drug/cure claims or prescription-only pet food wording (§7.1)."
        )

    score = max(0, 100 - deduction)
    severities = {v["severity"] for v in violations}
    if "blocked" in severities:
        risk_level = "blocked"
    elif "high" in severities:
        risk_level = "high"
    elif "medium" in severities:
        risk_level = "medium"
    else:
        risk_level = "low"

    passed = risk_level in ("low", "medium")
    sanitized = text or ""
    for pat in _OFFPLATFORM_PII_PATTERNS:
        sanitized = re.sub(pat, "[REMOVED_OFFPLATFORM]", sanitized, flags=re.I)

    return {
        "passed": passed,
        "risk_level": risk_level,
        "score": score,
        "violations": violations,
        "required_disclaimers": disclaimers,
        "sanitized_suggestion": sanitized.strip(),
    }
