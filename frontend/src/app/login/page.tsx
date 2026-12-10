"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Lock, ShieldCheck, Cpu, User, ArrowUpRight, Package, Film } from "lucide-react";
import { api, setAuthToken } from "@/lib/api";

export default function UnifiedLoginPage() {
  const router = useRouter();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [nextPath, setNextPath] = useState("/clients");

  useEffect(() => {
    if (typeof window === "undefined") return;
    const sp = new URLSearchParams(window.location.search);
    const next = sp.get("next");
    if (next && next.startsWith("/") && !next.startsWith("//") && next !== "/login") {
      setNextPath(next);
    }
    const reason = sp.get("reason");
    if (reason) {
      setError(reason);
    }
  }, []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      const res = await api.login({ username: username.trim(), password });
      setAuthToken(res.access_token);
      window.dispatchEvent(new Event("aiv-auth-changed"));
      router.replace(nextPath);
    } catch (err) {
      setError(err instanceof Error ? err.message : "登录失败");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="mx-auto grid min-h-[85dvh] max-w-5xl items-center gap-10 lg:grid-cols-2 lg:gap-16">
      <section className="workspace-sidebar hidden self-stretch flex-col justify-between rounded-3xl p-10 text-white lg:flex">
        <div className="flex items-center gap-3 text-sm font-medium"><Cpu className="h-6 w-6 text-cyan-300" />AI 电商视频工厂</div>
        <div className="py-16"><p className="mb-5 font-mono text-xs tracking-[0.2em] text-cyan-300">YOUR CREATIVE WORKSPACE</p><h2 className="text-4xl font-semibold leading-tight">让每一件商品，<br />有自己的好内容。</h2><p className="mt-6 max-w-xs text-sm leading-7 text-slate-400">整理产品素材，策划视频故事，管理创作与交付。在一个工作空间里完成。</p></div>
        <div className="flex items-center gap-5 border-t border-slate-700/70 pt-6 text-xs text-slate-400"><span className="flex items-center gap-2"><Package className="h-4 w-4" />产品素材</span><span className="flex items-center gap-2"><Film className="h-4 w-4" />视频创作</span><ArrowUpRight className="ml-auto h-4 w-4" /></div>
      </section>
      <div className="mx-auto w-full max-w-md space-y-6 rounded-2xl border border-slate-200 bg-white p-7 shadow-sm sm:p-9">
        <div className="flex items-center gap-3">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-indigo-600 text-white shadow-sm">
            <Cpu className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-xl font-semibold text-slate-900">登录工作空间</h1>
            <p className="mt-1 text-xs text-slate-500">使用你的账号，继续视频创作。</p>
          </div>
        </div>

        {error && (
          <div className="rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700">
            {error}
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label htmlFor="login-username" className="block text-xs font-medium text-slate-700 mb-2">账号</label>
            <div className="relative">
              <User className="h-4 w-4 text-slate-400 absolute left-3 top-2.5" />
              <input
                id="login-username"
                autoComplete="username"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                required
                placeholder="输入管理员或客户专属账号"
                className="w-full rounded-lg border border-slate-300 pl-9 pr-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
              />
            </div>
          </div>

          <div>
            <label htmlFor="login-password" className="block text-xs font-medium text-slate-700 mb-2">密码</label>
            <div className="relative">
              <Lock className="h-4 w-4 text-slate-400 absolute left-3 top-2.5" />
              <input
                id="login-password"
                autoComplete="current-password"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                placeholder="输入登录密码"
                className="w-full rounded-lg border border-slate-300 pl-9 pr-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
              />
            </div>
          </div>

          <button
            type="submit"
            disabled={loading}
            className="w-full rounded-xl bg-indigo-600 py-2.5 text-sm font-semibold text-white hover:bg-indigo-700 disabled:opacity-50 transition"
          >
            {loading ? "正在验证..." : "进入工作空间"}
          </button>
        </form>

        <div className="rounded-xl bg-slate-50 border border-slate-200 p-3.5 text-[11px] text-slate-600 space-y-1">
          <div className="font-semibold text-slate-800 flex items-center gap-1.5">
            <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
            专属工作空间
          </div>
          <p>产品素材、品牌知识与视频任务归属于你的账号。需要开通账号，请联系管理员。</p>
        </div>
      </div>
    </div>
  );
}
