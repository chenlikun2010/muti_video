"use client";

import { useEffect, useState } from "react";
import { Download, FileSpreadsheet, PlayCircle, Upload, Archive } from "lucide-react";
import { api, API_BASE, BatchJob } from "@/lib/api";
import { StatusBadge } from "@/components/StatusBadge";

export default function BatchCenterPage() {
  const [batches, setBatches] = useState<BatchJob[]>([]);
  const [batchName, setBatchName] = useState("");
  const [platform, setPlatform] = useState("douyin");
  const [renderStrategy, setRenderStrategy] = useState("hybrid");
  const [billingTier, setBillingTier] = useState("batch");
  const [resolution, setResolution] = useState("720p");
  const [requireReview, setRequireReview] = useState(true);
  const [budgetCapUsd, setBudgetCapUsd] = useState("10");
  const [sheetFile, setSheetFile] = useState<File | null>(null);
  const [zipFile, setZipFile] = useState<File | null>(null);

  const [submitting, setSubmitting] = useState(false);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  const load = () => {
    api.listBatches().then(setBatches).catch(() => {});
  };

  useEffect(() => {
    load();
    const timer = setInterval(load, 6000);
    return () => clearInterval(timer);
  }, []);

  const handleImport = async (e: React.FormEvent) => {
    e.preventDefault();
    setMsg("");
    setErr("");
    if (!sheetFile) {
      setErr("请先选择填写好的 Excel (.xlsx) 或 CSV 批量任务表");
      return;
    }
    setSubmitting(true);
    try {
      const fd = new FormData();
      fd.append("spreadsheet", sheetFile);
      if (zipFile) fd.append("images_zip", zipFile);
      fd.append("batch_name", batchName || `批量任务_${new Date().toLocaleDateString()}`);
      fd.append("platform", platform);
      fd.append("billing_tier", billingTier);
      fd.append("resolution", resolution);
      fd.append("aspect_ratio", "9:16");
      fd.append("render_strategy", renderStrategy);
      fd.append("require_frame_review", String(requireReview));
      fd.append("budget_cap_usd", budgetCapUsd || "10");

      const created = await api.importBatch(fd);
      setMsg(`导入成功！批次 #${created.id} 共创建 ${created.total_tasks} 条视频任务，已进入 MySQL 异步队列。`);
      setSheetFile(null);
      setZipFile(null);
      load();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "导入失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleResume = async (batchId: number) => {
    try {
      await api.resumeBatch(batchId, 25);
      load();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "解除熔断失败");
    }
  };

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">批量导入与批次调度中心</h1>
          <p className="text-sm text-slate-500 mt-1">
            一次性导入 10~500 个 SKU，内置预算熔断保护与批次 ZIP 一键打包导出
          </p>
        </div>
        <a
          href={`${API_BASE}/api/batches/template`}
          className="inline-flex items-center gap-2 rounded-lg border border-indigo-200 bg-indigo-50 px-4 py-2 text-sm font-semibold text-indigo-700 hover:bg-indigo-100"
        >
          <Download className="h-4 w-4" />
          下载标准 Excel 导入模板
        </a>
      </div>

      {msg && <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">{msg}</div>}
      {err && <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">{err}</div>}

      {/* 导入表单 */}
      <form onSubmit={handleImport} className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm space-y-5">
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <label className="block text-xs font-semibold text-slate-700 mb-1.5">1. 上传 SKU 批量表格（.xlsx / .csv）*</label>
            <label className="flex items-center gap-3 rounded-xl border border-dashed border-slate-300 bg-slate-50 p-4 cursor-pointer hover:border-indigo-400">
              <FileSpreadsheet className="h-6 w-6 text-emerald-600 shrink-0" />
              <div className="text-xs">
                <div className="font-medium text-slate-800">
                  {sheetFile ? sheetFile.name : "点击选择 Excel 或 CSV 文件"}
                </div>
                <div className="text-slate-400 mt-0.5">支持同时混排抖音中文和 TikTok 英文 SKU</div>
              </div>
              <input
                type="file"
                accept=".xlsx,.xls,.csv"
                className="hidden"
                onChange={(e) => setSheetFile(e.target.files?.[0] || null)}
              />
            </label>
          </div>
          <div>
            <label className="block text-xs font-semibold text-slate-700 mb-1.5">2. 上传配套商品图片压缩包（.zip）</label>
            <label className="flex items-center gap-3 rounded-xl border border-dashed border-slate-300 bg-slate-50 p-4 cursor-pointer hover:border-indigo-400">
              <Archive className="h-6 w-6 text-indigo-600 shrink-0" />
              <div className="text-xs">
                <div className="font-medium text-slate-800">
                  {zipFile ? zipFile.name : "点击选择图片 ZIP 包（按文件名自动匹配）"}
                </div>
                <div className="text-slate-400 mt-0.5">表格 image_files 列用分号分隔多个图片文件名</div>
              </div>
              <input
                type="file"
                accept=".zip"
                className="hidden"
                onChange={(e) => setZipFile(e.target.files?.[0] || null)}
              />
            </label>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3">
          <div>
            <label className="block text-xs font-medium text-slate-600 mb-1">批次名称</label>
            <input
              value={batchName}
              onChange={(e) => setBatchName(e.target.value)}
              placeholder="如：双11女装上新50款"
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-600 mb-1">默认投放平台</label>
            <select value={platform} onChange={(e) => setPlatform(e.target.value)} className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm">
              <option value="douyin">国内抖音 (中文)</option>
              <option value="tiktok">海外 TikTok (英文)</option>
            </select>
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-600 mb-1">默认渲染档位</label>
            <select value={renderStrategy} onChange={(e) => setRenderStrategy(e.target.value)} className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm">
              <option value="hybrid">极速省钱混剪档</option>
              <option value="all_ai">全 AI 动态档</option>
            </select>
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-600 mb-1">通道 / 分辨率</label>
            <div className="flex gap-1.5">
              <select value={billingTier} onChange={(e) => setBillingTier(e.target.value)} className="w-1/2 rounded-lg border border-slate-300 bg-white px-2 py-2 text-xs">
                <option value="batch">Batch半价</option>
                <option value="standard">Standard</option>
              </select>
              <select value={resolution} onChange={(e) => setResolution(e.target.value)} className="w-1/2 rounded-lg border border-slate-300 bg-white px-2 py-2 text-xs">
                <option value="720p">720p</option>
                <option value="1080p">1080p</option>
              </select>
            </div>
          </div>
          <div>
            <label className="block text-xs font-medium text-rose-700 mb-1">预算熔断上限 (USD)</label>
            <input
              type="number"
              step="0.5"
              min="0.5"
              value={budgetCapUsd}
              onChange={(e) => setBudgetCapUsd(e.target.value)}
              className="w-full rounded-lg border border-rose-300 px-3 py-2 text-sm font-semibold text-rose-700"
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-4 pt-1">
          <label className="inline-flex items-center gap-2 text-sm text-amber-800 cursor-pointer">
            <input
              type="checkbox"
              checked={requireReview}
              onChange={(e) => setRequireReview(e.target.checked)}
              className="rounded border-slate-300 text-indigo-600"
            />
            本批次全部任务开启「人工审帧防火墙」（建议勾选，防止批量废片）
          </label>
          <button
            type="submit"
            disabled={submitting}
            className="inline-flex items-center gap-2 rounded-xl bg-indigo-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
          >
            <Upload className="h-4 w-4" />
            {submitting ? "正在解析导入..." : "立即导入并启动批量生产"}
          </button>
        </div>
      </form>

      {/* 历史批次表 */}
      <div className="rounded-2xl border border-slate-200 bg-white shadow-sm overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-100 font-semibold text-slate-900">历史批量任务</div>
        {batches.length === 0 ? (
          <div className="p-10 text-center text-sm text-slate-400">暂无批量导入记录</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-slate-50 text-xs text-slate-500">
                <tr>
                  <th className="px-5 py-3">批次名称</th>
                  <th className="px-4 py-3">进度（完成/总计）</th>
                  <th className="px-4 py-3">已花 / 预算熔断</th>
                  <th className="px-4 py-3">状态</th>
                  <th className="px-5 py-3 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {batches.map((b) => (
                  <tr key={b.id}>
                    <td className="px-5 py-3.5">
                      <div className="font-medium text-slate-900">{b.batch_name}</div>
                      <div className="text-xs text-slate-400">
                        #{b.id} · {b.platform} · {b.render_strategy === "hybrid" ? "混剪档" : "全AI档"} · {b.resolution}
                      </div>
                    </td>
                    <td className="px-4 py-3.5 text-xs">
                      <span className="font-semibold text-emerald-700">{b.completed_tasks}</span> / {b.total_tasks}
                      {b.failed_tasks > 0 && <span className="text-rose-600 ml-2">(失败 {b.failed_tasks})</span>}
                    </td>
                    <td className="px-4 py-3.5 text-xs">
                      <span className="font-semibold">${Number(b.actual_cost_usd).toFixed(3)}</span> /{" "}
                      <span className="text-slate-500">${Number(b.budget_cap_usd).toFixed(2)}</span>
                    </td>
                    <td className="px-4 py-3.5">
                      <StatusBadge status={b.status} />
                    </td>
                    <td className="px-5 py-3.5 text-right space-x-2">
                      {b.status === "PAUSED_BUDGET" && (
                        <button
                          onClick={() => handleResume(b.id)}
                          className="inline-flex items-center gap-1 rounded-lg bg-amber-500 px-3 py-1.5 text-xs font-semibold text-slate-950"
                        >
                          <PlayCircle className="h-3.5 w-3.5" />
                          提高预算并恢复
                        </button>
                      )}
                      {b.completed_tasks > 0 && (
                        <a
                          href={`${API_BASE}/api/batches/${b.id}/export-zip`}
                          className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700"
                        >
                          <Download className="h-3.5 w-3.5" />
                          打包导出 ZIP
                        </a>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
