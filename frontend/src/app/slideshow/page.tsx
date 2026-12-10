"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  Clock,
  Globe,
  ImagePlus,
  Images,
  Music,
  Sparkles,
  Trash2,
  UploadCloud,
  Wand2,
} from "lucide-react";
import {
  api,
  BgmTrack,
  CostEstimate,
  LanguageOption,
  mediaUrl,
  Product,
  VideoTask,
  VoiceOption,
} from "@/lib/api";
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
  { value: "scene", label: "场景参考" },
];

const DEFAULT_TIKTOK_LANGUAGES: LanguageOption[] = [
  { code: "en-US", label: "英语（English）", native_name: "English", english_name: "English", region_hint: "美区 / 欧美", default_edge_voice: "en-US-JennyNeural", minimax_language_boost: "English", is_tiktok_supported: true },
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

const VISUAL_STYLES = [
  { value: "cream_minimal", label: "极简奶油风", desc: "柔和自然光 · 精致生活种草" },
  { value: "studio_luxury", label: "高级棚拍风", desc: "商业质感布光 · 突出细节与质感" },
  { value: "warm_home", label: "温馨居家风", desc: "真实生活场景 · 亲切自然有代入感" },
  { value: "tech_clean", label: "科技干净风", desc: "清爽利落构图 · 数码家电/功能亮点" },
] as const;

const TRANSITION_OPTIONS = [
  { value: "fade", label: "柔和淡入淡出（推荐）" },
  { value: "slideleft", label: "平滑左滑翻页" },
  { value: "dissolve", label: "胶片溶图过渡" },
  { value: "cut", label: "干脆直切" },
] as const;

const MOOD_LABELS: Record<string, string> = {
  warm_daily: "温馨日常",
  romantic_sweet: "轻柔治愈",
  tech_upbeat: "现代轻快",
  quirky_twist: "俏皮种草",
  tense_comedy: "戏剧节奏",
};

const STATUS_LABELS: Record<string, { text: string; cls: string }> = {
  PENDING: { text: "排队中", cls: "bg-slate-100 text-slate-600" },
  SCRIPTING: { text: "策划图文", cls: "bg-sky-100 text-sky-700" },
  KEYFRAME_GEN: { text: "生成介绍图中", cls: "bg-indigo-100 text-indigo-700" },
  WAIT_REVIEW: { text: "待审图放行", cls: "bg-amber-100 text-amber-800" },
  VIDEO_GEN: { text: "动效渲染中", cls: "bg-violet-100 text-violet-700" },
  POST_PROCESS: { text: "合成配乐成片", cls: "bg-fuchsia-100 text-fuchsia-700" },
  COMPLETED: { text: "已完成", cls: "bg-emerald-100 text-emerald-700" },
  FAILED: { text: "失败", cls: "bg-rose-100 text-rose-700" },
};

export default function SlideshowWorkbenchPage() {
  const router = useRouter();
  const [recentTasks, setRecentTasks] = useState<VideoTask[]>([]);
  const [bgmTracks, setBgmTracks] = useState<BgmTrack[]>([]);
  const [sfxCount, setSfxCount] = useState(0);
  const [estimate, setEstimate] = useState<CostEstimate | null>(null);

  // 商品来源：复用客户产品库 or 新建上传
  const [productSource, setProductSource] = useState<"existing" | "new">("existing");
  const [selectedClientId, setSelectedClientId] = useState<number | null>(null);
  const [reusedProduct, setReusedProduct] = useState<Product | null>(null);

  // 新建商品表单
  const [sku, setSku] = useState("");
  const [name, setName] = useState("");
  const [category, setCategory] = useState("日用百货");
  const [description, setDescription] = useState("");
  const [brandGuidelines, setBrandGuidelines] = useState("");
  const [images, setImages] = useState<LocalImageItem[]>([]);

  // 投放平台与语种（与单品视频工作台对齐）
  const [platform, setPlatform] = useState<"douyin" | "tiktok">("tiktok");
  const [language, setLanguage] = useState("en-US");
  const [tiktokLanguages, setTiktokLanguages] = useState<LanguageOption[]>(DEFAULT_TIKTOK_LANGUAGES);

  // 图文视频核心配置
  const [aspectRatio, setAspectRatio] = useState("9:16");
  const [resolution, setResolution] = useState("720p");
  const [billingTier, setBillingTier] = useState<"batch" | "standard">("batch");
  const [visualStyle, setVisualStyle] = useState<"cream_minimal" | "studio_luxury" | "warm_home" | "tech_clean">("cream_minimal");
  const [slideCount, setSlideCount] = useState<number>(5);
  const [slideDurationSec, setSlideDurationSec] = useState<number>(3);
  const [transitionStyle, setTransitionStyle] = useState<"fade" | "slideleft" | "dissolve" | "cut">("fade");
  const [composeEngine, setComposeEngine] = useState<"hyperframes" | "ffmpeg">("hyperframes");

  // 卖点脚本模式
  const [inputMode, setInputMode] = useState<"auto_script" | "custom_script">("auto_script");
  const [userScript, setUserScript] = useState("");

  // 背景音乐、音效与字幕（默认指定「内置·轻松日常治愈轻音乐」，支持自由切换与试听）
  const [bgmMode, setBgmMode] = useState<"mood_auto" | "specific_track" | "none">("specific_track");
  const [bgmMood, setBgmMood] = useState<"warm_daily" | "romantic_sweet" | "tech_upbeat" | "quirky_twist" | "tense_comedy">("warm_daily");
  const [bgmTrackId, setBgmTrackId] = useState<number | null>(null);
  const [sfxPreset, setSfxPreset] = useState<"subtle" | "auto" | "none">("subtle");
  const [enableSubtitles, setEnableSubtitles] = useState(true);
  const [enableTts, setEnableTts] = useState(false);
  const [ttsEngine, setTtsEngine] = useState<"minimax_tts" | "gemini_tts" | "edge_tts">("minimax_tts");
  const [voiceName, setVoiceName] = useState("Chinese (Mandarin)_Crisp_Girl");
  const [voiceCatalog, setVoiceCatalog] = useState<{
    minimax_voices: VoiceOption[];
    gemini_voices: VoiceOption[];
    edge_voices: VoiceOption[];
  }>({
    minimax_voices: [],
    gemini_voices: [],
    edge_voices: [],
  });
  const [requireFrameReview, setRequireFrameReview] = useState(true);

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (typeof window !== "undefined") {
      const sp = new URLSearchParams(window.location.search);
      const qCid = sp.get("client_id");
      const qPid = sp.get("product_id");
      if (qCid) setSelectedClientId(Number(qCid));
      if (qPid) {
        setProductSource("existing");
        api
          .listProducts({ clientId: qCid ? Number(qCid) : undefined })
          .then((list) => {
            const hit = list.find((p) => p.id === Number(qPid));
            if (hit) {
              setReusedProduct(hit);
              if (hit.client_id) setSelectedClientId(hit.client_id);
            }
          })
          .catch(() => {});
      }
    }
    api
      .listTasks()
      .then((all) => {
        setRecentTasks(all.filter((t) => t.render_strategy === "slideshow_only").slice(0, 6));
      })
      .catch(() => {});
    api
      .listVoices()
      .then((vc) => {
        setVoiceCatalog(vc);
        if (vc.minimax_voices.length > 0) {
          setVoiceName(vc.minimax_voices[0].id);
        }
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
          bgms.find((x) => x.name.includes("轻松日常治愈轻音乐")) ||
          bgms.find((x) => x.mood_tag === "warm_daily") ||
          bgms[0];
        if (preferred) setBgmTrackId(preferred.id);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    api
      .estimateCost({
        render_strategy: "slideshow_only",
        resolution,
        billing_tier: billingTier,
        shot_count: slideCount,
        task_count: 1,
      })
      .then(setEstimate)
      .catch(() => {});
  }, [resolution, billingTier, slideCount]);

  const selectedBgmTrack = useMemo(
    () => bgmTracks.find((t) => t.id === bgmTrackId) || null,
    [bgmTracks, bgmTrackId]
  );

  const estimatedDurationSec = useMemo(() => {
    const overlap = transitionStyle === "cut" ? 0 : Math.max(0, slideCount - 1) * 0.45;
    return Math.max(4, Math.round(slideCount * slideDurationSec - overlap));
  }, [slideCount, slideDurationSec, transitionStyle]);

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

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");

    let productId: number;
    let taskTitle: string;

    if (productSource === "existing") {
      if (!reusedProduct) {
        setError("请先从客户产品库选择一个商品，或切换到「上传新商品」");
        return;
      }
      if (!reusedProduct.assets || reusedProduct.assets.length === 0) {
        setError("所选商品暂无参考图，请切换其他商品或上传新商品图");
        return;
      }
      productId = reusedProduct.id;
      taskTitle = `${reusedProduct.name} · ${slideCount}图图文视频`;
    } else {
      if (!name.trim()) {
        setError("请输入商品名称");
        return;
      }
      if (images.length === 0) {
        setError("请至少上传 1 张产品实拍图（最多支持 14 张）");
        return;
      }
      productId = -1;
      taskTitle = `${name.trim()} · ${slideCount}图图文视频`;
    }

    if (inputMode === "custom_script" && !userScript.trim()) {
      setError("已选择自定义图文脚本，请输入每张图的展示内容或卖点文案");
      return;
    }

    setSubmitting(true);
    try {
      if (productSource === "new") {
        const created = await api.createProduct({
          sku: sku.trim() || `SLIDE-${Date.now().toString().slice(-6)}`,
          name: name.trim(),
          category,
          description: description.trim() || `${name.trim()} 高颜值实拍产品展示`,
          brand_guidelines: brandGuidelines.trim(),
          client_id: selectedClientId,
          sync_to_kb: Boolean(selectedClientId),
        });
        await api.uploadProductAssets(
          created.id,
          images.map((i) => i.file),
          images.map((i) => i.role)
        );
        productId = created.id;
      }

      const task = await api.createTask({
        product_id: productId,
        title: taskTitle,
        platform,
        language,
        aspect_ratio: aspectRatio,
        resolution,
        billing_tier: billingTier,
        render_strategy: "slideshow_only",
        require_frame_review: requireFrameReview,
        input_mode: inputMode,
        user_script: userScript.trim(),
        voice_config: {
          enable_tts: enableTts,
          tts_engine: ttsEngine,
          audio_sync_mode: "tts_voiceover",
          enable_subtitles: enableSubtitles,
          voice_name: voiceName || resolveDefaultEdgeVoice(language),
          bgm_mode: bgmMode,
          bgm_mood: bgmMood,
          bgm_track_id: bgmMode === "specific_track" ? bgmTrackId : null,
          enable_sfx: sfxPreset !== "none",
          sfx_preset: sfxPreset,
          image_provider: "auto",
          slide_count: slideCount,
          slide_duration_sec: slideDurationSec,
          transition_style: transitionStyle,
          visual_style: visualStyle,
          compose_engine: composeEngine,
          client_id: selectedClientId,
        },
      });

      router.push(`/tasks/${task.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交任务失败");
      setSubmitting(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-2.5">
            <h1 className="text-2xl font-bold text-slate-900">图文视频工坊</h1>
            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-3 py-1 text-xs font-semibold text-emerald-700">
              <Sparkles className="h-3.5 w-3.5" />
              高性价比 · 100% 锁品不跑形
            </span>
          </div>
          <p className="mt-1.5 text-sm text-slate-500">
            按目标投放平台与语言自动策划多角度卖点展示图，一键合成丝滑动效转场、安全区卖点字幕与舒缓背景音乐，快速产出适合店铺上新与测款的图文短视频。
          </p>
        </div>
        <Link
          href="/bgm"
          className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 shadow-sm hover:border-indigo-300 hover:text-indigo-700"
        >
          <Music className="h-3.5 w-3.5 text-indigo-600" />
          管理背景音乐与音效库（{bgmTracks.length} 首）
        </Link>
      </div>

      <form onSubmit={handleSubmit} className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        {/* 左侧主配置区 */}
        <div className="lg:col-span-2 space-y-6">
          {/* 卡片 1：投放平台与目标语种（与单品视频工作台对齐） */}
          <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm space-y-4">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
              <span className="flex h-6 w-6 items-center justify-center rounded-full bg-indigo-600 text-xs text-white">
                1
              </span>
              选择投放平台与目标语种
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <button
                type="button"
                onClick={() => handlePlatformSwitch("douyin")}
                className={`rounded-xl border p-3.5 text-left transition ${
                  platform === "douyin"
                    ? "border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600"
                    : "border-slate-200 hover:bg-slate-50"
                }`}
              >
                <div className="font-semibold text-sm text-slate-900">国内抖音 / 小红书</div>
                <div className="text-xs text-slate-500 mt-0.5">
                  中文卖点字幕与配音 · 9:16 竖屏 · 适配国内种草与带货场景
                </div>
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
                  默认美区英语 · 支持英/韩/日/德/马来/泰/越/印尼/西/法 · 全外语字幕与场景
                </div>
              </button>
            </div>

            {platform === "tiktok" && (
              <div className="rounded-xl border border-indigo-200 bg-indigo-50/40 p-4 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-xs font-semibold text-indigo-950 flex items-center gap-1.5">
                    <Globe className="h-4 w-4 text-indigo-600" />
                    选择海外 TikTok 目标语种（图文卖点文案、字幕与旁白自动切换为对应语言）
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
                  所选语种将同步应用于画面场景风格、卡片卖点标题、视频字幕及可选语音旁白，避免出现中文混入海外视频。
                </div>
              </div>
            )}
          </section>

          {/* 卡片 2：商品图片与卖点描述 */}
          <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <span className="flex h-6 w-6 items-center justify-center rounded-full bg-indigo-600 text-xs text-white">
                  2
                </span>
                商品原图与产品描述（作为锁品视觉基准）
              </div>
              <div className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-0.5 text-xs">
                <button
                  type="button"
                  onClick={() => setProductSource("existing")}
                  className={`rounded-md px-3 py-1 font-medium transition ${
                    productSource === "existing"
                      ? "bg-white text-indigo-700 shadow-sm"
                      : "text-slate-600 hover:text-slate-900"
                  }`}
                >
                  复用客户产品库
                </button>
                <button
                  type="button"
                  onClick={() => setProductSource("new")}
                  className={`rounded-md px-3 py-1 font-medium transition ${
                    productSource === "new"
                      ? "bg-white text-indigo-700 shadow-sm"
                      : "text-slate-600 hover:text-slate-900"
                  }`}
                >
                  上传新商品
                </button>
              </div>
            </div>

            {productSource === "existing" ? (
              <ClientProductPicker
                selectedClientId={selectedClientId}
                selectedProductId={reusedProduct?.id ?? null}
                onClientChange={(cid) => setSelectedClientId(cid)}
                onSelectProduct={(prod) => {
                  setReusedProduct(prod);
                  if (prod?.client_id) setSelectedClientId(prod.client_id);
                }}
                title="从客户产品库选择商品（自动带入实拍图与卖点）"
              />
            ) : (
              <>
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">商品名称 *</label>
                    <input
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                      placeholder={platform === "tiktok" ? "例如：2-in-1 Electric Nail Clipper" : "例如：打磨一体电动指甲刀"}
                      className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">商品 SKU（可选）</label>
                    <input
                      value={sku}
                      onChange={(e) => setSku(e.target.value)}
                      placeholder="留空自动生成"
                      className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">类目</label>
                    <select
                      value={category}
                      onChange={(e) => setCategory(e.target.value)}
                      className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none bg-white"
                    >
                      <option>日用百货</option>
                      <option>美妆个护</option>
                      <option>数码家电</option>
                      <option>家居收纳</option>
                      <option>服饰鞋包</option>
                      <option>食品饮品</option>
                    </select>
                  </div>
                </div>

                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">
                    产品描述与核心卖点（AI 将据此拆解每张产品介绍图的场景和字幕卖点）
                  </label>
                  <textarea
                    rows={3}
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                    placeholder="例如：修剪打磨二合一、隐藏式安全刀头不伤手、自带碎屑收纳仓一倒即净、低噪静音、Type-C 充电长续航..."
                    className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                  />
                </div>

                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">
                    品牌视觉规范 / 禁止项（可选）
                  </label>
                  <input
                    value={brandGuidelines}
                    onChange={(e) => setBrandGuidelines(e.target.value)}
                    placeholder="例如：保持机身配色一致、严禁篡改 Logo、背景干净无杂物"
                    className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                  />
                </div>

                {/* 多图上传区域 */}
                <div>
                  <div className="flex items-center justify-between mb-2">
                    <label className="text-xs font-medium text-slate-700">
                      上传产品实拍图（已选 {images.length}/14 张，多角度图可大幅提升外观还原度）
                    </label>
                    <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg bg-indigo-50 px-3 py-1.5 text-xs font-semibold text-indigo-700 hover:bg-indigo-100">
                      <ImagePlus className="h-3.5 w-3.5" />
                      添加图片
                      <input
                        type="file"
                        accept="image/*"
                        multiple
                        className="hidden"
                        onChange={(e) => handleFilesSelected(e.target.files)}
                      />
                    </label>
                  </div>

                  {images.length === 0 ? (
                    <label className="flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed border-slate-300 bg-slate-50 px-6 py-8 text-center hover:border-indigo-400 hover:bg-indigo-50/30 transition">
                      <UploadCloud className="h-8 w-8 text-indigo-500 mb-2" />
                      <div className="text-sm font-medium text-slate-700">点击或拖拽上传商品白底图 / 实拍图</div>
                      <div className="mt-1 text-xs text-slate-400">
                        支持 JPG / PNG / WebP，最多 14 张（主图、细节图、包装图）
                      </div>
                      <input
                        type="file"
                        accept="image/*"
                        multiple
                        className="hidden"
                        onChange={(e) => handleFilesSelected(e.target.files)}
                      />
                    </label>
                  ) : (
                    <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                      {images.map((item, idx) => (
                        <div
                          key={item.previewUrl}
                          className="relative rounded-xl border border-slate-200 bg-slate-50 p-2 space-y-1.5"
                        >
                          <img
                            src={item.previewUrl}
                            alt={`ref-${idx}`}
                            className="h-28 w-full rounded-lg object-cover bg-white"
                          />
                          <div className="flex items-center gap-1">
                            <select
                              value={item.role}
                              onChange={(e) =>
                                setImages((prev) =>
                                  prev.map((x, i) => (i === idx ? { ...x, role: e.target.value } : x))
                                )
                              }
                              className="w-full rounded-md border border-slate-200 bg-white px-1.5 py-1 text-[11px]"
                            >
                              {ASSET_ROLES.map((r) => (
                                <option key={r.value} value={r.value}>
                                  {r.label}
                                </option>
                              ))}
                            </select>
                            <button
                              type="button"
                              onClick={() => removeImage(idx)}
                              className="rounded-md p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                              title="删除"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </>
            )}
          </section>

          {/* 卡片 3：画面风格、呈现方式与轮播节奏 */}
          <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm space-y-5">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
              <span className="flex h-6 w-6 items-center justify-center rounded-full bg-indigo-600 text-xs text-white">
                3
              </span>
              画面风格、排版动效与轮播节奏
            </div>

            {/* 呈现方式 */}
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-2">画面包装与呈现方式</label>
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                <button
                  type="button"
                  onClick={() => setComposeEngine("hyperframes")}
                  className={`rounded-xl border p-3.5 text-left transition ${
                    composeEngine === "hyperframes"
                      ? "border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600"
                      : "border-slate-200 hover:border-slate-300"
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold text-slate-900">精致动效卡片（推荐）</span>
                    <span className="rounded bg-indigo-100 px-1.5 py-0.5 text-[10px] font-semibold text-indigo-700">
                      高质感
                    </span>
                  </div>
                  <div className="mt-1 text-[11px] leading-snug text-slate-500">
                    毛玻璃卖点卡片、顶部步骤进度条与柔和运镜转场，适合精品主图与高转化种草。
                  </div>
                </button>
                <button
                  type="button"
                  onClick={() => setComposeEngine("ffmpeg")}
                  className={`rounded-xl border p-3.5 text-left transition ${
                    composeEngine === "ffmpeg"
                      ? "border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600"
                      : "border-slate-200 hover:border-slate-300"
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold text-slate-900">极速轻量轮播</span>
                    <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
                      出片更快
                    </span>
                  </div>
                  <div className="mt-1 text-[11px] leading-snug text-slate-500">
                    经典平滑推拉运镜 + 安全区字幕 + 舒缓背景音乐，适合大批量快速上新测款。
                  </div>
                </button>
              </div>
            </div>

            {/* 视觉风格 */}
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-2">产品介绍图统一画风</label>
              <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                {VISUAL_STYLES.map((st) => (
                  <button
                    key={st.value}
                    type="button"
                    onClick={() => setVisualStyle(st.value)}
                    className={`rounded-xl border p-3 text-left transition ${
                      visualStyle === st.value
                        ? "border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600"
                        : "border-slate-200 hover:border-slate-300"
                    }`}
                  >
                    <div className="text-xs font-semibold text-slate-900">{st.label}</div>
                    <div className="mt-1 text-[11px] leading-snug text-slate-500">{st.desc}</div>
                  </button>
                ))}
              </div>
            </div>

            {/* 页数、每张秒数、转场、画面参数 */}
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-3">
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">生成介绍图张数</label>
                <select
                  value={slideCount}
                  onChange={(e) => setSlideCount(Number(e.target.value))}
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  <option value={4}>4 张卡片（精简）</option>
                  <option value={5}>5 张卡片（推荐 ~15s）</option>
                  <option value={6}>6 张卡片（细节丰富）</option>
                  <option value={8}>8 张卡片（全卖点展示）</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">每张停留时长</label>
                <select
                  value={slideDurationSec}
                  onChange={(e) => setSlideDurationSec(Number(e.target.value))}
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  <option value={2}>2 秒 / 张（明快）</option>
                  <option value={3}>3 秒 / 张（舒缓推荐）</option>
                  <option value={4}>4 秒 / 张（慢节奏）</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">图片转场动效</label>
                <select
                  value={transitionStyle}
                  onChange={(e) => setTransitionStyle(e.target.value as typeof transitionStyle)}
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  {TRANSITION_OPTIONS.map((t) => (
                    <option key={t.value} value={t.value}>
                      {t.label}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">画面比例</label>
                <select
                  value={aspectRatio}
                  onChange={(e) => setAspectRatio(e.target.value)}
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  <option value="9:16">9:16 竖屏（TikTok/抖音/小红书）</option>
                  <option value="16:9">16:9 横屏</option>
                  <option value="1:1">1:1 商品主图方屏</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">输出清晰度</label>
                <select
                  value={resolution}
                  onChange={(e) => setResolution(e.target.value)}
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  <option value="720p">720p 高清（推荐）</option>
                  <option value="1080p">1080p 超清细节</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">生成速度档位</label>
                <select
                  value={billingTier}
                  onChange={(e) => setBillingTier(e.target.value as "batch" | "standard")}
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  <option value="batch">经济省费档（推荐）</option>
                  <option value="standard">标准优先档</option>
                </select>
              </div>
            </div>

            {/* 自定义卡片文案模式 */}
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 text-xs font-semibold text-slate-800">
                  <Wand2 className="h-3.5 w-3.5 text-indigo-600" />
                  卡片卖点策划方式
                </div>
                <div className="inline-flex rounded-lg border border-slate-200 bg-white p-0.5 text-xs">
                  <button
                    type="button"
                    onClick={() => setInputMode("auto_script")}
                    className={`rounded-md px-2.5 py-1 font-medium ${
                      inputMode === "auto_script" ? "bg-indigo-600 text-white" : "text-slate-600"
                    }`}
                  >
                    AI 自动策划 {slideCount} 张图
                  </button>
                  <button
                    type="button"
                    onClick={() => setInputMode("custom_script")}
                    className={`rounded-md px-2.5 py-1 font-medium ${
                      inputMode === "custom_script" ? "bg-indigo-600 text-white" : "text-slate-600"
                    }`}
                  >
                    自定义每张图文案
                  </button>
                </div>
              </div>
              {inputMode === "custom_script" ? (
                <textarea
                  rows={4}
                  value={userScript}
                  onChange={(e) => setUserScript(e.target.value)}
                  placeholder={
                    platform === "tiktok"
                      ? `示例（英文/目标语种）：\nSlide 1: Clean desktop hero shot, caption: Upgrade your daily routine\nSlide 2: Macro detail close-up, caption: Built with premium safe materials\nSlide 3: Easy everyday use, caption: Effortless & mess-free design\nSlide 4: Lifestyle scene, caption: Perfect for home and travel\nSlide 5: Closing CTA, caption: Tap below to shop now`
                      : `示例：\n图1：奶油桌面全景封面，展示整机高级质感，字幕：颜值与实力一步到位\n图2：核心细节特写，字幕：贴心安全设计 家人放心用\n图3：便捷使用特写，字幕：省心顺手 一键搞定\n图4：日常居家使用场景，字幕：轻音柔和 居家出差都方便\n图5：精致定格收尾，字幕：点左下角立享好价`
                  }
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs leading-relaxed focus:border-indigo-500 focus:outline-none"
                />
              ) : (
                <p className="text-xs text-slate-500">
                  AI 将结合目标平台（{platform === "tiktok" ? `TikTok · ${language}` : "抖音/小红书 · 中文"}）自动设计 {slideCount} 张高转化产品介绍图（封面吸睛 → 核心卖点特写 → 材质工艺 → 真实使用场景 → 促单定格），预计总时长约{" "}
                  <strong className="text-slate-800">{estimatedDurationSec} 秒</strong>。
                </p>
              )}
            </div>
          </section>

          {/* 卡片 4：背景音乐、音效与字幕 */}
          <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm space-y-4">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <span className="flex h-6 w-6 items-center justify-center rounded-full bg-indigo-600 text-xs text-white">
                  4
                </span>
                背景音乐、音效与字幕配音
              </div>
              <span className="text-xs text-emerald-700 font-medium">
                曲库可用 {bgmTracks.length} 首背景音乐 / {sfxCount} 个音效
              </span>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">背景音乐模式</label>
                <select
                  value={bgmMode}
                  onChange={(e) => setBgmMode(e.target.value as typeof bgmMode)}
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  <option value="specific_track">自选曲库单曲（推荐）</option>
                  <option value="mood_auto">按氛围自动配乐</option>
                  <option value="none">不加背景音乐</option>
                </select>
              </div>

              {bgmMode === "mood_auto" && (
                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">舒缓情绪风格</label>
                  <select
                    value={bgmMood}
                    onChange={(e) => setBgmMood(e.target.value as typeof bgmMood)}
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                  >
                    <option value="warm_daily">温馨日常 · 轻松治愈（推荐）</option>
                    <option value="romantic_sweet">轻柔钢琴 · 优雅放松</option>
                    <option value="tech_upbeat">轻快清新 · 现代质感</option>
                    <option value="quirky_twist">俏皮轻节奏 · 种草吸睛</option>
                  </select>
                </div>
              )}

              {bgmMode === "specific_track" && (
                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">选择背景音乐</label>
                  <select
                    value={bgmTrackId ?? ""}
                    onChange={(e) => setBgmTrackId(e.target.value ? Number(e.target.value) : null)}
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                  >
                    {bgmTracks.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name}（{MOOD_LABELS[t.mood_tag] || t.mood_tag}）
                      </option>
                    ))}
                  </select>
                </div>
              )}

              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">转场轻柔音效</label>
                <select
                  value={sfxPreset}
                  onChange={(e) => setSfxPreset(e.target.value as typeof sfxPreset)}
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  <option value="subtle">轻柔点缀（不喧宾夺主 · 推荐）</option>
                  <option value="auto">标准转场提示音</option>
                  <option value="none">纯音乐无音效</option>
                </select>
              </div>
            </div>

            {bgmMode === "specific_track" && selectedBgmTrack?.audio_url && (
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-slate-50/70 px-3.5 py-2.5">
                <div className="flex items-center gap-2 text-xs text-slate-700 min-w-0">
                  <Music className="h-4 w-4 text-indigo-600 shrink-0" />
                  <span className="font-medium truncate">试听：{selectedBgmTrack.name}</span>
                </div>
                <audio
                  key={selectedBgmTrack.id}
                  controls
                  preload="none"
                  src={mediaUrl(selectedBgmTrack.audio_url)}
                  className="h-8 max-w-full sm:w-72"
                />
              </div>
            )}

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 pt-1">
              <label className="flex items-start gap-2.5 rounded-xl border border-slate-200 p-3 cursor-pointer hover:bg-slate-50">
                <input
                  type="checkbox"
                  checked={enableSubtitles}
                  onChange={(e) => setEnableSubtitles(e.target.checked)}
                  className="mt-0.5 rounded border-slate-300 text-indigo-600"
                />
                <div className="text-xs">
                  <div className="font-semibold text-slate-800">叠加卖点字幕</div>
                  <div className="text-slate-500 mt-0.5">在安全区展示每张图核心卖点文案</div>
                </div>
              </label>

              <label className="flex items-start gap-2.5 rounded-xl border border-slate-200 p-3 cursor-pointer hover:bg-slate-50">
                <input
                  type="checkbox"
                  checked={enableTts}
                  onChange={(e) => setEnableTts(e.target.checked)}
                  className="mt-0.5 rounded border-slate-300 text-indigo-600"
                />
                <div className="text-xs">
                  <div className="font-semibold text-slate-800">开启 AI 语音旁白配音</div>
                  <div className="text-slate-500 mt-0.5">按所选语种自动朗读卖点并柔和压低背景音</div>
                </div>
              </label>

              <label className="flex items-start gap-2.5 rounded-xl border border-amber-200 bg-amber-50/50 p-3 cursor-pointer hover:bg-amber-50">
                <input
                  type="checkbox"
                  checked={requireFrameReview}
                  onChange={(e) => setRequireFrameReview(e.target.checked)}
                  className="mt-0.5 rounded border-amber-400 text-amber-600"
                />
                <div className="text-xs">
                  <div className="font-semibold text-amber-900">人工审图再合成</div>
                  <div className="text-amber-700 mt-0.5">先确认 {slideCount} 张介绍图满意后再合成成片</div>
                </div>
              </label>
            </div>

            {enableTts && (
              <div className="rounded-xl border border-indigo-200 bg-indigo-50/50 p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-xs font-semibold text-indigo-950">
                    语音旁白声线选择（自动匹配每句语速，避免话没说完就切页）
                  </div>
                  <span className="text-[11px] text-indigo-700">旁白播放时背景音乐自动柔和避让</span>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div>
                    <label className="block text-[11px] font-medium text-slate-700 mb-1">配音风格档位</label>
                    <select
                      value={ttsEngine}
                      onChange={(e) => {
                        const next = e.target.value as "minimax_tts" | "gemini_tts" | "edge_tts";
                        setTtsEngine(next);
                        if (next === "edge_tts") {
                          setVoiceName(resolveDefaultEdgeVoice(language));
                          return;
                        }
                        const list =
                          next === "minimax_tts"
                            ? voiceCatalog.minimax_voices
                            : voiceCatalog.gemini_voices;
                        if (list.length > 0) setVoiceName(list[0].id);
                      }}
                      className="w-full rounded-lg border border-indigo-200 bg-white px-3 py-2 text-xs font-medium text-slate-800"
                    >
                      <option value="minimax_tts">自然带货声线（多语种推荐）</option>
                      <option value="gemini_tts">细腻情感声线</option>
                      <option value="edge_tts">轻量多语种声线（经济零费）</option>
                    </select>
                  </div>
                  <div>
                    <label className="block text-[11px] font-medium text-slate-700 mb-1">选择音色</label>
                    <select
                      value={voiceName}
                      onChange={(e) => setVoiceName(e.target.value)}
                      className="w-full rounded-lg border border-indigo-200 bg-white px-3 py-2 text-xs text-slate-800"
                    >
                      {(ttsEngine === "minimax_tts"
                        ? voiceCatalog.minimax_voices
                        : ttsEngine === "gemini_tts"
                          ? voiceCatalog.gemini_voices
                          : voiceCatalog.edge_voices
                      ).map((v) => (
                        <option key={v.id} value={v.id}>
                          {v.label}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>
              </div>
            )}
          </section>
        </div>

        {/* 右侧：实时成本预估 + 提交 + 历史图文任务 */}
        <div className="space-y-5">
          <div className="sticky top-6 space-y-5">
            <CostEstimatorCard estimate={estimate} requireFrameReview={requireFrameReview} />

            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-3">
              <div className="flex items-center justify-between text-xs text-slate-600">
                <span className="flex items-center gap-1.5">
                  <Globe className="h-3.5 w-3.5 text-indigo-600" />
                  投放平台与语言
                </span>
                <span className="font-semibold text-slate-900">
                  {platform === "tiktok" ? `TikTok · ${language}` : "抖音/小红书 · 中文"}
                </span>
              </div>
              <div className="flex items-center justify-between text-xs text-slate-600">
                <span className="flex items-center gap-1.5">
                  <Images className="h-3.5 w-3.5 text-indigo-600" />
                  生成卡片 & 时长
                </span>
                <span className="font-semibold text-slate-900">
                  {slideCount} 张图 · 约 {estimatedDurationSec} 秒
                </span>
              </div>
              <div className="flex items-center justify-between text-xs text-slate-600">
                <span className="flex items-center gap-1.5">
                  <Clock className="h-3.5 w-3.5 text-emerald-600" />
                  视频合成方式
                </span>
                <span className="font-semibold text-emerald-700">
                  {composeEngine === "hyperframes" ? "精致动效卡片" : "极速轻量轮播"}
                </span>
              </div>

              {error && (
                <div className="rounded-xl bg-rose-50 border border-rose-200 px-3 py-2 text-xs text-rose-700">
                  {error}
                </div>
              )}

              <button
                type="submit"
                disabled={submitting}
                className="w-full rounded-xl bg-indigo-600 py-3 text-sm font-semibold text-white shadow-sm hover:bg-indigo-700 disabled:opacity-60 transition"
              >
                {submitting ? "正在创建图文视频任务..." : "立即生成图文视频"}
              </button>
              <p className="text-[11px] leading-relaxed text-slate-400 text-center">
                支持在任务详情页单张微调重画并重新合成成片
              </p>
            </div>

            {recentTasks.length > 0 && (
              <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-3">
                <div className="text-xs font-semibold text-slate-900">最近图文视频任务</div>
                <div className="space-y-2">
                  {recentTasks.map((t) => {
                    const st = STATUS_LABELS[t.status] || {
                      text: t.status,
                      cls: "bg-slate-100 text-slate-600",
                    };
                    return (
                      <Link
                        key={t.id}
                        href={`/tasks/${t.id}`}
                        className="flex items-center justify-between gap-2 rounded-xl border border-slate-100 bg-slate-50/70 px-3 py-2 hover:border-indigo-200 hover:bg-indigo-50/40 transition"
                      >
                        <div className="min-w-0">
                          <div className="truncate text-xs font-semibold text-slate-800">{t.title}</div>
                          <div className="text-[11px] text-slate-400">
                            #{t.id} · ${Number(t.actual_cost_usd || 0).toFixed(3)}
                          </div>
                        </div>
                        <span className={`shrink-0 rounded-full px-2 py-0.5 text-[10px] font-semibold ${st.cls}`}>
                          {st.text}
                        </span>
                      </Link>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        </div>
      </form>
    </div>
  );
}
