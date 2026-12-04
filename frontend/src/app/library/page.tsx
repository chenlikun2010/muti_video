"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Download, Film, Sparkles } from "lucide-react";
import { api, API_BASE, mediaUrl, VideoTask, VideoTemplate } from "@/lib/api";

export default function LibraryPage() {
  const [videos, setVideos] = useState<VideoTask[]>([]);
  const [templates, setTemplates] = useState<VideoTemplate[]>([]);

  useEffect(() => {
    api.listTasks({ status: "COMPLETED" }).then(setVideos).catch(() => {});
    api.listTemplates().then(setTemplates).catch(() => {});
  }, []);

  return (
    <div className="max-w-7xl mx-auto space-y-8">
      <div className="space-y-4">
        <div>
          <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
            <Film className="h-6 w-6 text-indigo-600" />
            成片视频库
          </h1>
          <p className="text-sm text-slate-500 mt-1">所有已完成的抖音 / TikTok 带货成片，支持在线预览与下载</p>
        </div>

        {videos.length === 0 ? (
          <div className="rounded-2xl border border-slate-200 bg-white p-12 text-center text-sm text-slate-400">
            暂无已完成的成片，快去创作第一条商品短视频吧！
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-5">
            {videos.map((v) => (
              <div key={v.id} className="rounded-2xl border border-slate-200 bg-white overflow-hidden shadow-sm flex flex-col">
                <video
                  src={mediaUrl(v.output_video_url)}
                  controls
                  className="w-full aspect-[9/16] max-h-80 bg-black object-contain"
                />
                <div className="p-3.5 space-y-2 flex-1 flex flex-col justify-between">
                  <div>
                    <div className="font-semibold text-sm text-slate-900 line-clamp-1">{v.title}</div>
                    <div className="text-xs text-slate-400 mt-0.5">
                      {v.platform === "douyin" ? "抖音" : "TikTok"} · {v.output_duration_sec ?? "--"}s · $
                      {Number(v.actual_cost_usd).toFixed(3)}
                    </div>
                  </div>
                  <div className="flex gap-2 pt-1">
                    <Link
                      href={`/tasks/${v.id}`}
                      className="flex-1 text-center rounded-lg border border-slate-200 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                    >
                      查看分镜
                    </Link>
                    <a
                      href={`${API_BASE}/api/tasks/${v.id}/download`}
                      className="flex-1 inline-flex items-center justify-center gap-1 rounded-lg bg-indigo-600 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700"
                    >
                      <Download className="h-3.5 w-3.5" />
                      下载
                    </a>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="space-y-4">
        <h2 className="text-lg font-bold text-slate-900 flex items-center gap-2">
          <Sparkles className="h-5 w-5 text-amber-500" />
          内置电商爆款分镜模板库
        </h2>
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {templates.map((tpl) => (
            <div key={tpl.id} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-sm text-slate-900">{tpl.name}</span>
                <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600">
                  {tpl.platform}
                </span>
              </div>
              <p className="text-xs text-slate-500 leading-relaxed">{tpl.description}</p>
              <div className="text-[11px] text-indigo-600 pt-1">
                默认 {tpl.default_shot_count} 镜 · {tpl.default_render_strategy === "hybrid" ? "混剪省钱模式" : "全AI动态"}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
