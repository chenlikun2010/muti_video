"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  CheckCircle2,
  Clock,
  ImagePlus,
  Images,
  Music,
  Package,
  Sparkles,
  Trash2,
  UploadCloud,
  Wand2,
} from "lucide-react";
import {
  api,
  BgmTrack,
  CostEstimate,
  mediaUrl,
  Product,
  ProviderRoutingStatus,
  VideoTask,
  VoiceOption,
} from "@/lib/api";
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

const VISUAL_STYLES = [
  { value: "cream_minimal", label: "极简奶油风", desc: "柔和自然光 · 小红书/抖音种草爆款" },
  { value: "studio_luxury", label: "高级棚拍风", desc: "商业质感布光 · 突出细节与高级感" },
  { value: "warm_home", label: "温馨居家风", desc: "真实生活场景 · 亲切自然无距离感" },
  { value: "tech_clean", label: "科技干净风", desc: "清爽利落构图 · 数码家电/功能亮点" },
] as const;

const TRANSITION_OPTIONS = [
  { value: "fade", label: "柔和淡入淡出（推荐）" },
  { value: "slideleft", label: "平滑左滑翻页" },
  { value: "dissolve", label: "胶片溶图过渡" },
  { value: "cut", label: "干脆直切" },
] as const;

const STATUS_LABELS: Record<string, { text: string; cls: string }> = {
  PENDING: { text: "排队中", cls: "bg-slate-100 text-slate-600" },
  SCRIPTING: { text: "策划图文", cls: "bg-sky-100 text-sky-700" },
  KEYFRAME_GEN: { text: "图生图绘制中", cls: "bg-indigo-100 text-indigo-700" },
  WAIT_REVIEW: { text: "待审图放行", cls: "bg-amber-100 text-amber-800" },
  VIDEO_GEN: { text: "本地运镜渲染", cls: "bg-violet-100 text-violet-700" },
  POST_PROCESS: { text: "合成 BGM 成片", cls: "bg-fuchsia-100 text-fuchsia-700" },
  COMPLETED: { text: "已完成", cls: "bg-emerald-100 text-emerald-700" },
  FAILED: { text: "失败", cls: "bg-rose-100 text-rose-700" },
};

export default function SlideshowWorkbenchPage() {
  const router = useRouter();
  const [products, setProducts] = useState<Product[]>([]);
  const [recentTasks, setRecentTasks] = useState<VideoTask[]>([]);
  const [bgmTracks, setBgmTracks] = useState<BgmTrack[]>([]);
  const [sfxCount, setSfxCount] = useState(0);
  const [providerInfo, setProviderInfo] = useState<ProviderRoutingStatus | null>(null);
  const [estimate, setEstimate] = useState<CostEstimate | null>(null);

  // 商品来源：新建上传 or 复用已有商品
  const [productSource, setProductSource] = useState<"new" | "existing">("new");
  const [selectedProductId, setSelectedProductId] = useState<number | null>(null);

  // 新建商品表单
  const [sku, setSku] = useState("");
  const [name, setName] = useState("");
  const [category, setCategory] = useState("日用百货");
  const [description, setDescription] = useState("");
  const [brandGuidelines, setBrandGuidelines] = useState("");
  const [images, setImages] = useState<LocalImageItem[]>([]);

  // 图文视频核心配置
  const [platform, setPlatform] = useState<"douyin" | "tiktok">("douyin");
  const [language, setLanguage] = useState("zh-CN");
  const [aspectRatio, setAspectRatio] = useState("9:16");
  const [resolution, setResolution] = useState("720p");
  const [billingTier, setBillingTier] = useState<"batch" | "standard">("batch");
  const [imageProvider, setImageProvider] = useState<
    "auto" | "cliproxy_gemini" | "cliproxy_gpt" | "gemini_nano" | "minimax_h3"
  >("auto");
  const [visualStyle, setVisualStyle] = useState<"cream_minimal" | "studio_luxury" | "warm_home" | "tech_clean">("cream_minimal");
  const [slideCount, setSlideCount] = useState<number>(5);
  const [slideDurationSec, setSlideDurationSec] = useState<number>(3);
  const [transitionStyle, setTransitionStyle] = useState<"fade" | "slideleft" | "dissolve" | "cut">("fade");
  const [composeEngine, setComposeEngine] = useState<"hyperframes" | "ffmpeg">("hyperframes");

  // 卖点脚本模式
  const [inputMode, setInputMode] = useState<"auto_script" | "custom_script">("auto_script");
  const [userScript, setUserScript] = useState("");

  // 背景音乐、音效与字幕（默认指定「轻快种草节拍」，清新自然）
  const [bgmMode, setBgmMode] = useState<"mood_auto" | "specific_track" | "none">("specific_track");
  const [bgmMood, setBgmMood] = useState<"warm_daily" | "romantic_sweet" | "tech_upbeat" | "quirky_twist" | "tense_comedy">("quirky_twist");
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
    api
      .getProviderRouting()
      .then(setProviderInfo)
      .catch(() => { });
    api
      .listProducts()
      .then((list) => {
        setProducts(list);
        const qPid =
          typeof window !== "undefined" ? Number(new URLSearchParams(window.location.search).get("product_id") || 0) : 0;
        const hit = qPid ? list.find((p) => p.id === qPid) : null;
        if (hit) {
          setSelectedProductId(hit.id);
        } else if (list.length > 0) {
          setSelectedProductId(list[0].id);
        }
      })
      .catch(() => { });
    api
      .listTasks()
      .then((all) => {
        setRecentTasks(all.filter((t) => t.render_strategy === "slideshow_only").slice(0, 6));
      })
      .catch(() => { });
    api
      .listVoices()
      .then((vc) => {
        setVoiceCatalog(vc);
        if (vc.minimax_voices.length > 0) {
          setVoiceName(vc.minimax_voices[0].id);
        }
      })
      .catch(() => { });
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
      .catch(() => { });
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
      .catch(() => { });
  }, [resolution, billingTier, slideCount]);

  const selectedProduct = useMemo(
    () => products.find((p) => p.id === selectedProductId) || null,
    [products, selectedProductId]
  );

  const estimatedDurationSec = useMemo(() => {
    const overlap = transitionStyle === "cut" ? 0 : Math.max(0, slideCount - 1) * 0.45;
    return Math.max(4, Math.round(slideCount * slideDurationSec - overlap));
  }, [slideCount, slideDurationSec, transitionStyle]);

  const handlePlatformSwitch = (nextPlatform: "douyin" | "tiktok") => {
    setPlatform(nextPlatform);
    setLanguage(nextPlatform === "douyin" ? "zh-CN" : "en-US");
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
      if (!selectedProduct) {
        setError("请选择一个已有商品，或切换到「上传新商品」");
        return;
      }
      if (!selectedProduct.assets || selectedProduct.assets.length === 0) {
        setError("所选商品暂无参考图，请切换其他商品或上传新商品图");
        return;
      }
      productId = selectedProduct.id;
      taskTitle = `${selectedProduct.name} · ${slideCount}图舒缓图文视频`;
    } else {
      if (!name.trim()) {
        setError("请输入商品名称");
        return;
      }
      if (images.length === 0) {
        setError("请至少上传 1 张产品实拍图（最多支持 14 张图生图锁品）");
        return;
      }
      productId = -1;
      taskTitle = `${name.trim()} · ${slideCount}图舒缓图文视频`;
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
          voice_name: voiceName || (language === "zh-CN" ? "zh-CN-XiaoxiaoNeural" : "en-US-JennyNeural"),
          bgm_mode: bgmMode,
          bgm_mood: bgmMood,
          bgm_track_id: bgmMode === "specific_track" ? bgmTrackId : null,
          enable_sfx: sfxPreset !== "none",
          sfx_preset: sfxPreset,
          image_provider: imageProvider,
          slide_count: slideCount,
          slide_duration_sec: slideDurationSec,
          transition_style: transitionStyle,
          visual_style: visualStyle,
          compose_engine: composeEngine,
        },
      });

      router.push(`/tasks/${task.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交任务失败");
      setSubmitting(false);
    }
  };

  const envImageLabel = providerInfo
    ? providerInfo.prefer_cliproxy_image && providerInfo.cliproxy_configured
      ? `CLIProxy: ${providerInfo.cliproxy_image_model || "gemini-3.1-flash-image"}`
      : providerInfo.priority === "minimax_first" || providerInfo.priority === "minimax_only"
        ? providerInfo.minimax_image_model
        : providerInfo.gemini_image_model
    : "CLIProxy 优先";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-2.5">
            <h1 className="text-2xl font-bold text-slate-900">图文视频工坊</h1>
            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-3 py-1 text-xs font-semibold text-emerald-700">
              <Sparkles className="h-3.5 w-3.5" />
              零视频模型费用 · 优先 CLIProxy 生图
            </span>
          </div>
          <p className="mt-1.5 text-sm text-slate-500">
            优先通过本地 CLIProxy 调用 <code className="rounded bg-slate-100 px-1 py-0.5 text-xs text-slate-700">gemini-3.1-flash-image</code> / <code className="rounded bg-slate-100 px-1 py-0.5 text-xs text-slate-700">gpt-image-2</code> 批量生成多角度卖点介绍图，再由本地 FFmpeg 免费合成柔和运镜转场 + 舒缓背景音乐成片，彻底省去视频模型费用。
          </p>
        </div>
        <Link
          href="/bgm"
          className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 shadow-sm hover:border-indigo-300 hover:text-indigo-700"
        >
          <Music className="h-3.5 w-3.5 text-indigo-600" />
          管理舒缓 BGM / 音效库（{bgmTracks.length} 首 BGM）
        </Link>
      </div>

      <form onSubmit={handleSubmit} className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        {/* 左侧主配置区 */}
        <div className="lg:col-span-2 space-y-6">
          {/* 卡片 1：商品图片与卖点描述 */}
          <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <span className="flex h-6 w-6 items-center justify-center rounded-full bg-indigo-600 text-xs text-white">
                  1
                </span>
                商品原图与产品描述（作为图生图严格锁品基准）
              </div>
              <div className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-0.5 text-xs">
                <button
                  type="button"
                  onClick={() => setProductSource("new")}
                  className={`rounded-md px-3 py-1 font-medium transition ${productSource === "new"
                    ? "bg-white text-indigo-700 shadow-sm"
                    : "text-slate-600 hover:text-slate-900"
                    }`}
                >
                  上传新商品
                </button>
                <button
                  type="button"
                  onClick={() => setProductSource("existing")}
                  className={`rounded-md px-3 py-1 font-medium transition ${productSource === "existing"
                    ? "bg-white text-indigo-700 shadow-sm"
                    : "text-slate-600 hover:text-slate-900"
                    }`}
                >
                  复用已有商品 ({products.length})
                </button>
              </div>
            </div>

            {productSource === "existing" ? (
              <div className="space-y-3">
                {products.length === 0 ? (
                  <div className="rounded-xl border border-dashed border-slate-300 bg-slate-50 p-6 text-center text-xs text-slate-500">
                    暂无历史商品，请切换到「上传新商品」上传产品实拍图。
                  </div>
                ) : (
                  <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 max-h-64 overflow-y-auto pr-1">
                    {products.map((p) => {
                      const active = p.id === selectedProductId;
                      const thumb = p.assets?.[0]?.media_url;
                      return (
                        <button
                          key={p.id}
                          type="button"
                          onClick={() => setSelectedProductId(p.id)}
                          className={`flex items-center gap-3 rounded-xl border p-2.5 text-left transition ${active
                            ? "border-indigo-500 bg-indigo-50/70 ring-1 ring-indigo-500"
                            : "border-slate-200 hover:border-slate-300 bg-white"
                            }`}
                        >
                          <div className="h-14 w-14 shrink-0 overflow-hidden rounded-lg bg-slate-100 border border-slate-200">
                            {thumb ? (
                              <img
                                src={mediaUrl(thumb)}
                                alt={p.name}
                                className="h-full w-full object-cover"
                              />
                            ) : (
                              <div className="flex h-full w-full items-center justify-center text-slate-400">
                                <Package className="h-5 w-5" />
                              </div>
                            )}
                          </div>
                          <div className="min-w-0 flex-1">
                            <div className="truncate text-sm font-semibold text-slate-900">{p.name}</div>
                            <div className="text-[11px] text-slate-500 truncate">
                              {p.sku} · {p.assets?.length || 0} 张实拍参考图
                            </div>
                            <div className="mt-0.5 line-clamp-1 text-[11px] text-slate-400">
                              {p.description || "无补充卖点"}
                            </div>
                          </div>
                          {active && <CheckCircle2 className="h-4 w-4 shrink-0 text-indigo-600" />}
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            ) : (
              <>
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">商品名称 *</label>
                    <input
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                      placeholder="例如：打磨一体电动指甲刀"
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
                    placeholder="例如：修剪打磨二合一、隐藏式安全刀头不伤肉、自带碎屑收纳仓一倒即净、低噪静音、Type-C 充电长续航，适合老人宝宝和日常精致护甲..."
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
                    placeholder="例如：保持机身珍珠白与玫瑰金配色一致、严禁篡改 Logo、背景干净无杂物"
                    className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                  />
                </div>

                {/* 多图上传区域 */}
                <div>
                  <div className="flex items-center justify-between mb-2">
                    <label className="text-xs font-medium text-slate-700">
                      上传产品实拍图（已选 {images.length}/14 张，多角度图可大幅提升图生图外观还原度）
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

          {/* 卡片 2：图生图模型、视觉风格与轮播节奏 */}
          <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm space-y-5">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
              <span className="flex h-6 w-6 items-center justify-center rounded-full bg-indigo-600 text-xs text-white">
                2
              </span>
              图生图模型与画面风格（全程跳过 AI 视频模型）
            </div>

            {/* 图生图模型选择 */}
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-2">选择图生图 / 文生图模型（默认优先 CLIProxy）</label>
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                {[
                  {
                    value: "auto" as const,
                    title: "CLIProxy 智能优先（推荐）",
                    sub: `主：${envImageLabel} · 失败自动切 gpt-image-2`,
                  },
                  {
                    value: "cliproxy_gemini" as const,
                    title: "CLIProxy · gemini-3.1-flash-image",
                    sub: "多图锁品精准 · 自然光商业质感极佳",
                  },
                  {
                    value: "cliproxy_gpt" as const,
                    title: "CLIProxy · gpt-image-2",
                    sub: "OpenAI 原生 edits 图生图 · 画面干净稳定",
                  },
                  {
                    value: "gemini_nano" as const,
                    title: "直连 Nano Banana 2.1",
                    sub: "备用直连通道（走 Google API Key）",
                  },
                  {
                    value: "minimax_h3" as const,
                    title: "直连 MiniMax-H3-Image",
                    sub: "备用直连通道（走 MiniMax API Key）",
                  },
                ].map((opt) => (
                  <button
                    key={opt.value}
                    type="button"
                    onClick={() => setImageProvider(opt.value)}
                    className={`rounded-xl border p-3 text-left transition ${imageProvider === opt.value
                      ? "border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600"
                      : "border-slate-200 hover:border-slate-300"
                      }`}
                  >
                    <div className="text-xs font-semibold text-slate-900">{opt.title}</div>
                    <div className="mt-1 text-[11px] text-slate-500">{opt.sub}</div>
                  </button>
                ))}
              </div>
            </div>

            {/* 视频动效合成引擎（HyperFrames vs FFmpeg） */}
            <div>
              <div className="flex items-center justify-between mb-2">
                <label className="text-xs font-medium text-slate-700">
                  图文视频合成与质检引擎（均为 ¥0 本地渲染，成片后自动执行 FFmpeg 物理质检）
                </label>
                {providerInfo?.hyperframes_available && (
                  <span className="rounded-full bg-emerald-50 border border-emerald-200 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                    HyperFrames 本地 CLI 已就绪
                  </span>
                )}
              </div>
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                <button
                  type="button"
                  onClick={() => setComposeEngine("hyperframes")}
                  className={`rounded-xl border p-3.5 text-left transition ${composeEngine === "hyperframes"
                    ? "border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600"
                    : "border-slate-200 hover:border-slate-300"
                    }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold text-slate-900">HyperFrames 动效引擎（推荐）</span>
                    <span className="rounded bg-indigo-100 px-1.5 py-0.5 text-[10px] font-semibold text-indigo-700">
                      HTML + GSAP
                    </span>
                  </div>
                  <div className="mt-1 text-[11px] leading-snug text-slate-500">
                    电影级毛玻璃卖点卡片、顶部步骤进度条、确定性 GSAP 柔和运镜转场，渲染完毕自动交由 FFmpeg 做黑屏/定格/静音/响度质检与抽帧总览表。
                  </div>
                </button>
                <button
                  type="button"
                  onClick={() => setComposeEngine("ffmpeg")}
                  className={`rounded-xl border p-3.5 text-left transition ${composeEngine === "ffmpeg"
                    ? "border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600"
                    : "border-slate-200 hover:border-slate-300"
                    }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold text-slate-900">FFmpeg 极速直出引擎</span>
                    <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
                      秒级出片
                    </span>
                  </div>
                  <div className="mt-1 text-[11px] leading-snug text-slate-500">
                    经典轻量 Ken Burns 静态运镜 + xfade 转场 + 安全区字幕 + 舒缓 BGM，适合超大批量快速测款，同样附带 FFmpeg 自动质检报告。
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
                    className={`rounded-xl border p-3 text-left transition ${visualStyle === st.value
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
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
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
                  <option value="9:16">9:16 竖屏（抖音/小红书）</option>
                  <option value="16:9">16:9 横屏</option>
                  <option value="1:1">1:1 商品主图方屏</option>
                </select>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">投放渠道与字幕语言</label>
                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() => handlePlatformSwitch("douyin")}
                    className={`rounded-xl border py-2 text-xs font-semibold ${platform === "douyin"
                      ? "border-indigo-600 bg-indigo-50 text-indigo-700"
                      : "border-slate-200 text-slate-600"
                      }`}
                  >
                    抖音 / 小红书（中文）
                  </button>
                  <button
                    type="button"
                    onClick={() => handlePlatformSwitch("tiktok")}
                    className={`rounded-xl border py-2 text-xs font-semibold ${platform === "tiktok"
                      ? "border-indigo-600 bg-indigo-50 text-indigo-700"
                      : "border-slate-200 text-slate-600"
                      }`}
                  >
                    TikTok（English）
                  </button>
                </div>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">输出分辨率</label>
                <select
                  value={resolution}
                  onChange={(e) => setResolution(e.target.value)}
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  <option value="720p">720p（推荐 · 省费清晰）</option>
                  <option value="1080p">1080p（高清细节）</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">计费档位</label>
                <select
                  value={billingTier}
                  onChange={(e) => setBillingTier(e.target.value as "batch" | "standard")}
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                >
                  <option value="batch">Batch 半价省钱通道</option>
                  <option value="standard">Standard 标准通道</option>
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
                    className={`rounded-md px-2.5 py-1 font-medium ${inputMode === "auto_script" ? "bg-indigo-600 text-white" : "text-slate-600"
                      }`}
                  >
                    AI 自动策划 {slideCount} 张图
                  </button>
                  <button
                    type="button"
                    onClick={() => setInputMode("custom_script")}
                    className={`rounded-md px-2.5 py-1 font-medium ${inputMode === "custom_script" ? "bg-indigo-600 text-white" : "text-slate-600"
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
                  placeholder={`示例：\n图1：奶油桌面全景封面，展示整机高级质感，字幕：修剪打磨一步到位\n图2：隐藏刀头特写，字幕：安全不伤肉 老人宝宝放心用\n图3：碎屑收纳仓开启，字幕：碎屑自动收集 不乱飞\n图4：日常居家使用场景，字幕：轻音柔和 居家出差都方便\n图5：精致礼盒定格，字幕：点左下角立享好价`}
                  className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs leading-relaxed focus:border-indigo-500 focus:outline-none"
                />
              ) : (
                <p className="text-xs text-slate-500">
                  AI 将根据上方商品描述自动设计 {slideCount} 张高转化产品介绍图（封面吸睛 → 核心卖点特写 → 材质工艺 → 居家使用场景 → 促单定格），预计总时长约{" "}
                  <strong className="text-slate-800">{estimatedDurationSec} 秒</strong>。
                </p>
              )}
            </div>
          </section>

          {/* 卡片 3：舒缓背景音乐、音效与字幕 */}
          <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm space-y-4">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <span className="flex h-6 w-6 items-center justify-center rounded-full bg-indigo-600 text-xs text-white">
                  3
                </span>
                舒缓背景音乐、音效与字幕（本地 FFmpeg 免费混音）
              </div>
              <span className="text-xs text-emerald-700 font-medium">
                已就绪 {bgmTracks.length} 首 BGM / {sfxCount} 个音效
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
                  <option value="mood_auto">按舒缓氛围自动配乐（推荐）</option>
                  <option value="specific_track">指定曲库单曲</option>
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
                    <option value="warm_daily">温馨日常 · 舒缓治愈（推荐）</option>
                    <option value="romantic_sweet">轻柔钢琴 · 优雅放松</option>
                    <option value="tech_upbeat">轻快清新 · 现代质感</option>
                    <option value="quirky_twist">俏皮轻节奏 · 种草吸睛</option>
                  </select>
                </div>
              )}

              {bgmMode === "specific_track" && (
                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">选择曲库单曲</label>
                  <select
                    value={bgmTrackId ?? ""}
                    onChange={(e) => setBgmTrackId(e.target.value ? Number(e.target.value) : null)}
                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm"
                  >
                    {bgmTracks.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name}（{t.mood_tag}）
                      </option>
                    ))}
                  </select>
                </div>
              )}

              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">转场轻柔音效 (Mixkit/内置)</label>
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
                  <div className="text-slate-500 mt-0.5">安全区展示每张图核心卖点文案</div>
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
                  <div className="text-slate-500 mt-0.5">支持 MiniMax / 谷歌 Gemini / Edge-TTS，自动压低 BGM</div>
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
                  <div className="text-amber-700 mt-0.5">先确认 {slideCount} 张介绍图满意后再 ¥0 拼视频</div>
                </div>
              </label>
            </div>

            {enableTts && (
              <div className="rounded-xl border border-indigo-200 bg-indigo-50/50 p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-xs font-semibold text-indigo-950">
                    AI 语音旁白引擎与音色选择（自动按每句语速延长单卡停留时长，绝不截断）
                  </div>
                  <span className="text-[11px] text-indigo-700">配音期间舒缓 BGM 自动压低 -20 dB</span>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div>
                    <label className="block text-[11px] font-medium text-slate-700 mb-1">配音模型引擎</label>
                    <select
                      value={ttsEngine}
                      onChange={(e) => {
                        const next = e.target.value as "minimax_tts" | "gemini_tts" | "edge_tts";
                        setTtsEngine(next);
                        const list =
                          next === "minimax_tts"
                            ? voiceCatalog.minimax_voices
                            : next === "gemini_tts"
                              ? voiceCatalog.gemini_voices
                              : voiceCatalog.edge_voices;
                        if (list.length > 0) setVoiceName(list[0].id);
                      }}
                      className="w-full rounded-lg border border-indigo-200 bg-white px-3 py-2 text-xs font-medium text-slate-800"
                    >
                      <option value="minimax_tts">MiniMax 海螺 Speech 2.6（中文自然种草推荐）</option>
                      <option value="gemini_tts">Google Gemini 3.8 Flash-Lite TTS（情感细腻声线）</option>
                      <option value="edge_tts">Edge-TTS 免费多音色（¥0 零成本）</option>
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
                <span className="font-semibold text-emerald-700">本地 FFmpeg 免费直出</span>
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
                全程不调用任何视频生成模型 · 支持在任务详情页单张微调重画并重新合成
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
