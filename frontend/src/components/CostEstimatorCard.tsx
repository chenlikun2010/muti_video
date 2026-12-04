"use client";

import { CostEstimate } from "@/lib/api";
import { Calculator, ShieldAlert } from "lucide-react";

export function CostEstimatorCard({
  estimate,
  requireFrameReview,
}: {
  estimate: CostEstimate | null;
  requireFrameReview: boolean;
}) {
  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
      <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
        <Calculator className="h-4 w-4 text-indigo-600" />
        实时成本预估器
      </div>

      {estimate ? (
        <>
          <div className="rounded-xl bg-gradient-to-br from-indigo-50 to-sky-50 p-4 border border-indigo-100">
            <div className="text-xs text-slate-500">
              {estimate.ai_video_seconds_per_task === 0
                ? "预估单条成本（纯图生图 · 零视频模型费用）"
                : "预估单条成本（含生图 + 生视频 + 脚本）"}
            </div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="text-3xl font-extrabold text-indigo-700">
                ¥{estimate.per_task_cny.toFixed(2)}
              </span>
              <span className="text-xs text-slate-500">(${estimate.per_task_usd.toFixed(3)} USD)</span>
            </div>
            {estimate.ai_video_seconds_per_task === 0 && (
              <div className="mt-2 inline-flex items-center rounded-full bg-emerald-100 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700">
                已省去 AI 视频生成费 · 仅付图生图成本
              </div>
            )}
            {estimate.task_count > 1 && (
              <div className="mt-2 pt-2 border-t border-indigo-100 text-xs text-slate-700 flex justify-between">
                <span>共 {estimate.task_count} 条合计</span>
                <span className="font-bold text-indigo-700">
                  ¥{estimate.total_cny.toFixed(2)} (${estimate.total_usd.toFixed(2)})
                </span>
              </div>
            )}
          </div>

          <div className="space-y-2 text-xs text-slate-600">
            <div className="flex justify-between">
              <span>计费通道</span>
              <span className="font-medium text-emerald-700">{estimate.tier_label}</span>
            </div>
            <div className="flex justify-between">
              <span>预计成片时长</span>
              <span className="font-medium text-slate-900">{estimate.total_duration_per_task} 秒</span>
            </div>
            <div className="flex justify-between">
              <span>{estimate.ai_video_seconds_per_task === 0 ? "AI 图生图介绍卡片" : "AI 首尾关键帧"}</span>
              <span>
                {estimate.images_per_task} 张 (${estimate.keyframe_cost_usd.toFixed(3)})
              </span>
            </div>
            <div className="flex justify-between">
              <span>AI 动态视频模型</span>
              {estimate.ai_video_seconds_per_task === 0 ? (
                <span className="font-semibold text-emerald-600">0 秒（¥0.00 免调用）</span>
              ) : (
                <span>
                  {estimate.ai_video_seconds_per_task} 秒 (${estimate.video_cost_usd.toFixed(3)})
                </span>
              )}
            </div>
            <div className="flex justify-between">
              <span>
                {estimate.ai_video_seconds_per_task === 0
                  ? "本地 FFmpeg 运镜转场 + 舒缓 BGM"
                  : "FFmpeg 静态运镜 + 配音 + 字幕"}
              </span>
              <span className="font-semibold text-emerald-600">
                {estimate.static_seconds_per_task} 秒（¥0 免费）
              </span>
            </div>
          </div>
        </>
      ) : (
        <div className="text-xs text-slate-400">正在计算预估费用...</div>
      )}

      {requireFrameReview && (
        <div className="flex items-start gap-2 rounded-xl bg-amber-50 p-3 text-xs text-amber-800 border border-amber-200">
          <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5 text-amber-600" />
          <div>
            <div className="font-semibold">已开启人工审帧防火墙</div>
            <p className="mt-0.5 leading-relaxed text-amber-700">
              系统将先花几毛钱锁定首尾帧，待你确认商品无变形后再放行生成视频，杜绝废片烧钱。
            </p>
          </div>
        </div>
      )}
    </div>
  );
}
