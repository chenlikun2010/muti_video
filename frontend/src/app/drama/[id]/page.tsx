"use client";

import { use, useEffect, useState } from "react";
import Link from "next/link";
import {
  ArrowLeft,
  CheckCircle2,
  Download,
  Music,
  RotateCcw,
  Save,
  Star,
  StopCircle,
  Upload,
  Users,
  Volume2,
  Wand2,
} from "lucide-react";
import { api, API_BASE, mediaUrl, VideoTask, VoiceOption } from "@/lib/api";
import { StatusBadge } from "@/components/StatusBadge";

const MOOD_LABELS: Record<string, string> = {
  tense_comedy: "紧张尴尬",
  quirky_twist: "俏皮反转",
  tech_upbeat: "科技高燃",
  romantic_sweet: "浪漫甜宠",
  warm_daily: "日常温馨",
};

export default function DramaWorkbenchPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const taskId = Number(id);
  const [task, setTask] = useState<VideoTask | null>(null);
  const [voices, setVoices] = useState<{
    minimax_voices: VoiceOption[];
    gemini_voices: VoiceOption[];
    edge_voices: VoiceOption[];
  }>({
    minimax_voices: [],
    gemini_voices: [],
    edge_voices: [],
  });
  const [tweaks, setTweaks] = useState<Record<string, string>>({});
  const [dlgDrafts, setDlgDrafts] = useState<Record<number, { text: string; emotion_tag: string }>>({});
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");

  const load = async () => {
    try {
      const t = await api.getDramaTask(taskId);
      setTask(t);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    load();
    api.listVoices().then(setVoices).catch(() => {});
    const timer = setInterval(load, 4500);
    return () => clearInterval(timer);
  }, [taskId]);

  const handleVoiceChange = async (
    charId: number,
    voiceProvider: "minimax_tts" | "gemini_tts" | "edge_tts",
    voiceId: string
  ) => {
    setBusy(`voice_${charId}`);
    setNotice("");
    try {
      await api.updateCharacter(taskId, charId, { voice_provider: voiceProvider, voice_id: voiceId });
      setNotice("已切换角色声线并重新生成试听音频！");
      await load();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "声线更新失败");
    } finally {
      setBusy("");
    }
  };

  const handleToggleReusable = async (charId: number, nextVal: boolean) => {
    setBusy(`reuse_${charId}`);
    try {
      await api.updateCharacter(taskId, charId, { is_reusable: nextVal });
      setNotice(nextVal ? "已收藏至全局演员库，后续商品短剧可直接复用！" : "已取消演员库收藏");
      await load();
    } finally {
      setBusy("");
    }
  };

  const handleRedrawChar = async (charId: number) => {
    setBusy(`char_${charId}`);
    try {
      await api.redrawCharacter(taskId, charId, tweaks[`char_${charId}`] || "");
      setNotice("角色定妆照重抽完成！");
      await load();
    } finally {
      setBusy("");
    }
  };

  const handleUploadChar = async (charId: number, file?: File) => {
    if (!file) return;
    setBusy(`char_${charId}`);
    try {
      await api.uploadCharacterPortrait(taskId, charId, file);
      setNotice("已使用本地真人照片替换角色定妆照（¥0）！");
      await load();
    } finally {
      setBusy("");
    }
  };

  const handleRedrawLoc = async (locId: number) => {
    setBusy(`loc_${locId}`);
    try {
      await api.redrawLocation(taskId, locId, tweaks[`loc_${locId}`] || "");
      setNotice("固定场景定景照重抽完成！");
      await load();
    } finally {
      setBusy("");
    }
  };

  const handleApproveCasting = async () => {
    setBusy("approve_casting");
    setNotice("");
    try {
      await api.approveCasting(taskId);
      setNotice("卡点 A 定妆审核通过！正在合成多角色对白并 14 图融合锁定全部首尾关键帧...");
      await load();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "放行失败");
    } finally {
      setBusy("");
    }
  };

  const handleApproveVideo = async () => {
    setBusy("approve_video");
    setNotice("");
    try {
      await api.approveTask(taskId);
      setNotice("卡点 B 审核放行！正在调用 Omni Flash 1.2 + FFmpeg 三轨混音总装成片...");
      await load();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "放行失败");
    } finally {
      setBusy("");
    }
  };

  const handleSaveDialogue = async (dlgId: number, origText: string, origEmo: string) => {
    const draft = dlgDrafts[dlgId] || { text: origText, emotion_tag: origEmo };
    setBusy(`dlg_${dlgId}`);
    try {
      await api.updateDialogue(taskId, dlgId, draft);
      setNotice("台词已重新配音，且自动同步更新了该镜视频时长！");
      await load();
    } finally {
      setBusy("");
    }
  };

  const handleRedrawFrame = async (shotId: number, ft: "first" | "last") => {
    const k = `frame_${shotId}_${ft}`;
    setBusy(k);
    try {
      await api.redrawShot(taskId, shotId, ft, tweaks[k] || "");
      setNotice("单帧重抽成功！");
      await load();
    } finally {
      setBusy("");
    }
  };

  const handleToggleShotMode = async (shotId: number, mode: "ai_video" | "static_ken_burns") => {
    setBusy(`mode_${shotId}`);
    try {
      await api.updateShot(taskId, shotId, { render_mode: mode });
      await load();
    } finally {
      setBusy("");
    }
  };

  const handleToggleShotCharacter = async (shotId: number, currentIds: number[], charId: number) => {
    const nextIds = currentIds.includes(charId)
      ? currentIds.filter((x) => x !== charId)
      : [...currentIds, charId];
    setBusy(`cast_${shotId}_${charId}`);
    try {
      await api.updateShot(taskId, shotId, { character_ids_json: nextIds });
      setNotice("已更新本镜锁定的出场演员，点击重抽即可按新阵容锁脸锁衣生成！");
      await load();
    } finally {
      setBusy("");
    }
  };

  const handleToggleShotProduct = async (shotId: number, nextVal: boolean) => {
    setBusy(`prod_${shotId}`);
    try {
      await api.updateShot(taskId, shotId, { include_product: nextVal });
      setNotice(nextVal ? "本镜已开启商品实拍图锁定" : "本镜已关闭商品图注入（防止前期穿帮）");
      await load();
    } finally {
      setBusy("");
    }
  };

  const handleRetry = async () => {
    setBusy("retry");
    try {
      await api.retryTask(taskId);
      setNotice("已触发断点续传重试（自动跳过已完成定妆与关键帧，不重复扣费）");
      await load();
    } finally {
      setBusy("");
    }
  };

  const handleCancel = async () => {
    setBusy("cancel");
    setNotice("");
    try {
      await api.cancelTask(taskId);
      setNotice("已手动结束该任务，队列锁已释放，不会再继续调用付费模型。");
      await load();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "结束任务失败");
    } finally {
      setBusy("");
    }
  };

  const handleReassemble = async () => {
    setBusy("reassemble");
    setNotice("");
    try {
      await api.reassembleDrama(taskId);
      setNotice("已使用零漂移母带引擎重新合成成片（¥0 费用），音画现已严丝合缝！");
      await load();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "重新合成失败");
    } finally {
      setBusy("");
    }
  };

  if (!task) {
    return <div className="p-10 text-sm text-slate-400">正在加载剧情导演工作台...</div>;
  }

  const isNativeFlowAudio = !String(task.voice_config_json?.video_provider || "gflow_only").startsWith("minimax");

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      {/* 顶部栏 */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <Link href="/drama" className="rounded-lg border border-slate-200 bg-white p-2 text-slate-600 hover:bg-slate-50">
            <ArrowLeft className="h-4 w-4" />
          </Link>
          <div>
            <div className="flex items-center gap-2.5">
              <h1 className="text-xl font-bold text-slate-900">{task.title}</h1>
              <StatusBadge status={task.status} />
            </div>
            <div className="text-xs text-slate-500 mt-0.5">
              任务 #{task.id} · 商品：{task.product_name} · 视频与声音：
              {isNativeFlowAudio
                ? "Google Flow omni-1.2-flash（原生自带声音 · 无第三方配音）"
                : `MiniMax 海螺 + 第三方配音 (${task.tts_engine})`}{" "}
              · BGM：{task.bgm_mode} · 已消耗 ${Number(task.actual_cost_usd).toFixed(4)}
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {!["COMPLETED", "CANCELLED"].includes(task.status) && (
            <button
              disabled={busy === "cancel"}
              onClick={handleCancel}
              className="inline-flex items-center gap-1.5 rounded-lg border border-rose-300 bg-rose-50 px-3 py-2 text-sm font-semibold text-rose-700 hover:bg-rose-100"
            >
              <StopCircle className="h-4 w-4" />
              结束任务
            </button>
          )}
          {task.status === "WAIT_CASTING" && (
            <button
              disabled={busy === "approve_casting"}
              onClick={handleApproveCasting}
              className="inline-flex items-center gap-1.5 rounded-lg bg-orange-500 px-4 py-2 text-sm font-semibold text-white hover:bg-orange-600"
            >
              <CheckCircle2 className="h-4 w-4" />
              卡点 A 通过 → 生成对白并 14 图锁帧
            </button>
          )}
          {task.status === "WAIT_REVIEW" && (
            <button
              disabled={busy === "approve_video"}
              onClick={handleApproveVideo}
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-700"
            >
              <CheckCircle2 className="h-4 w-4" />
              卡点 B 通过 → 生成视频与三轨成片
            </button>
          )}
          {task.status === "FAILED" && (
            <button
              disabled={busy === "retry"}
              onClick={handleRetry}
              className="inline-flex items-center gap-1.5 rounded-lg bg-amber-500 px-4 py-2 text-sm font-semibold text-slate-950"
            >
              <RotateCcw className="h-4 w-4" />
              断点重试（不重复扣费）
            </button>
          )}
          {task.status === "COMPLETED" && (
            <>
              <button
                disabled={busy === "reassemble"}
                onClick={handleReassemble}
                className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-3.5 py-2 text-xs font-semibold text-indigo-700 hover:bg-indigo-100 disabled:opacity-50"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                {busy === "reassemble" ? "重新合成中..." : "重新对齐合成 (¥0)"}
              </button>
              <a
                href={api.getTaskTimelineExportUrl(task.id, "fcpxml")}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
              >
                <Download className="h-3.5 w-3.5" />
                剪映/FCPX (.fcpxml)
              </a>
              <a
                href={api.getTaskTimelineExportUrl(task.id, "premiere")}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
              >
                <Download className="h-3.5 w-3.5" />
                Premiere (.xml)
              </a>
              <a
                href={`${API_BASE}/api/tasks/${task.id}/download`}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-700"
              >
                <Download className="h-4 w-4" />
                下载剧情成片 MP4
              </a>
            </>
          )}
        </div>
      </div>

      {notice && <div className="rounded-xl border border-indigo-200 bg-indigo-50 px-4 py-3 text-sm text-indigo-800">{notice}</div>}
      {task.error_message && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          错误详情：{task.error_message}
        </div>
      )}

      {/* 进度条 */}
      <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
        <div className="flex justify-between text-xs font-medium text-slate-700">
          <span>{task.progress_message}</span>
          <span>{task.progress_pct}%</span>
        </div>
        <div className="mt-2 h-2 rounded-full bg-slate-100 overflow-hidden">
          <div className="h-full bg-indigo-600 transition-all" style={{ width: `${task.progress_pct}%` }} />
        </div>
      </div>

      {/* 完成时置顶展示 9:16 剧情成片播放器 */}
      {task.output_video_url && (
        <div className="rounded-2xl border border-emerald-200 bg-emerald-50/40 p-5 shadow-sm flex flex-col md:flex-row gap-6 items-center">
          <video
            src={mediaUrl(task.output_video_url)}
            controls
            className="w-64 rounded-xl bg-black aspect-[9/16] object-contain shadow-md"
          />
          <div className="space-y-2">
            <div className="text-lg font-bold text-emerald-900">剧情成片已制作完成！</div>
            <p className="text-sm text-emerald-800">
              总时长 {task.output_duration_sec ?? "--"} 秒 · 单镜精准多角色对白同步 + 分幕情绪 BGM 人声闪避 + 角色分色安全区花字字幕
            </p>
            <a
              href={`${API_BASE}/api/tasks/${task.id}/download`}
              className="inline-flex items-center gap-2 rounded-xl bg-emerald-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-emerald-700"
            >
              <Download className="h-4 w-4" />
              下载高清 MP4 成片
            </a>
          </div>
        </div>
      )}

      {/* 卡点 A：选角定妆与声线试听（资产圣经） */}
      <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-bold text-slate-900 flex items-center gap-2">
            <Users className="h-5 w-5 text-indigo-600" />
            {isNativeFlowAudio
              ? "卡点 A · 角色定妆照与固定场景（锁脸锁景 · Flow Omni 原生自带声音）"
              : "卡点 A · 角色定妆照、专属声线与固定场景（锁脸锁景核心）"}
          </h2>
          <span className="text-xs text-slate-500">
            {isNativeFlowAudio
              ? "确认演员面容/服装与场景后放行锁帧；成片声音全部由 Google Flow omni-1.2-flash 原生直出，不使用第三方 TTS"
              : "确认演员脸型/服装/音色与场景背景后再放行批量锁帧，后续全部镜头将自动融合这些参考图"}
          </span>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          {(task.characters || []).map((ch) => {
            const voiceOptions =
              ch.voice_provider === "minimax_tts"
                ? voices.minimax_voices
                : ch.voice_provider === "gemini_tts"
                  ? voices.gemini_voices
                  : voices.edge_voices;
            return (
              <div key={ch.id} className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-3">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <span
                      className="inline-block h-3 w-3 rounded-full border border-slate-400"
                      style={{ backgroundColor: ch.subtitle_color }}
                    />
                    <span className="font-bold text-sm text-slate-900">{ch.name}</span>
                    <span className="text-[11px] text-slate-500">
                      ({ch.role_type === "narrator" ? "画外旁白" : `${ch.gender === "male" ? "男" : "女"}·${ch.age_range}`})
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={() => handleToggleReusable(ch.id, !ch.is_reusable)}
                    className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium ${
                      ch.is_reusable ? "bg-amber-100 text-amber-800" : "bg-white border border-slate-200 text-slate-500"
                    }`}
                  >
                    <Star className="h-3 w-3" />
                    {ch.is_reusable ? "已入演员库" : "收藏演员"}
                  </button>
                </div>

                {ch.role_type !== "narrator" && (
                  <div className="space-y-2">
                    <div className="h-72 w-full rounded-lg overflow-hidden bg-slate-100 border border-slate-300 flex items-center justify-center p-1">
                      {ch.portrait_url ? (
                        <a
                          href={mediaUrl(ch.portrait_url)}
                          target="_blank"
                          rel="noreferrer"
                          title="点击查看大图"
                          className="h-full w-full flex items-center justify-center"
                        >
                          <img
                            src={mediaUrl(ch.portrait_url)}
                            alt={ch.name}
                            className="max-h-full max-w-full object-contain rounded"
                          />
                        </a>
                      ) : (
                        <div className="h-full flex items-center justify-center text-xs text-slate-400">正在生成定妆照...</div>
                      )}
                    </div>
                    <div className="flex gap-1.5">
                      <input
                        value={tweaks[`char_${ch.id}`] || ""}
                        onChange={(e) => setTweaks((p) => ({ ...p, [`char_${ch.id}`]: e.target.value }))}
                        placeholder="微调外貌/服装（可选）"
                        className="flex-1 rounded-md border border-slate-300 bg-white px-2 py-1 text-xs"
                      />
                      <button
                        type="button"
                        disabled={busy === `char_${ch.id}`}
                        onClick={() => handleRedrawChar(ch.id)}
                        className="inline-flex items-center gap-1 rounded-md bg-indigo-600 px-2.5 py-1 text-xs text-white hover:bg-indigo-700 disabled:opacity-50"
                      >
                        <Wand2 className="h-3 w-3" />
                        重抽
                      </button>
                      <label className="inline-flex items-center justify-center rounded-md border border-slate-300 bg-white px-2 py-1 text-xs cursor-pointer hover:bg-slate-100" title="上传真人照片替换">
                        <Upload className="h-3.5 w-3.5 text-slate-600" />
                        <input type="file" accept="image/*" className="hidden" onChange={(e) => handleUploadChar(ch.id, e.target.files?.[0])} />
                      </label>
                    </div>
                  </div>
                )}

                {/* 声线说明（Flow Omni 原生模式不使用第三方 TTS，仅展示声线人设风格） */}
                {isNativeFlowAudio ? (
                  <div className="rounded-lg bg-emerald-50/70 border border-emerald-200 p-2.5 text-[11px] text-emerald-900">
                    <div className="font-semibold flex items-center gap-1">
                      <Volume2 className="h-3.5 w-3.5 text-emerald-600" />
                      Flow Omni 视频原生自带声音（不用第三方 TTS）
                    </div>
                    <div className="text-emerald-700 mt-0.5">
                      表演声线风格：{ch.voice_style_prompt || "自然真实情绪对白"}
                    </div>
                  </div>
                ) : (
                  <div className="rounded-lg bg-white border border-slate-200 p-2.5 space-y-2">
                    <div className="text-[11px] font-semibold text-slate-600 flex items-center gap-1">
                      <Volume2 className="h-3.5 w-3.5 text-indigo-500" />
                      专属声线（{ch.voice_style_prompt || "自然情绪"}）
                    </div>
                    <div className="flex gap-1.5">
                      <select
                        value={ch.voice_provider}
                        onChange={(e) => {
                          const vp = e.target.value as "minimax_tts" | "gemini_tts" | "edge_tts";
                          const defaultVid =
                            vp === "minimax_tts"
                              ? ch.gender === "male"
                                ? "male-qn-badao"
                                : "Chinese (Mandarin)_Crisp_Girl"
                              : vp === "gemini_tts"
                                ? ch.gender === "male"
                                  ? "Charon"
                                  : "Kore"
                                : ch.gender === "male"
                                  ? "zh-CN-YunxiNeural"
                                  : "zh-CN-XiaoxiaoNeural";
                          handleVoiceChange(ch.id, vp, defaultVid);
                        }}
                        className="rounded border border-slate-200 px-1.5 py-1 text-[11px]"
                      >
                        <option value="minimax_tts">海螺 Speech</option>
                        <option value="gemini_tts">Gemini 3.8</option>
                        <option value="edge_tts">Edge免费</option>
                      </select>
                      <select
                        value={ch.voice_id}
                        onChange={(e) => handleVoiceChange(ch.id, ch.voice_provider, e.target.value)}
                        className="flex-1 rounded border border-slate-200 px-1.5 py-1 text-[11px]"
                      >
                        {voiceOptions.map((v) => (
                          <option key={v.id} value={v.id}>
                            {v.label}
                          </option>
                        ))}
                      </select>
                    </div>
                    {ch.sample_audio_url && (
                      <audio controls src={mediaUrl(ch.sample_audio_url)} className="w-full h-8" />
                    )}
                  </div>
                )}
              </div>
            );
          })}

          {/* 固定场景定景卡 */}
          {(task.locations || []).map((loc) => (
            <div key={loc.id} className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-3">
              <div className="font-bold text-sm text-slate-900">固定场景 · {loc.name}</div>
              <div className="h-72 w-full rounded-lg overflow-hidden bg-slate-100 border border-slate-300 flex items-center justify-center p-1">
                {loc.reference_image_url ? (
                  <a
                    href={mediaUrl(loc.reference_image_url)}
                    target="_blank"
                    rel="noreferrer"
                    title="点击查看大图"
                    className="h-full w-full flex items-center justify-center"
                  >
                    <img
                      src={mediaUrl(loc.reference_image_url)}
                      alt={loc.name}
                      className="max-h-full max-w-full object-contain rounded"
                    />
                  </a>
                ) : (
                  <div className="h-full flex items-center justify-center text-xs text-slate-400">正在锁定场景图...</div>
                )}
              </div>
              <div className="flex gap-1.5">
                <input
                  value={tweaks[`loc_${loc.id}`] || ""}
                  onChange={(e) => setTweaks((p) => ({ ...p, [`loc_${loc.id}`]: e.target.value }))}
                  placeholder="微调卧室布光/风格"
                  className="flex-1 rounded-md border border-slate-300 bg-white px-2 py-1 text-xs"
                />
                <button
                  type="button"
                  disabled={busy === `loc_${loc.id}`}
                  onClick={() => handleRedrawLoc(loc.id)}
                  className="inline-flex items-center gap-1 rounded-md bg-indigo-600 px-2.5 py-1 text-xs text-white"
                >
                  <Wand2 className="h-3 w-3" />
                  重抽
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* 卡点 B：五幕剧情分镜与 Audio-First 对白时间轴 */}
      <div className="space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-bold text-slate-900">
            卡点 B · 剧情分镜时间轴（共 {task.shots.length} 镜 · Audio-First 音画精准锁定）
          </h2>
          <Link href="/bgm" className="text-xs font-medium text-indigo-600 hover:underline flex items-center gap-1">
            <Music className="h-3.5 w-3.5" />
            管理情绪 BGM 曲库 / Lyria AI 原创配乐
          </Link>
        </div>

        {task.shots.map((shot) => (
          <div key={shot.id} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-100">
              <div className="flex flex-wrap items-center gap-2">
                <span className="rounded-md bg-slate-900 px-2 py-0.5 text-xs font-bold text-white">
                  第 {shot.act_number || 1} 幕 · 镜头 {shot.shot_index}
                </span>
                <span className="font-semibold text-sm text-slate-900">{shot.scene_summary}</span>
                <span className="rounded-full bg-sky-100 px-2 py-0.5 text-[11px] font-medium text-sky-700">
                  BGM: {MOOD_LABELS[shot.bgm_mood || "warm_daily"] || shot.bgm_mood}
                </span>
              </div>

              <div className="flex items-center gap-2 text-xs">
                <span className="text-slate-500">
                  音频 {shot.shot_audio_duration_sec ?? "--"}s → 视频锁定时长{" "}
                  <strong className="text-indigo-700">{shot.duration_sec}s</strong>
                </span>
                <select
                  value={shot.render_mode}
                  onChange={(e) => handleToggleShotMode(shot.id, e.target.value as "ai_video" | "static_ken_burns")}
                  className="rounded-md border border-slate-300 bg-white px-2 py-1 text-xs"
                >
                  <option value="ai_video">Omni Flash 动态视频</option>
                  <option value="static_ken_burns">FFmpeg 省钱静镜 (¥0)</option>
                </select>
              </div>
            </div>

            {/* 本镜锁定阵容与商品控制条（透明可视化防串戏/防穿帮） */}
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="text-slate-500 font-medium">本镜锁入参考：</span>
              {(task.characters || [])
                .filter((c) => c.role_type !== "narrator")
                .map((c) => {
                  const active = (shot.character_ids_json || []).includes(c.id);
                  return (
                    <button
                      key={c.id}
                      type="button"
                      onClick={() => handleToggleShotCharacter(shot.id, shot.character_ids_json || [], c.id)}
                      className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 font-medium transition ${
                        active
                          ? "bg-indigo-600 text-white"
                          : "bg-slate-100 text-slate-500 hover:bg-slate-200"
                      }`}
                    >
                      {active ? "✓" : "+"} 演员:{c.name}
                    </button>
                  );
                })}
              <button
                type="button"
                onClick={() => handleToggleShotProduct(shot.id, !shot.include_product)}
                className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 font-medium transition ${
                  shot.include_product
                    ? "bg-rose-600 text-white"
                    : "bg-slate-100 text-slate-500 hover:bg-slate-200"
                }`}
              >
                {shot.include_product ? "✓ 已锁商品图" : "+ 锁入商品图"}
              </button>
              <span className="text-[11px] text-slate-400">
                （尾帧重抽会自动锚定本镜首帧，锁定站位/服装/房间）
              </span>
            </div>

            {/* 对白轨与试听 */}
            {(shot.dialogues || []).length > 0 && (
              <div className="space-y-2 bg-slate-50 rounded-xl p-3 border border-slate-200">
                {(shot.dialogues || []).map((dlg) => {
                  const draft = dlgDrafts[dlg.id] || { text: dlg.text, emotion_tag: dlg.emotion_tag };
                  return (
                    <div key={dlg.id} className="flex flex-wrap items-center gap-2">
                      <span className="rounded bg-indigo-100 px-2 py-1 text-xs font-bold text-indigo-800 shrink-0">
                        {dlg.speaker_name}
                      </span>
                      <input
                        value={draft.text}
                        onChange={(e) =>
                          setDlgDrafts((p) => ({ ...p, [dlg.id]: { ...draft, text: e.target.value } }))
                        }
                        className="flex-1 min-w-[200px] rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs"
                      />
                      <input
                        value={draft.emotion_tag}
                        onChange={(e) =>
                          setDlgDrafts((p) => ({ ...p, [dlg.id]: { ...draft, emotion_tag: e.target.value } }))
                        }
                        placeholder="情绪标签"
                        className="w-36 rounded-md border border-slate-300 bg-white px-2 py-1 text-xs"
                      />
                      <button
                        type="button"
                        disabled={busy === `dlg_${dlg.id}`}
                        onClick={() => handleSaveDialogue(dlg.id, dlg.text, dlg.emotion_tag)}
                        className="inline-flex items-center gap-1 rounded-md bg-slate-900 px-2.5 py-1 text-xs font-medium text-white disabled:opacity-50"
                      >
                        <Save className="h-3 w-3" />
                        {isNativeFlowAudio ? "保存台词" : "重配该句"}
                      </button>
                      {!isNativeFlowAudio && dlg.audio_url && <audio controls src={mediaUrl(dlg.audio_url)} className="h-7 w-44" />}
                    </div>
                  );
                })}
              </div>
            )}

            {/* 14 图融合首尾帧 + 片段预览 */}
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
              {(["first", ...(shot.render_mode === "ai_video" ? ["last"] : [])] as Array<"first" | "last">).map((ft) => {
                const url = ft === "first" ? shot.first_frame_url : shot.last_frame_url;
                const k = `frame_${shot.id}_${ft}`;
                return (
                  <div key={ft} className="space-y-1.5">
                    <div className="text-xs font-medium text-slate-500">{ft === "first" ? "首帧关键帧" : "尾帧关键帧"}</div>
                    <div className="h-64 w-full rounded-lg overflow-hidden bg-slate-100 border border-slate-200 flex items-center justify-center p-1">
                      {url ? (
                        <a
                          href={mediaUrl(url)}
                          target="_blank"
                          rel="noreferrer"
                          title="点击查看大图"
                          className="h-full w-full flex items-center justify-center"
                        >
                          <img src={mediaUrl(url)} alt="" className="max-h-full max-w-full object-contain rounded" />
                        </a>
                      ) : (
                        <div className="h-full flex items-center justify-center text-xs text-slate-400">待卡点 A 通过后生成</div>
                      )}
                    </div>
                    {url && (
                      <div className="flex gap-1">
                        <input
                          value={tweaks[k] || ""}
                          onChange={(e) => setTweaks((p) => ({ ...p, [k]: e.target.value }))}
                          placeholder="一句话微调此帧"
                          className="flex-1 rounded border border-slate-300 px-2 py-1 text-[11px]"
                        />
                        <button
                          type="button"
                          disabled={busy === k}
                          onClick={() => handleRedrawFrame(shot.id, ft)}
                          className="rounded bg-indigo-600 px-2 py-1 text-[11px] text-white"
                        >
                          重抽
                        </button>
                      </div>
                    )}
                  </div>
                );
              })}

              {shot.clip_video_url && (
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between text-xs font-medium text-slate-500">
                    <span>单镜视频片段</span>
                    <button
                      type="button"
                      disabled={busy === `clip_${shot.id}`}
                      onClick={async () => {
                        setBusy(`clip_${shot.id}`);
                        setNotice("");
                        try {
                          const updated = await api.regenerateDramaShotClip(task.id, shot.id);
                          setTask(updated);
                          setNotice(`已启动镜头 ${shot.shot_index} 五层刚体锁品重生成，完成后自动重新总装成片！`);
                        } catch (e) {
                          setNotice(e instanceof Error ? e.message : "单镜视频重生成启动失败");
                        } finally {
                          setBusy("");
                        }
                      }}
                      className="inline-flex items-center gap-1 rounded bg-rose-600 px-2 py-0.5 text-[11px] font-semibold text-white hover:bg-rose-700 disabled:opacity-50"
                      title="仅重生成本镜视频（含稳态锁品尾帧与 M3 实物门禁），其余合格镜头保留复用"
                    >
                      <Wand2 className="h-3 w-3" />
                      {busy === `clip_${shot.id}` ? "启动中..." : "锁品重生成此镜"}
                    </button>
                  </div>
                  <video
                    src={mediaUrl(shot.clip_video_url)}
                    controls
                    className="w-full aspect-[9/14] max-h-64 rounded-lg bg-black object-contain"
                  />
                </div>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
