from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import yaml

from app.core.config import ROOT_DIR


@dataclass
class VideoSkill:
    name: str
    title: str
    mode: str  # drama_story | standard_ecom
    description: str
    triggers: list[str]
    default_config: dict[str, Any]
    instructions: str
    skill_dir: Path
    reference_files: list[str] = field(default_factory=list)
    script_files: list[str] = field(default_factory=list)


def _parse_frontmatter(raw_text: str) -> tuple[dict[str, Any], str]:
    text = raw_text.lstrip()
    if not text.startswith("---"):
        return {}, raw_text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, raw_text
    meta = yaml.safe_load(parts[1]) or {}
    body = parts[2].strip()
    return meta if isinstance(meta, dict) else {}, body


class SkillRegistry:
    """
    标准 Skill 发现、按需加载（Progressive Disclosure）与意图路由器。
    默认扫描工作区 `.agents/skills/*/SKILL.md`，新增目录即可热插拔扩展新视频制作 Skill。
    """

    def __init__(self, skills_root: Path | None = None) -> None:
        self.skills_root = (skills_root or (ROOT_DIR / ".agents" / "skills")).resolve()

    def _load_all(self) -> dict[str, VideoSkill]:
        found: dict[str, VideoSkill] = {}
        if not self.skills_root.exists():
            return found

        for skill_md in sorted(self.skills_root.glob("*/SKILL.md")):
            skill_dir = skill_md.parent
            raw = skill_md.read_text(encoding="utf-8")
            meta, body = _parse_frontmatter(raw)
            metadata = meta.get("metadata") or {}
            video_meta = (metadata.get("video_skill") or {}) if isinstance(metadata, dict) else {}
            app_meta = {**meta, **video_meta} if isinstance(video_meta, dict) else meta
            name = str(meta.get("name") or skill_dir.name).strip()
            refs_dir = skill_dir / "references"
            scripts_dir = skill_dir / "scripts"
            ref_files = sorted(p.name for p in refs_dir.glob("*.md")) if refs_dir.exists() else []
            script_files = sorted(p.name for p in scripts_dir.glob("*.py")) if scripts_dir.exists() else []

            found[name] = VideoSkill(
                name=name,
                title=str(app_meta.get("title") or name),
                mode=str(app_meta.get("mode") or ("drama_story" if "drama" in name else "standard_ecom")),
                description=str(meta.get("description") or "").strip(),
                triggers=[str(t).strip().lower() for t in (app_meta.get("triggers") or []) if str(t).strip()],
                default_config=app_meta.get("default_config") or {},
                instructions=body,
                skill_dir=skill_dir,
                reference_files=ref_files,
                script_files=script_files,
            )
        return found

    def list_skills(self) -> list[VideoSkill]:
        return list(self._load_all().values())

    def get_skill(self, name: str) -> VideoSkill | None:
        return self._load_all().get(name)

    def read_reference(self, skill_name: str, filename: str) -> str:
        skill = self.get_skill(skill_name)
        if not skill:
            raise ValueError(f"Skill 不存在: {skill_name}")
        safe_name = Path(filename).name
        target = (skill.skill_dir / "references" / safe_name).resolve()
        if not target.exists() or target.parent != (skill.skill_dir / "references").resolve():
            raise FileNotFoundError(f"参考文档不存在: {safe_name}")
        return target.read_text(encoding="utf-8")

    def route_skill(
        self,
        user_prompt: str,
        explicit_skill: str | None = None,
        has_product: bool = False,
    ) -> VideoSkill:
        """根据用户自然语言需求与是否挂载商品，精准匹配最合适的视频制作 Skill。"""
        skills = self._load_all()
        if not skills:
            raise RuntimeError(f"未在 {self.skills_root} 发现任何视频制作 Skill")

        if explicit_skill and explicit_skill != "auto" and explicit_skill in skills:
            return skills[explicit_skill]

        lower_prompt = (user_prompt or "").lower()
        motion_cues = ("动效", "动画讲解", "图表讲解", "产品发布片", "口播包装", "huashu", "motion graphics")
        if any(cue in lower_prompt for cue in motion_cues) and "huashu-motion" in skills:
            return skills["huashu-motion"]
        smart_edit_cues = (
            "智能剪辑", "视频剪辑", "粗剪", "精剪", "去气口", "剪辑单", "剪辑脚本",
            "导入视频", "口播剪辑", "实拍剪辑", "claude-video-editing", "video-edit-rules",
        )
        laoli_ad_cues = (
            "广告片", "品牌宣传片", "宣传片", "概念片", "品牌片", "商业大片", "tvc",
            "公司宣传", "企业宣传", "产品宣传", "产品广告", "品牌故事", "发布会", "招商",
            "公司", "企业", "漫剧", "老李", "七段式", "画风锁", "manju", "laoli",
        )
        ecom_cues = (
            "带货", "小黄车", "商品", "卖点", "种草", "促单", "下单", "神器", "指甲刀",
            "保温杯", "主图", "测款", "毛巾", "爆款", "sku", "product", "ecommerce",
        )
        story_cues = (
            "短剧", "剧情", "故事", "连续剧", "不同声音", "对话", "人物", "角色",
            "婆婆", "小姐姐", "霸总", "雨夜捡猫", "流浪猫", "AI短片", "ai短片", "drama",
        )
        is_smart_edit_intent = any(k in lower_prompt for k in smart_edit_cues)
        is_ecom_intent = has_product or any(k in lower_prompt for k in ecom_cues)
        is_laoli_intent = any(k in lower_prompt for k in laoli_ad_cues)
        is_story_intent = any(k in lower_prompt for k in story_cues)

        tk_intent = any(k in lower_prompt for k in ("tk", "tiktok", "英文带货", "实拍带货"))
        if tk_intent and is_ecom_intent and not is_story_intent and "tiktok-product-video" in skills:
            return skills["tiktok-product-video"]

        # -1) 素材智能剪辑强触发（导入实拍/口播视频 + 产品描述 -> 脚本 & EDL 智能精剪）
        if is_smart_edit_intent and "smart-video-editing" in skills:
            return skills["smart-video-editing"]

        # 0) 漫剧老李导演套装强触发（AI 广告片 / 品牌宣传片 / 概念片 / 商业大片 / TVC / 老李，支持挂商品做品牌片）
        if is_laoli_intent and "manju-laoli-skill" in skills:
            return skills["manju-laoli-skill"]

        # 1) 纯故事/连续剧（未挂载商品且无电商带货意图）→ 优先路由至纯剧情 short-drama-video Skill
        if is_story_intent and not is_ecom_intent and "short-drama-video" in skills:
            return skills["short-drama-video"]

        # 2) 电商带货剧情短剧（有商品或带货关键词 + 故事/剧情词）→ ecommerce-short-drama
        if is_story_intent and is_ecom_intent and "ecommerce-short-drama" in skills:
            return skills["ecommerce-short-drama"]

        best_skill: VideoSkill | None = None
        best_score = -1

        for sk in skills.values():
            score = 0
            for kw in sk.triggers:
                if kw and kw in lower_prompt:
                    score += 2 if len(kw) >= 2 else 1
            if is_ecom_intent and sk.name.startswith("ecommerce-"):
                score += 4
            if not is_ecom_intent and sk.name == "short-drama-video":
                score += 4
            if score > best_score:
                best_score = score
                best_skill = sk

        if best_skill and best_score > 0:
            return best_skill
        return skills.get("short-drama-video" if not is_ecom_intent else "ecommerce-product-showcase") or next(iter(skills.values()))
