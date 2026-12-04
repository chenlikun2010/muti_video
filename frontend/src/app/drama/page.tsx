"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Check, ChevronDown, ChevronUp, Clapperboard, Search, Sparkles, Trash2, UploadCloud, Wand2 } from "lucide-react";
import { api, mediaUrl, Product, VideoTask } from "@/lib/api";
import { StatusBadge } from "@/components/StatusBadge";

const SAMPLE_DRAMA_SCRIPT = `《深夜一小时的“煎熬”》——一句话：霸总裁的老婆剪了一小时指甲，最后靠一台电动指甲刀救场。

第一幕：深夜11点半，浪漫变战场——顾总躺在床上伸手，林娜拿传统铁质指甲刀小心翼翼地剪。钟表滴答声越来越急，指甲屑“嗖”地崩到他脸上，尴尬到空气都凝固。
第二幕：一小时魔咒爆发——顾总皱眉缩手：“嘶……痛！你剪到我肉了！” 林娜扔下指甲刀、揉着酸痛的眼睛控诉：“剪了整整一个小时！眼睛都花了，还睡不睡觉了？” 字幕盖章：传统剪指甲——费时、费力、还伤人，浪漫全毁！
第三幕：一周后，同一间卧室——顾总看着又长出来的指甲，条件反射地往后缩：“今晚还要经历那个‘一小时魔咒’吗？” 林娜神秘一笑，拉开抽屉掏出一个白盒子：“时代变了，顾总。”
第四幕：神器登场，卖点狂轰——盒盖打开，玫瑰金+白电动指甲刀躺在绒布上，显示屏亮起。按一下，金属插孔贴上指甲边缘自己走一圈，边缘瞬间圆润光滑；碎屑被机身收进插孔，床单干干净净。核心卖点：一键修剪带打磨 / 安全不伤肉 / 闭眼都能盲剪 / 碎屑自动回收。
第五幕：两分钟收工，甜回现实——顾总翻着修得锃亮的十指：“这才两分钟就剪完了？而且好光滑！” 林娜靠上他肩膀：“省下那一个小时，我们可以早点休息了~” 灯暗，甜蜜相拥。片尾直接促单：懒人修甲神器，点击左下角小黄车。`;

export default function DramaStudioPage() {
  const router = useRouter();
  const [products, setProducts] = useState<Product[]>([]);
  const [dramaTasks, setDramaTasks] = useState<VideoTask[]>([]);

  const [productMode, setProductMode] = useState<"existing" | "new">("existing");
  const [selectedProductId, setSelectedProductId] = useState<number | null>(null);
  const [productSearch, setProductSearch] = useState("");
  const [showProductList, setShowProductList] = useState(true);
  const [newSku, setNewSku] = useState("");
  const [newName, setNewName] = useState("");
  const [newDesc, setNewDesc] = useState("");
  const [newImages, setNewImages] = useState<Array<{ file: File; preview: string }>>([]);

  const [title, setTitle] = useState("");
  const [storyPremise, setStoryPremise] = useState("");
  const [platform, setPlatform] = useState<"douyin" | "tiktok">("douyin");
  const [renderStrategy, setRenderStrategy] = useState<"hybrid" | "all_ai">("all_ai");
  const [videoProvider, setVideoProvider] = useState<
    "gemini_omni" | "minimax_first" | "minimax_only" | "gflow_first" | "gflow_only"
  >("gflow_only");
  const [envDefaultProvider, setEnvDefaultProvider] = useState<string>("gflow_only");
  const [gflowStatus, setGflowStatus] = useState<{ installed: boolean; auth_ok: boolean; message: string }>({
    installed: false,
    auth_ok: false,
    message: "",
  });
  const [ttsEngine, setTtsEngine] = useState<"minimax_tts" | "gemini_tts" | "edge_tts">("edge_tts");
  const [bgmMode, setBgmMode] = useState<"mood_auto" | "single_track" | "none">("none");
  const [sfxPreset, setSfxPreset] = useState<"auto" | "subtle" | "punchy" | "none">("none");
  const [bgmCount, setBgmCount] = useState(0);
  const [sfxCount, setSfxCount] = useState(0);
  const [targetShotCount, setTargetShotCount] = useState(6);
  const [requireCastingReview, setRequireCastingReview] = useState(true);
  const [requireFrameReview, setRequireFrameReview] = useState(true);

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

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
        if (p.default_tts_engine) {
          setTtsEngine(p.default_tts_engine);
        }
      })
      .catch(() => {});
    api
      .listProducts()
      .then((list) => {
        setProducts(list);
        const qPid =
          typeof window !== "undefined" ? Number(new URLSearchParams(window.location.search).get("product_id") || 0) : 0;
        const hit = qPid ? list.find((p) => p.id === qPid) : null;
        if (hit) {
          setSelectedProductId(hit.id);
          setProductMode("existing");
        } else if (list.length > 0) {
          setSelectedProductId(list[0].id);
          setProductMode("existing");
        } else {
          setProductMode("new");
        }
      })
      .catch(() => {});
    api.listDramaTasks().then(setDramaTasks).catch(() => {});
    api
      .listBgmTracks()
      .then((all) => {
        setBgmCount(all.filter((x) => !x.mood_tag.startsWith("sfx_")).length);
        setSfxCount(all.filter((x) => x.mood_tag.startsWith("sfx_")).length);
      })
      .catch(() => {});
  }, []);

  const selectedProduct = useMemo(
    () => products.find((p) => p.id === selectedProductId) || null,
    [products, selectedProductId]
  );

  const filteredProducts = useMemo(() => {
    const q = productSearch.trim().toLowerCase();
    if (!q) return products;
    return products.filter(
      (p) =>
        (p.name || "").toLowerCase().includes(q) ||
        (p.sku || "").toLowerCase().includes(q) ||
        (p.category || "").toLowerCase().includes(q)
    );
  }, [products, productSearch]);

  const fillSampleDrama = () => {
    setTitle("《深夜一小时的“煎熬”》电动指甲刀五幕短剧");
    setStoryPremise(SAMPLE_DRAMA_SCRIPT);
    if (productMode === "new" && !newName) {
      setNewName("打磨一体电动指甲刀");
      setNewDesc("玫瑰金+白机身、一键修剪带打磨、安全不伤肉、闭眼盲剪、碎屑自动回收");
    }
  };

  const handleFiles = (fl: FileList | null) => {
    if (!fl) return;
    const incoming = Array.from(fl)
      .filter((f) => f.type.startsWith("image/"))
      .slice(0, 14 - newImages.length);
    setNewImages((prev) => [
      ...prev,
      ...incoming.map((file) => ({ file, preview: URL.createObjectURL(file) })),
    ]);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    if (!storyPremise.trim()) {
      setError("请输入剧情创意或故事大纲（可点击右上角一键填入五幕示例）");
      return;
    }

    setSubmitting(true);
    try {
      let pid = selectedProductId;
      if (productMode === "new") {
        if (!newName.trim() || newImages.length === 0) {
          throw new Error("请填写新商品名称并至少上传 1 张产品实拍图");
        }
        const prod = await api.createProduct({
          sku: newSku.trim() || `DRAMA-${Date.now().toString().slice(-6)}`,
          name: newName.trim(),
          category: "创意剧情带货",
          description: newDesc.trim(),
        });
        await api.uploadProductAssets(
          prod.id,
          newImages.map((i) => i.file),
          newImages.map((_, idx) => (idx === 0 ? "main" : "detail"))
        );
        pid = prod.id;
      } else if (!pid) {
        throw new Error("请先选择一个已上传的商品，或切换到上传新商品");
      }

      const task = await api.createDramaTask({
        product_id: pid,
        title: title.trim() || "AI 产品剧情短剧",
        story_premise: storyPremise.trim(),
        platform,
        language: platform === "tiktok" ? "en-US" : "zh-CN",
        aspect_ratio: "9:16",
        resolution: "720p",
        billing_tier: "batch",
        render_strategy: renderStrategy,
        video_provider: videoProvider,
        tts_engine: ttsEngine,
        bgm_mode: bgmMode,
        enable_sfx: sfxPreset !== "none",
        sfx_preset: sfxPreset,
        require_casting_review: requireCastingReview,
        require_frame_review: requireFrameReview,
        target_shot_count: targetShotCount,
      });
      router.push(`/drama/${task.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交剧情任务失败");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
            <Clapperboard className="h-6 w-6 text-indigo-600" />
            产品剧情短剧创作台
          </h1>
          <p className="text-sm text-slate-500 mt-1">
            全程 Google Flow omni-1.2-flash 原生视频 + 自带声音（不使用第三方配音、不叠加多余 BGM/音效）× 人物定妆锁脸 × 视觉 DNA 锁品
          </p>
        </div>
        <button
          type="button"
          onClick={fillSampleDrama}
          className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-3.5 py-2 text-xs font-semibold text-indigo-700 hover:bg-indigo-100"
        >
          <Wand2 className="h-4 w-4" />
          一键填入《深夜一小时的“煎熬”》五幕示例
        </button>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {error}
        </div>
      )}

      <form onSubmit={handleSubmit} className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="lg:col-span-2 space-y-5">
          {/* 1. 选择或上传植入产品 */}
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold text-slate-900">1. 选择要植入剧情的商品与产品图</h2>
              <div className="flex gap-1.5">
                <button
                  type="button"
                  onClick={() => setProductMode("existing")}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                    productMode === "existing" ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-600"
                  }`}
                >
                  复用已有商品 ({products.length})
                </button>
                <button
                  type="button"
                  onClick={() => setProductMode("new")}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                    productMode === "new" ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-600"
                  }`}
                >
                  上传新商品
                </button>
              </div>
            </div>

            {productMode === "existing" && products.length > 0 ? (
              <div className="space-y-3">
                {/* 置顶当前已选商品紧凑确认条，避免商品多时找不到当前选中项 */}
                {selectedProduct && (
                  <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-indigo-200 bg-indigo-50/60 px-3.5 py-2.5">
                    <div className="flex items-center gap-3 min-w-0">
                      {selectedProduct.assets[0]?.media_url ? (
                        <img
                          src={mediaUrl(selectedProduct.assets[0].media_url)}
                          alt=""
                          className="h-11 w-11 rounded-lg object-cover border border-indigo-200 shrink-0 bg-white"
                        />
                      ) : (
                        <div className="h-11 w-11 rounded-lg bg-slate-100 shrink-0" />
                      )}
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5">
                          <span className="rounded-full bg-indigo-600 px-2 py-0.5 text-[10px] font-semibold text-white shrink-0">
                            当前已选
                          </span>
                          <span className="text-sm font-semibold text-slate-900 truncate">
                            {selectedProduct.name}
                          </span>
                        </div>
                        <div className="text-xs text-slate-500 mt-0.5 truncate">
                          {selectedProduct.sku} · 已上传 {selectedProduct.assets.length} 张参考图
                        </div>
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => setShowProductList((v) => !v)}
                      className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-white px-2.5 py-1.5 text-xs font-medium text-indigo-700 hover:bg-indigo-50 shrink-0"
                    >
                      {showProductList ? (
                        <>
                          收起列表 <ChevronUp className="h-3.5 w-3.5" />
                        </>
                      ) : (
                        <>
                          切换其他商品 ({products.length}) <ChevronDown className="h-3.5 w-3.5" />
                        </>
                      )}
                    </button>
                  </div>
                )}

                {showProductList && (
                  <div className="space-y-2.5">
                    <div className="flex items-center gap-2">
                      <div className="relative flex-1">
                        <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
                        <input
                          value={productSearch}
                          onChange={(e) => setProductSearch(e.target.value)}
                          placeholder="按商品名称、SKU 或类目快速筛选..."
                          className="w-full rounded-lg border border-slate-200 bg-slate-50/70 pl-8 pr-3 py-1.5 text-xs focus:border-indigo-400 focus:bg-white focus:outline-none"
                        />
                      </div>
                      <span className="text-[11px] text-slate-400 shrink-0">
                        显示 {filteredProducts.length} / 共 {products.length} 件
                      </span>
                    </div>

                    {filteredProducts.length === 0 ? (
                      <div className="rounded-xl border border-dashed border-slate-200 py-6 text-center text-xs text-slate-400">
                        未找到匹配「{productSearch}」的商品，请清空关键词或切换「上传新商品」
                      </div>
                    ) : (
                      <div className="max-h-[240px] overflow-y-auto pr-1 grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-2">
                        {filteredProducts.map((p) => {
                          const isSelected = selectedProductId === p.id;
                          return (
                            <button
                              key={p.id}
                              type="button"
                              onClick={() => {
                                setSelectedProductId(p.id);
                                if (products.length > 6) setShowProductList(false);
                              }}
                              className={`flex items-center gap-2.5 rounded-xl border p-2 text-left transition ${
                                isSelected
                                  ? "border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600"
                                  : "border-slate-200 bg-white hover:bg-slate-50"
                              }`}
                            >
                              {p.assets[0]?.media_url ? (
                                <img
                                  src={mediaUrl(p.assets[0].media_url)}
                                  alt=""
                                  className="h-10 w-10 rounded-lg object-cover border border-slate-200 shrink-0"
                                />
                              ) : (
                                <div className="h-10 w-10 rounded-lg bg-slate-100 shrink-0" />
                              )}
                              <div className="min-w-0 flex-1">
                                <div className="text-xs font-semibold text-slate-900 truncate">{p.name}</div>
                                <div className="text-[11px] text-slate-400 truncate">
                                  {p.sku} · {p.assets.length}图
                                </div>
                              </div>
                              {isSelected && <Check className="h-3.5 w-3.5 text-indigo-600 shrink-0" />}
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}
              </div>
            ) : (
              <div className="space-y-3">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <input
                    value={newName}
                    onChange={(e) => setNewName(e.target.value)}
                    placeholder="商品名称，如：打磨一体电动指甲刀"
                    className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
                  />
                  <input
                    value={newSku}
                    onChange={(e) => setNewSku(e.target.value)}
                    placeholder="SKU 编码（留空自动生成）"
                    className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
                  />
                </div>
                <input
                  value={newDesc}
                  onChange={(e) => setNewDesc(e.target.value)}
                  placeholder="核心卖点补充（如：玫瑰金+白机身、一键修剪带打磨、不伤肉、碎屑自动回收）"
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                />
                <label className="flex flex-col items-center justify-center rounded-xl border-2 border-dashed border-slate-300 bg-slate-50 py-5 cursor-pointer hover:border-indigo-400">
                  <UploadCloud className="h-6 w-6 text-indigo-500" />
                  <span className="mt-1 text-xs font-medium text-slate-700">
                    上传商品多角度图（最多 14 张，用于第 4 幕特写锁品）
                  </span>
                  <input type="file" accept="image/*" multiple className="hidden" onChange={(e) => handleFiles(e.target.files)} />
                </label>
                {newImages.length > 0 && (
                  <div className="flex flex-wrap gap-2">
                    {newImages.map((img, i) => (
                      <div key={i} className="relative h-16 w-16 rounded-lg overflow-hidden border border-slate-200">
                        <img src={img.preview} alt="" className="h-full w-full object-cover" />
                        <button
                          type="button"
                          onClick={() => setNewImages((prev) => prev.filter((_, idx) => idx !== i))}
                          className="absolute top-0.5 right-0.5 rounded-full bg-slate-900/75 p-0.5 text-white"
                        >
                          <Trash2 className="h-3 w-3" />
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* 2. 剧情剧本输入 */}
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-3">
            <h2 className="text-sm font-semibold text-slate-900">2. 输入创意剧情描述（一句话创意或多幕剧本均可）</h2>
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="短剧标题，如：《深夜一小时的“煎熬”》电动指甲刀五幕短剧"
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
            <textarea
              rows={9}
              value={storyPremise}
              onChange={(e) => setStoryPremise(e.target.value)}
              placeholder="输入你的角色、冲突痛点、反转剧情、产品卖点与促单结尾。AI 导演会自动抽取角色表、固定场景、正反打对白分镜与每幕情绪 BGM..."
              className="w-full rounded-lg border border-slate-300 px-3 py-2.5 text-sm leading-relaxed focus:border-indigo-500 focus:outline-none"
            />
          </div>
        </div>

        {/* 右侧：声音、BGM 与两段式省钱防火墙配置 */}
        <div className="space-y-4">
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
            <h2 className="text-sm font-semibold text-slate-900">剧情声画与省钱策略配置</h2>

            <div className="space-y-3 text-sm">
              <div>
                <label className="block text-xs font-semibold text-emerald-800 mb-1">
                  视频生成模型（决定动态画面与原生人声对口型）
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
                      ? "✓ 已检测到 Google Flow 登录会话：短剧全镜默认直连 Flow omni-1.2-flash（原生中文人声 0ms 对口型 + 首尾帧连贯演绎，$0 API 费）"
                      : "⚠ 尚未登录 Google Flow：请在终端先执行一次 backend/.venv/bin/gflow auth login --browser chrome"}
                  </div>
                )}
              </div>

              {videoProvider === "gemini_omni" || videoProvider.startsWith("gflow") ? (
                <div className="rounded-xl border border-emerald-200 bg-emerald-50/50 px-3 py-2.5 text-xs text-emerald-900">
                  <span className="leading-relaxed">
                    🎙️ 已锁定 <b>Google Flow `omni-1.2-flash` 原生视频 + 自带声音</b>：所有出镜对白与旁白均由视频模型直接随画面原生发声（0ms 对口型），<b>完全不调用第三方 TTS 配音，不叠加多余 BGM/音效</b>，彻底杜绝声音与画面错乱。
                  </span>
                </div>
              ) : (
                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">
                    多角色配音引擎（MiniMax 视频为无声画面，需选配音合成对白）
                  </label>
                  <select
                    value={ttsEngine}
                    onChange={(e) => setTtsEngine(e.target.value as "minimax_tts" | "gemini_tts" | "edge_tts")}
                    className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs"
                  >
                    <option value="minimax_tts">MiniMax 海螺 Speech 2.6（推荐·原生音高语速，没额度自动回退 Google）</option>
                    <option value="gemini_tts">Gemini 3.8 Flash-Lite TTS（约 ¥0.01/10秒带情绪演技）</option>
                    <option value="edge_tts">Edge-TTS 免费多音色（¥0 零成本）</option>
                  </select>
                </div>
              )}

              <div className="rounded-xl border border-indigo-200/80 bg-indigo-50/40 p-3 space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-indigo-900">
                    免费背景音（BGM）& Mixkit 商用音效（SFX）
                  </span>
                  <Link href="/bgm" className="text-[11px] text-indigo-700 hover:underline">
                    {bgmCount} 首 BGM / {sfxCount} 个 SFX →
                  </Link>
                </div>
                <div>
                  <label className="block text-[11px] font-medium text-slate-600 mb-1">
                    背景音乐（动态 -24dB 人声闪避，自动优先用 YouTube 免费曲库）
                  </label>
                  <select
                    value={bgmMode}
                    onChange={(e) => setBgmMode(e.target.value as "mood_auto" | "single_track" | "none")}
                    className="w-full rounded-lg border border-indigo-200 bg-white px-2.5 py-1.5 text-xs"
                  >
                    <option value="none">不加额外背景音乐（推荐 · 仅保留 Flow Omni 原声，防串音）</option>
                    <option value="mood_auto">按幕情绪自动切歌 + 人声自动闪避（可选）</option>
                    <option value="single_track">全片单曲循环 + 人声闪避（可选）</option>
                  </select>
                </div>
                <div>
                  <label className="block text-[11px] font-medium text-slate-600 mb-1">
                    额外剪辑音效（默认关闭，仅用 Flow Omni 原生声音）
                  </label>
                  <select
                    value={sfxPreset}
                    onChange={(e) => setSfxPreset(e.target.value as "auto" | "subtle" | "punchy" | "none")}
                    className="w-full rounded-lg border border-indigo-200 bg-white px-2.5 py-1.5 text-xs"
                  >
                    <option value="none">不加额外剪辑音效（推荐 · 仅保留 Flow Omni 原生声音）</option>
                    <option value="auto">智能卡点（转场呼啸 + 卖点叮咚 + 促单气泡）</option>
                    <option value="subtle">轻柔转场（仅镜间轻呼啸 Whoosh）</option>
                    <option value="punchy">高燃强卡点（开场冲击 Hit + 转场 + 卖点叮咚）</option>
                  </select>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="block text-xs font-medium text-slate-600 mb-1">投放平台</label>
                  <select
                    value={platform}
                    onChange={(e) => setPlatform(e.target.value as "douyin" | "tiktok")}
                    className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs"
                  >
                    <option value="douyin">国内抖音 (9:16)</option>
                    <option value="tiktok">海外 TikTok (9:16)</option>
                  </select>
                </div>
                <div>
                  <label className="block text-xs font-medium text-slate-600 mb-1">目标时长与镜数（防剧情跳戏）</label>
                  <select
                    value={targetShotCount}
                    onChange={(e) => setTargetShotCount(Number(e.target.value))}
                    className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs"
                  >
                    <option value={6}>6 镜 · ~24 秒完整因果剧（推荐·不跳戏）</option>
                    <option value={4}>4 镜 · ~16 秒极速微剧</option>
                    <option value={8}>8 镜 · ~35 秒标准剧</option>
                    <option value={10}>10 镜 · ~42 秒完整五幕</option>
                  </select>
                </div>
              </div>

              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">视频渲染档位</label>
                <select
                  value={renderStrategy}
                  onChange={(e) => setRenderStrategy(e.target.value as "hybrid" | "all_ai")}
                  className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs"
                >
                  <option value="all_ai">全镜 AI 动态演绎 · Flow Omni 1.2 Flash（推荐·场景连贯零静镜割裂）</option>
                  <option value="hybrid">混剪降本档（仅纯静物空镜用静态运镜，表演镜仍走 AI 动态）</option>
                </select>
              </div>

              <div className="rounded-xl bg-amber-50 border border-amber-200 p-3 space-y-2 text-xs text-amber-900">
                <div className="font-semibold">两段式省钱审片防火墙</div>
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={requireCastingReview}
                    onChange={(e) => setRequireCastingReview(e.target.checked)}
                  />
                  <span>卡点 A：先审角色定妆照与固定场景（锁脸锁景）</span>
                </label>
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={requireFrameReview}
                    onChange={(e) => setRequireFrameReview(e.target.checked)}
                  />
                  <span>卡点 B：核对 14 图融合分镜首尾帧与对白后再放行生视频</span>
                </label>
              </div>
            </div>

            <button
              type="submit"
              disabled={submitting}
              className="w-full inline-flex items-center justify-center gap-2 rounded-xl bg-indigo-600 px-4 py-3 text-sm font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
            >
              <Sparkles className="h-4 w-4" />
              {submitting ? "正在召唤 AI 导演拆解剧本..." : "启动剧情创作（先拆剧本与定妆）"}
            </button>
          </div>
        </div>
      </form>

      {/* 历史剧情短剧列表 */}
      <div className="rounded-2xl border border-slate-200 bg-white shadow-sm overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-100 font-semibold text-slate-900">我的产品剧情短剧</div>
        {dramaTasks.length === 0 ? (
          <div className="p-10 text-center text-sm text-slate-400">
            还没有剧情短剧任务，点击右上角「一键填入《深夜一小时的“煎熬”》五幕示例」立即开拍第一部！
          </div>
        ) : (
          <div className="divide-y divide-slate-100">
            {dramaTasks.map((t) => (
              <Link
                key={t.id}
                href={`/drama/${t.id}`}
                className="flex flex-wrap items-center justify-between gap-4 px-5 py-4 hover:bg-slate-50 transition"
              >
                <div className="flex items-center gap-3">
                  {t.product_main_image_url && (
                    <img
                      src={mediaUrl(t.product_main_image_url)}
                      alt=""
                      className="h-12 w-12 rounded-lg object-cover border border-slate-200"
                    />
                  )}
                  <div>
                    <div className="font-semibold text-sm text-slate-900">{t.title}</div>
                    <div className="text-xs text-slate-400 mt-0.5">
                      任务 #{t.id} · {t.characters?.length || 0} 位角色 · {t.shots.length} 镜 · {t.progress_message}
                    </div>
                  </div>
                </div>
                <div className="flex items-center gap-3">
                  <StatusBadge status={t.status} />
                  <span className="text-xs font-semibold text-indigo-600">进入导演台 →</span>
                </div>
              </Link>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
