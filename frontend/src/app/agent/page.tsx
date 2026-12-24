"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  ArrowUp,
  BookOpen,
  Bot,
  Building2,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Cpu,
  Download,
  ExternalLink,
  FileText,
  Film,
  ImagePlus,
  Loader2,
  MessageSquarePlus,
  Package,
  RefreshCw,
  Scissors,
  Sparkles,
  StopCircle,
  Trash2,
  Upload,
  Volume2,
  Wrench,
  X,
} from "lucide-react";
import {
  AgentChatMessage,
  AgentQuestion,
  AgentReferenceImage,
  AgentReferenceVideo,
  AgentRun,
  api,
  mediaUrl,
  Product,
  ProviderRoutingStatus,
  SkillDetail,
  SkillSummary,
} from "@/lib/api";
import { StatusBadge } from "@/components/StatusBadge";

const REF_KIND_LABELS: Record<AgentReferenceImage["kind"], string> = {
  product: "产品图",
  company: "公司/办公",
  logo: "品牌Logo",
  scene: "场景图",
  other: "参考图",
};

const STORY_STARTERS = [
  {
    title: "TK 英文实拍带货 · 自然流量 + 广告版（时长自适应）",
    tag: "tiktok-product-video",
    prompt: "使用 tiktok-product-video，根据商品资料和实拍图制作 TK 英文带货视频。如果我附了使用视频，可选取合适的片段一起剪辑。按商品卖点与内容节奏自适应决定最佳时长（输出自然流量种草版和快节奏广告版），包含自然英文配音、字幕、封面和英文发布文案。只使用原图原片，不写未经确认的价格。",
  },
  {
    title: "动效发布片 · 产品功能与品牌介绍",
    tag: "huashu-motion",
    prompt: "请根据我提供的产品资料和图片，制作一条 30 秒产品动效发布片，突出核心功能，用简洁动画和中文旁白讲清楚产品价值，不编造产品数据。",
  },
  {
    title: "动画讲解 · 把复杂内容讲清楚",
    tag: "huashu-motion",
    prompt: "请把我提供的内容制作成动画讲解视频，通过问题、步骤和结论讲清楚，配中文旁白。",
  },
  {
    title: "产品实拍图 / 公司品牌宣传片 · ≤40秒 真人实拍 TVC 广告",
    tag: "manju-laoli-skill",
    prompt:
      "请结合我上传的产品图片与公司品牌信息，用漫剧老李制作一条 35 秒左右的电影级真人实拍商业宣传广告片：真实人物自然手持并展示产品核心质感，突出公司理念与产品卖点，全程真人实拍拒绝 3D/动漫，采用原生声画同步直出。",
  },
  {
    title: "漫剧老李 ·《破晓之光》≤40秒 真人实拍品牌概念广告片",
    tag: "manju-laoli-skill",
    prompt:
      "帮我用漫剧老李制作一条 35 秒左右的 AI 品牌宣传概念广告片：两位真实演员（28岁女性创意总监沈知夏与36岁男性首席设计师陆景深）在晨光落地窗极简建筑空间里，通过 5 段电影级镜头阐述品牌「以极简科技重塑日常质感」的理念，要求全程真实人物实拍（不要3D/动漫），采用原生声画同步直出。",
  },
  {
    title: "《雨夜捡猫》30秒真人实拍连续剧",
    tag: "short-drama-video",
    prompt:
      "一个下雨的夜，28岁小姐姐苏念捡了只流浪猫回家，65岁婆婆陈秀兰不同意，说不许养猫，苏念说就留它住一宿明天带去单位，婆婆勉强同意，然后抱进了房间。做成 30 秒完整真人实拍连续剧，人物、衣服和客厅保持 100% 一致，使用原生人声对白。",
  },
];

interface BeatSegment {
  index: number;
  beat_label?: string;
  duration_sec?: number;
  target_clip_duration_sec?: number;
  exact_duration_sec?: number;
  lead_pause_sec?: number;
  tail_pause_sec?: number;
  video_trim_start_sec?: number;
  auto_trim_start_sec?: number;
  video_pts_multiplier?: number;
  native_speech_start_sec?: number | null;
  native_speech_end_sec?: number | null;
  used_native_audio?: boolean;
  audio_sync_mode?: string;
  shot_av_drift_sec?: number;
  sync_status?: string;
  scene_summary?: string;
  character_names?: string[];
  location_name?: string;
  speaker?: string;
  line_text?: string;
  audio_url?: string | null;
  audio_duration_sec?: number;
  first_frame_url?: string | null;
  clip_url?: string | null;
  aligned_clip_url?: string | null;
}

interface PlanChar {
  name: string;
  age_range?: string;
  gender?: string;
  voice_id?: string;
  voice_style_prompt?: string;
  portrait_url?: string | null;
}

interface PlanLocation {
  name: string;
  reference_image_url?: string | null;
}

export default function ConversationalSkillAgentPage() {
  const [skills, setSkills] = useState<SkillSummary[]>([]);
  const [selectedSkillDetail, setSelectedSkillDetail] = useState<SkillDetail | null>(null);
  const [providerStatus, setProviderStatus] = useState<ProviderRoutingStatus | null>(null);
  const [products, setProducts] = useState<Product[]>([]);
  const [runs, setRuns] = useState<AgentRun[]>([]);
  const [activeRunId, setActiveRunId] = useState<number | null>(null);

  // Composer 状态（默认走 Google Flow omni-1.2-flash 原生带音频视频，支持直接上传产品图/公司图及填写公司/产品名）
  const [inputText, setInputText] = useState("");
  const [skillName, setSkillName] = useState("auto");
  const [productId, setProductId] = useState<string>("");
  const [companyName, setCompanyName] = useState<string>("");
  const [productName, setProductName] = useState<string>("");
  const [uploadedRefs, setUploadedRefs] = useState<AgentReferenceImage[]>([]);
  const [uploadedVideos, setUploadedVideos] = useState<AgentReferenceVideo[]>([]);
  const videoFileInputRef = useRef<HTMLInputElement | null>(null);
  const [uploadingRefs, setUploadingRefs] = useState<boolean>(false);
  const [ttsEngine, setTtsEngine] = useState<"edge_tts" | "gemini_tts" | "minimax_tts">("edge_tts");
  const refFileInputRef = useRef<HTMLInputElement | null>(null);

  // 交互式确认卡片选中答案（按 question.id 存储）
  const [selectedAnswers, setSelectedAnswers] = useState<Record<string, string>>({});
  // 折叠的执行轨迹 / 偏差报告 / 局部返工微调面板
  const [expandedTraces, setExpandedTraces] = useState<Record<string, boolean>>({});
  const [showReportForMsg, setShowReportForMsg] = useState<Record<string, boolean>>({});
  const [reworkOpenKey, setReworkOpenKey] = useState<string | null>(null);
  const [rwLead, setRwLead] = useState<string>("0.35");
  const [rwTrim, setRwTrim] = useState<string>("0.0");
  const [rwTail, setRwTail] = useState<string>("0.55");
  const [rwInstruction, setRwInstruction] = useState<string>("");
  // 定妆照 / 固定场景 / 每段锁定首帧在线修改状态
  const [assetEditKey, setAssetEditKey] = useState<string | null>(null);
  const [assetEditPrompt, setAssetEditPrompt] = useState<string>("");
  const [assetEditChars, setAssetEditChars] = useState<string[]>([]);
  const [assetAlsoRerender, setAssetAlsoRerender] = useState<boolean>(true);

  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const activeRun = runs.find((r) => r.id === activeRunId) || null;
  const realProductSkill = (activeRun?.selected_skill || skillName) === "tiktok-product-video";

  const refreshRuns = async () => {
    try {
      const list = await api.listAgentRuns();
      setRuns(list);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    api.getProviderRouting().then(setProviderStatus).catch(() => {});
    api.listSkills().then(setSkills).catch(() => {});
    api.listProducts().then(setProducts).catch(() => {});
    refreshRuns();
  }, []);

  // 当有会话处于 RUNNING / RENDERING 时，每 2.5 秒自动轮询更新对话流与成片结果
  useEffect(() => {
    if (!activeRun || !["RUNNING", "RENDERING"].includes(activeRun.status)) return;
    const timer = setInterval(async () => {
      try {
        const latest = await api.getAgentRun(activeRun.id);
        setRuns((prev) => prev.map((r) => (r.id === latest.id ? latest : r)));
      } catch {
        // ignore
      }
    }, 2500);
    return () => clearInterval(timer);
  }, [activeRun?.id, activeRun?.status]);

  // 切换会话或出现新确认问题时，自动预选每个问题的推荐项
  useEffect(() => {
    const qs = activeRun?.pending_questions_json || [];
    if (qs.length > 0) {
      const defaults: Record<string, string> = {};
      qs.forEach((q) => {
        const rec = q.options.find((o) => o.recommended) || q.options[0];
        if (rec) defaults[q.id] = rec.value;
      });
      setSelectedAnswers(defaults);
    }
  }, [activeRun?.id, activeRun?.pending_questions_json?.length, activeRun?.current_stage]);

  // 新消息自动滚动到底部
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [activeRun?.messages_json?.length, activeRun?.status]);

  const handleStartNewChat = () => {
    setActiveRunId(null);
    setInputText("");
    setCompanyName("");
    setProductName("");
    setUploadedRefs([]);
    setUploadedVideos([]);
    setErr("");
  };

  const handleUploadRefFiles = async (
    fileList: FileList | File[] | null,
    kind: AgentReferenceImage["kind"] = "product"
  ) => {
    const files = Array.from(fileList || []).filter((f) => f.type.startsWith("image/") || /\.(png|jpe?g|webp|bmp|gif)$/i.test(f.name));
    if (files.length === 0) return;
    setErr("");
    setUploadingRefs(true);
    try {
      const remaining = Math.max(1, 8 - uploadedRefs.length);
      const res = await api.uploadAgentImages(files.slice(0, remaining), kind);
      setUploadedRefs((prev) => {
        const seen = new Set(prev.map((x) => x.rel_path));
        const merged = [...prev];
        (res.items || []).forEach((it) => {
          if (!seen.has(it.rel_path)) {
            merged.push(it);
            seen.add(it.rel_path);
          }
        });
        return merged.slice(0, 8);
      });
    } catch (e) {
      setErr(e instanceof Error ? e.message : "上传产品/公司图片失败，请重试");
    } finally {
      setUploadingRefs(false);
      if (refFileInputRef.current) {
        refFileInputRef.current.value = "";
      }
    }
  };

  const handleCycleRefKind = (relPath: string) => {
    const order: AgentReferenceImage["kind"][] = ["product", "company", "logo", "scene"];
    setUploadedRefs((prev) =>
      prev.map((item) => {
        if (item.rel_path !== relPath) return item;
        const idx = order.indexOf(item.kind);
        return { ...item, kind: order[(idx + 1) % order.length] };
      })
    );
  };

  const canSubmitComposer =
    !busy &&
    !uploadingRefs &&
    Boolean(
      inputText.trim() ||
        uploadedVideos.length > 0 ||
        uploadedRefs.length > 0 ||
        (!activeRun && (companyName.trim() || productName.trim() || productId))
    );

  const handleSendText = async (overrideText?: string) => {
    const text = (overrideText ?? inputText).trim();
    const hasContextToStart =
      !activeRun &&
      (uploadedRefs.length > 0 || uploadedVideos.length > 0 || Boolean(companyName.trim()) || Boolean(productName.trim()) || Boolean(productId));
    const hasReplyAssets = Boolean(activeRun) && (uploadedRefs.length > 0 || uploadedVideos.length > 0);
    if ((!text && !hasContextToStart && !hasReplyAssets) || busy || uploadingRefs) return;
    setErr("");
    setBusy(true);
    try {
      if (!activeRun) {
        // 开启新对话会话（支持上传产品/公司图与公司/产品名称，Turn 1 零视频费筹备剧本 + 视觉 DNA 锁 + 交互确认卡）
        const created = await api.createAgentSession({
          user_prompt: text,
          skill_name: skillName,
          product_id: productId ? Number(productId) : null,
          company_name: companyName.trim(),
          product_name: productName.trim(),
          reference_images: uploadedRefs,
          reference_videos: uploadedVideos,
          tts_engine: ttsEngine,
        });
        setRuns((prev) => [created, ...prev.filter((r) => r.id !== created.id)]);
        setActiveRunId(created.id);
        setInputText("");
        setUploadedRefs([]);
        setUploadedVideos([]);
        setCompanyName("");
        setProductName("");
      } else {
        // 在当前会话中继续对话（支持局部改台词、追加要求、追加上传产品/公司图等）
        const updated = await api.replyAgentSession(activeRun.id, {
          message: text,
          reference_images: uploadedRefs,
          reference_videos: uploadedVideos,
        });
        setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
        setInputText("");
        setUploadedRefs([]);
        setUploadedVideos([]);
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : "发送失败，请稍后重试");
    } finally {
      setBusy(false);
    }
  };

  const handleSubmitQuestions = async (questions: AgentQuestion[]) => {
    if (!activeRun || busy) return;
    setErr("");
    setBusy(true);
    try {
      const finalAnswers: Record<string, string> = {};
      questions.forEach((q) => {
        finalAnswers[q.id] = selectedAnswers[q.id] || q.options[0]?.value || "";
      });
      const updated = await api.replyAgentSession(activeRun.id, {
        answers: finalAnswers,
        message: inputText.trim(),
        reference_images: uploadedRefs,
        reference_videos: uploadedVideos,
      });
      setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setInputText("");
      setUploadedRefs([]);
      setUploadedVideos([]);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "提交确认失败");
    } finally {
      setBusy(false);
    }
  };

  const handleReworkShot = async (
    segmentIndex: number,
    reworkType: "timing_trim" | "lip_sync" | "regenerate_action",
    opts?: { lead?: number; tail?: number; trim?: number; instruction?: string }
  ) => {
    if (!activeRun || busy) return;
    setErr("");
    setBusy(true);
    try {
      const updated = await api.reworkSessionShot(activeRun.id, {
        segment_index: segmentIndex,
        rework_type: reworkType,
        lead_pause_sec: opts?.lead,
        tail_pause_sec: opts?.tail,
        video_trim_start_sec: opts?.trim,
        instruction: opts?.instruction || "",
      });
      setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setReworkOpenKey(null);
      setRwInstruction("");
    } catch (e) {
      setErr(e instanceof Error ? e.message : "局部返工提交失败");
    } finally {
      setBusy(false);
    }
  };

  const handleEditAsset = async (payload: {
    asset_type: "character" | "location" | "first_frame";
    target_name?: string;
    segment_index?: number;
    character_names?: string[];
    instruction?: string;
    also_rerender_video?: boolean;
  }) => {
    if (!activeRun || busy) return;
    setErr("");
    setBusy(true);
    try {
      const updated = await api.editSessionAsset(activeRun.id, payload);
      setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setAssetEditKey(null);
      setAssetEditPrompt("");
    } catch (e) {
      setErr(e instanceof Error ? e.message : "修改重画失败");
    } finally {
      setBusy(false);
    }
  };

  const handleUploadAsset = async (
    assetType: "character" | "location" | "first_frame",
    file: File,
    opts?: { targetName?: string; segmentIndex?: number }
  ) => {
    if (!activeRun || busy) return;
    setErr("");
    setBusy(true);
    try {
      const updated = await api.uploadSessionAsset(activeRun.id, assetType, file, opts);
      setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
    } catch (e) {
      setErr(e instanceof Error ? e.message : "上传替换图片失败");
    } finally {
      setBusy(false);
    }
  };

  const handleRerenderAll = async () => {
    if (!activeRun || busy) return;
    setErr("");
    setBusy(true);
    try {
      const updated = await api.rerenderAllSessionShots(activeRun.id);
      setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
    } catch (e) {
      setErr(e instanceof Error ? e.message : "重新生成全片失败");
    } finally {
      setBusy(false);
    }
  };

  const handleResumeRun = async (runId: number) => {
    if (busy) return;
    setErr("");
    setBusy(true);
    try {
      const updated = await api.resumeAgentSession(runId);
      setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
    } catch (e) {
      setErr(e instanceof Error ? e.message : "断点续跑失败");
    } finally {
      setBusy(false);
    }
  };

  const handleSwitchAudioSyncMode = async (mode: "auto_lip_align" | "native_audio" | "tts_fixed") => {
    if (!activeRun || busy) return;
    setErr("");
    setBusy(true);
    try {
      const updated = await api.switchSessionAudioSyncMode(activeRun.id, mode);
      setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
    } catch (e) {
      setErr(e instanceof Error ? e.message : "切换口型同步模式失败");
    } finally {
      setBusy(false);
    }
  };

  const handleCancelRun = async (runId: number) => {
    if (busy) return;
    setErr("");
    setBusy(true);
    try {
      const updated = await api.cancelAgentRun(runId);
      setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
    } catch (e) {
      setErr(e instanceof Error ? e.message : "结束任务失败");
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteRun = async (runId: number) => {
    if (busy) return;
    if (typeof window !== "undefined" && !window.confirm(`确定删除对话 #${runId} 吗？（若任务仍在运行会自动结束）`)) {
      return;
    }
    setErr("");
    setBusy(true);
    try {
      await api.deleteAgentRun(runId);
      setRuns((prev) => prev.filter((r) => r.id !== runId));
      if (activeRunId === runId) {
        setActiveRunId(null);
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : "删除对话失败");
    } finally {
      setBusy(false);
    }
  };

  const openSkillDoc = async (name: string) => {
    try {
      const detail = await api.getSkillDetail(name);
      setSelectedSkillDetail(detail);
    } catch {
      // ignore
    }
  };

  const renderArtifact = (msgId: string, art: { type: string; title: string; data: Record<string, unknown> }, idx: number) => {
    if (art.type === "tiktok_product_plan") {
      const cuts = art.data.cuts as Record<string, { duration_sec: number; scenes: Array<{ asset_id: string; headline: string; caption: string; narration: string; rotate180?: boolean }> }>;
      const assets = art.data.assets as Array<{ id: string; url: string; type: string; label: string }>;
      return (
        <div key={idx} className="rounded-2xl border border-indigo-200 bg-white p-4 space-y-4">
          <h3 className="font-semibold text-sm">{art.title} · 英文实拍脚本审核</h3>
          {Object.entries(cuts || {}).map(([kind, cut]) => (
            <div key={kind} className="space-y-2">
              <h4 className="text-xs font-bold text-indigo-700">
                {kind === "ad" ? `快节奏广告版（约 ${Math.round(cut.duration_sec)} 秒）` : `自然流量种草版（约 ${Math.round(cut.duration_sec)} 秒）`}
              </h4>
              {cut.scenes.map((scene, i) => {
                const asset = assets?.find((a) => a.id === scene.asset_id);
                return (
                  <div key={i} className="flex gap-3 rounded-lg bg-slate-50 p-3 text-xs">
                    {asset?.type === "still" ? (
                      <img src={mediaUrl(asset.url)} alt={asset.label} className="w-20 h-24 object-contain bg-white shrink-0" style={{ transform: scene.rotate180 ? "rotate(180deg)" : undefined }} />
                    ) : (
                      asset && <video src={mediaUrl(asset.url)} controls className="w-24 shrink-0" />
                    )}
                    <div className="space-y-1">
                      <b>{i + 1}. {scene.headline}</b>
                      <p>字幕：{scene.caption}</p>
                      <p>旁白：{scene.narration}</p>
                    </div>
                  </div>
                );
              })}
            </div>
          ))}
          <p className="text-xs text-amber-800">请核对规格、原素材对应与图片方向；可在对话中修改脚本，确认后生成。默认不上价格。</p>
        </div>
      );
    }
    if (art.type === "tiktok_product_delivery") {
      const deliveries = art.data.deliverables as Array<{ kind: string; label: string; video_url: string; preview_url: string; cover_url: string; contact_sheet_url: string; duration_sec: number }>;
      return (
        <div key={idx} className="rounded-2xl border border-emerald-200 bg-white p-4 space-y-4">
          <h3 className="font-semibold text-sm">{art.title} · 英文实拍视频交付</h3>
          <div className="grid gap-4 md:grid-cols-2">
            {deliveries?.map((d) => (
              <div key={d.kind} className="space-y-2">
                <p className="text-xs font-semibold">{d.label} · {d.duration_sec}s</p>
                <video controls src={mediaUrl(d.video_url)} poster={mediaUrl(d.cover_url)} className="w-full max-w-xs rounded-xl bg-black" />
                <div className="flex flex-wrap gap-3 text-xs text-indigo-700">
                  {[["1080p MP4", d.video_url], ["720p 预览", d.preview_url], ["封面", d.cover_url], ["逐场景接触表", d.contact_sheet_url]].map(([label, url]) => (
                    <a key={label} href={mediaUrl(url)} download>{label}</a>
                  ))}
                </div>
              </div>
            ))}
          </div>
          <a className="text-xs text-indigo-700 underline" href={mediaUrl(String(art.data.posting_pack_url || ""))} download>
            下载英文发布文案、标签与旁白脚本
          </a>
          <p className="text-xs text-amber-800">音视频文件与时长已检查。发布前请检查接触表、Logo 方向和品牌读音，并核对商品链接与实时价格。</p>
        </div>
      );
    }
    if (art.type === "beat_sheet") {
      const chars = (art.data.characters as PlanChar[]) || [];
      const segs = (art.data.segments as BeatSegment[]) || [];
      const brandCtx = (art.data.brand_context || activeRun?.plan_json?.brand_context) as
        | {
            company_name?: string;
            product_name?: string;
            reference_images?: AgentReferenceImage[];
          }
        | undefined;
      const f0 = art.data.f0_report as
        | { speaker_medians?: Record<string, number>; min_speaker_delta_hz?: number; distinct_ok?: boolean }
        | undefined;
      return (
        <div key={idx} className="rounded-2xl border border-slate-200 bg-white p-4 space-y-3 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-bold text-slate-900 flex items-center gap-1.5">
              <FileText className="h-3.5 w-3.5 text-indigo-600" />
              {art.title}
            </div>
            {f0?.min_speaker_delta_hz != null && (
              <span
                className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                  f0.distinct_ok ? "bg-emerald-100 text-emerald-800" : "bg-amber-100 text-amber-800"
                }`}
              >
                声学基频 ΔF0 = {f0.min_speaker_delta_hz} Hz {f0.distinct_ok ? "· 区分清晰" : "· 偏近"}
              </span>
            )}
          </div>

          {/* 已锁定的公司/品牌/产品实拍参考素材 */}
          {brandCtx &&
            (brandCtx.company_name || brandCtx.product_name || (brandCtx.reference_images?.length || 0) > 0) && (
              <div className="rounded-xl border border-indigo-100 bg-indigo-50/50 p-2.5 space-y-2">
                <div className="flex flex-wrap items-center gap-2 text-[11px] text-indigo-900 font-semibold">
                  <span>已锁定品牌 / 产品实拍参考（视觉 DNA 防跑品）：</span>
                  {brandCtx.company_name && (
                    <span className="inline-flex items-center gap-1 rounded-full bg-white border border-indigo-200 px-2 py-0.5 text-[10px]">
                      <Building2 className="h-3 w-3 text-indigo-600" />
                      {brandCtx.company_name}
                    </span>
                  )}
                  {brandCtx.product_name && (
                    <span className="inline-flex items-center gap-1 rounded-full bg-white border border-indigo-200 px-2 py-0.5 text-[10px]">
                      <Package className="h-3 w-3 text-indigo-600" />
                      {brandCtx.product_name}
                    </span>
                  )}
                </div>
                {brandCtx.reference_images && brandCtx.reference_images.length > 0 && (
                  <div className="flex flex-wrap gap-2">
                    {brandCtx.reference_images.map((ref) => (
                      <div
                        key={ref.rel_path}
                        className="relative w-16 h-16 rounded-lg overflow-hidden border border-indigo-200 bg-white shrink-0"
                        title={ref.label}
                      >
                        <img src={mediaUrl(ref.url)} alt={ref.label} className="w-full h-full object-cover" />
                        <span className="absolute bottom-0 inset-x-0 bg-slate-900/75 text-white text-[9px] text-center py-0.5 truncate px-0.5">
                          {REF_KIND_LABELS[ref.kind] || "参考图"}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

          {/* 角色与声线芯片 */}
          <div className="flex flex-wrap gap-2">
            {chars.map((c) => (
              <div key={c.name} className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-[11px]">
                <span className="font-bold text-slate-800">{c.name}</span>
                {c.age_range && <span className="text-slate-500 ml-1">({c.age_range})</span>}
                {c.voice_id && <span className="text-indigo-600 font-mono ml-1.5">{c.voice_id}</span>}
                {f0?.speaker_medians?.[c.name] != null && (
                  <span className="text-emerald-700 font-mono ml-1.5">{f0.speaker_medians[c.name]}Hz</span>
                )}
              </div>
            ))}
          </div>

          {/* 分段台词 + 试听条 */}
          <div className="divide-y divide-slate-100 rounded-xl border border-slate-100 overflow-hidden">
            {segs.map((s) => (
              <div key={s.index} className="p-2.5 bg-white flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
                <div className="space-y-0.5 min-w-0">
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <span className="rounded bg-slate-900 text-white px-1.5 py-0.5 text-[10px] font-bold">
                      段 {s.index}
                    </span>
                    <span className="font-semibold text-slate-800">{s.beat_label || s.scene_summary}</span>
                    {s.location_name && (
                      <span className="text-[11px] text-slate-400">@{s.location_name}</span>
                    )}
                    {s.audio_duration_sec ? (
                      <span className="rounded bg-indigo-50 px-1.5 py-0.5 text-[10px] font-mono text-indigo-700">
                        停顿 {s.lead_pause_sec ?? 0.35}s + 语音 {s.audio_duration_sec}s + 留白 {s.tail_pause_sec ?? 0.55}s = 锁镜{" "}
                        {s.target_clip_duration_sec ?? s.duration_sec}s
                      </span>
                    ) : null}
                  </div>
                  {s.line_text && (
                    <div className="text-slate-700">
                      <span className="font-semibold text-indigo-700">{s.speaker}：</span>
                      「{s.line_text}」
                    </div>
                  )}
                </div>
                {s.audio_url && (
                  <audio
                    controls
                    preload="none"
                    src={mediaUrl(s.audio_url)}
                    className="h-7 w-48 shrink-0"
                  />
                )}
              </div>
            ))}
          </div>
        </div>
      );
    }

    if (art.type === "casting_gallery") {
      // 优先读取 activeRun.plan_json 的最新状态，确保修改定妆/首帧后画廊实时更新且随时可改！
      const liveChars = ((activeRun?.plan_json?.characters as PlanChar[]) || (art.data.characters as PlanChar[]) || []);
      const liveLocs = ((activeRun?.plan_json?.locations as PlanLocation[]) || (art.data.locations as PlanLocation[]) || []);
      const liveSegs = ((activeRun?.plan_json?.segments as BeatSegment[]) || (art.data.segments as BeatSegment[]) || []);
      const isAlreadyCompleted = activeRun?.status === "COMPLETED";
      return (
        <div key={idx} className="rounded-2xl border border-slate-200 bg-white p-4 space-y-4 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-bold text-slate-900 flex items-center gap-1.5">
              <Sparkles className="h-3.5 w-3.5 text-indigo-600" />
              {art.title}
            </div>
            <span className="text-[11px] text-slate-400">
              点击任意卡片下方「重画 / 换图」即可随时修改（首帧已强制优先锁定说话人）
            </span>
          </div>

          {/* 角色定妆照 & 空场景图（均支持重画 + 上传替换） */}
          <div>
            <div className="text-[11px] font-semibold text-slate-500 mb-2">角色定妆照 & 固定空场景锚点</div>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
              {liveChars
                .filter((c) => c.portrait_url)
                .map((c) => {
                  const ek = `${msgId}_char_${c.name}`;
                  return (
                    <div key={c.name} className="rounded-xl border border-slate-200 overflow-hidden bg-slate-50 flex flex-col">
                      <img src={mediaUrl(c.portrait_url)} alt={c.name} className="w-full h-36 object-cover" />
                      <div className="p-2 space-y-1.5 text-[11px]">
                        <div className="font-semibold text-slate-800 truncate">
                          角色 · {c.name} {c.age_range ? `(${c.age_range})` : ""}
                        </div>
                        <div className="flex gap-1">
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => {
                              setAssetEditPrompt("");
                              setAssetEditKey(assetEditKey === ek ? null : ek);
                            }}
                            className="flex-1 inline-flex items-center justify-center gap-1 rounded-md border border-indigo-200 bg-white py-1 text-[10px] font-semibold text-indigo-700 hover:bg-indigo-50"
                          >
                            <RefreshCw className="h-2.5 w-2.5" />
                            重画
                          </button>
                          <label className="flex-1 inline-flex items-center justify-center gap-1 rounded-md border border-slate-200 bg-white py-1 text-[10px] font-semibold text-slate-700 hover:bg-slate-100 cursor-pointer">
                            <Upload className="h-2.5 w-2.5" />
                            换图
                            <input
                              type="file"
                              accept="image/*"
                              className="hidden"
                              onChange={(e) => {
                                const f = e.target.files?.[0];
                                if (f) handleUploadAsset("character", f, { targetName: c.name });
                              }}
                            />
                          </label>
                        </div>
                        {assetEditKey === ek && (
                          <div className="space-y-1 pt-1 border-t border-slate-200">
                            <input
                              type="text"
                              value={assetEditPrompt}
                              onChange={(e) => setAssetEditPrompt(e.target.value)}
                              placeholder="修改意见（如：穿深蓝保安制服、白发慈祥）"
                              className="w-full rounded border border-slate-300 bg-white px-1.5 py-1 text-[10px]"
                            />
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() =>
                                handleEditAsset({
                                  asset_type: "character",
                                  target_name: c.name,
                                  instruction: assetEditPrompt,
                                })
                              }
                              className="w-full rounded bg-indigo-600 py-1 text-[10px] font-semibold text-white hover:bg-indigo-700"
                            >
                              确认重画定妆照
                            </button>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
              {liveLocs
                .filter((l) => l.reference_image_url)
                .map((l) => {
                  const ek = `${msgId}_loc_${l.name}`;
                  return (
                    <div key={l.name} className="rounded-xl border border-slate-200 overflow-hidden bg-slate-50 flex flex-col">
                      <img src={mediaUrl(l.reference_image_url)} alt={l.name} className="w-full h-36 object-cover" />
                      <div className="p-2 space-y-1.5 text-[11px]">
                        <div className="font-semibold text-slate-700 truncate">空景 · {l.name}</div>
                        <div className="flex gap-1">
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => {
                              setAssetEditPrompt("");
                              setAssetEditKey(assetEditKey === ek ? null : ek);
                            }}
                            className="flex-1 inline-flex items-center justify-center gap-1 rounded-md border border-indigo-200 bg-white py-1 text-[10px] font-semibold text-indigo-700 hover:bg-indigo-50"
                          >
                            <RefreshCw className="h-2.5 w-2.5" />
                            重画
                          </button>
                          <label className="flex-1 inline-flex items-center justify-center gap-1 rounded-md border border-slate-200 bg-white py-1 text-[10px] font-semibold text-slate-700 hover:bg-slate-100 cursor-pointer">
                            <Upload className="h-2.5 w-2.5" />
                            换图
                            <input
                              type="file"
                              accept="image/*"
                              className="hidden"
                              onChange={(e) => {
                                const f = e.target.files?.[0];
                                if (f) handleUploadAsset("location", f, { targetName: l.name });
                              }}
                            />
                          </label>
                        </div>
                        {assetEditKey === ek && (
                          <div className="space-y-1 pt-1 border-t border-slate-200">
                            <input
                              type="text"
                              value={assetEditPrompt}
                              onChange={(e) => setAssetEditPrompt(e.target.value)}
                              placeholder="场景修改意见（如：压暗深夜雨景）"
                              className="w-full rounded border border-slate-300 bg-white px-1.5 py-1 text-[10px]"
                            />
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() =>
                                handleEditAsset({
                                  asset_type: "location",
                                  target_name: l.name,
                                  instruction: assetEditPrompt,
                                })
                              }
                              className="w-full rounded bg-indigo-600 py-1 text-[10px] font-semibold text-white hover:bg-indigo-700"
                            >
                              确认重画空场景
                            </button>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
            </div>
          </div>

          {/* 每段锁定首帧（支持修改出镜人物、重画首帧、换图、以及成片后一键顺带重出该镜视频！） */}
          <div>
            <div className="text-[11px] font-semibold text-slate-500 mb-2">
              每段锁定首帧（主参考强制锁死说话人 · 可随时修正人物并重画）
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-3 lg:grid-cols-5 gap-2.5">
              {liveSegs.map((s) => {
                const ek = `${msgId}_ff_${s.index}`;
                return (
                  <div key={s.index} className="rounded-xl border border-slate-200 overflow-hidden bg-slate-50 flex flex-col">
                    {s.first_frame_url && (
                      <img src={mediaUrl(s.first_frame_url)} alt={`段${s.index}`} className="w-full h-36 object-cover" />
                    )}
                    <div className="p-2 text-[11px] space-y-1.5 flex-1 flex flex-col justify-between">
                      <div className="space-y-0.5">
                        <div className="font-bold text-slate-800">段 {s.index} · 说话：{s.speaker || "无"}</div>
                        <div className="text-[10px] text-indigo-700 truncate">
                          出镜：{(s.character_names || []).join("、") || "自动"}
                        </div>
                        <div className="text-slate-500 line-clamp-2">{s.line_text}</div>
                      </div>
                      <div className="space-y-1">
                        <div className="flex gap-1">
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => {
                              if (assetEditKey === ek) {
                                setAssetEditKey(null);
                              } else {
                                setAssetEditPrompt("");
                                setAssetEditChars(s.speaker ? [s.speaker] : s.character_names || []);
                                setAssetAlsoRerender(isAlreadyCompleted);
                                setAssetEditKey(ek);
                              }
                            }}
                            className="flex-1 inline-flex items-center justify-center gap-1 rounded-md border border-indigo-200 bg-white py-1 text-[10px] font-semibold text-indigo-700 hover:bg-indigo-50"
                          >
                            <RefreshCw className="h-2.5 w-2.5" />
                            修改首帧
                          </button>
                          <label className="flex-1 inline-flex items-center justify-center gap-1 rounded-md border border-slate-200 bg-white py-1 text-[10px] font-semibold text-slate-700 hover:bg-slate-100 cursor-pointer">
                            <Upload className="h-2.5 w-2.5" />
                            换图
                            <input
                              type="file"
                              accept="image/*"
                              className="hidden"
                              onChange={(e) => {
                                const f = e.target.files?.[0];
                                if (f) handleUploadAsset("first_frame", f, { segmentIndex: s.index });
                              }}
                            />
                          </label>
                        </div>

                        {assetEditKey === ek && (
                          <div className="space-y-1.5 pt-1.5 border-t border-slate-200 bg-white rounded-lg p-1.5">
                            <div className="text-[10px] font-semibold text-slate-600">勾选本镜出镜人物（防串人）：</div>
                            <div className="flex flex-wrap gap-1">
                              {liveChars.map((ch) => {
                                const on = assetEditChars.includes(ch.name);
                                return (
                                  <button
                                    key={ch.name}
                                    type="button"
                                    onClick={() =>
                                      setAssetEditChars((prev) =>
                                        on ? prev.filter((x) => x !== ch.name) : [...prev, ch.name]
                                      )
                                    }
                                    className={`rounded px-1.5 py-0.5 text-[10px] border ${
                                      on
                                        ? "bg-indigo-600 text-white border-indigo-600"
                                        : "bg-slate-50 text-slate-600 border-slate-200"
                                    }`}
                                  >
                                    {ch.name}
                                  </button>
                                );
                              })}
                            </div>
                            <input
                              type="text"
                              value={assetEditPrompt}
                              onChange={(e) => setAssetEditPrompt(e.target.value)}
                              placeholder={`修改画面（如：特写${s.speaker || "主角"}正面微笑说话）`}
                              className="w-full rounded border border-slate-300 bg-white px-1.5 py-1 text-[10px]"
                            />
                            {isAlreadyCompleted && (
                              <label className="flex items-center gap-1 text-[10px] text-slate-700 cursor-pointer">
                                <input
                                  type="checkbox"
                                  checked={assetAlsoRerender}
                                  onChange={(e) => setAssetAlsoRerender(e.target.checked)}
                                />
                                重画后自动重出该镜视频并重拼全片
                              </label>
                            )}
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() =>
                                handleEditAsset({
                                  asset_type: "first_frame",
                                  segment_index: s.index,
                                  character_names: assetEditChars.length > 0 ? assetEditChars : undefined,
                                  instruction: assetEditPrompt,
                                  also_rerender_video: isAlreadyCompleted && assetAlsoRerender,
                                })
                              }
                              className="w-full rounded bg-indigo-600 py-1 text-[10px] font-semibold text-white hover:bg-indigo-700"
                            >
                              {isAlreadyCompleted && assetAlsoRerender ? "重画首帧 + 重出该镜视频" : "确认重画首帧"}
                            </button>
                          </div>
                        )}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      );
    }

    if (art.type === "laoli_feed") {
      const md = (art.data.markdown as string) || "";
      const stylePhrase = (art.data.style_aesthetic_phrase as string) || "";
      const feedOpen = !!showReportForMsg[`${msgId}_laoli`];
      return (
        <div key={idx} className="rounded-2xl border border-violet-200 bg-violet-50/40 p-4 space-y-2.5 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-bold text-violet-900 flex items-center gap-1.5">
              <FileText className="h-3.5 w-3.5 text-violet-600" />
              {art.title}
            </div>
            <button
              type="button"
              onClick={() =>
                setShowReportForMsg((prev) => ({ ...prev, [`${msgId}_laoli`]: !prev[`${msgId}_laoli`] }))
              }
              className="rounded-lg border border-violet-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-violet-800 hover:bg-violet-50"
            >
              {feedOpen ? "收起七段式投喂稿" : "展开查看七段式投喂稿"}
            </button>
          </div>
          {stylePhrase && (
            <div className="text-[11px] text-violet-800">
              <span className="font-semibold">已冻结画风美学（零导演人名转译）：</span>
              {stylePhrase}
            </div>
          )}
          {feedOpen && (
            <pre className="whitespace-pre-wrap rounded-xl bg-white p-3.5 text-xs text-slate-700 border border-violet-100 max-h-96 overflow-y-auto leading-relaxed">
              {md}
            </pre>
          )}
        </div>
      );
    }

    if (art.type === "probe_preview") {
      const seg = art.data.segment as BeatSegment | undefined;
      const previewUrl = seg?.aligned_clip_url || seg?.clip_url;
      if (!previewUrl) return null;
      return (
        <div key={idx} className="rounded-2xl border border-indigo-200 bg-white p-4 space-y-2.5 shadow-xs">
          <div className="text-xs font-bold text-indigo-900 flex items-center gap-1.5">
            <Film className="h-3.5 w-3.5" />
            {art.title}
          </div>
          <video
            controls
            src={mediaUrl(previewUrl)}
            className="w-full max-w-xs rounded-xl border border-slate-200 bg-black"
          />
        </div>
      );
    }

    if (art.type === "motion_delivery") {
      const videoUrl = art.data.video_url as string;
      const report = art.data.qa_report as { duration_sec: number; width: number; height: number; target_duration_sec: number };
      return (
        <div key={idx} className="rounded-2xl border border-emerald-200 bg-emerald-50 p-4 space-y-3">
          <div className="font-semibold text-emerald-900">{art.title}</div>
          <video controls preload="metadata" src={mediaUrl(videoUrl)} className="w-full max-w-xl rounded-xl bg-black" />
          <p className="text-xs text-slate-600">{report.width} × {report.height} · {report.duration_sec.toFixed(1)} 秒 · 画幅与时长检查通过{report.duration_sec > report.target_duration_sec + 1 ? "（为完整保留旁白已延长时长）" : ""}</p>
          <a href={mediaUrl(videoUrl)} download className="inline-flex rounded-lg bg-emerald-600 px-3 py-2 text-sm text-white">下载 MP4</a>
          <p className="text-xs text-slate-500">发送修改意见可生成新版脚本，确认后重新渲染。</p>
        </div>
      );
    }
    if (art.type === "video_delivery") {
      const videoUrl = art.data.video_url as string | undefined;
      const qa = (art.data.qa_report as AgentRun["qa_report_json"]) || {};
      const segs = ((activeRun?.plan_json?.segments as BeatSegment[]) || (art.data.segments as BeatSegment[]) || []);
      const liveChars = (activeRun?.plan_json?.characters as PlanChar[]) || [];
      const reportOpen = !!showReportForMsg[msgId];
      return (
        <div key={idx} className="rounded-2xl border border-emerald-200 bg-emerald-50/40 p-4 space-y-4 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-bold text-emerald-900 flex items-center gap-1.5">
              <Film className="h-4 w-4 text-emerald-600" />
              {art.title}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {videoUrl && (
                <a
                  href={mediaUrl(videoUrl)}
                  download
                  className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-emerald-700"
                >
                  <Download className="h-3 w-3" />
                  下载 MP4
                </a>
              )}
              {activeRun && activeRun.skill_mode !== "motion_graphics" && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={handleRerenderAll}
                  className="inline-flex items-center gap-1 rounded-lg border border-indigo-300 bg-indigo-50 px-2.5 py-1 text-[11px] font-semibold text-indigo-800 hover:bg-indigo-100 disabled:opacity-50"
                >
                  <RefreshCw className="h-3 w-3" />
                  按最新素材重新生成全片
                </button>
              )}
              {activeRun && (
                <>
                  <a
                    href={api.getAgentTimelineExportUrl(activeRun.id, "fcpxml")}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-slate-700 hover:bg-slate-50"
                    title="导出 FCPXML 1.10 工程，可直接拖入剪映专业版 / Final Cut Pro X / 达芬奇二次精剪"
                  >
                    <Download className="h-3 w-3" />
                    导出剪映/FCPX (.fcpxml)
                  </a>
                  <a
                    href={api.getAgentTimelineExportUrl(activeRun.id, "premiere")}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-slate-700 hover:bg-slate-50"
                    title="导出 FCP7 XML 工程，可直接导入 Adobe Premiere Pro 二次精剪"
                  >
                    <Download className="h-3 w-3" />
                    导出 Premiere (.xml)
                  </a>
                </>
              )}
              {activeRun && qa.delivery_report_md && (
                <>
                  <button
                    type="button"
                    onClick={() =>
                      setShowReportForMsg((prev) => ({ ...prev, [msgId]: !prev[msgId] }))
                    }
                    className="inline-flex items-center gap-1 rounded-lg border border-emerald-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-emerald-800 hover:bg-emerald-50"
                  >
                    <FileText className="h-3 w-3" />
                    {reportOpen ? "收起偏差报告" : "查看交付与偏差报告"}
                  </button>
                  <a
                    href={api.getDeliveryReportUrl(activeRun.id)}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 rounded-lg border border-emerald-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-emerald-800 hover:bg-emerald-50"
                  >
                    <Download className="h-3 w-3" />
                    导出报告
                  </a>
                </>
              )}
            </div>
          </div>

          <div className="flex flex-col md:flex-row gap-4 items-start">
            {videoUrl && (
              <video
                controls
                src={mediaUrl(videoUrl)}
                className="w-full max-w-[260px] rounded-xl border border-slate-200 bg-black shadow-sm"
              />
            )}
            <div className="flex-1 space-y-2 text-xs text-slate-700">
              <div className="flex flex-wrap gap-2">
                <span className="rounded-lg bg-white border border-emerald-200 px-2.5 py-1 font-medium">
                  时长：{qa.video_duration_sec}s
                </span>
                <span className="rounded-lg bg-white border border-emerald-200 px-2.5 py-1 font-medium">
                  全片音画漂移：{qa.av_drift_sec}s
                </span>
                <span className="rounded-lg bg-white border border-emerald-200 px-2.5 py-1 font-medium">
                  独立声线：{qa.distinct_voice_count} 种
                </span>
                <span className="rounded-lg bg-white border border-emerald-200 px-2.5 py-1 font-medium">
                  定妆锁脸率：{qa.portrait_coverage_pct}%
                </span>
                {qa.f0_report?.min_speaker_delta_hz != null && (
                  <span className="rounded-lg bg-white border border-emerald-200 px-2.5 py-1 font-medium">
                    声学 ΔF0：{qa.f0_report.min_speaker_delta_hz} Hz
                  </span>
                )}
                {qa.bgm_gain_db != null && (
                  <span className="rounded-lg bg-white border border-indigo-200 px-2.5 py-1 font-medium text-indigo-800">
                    动态 BGM 混音：{qa.bgm_gain_db} dB（-24dB 相对响度锁）
                  </span>
                )}
                {qa.qc_inspection && (
                  <span
                    className={`rounded-lg border px-2.5 py-1 font-medium ${
                      qa.qc_inspection.passed
                        ? "bg-emerald-50 border-emerald-300 text-emerald-800"
                        : "bg-amber-50 border-amber-300 text-amber-800"
                    }`}
                  >
                    成片质检：
                    {qa.qc_inspection.black_frames_detected ? "⚠有黑帧" : "✓无黑帧"} ·{" "}
                    {qa.qc_inspection.long_silence_detected ? "⚠有长静音" : "✓无断声"}
                    {qa.qc_inspection.integrated_lufs != null ? ` · 响度 ${qa.qc_inspection.integrated_lufs} dB` : ""}
                  </span>
                )}
              </div>
              {qa.qc_inspection?.contact_sheet_url && (
                <div className="rounded-xl bg-white border border-slate-200 p-2.5 space-y-1.5">
                  <div className="text-[11px] font-semibold text-slate-700">
                    成片自动抽帧预览总览图（快速检查黑帧/异常画面）
                  </div>
                  <img
                    src={mediaUrl(qa.qc_inspection.contact_sheet_url)}
                    alt="成片缩略图总览表"
                    className="w-full max-h-40 object-contain rounded-lg border border-slate-100 bg-slate-900"
                  />
                </div>
              )}
              {/* 方案 B（默认）/ 方案 A 口型同步模式一键 ¥0 本地切换对比 */}
              {activeRun && (
                <div className="rounded-xl bg-white border border-indigo-200/80 p-3 space-y-2">
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <span className="font-semibold text-indigo-900">口型同步引擎（默认方案B·原生人声 0ms 对口型，支持 ¥0 本地切换）</span>
                    <span className="text-[10px] font-mono text-emerald-700">
                      当前：{((activeRun.plan_json?.audio_sync_mode as string) || "native_audio") === "native_audio" ? "方案B·原生人声(0ms · 默认)" : "方案A·固定声线+VAD裁头微变速"}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => handleSwitchAudioSyncMode("native_audio")}
                      className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-[11px] font-semibold transition-colors disabled:opacity-50 ${
                        ((activeRun.plan_json?.audio_sync_mode as string) || "native_audio") === "native_audio"
                          ? "bg-emerald-600 text-white"
                          : "border border-emerald-200 bg-emerald-50 text-emerald-800 hover:bg-emerald-100"
                      }`}
                    >
                      <Volume2 className="h-3 w-3" />
                      方案B：视频原生人声 · 0ms对口型（默认推荐 · ¥0）
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => handleSwitchAudioSyncMode("auto_lip_align")}
                      className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-[11px] font-semibold transition-colors disabled:opacity-50 ${
                        (activeRun.plan_json?.audio_sync_mode as string) === "auto_lip_align"
                          ? "bg-indigo-600 text-white"
                          : "border border-indigo-200 bg-indigo-50 text-indigo-800 hover:bg-indigo-100"
                      }`}
                    >
                      <Scissors className="h-3 w-3" />
                      方案A：固定声线 + 原声VAD智能裁头微变速 (¥0)
                    </button>
                  </div>
                </div>
              )}

              {qa.deviations && qa.deviations.length > 0 && (
                <div className="rounded-xl bg-white border border-slate-200 p-3 space-y-1.5">
                  <div className="font-semibold text-slate-800">偏差与降级透明披露</div>
                  {qa.deviations.map((d, i) => (
                    <div key={i} className="text-[11px] text-slate-600">
                      <span className="font-semibold text-slate-800">{d.title}：</span>
                      {d.detail}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* 规则 3 & 4：逐镜对齐试看 + 三种局部精准返工台 */}
          {segs.length > 0 && (
            <div className="rounded-xl border border-emerald-200/80 bg-white p-3.5 space-y-2.5">
              <div className="text-xs font-bold text-slate-900 flex items-center justify-between flex-wrap gap-2">
                <span>逐镜音画验收 & 局部返工（时间剪辑 ¥0 / 口型同步 / 动作重生成）</span>
                <span className="text-[11px] font-normal text-slate-500">
                  单镜局部返工自动复用其他合格镜头，不重复扣费
                </span>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                {segs.map((s) => {
                  const timeKey = `${msgId}_time_${s.index}`;
                  const actKey = `${msgId}_act_${s.index}`;
                  return (
                    <div key={s.index} className="rounded-xl border border-slate-200 bg-slate-50/70 p-2.5 space-y-2 text-[11px]">
                      <div className="flex items-center justify-between gap-1">
                        <span className="font-bold text-slate-900">第 {s.index} 镜 · {s.speaker || "画面"}</span>
                        <span className="rounded bg-emerald-100 text-emerald-800 px-1.5 py-0.5 font-mono text-[10px]">
                          {s.exact_duration_sec ?? s.duration_sec}s · 漂移 {s.shot_av_drift_sec ?? 0}s
                        </span>
                      </div>
                      {(s.aligned_clip_url || s.clip_url) && (
                        <video
                          controls
                          preload="metadata"
                          src={mediaUrl(s.aligned_clip_url || s.clip_url)}
                          className="w-full h-36 rounded-lg bg-black object-contain"
                        />
                      )}
                      <div className="text-slate-600 line-clamp-2">
                        「{s.line_text || s.scene_summary}」
                      </div>
                      <div className="text-[10px] font-mono text-slate-500 space-y-0.5">
                        <div>
                          停顿 {s.lead_pause_sec ?? 0.35}s · 语音 {s.audio_duration_sec ?? 0}s · 留白 {s.tail_pause_sec ?? 0.55}s
                        </div>
                        {s.used_native_audio ? (
                          <div className="text-emerald-700 font-semibold">
                            🎙️ 原生人声 0ms 对口型（开口 {s.native_speech_start_sec ?? 0}s~{s.native_speech_end_sec ?? 0}s）
                          </div>
                        ) : s.native_speech_start_sec != null ? (
                          <div className="text-indigo-700">
                            ⚡ VAD开口 {s.native_speech_start_sec}s~{s.native_speech_end_sec}s → 裁头 {s.auto_trim_start_sec ?? 0}s · 变速 {s.video_pts_multiplier ?? 1}x
                          </div>
                        ) : null}
                      </div>
                      <div className="flex flex-wrap gap-1 pt-0.5">
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => {
                            if (reworkOpenKey === timeKey) {
                              setReworkOpenKey(null);
                            } else {
                              setRwLead(String(s.lead_pause_sec ?? 0.35));
                              setRwTrim(String(s.video_trim_start_sec ?? 0.0));
                              setRwTail(String(s.tail_pause_sec ?? 0.55));
                              setReworkOpenKey(timeKey);
                            }
                          }}
                          className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2 py-1 text-[10px] font-semibold text-slate-700 hover:bg-slate-100"
                        >
                          <Scissors className="h-3 w-3" />
                          时间微调(¥0)
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => handleReworkShot(s.index, "lip_sync", { instruction: "增强开口口型同步" })}
                          className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-indigo-50 px-2 py-1 text-[10px] font-semibold text-indigo-700 hover:bg-indigo-100"
                        >
                          <Volume2 className="h-3 w-3" />
                          口型同步
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => {
                            setRwInstruction("");
                            setReworkOpenKey(reworkOpenKey === actKey ? null : actKey);
                          }}
                          className="inline-flex items-center gap-1 rounded-lg border border-amber-200 bg-amber-50 px-2 py-1 text-[10px] font-semibold text-amber-800 hover:bg-amber-100"
                        >
                          <RefreshCw className="h-3 w-3" />
                          动作重生成
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => {
                            const ffKey = `${msgId}_deliv_ff_${s.index}`;
                            if (assetEditKey === ffKey) {
                              setAssetEditKey(null);
                            } else {
                              setAssetEditPrompt("");
                              setAssetEditChars(s.speaker ? [s.speaker] : s.character_names || []);
                              setAssetAlsoRerender(true);
                              setAssetEditKey(ffKey);
                            }
                          }}
                          className="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-rose-50 px-2 py-1 text-[10px] font-semibold text-rose-700 hover:bg-rose-100"
                        >
                          <Sparkles className="h-3 w-3" />
                          修正人物/重画首帧
                        </button>
                      </div>

                      {assetEditKey === `${msgId}_deliv_ff_${s.index}` && (
                        <div className="rounded-lg bg-white border border-rose-200 p-2 space-y-1.5">
                          <div className="text-[10px] font-semibold text-slate-700">
                            只勾选本镜应该出现的人物（默认仅锁说话人「{s.speaker}」防串人）：
                          </div>
                          <div className="flex flex-wrap gap-1">
                            {liveChars.map((ch) => {
                              const on = assetEditChars.includes(ch.name);
                              return (
                                <button
                                  key={ch.name}
                                  type="button"
                                  onClick={() =>
                                    setAssetEditChars((prev) =>
                                      on ? prev.filter((x) => x !== ch.name) : [...prev, ch.name]
                                    )
                                  }
                                  className={`rounded px-1.5 py-0.5 text-[10px] border ${
                                    on
                                      ? "bg-indigo-600 text-white border-indigo-600"
                                      : "bg-slate-50 text-slate-600 border-slate-200"
                                  }`}
                                >
                                  {ch.name}
                                </button>
                              );
                            })}
                          </div>
                          <input
                            type="text"
                            value={assetEditPrompt}
                            onChange={(e) => setAssetEditPrompt(e.target.value)}
                            placeholder={`画面修改（如：单人中景特写${s.speaker || "大爷"}微笑指着保安亭说话）`}
                            className="w-full rounded border border-slate-300 px-2 py-1 text-[11px]"
                          />
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() =>
                              handleEditAsset({
                                asset_type: "first_frame",
                                segment_index: s.index,
                                character_names: assetEditChars.length > 0 ? assetEditChars : undefined,
                                instruction: assetEditPrompt,
                                also_rerender_video: true,
                              })
                            }
                            className="w-full rounded-lg bg-rose-600 py-1 text-[11px] font-semibold text-white hover:bg-rose-700"
                          >
                            按说话人重画第 {s.index} 镜首帧 + 重出视频并重拼全片
                          </button>
                        </div>
                      )}

                      {reworkOpenKey === timeKey && (
                        <div className="rounded-lg bg-white border border-slate-200 p-2 space-y-1.5">
                          <div className="grid grid-cols-3 gap-1.5">
                            <label className="space-y-0.5">
                              <span className="text-[10px] text-slate-500">开口延迟(s)</span>
                              <input
                                type="number"
                                step="0.05"
                                value={rwLead}
                                onChange={(e) => setRwLead(e.target.value)}
                                className="w-full rounded border border-slate-300 px-1.5 py-0.5 text-[11px]"
                              />
                            </label>
                            <label className="space-y-0.5">
                              <span className="text-[10px] text-slate-500">裁静帧(s)</span>
                              <input
                                type="number"
                                step="0.05"
                                value={rwTrim}
                                onChange={(e) => setRwTrim(e.target.value)}
                                className="w-full rounded border border-slate-300 px-1.5 py-0.5 text-[11px]"
                              />
                            </label>
                            <label className="space-y-0.5">
                              <span className="text-[10px] text-slate-500">句尾留白(s)</span>
                              <input
                                type="number"
                                step="0.05"
                                value={rwTail}
                                onChange={(e) => setRwTail(e.target.value)}
                                className="w-full rounded border border-slate-300 px-1.5 py-0.5 text-[11px]"
                              />
                            </label>
                          </div>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() =>
                              handleReworkShot(s.index, "timing_trim", {
                                lead: Number(rwLead) || 0.35,
                                trim: Number(rwTrim) || 0.0,
                                tail: Number(rwTail) || 0.55,
                              })
                            }
                            className="w-full rounded-lg bg-slate-900 py-1 text-[11px] font-semibold text-white hover:bg-indigo-600"
                          >
                            立即剪辑对齐并重拼成片（¥0）
                          </button>
                        </div>
                      )}

                      {reworkOpenKey === actKey && (
                        <div className="rounded-lg bg-white border border-amber-200 p-2 space-y-1.5">
                          <input
                            type="text"
                            value={rwInstruction}
                            onChange={(e) => setRwInstruction(e.target.value)}
                            placeholder="输入新动作指导（如：婆婆指着门口皱眉摆手）"
                            className="w-full rounded border border-slate-300 px-2 py-1 text-[11px]"
                          />
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() =>
                              handleReworkShot(s.index, "regenerate_action", { instruction: rwInstruction })
                            }
                            className="w-full rounded-lg bg-amber-600 py-1 text-[11px] font-semibold text-white hover:bg-amber-700"
                          >
                            仅重生成第 {s.index} 镜并重拼成片
                          </button>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {reportOpen && qa.delivery_report_md && (
            <pre className="whitespace-pre-wrap rounded-xl bg-white p-3.5 text-xs text-slate-700 border border-slate-200 max-h-96 overflow-y-auto leading-relaxed">
              {qa.delivery_report_md}
            </pre>
          )}
        </div>
      );
    }

    return null;
  };

  return (
    <div className="max-w-7xl mx-auto h-[calc(100vh-3.5rem)] flex gap-4">
      {/* 左侧对话会话栏 + Skill & 模型路由栏 */}
      <aside className="w-64 shrink-0 hidden lg:flex flex-col rounded-2xl border border-slate-200 bg-white overflow-hidden shadow-xs">
        <div className="p-3 border-b border-slate-100 space-y-2.5">
          <button
            type="button"
            onClick={handleStartNewChat}
            className="w-full inline-flex items-center justify-center gap-1.5 rounded-xl bg-slate-900 px-3 py-2 text-xs font-semibold text-white hover:bg-slate-800"
          >
            <MessageSquarePlus className="h-3.5 w-3.5" />
            新建 Skill 视频对话
          </button>
          {providerStatus && (
            <div className="rounded-xl bg-slate-50 border border-slate-200/80 p-2.5 text-[11px] space-y-1">
              <div className="font-semibold text-slate-800 flex items-center gap-1">
                <Cpu className="h-3 w-3 text-indigo-600" />
                {providerStatus.default_video_provider === "gflow_first" ||
                providerStatus.default_video_provider === "gflow_only"
                  ? "原生声画优先"
                  : providerStatus.priority === "minimax_only"
                  ? "标准动态通道"
                  : providerStatus.priority === "gemini_only"
                  ? "高清原生声画"
                  : "智能混合通道"}
              </div>
              <div className="text-slate-500 leading-snug">
                默认模式：
                {providerStatus.default_video_provider === "gflow_first" ||
                providerStatus.default_video_provider === "gflow_only"
                  ? "原生声画同步（带人声）"
                  : providerStatus.default_video_provider === "gemini_omni"
                  ? "高清原生声画"
                  : "标准动态生成"}
              </div>
              <div className="text-slate-500 leading-snug">
                默认画风：真人实拍（禁默认 3D）
              </div>
            </div>
          )}
        </div>

        {/* 历史对话会话列表 */}
        <div className="flex-1 overflow-y-auto p-2 space-y-1">
          <div className="px-2 py-1 text-[11px] font-semibold text-slate-400">历史短剧对话</div>
          {runs.length === 0 ? (
            <div className="px-2 py-4 text-xs text-slate-400">暂无对话，右侧输入故事即可开始</div>
          ) : (
            runs.map((r) => {
              const title =
                (r.plan_json?.title as string) ||
                r.user_prompt.slice(0, 18) + (r.user_prompt.length > 18 ? "…" : "");
              const isSelected = r.id === activeRunId;
              const canStop = !["COMPLETED", "CANCELLED"].includes(r.status);
              return (
                <div
                  key={r.id}
                  onClick={() => {
                    setActiveRunId(r.id);
                    setErr("");
                  }}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      setActiveRunId(r.id);
                      setErr("");
                    }
                  }}
                  className={`group w-full text-left rounded-xl px-2.5 py-2 transition-colors cursor-pointer ${
                    isSelected ? "bg-indigo-50 border border-indigo-200" : "hover:bg-slate-50 border border-transparent"
                  }`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <div className="text-xs font-semibold text-slate-800 truncate">{title}</div>
                    <div className="flex items-center gap-0.5 shrink-0 opacity-70 group-hover:opacity-100">
                      {canStop && (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={(e) => {
                            e.stopPropagation();
                            handleCancelRun(r.id);
                          }}
                          title="结束任务"
                          className="rounded p-0.5 text-rose-600 hover:bg-rose-100"
                        >
                          <StopCircle className="h-3.5 w-3.5" />
                        </button>
                      )}
                      <button
                        type="button"
                        disabled={busy}
                        onClick={(e) => {
                          e.stopPropagation();
                          handleDeleteRun(r.id);
                        }}
                        title="删除对话"
                        className="rounded p-0.5 text-slate-400 hover:text-rose-600 hover:bg-rose-50"
                      >
                        <Trash2 className="h-3 w-3" />
                      </button>
                    </div>
                  </div>
                  <div className="flex items-center justify-between gap-1 mt-1">
                    <span className="text-[10px] font-mono text-indigo-600 truncate">#{r.id} · {r.selected_skill}</span>
                    <StatusBadge status={r.status} />
                  </div>
                </div>
              );
            })
          )}
        </div>

        {/* 已发现 Skills 快速查阅 */}
        <div className="p-2.5 border-t border-slate-100 bg-slate-50/70 space-y-1.5">
          <div className="text-[11px] font-semibold text-slate-500 flex items-center gap-1">
            <Wrench className="h-3 w-3" />
            已装载 Skills ({skills.length})
          </div>
          <div className="space-y-1">
            {skills.map((s) => (
              <button
                key={s.name}
                type="button"
                onClick={() => openSkillDoc(s.name)}
                className="w-full flex items-center justify-between rounded-lg bg-white border border-slate-200 px-2 py-1 text-[11px] text-slate-700 hover:border-indigo-300"
              >
                <span className="truncate font-mono">{s.name}</span>
                <BookOpen className="h-3 w-3 text-slate-400 shrink-0" />
              </button>
            ))}
          </div>
        </div>
      </aside>

      {/* 右侧主对话区（完全对话 + 选择确认卡交互式体验） */}
      <section className="flex-1 min-w-0 flex flex-col rounded-2xl border border-slate-200 bg-white shadow-xs overflow-hidden">
        {/* 顶栏 */}
        <header className="px-5 py-3 border-b border-slate-100 flex flex-wrap items-center justify-between gap-2 bg-white">
          <div className="flex items-center gap-2 min-w-0">
            <Bot className="h-5 w-5 text-indigo-600 shrink-0" />
            <h1 className="text-sm font-bold text-slate-900 truncate">
              {activeRun
                ? `${(activeRun.plan_json?.title as string) || `对话 #${activeRun.id}`} · Skill: ${activeRun.selected_skill}`
                : "AI 视频 Skill 对话 Agent"}
            </h1>
            {activeRun && <StatusBadge status={activeRun.status} />}
          </div>
          <div className="flex items-center gap-2">
            {activeRun && !["COMPLETED", "CANCELLED"].includes(activeRun.status) && (
              <button
                type="button"
                disabled={busy}
                onClick={() => handleCancelRun(activeRun.id)}
                className="inline-flex items-center gap-1 rounded-lg border border-rose-300 bg-rose-50 px-2.5 py-1 text-xs font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-50"
              >
                <StopCircle className="h-3.5 w-3.5" />
                结束任务
              </button>
            )}
            {activeRun && (
              <button
                type="button"
                disabled={busy}
                onClick={() => handleDeleteRun(activeRun.id)}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-600 hover:border-rose-300 hover:text-rose-700 hover:bg-rose-50 disabled:opacity-50"
                title="删除此历史对话"
              >
                <Trash2 className="h-3.5 w-3.5" />
                删除
              </button>
            )}
            {activeRun?.task_id && (
              <Link
                href={activeRun.skill_mode === "drama_story" ? `/drama/${activeRun.task_id}` : `/tasks/${activeRun.task_id}`}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-600 hover:bg-slate-50"
              >
                打开旧版工作台 #{activeRun.task_id}
                <ExternalLink className="h-3 w-3" />
              </Link>
            )}
            <button
              type="button"
              onClick={handleStartNewChat}
              className="lg:hidden inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700"
            >
              <MessageSquarePlus className="h-3.5 w-3.5" />
              新对话
            </button>
          </div>
        </header>

        {/* Skill 规范原文弹层 */}
        {selectedSkillDetail && (
          <div className="mx-5 mt-3 rounded-xl border border-indigo-200 bg-indigo-50/50 p-3.5 space-y-2">
            <div className="flex items-center justify-between text-xs font-bold text-indigo-900">
              <span>Skill 规范：{selectedSkillDetail.name}/SKILL.md</span>
              <button onClick={() => setSelectedSkillDetail(null)} className="hover:underline">
                收起
              </button>
            </div>
            <pre className="whitespace-pre-wrap text-[11px] text-slate-700 bg-white rounded-lg p-3 border border-indigo-100 max-h-56 overflow-y-auto">
              {selectedSkillDetail.instructions}
            </pre>
          </div>
        )}

        {/* 主对话消息流 */}
        <div className="flex-1 overflow-y-auto px-5 py-5 space-y-6 bg-slate-50/40">
          {!activeRun ? (
            <div className="max-w-2xl mx-auto pt-8 space-y-6">
              <div className="text-center space-y-2">
                <div className="inline-flex items-center gap-1.5 rounded-full bg-indigo-50 border border-indigo-200 px-3 py-1 text-xs font-semibold text-indigo-700">
                  <Volume2 className="h-3.5 w-3.5" />
                  真人实拍默认 · 原生声画同步直出 · 锁首帧防换脸
                </div>
                <h2 className="text-xl font-bold text-slate-900">
                  上传产品图片或输入公司/品牌，一键生成真人实拍广告片、宣传片或短剧
                </h2>
                <p className="text-xs text-slate-500">
                  支持直接上传产品实拍图 / 公司实景 / Logo（自动锁定商品外观）· 默认真人出演 + 原生声画同步直出
                </p>
              </div>

              <div className="grid grid-cols-1 gap-3">
                {STORY_STARTERS.map((st) => (
                  <button
                    key={st.title}
                    type="button"
                    onClick={() => setInputText(st.prompt)}
                    className="text-left rounded-2xl border border-slate-200 bg-white p-4 hover:border-indigo-400 hover:shadow-xs transition-all space-y-1.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-sm font-bold text-slate-900">{st.title}</span>
                      <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-mono text-indigo-700">
                        {st.tag}
                      </span>
                    </div>
                    <p className="text-xs text-slate-600 line-clamp-2 leading-relaxed">{st.prompt}</p>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="max-w-4xl mx-auto space-y-6">
              {(activeRun.messages_json && activeRun.messages_json.length > 0
                ? activeRun.messages_json
                : [
                    {
                      id: "legacy_u",
                      role: "user" as const,
                      created_at: "",
                      content: activeRun.user_prompt,
                    },
                    {
                      id: "legacy_a",
                      role: "assistant" as const,
                      created_at: "",
                      content: `该记录为早期单步派发任务（Skill: ${activeRun.selected_skill}），点击右上角「打开旧版工作台」查看，或新建对话体验交互式 Skill 制片。`,
                      thinking_steps: activeRun.steps_trace_json,
                    },
                  ]
              ).map((msg: AgentChatMessage, mIdx, allMsgs) => {
                const isLastMsg = mIdx === allMsgs.length - 1;
                if (msg.role === "user") {
                  return (
                    <div key={msg.id} className="flex justify-end">
                      <div className="max-w-xl rounded-2xl bg-slate-200/80 px-4 py-3 text-sm text-slate-900 space-y-2 shadow-2xs">
                        {(msg.company_name || msg.product_name) && (
                          <div className="flex flex-wrap gap-1.5 text-[11px]">
                            {msg.company_name && (
                              <span className="inline-flex items-center gap-1 rounded-full bg-white/90 px-2 py-0.5 font-semibold text-indigo-800 border border-indigo-200">
                                <Building2 className="h-3 w-3" />
                                公司：{msg.company_name}
                              </span>
                            )}
                            {msg.product_name && (
                              <span className="inline-flex items-center gap-1 rounded-full bg-white/90 px-2 py-0.5 font-semibold text-emerald-800 border border-emerald-200">
                                <Package className="h-3 w-3" />
                                产品：{msg.product_name}
                              </span>
                            )}
                          </div>
                        )}
                        {msg.attachments && msg.attachments.length > 0 && (
                          <div className="flex flex-wrap gap-2">
                            {msg.attachments.map((att) => (
                              <div
                                key={att.rel_path}
                                className="relative w-16 h-16 rounded-lg overflow-hidden border border-white bg-white shadow-2xs"
                                title={att.label}
                              >
                                <img src={mediaUrl(att.url)} alt={att.label} className="w-full h-full object-cover" />
                                <span className="absolute bottom-0 inset-x-0 bg-slate-900/70 text-white text-[9px] text-center py-0.5 truncate px-0.5">
                                  {REF_KIND_LABELS[att.kind] || "参考图"}
                                </span>
                              </div>
                            ))}
                          </div>
                        )}
                        <div className="whitespace-pre-wrap leading-relaxed">{msg.content}</div>
                      </div>
                    </div>
                  );
                }

                const traceOpen = !!expandedTraces[msg.id];
                const activeQuestions =
                  isLastMsg && activeRun.pending_questions_json && activeRun.pending_questions_json.length > 0
                    ? activeRun.pending_questions_json
                    : [];

                return (
                  <div key={msg.id} className="space-y-3">
                    {/* 可折叠工具调用执行过程条（复刻截图「共执行 X 秒 >」） */}
                    {msg.thinking_steps && msg.thinking_steps.length > 0 && (
                      <div>
                        <button
                          type="button"
                          onClick={() =>
                            setExpandedTraces((prev) => ({ ...prev, [msg.id]: !prev[msg.id] }))
                          }
                          className="inline-flex items-center gap-1 text-xs text-slate-500 hover:text-slate-800"
                        >
                          <span>
                            共执行 {msg.duration_sec ?? 1.2} 秒 · {msg.thinking_steps.length} 步 Skill 工具调用
                          </span>
                          {traceOpen ? (
                            <ChevronDown className="h-3.5 w-3.5" />
                          ) : (
                            <ChevronRight className="h-3.5 w-3.5" />
                          )}
                        </button>
                        {traceOpen && (
                          <div className="mt-2 rounded-xl border border-slate-200 bg-white p-3 space-y-1.5 text-xs">
                            {msg.thinking_steps.map((st, sIdx) => (
                              <div key={sIdx} className="flex items-start gap-2 text-slate-600">
                                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500 shrink-0 mt-0.5" />
                                <span className="font-mono text-slate-400">[{st.time}]</span>
                                <span>{st.message}</span>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    )}

                    {/* Assistant 文本气泡 */}
                    <div className="text-sm text-slate-800 whitespace-pre-wrap leading-relaxed">
                      {msg.content}
                    </div>

                    {/* 内嵌结构化卡片（剧本分镜表/定妆首帧画廊/探针试看/成片播放器与偏差报告） */}
                    {msg.artifacts?.map((art, aIdx) => renderArtifact(msg.id, art, aIdx))}

                    {/* 交互式选择确认卡（复刻截图确认交互！） */}
                    {activeQuestions.length > 0 && (
                      <div className="rounded-2xl border-2 border-indigo-200 bg-white p-4 space-y-4 shadow-sm">
                        <div className="text-xs font-bold text-indigo-700 flex items-center gap-1.5">
                          <Sparkles className="h-3.5 w-3.5" />
                          已发起确认（请点选方案，确认后才执行下一步付费生成）
                        </div>
                        {activeQuestions.map((q, qIdx) => (
                          <div key={q.id} className="space-y-2">
                            <div className="text-xs font-bold text-slate-900">
                              Q{qIdx + 1}: {q.question}
                            </div>
                            <div className="grid grid-cols-1 gap-2">
                              {q.options.map((opt) => {
                                const chosen = selectedAnswers[q.id] === opt.value;
                                return (
                                  <button
                                    key={opt.value}
                                    type="button"
                                    onClick={() =>
                                      setSelectedAnswers((prev) => ({ ...prev, [q.id]: opt.value }))
                                    }
                                    className={`text-left rounded-xl border px-3.5 py-2.5 text-xs transition-all flex items-center justify-between gap-2 ${
                                      chosen
                                        ? "border-indigo-600 bg-indigo-50 text-indigo-900 font-semibold"
                                        : "border-slate-200 bg-white text-slate-700 hover:border-slate-300"
                                    }`}
                                  >
                                    <span>{opt.label}</span>
                                    <span
                                      className={`h-4 w-4 rounded-full border flex items-center justify-center shrink-0 ${
                                        chosen ? "border-indigo-600 bg-indigo-600" : "border-slate-300"
                                      }`}
                                    >
                                      {chosen && <span className="h-1.5 w-1.5 rounded-full bg-white" />}
                                    </span>
                                  </button>
                                );
                              })}
                            </div>
                          </div>
                        ))}
                        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                          <span className="text-[11px] text-slate-400">
                            提示：若想先改某句台词，直接在下方打字如「把第4段台词改成：妈，就留它住一宿」
                          </span>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => handleSubmitQuestions(activeQuestions)}
                            className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
                          >
                            {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <CheckCircle2 className="h-3.5 w-3.5" />}
                            确认选择并继续
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}

              {/* 旧版关联工作台任务卡点等待提示 */}
              {activeRun && activeRun.task_id && ["WAIT_CASTING", "WAIT_REVIEW"].includes(activeRun.status) && (
                <div className="rounded-2xl border border-amber-300 bg-amber-50 px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-xs text-amber-900">
                  <span>
                    ⏸️ 该早期任务已派发至旧版工作台 <b>#{activeRun.task_id}</b>，目前停在
                    <b>{activeRun.status === "WAIT_CASTING" ? "「卡点 A · 等待人工审核定妆照」" : "「卡点 B · 等待人工审帧放行」"}</b>
                    （并非卡死）。你可以前往旧版工作台审核放行，或直接结束该任务。
                  </span>
                  <div className="flex items-center gap-2 shrink-0">
                    <Link
                      href={activeRun.skill_mode === "drama_story" ? `/drama/${activeRun.task_id}` : `/tasks/${activeRun.task_id}`}
                      className="inline-flex items-center gap-1 rounded-lg bg-amber-600 px-3 py-1.5 font-semibold text-white hover:bg-amber-700"
                    >
                      去工作台审核放行
                      <ExternalLink className="h-3 w-3" />
                    </Link>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => handleCancelRun(activeRun.id)}
                      className="inline-flex items-center gap-1 rounded-lg border border-rose-300 bg-white px-3 py-1.5 font-semibold text-rose-700 hover:bg-rose-50"
                    >
                      <StopCircle className="h-3.5 w-3.5" />
                      结束任务
                    </button>
                  </div>
                </div>
              )}

              {/* 失败/中断断点续跑提示条 */}
              {activeRun && ["FAILED", "CANCELLED"].includes(activeRun.status) && (
                <div className="rounded-2xl border border-amber-300 bg-amber-50 px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-xs text-amber-900">
                  <span>
                    ⚠️ 任务在上一阶段中断，已完成的定妆照、锁定首帧与已生成分段视频均已保留。排查后可点击右侧按钮一键断点续跑（绝不重复扣费）。
                  </span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleResumeRun(activeRun.id)}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-amber-600 px-4 py-2 text-xs font-semibold text-white hover:bg-amber-700 disabled:opacity-50 shrink-0"
                  >
                    {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
                    断点续跑（继续生成）
                  </button>
                </div>
              )}

              {/* 后台生成中实时呼吸状态条 */}
              {activeRun && ["RUNNING", "RENDERING"].includes(activeRun.status) && (
                <div className="rounded-2xl border border-indigo-200 bg-indigo-50/70 px-4 py-3 flex flex-wrap items-center justify-between gap-2.5 text-xs text-indigo-800">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <Loader2 className="h-4 w-4 animate-spin shrink-0" />
                    <span>
                      {activeRun.current_stage === "generating_casting"
                        ? "Agent 正在按真人实拍一致性规范生成角色定妆照、固定空场景与全部段落锁定首帧..."
                        : "Agent 正在生成原生声画同步动态视频并逐镜对齐交付成片，请稍候..."}
                    </span>
                  </div>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleCancelRun(activeRun.id)}
                    className="inline-flex items-center gap-1 rounded-lg border border-rose-300 bg-white px-3 py-1 text-xs font-semibold text-rose-700 hover:bg-rose-50 shrink-0"
                  >
                    <StopCircle className="h-3.5 w-3.5" />
                    立即结束
                  </button>
                </div>
              )}
              <div ref={bottomRef} />
            </div>
          )}
        </div>

        {/* 底部错误提示 */}
        {err && (
          <div className="mx-5 mb-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2 text-xs text-rose-700">
            {err}
          </div>
        )}

        {/* 底部圆角对话输入台（支持上传产品图/公司图/Logo、拖拽粘贴图片与填写公司/产品名） */}
        <div className="p-4 border-t border-slate-100 bg-white">
          <div
            onDragOver={(e) => {
              e.preventDefault();
            }}
            onDrop={(e) => {
              e.preventDefault();
              if (e.dataTransfer?.files?.length) {
                handleUploadRefFiles(e.dataTransfer.files, "product");
              }
            }}
            className="max-w-4xl mx-auto rounded-2xl border border-slate-300 bg-white shadow-xs focus-within:border-indigo-500 transition-colors p-3 space-y-2.5"
          >
            {/* 已上传的产品图/公司图缩略图预览栏（可点击切换标签：产品图 / 公司实景 / 品牌Logo / 场景图） */}
            {uploadedVideos.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {uploadedVideos.map((v) => (
                  <span key={v.rel_path} className="rounded-lg bg-indigo-50 px-2 py-1 text-xs">
                    实拍视频：{v.label}
                    <button type="button" className="ml-2" onClick={() => setUploadedVideos((p) => p.filter((x) => x.rel_path !== v.rel_path))}>
                      ×
                    </button>
                  </span>
                ))}
              </div>
            )}
            {(uploadedRefs.length > 0 || (!activeRun && productId)) && (
              <div className="flex flex-wrap items-center gap-2 pb-1.5 border-b border-slate-100">
                {uploadedRefs.map((ref) => (
                  <div
                    key={ref.rel_path}
                    className="group relative w-16 h-16 rounded-xl overflow-hidden border border-indigo-200 bg-slate-50 shrink-0"
                    title={`${ref.label}（点击下方标签可切换图片类型）`}
                  >
                    <img src={mediaUrl(ref.url)} alt={ref.label} className="w-full h-full object-cover" />
                    <button
                      type="button"
                      onClick={() => setUploadedRefs((prev) => prev.filter((x) => x.rel_path !== ref.rel_path))}
                      className="absolute top-0.5 right-0.5 h-4 w-4 rounded-full bg-slate-900/75 text-white flex items-center justify-center hover:bg-rose-600"
                      title="移除图片"
                    >
                      <X className="h-2.5 w-2.5" />
                    </button>
                    <button
                      type="button"
                      onClick={() => handleCycleRefKind(ref.rel_path)}
                      className="absolute bottom-0 inset-x-0 bg-indigo-900/80 hover:bg-indigo-700 text-white text-[9px] font-medium py-0.5 text-center truncate px-0.5"
                      title="点击切换标签（产品图 / 公司办公 / 品牌Logo / 场景图）"
                    >
                      {REF_KIND_LABELS[ref.kind] || "产品图"}
                    </button>
                  </div>
                ))}
                {!activeRun &&
                  productId &&
                  (() => {
                    const selProd = products.find((p) => String(p.id) === productId);
                    const thumb = selProd?.assets?.[0]?.media_url;
                    if (!selProd) return null;
                    return (
                      <div className="inline-flex items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50/70 px-2.5 py-1.5 text-[11px] text-emerald-900">
                        {thumb && (
                          <img src={mediaUrl(thumb)} alt={selProd.name} className="h-10 w-10 rounded-lg object-cover border border-emerald-200" />
                        )}
                        <div className="space-y-0.5">
                          <div className="font-semibold">已选商品库：{selProd.name}</div>
                          <div className="text-[10px] text-emerald-700">自动携带 {selProd.assets?.length || 0} 张商品图</div>
                        </div>
                      </div>
                    );
                  })()}
                <span className="text-[10px] text-slate-400">
                  点击缩略图底部标签可切换「产品图 / 公司实景 / 品牌Logo / 场景图」
                </span>
              </div>
            )}

            {/* 新会话可选：公司/品牌名 & 产品名快捷填写条 */}
            {!activeRun && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                <label className="flex items-center gap-1.5 rounded-xl border border-slate-200 bg-slate-50/80 px-2.5 py-1.5 text-xs focus-within:border-indigo-400 focus-within:bg-white">
                  <Building2 className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                  <input
                    type="text"
                    value={companyName}
                    onChange={(e) => setCompanyName(e.target.value)}
                    placeholder="公司 / 品牌名称（可选，如：极简智造科技）"
                    className="w-full bg-transparent text-xs text-slate-800 placeholder:text-slate-400 focus:outline-none"
                  />
                </label>
                <label className="flex items-center gap-1.5 rounded-xl border border-slate-200 bg-slate-50/80 px-2.5 py-1.5 text-xs focus-within:border-indigo-400 focus-within:bg-white">
                  <Package className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                  <input
                    type="text"
                    value={productName}
                    onChange={(e) => setProductName(e.target.value)}
                    placeholder="产品名称（可选，如：智能静音电动指甲刀）"
                    className="w-full bg-transparent text-xs text-slate-800 placeholder:text-slate-400 focus:outline-none"
                  />
                </label>
              </div>
            )}

            <textarea
              rows={2}
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              onPaste={(e) => {
                const imgs = Array.from(e.clipboardData?.files || []).filter((f) => f.type.startsWith("image/"));
                if (imgs.length > 0) {
                  e.preventDefault();
                  handleUploadRefFiles(imgs, "product");
                }
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  handleSendText();
                }
              }}
              placeholder={
                activeRun
                  ? "继续对话修改（支持粘贴/上传补充产品图，或说：把第4段台词改成…… / 本地重新混音出 v2）..."
                  : "输入视频需求（可直接点击下方上传产品/公司图，或拖拽/粘贴图片到这里，按 Enter 发送）..."
              }
              className="w-full resize-none border-0 bg-transparent text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none"
            />
            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
              <div className="flex flex-wrap items-center gap-2">
                {/* 随时可见的产品图 / 公司图上传按钮 */}
                {(!activeRun || activeRun.selected_skill === "tiktok-product-video") && (
                  <>
                    <input
                      ref={videoFileInputRef}
                      type="file"
                      accept="video/mp4,video/quicktime,video/webm,.m4v,.mkv"
                      multiple
                      className="hidden"
                      onChange={async (e) => {
                        const files = Array.from(e.target.files || []).slice(0, 4 - uploadedVideos.length);
                        if (!files.length) return;
                        setUploadingRefs(true);
                        setErr("");
                        try {
                          const rows = await api.uploadSmartEditMedia(files, "video");
                          setUploadedVideos((p) => [...p, ...rows.map((r) => ({ rel_path: r.rel_path, url: r.url, label: r.filename }))]);
                          if (!activeRun) setSkillName("tiktok-product-video");
                        } catch (err) {
                          setErr(err instanceof Error ? err.message : "视频上传失败");
                        } finally {
                          setUploadingRefs(false);
                          if (videoFileInputRef.current) videoFileInputRef.current.value = "";
                        }
                      }}
                    />
                    <button
                      type="button"
                      disabled={busy || uploadingRefs || uploadedVideos.length >= 4}
                      onClick={() => videoFileInputRef.current?.click()}
                      className="rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs"
                    >
                      上传实拍视频（TK 英文）
                    </button>
                  </>
                )}
                <input
                  ref={refFileInputRef}
                  type="file"
                  accept="image/*"
                  multiple
                  className="hidden"
                  onChange={(e) => handleUploadRefFiles(e.target.files, "product")}
                />
                <button
                  type="button"
                  disabled={busy || uploadingRefs || uploadedRefs.length >= 8}
                  onClick={() => refFileInputRef.current?.click()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-xs font-semibold text-indigo-700 hover:bg-indigo-100 disabled:opacity-50"
                  title="上传产品实拍图、公司实景或品牌 Logo（支持多选、拖拽或 Ctrl+V 粘贴）"
                >
                  {uploadingRefs ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <ImagePlus className="h-3.5 w-3.5" />
                  )}
                  {uploadingRefs
                    ? "上传中..."
                    : uploadedRefs.length > 0
                    ? `继续加图 (${uploadedRefs.length}/8)`
                    : "上传产品/公司图"}
                </button>
                {!activeRun && (
                  <>
                    <select
                      value={skillName}
                      onChange={(e) => setSkillName(e.target.value)}
                      className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs text-slate-700"
                    >
                      <option value="auto">Skill：自动匹配（广告/公司/产品图默认漫剧老李）</option>
                      {skills.map((s) => (
                        <option key={s.name} value={s.name}>
                          指定：{s.name}
                        </option>
                      ))}
                    </select>
                    <select
                      value={productId}
                      onChange={(e) => setProductId(e.target.value)}
                      className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs text-slate-700 max-w-[200px]"
                    >
                      <option value="">商品库：不选（可上方直接传图）</option>
                      {products.map((p) => (
                        <option key={p.id} value={String(p.id)}>
                          复用商品：[{p.sku}] {p.name}
                        </option>
                      ))}
                    </select>
                    {realProductSkill ? (
                      <span className="text-xs text-slate-500">英文配音：Edge TTS · 自动配乐</span>
                    ) : (
                      <select
                        value={ttsEngine}
                        onChange={(e) => setTtsEngine(e.target.value as "edge_tts" | "gemini_tts" | "minimax_tts")}
                        className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs text-slate-700"
                      >
                        <option value="edge_tts">音频：原生人声优先（经济兜底配音 · 默认）</option>
                        <option value="gemini_tts">兜底配音：细腻情感声线</option>
                        <option value="minimax_tts">兜底配音：自然带货声线（可选）</option>
                      </select>
                    )}
                  </>
                )}
                {activeRun && (
                  <span className="text-[11px] text-slate-400">
                    当前会话：#{activeRun.id} · {activeRun.selected_skill} · Enter 发送
                  </span>
                )}
              </div>
              <button
                type="button"
                disabled={!canSubmitComposer}
                onClick={() => handleSendText()}
                className="inline-flex h-8 w-8 items-center justify-center rounded-full bg-slate-900 text-white hover:bg-indigo-600 disabled:bg-slate-200 disabled:text-slate-400 transition-colors"
                title="发送"
              >
                {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <ArrowUp className="h-4 w-4" />}
              </button>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
