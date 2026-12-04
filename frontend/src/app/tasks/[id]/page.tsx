"use client";

import { use, useEffect, useState } from "react";
import Link from "next/link";
import { ArrowLeft, CheckCircle2, Download, RotateCcw, Save, Sparkles } from "lucide-react";
import { api, API_BASE, mediaUrl, VideoShot, VideoTask } from "@/lib/api";
import { StatusBadge } from "@/components/StatusBadge";

export default function TaskDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const taskId = Number(id);
  const [task, setTask] = useState<VideoTask | null>(null);
  const [editing, setEditing] = useState<Record<number, Partial<VideoShot>>>({});
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);

  const load = async () => {
    try {
      const t = await api.getTask(taskId);
      setTask(t);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    load();
    const timer = setInterval(load, 4000);
    return () => clearInterval(timer);
  }, [taskId]);

  const saveShot = async (shotId: number) => {
    const patch = editing[shotId];
    if (!patch) return;
    setBusy(true);
    try {
      await api.updateShot(taskId, shotId, patch);
      setMsg("分镜修改已保存");
      await load();
    } finally {
      setBusy(false);
    }
  };

  const handleRetry = async () => {
    setBusy(true);
    try {
      await api.retryTask(taskId);
      setMsg("已触发断点重试（自动保留已有关键帧，不重复扣费）");
      await load();
    } finally {
      setBusy(false);
    }
  };

  const handleApprove = async () => {
    setBusy(true);
    try {
      await api.approveTask(taskId);
      setMsg("审核通过！正在进入视频生成与成片总装阶段。");
      await load();
    } finally {
      setBusy(false);
    }
  };

  const handleReassembleHyperFrames = async () => {
    setBusy(true);
    try {
      await api.reassembleTask(taskId, "hyperframes");
      setMsg("已提交 HyperFrames 动效重新合成（混排 AI 动态视频 + 锁品动效 + FFmpeg 质检，¥0 API 费用），请稍候约 30 秒自动刷新！");
      await load();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "重新合成失败");
    } finally {
      setBusy(false);
    }
  };

  if (!task) {
    return <div className="p-10 text-sm text-slate-400">加载任务详情中...</div>;
  }

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <Link href="/" className="rounded-lg border border-slate-200 bg-white p-2 text-slate-600 hover:bg-slate-50">
            <ArrowLeft className="h-4 w-4" />
          </Link>
          <div>
            <div className="flex items-center gap-2.5">
              <h1 className="text-xl font-bold text-slate-900">{task.title}</h1>
              <StatusBadge status={task.status} />
            </div>
            <div className="text-xs text-slate-500 mt-0.5">
              任务 #{task.id} · {task.platform === "douyin" ? "抖音" : "TikTok"} · {task.aspect_ratio} · {task.resolution} ·
              实际消耗 ${Number(task.actual_cost_usd).toFixed(4)}
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {task.status === "WAIT_REVIEW" && (
            <button
              disabled={busy}
              onClick={handleApprove}
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-700"
            >
              <CheckCircle2 className="h-4 w-4" />
              审核通过，生成视频
            </button>
          )}
          {task.status === "FAILED" && (
            <button
              disabled={busy}
              onClick={handleRetry}
              className="inline-flex items-center gap-1.5 rounded-lg bg-amber-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-amber-400"
            >
              <RotateCcw className="h-4 w-4" />
              断点重试（不重复扣费）
            </button>
          )}
          {task.status === "COMPLETED" && (
            <>
              <button
                disabled={busy}
                onClick={handleReassembleHyperFrames}
                className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-300 bg-emerald-50 px-3.5 py-2 text-sm font-semibold text-emerald-800 hover:bg-emerald-100 disabled:opacity-50"
              >
                <Sparkles className="h-4 w-4" />
                HyperFrames 重新合成 (¥0)
              </button>
              <a
                href={`${API_BASE}/api/tasks/${task.id}/download`}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-700"
              >
                <Download className="h-4 w-4" />
                下载成片 MP4
              </a>
            </>
          )}
        </div>
      </div>

      {msg && <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">{msg}</div>}
      {task.error_message && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          错误详情：{task.error_message}
        </div>
      )}

      {/* 进度条 + 成片预览 */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="lg:col-span-2 space-y-4">
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
            <div className="flex justify-between text-xs font-medium text-slate-600">
              <span>{task.progress_message}</span>
              <span>{task.progress_pct}%</span>
            </div>
            <div className="mt-2 h-2 rounded-full bg-slate-100 overflow-hidden">
              <div className="h-full bg-indigo-600 transition-all" style={{ width: `${task.progress_pct}%` }} />
            </div>
          </div>

          {(() => {
            const vc = (task.voice_config_json || {}) as Record<string, unknown>;
            const hostUrl = String(vc.host_portrait_url || "");
            if (!hostUrl) return null;
            return (
              <div className="rounded-2xl border border-rose-200 bg-rose-50/40 p-4 flex items-center gap-4">
                <img
                  src={mediaUrl(hostUrl)}
                  alt="锁定女主播定妆照"
                  className="h-24 w-16 rounded-xl object-cover border border-rose-200 shrink-0 bg-white"
                />
                <div className="space-y-1">
                  <div className="text-xs font-semibold text-rose-900">
                    女主播手持口播模式 · 已锁定唯一主播定妆照（A-Roll 绝不换脸换衣）
                  </div>
                  <div className="text-[11px] text-rose-700 leading-relaxed">
                    镜头 1 与末镜（A-Roll）严格锚定此人物形象与场景自然手持产品出镜；中间镜头（B-Roll）采用纯手部/锁品特写配合同一女声画外音，确保商品 100% 不变形。
                  </div>
                </div>
              </div>
            );
          })()}

          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-base font-semibold text-slate-900">可视化分镜表（共 {task.shots.length} 镜）</h2>
            {(() => {
              const vc = (task.voice_config_json || {}) as Record<string, unknown>;
              const isHfTask =
                (task.render_strategy === "hyperframes_ecom" || task.render_strategy === "slideshow_only") &&
                String(vc.compose_engine || "hyperframes") === "hyperframes";
              return isHfTask ? (
                <span className="rounded-full bg-emerald-50 border border-emerald-200 px-3 py-1 text-xs font-semibold text-emerald-700">
                  成片渲染引擎：HyperFrames (HTML/GSAP 动效总装) + FFmpeg 物理质检
                </span>
              ) : null;
            })()}
          </div>
          {task.shots.map((shot) => {
            const draft = { ...shot, ...(editing[shot.id] || {}) };
            const vc = (task.voice_config_json || {}) as Record<string, unknown>;
            const vp = String(vc.video_provider || "gflow_first");
            const isHfTask =
              (task.render_strategy === "hyperframes_ecom" || task.render_strategy === "slideshow_only") &&
              String(vc.compose_engine || "hyperframes") === "hyperframes";
            const aiVideoLabel = vp.startsWith("gflow")
              ? "Google Flow (Veo) AI 动态"
              : vp.startsWith("minimax")
                ? "MiniMax 海螺 AI 动态"
                : "Omni Flash AI 动态";
            const staticLabel = isHfTask ? "HyperFrames 锁品动效 (¥0 · 零变形)" : "FFmpeg 静态运镜 (¥0)";
            return (
              <div key={shot.id} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 font-semibold text-sm text-slate-900">
                    <span>镜头 {shot.shot_index} · {shot.scene_summary}</span>
                    {String(vc.presentation_mode || "") === "female_host_ugc" && (
                      shot.shot_index === 1 || shot.shot_index === task.shots.length ? (
                        <span className="rounded-full bg-rose-50 border border-rose-200 px-2 py-0.5 text-[11px] font-medium text-rose-700">
                          A-Roll 女主播手持出镜
                        </span>
                      ) : (
                        <span className="rounded-full bg-amber-50 border border-amber-200 px-2 py-0.5 text-[11px] font-medium text-amber-800">
                          B-Roll 锁品实拍特写
                        </span>
                      )
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    <select
                      value={draft.render_mode}
                      onChange={(e) =>
                        setEditing((prev) => ({
                          ...prev,
                          [shot.id]: { ...prev[shot.id], render_mode: e.target.value as "ai_video" | "static_ken_burns" },
                        }))
                      }
                      className="rounded-md border border-slate-300 bg-white px-2 py-1 text-xs"
                    >
                      <option value="ai_video">{aiVideoLabel}</option>
                      <option value="static_ken_burns">{staticLabel}</option>
                    </select>
                    <input
                      type="number"
                      min={2}
                      max={15}
                      value={draft.duration_sec}
                      onChange={(e) =>
                        setEditing((prev) => ({
                          ...prev,
                          [shot.id]: { ...prev[shot.id], duration_sec: Number(e.target.value) },
                        }))
                      }
                      className="w-16 rounded-md border border-slate-300 px-2 py-1 text-xs"
                    />
                    <span className="text-xs text-slate-400">秒</span>
                    <button
                      onClick={() => saveShot(shot.id)}
                      disabled={busy || !editing[shot.id]}
                      className="inline-flex items-center gap-1 rounded-md bg-slate-900 px-2.5 py-1 text-xs font-medium text-white disabled:opacity-40"
                    >
                      <Save className="h-3 w-3" />
                      保存
                    </button>
                  </div>
                </div>

                <div>
                  <label className="block text-xs text-slate-500 mb-1">口播与安全区字幕文案</label>
                  <input
                    value={draft.narration_text}
                    onChange={(e) =>
                      setEditing((prev) => ({
                        ...prev,
                        [shot.id]: { ...prev[shot.id], narration_text: e.target.value },
                      }))
                    }
                    className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
                  />
                </div>

                <div className="grid grid-cols-2 sm:grid-cols-3 gap-3 pt-1">
                  {shot.first_frame_url && (
                    <div>
                      <div className="text-[11px] text-slate-400 mb-1">首帧关键帧</div>
                      <img
                        src={mediaUrl(shot.first_frame_url)}
                        alt=""
                        className="w-full aspect-[9/14] object-cover rounded-lg border border-slate-200"
                      />
                    </div>
                  )}
                  {shot.last_frame_url && (
                    <div>
                      <div className="text-[11px] text-slate-400 mb-1">尾帧关键帧</div>
                      <img
                        src={mediaUrl(shot.last_frame_url)}
                        alt=""
                        className="w-full aspect-[9/14] object-cover rounded-lg border border-slate-200"
                      />
                    </div>
                  )}
                  {shot.clip_video_url && (
                    <div>
                      <div className="text-[11px] text-slate-400 mb-1">镜头片段预览</div>
                      <video
                        src={mediaUrl(shot.clip_video_url)}
                        controls
                        className="w-full aspect-[9/14] object-cover rounded-lg bg-black"
                      />
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>

        {/* 右侧：最终成片播放器 */}
        <div className="space-y-4">
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-3">
            <h2 className="text-sm font-semibold text-slate-900">最终成片预览</h2>
            {task.output_video_url ? (
              <>
                <video
                  src={mediaUrl(task.output_video_url)}
                  controls
                  className="w-full rounded-xl bg-black aspect-[9/16] max-h-[540px] object-contain"
                />
            <div className="text-xs text-slate-500 flex justify-between">
                  <span>时长：{task.output_duration_sec ?? "--"} 秒</span>
                  <span>费用：${Number(task.actual_cost_usd).toFixed(4)}</span>
                </div>
              </>
            ) : (
              <div className="aspect-[9/16] max-h-[420px] rounded-xl bg-slate-100 flex items-center justify-center text-xs text-slate-400 p-6 text-center">
                完成全部镜头与成片总装后，成片将在此处实时可播
              </div>
            )}
          </div>

          {(() => {
            const qc = (task.voice_config_json as Record<string, unknown> | undefined)?._qc_report as
              | {
                  passed?: boolean;
                  engine_used?: string;
                  duration_sec?: number;
                  integrated_lufs?: number | null;
                  black_frames_detected?: boolean;
                  freeze_detected?: boolean;
                  long_silence_detected?: boolean;
                  stream_info?: { width?: number; height?: number; fps?: number; video_codec?: string };
                  contact_sheet_url?: string | null;
                  summary_notes?: string[];
                  hyperframes?: { lint?: { passed?: boolean; error_count?: number; warning_count?: number } };
                }
              | undefined;
            if (!qc) return null;
            return (
              <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <h2 className="text-sm font-semibold text-slate-900">FFmpeg 自动化物理质检</h2>
                  <span
                    className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                      qc.passed ? "bg-emerald-100 text-emerald-700" : "bg-amber-100 text-amber-800"
                    }`}
                  >
                    {qc.passed ? "质检通过" : "存在提示"}
                  </span>
                </div>
                <div className="flex flex-wrap gap-1.5 text-[11px]">
                  <span className="rounded-md bg-indigo-50 px-2 py-0.5 font-medium text-indigo-700">
                    渲染引擎：{qc.engine_used === "hyperframes" ? "HyperFrames (HTML/GSAP)" : "FFmpeg"}
                  </span>
                  {qc.stream_info?.width ? (
                    <span className="rounded-md bg-slate-100 px-2 py-0.5 text-slate-700">
                      {qc.stream_info.width}×{qc.stream_info.height} @ {qc.stream_info.fps || 30}fps
                    </span>
                  ) : null}
                  {typeof qc.integrated_lufs === "number" ? (
                    <span className="rounded-md bg-slate-100 px-2 py-0.5 text-slate-700">
                      响度 {qc.integrated_lufs.toFixed(1)} LUFS
                    </span>
                  ) : null}
                  {qc.hyperframes?.lint ? (
                    <span className="rounded-md bg-emerald-50 px-2 py-0.5 text-emerald-700">
                      HF Lint: {qc.hyperframes.lint.passed ? "通过" : `${qc.hyperframes.lint.error_count || 0} 错`}
                    </span>
                  ) : null}
                </div>
                {qc.summary_notes && qc.summary_notes.length > 0 && (
                  <ul className="space-y-1 text-xs text-slate-600 list-disc pl-4">
                    {qc.summary_notes.map((n, i) => (
                      <li key={i}>{n}</li>
                    ))}
                  </ul>
                )}
                {qc.contact_sheet_url && (
                  <div className="pt-1 space-y-1.5">
                    <div className="text-[11px] font-medium text-slate-500">FFmpeg 抽帧总览接触表（Contact Sheet）</div>
                    <a href={mediaUrl(qc.contact_sheet_url)} target="_blank" rel="noreferrer">
                      <img
                        src={mediaUrl(qc.contact_sheet_url)}
                        alt="FFmpeg QC Contact Sheet"
                        className="w-full rounded-xl border border-slate-200 hover:opacity-95 transition"
                      />
                    </a>
                  </div>
                )}
              </div>
            );
          })()}
        </div>
      </div>
    </div>
  );
}
