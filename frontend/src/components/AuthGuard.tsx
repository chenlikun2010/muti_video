"use client";

import { useEffect, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Loader2, ShieldAlert } from "lucide-react";
import { Sidebar } from "@/components/Sidebar";
import { api, clearAuthToken } from "@/lib/api";
import Link from "next/link";
import { ChevronRight, Plus } from "lucide-react";

export function AuthGuard({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const isLoginPage = pathname === "/login";

  const [checking, setChecking] = useState(!isLoginPage);
  const [allowed, setAllowed] = useState(isLoginPage);
  const [cloudError, setCloudError] = useState("");

  useEffect(() => {
    // 发版更新后若浏览器命中旧版 JS Chunk 404，自动无感刷新一次以拉取最新清单
    const recoverChunkError = (msg: string) => {
      if (!/ChunkLoadError|Loading chunk \d+ failed|Failed to fetch dynamically imported module/i.test(msg)) {
        return;
      }
      const key = "aiv_chunk_reload_at";
      const last = Number(window.sessionStorage.getItem(key) || "0");
      if (Date.now() - last > 15_000) {
        window.sessionStorage.setItem(key, String(Date.now()));
        window.location.reload();
      }
    };
    const onError = (e: ErrorEvent) => recoverChunkError(String(e.message || e.error?.message || ""));
    const onRejection = (e: PromiseRejectionEvent) =>
      recoverChunkError(String((e.reason && (e.reason.message || e.reason)) || ""));
    window.addEventListener("error", onError);
    window.addEventListener("unhandledrejection", onRejection);
    return () => {
      window.removeEventListener("error", onError);
      window.removeEventListener("unhandledrejection", onRejection);
    };
  }, []);

  useEffect(() => {
    if (isLoginPage) {
      setChecking(false);
      setAllowed(true);
      setCloudError("");
      return;
    }

    let active = true;

    const verifyCloudAuth = async () => {
      setChecking(true);
      setCloudError("");
      try {
        const me = await api.getAuthMe();
        if (!active) return;
        const enforced = (me.auth_enforcement_mode || "required").toLowerCase() === "required";
        if (enforced && !me.authenticated) {
          clearAuthToken();
          setAllowed(false);
          const params = new URLSearchParams();
          if (pathname && pathname !== "/") {
            params.set("next", pathname);
          }
          if (me.revoked_reason) {
            params.set("reason", me.revoked_reason);
          }
          const qs = params.toString();
          router.replace(`/login${qs ? `?${qs}` : ""}`);
          return;
        }
        setAllowed(true);
      } catch (err) {
        if (!active) return;
        setAllowed(false);
        setCloudError(err instanceof Error ? err.message : "无法连接云端鉴权服务，请检查网络或中心服务器状态");
      } finally {
        if (active) setChecking(false);
      }
    };

    verifyCloudAuth();

    const onAuthChanged = () => {
      verifyCloudAuth();
    };
    const onAuthExpired = (evt: Event) => {
      const customEvt = evt as CustomEvent<{ reason?: string }>;
      const reason = customEvt.detail?.reason || "登录会话已失效，请重新登录";
      clearAuthToken();
      setAllowed(false);
      const params = new URLSearchParams();
      if (pathname && pathname !== "/") params.set("next", pathname);
      params.set("reason", reason);
      router.replace(`/login?${params.toString()}`);
    };

    window.addEventListener("aiv-auth-changed", onAuthChanged);
    window.addEventListener("aiv-auth-expired", onAuthExpired);
    return () => {
      active = false;
      window.removeEventListener("aiv-auth-changed", onAuthChanged);
      window.removeEventListener("aiv-auth-expired", onAuthExpired);
    };
  }, [isLoginPage, pathname, router]);

  if (isLoginPage) {
    return <main className="min-h-screen bg-slate-50 p-6 lg:p-8">{children}</main>;
  }

  if (checking) {
    return (
      <div className="min-h-screen flex flex-col items-center justify-center bg-slate-50 gap-3 text-slate-600">
        <Loader2 className="h-7 w-7 animate-spin text-indigo-600" />
        <p className="text-sm font-medium">正在通过云端 API 校验登录鉴权...</p>
      </div>
    );
  }

  if (cloudError) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-50 p-6">
        <div className="max-w-md w-full rounded-2xl border border-rose-200 bg-white p-6 shadow-sm space-y-4 text-center">
          <div className="mx-auto flex h-11 w-11 items-center justify-center rounded-full bg-rose-50 text-rose-600">
            <ShieldAlert className="h-6 w-6" />
          </div>
          <h2 className="text-base font-bold text-slate-900">云端鉴权连接失败</h2>
          <p className="text-xs text-slate-600">{cloudError}</p>
          <div className="flex justify-center gap-2">
            <button
              onClick={() => window.location.reload()}
              className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-700"
            >
              重新校验
            </button>
            <button
              onClick={() => router.replace("/login")}
              className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              前往登录页
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (!allowed) {
    return null;
  }

  return (
    <div className="flex min-h-[100dvh] flex-col md:flex-row">
      <Sidebar />
      <div className="min-w-0 flex-1">
        <header className="workspace-header flex h-16 items-center justify-between gap-3 border-b border-slate-200/80 bg-white/90 px-4 sm:px-6 lg:px-8">
          <div className="flex min-w-0 items-center gap-2 text-xs text-slate-400"><span className="hidden font-mono tracking-widest sm:inline">WORKSPACE</span><ChevronRight className="hidden h-3 w-3 sm:block" /><span className="truncate text-slate-700">{pathname === "/clients" ? "客户与产品" : pathname === "/" ? "生产总览" : "视频创作工作台"}</span></div>
          <Link href="/create" className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:border-indigo-300 hover:text-indigo-700"><Plus className="h-3.5 w-3.5" />新建视频</Link>
        </header>
        <main id="main-content" className="app-content min-w-0 px-4 py-6 sm:px-6 lg:px-8 lg:py-8">{children}</main>
      </div>
    </div>
  );
}
