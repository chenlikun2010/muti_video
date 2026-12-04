"use client";

import { Suspense, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "next/navigation";
import {
  ArrowDown,
  ArrowUp,
  CheckCircle2,
  ClipboardCopy,
  Download,
  FileCode2,
  FileText,
  Film,
  Loader2,
  Plus,
  RefreshCw,
  Scissors,
  Send,
  Sparkles,
  Trash2,
  Upload,
  Video,
  Volume2,
  Wand2,
} from "lucide-react";
import {
  api,
  BgmTrack,
  mediaUrl,
  Product,
  SmartEditJob,
  SmartEditSegment,
  SmartEditUploadedMedia,
} from "@/lib/api";

const VISUAL_THEMES = [
  {
    id: "claude_cyber",
    name: "Claude 极客青绿",
    desc: "#07090f 深色底 + #5EEAD4 青绿微光卡片（原版风格）",
    dot: "bg-teal-300",
  },
  {
    id: "douyin_punchy",
    name: "抖音高转化种草",
    desc: "暖暗高级底 + #FFE500 亮黄高对比卖点胶囊",
    dot: "bg-amber-300",
  },
  {
    id: "cream_minimal",
    name: "小红书奶油极简",
    desc: "柔和燕麦米金调，适配居家/个护/美妆好物",
    dot: "bg-orange-200",
  },
  {
    id: "studio_luxury",
    name: "商业黑金旗舰",
    desc: "曜石黑 + 香槟金细描边，适配 3C 数码与礼盒",
    dot: "bg-yellow-200",
  },
] as const;

function SmartEditWorkbenchInner() {
  const searchParams = useSearchParams();
  const queryJobId = Number(searchParams.get("job") || 0);

  const [products, setProducts] = useState<Product[]>([]);
  const [bgmTracks, setBgmTracks] = useState<BgmTrack[]>([]);
  const [jobs, setJobs] = useState<SmartEditJob[]>([]);
  const [activeJob, setActiveJob] = useState<SmartEditJob | null>(null);

  // 新建表单状态
  const [selectedProductId, setSelectedProductId] = useState<number | "">("");
  const [productName, setProductName] = useState("");
  const [brandName, setBrandName] = useState("");
  const [productDesc, setProductDesc] = useState("");
  const [userNotes, setUserNotes] = useState("");
  const [platform, setPlatform] = useState<"douyin" | "tiktok" | "youtube">("douyin");
  const [aspectRatio, setAspectRatio] = useState<"9:16" | "16:9" | "1:1">("9:16");
  const [resolution, setResolution] = useState<"720p" | "1080p">("1080p");
  const [audioMode, setAudioMode] = useState<"auto" | "keep_original" | "ai_voiceover">("auto");
  const [ttsEngine, setTtsEngine] = useState<"auto" | "edge_tts" | "minimax_tts" | "gemini_tts">("auto");
  const [visualTheme, setVisualTheme] = useState<
    "claude_cyber" | "douyin_punchy" | "cream_minimal" | "studio_luxury"
  >("claude_cyber");
  const [bgmMode, setBgmMode] = useState<"mood_auto" | "specific_track" | "none">("mood_auto");
  const [bgmTrackId, setBgmTrackId] = useState<number | "">("");
  const [enableSfx, setEnableSfx] = useState(true);
  const [targetDuration, setTargetDuration] = useState(30);

  const [uploadedVideos, setUploadedVideos] = useState<SmartEditUploadedMedia[]>([]);
  const [uploadedSrt, setUploadedSrt] = useState<SmartEditUploadedMedia | null>(null);
  const [uploadedLogo, setUploadedLogo] = useState<SmartEditUploadedMedia | null>(null);
  const [uploadedProductImages, setUploadedProductImages] = useState<SmartEditUploadedMedia[]>([]);

  const [uploadingKind, setUploadingKind] = useState<string>("");
  const [submitting, setSubmitting] = useState(false);
  const [savingScript, setSavingScript] = useState(false);
  const [rendering, setRendering] = useState(false);
  const [feedbackInput, setFeedbackInput] = useState("");
  const [applyingFeedback, setApplyingFeedback] = useState(false);
  const [previewMode, setPreviewMode] = useState<"final" | "rough">("final");
  const [copiedTip, setCopiedTip] = useState("");
  const [error, setError] = useState("");

  // 当前可编辑脚本状态
  const [editMainTitle, setEditMainTitle] = useState("");
  const [editSummaryCopy, setEditSummaryCopy] = useState("");
  const [editSegments, setEditSegments] = useState<SmartEditSegment[]>([]);

  const syncEditorFromJob = (job: SmartEditJob | null) => {
    if (!job) {
      setEditMainTitle("");
      setEditSummaryCopy("");
      setEditSegments([]);
      return;
    }
    const plan = job.script_plan_json || {};
    setEditMainTitle(String(plan.main_title || job.title || ""));
    setEditSummaryCopy(String(plan.summary_copy || ""));
    setEditSegments(Array.isArray(plan.edl_segments) ? (plan.edl_segments as SmartEditSegment[]) : []);
  };

  const loadJobs = async (preferId?: number) => {
    try {
      const list = await api.listSmartEditJobs();
      setJobs(list);
      const targetId = preferId || activeJob?.id || queryJobId;
      if (targetId) {
        const found = list.find((j) => j.id === targetId);
        if (found) {
          setActiveJob(found);
          if (found.status !== activeJob?.status || !editSegments.length) {
            syncEditorFromJob(found);
          }
          return;
        }
      }
      if (!activeJob && list.length > 0) {
        setActiveJob(list[0]);
        syncEditorFromJob(list[0]);
      }
    } catch {
      // ignore initial polling error
    }
  };

  useEffect(() => {
    api
      .listProducts()
      .then((list) => {
        setProducts(list);
        const qPid =
          typeof window !== "undefined" ? Number(new URLSearchParams(window.location.search).get("product_id") || 0) : 0;
        const hit = qPid ? list.find((p) => p.id === qPid) : null;
        if (hit) {
          setSelectedProductId(hit.id);
          setProductName(hit.name);
          setProductDesc(hit.description || "");
        }
      })
      .catch(() => {});
    api
      .listBgmTracks()
      .then((rows) => setBgmTracks(rows.filter((r) => !r.mood_tag.startsWith("sfx_"))))
      .catch(() => {});
    loadJobs(queryJobId || undefined);
  }, []);

  // 当任务处于 ANALYZING 或 RENDERING 时自动轮询进度
  useEffect(() => {
    if (!activeJob || (activeJob.status !== "ANALYZING" && activeJob.status !== "RENDERING")) {
      return;
    }
    const timer = setInterval(async () => {
      try {
        const fresh = await api.getSmartEditJob(activeJob.id);
        setActiveJob(fresh);
        setJobs((prev) => prev.map((j) => (j.id === fresh.id ? fresh : j)));
        if (fresh.status === "SCRIPT_READY" || fresh.status === "COMPLETED") {
          syncEditorFromJob(fresh);
        }
      } catch {
        // ignore transient error
      }
    }, 2500);
    return () => clearInterval(timer);
  }, [activeJob?.id, activeJob?.status]);

  const handleSelectProduct = (pidStr: string) => {
    if (!pidStr) {
      setSelectedProductId("");
      return;
    }
    const pid = Number(pidStr);
    setSelectedProductId(pid);
    const prod = products.find((p) => p.id === pid);
    if (prod) {
      setProductName(prod.name);
      setProductDesc(prod.description || "");
      if (prod.brand_guidelines && !brandName) {
        setBrandName(prod.brand_guidelines.slice(0, 32));
      }
    }
  };

  const handleUploadFiles = async (
    fileList: FileList | null,
    kind: "video" | "srt" | "logo" | "product_image"
  ) => {
    if (!fileList || fileList.length === 0) return;
    setError("");
    setUploadingKind(kind);
    try {
      const files = Array.from(fileList);
      const uploaded = await api.uploadSmartEditMedia(files, kind);
      if (kind === "video") {
        setUploadedVideos((prev) => [...prev, ...uploaded]);
      } else if (kind === "srt") {
        setUploadedSrt(uploaded[0] || null);
      } else if (kind === "logo") {
        setUploadedLogo(uploaded[0] || null);
      } else {
        setUploadedProductImages((prev) => [...prev, ...uploaded]);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "上传素材失败");
    } finally {
      setUploadingKind("");
    }
  };

  const handleCreateJob = async (autoRender: boolean) => {
    if (uploadedVideos.length === 0) {
      setError("请至少上传 1 段需要剪辑的视频素材（MP4 / MOV / WEBM）");
      return;
    }
    if (!productName.trim() || !productDesc.trim()) {
      setError("请填写产品名称与产品核心描述/卖点，以便 AI 生成精准剪辑脚本");
      return;
    }
    setError("");
    setSubmitting(true);
    try {
      const created = await api.createSmartEditJob({
        product_id: selectedProductId ? Number(selectedProductId) : null,
        product_name: productName.trim(),
        product_description: productDesc.trim(),
        brand_name: brandName.trim(),
        user_notes: userNotes.trim(),
        platform,
        aspect_ratio: aspectRatio,
        resolution,
        audio_mode: audioMode,
        tts_engine: ttsEngine,
        visual_theme: visualTheme,
        bgm_mode: bgmMode,
        bgm_track_id: bgmMode === "specific_track" && bgmTrackId ? Number(bgmTrackId) : null,
        enable_sfx: enableSfx,
        target_duration_sec: targetDuration,
        source_video_rel_paths: uploadedVideos.map((v) => v.rel_path),
        srt_rel_path: uploadedSrt?.rel_path || null,
        logo_rel_path: uploadedLogo?.rel_path || null,
        product_image_rel_paths: uploadedProductImages.map((img) => img.rel_path),
        auto_render: autoRender,
      });
      setActiveJob(created);
      syncEditorFromJob(created);
      setJobs((prev) => [created, ...prev.filter((x) => x.id !== created.id)]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "创建智能剪辑任务失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleSaveScript = async () => {
    if (!activeJob) return;
    setError("");
    setSavingScript(true);
    try {
      const updated = await api.updateSmartEditScript(activeJob.id, {
        main_title: editMainTitle,
        summary_copy: editSummaryCopy,
        edl_segments: editSegments.map((s, idx) => ({
          ...s,
          seg_index: idx + 1,
          source_in_sec: Number(s.source_in_sec),
          source_out_sec: Number(s.source_out_sec),
        })),
      });
      setActiveJob(updated);
      syncEditorFromJob(updated);
      setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)));
    } catch (e) {
      setError(e instanceof Error ? e.message : "保存剪辑脚本失败");
    } finally {
      setSavingScript(false);
    }
  };

  const handleApplyFeedback = async () => {
    if (!activeJob || !feedbackInput.trim()) return;
    setError("");
    setApplyingFeedback(true);
    try {
      const updated = await api.applySmartEditFeedback(activeJob.id, feedbackInput.trim());
      setActiveJob(updated);
      syncEditorFromJob(updated);
      setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)));
      setFeedbackInput("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "AI 修改剪辑脚本失败");
    } finally {
      setApplyingFeedback(false);
    }
  };

  const handleStartRender = async () => {
    if (!activeJob) return;
    setError("");
    setRendering(true);
    try {
      // 渲染前自动同步保存当前编辑器里的片段调整
      if (editSegments.length > 0 && activeJob.status !== "ANALYZING") {
        await api.updateSmartEditScript(activeJob.id, {
          main_title: editMainTitle,
          summary_copy: editSummaryCopy,
          edl_segments: editSegments.map((s, idx) => ({
            ...s,
            seg_index: idx + 1,
            source_in_sec: Number(s.source_in_sec),
            source_out_sec: Number(s.source_out_sec),
          })),
        });
      }
      const started = await api.renderSmartEditJob(activeJob.id);
      setActiveJob(started);
      setPreviewMode("final");
      setJobs((prev) => prev.map((j) => (j.id === started.id ? started : j)));
    } catch (e) {
      setError(e instanceof Error ? e.message : "启动智能剪辑渲染失败");
    } finally {
      setRendering(false);
    }
  };

  const handleDeleteJob = async (jobId: number) => {
    try {
      await api.deleteSmartEditJob(jobId);
      const rest = jobs.filter((j) => j.id !== jobId);
      setJobs(rest);
      if (activeJob?.id === jobId) {
        const next = rest[0] || null;
        setActiveJob(next);
        syncEditorFromJob(next);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "删除任务失败");
    }
  };

  const updateSegmentField = <K extends keyof SmartEditSegment>(
    idx: number,
    key: K,
    value: SmartEditSegment[K]
  ) => {
    setEditSegments((prev) => prev.map((s, i) => (i === idx ? { ...s, [key]: value } : s)));
  };

  const moveSegment = (idx: number, dir: -1 | 1) => {
    const target = idx + dir;
    if (target < 0 || target >= editSegments.length) return;
    const copy = [...editSegments];
    const [item] = copy.splice(idx, 1);
    copy.splice(target, 0, item);
    setEditSegments(copy.map((s, i) => ({ ...s, seg_index: i + 1 })));
  };

  const removeSegment = (idx: number) => {
    if (editSegments.length <= 1) return;
    setEditSegments((prev) => prev.filter((_, i) => i !== idx).map((s, i) => ({ ...s, seg_index: i + 1 })));
  };

  const addSegment = () => {
    const srcDur = Number(activeJob?.source_videos_json?.[0]?.duration_sec || 6);
    setEditSegments((prev) => [
      ...prev,
      {
        seg_index: prev.length + 1,
        source_index: 0,
        source_in_sec: 0,
        source_out_sec: Math.min(4, srcDur),
        section_label: "新增卖点片段",
        spoken_script: `这款 **${activeJob?.product_name || "好物"}** 细节满满，日常使用超顺手！`,
        broll_card_title: "细节实拍展示",
        broll_card_subtitle: activeJob?.product_name || "",
        card_side: prev.length % 2 === 0 ? "R" : "L",
        zoom_mode: prev.length % 2 === 0 ? "normal" : "punch_in",
        sfx_cue: "ping",
        reason: "人工补充镜头",
      },
    ]);
  };

  const estimatedCutDuration = useMemo(() => {
    return editSegments.reduce(
      (acc, s) => acc + Math.max(0.5, Number(s.source_out_sec || 0) - Number(s.source_in_sec || 0)),
      0
    );
  }, [editSegments]);

  const copyPublishText = async () => {
    const txt = String(activeJob?.deliverables_json?.publish_info_text || "");
    if (!txt) return;
    await navigator.clipboard.writeText(txt);
    setCopiedTip("已复制标题与 0:00 章节文案");
    setTimeout(() => setCopiedTip(""), 2200);
  };

  const isBusy = activeJob?.status === "ANALYZING" || activeJob?.status === "RENDERING";

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      {/* 顶部标题栏 */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-2.5">
            <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-cyan-600 text-white shadow-sm">
              <Scissors className="h-5 w-5" />
            </span>
            <div>
              <h1 className="text-2xl font-bold text-slate-900">
                素材智能剪辑工坊
                <span className="ml-2.5 rounded-full bg-cyan-50 border border-cyan-200 px-2.5 py-0.5 text-xs font-semibold text-cyan-800 align-middle">
                  Claude Video Editing 规范
                </span>
              </h1>
              <p className="text-sm text-slate-500 mt-0.5">
                导入实拍/口播视频 + 输入产品卖点 → AI 声画场记与脚本 EDL 生成 → 去气口精剪 + 毛玻璃卖点卡 + FCPXML/Premiere 全套导出
              </p>
            </div>
          </div>
        </div>
        <button
          type="button"
          onClick={() => loadJobs()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className="h-4 w-4" />
          刷新任务
        </button>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
        {/* 左侧：素材导入与产品卖点配置 */}
        <div className="lg:col-span-5 space-y-5">
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-base font-bold text-slate-900 flex items-center gap-2">
                <Video className="h-4 w-4 text-cyan-600" />
                1. 导入原始视频与辅助素材
              </h2>
              <span className="text-xs text-slate-400">支持多段混剪</span>
            </div>

            {/* 视频上传拖拽框 */}
            <label className="flex flex-col items-center justify-center rounded-xl border-2 border-dashed border-cyan-200 bg-cyan-50/40 px-4 py-5 text-center cursor-pointer hover:border-cyan-400 hover:bg-cyan-50/70 transition">
              <Upload className="h-6 w-6 text-cyan-600 mb-1.5" />
              <span className="text-sm font-semibold text-slate-800">
                {uploadingKind === "video" ? "正在上传并探测视频流..." : "点击选择或拖拽导入原片视频（MP4 / MOV / WEBM）"}
              </span>
              <span className="text-xs text-slate-500 mt-0.5">
                支持口播长视频、手机实拍产品开箱、多机位操作素材
              </span>
              <input
                type="file"
                accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm,.m4v,.mkv"
                multiple
                className="hidden"
                onChange={(e) => handleUploadFiles(e.target.files, "video")}
              />
            </label>

            {uploadedVideos.length > 0 && (
              <div className="space-y-2">
                {uploadedVideos.map((v, idx) => (
                  <div
                    key={v.rel_path}
                    className="flex items-center justify-between gap-3 rounded-xl border border-slate-200 bg-slate-50 p-2.5"
                  >
                    <div className="flex items-center gap-2.5 min-w-0">
                      <video
                        src={mediaUrl(v.url)}
                        className="h-12 w-16 rounded-lg bg-black object-cover shrink-0"
                        muted
                      />
                      <div className="min-w-0">
                        <div className="text-xs font-semibold text-slate-800 truncate">
                          素材 #{idx + 1} · {v.filename}
                        </div>
                        <div className="text-[11px] text-slate-500">
                          {v.duration_sec}s · {v.width}×{v.height} · {v.has_audio ? "含原声音轨" : "纯画面"}
                        </div>
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => setUploadedVideos((prev) => prev.filter((_, i) => i !== idx))}
                      className="text-slate-400 hover:text-rose-600 p-1"
                      title="移除视频"
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  </div>
                ))}
              </div>
            )}

            {/* 可选 SRT / Logo / 产品图 */}
            <div className="grid grid-cols-3 gap-2 pt-1">
              <label className="rounded-xl border border-slate-200 bg-slate-50/70 px-2.5 py-2 text-center cursor-pointer hover:bg-slate-100 transition">
                <div className="text-xs font-semibold text-slate-700 truncate">
                  {uploadedSrt ? `✓ ${uploadedSrt.filename}` : "+ 字幕 .SRT"}
                </div>
                <div className="text-[10px] text-slate-400">可选·优先对齐</div>
                <input
                  type="file"
                  accept=".srt,.vtt,.txt"
                  className="hidden"
                  onChange={(e) => handleUploadFiles(e.target.files, "srt")}
                />
              </label>

              <label className="rounded-xl border border-slate-200 bg-slate-50/70 px-2.5 py-2 text-center cursor-pointer hover:bg-slate-100 transition">
                <div className="text-xs font-semibold text-slate-700 truncate">
                  {uploadedLogo ? `✓ ${uploadedLogo.filename}` : "+ 品牌 Logo"}
                </div>
                <div className="text-[10px] text-slate-400">可选·右上角标</div>
                <input
                  type="file"
                  accept="image/png,image/jpeg,image/webp"
                  className="hidden"
                  onChange={(e) => handleUploadFiles(e.target.files, "logo")}
                />
              </label>

              <label className="rounded-xl border border-slate-200 bg-slate-50/70 px-2.5 py-2 text-center cursor-pointer hover:bg-slate-100 transition">
                <div className="text-xs font-semibold text-slate-700 truncate">
                  {uploadedProductImages.length > 0
                    ? `✓ 产品图(${uploadedProductImages.length})`
                    : "+ 产品参考图"}
                </div>
                <div className="text-[10px] text-slate-400">可选·辅助识品</div>
                <input
                  type="file"
                  accept="image/png,image/jpeg,image/webp"
                  multiple
                  className="hidden"
                  onChange={(e) => handleUploadFiles(e.target.files, "product_image")}
                />
              </label>
            </div>

            <hr className="border-slate-100" />

            <h2 className="text-base font-bold text-slate-900 flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-indigo-600" />
              2. 输入产品描述与剪辑偏好
            </h2>

            {products.length > 0 && (
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">
                  从已有商品库一键带入（可选）
                </label>
                <select
                  value={selectedProductId}
                  onChange={(e) => handleSelectProduct(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm bg-white"
                >
                  <option value="">-- 手动填写新产品信息 --</option>
                  {products.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name} ({p.sku})
                    </option>
                  ))}
                </select>
              </div>
            )}

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">产品名称 *</label>
                <input
                  type="text"
                  value={productName}
                  onChange={(e) => setProductName(e.target.value)}
                  placeholder="如：极简磁吸电动指甲刀"
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">品牌 / 公司名（可选）</label>
                <input
                  type="text"
                  value={brandName}
                  onChange={(e) => setBrandName(e.target.value)}
                  placeholder="如：破晓之光"
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
                />
              </div>
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                产品核心描述与卖点 *
              </label>
              <textarea
                rows={3}
                value={productDesc}
                onChange={(e) => setProductDesc(e.target.value)}
                placeholder="输入核心卖点、适用人群或痛点，如：45dB 轻音不吵娃，隐藏式安全刀头盲剪不伤肉，磁吸碎屑仓一倒即净..."
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
              />
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                补充剪辑要求（可选）
              </label>
              <input
                type="text"
                value={userNotes}
                onChange={(e) => setUserNotes(e.target.value)}
                placeholder="如：前3秒直接放修剪特写，节奏明快，结尾引导点小黄车"
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
              />
            </div>

            {/* 音轨模式与画幅 */}
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">人声与配音模式</label>
                <select
                  value={audioMode}
                  onChange={(e) =>
                    setAudioMode(e.target.value as "auto" | "keep_original" | "ai_voiceover")
                  }
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-2 text-xs bg-white"
                >
                  <option value="auto">智能自动判断（有口播留原声 / 纯实拍配AI旁白）</option>
                  <option value="keep_original">保留原片人声（去气口 + 8ms 防爆音精剪）</option>
                  <option value="ai_voiceover">AI 撰写产品脚本并配音对齐（适合无声实拍）</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">画幅与分辨率</label>
                <div className="flex gap-1.5">
                  <select
                    value={aspectRatio}
                    onChange={(e) => setAspectRatio(e.target.value as "9:16" | "16:9" | "1:1")}
                    className="w-1/2 rounded-lg border border-slate-200 px-2 py-2 text-xs bg-white"
                  >
                    <option value="9:16">9:16 竖屏</option>
                    <option value="16:9">16:9 横屏</option>
                    <option value="1:1">1:1 方屏</option>
                  </select>
                  <select
                    value={resolution}
                    onChange={(e) => setResolution(e.target.value as "720p" | "1080p")}
                    className="w-1/2 rounded-lg border border-slate-200 px-2 py-2 text-xs bg-white"
                  >
                    <option value="1080p">1080p 高清</option>
                    <option value="720p">720p 极速</option>
                  </select>
                </div>
              </div>
            </div>

            {/* 视觉包装主题 */}
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1.5">
                HyperFrames 包装主题（毛玻璃卖点卡 + 主色高亮字幕）
              </label>
              <div className="grid grid-cols-2 gap-2">
                {VISUAL_THEMES.map((th) => (
                  <button
                    key={th.id}
                    type="button"
                    onClick={() => setVisualTheme(th.id)}
                    className={`rounded-xl border p-2.5 text-left transition ${
                      visualTheme === th.id
                        ? "border-cyan-600 bg-cyan-50/60 ring-1 ring-cyan-600"
                        : "border-slate-200 hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex items-center gap-1.5 text-xs font-bold text-slate-900">
                      <span className={`h-2.5 w-2.5 rounded-full ${th.dot}`} />
                      {th.name}
                    </div>
                    <div className="text-[10px] text-slate-500 mt-0.5 line-clamp-1">{th.desc}</div>
                  </button>
                ))}
              </div>
            </div>

            {/* 配乐、目标时长与音效 */}
            <div className="grid grid-cols-3 gap-2.5 items-end">
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">目标时长(秒)</label>
                <input
                  type="number"
                  min={8}
                  max={300}
                  value={targetDuration}
                  onChange={(e) => setTargetDuration(Math.max(8, Number(e.target.value || 30)))}
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">
                  背景配乐 (-24dB)
                </label>
                <select
                  value={bgmMode}
                  onChange={(e) =>
                    setBgmMode(e.target.value as "mood_auto" | "specific_track" | "none")
                  }
                  className="w-full rounded-lg border border-slate-200 px-2 py-1.5 text-xs bg-white"
                >
                  <option value="mood_auto">自动匹配免版权曲</option>
                  <option value="specific_track">指定曲库单曲</option>
                  <option value="none">不加配乐</option>
                </select>
              </div>
              <label className="flex items-center gap-1.5 text-xs text-slate-700 pb-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={enableSfx}
                  onChange={(e) => setEnableSfx(e.target.checked)}
                  className="rounded border-slate-300 text-cyan-600"
                />
                卖点弹出音效
              </label>
            </div>

            {bgmMode === "specific_track" && bgmTracks.length > 0 && (
              <select
                value={bgmTrackId}
                onChange={(e) => setBgmTrackId(e.target.value ? Number(e.target.value) : "")}
                className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs bg-white"
              >
                <option value="">-- 选择一首曲库配乐 --</option>
                {bgmTracks.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.name} ({b.mood_tag})
                  </option>
                ))}
              </select>
            )}

            {audioMode !== "keep_original" && (
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">
                  AI 脚本配音引擎（无原声或选 AI 配音时生效）
                </label>
                <select
                  value={ttsEngine}
                  onChange={(e) =>
                    setTtsEngine(e.target.value as "auto" | "edge_tts" | "minimax_tts" | "gemini_tts")
                  }
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs bg-white"
                >
                  <option value="auto">跟随系统默认配音引擎</option>
                  <option value="edge_tts">免费开源 Edge-TTS（晓晓自然女声）</option>
                  <option value="minimax_tts">MiniMax 海螺拟真语音</option>
                  <option value="gemini_tts">Google Gemini 情感语音</option>
                </select>
              </div>
            )}

            {/* 双模式提交按钮 */}
            <div className="space-y-2 pt-2">
              <button
                type="button"
                disabled={submitting}
                onClick={() => handleCreateJob(false)}
                className="w-full inline-flex items-center justify-center gap-2 rounded-xl bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {submitting ? <Loader2 className="h-4 w-4 animate-spin" /> : <Wand2 className="h-4 w-4" />}
                ① AI 解析视频并生成剪辑脚本（推荐先审脚本）
              </button>
              <button
                type="button"
                disabled={submitting}
                onClick={() => handleCreateJob(true)}
                className="w-full inline-flex items-center justify-center gap-2 rounded-xl bg-cyan-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-cyan-700 disabled:opacity-50 shadow-sm"
              >
                {submitting ? <Loader2 className="h-4 w-4 animate-spin" /> : <Scissors className="h-4 w-4" />}
                ⚡ 一键生成脚本并直接智能剪辑出片
              </button>
            </div>
          </div>

          {/* 历史智能剪辑任务列表 */}
          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
            <div className="text-sm font-bold text-slate-900">历史智能剪辑工程 ({jobs.length})</div>
            {jobs.length === 0 ? (
              <div className="text-xs text-slate-400 py-4 text-center">暂无历史记录</div>
            ) : (
              <div className="space-y-2 max-h-72 overflow-y-auto pr-1">
                {jobs.map((j) => (
                  <div
                    key={j.id}
                    onClick={() => {
                      setActiveJob(j);
                      syncEditorFromJob(j);
                    }}
                    className={`flex items-center justify-between gap-2 rounded-xl border p-2.5 cursor-pointer transition ${
                      activeJob?.id === j.id
                        ? "border-cyan-500 bg-cyan-50/50"
                        : "border-slate-100 hover:bg-slate-50"
                    }`}
                  >
                    <div className="min-w-0">
                      <div className="text-xs font-semibold text-slate-900 truncate">
                        #{j.id} · {j.title || j.product_name}
                      </div>
                      <div className="text-[11px] text-slate-500 mt-0.5">
                        状态：{j.status} · {j.aspect_ratio} ·{" "}
                        {j.output_duration_sec ? `成片 ${j.output_duration_sec}s` : j.progress_message.slice(0, 22)}
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        handleDeleteJob(j.id);
                      }}
                      className="text-slate-400 hover:text-rose-600 p-1 shrink-0"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>

        {/* 右侧：声画场记、脚本 EDL 工作台、成片预览与全套交付件 */}
        <div className="lg:col-span-7 space-y-5">
          {!activeJob ? (
            <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-14 text-center space-y-3">
              <Scissors className="h-10 w-10 text-cyan-500 mx-auto" />
              <div className="text-base font-bold text-slate-800">
                导入一段产品实拍或口播视频，开启 Claude 规范智能剪辑
              </div>
              <p className="text-xs text-slate-500 max-w-md mx-auto leading-relaxed">
                系统将自动执行 10ms 声学包络能量谷切点吸附、多模态镜头编目、剔除废片与气口，生成可交互微调的产品带货脚本与 EDL 剪辑单，并一键导出精剪 MP4、粗剪对比片、剪映 FCPXML 与 Premiere XML。
              </p>
            </div>
          ) : (
            <>
              {/* 实时进度与声学诊断卡片 */}
              <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <div className="text-xs text-cyan-700 font-semibold">
                      智能剪辑工程 #{activeJob.id} · 产品：{activeJob.product_name}
                    </div>
                    <h3 className="text-lg font-bold text-slate-900 mt-0.5">{activeJob.title}</h3>
                  </div>
                  <span
                    className={`rounded-full px-3 py-1 text-xs font-bold ${
                      activeJob.status === "COMPLETED"
                        ? "bg-emerald-100 text-emerald-800"
                        : activeJob.status === "FAILED"
                          ? "bg-rose-100 text-rose-800"
                          : activeJob.status === "SCRIPT_READY"
                            ? "bg-amber-100 text-amber-900"
                            : "bg-cyan-100 text-cyan-800"
                    }`}
                  >
                    {activeJob.status === "SCRIPT_READY"
                      ? "脚本就绪 · 待剪辑确认"
                      : activeJob.status === "COMPLETED"
                        ? "精剪已完成"
                        : activeJob.status}
                  </span>
                </div>

                <div className="w-full h-2 rounded-full bg-slate-100 overflow-hidden">
                  <div
                    className="h-full bg-cyan-600 transition-all duration-300"
                    style={{ width: `${activeJob.progress_pct}%` }}
                  />
                </div>
                <div className="flex items-center justify-between text-xs text-slate-500">
                  <span className="flex items-center gap-1.5">
                    {isBusy && <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-600" />}
                    {activeJob.progress_message}
                  </span>
                  <span>{activeJob.progress_pct}%</span>
                </div>

                {activeJob.error_message && (
                  <div className="rounded-lg bg-rose-50 border border-rose-200 px-3 py-2 text-xs text-rose-700">
                    错误详情：{activeJob.error_message}
                  </div>
                )}

                {/* 声画解析指标 */}
                {activeJob.analysis_json && Object.keys(activeJob.analysis_json).length > 0 && (
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 pt-1">
                    <div className="rounded-xl bg-slate-50 p-2.5 border border-slate-100">
                      <div className="text-[11px] text-slate-400">原素材总时长</div>
                      <div className="text-sm font-bold text-slate-900">
                        {String(activeJob.analysis_json.source_total_duration_sec ?? "--")}s
                      </div>
                    </div>
                    <div className="rounded-xl bg-cyan-50/60 p-2.5 border border-cyan-100">
                      <div className="text-[11px] text-cyan-700">预计精剪时长</div>
                      <div className="text-sm font-bold text-cyan-900">
                        {estimatedCutDuration.toFixed(1)}s（{editSegments.length} 刀）
                      </div>
                    </div>
                    <div className="rounded-xl bg-emerald-50/60 p-2.5 border border-emerald-100">
                      <div className="text-[11px] text-emerald-700">检出可省静音/气口</div>
                      <div className="text-sm font-bold text-emerald-900">
                        {String(activeJob.analysis_json.dead_air_saved_sec ?? 0)}s
                      </div>
                    </div>
                    <div className="rounded-xl bg-indigo-50/60 p-2.5 border border-indigo-100">
                      <div className="text-[11px] text-indigo-700">音轨决策</div>
                      <div className="text-xs font-bold text-indigo-900 mt-0.5">
                        {activeJob.script_plan_json?.audio_mode_resolved === "keep_original"
                          ? "保留原声精剪"
                          : "AI 带货配音对齐"}
                      </div>
                    </div>
                  </div>
                )}
              </div>

              {/* 成片与粗剪双轨对比播放器 + 全套工程文件下载 */}
              {activeJob.status === "COMPLETED" && activeJob.output_video_url && (
                <div className="rounded-2xl border border-emerald-200 bg-white p-5 shadow-sm space-y-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <CheckCircle2 className="h-5 w-5 text-emerald-600" />
                      <h3 className="text-base font-bold text-slate-900">
                        智能精剪成片与 Claude 规范交付包
                      </h3>
                    </div>
                    <div className="inline-flex rounded-lg bg-slate-100 p-1 text-xs font-semibold">
                      <button
                        type="button"
                        onClick={() => setPreviewMode("final")}
                        className={`rounded-md px-3 py-1 transition ${
                          previewMode === "final" ? "bg-white text-slate-900 shadow-sm" : "text-slate-600"
                        }`}
                      >
                        ✨ 精剪包装成片
                      </button>
                      {activeJob.rough_cut_url && (
                        <button
                          type="button"
                          onClick={() => setPreviewMode("rough")}
                          className={`rounded-md px-3 py-1 transition ${
                            previewMode === "rough"
                              ? "bg-white text-slate-900 shadow-sm"
                              : "text-slate-600"
                          }`}
                        >
                          ✂️ 纯粗剪去气口版
                        </button>
                      )}
                    </div>
                  </div>

                  <video
                    key={previewMode === "final" ? activeJob.output_video_url : activeJob.rough_cut_url}
                    src={mediaUrl(
                      previewMode === "final" ? activeJob.output_video_url : activeJob.rough_cut_url
                    )}
                    controls
                    className="w-full max-h-[460px] rounded-xl bg-black object-contain"
                  />

                  {/* 一键下载全套工程文件 */}
                  <div className="flex flex-wrap gap-2">
                    <a
                      href={api.getSmartEditDownloadUrl(activeJob.id, "final_mp4")}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-emerald-700"
                    >
                      <Download className="h-3.5 w-3.5" />
                      下载精剪成片 MP4
                    </a>
                    <a
                      href={api.getSmartEditDownloadUrl(activeJob.id, "rough_mp4")}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
                    >
                      <Film className="h-3.5 w-3.5" />
                      粗剪母带 MP4
                    </a>
                    <a
                      href={api.getSmartEditDownloadUrl(activeJob.id, "fcpxml")}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-2 text-xs font-semibold text-indigo-800 hover:bg-indigo-100"
                    >
                      <FileCode2 className="h-3.5 w-3.5" />
                      剪映 / FCPX (.fcpxml)
                    </a>
                    <a
                      href={api.getSmartEditDownloadUrl(activeJob.id, "premiere")}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-purple-200 bg-purple-50 px-3 py-2 text-xs font-semibold text-purple-800 hover:bg-purple-100"
                    >
                      <FileCode2 className="h-3.5 w-3.5" />
                      Premiere (.xml)
                    </a>
                    <a
                      href={api.getSmartEditDownloadUrl(activeJob.id, "cut_sheet")}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
                    >
                      <FileText className="h-3.5 w-3.5" />
                      剪辑单.md
                    </a>
                    <a
                      href={api.getSmartEditDownloadUrl(activeJob.id, "publish_info")}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
                    >
                      <FileText className="h-3.5 w-3.5" />
                      标题与章节.txt
                    </a>
                    <button
                      type="button"
                      onClick={copyPublishText}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-200 bg-cyan-50 px-3 py-2 text-xs font-semibold text-cyan-800 hover:bg-cyan-100"
                    >
                      <ClipboardCopy className="h-3.5 w-3.5" />
                      {copiedTip || "复制 0:00 章节文案"}
                    </button>
                  </div>

                  {/* FFmpeg 自动物理质检摘要 */}
                  {activeJob.qc_report_json && Array.isArray(activeJob.qc_report_json.summary_notes) && (
                    <div className="rounded-xl bg-slate-50 border border-slate-200 p-3.5 space-y-2">
                      <div className="flex items-center justify-between text-xs font-bold text-slate-800">
                        <span className="flex items-center gap-1.5">
                          <Volume2 className="h-4 w-4 text-emerald-600" />
                          FFmpeg 全自动物理质检报告（引擎：{String(activeJob.qc_report_json.compose_engine || "ffmpeg")}）
                        </span>
                        <span className="text-emerald-700">
                          响度：{String(activeJob.qc_report_json.integrated_lufs ?? "--")} LUFS
                        </span>
                      </div>
                      <ul className="text-xs text-slate-600 space-y-1">
                        {(activeJob.qc_report_json.summary_notes as string[]).map((n, idx) => (
                          <li key={idx}>• {n}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}

              {/* 剪辑脚本与 EDL 可视化工作台 */}
              {editSegments.length > 0 && (
                <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <h3 className="text-base font-bold text-slate-900">
                        产品剪辑脚本与 EDL 切点工作台（共 {editSegments.length} 刀）
                      </h3>
                      <p className="text-xs text-slate-500 mt-0.5">
                        支持微调每刀原片切入/切出秒数、口播字幕（用 <code className="bg-slate-100 px-1 rounded">**词**</code> 主色高亮）与左右毛玻璃卖点卡，确认后一键渲染
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={savingScript || isBusy}
                        onClick={handleSaveScript}
                        className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                      >
                        {savingScript ? "保存中..." : "保存修改"}
                      </button>
                      <button
                        type="button"
                        disabled={rendering || isBusy}
                        onClick={handleStartRender}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-600 px-4 py-2 text-xs font-bold text-white hover:bg-cyan-700 disabled:opacity-50 shadow-sm"
                      >
                        {rendering || activeJob.status === "RENDERING" ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Scissors className="h-3.5 w-3.5" />
                        )}
                        {activeJob.status === "COMPLETED" ? "重新精剪合成视频" : "② 按此脚本执行智能剪辑生成视频"}
                      </button>
                    </div>
                  </div>

                  {/* 自然语言带时间码改稿框（复刻 claude-video-editing 交互体验） */}
                  <div className="flex gap-2 rounded-xl bg-cyan-50/50 border border-cyan-200/80 p-2.5">
                    <input
                      type="text"
                      value={feedbackInput}
                      onChange={(e) => setFeedbackInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") handleApplyFeedback();
                      }}
                      placeholder="像对剪辑师说话一样提意见，如：删掉第2段 / 第1段卖点卡改成45dB轻音不扰眠"
                      className="flex-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs"
                    />
                    <button
                      type="button"
                      disabled={applyingFeedback || !feedbackInput.trim() || isBusy}
                      onClick={handleApplyFeedback}
                      className="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
                    >
                      {applyingFeedback ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Send className="h-3.5 w-3.5" />
                      )}
                      AI 改剪辑单
                    </button>
                  </div>

                  {/* 主标题与简介文案 */}
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    <div>
                      <label className="block text-[11px] font-semibold text-slate-600 mb-1">
                        生成视频主标题
                      </label>
                      <input
                        type="text"
                        value={editMainTitle}
                        onChange={(e) => setEditMainTitle(e.target.value)}
                        className="w-full rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium"
                      />
                    </div>
                    <div>
                      <label className="block text-[11px] font-semibold text-slate-600 mb-1">
                        发布简介摘要
                      </label>
                      <input
                        type="text"
                        value={editSummaryCopy}
                        onChange={(e) => setEditSummaryCopy(e.target.value)}
                        className="w-full rounded-lg border border-slate-200 px-3 py-1.5 text-xs"
                      />
                    </div>
                  </div>

                  {/* 逐段 EDL 卡片 */}
                  <div className="space-y-3">
                    {editSegments.map((seg, idx) => (
                      <div
                        key={idx}
                        className="rounded-xl border border-slate-200 bg-slate-50/60 p-3.5 space-y-2.5"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className="rounded-md bg-slate-900 px-2 py-0.5 text-xs font-bold text-white">
                              第 {idx + 1} 刀
                            </span>
                            <input
                              type="text"
                              value={seg.section_label}
                              onChange={(e) => updateSegmentField(idx, "section_label", e.target.value)}
                              className="rounded-md border border-slate-200 bg-white px-2 py-0.5 text-xs font-semibold text-slate-800 w-32"
                            />
                            <span className="text-[11px] text-slate-400">
                              时长{" "}
                              {Math.max(
                                0,
                                Number(seg.source_out_sec) - Number(seg.source_in_sec)
                              ).toFixed(2)}
                              s
                            </span>
                          </div>
                          <div className="flex items-center gap-1">
                            <button
                              type="button"
                              onClick={() => moveSegment(idx, -1)}
                              className="rounded border border-slate-200 bg-white p-1 text-slate-500 hover:bg-slate-100"
                              title="上移"
                            >
                              <ArrowUp className="h-3.5 w-3.5" />
                            </button>
                            <button
                              type="button"
                              onClick={() => moveSegment(idx, 1)}
                              className="rounded border border-slate-200 bg-white p-1 text-slate-500 hover:bg-slate-100"
                              title="下移"
                            >
                              <ArrowDown className="h-3.5 w-3.5" />
                            </button>
                            <button
                              type="button"
                              onClick={() => removeSegment(idx)}
                              className="rounded border border-slate-200 bg-white p-1 text-rose-500 hover:bg-rose-50"
                              title="删除该刀"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          </div>
                        </div>

                        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                          <div>
                            <label className="block text-[10px] text-slate-500">原视频序号</label>
                            <select
                              value={seg.source_index}
                              onChange={(e) =>
                                updateSegmentField(idx, "source_index", Number(e.target.value))
                              }
                              className="w-full rounded border border-slate-200 bg-white px-2 py-1 text-xs"
                            >
                              {(activeJob.source_videos_json || []).map((sv, sIdx) => (
                                <option key={sIdx} value={sIdx}>
                                  素材 #{sIdx + 1} ({sv.duration_sec}s)
                                </option>
                              ))}
                            </select>
                          </div>
                          <div>
                            <label className="block text-[10px] text-slate-500">切入秒数 (In)</label>
                            <input
                              type="number"
                              step="0.1"
                              min={0}
                              value={seg.source_in_sec}
                              onChange={(e) =>
                                updateSegmentField(idx, "source_in_sec", Number(e.target.value))
                              }
                              className="w-full rounded border border-slate-200 bg-white px-2 py-1 text-xs"
                            />
                          </div>
                          <div>
                            <label className="block text-[10px] text-slate-500">切出秒数 (Out)</label>
                            <input
                              type="number"
                              step="0.1"
                              min={0.5}
                              value={seg.source_out_sec}
                              onChange={(e) =>
                                updateSegmentField(idx, "source_out_sec", Number(e.target.value))
                              }
                              className="w-full rounded border border-slate-200 bg-white px-2 py-1 text-xs"
                            />
                          </div>
                          <div>
                            <label className="block text-[10px] text-slate-500">遮跳剪景别</label>
                            <select
                              value={seg.zoom_mode}
                              onChange={(e) =>
                                updateSegmentField(
                                  idx,
                                  "zoom_mode",
                                  e.target.value as "normal" | "punch_in" | "ken_burns"
                                )
                              }
                              className="w-full rounded border border-slate-200 bg-white px-2 py-1 text-xs"
                            >
                              <option value="normal">100% 标准景别</option>
                              <option value="punch_in">114% 推近遮跳剪</option>
                              <option value="ken_burns">108% 缓推运镜</option>
                            </select>
                          </div>
                        </div>

                        <div>
                          <label className="block text-[10px] text-slate-500 mb-0.5">
                            口播台词 / 跟读字幕（支持 **重点词** 主色高亮）
                          </label>
                          <input
                            type="text"
                            value={seg.spoken_script}
                            onChange={(e) =>
                              updateSegmentField(idx, "spoken_script", e.target.value)
                            }
                            className="w-full rounded border border-slate-200 bg-white px-2.5 py-1.5 text-xs"
                          />
                        </div>

                        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                          <div>
                            <label className="block text-[10px] text-slate-500">
                              毛玻璃卖点卡标题（留空不出卡）
                            </label>
                            <input
                              type="text"
                              value={seg.broll_card_title}
                              onChange={(e) =>
                                updateSegmentField(idx, "broll_card_title", e.target.value)
                              }
                              placeholder="如：45dB 轻音不吵娃"
                              className="w-full rounded border border-slate-200 bg-white px-2 py-1 text-xs"
                            />
                          </div>
                          <div>
                            <label className="block text-[10px] text-slate-500">卡片补充副标题</label>
                            <input
                              type="text"
                              value={seg.broll_card_subtitle}
                              onChange={(e) =>
                                updateSegmentField(idx, "broll_card_subtitle", e.target.value)
                              }
                              placeholder="补充参数或背书"
                              className="w-full rounded border border-slate-200 bg-white px-2 py-1 text-xs"
                            />
                          </div>
                          <div>
                            <label className="block text-[10px] text-slate-500">卡片停靠墙面</label>
                            <select
                              value={seg.card_side}
                              onChange={(e) =>
                                updateSegmentField(idx, "card_side", e.target.value as "L" | "R")
                              }
                              className="w-full rounded border border-slate-200 bg-white px-2 py-1 text-xs"
                            >
                              <option value="R">右侧留白 (R)</option>
                              <option value="L">左侧留白 (L)</option>
                            </select>
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>

                  <button
                    type="button"
                    onClick={addSegment}
                    className="w-full inline-flex items-center justify-center gap-1.5 rounded-xl border border-dashed border-slate-300 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-50"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    新增一刀剪辑片段
                  </button>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}

export default function SmartEditPage() {
  return (
    <Suspense fallback={<div className="p-10 text-center text-sm text-slate-400">加载智能视频剪辑工坊...</div>}>
      <SmartEditWorkbenchInner />
    </Suspense>
  );
}
