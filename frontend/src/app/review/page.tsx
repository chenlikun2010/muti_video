"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { CheckCheck, RefreshCw, ShieldCheck, Upload, Wand2 } from "lucide-react";
import { api, mediaUrl, VideoTask } from "@/lib/api";

export default function ReviewWallPage() {
  const [tasks, setTasks] = useState<VideoTask[]>([]);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [instructions, setInstructions] = useState<Record<string, string>>({});
  const [busyKey, setBusyKey] = useState("");
  const [notice, setNotice] = useState("");

  const load = async () => {
    try {
      const list = await api.listTasks({ status: "WAIT_REVIEW" });
      setTasks(list);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    load();
  }, []);

  const toggleSelect = (id: number) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const handleRedraw = async (taskId: number, shotId: number, frameType: "first" | "last") => {
    const key = `${shotId}_${frameType}`;
    setBusyKey(key);
    setNotice("");
    try {
      await api.redrawShot(taskId, shotId, frameType, instructions[key] || "");
      setNotice("单帧微调重抽成功！仅消耗 1 张关键帧费用。");
      await load();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "重抽失败");
    } finally {
      setBusyKey("");
    }
  };

  const handleReplaceLocal = async (
    taskId: number,
    shotId: number,
    frameType: "first" | "last",
    file: File | undefined
  ) => {
    if (!file) return;
    const key = `${shotId}_${frameType}`;
    setBusyKey(key);
    try {
      await api.replaceShotFrame(taskId, shotId, frameType, file);
      setNotice("已替换为本地实拍图（¥0 费用）。");
      await load();
    } finally {
      setBusyKey("");
    }
  };

  const handleApproveOne = async (taskId: number) => {
    setBusyKey(`approve_${taskId}`);
    try {
      await api.approveTask(taskId);
      setNotice(`任务 #${taskId} 已审核通过，正在进入 Omni Flash & FFmpeg 成片渲染！`);
      setSelectedIds((prev) => prev.filter((x) => x !== taskId));
      await load();
    } finally {
      setBusyKey("");
    }
  };

  const handleBatchApprove = async () => {
    if (selectedIds.length === 0) return;
    setBusyKey("batch_approve");
    try {
      const res = await api.batchApprove(selectedIds);
      setNotice(`已批量放行 ${res.approved_count} 条任务生成视频！`);
      setSelectedIds([]);
      await load();
    } finally {
      setBusyKey("");
    }
  };

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
            <ShieldCheck className="h-6 w-6 text-amber-500" />
            人工审帧防火墙工作台
          </h1>
          <p className="text-sm text-slate-500 mt-1">
            先核对首尾关键帧里的商品外观、Logo 和构图；不满意只花几毛钱重抽单帧，确认无误再放行生成视频
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          <button
            onClick={load}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-sm text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className="h-4 w-4" />
            刷新待审列表
          </button>
          <button
            disabled={selectedIds.length === 0 || busyKey === "batch_approve"}
            onClick={handleBatchApprove}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-700 disabled:opacity-40"
          >
            <CheckCheck className="h-4 w-4" />
            一键批量放行（已选 {selectedIds.length}）
          </button>
        </div>
      </div>

      {notice && (
        <div className="rounded-xl border border-indigo-200 bg-indigo-50 px-4 py-3 text-sm text-indigo-800">
          {notice}
        </div>
      )}

      {tasks.length === 0 ? (
        <div className="rounded-2xl border border-slate-200 bg-white p-14 text-center space-y-2">
          <div className="text-base font-semibold text-slate-700">当前没有待审帧任务</div>
          <p className="text-sm text-slate-400">
            新建任务完成 Step 2 首尾关键帧锁定后会自动出现在这里，等待你一键确认放行。
          </p>
        </div>
      ) : (
        <div className="space-y-6">
          {tasks.map((task) => (
            <div key={task.id} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-slate-100">
                <label className="flex items-center gap-3 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={selectedIds.includes(task.id)}
                    onChange={() => toggleSelect(task.id)}
                    className="h-4 w-4 rounded border-slate-300 text-indigo-600"
                  />
                  {task.product_main_image_url && (
                    <img
                      src={mediaUrl(task.product_main_image_url)}
                      alt=""
                      className="h-12 w-12 rounded-lg object-cover border border-slate-200"
                    />
                  )}
                  <div>
                    <div className="font-semibold text-slate-900">
                      {task.title}{" "}
                      <span className="text-xs font-normal text-slate-400">
                        (#{task.id} · {task.platform === "douyin" ? "抖音" : "TikTok"} · {task.aspect_ratio})
                      </span>
                    </div>
                    <div className="text-xs text-slate-500">
                      当前已消耗 ${Number(task.actual_cost_usd).toFixed(3)} · 共 {task.shots.length} 个分镜
                    </div>
                  </div>
                </label>

                <div className="flex items-center gap-2">
                  <Link
                    href={`/tasks/${task.id}`}
                    className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    编辑分镜台词
                  </Link>
                  <button
                    disabled={busyKey === `approve_${task.id}`}
                    onClick={() => handleApproveOne(task.id)}
                    className="rounded-lg bg-emerald-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                  >
                    审核通过，立即生成视频
                  </button>
                </div>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                {task.shots.map((shot) => (
                  <div key={shot.id} className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5 space-y-3">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-semibold text-slate-800">
                        镜头 {shot.shot_index} ({shot.duration_sec}s)
                      </span>
                      <span
                        className={`rounded-full px-2 py-0.5 font-medium ${
                          shot.render_mode === "ai_video"
                            ? "bg-purple-100 text-purple-700"
                            : "bg-emerald-100 text-emerald-700"
                        }`}
                      >
                        {shot.render_mode === "ai_video" ? "Omni Flash AI动态" : "FFmpeg 省钱运镜"}
                      </span>
                    </div>

                    <div className="text-xs text-slate-600 bg-white rounded-lg p-2 border border-slate-200">
                      口播：{shot.narration_text || "（无台词）"}
                    </div>

                    <div className={`grid gap-2 ${shot.render_mode === "ai_video" ? "grid-cols-2" : "grid-cols-1"}`}>
                      {(["first", ...(shot.render_mode === "ai_video" ? ["last"] : [])] as Array<"first" | "last">).map(
                        (ft) => {
                          const url = ft === "first" ? shot.first_frame_url : shot.last_frame_url;
                          const k = `${shot.id}_${ft}`;
                          return (
                            <div key={ft} className="space-y-1.5">
                              <div className="text-[11px] font-medium text-slate-500">
                                {ft === "first" ? "首帧（锚点）" : "尾帧（锚点）"}
                              </div>
                              <div className="aspect-[9/14] rounded-lg overflow-hidden bg-slate-200 border border-slate-300">
                                {url ? (
                                  <img src={mediaUrl(url)} alt="" className="h-full w-full object-cover" />
                                ) : (
                                  <div className="h-full flex items-center justify-center text-xs text-slate-400">未生成</div>
                                )}
                              </div>
                              <input
                                value={instructions[k] || ""}
                                onChange={(e) => setInstructions((prev) => ({ ...prev, [k]: e.target.value }))}
                                placeholder="微调意见（可选）"
                                className="w-full rounded-md border border-slate-300 bg-white px-2 py-1 text-[11px]"
                              />
                              <div className="flex gap-1">
                                <button
                                  type="button"
                                  disabled={busyKey === k}
                                  onClick={() => handleRedraw(task.id, shot.id, ft)}
                                  className="flex-1 inline-flex items-center justify-center gap-1 rounded-md bg-indigo-600 px-2 py-1 text-[11px] font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
                                >
                                  <Wand2 className="h-3 w-3" />
                                  {busyKey === k ? "重抽中" : "微调重抽"}
                                </button>
                                <label className="inline-flex items-center justify-center rounded-md border border-slate-300 bg-white px-2 py-1 text-[11px] text-slate-700 cursor-pointer hover:bg-slate-100" title="上传本地实拍图替换">
                                  <Upload className="h-3 w-3" />
                                  <input
                                    type="file"
                                    accept="image/*"
                                    className="hidden"
                                    onChange={(e) => handleReplaceLocal(task.id, shot.id, ft, e.target.files?.[0])}
                                  />
                                </label>
                              </div>
                            </div>
                          );
                        }
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
