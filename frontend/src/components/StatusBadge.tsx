const STATUS_MAP: Record<string, { label: string; cls: string }> = {
  PENDING: { label: "排队中", cls: "bg-slate-100 text-slate-700" },
  SCRIPTING: { label: "AI 拆解分镜", cls: "bg-sky-100 text-sky-700" },
  CASTING_GEN: { label: "生成演员定妆照", cls: "bg-fuchsia-100 text-fuchsia-700" },
  WAIT_CASTING: { label: "卡点A: 待审定妆", cls: "bg-orange-100 text-orange-800 ring-1 ring-orange-300" },
  KEYFRAME_GEN: { label: "配音与锁首尾帧", cls: "bg-indigo-100 text-indigo-700" },
  WAIT_REVIEW: { label: "卡点B: 待审帧放行", cls: "bg-amber-100 text-amber-800 ring-1 ring-amber-300" },
  VIDEO_GEN: { label: "生成视频片段", cls: "bg-purple-100 text-purple-700" },
  POST_PROCESS: { label: "FFmpeg 总装中", cls: "bg-cyan-100 text-cyan-700" },
  COMPLETED: { label: "已成片", cls: "bg-emerald-100 text-emerald-700" },
  FAILED: { label: "执行失败", cls: "bg-rose-100 text-rose-700" },
  CANCELLED: { label: "已结束", cls: "bg-slate-200 text-slate-600" },
  RUNNING: { label: "执行中", cls: "bg-indigo-100 text-indigo-700" },
  RENDERING: { label: "视频生成中", cls: "bg-purple-100 text-purple-700" },
  WAITING_CONFIRM: { label: "待确认", cls: "bg-amber-100 text-amber-800 ring-1 ring-amber-300" },
  PLANNED: { label: "已规划", cls: "bg-sky-100 text-sky-700" },
  PAUSED_BUDGET: { label: "预算熔断暂停", cls: "bg-rose-100 text-rose-700 ring-1 ring-rose-300" },
  PARTIAL_FAILED: { label: "部分失败", cls: "bg-amber-100 text-amber-800" },
};

export function StatusBadge({ status }: { status: string }) {
  const item = STATUS_MAP[status] || { label: status, cls: "bg-slate-100 text-slate-700" };
  return (
    <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ${item.cls}`}>
      {item.label}
    </span>
  );
}
