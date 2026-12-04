"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Globe, ImagePlus, Music, ShieldAlert, ShieldCheck, Sparkles, Trash2, UploadCloud, UserRound, Video } from "lucide-react";
import { api, BgmTrack, ClientProfile, CompliancePreflightResult, CostEstimate, FemaleHostPreset, LanguageOption, mediaUrl, Product, VideoTemplate, VoiceOption } from "@/lib/api";
import { ClientProductPicker } from "@/components/ClientProductPicker";
import { CostEstimatorCard } from "@/components/CostEstimatorCard";

interface LocalImageItem {
  file: File;
  previewUrl: string;
  role: string;
}

const ASSET_ROLES = [
  { value: "main", label: "主视图" },
  { value: "angle", label: "多角度" },
  { value: "logo", label: "Logo/包装特写" },
  { value: "detail", label: "材质细节" },
  { value: "model", label: "固定模特" },
  { value: "scene", label: "场景参考" },
];

const DEFAULT_TIKTOK_LANGUAGES: LanguageOption[] = [
  { code: "en-US", label: "英语（English）", native_name: "English", english_name: "English", region_hint: "欧美 / 全球", default_edge_voice: "en-US-JennyNeural", minimax_language_boost: "English", is_tiktok_supported: true },
  { code: "ko-KR", label: "韩语（한국어）", native_name: "한국어", english_name: "Korean", region_hint: "韩国 TikTok", default_edge_voice: "ko-KR-SunHiNeural", minimax_language_boost: "Korean", is_tiktok_supported: true },
  { code: "ja-JP", label: "日语（日本語）", native_name: "日本語", english_name: "Japanese", region_hint: "日本 TikTok", default_edge_voice: "ja-JP-NanamiNeural", minimax_language_boost: "Japanese", is_tiktok_supported: true },
  { code: "de-DE", label: "德语（Deutsch）", native_name: "Deutsch", english_name: "German", region_hint: "德国 / 德语区", default_edge_voice: "de-DE-KatjaNeural", minimax_language_boost: "German", is_tiktok_supported: true },
  { code: "ms-MY", label: "马来语（Bahasa Melayu）", native_name: "Bahasa Melayu", english_name: "Malay", region_hint: "马来西亚 TikTok", default_edge_voice: "ms-MY-YasminNeural", minimax_language_boost: "Malay", is_tiktok_supported: true },
  { code: "th-TH", label: "泰语（ภาษาไทย）", native_name: "ภาษาไทย", english_name: "Thai", region_hint: "泰国 TikTok", default_edge_voice: "th-TH-PremwadeeNeural", minimax_language_boost: "Thai", is_tiktok_supported: true },
  { code: "vi-VN", label: "越南语（Tiếng Việt）", native_name: "Tiếng Việt", english_name: "Vietnamese", region_hint: "越南 TikTok", default_edge_voice: "vi-VN-HoaiMyNeural", minimax_language_boost: "Vietnamese", is_tiktok_supported: true },
  { code: "id-ID", label: "印尼语（Bahasa Indonesia）", native_name: "Bahasa Indonesia", english_name: "Indonesian", region_hint: "印尼 TikTok", default_edge_voice: "id-ID-GadisNeural", minimax_language_boost: "Indonesian", is_tiktok_supported: true },
  { code: "es-ES", label: "西班牙语（Español）", native_name: "Español", english_name: "Spanish", region_hint: "西班牙 / 拉美", default_edge_voice: "es-ES-ElviraNeural", minimax_language_boost: "Spanish", is_tiktok_supported: true },
  { code: "fr-FR", label: "法语（Français）", native_name: "Français", english_name: "French", region_hint: "法国 / 法语区", default_edge_voice: "fr-FR-DeniseNeural", minimax_language_boost: "French", is_tiktok_supported: true },
];

export default function CreateVideoPage() {
  const router = useRouter();
  const [templates, setTemplates] = useState<VideoTemplate[]>([]);
  const [estimate, setEstimate] = useState<CostEstimate | null>(null);

  // 商品与素材（支持直接复用客户产品库，免重传实拍图与重填卖点）
  const [productSourceMode, setProductSourceMode] = useState<"reuse" | "new">("new");
  const [reusedProduct, setReusedProduct] = useState<Product | null>(null);
  const [sku, setSku] = useState("");
  const [name, setName] = useState("");
  const [category, setCategory] = useState("日用百货");
  const [description, setDescription] = useState("");
  const [brandGuidelines, setBrandGuidelines] = useState("");
  const [images, setImages] = useState<LocalImageItem[]>([]);
  const [refVideo, setRefVideo] = useState<{ file: File; previewUrl: string } | null>(null);
  const [submitStepMsg, setSubmitStepMsg] = useState("");

  // 女主播手持产品口播带货配置（A-Roll 真人口播 + B-Roll 锁品特写）
  const [presentationMode, setPresentationMode] = useState<"female_host_ugc" | "product_showcase">("female_host_ugc");
  const [hostPresets, setHostPresets] = useState<FemaleHostPreset[]>([]);
  const [hostPresetId, setHostPresetId] = useState("crisp_influencer");
  const [customHostPhoto, setCustomHostPhoto] = useState<{ file: File; previewUrl: string } | null>(null);
  const [arollAiVideo, setArollAiVideo] = useState(true);

  // 脚本与投放配置（默认按已确认需求：抖音/TikTok 9:16 + 极速省钱混剪档 + Batch 半价 + 人工审帧防火墙）
  const [platform, setPlatform] = useState<"douyin" | "tiktok">("douyin");
  const [language, setLanguage] = useState("zh-CN");
  const [aspectRatio, setAspectRatio] = useState("9:16");
  const [resolution, setResolution] = useState("720p");
  const [renderStrategy, setRenderStrategy] = useState<"hyperframes_ecom" | "hybrid" | "all_ai">("hyperframes_ecom");
  const [billingTier, setBillingTier] = useState<"batch" | "standard">("batch");
  const [requireFrameReview, setRequireFrameReview] = useState(true);
  const [templateId, setTemplateId] = useState<number | null>(null);
  const [inputMode, setInputMode] = useState<"auto_script" | "custom_script">("auto_script");
  const [userScript, setUserScript] = useState("");
  const [enableTts, setEnableTts] = useState(true);
  const [ttsEngine, setTtsEngine] = useState<"minimax_tts" | "gemini_tts" | "edge_tts">("minimax_tts");
  const [voiceName, setVoiceName] = useState("Chinese (Mandarin)_Crisp_Girl");
  const [voiceCatalog, setVoiceCatalog] = useState<{
    minimax_voices: VoiceOption[];
    gemini_voices: VoiceOption[];
    edge_voices: VoiceOption[];
  }>({ minimax_voices: [], gemini_voices: [], edge_voices: [] });
  const [tiktokLanguages, setTiktokLanguages] = useState<LanguageOption[]>(DEFAULT_TIKTOK_LANGUAGES);
  const [hfVisualStyle, setHfVisualStyle] = useState<"studio_luxury" | "cream_minimal" | "warm_home" | "tech_clean">("studio_luxury");
  const [hfTransition, setHfTransition] = useState<"fade" | "slideleft" | "dissolve" | "cut">("fade");
  const [hfEngine, setHfEngine] = useState<"hyperframes" | "ffmpeg">("hyperframes");
  const [hfSlideCount, setHfSlideCount] = useState<number>(4);
  const [hyperframesReady, setHyperframesReady] = useState(true);
  const [videoProvider, setVideoProvider] = useState<
    "gemini_omni" | "minimax_first" | "minimax_only" | "gflow_first" | "gflow_only"
  >("minimax_only");
  const [envDefaultProvider, setEnvDefaultProvider] = useState<string>("minimax_only");
  const [gflowStatus, setGflowStatus] = useState<{ installed: boolean; auth_ok: boolean; message: string }>({
    installed: false,
    auth_ok: false,
    message: "",
  });
  const [audioSyncMode, setAudioSyncMode] = useState<"native_audio" | "tts_voiceover">("native_audio");
  const [showAdvancedAudio, setShowAdvancedAudio] = useState(false);
  const [enableSubtitles, setEnableSubtitles] = useState(true);
  const [bgmTracks, setBgmTracks] = useState<BgmTrack[]>([]);
  const [sfxCount, setSfxCount] = useState(0);
  const [bgmMode, setBgmMode] = useState<"mood_auto" | "specific_track" | "none">("specific_track");
  const [bgmMood, setBgmMood] = useState<"tech_upbeat" | "warm_daily" | "romantic_sweet" | "quirky_twist" | "tense_comedy">("quirky_twist");
  const [bgmTrackId, setBgmTrackId] = useState<number | null>(null);
  const [sfxPreset, setSfxPreset] = useState<"auto" | "subtle" | "punchy" | "none">("auto");

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [clients, setClients] = useState<ClientProfile[]>([]);
  const [selectedClientId, setSelectedClientId] = useState<number | null>(null);
  const [complianceResult, setComplianceResult] = useState<CompliancePreflightResult | null>(null);
  const [checkingCompliance, setCheckingCompliance] = useState(false);

  useEffect(() => {
    api
      .getProviderRouting()
      .then((p) => {
        if (p.default_video_provider) {
          setVideoProvider(p.default_video_provider);
          setEnvDefaultProvider(p.default_video_provider);
        }
        setGflowStatus({
          installed: Boolean(p.gflow_installed),
          auth_ok: Boolean(p.gflow_auth_ok),
          message: p.gflow_status_message || "",
        });
        if (typeof p.hyperframes_available === "boolean") {
          setHyperframesReady(p.hyperframes_available);
        }
      })
      .catch(() => {});
    api
      .listHostPresets()
      .then((list) => {
        setHostPresets(list);
      })
      .catch(() => {});
    api
      .listVoices()
      .then((vc) => {
        setVoiceCatalog(vc);
        if (vc.minimax_voices.length > 0) setVoiceName(vc.minimax_voices[0].id);
        const tkLangs = (vc.languages || []).filter((l) => l.is_tiktok_supported);
        if (tkLangs.length > 0) setTiktokLanguages(tkLangs);
      })
      .catch(() => {});
    api
      .listBgmTracks()
      .then((all) => {
        const bgms = all.filter((x) => !x.mood_tag.startsWith("sfx_"));
        const sfxs = all.filter((x) => x.mood_tag.startsWith("sfx_"));
        setBgmTracks(bgms);
        setSfxCount(sfxs.length);
        const preferred =
          bgms.find((x) => x.name.includes("轻快种草节拍")) ||
          bgms.find((x) => x.name.includes("俏皮轻快")) ||
          bgms[0];
        if (preferred) setBgmTrackId(preferred.id);
      })
      .catch(() => {});
    api
      .listTemplates()
      .then((list) => {
        setTemplates(list);
        if (list.length > 0) setTemplateId(list[0].id);
      })
      .catch(() => {});
    api
      .listClients()
      .then(setClients)
      .catch(() => {});
    if (typeof window !== "undefined") {
      const sp = new URLSearchParams(window.location.search);
      const qCid = sp.get("client_id");
      const qPid = sp.get("product_id");
      if (qCid) setSelectedClientId(Number(qCid));
      if (qPid) {
        setProductSourceMode("reuse");
        api
          .listProducts({ clientId: qCid ? Number(qCid) : undefined })
          .then((list) => {
            const hit = list.find((p) => p.id === Number(qPid));
            if (hit) {
              setReusedProduct(hit);
              setName(hit.name);
              setSku(hit.sku);
              setCategory(hit.category);
              setDescription(hit.description);
              setBrandGuidelines(hit.brand_guidelines);
              if (hit.client_id) setSelectedClientId(hit.client_id);
            }
          })
          .catch(() => {});
      }
    }
  }, []);

  useEffect(() => {
    api
      .estimateCost({
        render_strategy: renderStrategy,
        resolution,
        billing_tier: billingTier,
        shot_count: renderStrategy === "hyperframes_ecom" ? hfSlideCount : 3,
        task_count: 1,
      })
      .then(setEstimate)
      .catch(() => {});
  }, [renderStrategy, resolution, billingTier, hfSlideCount]);

  const resolveDefaultEdgeVoice = (langCode: string): string => {
    if (langCode === "zh-CN") return "zh-CN-XiaoxiaoNeural";
    const found = tiktokLanguages.find((l) => l.code === langCode);
    if (found?.default_edge_voice) return found.default_edge_voice;
    const prefix = langCode.split("-")[0].toLowerCase();
    const matchedEdge = voiceCatalog.edge_voices.find((v) =>
      (v.language || v.id).toLowerCase().startsWith(`${prefix}-`)
    );
    return matchedEdge?.id || "en-US-JennyNeural";
  };

  const handleLanguageSwitch = (nextLang: string) => {
    setLanguage(nextLang);
    if (ttsEngine === "edge_tts") {
      setVoiceName(resolveDefaultEdgeVoice(nextLang));
    }
  };

  const handlePlatformSwitch = (nextPlatform: "douyin" | "tiktok") => {
    setPlatform(nextPlatform);
    const nextLang = nextPlatform === "douyin" ? "zh-CN" : language === "zh-CN" ? "en-US" : language;
    setLanguage(nextLang);
    if (ttsEngine === "edge_tts") {
      setVoiceName(resolveDefaultEdgeVoice(nextLang));
    }
    const matched = templates.find((t) => t.platform === nextPlatform);
    if (matched) setTemplateId(matched.id);
  };

  const handleFilesSelected = (fileList: FileList | null) => {
    if (!fileList) return;
    const incoming = Array.from(fileList).filter((f) => f.type.startsWith("image/"));
    const remain = 14 - images.length;
    const sliced = incoming.slice(0, Math.max(0, remain));
    const added: LocalImageItem[] = sliced.map((file, idx) => ({
      file,
      previewUrl: URL.createObjectURL(file),
      role: images.length + idx === 0 ? "main" : "detail",
    }));
    setImages((prev) => [...prev, ...added]);
  };

  const removeImage = (idx: number) => {
    setImages((prev) => {
      const target = prev[idx];
      if (target) URL.revokeObjectURL(target.previewUrl);
      return prev.filter((_, i) => i !== idx);
    });
  };

  const handleVideoSelected = (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    const f = fileList[0];
    if (!f.type.startsWith("video/") && !/\.(mp4|mov|webm|m4v|mkv)$/i.test(f.name)) {
      setError("请上传 MP4 / MOV / WebM 格式的参考视频文件");
      return;
    }
    if (refVideo) URL.revokeObjectURL(refVideo.previewUrl);
    setRefVideo({ file: f, previewUrl: URL.createObjectURL(f) });
    setError("");
  };

  const removeRefVideo = () => {
    if (refVideo) URL.revokeObjectURL(refVideo.previewUrl);
    setRefVideo(null);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    if (productSourceMode === "reuse") {
      if (!reusedProduct) {
        setError("请先从当前客户产品库中选择一个要复用的商品，或切换到「新建商品」");
        return;
      }
    } else {
      if (!name.trim()) {
        setError("请输入商品名称");
        return;
      }
      if (images.length === 0 && !refVideo) {
        setError("请至少上传 1 张产品参考图，或上传 1 段产品实拍使用参考视频");
        return;
      }
    }
    if (inputMode === "custom_script" && !userScript.trim()) {
      setError("已选择自定义脚本模式，请输入视频分镜/口播脚本");
      return;
    }

    setSubmitting(true);
    setSubmitStepMsg(productSourceMode === "reuse" ? "正在加载客户产品档案..." : "正在创建商品档案...");
    try {
      const product =
        productSourceMode === "reuse" && reusedProduct
          ? reusedProduct
          : await api.createProduct({
              sku: sku.trim() || `SKU-${Date.now().toString().slice(-6)}`,
              name: name.trim(),
              category,
              description,
              brand_guidelines: brandGuidelines,
              client_id: selectedClientId,
              sync_to_kb: Boolean(selectedClientId),
            });
      if (images.length > 0) {
        setSubmitStepMsg(`正在上传 ${images.length} 张产品参考图...`);
        await api.uploadProductAssets(
          product.id,
          images.map((i) => i.file),
          images.map((i) => i.role)
        );
      }
      if (presentationMode === "female_host_ugc" && customHostPhoto) {
        setSubmitStepMsg("正在上传固定女主播模特照（用于全片锁脸）...");
        await api.uploadProductAssets(product.id, [customHostPhoto.file], ["host_portrait"]);
      }
      let refVideoUrl = "";
      let refVideoUsage = "";
      if (refVideo) {
        setSubmitStepMsg("正在从参考视频抽取关键帧并解析真实产品使用方式...");
        const refRes = await api.uploadProductReferenceVideo(product.id, refVideo.file);
        refVideoUrl = refRes.video_url || "";
        refVideoUsage = refRes.usage_summary || "";
      }
      setSubmitStepMsg("正在提交视频创作任务...");
      const task = await api.createTask({
        product_id: product.id,
        template_id: templateId,
        title: `[${product.sku}] ${product.name}`,
        platform,
        language,
        aspect_ratio: aspectRatio,
        resolution,
        billing_tier: billingTier,
        render_strategy: renderStrategy,
        require_frame_review: requireFrameReview,
        input_mode: inputMode,
        user_script: userScript,
        voice_config: {
          enable_tts: enableTts,
          tts_engine: ttsEngine,
          video_provider: videoProvider,
          audio_sync_mode:
            presentationMode === "female_host_ugc" && arollAiVideo
              ? audioSyncMode
              : renderStrategy === "hyperframes_ecom"
                ? "tts_voiceover"
                : audioSyncMode,
          voice_name:
            voiceName || resolveDefaultEdgeVoice(language),
          rate: "+5%",
          enable_subtitles: enableSubtitles,
          keep_native_sfx: true,
          bgm_mode: bgmMode,
          bgm_mood: bgmMood,
          bgm_track_id: bgmMode === "specific_track" ? bgmTrackId : null,
          enable_sfx: sfxPreset !== "none",
          sfx_preset: sfxPreset,
          slide_count: hfSlideCount,
          slide_duration_sec: 4,
          visual_style: hfVisualStyle,
          transition_style: hfTransition,
          compose_engine: hfEngine,
          reference_video_url: refVideoUrl,
          reference_video_usage: refVideoUsage,
          presentation_mode: presentationMode,
          host_preset_id: hostPresetId,
          aroll_ai_video: arollAiVideo,
          client_id: selectedClientId,
        },
      });
      router.push(`/tasks/${task.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交失败");
    } finally {
      setSubmitting(false);
      setSubmitStepMsg("");
    }
  };

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      <div>
        <h1 className="text-2xl font-bold text-slate-900">单品视频创作工作台</h1>
        <p className="text-sm text-slate-500 mt-1">
          默认按 15 秒精炼带货控本设计（3 镜混剪，仅 1 镜 5~6s AI 动态）· 上传 1~14 张实拍图锁死商品外观 · 免费 BGM 闪避 + Mixkit 商用音效卡点
        </p>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {error}
        </div>
      )}

      <form onSubmit={handleSubmit} className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="lg:col-span-2 space-y-6">
          {/* 1. 平台与视频出镜形式 */}
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
            <h2 className="text-sm font-semibold text-slate-900">1. 选择投放平台与视频呈现形式</h2>
            <div className="grid grid-cols-2 gap-3">
              <button
                type="button"
                onClick={() => handlePlatformSwitch("douyin")}
                className={`rounded-xl border p-3.5 text-left transition ${
                  platform === "douyin"
                    ? "border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600"
                    : "border-slate-200 hover:bg-slate-50"
                }`}
              >
                <div className="font-semibold text-sm text-slate-900">国内抖音（Douyin）</div>
                <div className="text-xs text-slate-500 mt-0.5">中文口播 · 9:16 竖屏 · 亮黄安全区花字</div>
              </button>
              <button
                type="button"
                onClick={() => handlePlatformSwitch("tiktok")}
                className={`rounded-xl border p-3.5 text-left transition ${
                  platform === "tiktok"
                    ? "border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600"
                    : "border-slate-200 hover:bg-slate-50"
                }`}
              >
                <div className="font-semibold text-sm text-slate-900">海外 TikTok Shop（多语种）</div>
                <div className="text-xs text-slate-500 mt-0.5">
                  支持英/韩/日/德/马来/泰/越/印尼/西/法 · 9:16 竖屏 · 防遮挡字幕
                </div>
              </button>
            </div>

            {platform === "tiktok" && (
              <div className="rounded-xl border border-indigo-200 bg-indigo-50/40 p-4 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-xs font-semibold text-indigo-950 flex items-center gap-1.5">
                    <Globe className="h-4 w-4 text-indigo-600" />
                    选择海外 TikTok 目标语种（脚本、口播配音、原生人声与字幕全链路联动）
                  </div>
                  <span className="rounded-full bg-indigo-100 px-2 py-0.5 text-[10px] font-semibold text-indigo-700">
                    当前：{tiktokLanguages.find((l) => l.code === language)?.label || language}
                  </span>
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
                  {tiktokLanguages.map((lang) => {
                    const active = language === lang.code;
                    return (
                      <button
                        key={lang.code}
                        type="button"
                        onClick={() => handleLanguageSwitch(lang.code)}
                        className={`rounded-lg border px-2.5 py-2 text-left transition ${
                          active
                            ? "border-indigo-600 bg-white ring-1 ring-indigo-600 shadow-sm"
                            : "border-indigo-200/70 bg-white/75 hover:bg-white"
                        }`}
                      >
                        <div className="text-xs font-semibold text-slate-900 truncate">{lang.label}</div>
                        <div className="text-[10px] text-slate-500 mt-0.5 truncate">
                          {lang.code} · {lang.region_hint}
                        </div>
                      </button>
                    );
                  })}
                </div>
                <div className="text-[11px] text-indigo-800/85">
                  AI 分镜台词、Google Flow 原生人声、MiniMax Speech 2.6（自动启用对应语种增强）、Gemini TTS 与 Edge-TTS 免费音色均自动切换为所选目标语种。
                </div>
              </div>
            )}

            <div className="pt-1 space-y-2.5">
              <div className="text-xs font-semibold text-slate-700">视频出镜呈现形式</div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <button
                  type="button"
                  onClick={() => setPresentationMode("female_host_ugc")}
                  className={`rounded-xl border p-3.5 text-left transition ${
                    presentationMode === "female_host_ugc"
                      ? "border-rose-500 bg-rose-50/60 ring-1 ring-rose-500"
                      : "border-slate-200 hover:bg-slate-50"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-xs text-slate-900 flex items-center gap-1.5">
                      <UserRound className="h-4 w-4 text-rose-600" />
                      女主播手持产品口播带货（推荐）
                    </span>
                    <span className="rounded-full bg-rose-100 px-2 py-0.5 text-[10px] font-semibold text-rose-700">
                      A-Roll + B-Roll
                    </span>
                  </div>
                  <div className="text-[11px] text-slate-500 mt-1 leading-relaxed">
                    锁定唯一女主播定妆照：第 1 & 末镜中景自然手持产品出镜，中间快切纯手部锁品使用特写，统一 MiniMax 高清女声口播 + HyperFrames 混排。
                  </div>
                </button>
                <button
                  type="button"
                  onClick={() => setPresentationMode("product_showcase")}
                  className={`rounded-xl border p-3.5 text-left transition ${
                    presentationMode === "product_showcase"
                      ? "border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600"
                      : "border-slate-200 hover:bg-slate-50"
                  }`}
                >
                  <div className="font-semibold text-xs text-slate-900">纯商品实拍展示（无人物出镜）</div>
                  <div className="text-[11px] text-slate-500 mt-1 leading-relaxed">
                    全片聚焦商品多角度细节与使用特写，搭配 HyperFrames 动效卖点卡与画外音口播，极致稳妥零人物干扰。
                  </div>
                </button>
              </div>
            </div>

            {presentationMode === "female_host_ugc" && (
              <div className="rounded-xl border border-rose-200 bg-rose-50/40 p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-xs font-semibold text-rose-950">
                    选择带货女主播形象（全片锁定同一人、同一套服装与房间背景）
                  </div>
                  <span className="text-[11px] text-rose-700">支持预设气质形象或上传自定义模特照</span>
                </div>

                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                  {hostPresets.map((hp) => {
                    const active = !customHostPhoto && hostPresetId === hp.id;
                    return (
                      <button
                        key={hp.id}
                        type="button"
                        onClick={() => {
                          setHostPresetId(hp.id);
                          if (customHostPhoto) {
                            URL.revokeObjectURL(customHostPhoto.previewUrl);
                            setCustomHostPhoto(null);
                          }
                          if (ttsEngine === "minimax_tts" && hp.default_minimax_voice) {
                            setVoiceName(hp.default_minimax_voice);
                          } else if (ttsEngine === "gemini_tts" && hp.default_gemini_voice) {
                            setVoiceName(hp.default_gemini_voice);
                          } else if (ttsEngine === "edge_tts" && hp.default_edge_voice) {
                            setVoiceName(hp.default_edge_voice);
                          }
                        }}
                        className={`rounded-xl border p-2.5 text-left transition ${
                          active
                            ? "border-rose-500 bg-white ring-1 ring-rose-500 shadow-sm"
                            : "border-rose-200/70 bg-white/70 hover:bg-white"
                        }`}
                      >
                        <div className="text-xs font-semibold text-slate-900">{hp.name}</div>
                        <div className="text-[10px] text-slate-500 mt-0.5 leading-snug">{hp.tagline}</div>
                      </button>
                    );
                  })}
                </div>

                <div className="flex flex-wrap items-center justify-between gap-3 pt-1 border-t border-rose-200/70">
                  <div className="flex items-center gap-3">
                    {customHostPhoto ? (
                      <div className="flex items-center gap-2.5">
                        <img
                          src={customHostPhoto.previewUrl}
                          alt="自定义女主播"
                          className="h-12 w-12 rounded-lg object-cover border border-rose-300"
                        />
                        <div className="text-xs">
                          <div className="font-semibold text-rose-900">已用自定义主播照锁脸 (¥0 免生定妆照)</div>
                          <button
                            type="button"
                            onClick={() => {
                              URL.revokeObjectURL(customHostPhoto.previewUrl);
                              setCustomHostPhoto(null);
                            }}
                            className="text-[11px] text-rose-600 underline"
                          >
                            清除，改回预设形象
                          </button>
                        </div>
                      </div>
                    ) : (
                      <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-rose-300 bg-white px-3 py-1.5 text-xs font-medium text-rose-800 hover:bg-rose-50">
                        <ImagePlus className="h-3.5 w-3.5" />
                        或上传自定义女主播/真人照片（可选）
                        <input
                          type="file"
                          accept="image/*"
                          className="hidden"
                          onChange={(e) => {
                            const f = e.target.files?.[0];
                            if (f) {
                              setCustomHostPhoto({ file: f, previewUrl: URL.createObjectURL(f) });
                            }
                          }}
                        />
                      </label>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-3 text-xs">
                    <label className="inline-flex items-center gap-1.5 cursor-pointer text-slate-800 font-medium">
                      <input
                        type="checkbox"
                        checked={arollAiVideo}
                        onChange={(e) => setArollAiVideo(e.target.checked)}
                        className="rounded border-rose-400 text-rose-600"
                      />
                      A-Roll 女主播镜头启用 AI 动态出镜（Shot 1 & 末镜）
                    </label>
                    {arollAiVideo && (
                      <select
                        value={videoProvider}
                        onChange={(e) =>
                          setVideoProvider(
                            e.target.value as
                              | "gemini_omni"
                              | "minimax_first"
                              | "minimax_only"
                              | "gflow_first"
                              | "gflow_only"
                          )
                        }
                        className="rounded-lg border border-rose-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-800"
                      >
                        <option value="gflow_first">Google Flow 免费积分优先 (gflow-cli)</option>
                        <option value="gflow_only">仅 Google Flow 免费积分</option>
                        <option value="minimax_only">MiniMax 海螺视频</option>
                        <option value="gemini_omni">Gemini Omni 1.2 Flash</option>
                      </select>
                    )}
                  </div>
                </div>

                {arollAiVideo && (
                  <div className="pt-2 border-t border-rose-200/70 space-y-2">
                    <div className="text-[11px] font-semibold text-rose-950">
                      女主播口播音频方案（优先 Veo 原生人声，也可切换后期统一配音 + 曲库 BGM 合成）
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                      <button
                        type="button"
                        onClick={() => setAudioSyncMode("native_audio")}
                        className={`rounded-lg border p-2.5 text-left transition ${
                          audioSyncMode === "native_audio"
                            ? "border-rose-500 bg-white ring-1 ring-rose-500 shadow-sm"
                            : "border-rose-200/70 bg-white/70 hover:bg-white"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-1">
                          <span className="text-xs font-semibold text-slate-900">
                            Veo 原生人声口播（优先推荐）
                          </span>
                          <span className="rounded-full bg-rose-100 px-1.5 py-0.5 text-[10px] font-medium text-rose-700">
                            0ms 对口型
                          </span>
                        </div>
                        <div className="text-[10px] text-slate-500 mt-0.5 leading-snug">
                          A-Roll 镜头优先由 Veo 直接生成原生中文人声与自然口型（触发审核自动静默兜底补配音），B-Roll 特写自动衔接画外音并混入曲库 BGM。
                        </div>
                      </button>
                      <button
                        type="button"
                        onClick={() => setAudioSyncMode("tts_voiceover")}
                        className={`rounded-lg border p-2.5 text-left transition ${
                          audioSyncMode === "tts_voiceover"
                            ? "border-indigo-500 bg-white ring-1 ring-indigo-500 shadow-sm"
                            : "border-rose-200/70 bg-white/70 hover:bg-white"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-1">
                          <span className="text-xs font-semibold text-slate-900">
                            后续统一配音 + 曲库 BGM 合成
                          </span>
                          <span className="rounded-full bg-indigo-50 px-1.5 py-0.5 text-[10px] font-medium text-indigo-700">
                            全片音色一致
                          </span>
                        </div>
                        <div className="text-[10px] text-slate-500 mt-0.5 leading-snug">
                          Veo 仅生成纯静音自然画面（零音频过滤拦截），全片 4 镜统一由下方选定配音引擎（MiniMax / Gemini / Edge-TTS）+ 曲库 BGM 合成。
                        </div>
                      </button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* 2. 商品参考图 & 产品实拍使用参考视频 */}
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-slate-900">
                2. 选择客户已有产品或上传新产品图（已选 {images.length} / 14 张）
              </h2>
              <div className="flex gap-1.5">
                <button
                  type="button"
                  onClick={() => setProductSourceMode("reuse")}
                  className={`rounded-lg px-3 py-1 text-xs font-semibold ${
                    productSourceMode === "reuse"
                      ? "bg-indigo-600 text-white"
                      : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                  }`}
                >
                  复用客户已有产品（推荐）
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setProductSourceMode("new");
                    setReusedProduct(null);
                  }}
                  className={`rounded-lg px-3 py-1 text-xs font-semibold ${
                    productSourceMode === "new"
                      ? "bg-indigo-600 text-white"
                      : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                  }`}
                >
                  上传新商品
                </button>
              </div>
            </div>

            {productSourceMode === "reuse" && (
              <div className="space-y-3">
                <ClientProductPicker
                  selectedClientId={selectedClientId}
                  selectedProductId={reusedProduct?.id ?? null}
                  onClientChange={setSelectedClientId}
                  onSelectProduct={(prod) => {
                    setReusedProduct(prod);
                    if (prod) {
                      setName(prod.name);
                      setSku(prod.sku);
                      setCategory(prod.category);
                      setDescription(prod.description);
                      setBrandGuidelines(prod.brand_guidelines);
                      if (prod.client_id) setSelectedClientId(prod.client_id);
                    }
                  }}
                />
                {reusedProduct && (
                  <div className="rounded-xl border border-emerald-200 bg-emerald-50/50 p-3 space-y-2">
                    <div className="text-xs font-semibold text-emerald-900">
                      已复用产品：{reusedProduct.name} ({reusedProduct.sku}) · 已带入 {reusedProduct.assets.length} 张已有资产（如需追加新图可在下方继续上传）
                    </div>
                    <div className="flex gap-2 overflow-x-auto">
                      {reusedProduct.assets
                        .filter((a) => a.asset_role !== "ref_video")
                        .slice(0, 8)
                        .map((a) => (
                          <img
                            key={a.id}
                            src={mediaUrl(a.media_url)}
                            alt=""
                            className="h-14 w-14 rounded-lg object-cover border border-emerald-200 bg-white shrink-0"
                          />
                        ))}
                    </div>
                  </div>
                )}
              </div>
            )}

            <label className="flex flex-col items-center justify-center rounded-xl border-2 border-dashed border-slate-300 bg-slate-50/70 py-6 px-4 cursor-pointer hover:border-indigo-400 hover:bg-indigo-50/30 transition">
              <UploadCloud className="h-7 w-7 text-indigo-500" />
              <span className="mt-2 text-sm font-medium text-slate-700">点击选择或批量上传商品图片</span>
              <span className="text-xs text-slate-400 mt-1">支持 JPG / PNG / WebP，后端自动压缩长边至 2048px 省 Token</span>
              <input
                type="file"
                accept="image/*"
                multiple
                className="hidden"
                onChange={(e) => handleFilesSelected(e.target.files)}
              />
            </label>

            {images.length > 0 && (
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                {images.map((item, idx) => (
                  <div key={idx} className="rounded-xl border border-slate-200 overflow-hidden bg-slate-50">
                    <div className="relative aspect-square">
                      <img src={item.previewUrl} alt="" className="h-full w-full object-cover" />
                      <button
                        type="button"
                        onClick={() => removeImage(idx)}
                        className="absolute top-1.5 right-1.5 rounded-full bg-slate-900/75 p-1 text-white hover:bg-rose-600"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                    <div className="p-2">
                      <select
                        value={item.role}
                        onChange={(e) =>
                          setImages((prev) =>
                            prev.map((it, i) => (i === idx ? { ...it, role: e.target.value } : it))
                          )
                        }
                        className="w-full rounded-md border border-slate-200 bg-white px-2 py-1 text-xs"
                      >
                        {ASSET_ROLES.map((r) => (
                          <option key={r.value} value={r.value}>
                            {r.label}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                ))}
              </div>
            )}

            {/* 参考视频上传区域（解析真实产品使用方式） */}
            <div className="rounded-xl border border-teal-200 bg-teal-50/40 p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="text-xs font-semibold text-teal-900 flex items-center gap-1.5">
                  <Video className="h-4 w-4 text-teal-600" />
                  产品实拍使用参考视频（可选但强烈推荐 · 杜绝 AI 脑补不符合事实的用法）
                </div>
                <span className="text-[11px] text-teal-700">自动抽帧 + 多模态解析真实握持与操作步骤</span>
              </div>
              {!refVideo ? (
                <label className="flex flex-col items-center justify-center rounded-xl border-2 border-dashed border-teal-300 bg-white/80 py-5 px-4 cursor-pointer hover:border-teal-500 hover:bg-teal-50/40 transition">
                  <Video className="h-6 w-6 text-teal-600" />
                  <span className="mt-1.5 text-xs font-semibold text-slate-700">
                    点击上传一段展示产品真实使用方式的短视频（MP4 / MOV / WebM，建议 5~60 秒）
                  </span>
                  <span className="text-[11px] text-slate-400 mt-0.5">
                    后端将抽取 6 张时序操作关键帧并提炼《真实产品使用方式规范》，精准指导分镜、图生图与视频动作
                  </span>
                  <input
                    type="file"
                    accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm,.m4v"
                    className="hidden"
                    onChange={(e) => handleVideoSelected(e.target.files)}
                  />
                </label>
              ) : (
                <div className="flex flex-col sm:flex-row items-start sm:items-center gap-3 rounded-xl border border-teal-200 bg-white p-3">
                  <video
                    src={refVideo.previewUrl}
                    controls
                    className="w-full sm:w-44 h-28 rounded-lg bg-black object-contain shrink-0"
                  />
                  <div className="flex-1 min-w-0 space-y-1">
                    <div className="text-xs font-semibold text-slate-900 truncate">{refVideo.file.name}</div>
                    <div className="text-[11px] text-slate-500">
                      大小：{(refVideo.file.size / (1024 * 1024)).toFixed(2)} MB · 提交后自动抽取操作关键帧并解析真实用法
                    </div>
                    <div className="flex items-center gap-2 pt-1">
                      <label className="cursor-pointer rounded-md border border-teal-300 bg-teal-50 px-2.5 py-1 text-[11px] font-medium text-teal-800 hover:bg-teal-100">
                        更换视频
                        <input
                          type="file"
                          accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm,.m4v"
                          className="hidden"
                          onChange={(e) => handleVideoSelected(e.target.files)}
                        />
                      </label>
                      <button
                        type="button"
                        onClick={removeRefVideo}
                        className="inline-flex items-center gap-1 rounded-md border border-rose-200 bg-rose-50 px-2.5 py-1 text-[11px] font-medium text-rose-700 hover:bg-rose-100"
                      >
                        <Trash2 className="h-3 w-3" />
                        移除
                      </button>
                    </div>
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* 3. 商品描述 / 自定义视频脚本 */}
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
            <h2 className="text-sm font-semibold text-slate-900">3. 商品信息与视频脚本模式</h2>
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">商品名称 *</label>
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="如：莫兰迪 316 保温杯 500ml"
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">SKU 编码</label>
                <input
                  value={sku}
                  onChange={(e) => setSku(e.target.value)}
                  placeholder="留空自动生成"
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">类目</label>
                <input
                  value={category}
                  onChange={(e) => setCategory(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                />
              </div>
            </div>

            <div className="flex gap-2 pt-1">
              <button
                type="button"
                onClick={() => setInputMode("auto_script")}
                className={`rounded-lg px-3.5 py-1.5 text-xs font-semibold ${
                  inputMode === "auto_script"
                    ? "bg-indigo-600 text-white"
                    : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                }`}
              >
                模式 A：输入产品卖点（AI 自动写分镜）
              </button>
              <button
                type="button"
                onClick={() => setInputMode("custom_script")}
                className={`rounded-lg px-3.5 py-1.5 text-xs font-semibold ${
                  inputMode === "custom_script"
                    ? "bg-indigo-600 text-white"
                    : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                }`}
              >
                模式 B：粘贴已有视频脚本（忠实还原）
              </button>
            </div>

            {inputMode === "auto_script" ? (
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">
                  核心卖点描述（越具体成片越精准）
                </label>
                <textarea
                  rows={3}
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="例如：316医用级不锈钢内胆、12小时保冷保温、一盖双饮防漏设计、适合通勤和车载，磨砂手感防滑..."
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                />
              </div>
            ) : (
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">
                  自定义视频脚本（每行一个镜头台词或分镜说明）
                </label>
                <textarea
                  rows={4}
                  value={userScript}
                  onChange={(e) => setUserScript(e.target.value)}
                  placeholder={"镜头1：还在用漏水的普通水杯吗？看看这款颜值天花板！\n镜头2：316不锈钢内胆倒置不漏，一键单手开盖超丝滑！\n镜头3：点击下方小黄车，今天下单立减20元！"}
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                />
              </div>
            )}

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">
                  关联出海客户知识库（可选 · 自动注入卖点与美区合规规则）
                </label>
                <select
                  value={selectedClientId ?? ""}
                  onChange={(e) => setSelectedClientId(e.target.value ? Number(e.target.value) : null)}
                  className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  <option value="">不关联客户知识库（独立创作）</option>
                  {clients.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name} ({c.code} · {c.kb_provider === "weknora" ? "WeKnora" : "MySQL"})
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex items-end">
                <button
                  type="button"
                  disabled={checkingCompliance}
                  onClick={async () => {
                    const txt = inputMode === "custom_script" ? userScript : description;
                    if (!txt.trim() && !name.trim()) {
                      setError("请先填写商品名称或卖点/脚本后再执行美区合规预检");
                      return;
                    }
                    setError("");
                    setCheckingCompliance(true);
                    try {
                      const res = await api.preflightUsTkCompliance({
                        text: txt || name,
                        product_name: name,
                        client_id: selectedClientId,
                      });
                      setComplianceResult(res);
                    } catch (err) {
                      setError(err instanceof Error ? err.message : "合规预检失败");
                    } finally {
                      setCheckingCompliance(false);
                    }
                  }}
                  className="w-full inline-flex items-center justify-center gap-1.5 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs font-semibold text-amber-900 hover:bg-amber-100 transition"
                >
                  <ShieldAlert className="h-4 w-4 text-amber-600" />
                  {checkingCompliance ? "正在扫描美区风控红线..." : "创作前美区 TikTok 合规预检"}
                </button>
              </div>
            </div>

            {complianceResult && (
              <div
                className={`rounded-xl border p-3.5 text-xs space-y-2 ${
                  complianceResult.passed
                    ? "border-emerald-200 bg-emerald-50/60 text-emerald-900"
                    : "border-rose-200 bg-rose-50/70 text-rose-900"
                }`}
              >
                <div className="flex items-center justify-between font-semibold">
                  <span className="flex items-center gap-1.5">
                    {complianceResult.passed ? (
                      <ShieldCheck className="h-4 w-4 text-emerald-600" />
                    ) : (
                      <ShieldAlert className="h-4 w-4 text-rose-600" />
                    )}
                    美区风控评分：{complianceResult.score}/100（风险：{complianceResult.risk_level}）
                  </span>
                  <span>{complianceResult.passed ? "通过预检，可安心出片" : "命中美区红线，请修改文案"}</span>
                </div>
                {complianceResult.violations.map((v, i) => (
                  <div key={i} className="rounded-lg bg-white/90 border border-rose-200 p-2 text-[11px] space-y-0.5">
                    <div className="font-semibold text-rose-800">
                      [{v.section_ref}] 命中：{v.matched_terms.join(" / ")}
                    </div>
                    <div className="text-slate-700">{v.fix_suggestion}</div>
                  </div>
                ))}
                {complianceResult.required_disclaimers.length > 0 && (
                  <div className="text-[11px] text-amber-900">
                    法定免责声明建议：{complianceResult.required_disclaimers.join(" | ")}
                  </div>
                )}
              </div>
            )}

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">电商分镜模板</label>
                <select
                  value={templateId ?? ""}
                  onChange={(e) => setTemplateId(e.target.value ? Number(e.target.value) : null)}
                  className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  {templates.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">品牌视觉规范（可选）</label>
                <input
                  value={brandGuidelines}
                  onChange={(e) => setBrandGuidelines(e.target.value)}
                  placeholder="如：保持极简奶油风背景、严禁遮挡正面Logo"
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                />
              </div>
            </div>
          </div>

          {/* 4. 成本与渲染策略 */}
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
            <h2 className="text-sm font-semibold text-slate-900">4. 成本优化与后期总装配置</h2>
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">渲染档位（产品一致性优先推荐 HyperFrames）</label>
                <select
                  value={renderStrategy}
                  onChange={(e) =>
                    setRenderStrategy(e.target.value as "hyperframes_ecom" | "hybrid" | "all_ai")
                  }
                  className="w-full rounded-lg border border-indigo-300 bg-indigo-50/50 px-3 py-2 text-xs font-semibold text-indigo-950"
                >
                  <option value="hyperframes_ecom">
                    HyperFrames 100% 锁品动效档（默认推荐 · 0 变形 · ¥0 视频费 + FFmpeg 质检）
                  </option>
                  <option value="hybrid">极速省钱混剪档（1 镜 AI 视频 + 静镜）</option>
                  <option value="all_ai">全 AI 动态档（首尾帧复用）</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">API 计费通道</label>
                <select
                  value={billingTier}
                  onChange={(e) => setBillingTier(e.target.value as "batch" | "standard")}
                  className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  <option value="batch">Batch 半价异步（省 50%）</option>
                  <option value="standard">Standard 实时通道</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">分辨率与画幅</label>
                <div className="flex gap-2">
                  <select
                    value={resolution}
                    onChange={(e) => setResolution(e.target.value)}
                    className="w-1/2 rounded-lg border border-slate-300 bg-white px-2 py-2 text-sm"
                  >
                    <option value="720p">720p (省钱)</option>
                    <option value="1080p">1080p</option>
                    <option value="4k">4K</option>
                  </select>
                  <select
                    value={aspectRatio}
                    onChange={(e) => setAspectRatio(e.target.value)}
                    className="w-1/2 rounded-lg border border-slate-300 bg-white px-2 py-2 text-sm"
                  >
                    <option value="9:16">9:16 竖屏</option>
                    <option value="16:9">16:9 横屏</option>
                    <option value="1:1">1:1 方屏</option>
                  </select>
                </div>
              </div>
            </div>

            {renderStrategy === "hyperframes_ecom" ? (
              <div className="rounded-xl border border-emerald-200 bg-emerald-50/50 p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-xs font-semibold text-emerald-950">
                    HyperFrames 100% 产品外观锁定动效 + FFmpeg 自动物理质检（彻底消除视频扩散变形）
                  </div>
                  <span className="rounded-full bg-emerald-100 px-2.5 py-0.5 text-[10px] font-semibold text-emerald-800">
                    {hyperframesReady ? "HyperFrames 本地 CLI 已就绪" : "FFmpeg 自动兜底"}
                  </span>
                </div>
                <p className="text-[11px] leading-relaxed text-emerald-800/90">
                  先通过多图锁品图生图（优先 CLIProxy）锁定每一镜的真实商品外观，再用 HyperFrames (HTML/CSS + GSAP) 渲染丝滑推拉运镜、毛玻璃卖点动效与进度条，并叠加高清口播配音 + 动态 BGM/SFX，最后自动跑 FFmpeg 6 项质检并出抽帧总览表。
                </p>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                  <div>
                    <label className="block text-[11px] font-medium text-slate-700 mb-1">动效合成引擎</label>
                    <select
                      value={hfEngine}
                      onChange={(e) => setHfEngine(e.target.value as "hyperframes" | "ffmpeg")}
                      className="w-full rounded-lg border border-emerald-200 bg-white px-2.5 py-2 text-xs"
                    >
                      <option value="hyperframes">HyperFrames 动效（推荐）</option>
                      <option value="ffmpeg">FFmpeg 极速直出</option>
                    </select>
                  </div>
                  <div>
                    <label className="block text-[11px] font-medium text-slate-700 mb-1">商业画风</label>
                    <select
                      value={hfVisualStyle}
                      onChange={(e) => setHfVisualStyle(e.target.value as typeof hfVisualStyle)}
                      className="w-full rounded-lg border border-emerald-200 bg-white px-2.5 py-2 text-xs"
                    >
                      <option value="studio_luxury">高级商业棚拍（推荐）</option>
                      <option value="cream_minimal">极简奶油种草风</option>
                      <option value="warm_home">温馨居家实拍</option>
                      <option value="tech_clean">现代科技质感</option>
                    </select>
                  </div>
                  <div>
                    <label className="block text-[11px] font-medium text-slate-700 mb-1">转场动效</label>
                    <select
                      value={hfTransition}
                      onChange={(e) => setHfTransition(e.target.value as typeof hfTransition)}
                      className="w-full rounded-lg border border-emerald-200 bg-white px-2.5 py-2 text-xs"
                    >
                      <option value="fade">柔和淡入淡出</option>
                      <option value="slideleft">平滑左滑翻页</option>
                      <option value="dissolve">胶片溶图过渡</option>
                      <option value="cut">节奏直切</option>
                    </select>
                  </div>
                  <div>
                    <label className="block text-[11px] font-medium text-slate-700 mb-1">锁品镜数（~15s）</label>
                    <select
                      value={hfSlideCount}
                      onChange={(e) => setHfSlideCount(Number(e.target.value))}
                      className="w-full rounded-lg border border-emerald-200 bg-white px-2.5 py-2 text-xs"
                    >
                      <option value={3}>3 镜（精悍 ~12s）</option>
                      <option value={4}>4 镜（推荐 ~15s）</option>
                      <option value={5}>5 镜（丰富 ~18s）</option>
                    </select>
                  </div>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
                  <div>
                    <label className="block text-[11px] font-medium text-slate-700 mb-1">
                      带货口播配音引擎（自动按句拉足时长绝不截断）
                    </label>
                    <select
                      value={ttsEngine}
                      onChange={(e) => {
                        const next = e.target.value as "minimax_tts" | "gemini_tts" | "edge_tts";
                        setTtsEngine(next);
                        if (next === "edge_tts") {
                          setVoiceName(resolveDefaultEdgeVoice(language));
                        } else {
                          const list =
                            next === "minimax_tts"
                              ? voiceCatalog.minimax_voices
                              : voiceCatalog.gemini_voices;
                          if (list.length > 0) setVoiceName(list[0].id);
                        }
                      }}
                      className="w-full rounded-lg border border-emerald-200 bg-white px-2.5 py-2 text-xs font-medium text-slate-800"
                    >
                      <option value="minimax_tts">MiniMax 海螺 Speech 2.6（支持多语种 language_boost）</option>
                      <option value="gemini_tts">Google Gemini 3.8 Flash-Lite TTS（多语种自然声线）</option>
                      <option value="edge_tts">Edge-TTS 免费多语种音色（¥0 · 覆盖英/韩/日/德/马来等）</option>
                    </select>
                  </div>
                  <div>
                    <label className="block text-[11px] font-medium text-slate-700 mb-1">选择带货音色</label>
                    <select
                      value={voiceName}
                      onChange={(e) => setVoiceName(e.target.value)}
                      className="w-full rounded-lg border border-emerald-200 bg-white px-2.5 py-2 text-xs text-slate-800"
                    >
                      {(ttsEngine === "minimax_tts"
                        ? voiceCatalog.minimax_voices
                        : ttsEngine === "gemini_tts"
                          ? voiceCatalog.gemini_voices
                          : [...voiceCatalog.edge_voices].sort((a, b) => {
                              const prefix = language.split("-")[0].toLowerCase();
                              const aMatch = (a.language || a.id).toLowerCase().startsWith(`${prefix}-`) ? 0 : 1;
                              const bMatch = (b.language || b.id).toLowerCase().startsWith(`${prefix}-`) ? 0 : 1;
                              return aMatch - bMatch;
                            })
                      ).map((v) => (
                        <option key={v.id} value={v.id}>
                          {v.label}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>
              </div>
            ) : (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1 items-start">
              <div>
                <label className="block text-xs font-semibold text-emerald-800 mb-1">
                  视频生成模型
                </label>
                <select
                  value={videoProvider}
                  onChange={(e) => {
                    const next = e.target.value as
                      | "gemini_omni"
                      | "minimax_first"
                      | "minimax_only"
                      | "gflow_first"
                      | "gflow_only";
                    setVideoProvider(next);
                    if (next === "gemini_omni" || next.startsWith("gflow")) {
                      setAudioSyncMode("native_audio");
                      setShowAdvancedAudio(false);
                    }
                  }}
                  className="w-full rounded-lg border border-emerald-300 bg-emerald-50/60 px-3 py-2 text-xs font-medium text-emerald-900"
                >
                  <option value="gflow_first">
                    Google Flow 免费积分优先（gflow-cli · 积分耗尽自动回退 MiniMax{envDefaultProvider === "gflow_first" ? " · 当前 .env 默认" : ""}）
                  </option>
                  <option value="gflow_only">
                    仅使用 Google Flow 免费积分（gflow-cli · $0 API 费，串行防风控{envDefaultProvider === "gflow_only" ? " · 当前 .env 默认" : ""}）
                  </option>
                  <option value="minimax_only">
                    仅使用 MiniMax 海螺（Hailuo 2.3/02 · 不消耗 Google 额度{envDefaultProvider === "minimax_only" ? " · 当前 .env 默认" : ""}）
                  </option>
                  <option value="gemini_omni">
                    Google Gemini Omni 1.2 Flash（原生人声 0ms 对口型{envDefaultProvider === "gemini_omni" ? " · 当前 .env 默认" : ""}）
                  </option>
                  <option value="minimax_first">
                    MiniMax 海螺优先（Hailuo 2.3/02，无额度自动回退 Omni 1.2 Flash{envDefaultProvider === "minimax_first" ? " · 当前 .env 默认" : ""}）
                  </option>
                </select>
                {videoProvider.startsWith("gflow") && (
                  <div
                    className={`mt-1.5 rounded-lg border px-2.5 py-1.5 text-[11px] ${
                      gflowStatus.auth_ok
                        ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                        : "border-amber-200 bg-amber-50 text-amber-800"
                    }`}
                  >
                    {gflowStatus.auth_ok
                      ? "✓ 已检测到 Google Flow 登录会话（后台自动串行排队 + 冷却间隔防风控）"
                      : "⚠ 尚未登录 Google Flow：请在终端先执行一次 backend/.venv/bin/gflow auth login --browser chrome"}
                  </div>
                )}
              </div>

              {videoProvider === "gemini_omni" && !showAdvancedAudio ? (
                <div className="sm:mt-5 rounded-lg border border-emerald-200 bg-emerald-50/50 px-3 py-2 text-xs text-emerald-900 flex items-center justify-between gap-2">
                  <span>
                    🎙️ 已开启 <b>原生人声 0ms 对口型</b>，无需另选配音（静镜自动补声）
                  </span>
                  <button
                    type="button"
                    onClick={() => setShowAdvancedAudio(true)}
                    className="shrink-0 text-[11px] font-medium text-emerald-700 underline hover:text-emerald-900"
                  >
                    自定义
                  </button>
                </div>
              ) : (
                <div>
                  <div className="flex items-center justify-between mb-1">
                    <label className="block text-xs font-medium text-slate-600">
                      {videoProvider === "gemini_omni" ? "高级配音模式（可选）" : "口播配音模式（MiniMax 视频为无声画面）"}
                    </label>
                    {videoProvider === "gemini_omni" && (
                      <button
                        type="button"
                        onClick={() => {
                          setAudioSyncMode("native_audio");
                          setShowAdvancedAudio(false);
                        }}
                        className="text-[11px] text-emerald-700 underline"
                      >
                        恢复默认原生人声
                      </button>
                    )}
                  </div>
                  <select
                    value={audioSyncMode}
                    onChange={(e) => setAudioSyncMode(e.target.value as "native_audio" | "tts_voiceover")}
                    className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-800"
                  >
                    <option value="native_audio">原生人声优先（无声镜/静镜自动补配音）</option>
                    <option value="tts_voiceover">全片统一外挂 TTS 口播配音（MiniMax / Edge-TTS）</option>
                  </select>
                </div>
              )}
              </div>
            )}

            {/* 背景音乐（BGM）与 Mixkit 免费商用剪辑音效（SFX） */}
            <div className="rounded-xl border border-indigo-200/80 bg-indigo-50/40 p-3.5 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="text-xs font-semibold text-indigo-900 flex items-center gap-1.5">
                  <Music className="h-3.5 w-3.5 text-indigo-600" />
                  背景音乐（BGM）与 Mixkit 免费商用音效（SFX）
                </div>
                <Link
                  href="/bgm"
                  className="text-[11px] font-medium text-indigo-700 hover:underline"
                >
                  曲库已就绪 {bgmTracks.length} 首 BGM / {sfxCount} 个免费 SFX · 去导入 YouTube / Mixkit 素材 →
                </Link>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div>
                  <label className="block text-[11px] font-medium text-slate-700 mb-1">
                    背景音乐模式（动态 -24dB 人声闪避）
                  </label>
                  <select
                    value={bgmMode}
                    onChange={(e) => setBgmMode(e.target.value as "mood_auto" | "specific_track" | "none")}
                    className="w-full rounded-lg border border-indigo-200 bg-white px-2.5 py-2 text-xs"
                  >
                    <option value="mood_auto">按情绪自动配乐（推荐 · 绝不抢人声）</option>
                    <option value="specific_track">指定曲库中的单曲（含已导入 YouTube）</option>
                    <option value="none">不加背景音乐</option>
                  </select>
                </div>

                {bgmMode === "mood_auto" && (
                  <div>
                    <label className="block text-[11px] font-medium text-slate-700 mb-1">
                      BGM 情绪风格
                    </label>
                    <select
                      value={bgmMood}
                      onChange={(e) =>
                        setBgmMood(
                          e.target.value as
                            | "tech_upbeat"
                            | "warm_daily"
                            | "romantic_sweet"
                            | "quirky_twist"
                            | "tense_comedy"
                        )
                      }
                      className="w-full rounded-lg border border-indigo-200 bg-white px-2.5 py-2 text-xs"
                    >
                      <option value="tech_upbeat">科技高燃（神器卖点/3C/个护推荐）</option>
                      <option value="warm_daily">日常温馨（居家百货/治愈种草）</option>
                      <option value="quirky_twist">俏皮反转（趣味痛点对比）</option>
                      <option value="romantic_sweet">浪漫甜宠（美妆/礼赠好物）</option>
                      <option value="tense_comedy">紧张悬念（强钩子痛点）</option>
                    </select>
                  </div>
                )}

                {bgmMode === "specific_track" && (
                  <div>
                    <label className="block text-[11px] font-medium text-slate-700 mb-1">
                      选择曲库背景音乐
                    </label>
                    <select
                      value={bgmTrackId ?? ""}
                      onChange={(e) => setBgmTrackId(e.target.value ? Number(e.target.value) : null)}
                      className="w-full rounded-lg border border-indigo-200 bg-white px-2.5 py-2 text-xs"
                    >
                      {bgmTracks.map((b) => (
                        <option key={b.id} value={b.id}>
                          {b.name} ({b.duration_sec}s)
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                <div>
                  <label className="block text-[11px] font-medium text-slate-700 mb-1">
                    Mixkit / 内置免费商用剪辑音效（SFX）
                  </label>
                  <select
                    value={sfxPreset}
                    onChange={(e) => setSfxPreset(e.target.value as "auto" | "subtle" | "punchy" | "none")}
                    className="w-full rounded-lg border border-indigo-200 bg-white px-2.5 py-2 text-xs"
                  >
                    <option value="auto">智能卡点（推荐：转场呼啸 + 卖点叮咚 + 促单气泡）</option>
                    <option value="subtle">轻柔转场（仅镜间轻呼啸 Whoosh）</option>
                    <option value="punchy">高燃强卡点（开场冲击 Hit + 转场 + 卖点叮咚）</option>
                    <option value="none">不加剪辑音效</option>
                  </select>
                </div>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-6 pt-1 text-xs text-slate-700">
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={requireFrameReview}
                  onChange={(e) => setRequireFrameReview(e.target.checked)}
                  className="rounded border-slate-300 text-indigo-600"
                />
                <span className="font-medium text-amber-800">开启人工审帧防火墙（推荐省废片费）</span>
              </label>
              {(videoProvider !== "gemini_omni" || showAdvancedAudio) && (
                <label className="inline-flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={enableTts}
                    onChange={(e) => setEnableTts(e.target.checked)}
                    className="rounded border-slate-300 text-indigo-600"
                  />
                  <span>启用 TTS 配音（静态/无声镜自动补声）</span>
                </label>
              )}
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={enableSubtitles}
                  onChange={(e) => setEnableSubtitles(e.target.checked)}
                  className="rounded border-slate-300 text-indigo-600"
                />
                <span>抖音/TikTok 安全区花字字幕</span>
              </label>
            </div>
          </div>
        </div>

        {/* 右侧：实时成本估算 + 提交 */}
        <div className="space-y-4">
          <CostEstimatorCard estimate={estimate} requireFrameReview={requireFrameReview} />
          <button
            type="submit"
            disabled={submitting}
            className="w-full flex items-center justify-center gap-2 rounded-xl bg-indigo-600 px-5 py-3.5 text-sm font-semibold text-white hover:bg-indigo-700 disabled:opacity-50 shadow-sm transition"
          >
            {submitting ? (
              submitStepMsg || "正在上传资产并入队..."
            ) : (
              <>
                <Sparkles className="h-4 w-4" />
                提交生产（先拆解分镜与锁首尾帧）
              </>
            )}
          </button>
          <div className="rounded-xl bg-slate-100 p-3.5 text-xs text-slate-600 leading-relaxed flex items-start gap-2">
            <ImagePlus className="h-4 w-4 shrink-0 text-slate-500 mt-0.5" />
            提示：如果想在花钱前零成本体验整套流程，可在根目录 <code className="bg-white px-1 rounded">.env</code> 中设置{" "}
            <code className="bg-white px-1 rounded">MOCK_AI_MODE=true</code>。
          </div>
        </div>
      </form>
    </div>
  );
}
