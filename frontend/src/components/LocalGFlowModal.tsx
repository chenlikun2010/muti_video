"use client";

import { useEffect, useState } from "react";
import {
  CheckCircle2,
  Copy,
  KeyRound,
  Laptop,
  Loader2,
  LogIn,
  LogOut,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Terminal,
  X,
} from "lucide-react";
import {
  api,
  EdgeGFlowStatusResponse,
  EdgePairCodeResponse,
} from "@/lib/api";

interface LocalGFlowModalProps {
  open: boolean;
  onClose: () => void;
  clientId?: number | null;
  onStatusChange?: (status: EdgeGFlowStatusResponse) => void;
}

export function LocalGFlowModal({
  open,
  onClose,
  clientId = null,
  onStatusChange,
}: LocalGFlowModalProps) {
  const [status, setStatus] = useState<EdgeGFlowStatusResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [actionLoading, setActionLoading] = useState<string>("");
  const [profileInput, setProfileInput] = useState("");
  const [pairInfo, setPairInfo] = useState<EdgePairCodeResponse | null>(null);
  const [copiedKey, setCopiedKey] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const loadStatus = async (opts?: { refresh?: boolean; includeCredits?: boolean }) => {
    setLoading(true);
    setError("");
    try {
      const res = await api.getEdgeGFlowStatus({
        client_id: clientId,
        refresh: opts?.refresh ?? false,
        include_credits: opts?.includeCredits ?? false,
      });
      setStatus(res);
      onStatusChange?.(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "获取本地 Google Flow 状态失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!open) return;
    setNotice("");
    setError("");
    loadStatus({ refresh: true, includeCredits: false });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, clientId]);

  if (!open) return null;

  const copyText = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      setTimeout(() => setCopiedKey(""), 2000);
    } catch {
      setError("复制失败，请手动选中复制");
    }
  };

  const handleGeneratePairCode = async () => {
    setActionLoading("pair");
    setError("");
    setNotice("");
    try {
      const res = await api.createEdgePairCode({ client_id: clientId });
      setPairInfo(res);
      setNotice(`已为「${res.client_name}」生成 6 位配对码，5 分钟内有效。`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成配对码失败");
    } finally {
      setActionLoading("");
    }
  };

  const handleTriggerLogin = async () => {
    setActionLoading("login");
    setError("");
    setNotice("正在您的本机唤起 Chrome 浏览器，请在弹出窗口中完成 Google 账号登录（最长等待 3 分钟）...");
    try {
      const res = await api.triggerEdgeGFlowLogin({
        client_id: clientId,
        machine_id: status?.active_machine_id || undefined,
        profile: profileInput.trim() || undefined,
        browser: "chrome",
      });
      if (res.login_ok === false && res.error) {
        setError(res.error);
        setNotice("");
      } else {
        setProfileInput("");
        setNotice(res.message || "本地 Google Flow 登录成功，后续视频生成将自动使用您的本地额度！");
      }
      await loadStatus({ refresh: true, includeCredits: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "唤起本机 Google Flow 登录失败");
      setNotice("");
    } finally {
      setActionLoading("");
    }
  };

  const handleRenew = async () => {
    setActionLoading("renew");
    setError("");
    setNotice("");
    try {
      const res = await api.renewEdgeGFlowAuth({
        client_id: clientId,
        machine_id: status?.active_machine_id || undefined,
      });
      setNotice(res.renew_ok ? "已无头刷新本地 Google Flow 会话 Cookie（零积分消耗）。" : (res.message || "会话刷新完成，请检查状态。"));
      await loadStatus({ refresh: true, includeCredits: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "刷新会话失败");
    } finally {
      setActionLoading("");
    }
  };

  const handleSwitchProfile = async (profileName: string) => {
    setActionLoading(`use:${profileName}`);
    setError("");
    setNotice("");
    try {
      await api.useEdgeGFlowProfile({
        client_id: clientId,
        machine_id: status?.active_machine_id || undefined,
        profile: profileName,
      });
      setNotice(`已切换默认 Google Flow 账号为：${profileName}`);
      await loadStatus({ refresh: true, includeCredits: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "切换账号失败");
    } finally {
      setActionLoading("");
    }
  };

  const handleLogoutProfile = async (profileName: string) => {
    setActionLoading(`logout:${profileName}`);
    setError("");
    setNotice("");
    try {
      await api.logoutEdgeGFlowProfile({
        client_id: clientId,
        machine_id: status?.active_machine_id || undefined,
        profile: profileName,
      });
      setNotice(`已退出本地账号会话：${profileName}`);
      await loadStatus({ refresh: true, includeCredits: false });
    } catch (err) {
      setError(err instanceof Error ? err.message : "退出账号失败");
    } finally {
      setActionLoading("");
    }
  };

  const isOnline = Boolean(status?.online);
  const isAuthOk = Boolean(status?.online && status?.auth_ok);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/70 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="本地 Google Flow 登录与连接管理"
    >
      <div className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-2xl border border-slate-200 bg-white shadow-2xl">
        {/* 顶栏 */}
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-indigo-50 text-indigo-600">
              <Sparkles className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-slate-900">本地 Google Flow 登录与额度连接</h2>
              <p className="text-xs text-slate-500">
                在您本机登录自己的 Google Flow 账号，Cookie 仅存本机，视频生成优先消费本地额度
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
            aria-label="关闭弹窗"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="space-y-4 p-5">
          {/* 当前状态卡 */}
          <div
            className={`rounded-xl border p-4 ${
              isAuthOk
                ? "border-emerald-200 bg-emerald-50/70"
                : isOnline
                  ? "border-amber-200 bg-amber-50/70"
                  : "border-slate-200 bg-slate-50"
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span
                  className={`inline-block h-2.5 w-2.5 rounded-full ${
                    isAuthOk ? "bg-emerald-500" : isOnline ? "bg-amber-500" : "bg-slate-400"
                  }`}
                />
                <span className="text-sm font-semibold text-slate-900">
                  {isAuthOk
                    ? "本地 Google Flow 已就绪"
                    : isOnline
                      ? "本地轻助手已连接 · 待登录 Google Flow"
                      : "未连接本地轻助手"}
                </span>
                {status?.credits != null && (
                  <span className="rounded-full bg-white px-2.5 py-0.5 text-xs font-semibold text-emerald-700 shadow-sm">
                    剩余积分：{status.credits}
                  </span>
                )}
              </div>
              <button
                type="button"
                disabled={loading || Boolean(actionLoading)}
                onClick={() => loadStatus({ refresh: true, includeCredits: true })}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
                刷新状态与积分
              </button>
            </div>

            <p className="mt-2 text-xs text-slate-600">
              {loading && !status ? "正在检测本机连接状态..." : status?.message || "请先连接本地轻助手。"}
            </p>

            {status?.online && (
              <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-slate-500">
                <span>在线节点：{status.active_machine_id}</span>
                {status.active_profile && <span>当前账号：{status.active_account || status.active_profile}</span>}
                <span>在线设备数：{status.online_count}</span>
              </div>
            )}
          </div>

          {notice && (
            <div className="rounded-xl border border-indigo-200 bg-indigo-50 px-3.5 py-2.5 text-xs text-indigo-800">
              {notice}
            </div>
          )}
          {error && (
            <div className="rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
              {error}
            </div>
          )}

          {/* 在线时的 Google Flow 登录与账号管理 */}
          {isOnline && (
            <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-900">
                  <LogIn className="h-4 w-4 text-indigo-600" />
                  一键在本机 Chrome 登录 Google Flow
                </div>
                <button
                  type="button"
                  disabled={Boolean(actionLoading)}
                  onClick={handleRenew}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                >
                  {actionLoading === "renew" ? <Loader2 className="h-3 w-3 animate-spin" /> : <RefreshCw className="h-3 w-3" />}
                  无头续期 Cookie
                </button>
              </div>

              <div className="flex flex-col gap-2 sm:flex-row">
                <input
                  value={profileInput}
                  onChange={(e) => setProfileInput(e.target.value)}
                  placeholder="可选账号别名（如 main / backup2，留空使用默认）"
                  className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-900 focus:border-indigo-500 focus:outline-none"
                />
                <button
                  type="button"
                  disabled={Boolean(actionLoading)}
                  onClick={handleTriggerLogin}
                  className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
                >
                  {actionLoading === "login" ? (
                    <>
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      等待本机 Chrome 登录...
                    </>
                  ) : (
                    <>
                      <LogIn className="h-3.5 w-3.5" />
                      {isAuthOk ? "添加 / 重新登录账号" : "一键登录 Google Flow"}
                    </>
                  )}
                </button>
              </div>

              {/* 已保存的本地 Profile 列表 */}
              {status?.profiles && status.profiles.length > 0 && (
                <div className="space-y-2 pt-2">
                  <div className="text-[11px] font-medium text-slate-500">
                    本机已保存的 Google Flow 账号（{status.profiles.length}）
                  </div>
                  {status.profiles.map((p) => (
                    <div
                      key={p.name}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs"
                    >
                      <div className="flex items-center gap-2">
                        <CheckCircle2
                          className={`h-3.5 w-3.5 ${p.is_default ? "text-emerald-600" : "text-slate-400"}`}
                        />
                        <span className="font-semibold text-slate-900">{p.name}</span>
                        {p.google_account && <span className="text-slate-500">{p.google_account}</span>}
                        {p.is_default && (
                          <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                            当前默认
                          </span>
                        )}
                        {p.credits != null && (
                          <span className="rounded bg-white px-1.5 py-0.5 text-[10px] font-medium text-slate-700">
                            {p.credits} 积分
                          </span>
                        )}
                      </div>
                      <div className="flex items-center gap-1.5">
                        {!p.is_default && (
                          <button
                            type="button"
                            disabled={Boolean(actionLoading)}
                            onClick={() => handleSwitchProfile(p.name)}
                            className="rounded-md border border-indigo-200 bg-white px-2 py-1 text-[11px] font-medium text-indigo-700 hover:bg-indigo-50 disabled:opacity-50"
                          >
                            设为默认
                          </button>
                        )}
                        <button
                          type="button"
                          disabled={Boolean(actionLoading)}
                          onClick={() => handleLogoutProfile(p.name)}
                          className="inline-flex items-center gap-1 rounded-md border border-rose-200 bg-white px-2 py-1 text-[11px] font-medium text-rose-600 hover:bg-rose-50 disabled:opacity-50"
                        >
                          <LogOut className="h-3 w-3" />
                          退出
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* 自助配对本机轻助手 */}
          <div className="space-y-3 rounded-xl border border-slate-200 bg-slate-50/70 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-900">
                <Laptop className="h-4 w-4 text-slate-700" />
                {isOnline ? "连接另一台本地电脑" : "第一步：配对并连接您的本地电脑"}
              </div>
              <button
                type="button"
                disabled={Boolean(actionLoading)}
                onClick={handleGeneratePairCode}
                className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {actionLoading === "pair" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <KeyRound className="h-3.5 w-3.5" />
                )}
                生成 6 位配对码
              </button>
            </div>

            {pairInfo ? (
              <div className="space-y-2.5 rounded-xl border border-indigo-200 bg-white p-3.5">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="text-[11px] text-slate-500">一次性配对码（5 分钟内有效）</div>
                    <div className="mt-0.5 font-mono text-2xl font-bold tracking-[0.25em] text-indigo-700">
                      {pairInfo.pair_code}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => copyText("code", pairInfo.pair_code)}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    <Copy className="h-3.5 w-3.5" />
                    {copiedKey === "code" ? "已复制" : "复制配对码"}
                  </button>
                </div>

                <div>
                  <div className="mb-1 flex items-center justify-between text-[11px] text-slate-500">
                    <span className="inline-flex items-center gap-1">
                      <Terminal className="h-3.5 w-3.5" />
                      在本机终端运行以下命令启动轻助手并自动绑定：
                    </span>
                    <button
                      type="button"
                      onClick={() => copyText("cmd", pairInfo.cli_command)}
                      className="text-indigo-600 hover:underline"
                    >
                      {copiedKey === "cmd" ? "已复制命令" : "复制命令"}
                    </button>
                  </div>
                  <pre className="overflow-x-auto rounded-lg bg-slate-950 p-2.5 font-mono text-[11px] text-cyan-200">
                    {pairInfo.cli_command}
                  </pre>
                </div>

                <div className="text-[11px] text-slate-500">
                  首次使用如尚未安装 <code className="rounded bg-slate-100 px-1">gflow-cli</code>，可先在本机执行：
                  <code className="ml-1 rounded bg-slate-100 px-1.5 py-0.5 text-slate-700">uv tool install gflow-cli</code>
                </div>
              </div>
            ) : (
              <p className="text-xs text-slate-500">
                点击「生成 6 位配对码」后，在您的 Mac / 个人电脑上运行轻助手即可自动绑定到当前账号，无需管理员手动录入设备指纹。
              </p>
            )}

            <div className="flex items-center gap-1.5 text-[11px] text-slate-500">
              <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
              安全说明：Google 登录会话与 Cookie 仅保存在您本机硬盘，绝不上传至云端服务器，严格按客户账号隔离。
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
