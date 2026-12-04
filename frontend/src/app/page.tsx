"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import {
  ArrowRight,
  Bot,
  Clapperboard,
  Coins,
  Film,
  Images,
  PlusSquare,
  RefreshCw,
  Scissors,
  ShieldCheck,
  TrendingDown,
} from "lucide-react";
import { AgentRun, api, DashboardSummary, mediaUrl, VideoTask } from "@/lib/api";
import { StatusBadge } from "@/components/StatusBadge";

type WorkbenchType = "smart_edit" | "slideshow" | "single_ecom" | "drama_story" | "agent_skill";

const WORKBENCH_META: Record<
  WorkbenchType,
  { label: string; shortLabel: string; badgeCls: string; icon: typeof Images }
> = {
  smart_edit: {
    label: "素材智能剪辑工坊",
    shortLabel: "智能剪辑",
    badgeCls: "bg-cyan-50 text-cyan-800 border-cyan-200",
    icon: Scissors,
  },
  slideshow: {
    label: "图文视频工坊",
    shortLabel: "图文视频",
    badgeCls: "bg-teal-50 text-teal-700 border-teal-200",
    icon: Images,
  },
  single_ecom: {
    label: "单品视频创作工作台",
    shortLabel: "单品视频",
    badgeCls: "bg-indigo-50 text-indigo-700 border-indigo-200",
    icon: PlusSquare,
  },
  drama_story: {
    label: "产品剧情短剧创作台",
    shortLabel: "剧情短剧",
    badgeCls: "bg-fuchsia-50 text-fuchsia-700 border-fuchsia-200",
    icon: Clapperboard,
  },
  agent_skill: {
    label: "AI 视频 Skill 对话 Agent",
    shortLabel: "Skill Agent",
    badgeCls: "bg-amber-50 text-amber-800 border-amber-200",
    icon: Bot,
  },
};

function resolveTaskWorkbench(t: VideoTask): WorkbenchType {
  if (t.source_workbench && t.source_workbench in WORKBENCH_META) {
    return t.source_workbench;
  }
  if (t.agent_run_id) return "agent_skill";
  if (t.task_mode === "smart_edit" || t.render_strategy === "smart_edit") return "smart_edit";
  if (t.render_strategy === "slideshow_only") return "slideshow";
  if (t.task_mode === "drama_story") return "drama_story";
  return "single_ecom";
}

function strategyLabel(strategy: string): string {
  if (strategy === "smart_edit") return "Claude 规范智能精剪";
  if (strategy === "slideshow_only") return "图文轮播 · ¥0 视频费";
  if (strategy === "hyperframes_ecom") return "HyperFrames 100% 锁品动效";
  if (strategy === "hybrid") return "极速省钱混剪档";
  return "全 AI 动态档";
}

interface UnifiedRow {
  key: string;
  workbench: WorkbenchType;
  createdAt: string;
  kind: "task" | "agent_run";
  task?: VideoTask;
  agentRun?: AgentRun;
}

export default function DashboardPage() {
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [tasks, setTasks] = useState<VideoTask[]>([]);
  const [agentRuns, setAgentRuns] = useState<AgentRun[]>([]);
  const [workbenchFilter, setWorkbenchFilter] = useState<"all" | WorkbenchType>("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const loadAll = async () => {
    try {
      const [s, t, runs] = await Promise.all([
        api.getDashboard(),
        api.listTasks(),
        api.listAgentRuns().catch(() => [] as AgentRun[]),
      ]);
      setSummary(s);
      setTasks(t);
      setAgentRuns(runs);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "无法连接后端服务，请确认 FastAPI (8000) 已启动");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAll();
    const timer = setInterval(loadAll, 5000);
    return () => clearInterval(timer);
  }, []);

  // 合并 VideoTask 与尚未挂载 VideoTask 的独立 Skill Agent 会话，确保四大工作台任务全部可见且不重复
  const unifiedRows = useMemo<UnifiedRow[]>(() => {
    const linkedRunIds = new Set<number>();
    const linkedTaskIds = new Set<number>();
    const rows: UnifiedRow[] = [];

    for (const t of tasks) {
      if (t.agent_run_id) linkedRunIds.add(t.agent_run_id);
      linkedTaskIds.add(t.id);
      rows.push({
        key: `task-${t.id}`,
        workbench: resolveTaskWorkbench(t),
        createdAt: t.created_at || "",
        kind: "task",
        task: t,
      });
    }

    for (const run of agentRuns) {
      if (linkedRunIds.has(run.id)) continue;
      if (run.task_id && linkedTaskIds.has(run.task_id)) continue;
      rows.push({
        key: `agent-${run.id}`,
        workbench: "agent_skill",
        createdAt: run.created_at || "",
        kind: "agent_run",
        agentRun: run,
      });
    }

    rows.sort((a, b) => (b.createdAt || "").localeCompare(a.createdAt || ""));
    return rows;
  }, [tasks, agentRuns]);

  const counts = useMemo(() => {
    const c: Record<"all" | WorkbenchType, number> = {
      all: unifiedRows.length,
      smart_edit: 0,
      slideshow: 0,
      single_ecom: 0,
      drama_story: 0,
      agent_skill: 0,
    };
    for (const r of unifiedRows) {
      c[r.workbench] += 1;
    }
    return c;
  }, [unifiedRows]);

  const visibleRows = useMemo(
    () => (workbenchFilter === "all" ? unifiedRows : unifiedRows.filter((r) => r.workbench === workbenchFilter)),
    [unifiedRows, workbenchFilter]
  );

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">电商 AI 视频生产总览</h1>
          <p className="text-sm text-slate-500 mt-1">
            CLIProxy 优先剧本与多图锁品 + HyperFrames 零变形动效渲染 + Google Flow / MiniMax + FFmpeg 全自动物理质检
          </p>
        </div>
        <div className="flex items-center gap-2.5">
          <button
            onClick={loadAll}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className="h-4 w-4" />
            刷新
          </button>
          <Link
            href="/create"
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-700 shadow-sm"
          >
            <PlusSquare className="h-4 w-4" />
            新建单品视频
          </Link>
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {error}
        </div>
      )}

      {/* 费用与状态 KPI */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span>今日消耗成本</span>
            <Coins className="h-4 w-4 text-indigo-500" />
          </div>
          <div className="mt-2 text-2xl font-bold text-slate-900">
            ¥{(summary?.today_cost_cny ?? 0).toFixed(2)}
          </div>
          <div className="mt-1 text-xs text-slate-400">
            本月累计 ¥{(summary?.month_cost_cny ?? 0).toFixed(2)} (${(summary?.month_cost_usd ?? 0).toFixed(2)})
          </div>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span>单条平均成本</span>
            <TrendingDown className="h-4 w-4 text-emerald-500" />
          </div>
          <div className="mt-2 text-2xl font-bold text-emerald-700">
            ¥{(summary?.avg_cost_cny ?? 0).toFixed(2)}
          </div>
          <div className="mt-1 text-xs text-slate-400">HyperFrames 锁品 / 图文模式 ¥0 视频模型费</div>
        </div>

        <div className="rounded-2xl border border-amber-200 bg-amber-50/50 p-5 shadow-sm">
          <div className="flex items-center justify-between text-xs text-amber-800">
            <span>待人工审帧（成本防火墙）</span>
            <ShieldCheck className="h-4 w-4 text-amber-600" />
          </div>
          <div className="mt-2 flex items-baseline justify-between">
            <span className="text-2xl font-bold text-amber-900">
              {summary?.waiting_review_tasks ?? 0}
            </span>
            <Link href="/review" className="text-xs font-semibold text-amber-700 hover:underline flex items-center gap-0.5">
              去审片 <ArrowRight className="h-3 w-3" />
            </Link>
          </div>
          <div className="mt-1 text-xs text-amber-700/80">先核对商品外观，再放行渲染</div>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span>累计成片 / 进行中</span>
            <Film className="h-4 w-4 text-sky-500" />
          </div>
          <div className="mt-2 text-2xl font-bold text-slate-900">
            {summary?.completed_tasks ?? 0}
            <span className="text-sm font-normal text-slate-400 ml-2">
              / 进行中 {summary?.running_tasks ?? 0}
            </span>
          </div>
          <div className="mt-1 text-xs text-slate-400">
            总任务 {unifiedRows.length} · 失败 {summary?.failed_tasks ?? 0}
          </div>
        </div>
      </div>

      {/* 五大创作工作台快捷入口 */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-4">
        <Link
          href="/smart-edit"
          className="group rounded-2xl border border-cyan-200/90 bg-white p-4 hover:border-cyan-400 hover:shadow-md transition"
        >
          <div className="font-semibold text-sm text-slate-900 flex items-center justify-between">
            <span className="flex items-center gap-1.5">
              <Scissors className="h-4 w-4 text-cyan-600" />
              素材智能剪辑工坊
            </span>
            <ArrowRight className="h-4 w-4 text-slate-400 group-hover:text-cyan-600 transition" />
          </div>
          <p className="mt-1.5 text-xs text-slate-500 leading-relaxed">
            导入实拍/口播视频 + 产品描述 → 生成剪辑脚本与 EDL，去气口精剪导出成片。
          </p>
        </Link>
        <Link
          href="/create"
          className="group rounded-2xl border border-indigo-200/80 bg-white p-4 hover:border-indigo-400 hover:shadow-md transition"
        >
          <div className="font-semibold text-sm text-slate-900 flex items-center justify-between">
            <span className="flex items-center gap-1.5">
              <PlusSquare className="h-4 w-4 text-indigo-600" />
              单品视频创作工作台
            </span>
            <ArrowRight className="h-4 w-4 text-slate-400 group-hover:text-indigo-600 transition" />
          </div>
          <p className="mt-1.5 text-xs text-slate-500 leading-relaxed">
            默认 HyperFrames 100% 锁品动效 + 口播配音 + FFmpeg 质检，杜绝产品变形。
          </p>
        </Link>
        <Link
          href="/slideshow"
          className="group rounded-2xl border border-teal-200/80 bg-white p-4 hover:border-teal-400 hover:shadow-md transition"
        >
          <div className="font-semibold text-sm text-slate-900 flex items-center justify-between">
            <span className="flex items-center gap-1.5">
              <Images className="h-4 w-4 text-teal-600" />
              图文视频工坊
            </span>
            <ArrowRight className="h-4 w-4 text-slate-400 group-hover:text-teal-600 transition" />
          </div>
          <p className="mt-1.5 text-xs text-slate-500 leading-relaxed">
            CLIProxy 图生图 + 舒缓免费 BGM + 可选 MiniMax/谷歌配音，零视频模型成本。
          </p>
        </Link>
        <Link
          href="/drama"
          className="group rounded-2xl border border-fuchsia-200/80 bg-white p-4 hover:border-fuchsia-400 hover:shadow-md transition"
        >
          <div className="font-semibold text-sm text-slate-900 flex items-center justify-between">
            <span className="flex items-center gap-1.5">
              <Clapperboard className="h-4 w-4 text-fuchsia-600" />
              产品剧情短剧创作台
            </span>
            <ArrowRight className="h-4 w-4 text-slate-400 group-hover:text-fuchsia-600 transition" />
          </div>
          <p className="mt-1.5 text-xs text-slate-500 leading-relaxed">
            两段式定妆锁脸 + 多角色反差配音 + 15 秒控本反转微短剧，支持 Google Flow。
          </p>
        </Link>
        <Link
          href="/agent"
          className="group rounded-2xl border border-amber-200/80 bg-white p-4 hover:border-amber-400 hover:shadow-md transition"
        >
          <div className="font-semibold text-sm text-slate-900 flex items-center justify-between">
            <span className="flex items-center gap-1.5">
              <Bot className="h-4 w-4 text-amber-600" />
              AI 视频 Skill 对话 Agent
            </span>
            <ArrowRight className="h-4 w-4 text-slate-400 group-hover:text-amber-600 transition" />
          </div>
          <p className="mt-1.5 text-xs text-slate-500 leading-relaxed">
            一句话对话驱动导演 Skill，自动策划、定妆、F0 声线核验与剪辑交付报告。
          </p>
        </Link>
      </div>

      {/* 最新任务队列（按工作台类型清晰区分 + 一键筛选） */}
      <div className="rounded-2xl border border-slate-200 bg-white shadow-sm overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-4 border-b border-slate-100">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-semibold text-slate-900 mr-2">实时生产队列</h2>
            {(
              [
                { id: "all", label: "全部任务" },
                { id: "smart_edit", label: "智能视频剪辑" },
                { id: "slideshow", label: "图文视频工坊" },
                { id: "single_ecom", label: "单品视频创作" },
                { id: "drama_story", label: "产品剧情短剧" },
                { id: "agent_skill", label: "Skill 对话 Agent" },
              ] as const
            ).map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setWorkbenchFilter(tab.id)}
                className={`rounded-full px-3 py-1 text-xs font-medium transition ${
                  workbenchFilter === tab.id
                    ? "bg-slate-900 text-white"
                    : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                }`}
              >
                {tab.label} ({counts[tab.id]})
              </button>
            ))}
          </div>
          <span className="text-xs text-slate-400">每 5 秒自动同步 MySQL 任务状态</span>
        </div>

        {loading ? (
          <div className="p-10 text-center text-sm text-slate-400">加载任务列表中...</div>
        ) : visibleRows.length === 0 ? (
          <div className="p-12 text-center text-sm text-slate-500">
            当前分类下暂无任务，点击上方对应工作台卡片即可快速开始创作！
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-slate-50 text-xs text-slate-500">
                <tr>
                  <th className="px-5 py-3">商品 / 任务</th>
                  <th className="px-4 py-3">任务来源工作台</th>
                  <th className="px-4 py-3">平台与渲染档位</th>
                  <th className="px-4 py-3">状态与进度</th>
                  <th className="px-4 py-3">实际 / 预估费用</th>
                  <th className="px-5 py-3 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {visibleRows.map((row) => {
                  const meta = WORKBENCH_META[row.workbench];
                  const WIcon = meta.icon;

                  if (row.kind === "agent_run" && row.agentRun) {
                    const run = row.agentRun;
                    const qaOk = run.qa_report_json?.ok;
                    return (
                      <tr key={row.key} className="hover:bg-slate-50/70">
                        <td className="px-5 py-3.5">
                          <div className="flex items-center gap-3">
                            <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg bg-amber-50 border border-amber-200 text-amber-600">
                              <Bot className="h-5 w-5" />
                            </div>
                            <div className="min-w-0">
                              <div className="font-medium text-slate-900 max-w-xs truncate">
                                {run.user_prompt || `Skill 会话 #${run.id}`}
                              </div>
                              <div className="text-xs text-slate-400">
                                Agent 会话 #{run.id} · Skill: {run.selected_skill}
                              </div>
                            </div>
                          </div>
                        </td>
                        <td className="px-4 py-3.5">
                          <span
                            className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs font-semibold ${meta.badgeCls}`}
                          >
                            <WIcon className="h-3.5 w-3.5" />
                            {meta.label}
                          </span>
                        </td>
                        <td className="px-4 py-3.5 text-xs text-slate-600">
                          <div className="font-medium">对话式 Skill 流水线</div>
                          <div className="text-slate-400 mt-0.5">阶段：{run.current_stage || run.status}</div>
                        </td>
                        <td className="px-4 py-3.5">
                          <div className="flex items-center gap-2">
                            <StatusBadge status={run.status} />
                            {qaOk && (
                              <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                                QA 通过
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="px-4 py-3.5 text-xs text-slate-400">见 Agent 报告</td>
                        <td className="px-5 py-3.5 text-right">
                          <Link
                            href="/agent"
                            className="inline-flex rounded-lg border border-amber-200 bg-amber-50 px-3 py-1.5 text-xs font-semibold text-amber-800 hover:bg-amber-100"
                          >
                            打开 Skill 对话台
                          </Link>
                        </td>
                      </tr>
                    );
                  }

                  const t = row.task!;
                  const qc = (t.voice_config_json as Record<string, unknown> | undefined)?._qc_report as
                    | { passed?: boolean; engine_used?: string }
                    | undefined;
                  return (
                    <tr key={row.key} className="hover:bg-slate-50/70">
                      <td className="px-5 py-3.5">
                        <div className="flex items-center gap-3">
                          {t.product_main_image_url ? (
                            <img
                              src={mediaUrl(t.product_main_image_url)}
                              alt={t.product_name}
                              className="h-11 w-11 rounded-lg object-cover border border-slate-200 shrink-0"
                            />
                          ) : (
                            <div className="h-11 w-11 rounded-lg bg-slate-100 shrink-0" />
                          )}
                          <div>
                            <div className="font-medium text-slate-900">{t.title || t.product_name}</div>
                            <div className="text-xs text-slate-400">
                              任务 #{t.id} · SKU: {t.product_sku}
                            </div>
                          </div>
                        </div>
                      </td>
                      <td className="px-4 py-3.5">
                        <span
                          className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs font-semibold ${meta.badgeCls}`}
                        >
                          <WIcon className="h-3.5 w-3.5" />
                          {meta.shortLabel}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 text-xs text-slate-600">
                        <div className="font-medium">
                          {t.platform === "douyin" ? "抖音 (中文)" : "TikTok (英文)"} · {t.aspect_ratio} · {t.resolution}
                        </div>
                        <div className="text-slate-400 mt-0.5 flex items-center gap-1.5 flex-wrap">
                          <span>{strategyLabel(t.render_strategy)}</span>
                          {qc?.engine_used === "hyperframes" && (
                            <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
                              HF + FFmpeg 质检{qc.passed ? "✓" : ""}
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="px-4 py-3.5">
                        <div className="flex items-center gap-2">
                          <StatusBadge status={t.status} />
                          <span className="text-xs text-slate-500">{t.progress_pct}%</span>
                        </div>
                        <div className="mt-1.5 w-44 h-1.5 rounded-full bg-slate-100 overflow-hidden">
                          <div
                            className="h-full bg-indigo-600 transition-all"
                            style={{ width: `${t.progress_pct}%` }}
                          />
                        </div>
                        <div className="text-[11px] text-slate-400 mt-1 max-w-xs truncate">
                          {t.progress_message}
                        </div>
                      </td>
                      <td className="px-4 py-3.5 text-xs">
                        <div className="font-semibold text-slate-800">
                          ¥{(Number(t.actual_cost_usd) * (summary?.usd_to_cny_rate || 7.2)).toFixed(2)}
                        </div>
                        <div className="text-slate-400">
                          预估 ¥{(Number(t.estimated_cost_usd) * (summary?.usd_to_cny_rate || 7.2)).toFixed(2)}
                        </div>
                      </td>
                      <td className="px-5 py-3.5 text-right space-x-2 whitespace-nowrap">
                        {t.status === "WAIT_CASTING" && (
                          <Link
                            href={`/drama/${t.id}`}
                            className="inline-flex rounded-lg bg-orange-500 px-3 py-1.5 text-xs font-semibold text-white hover:bg-orange-600"
                          >
                            审定妆(卡点A)
                          </Link>
                        )}
                        {t.status === "WAIT_REVIEW" && (
                          <Link
                            href={t.task_mode === "drama_story" ? `/drama/${t.id}` : "/review"}
                            className="inline-flex rounded-lg bg-amber-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-amber-400"
                          >
                            审帧放行
                          </Link>
                        )}
                        <Link
                          href={
                            row.workbench === "agent_skill"
                              ? "/agent"
                              : row.workbench === "smart_edit"
                                ? `/smart-edit?job=${String((t.voice_config_json as Record<string, unknown> | undefined)?.smart_edit_job_id || "")}`
                                : t.task_mode === "drama_story"
                                  ? `/drama/${t.id}`
                                  : `/tasks/${t.id}`
                          }
                          className="inline-flex rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                        >
                          {row.workbench === "agent_skill"
                            ? "Skill 对话台"
                            : row.workbench === "smart_edit"
                              ? "剪辑工程台"
                              : t.task_mode === "drama_story"
                                ? "剧情导演台"
                                : "分镜 / 详情"}
                        </Link>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
