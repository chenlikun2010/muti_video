from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from app.core.config import get_settings


def test_ecom_macro_shot_uses_offscreen_voiceover_not_face_lip_sync():
    """TDD 1: 单品手部特写/产品展示镜严禁开启 is_lip_sync(切人脸)，必须走 product_macro_voiceover 画外音锁品。"""
    from app.services.pipeline import _build_ecom_shot_dialogue_context

    # 1) 典型手部/产品特写镜头（无主持人人脸）
    ctx_macro = _build_ecom_shot_dialogue_context(
        narration_text="手指放进剪甲区，一键修剪，按PUSH键轻松倒出！",
        duration_sec=6,
        language="zh-CN",
        voice_config={"enable_tts": True, "audio_sync_mode": "native_audio"},
        scene_summary="真人演示将手指放入剪指甲区，一按PUSH键轻松倒出指甲屑",
        first_frame_prompt="Close-up shot of a person's hand using the white and rose gold electric nail clipper.",
    )
    assert ctx_macro is not None
    assert ctx_macro["is_lip_sync"] is False
    assert ctx_macro["shot_framing"] == "product_macro_voiceover"

    # 2) 明确出镜主播面对镜头说话时，才允许开启人脸对口型
    ctx_host = _build_ecom_shot_dialogue_context(
        narration_text="姐妹们看这款电动指甲刀真的超好用！",
        duration_sec=6,
        language="zh-CN",
        voice_config={"enable_tts": True, "audio_sync_mode": "native_audio"},
        scene_summary="女主播面对镜头出镜口播推荐电动指甲刀",
        first_frame_prompt="Medium shot of a cheerful female host face speaking directly to camera while holding the product.",
    )
    assert ctx_host is not None
    assert ctx_host["is_lip_sync"] is True
    assert ctx_host["shot_framing"] == "front_talking"


@pytest.mark.asyncio
async def test_genai_video_prompt_forbids_inventing_face_and_morphing_product_on_macro_shot(
    tmp_path: Path, monkeypatch
):
    """TDD 2: 验证 product_macro_voiceover 注入的视频提示词明确禁止切人脸/变产品，严格用画外音。"""
    from app.services.genai_provider import GenAIProvider

    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "gemini_only")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem")
    get_settings.cache_clear()

    f1 = tmp_path / "f1.jpg"
    f2 = tmp_path / "f2.jpg"
    Image.new("RGB", (360, 640), (220, 210, 200)).save(f1, "JPEG")
    Image.new("RGB", (360, 640), (210, 200, 190)).save(f2, "JPEG")
    out_mp4 = tmp_path / "out.mp4"

    captured_prompts: list[str] = []

    async def _fake_gem(self, **kwargs):
        captured_prompts.append(kwargs["video_prompt"])
        kwargs["output_video_path"].write_bytes(b"FAKE_OMNI")
        return 1000, 2000

    provider = GenAIProvider()
    try:
        with patch.object(GenAIProvider, "_generate_video_gemini", new=_fake_gem):
            await provider.generate_video_clip(
                first_frame_path=f1,
                last_frame_path=f2,
                camera_motion_prompt="smooth macro close-up of hands demonstrating the clipper",
                audio_sfx_prompt="quiet motor hum",
                duration_sec=6,
                aspect_ratio="9:16",
                resolution="720p",
                output_video_path=out_mp4,
                dialogue_context={
                    "speaker": "带货旁白",
                    "line_text": "手指放进剪甲区，一键修剪，按PUSH键倒出碎屑！",
                    "emotion_tag": "energetic crisp commercial voiceover",
                    "scene_action": "hands gently trimming nail then pressing PUSH lid to empty shavings",
                    "voice_desc": "清脆自然的中文带货画外音",
                    "shot_framing": "product_macro_voiceover",
                    "lead_pause_sec": 0.2,
                    "audio_duration_sec": 5.0,
                    "tail_pause_sec": 0.65,
                    "is_lip_sync": False,
                },
                video_provider_override="gemini_omni",
            )
        assert len(captured_prompts) == 1
        vp = captured_prompts[0].lower()
        assert "off-screen studio voiceover" in vp
        assert "never cut to a talking head" in vp
        assert "never morph" in vp
        assert "face and mouth clearly visible" not in vp
    finally:
        get_settings.cache_clear()
