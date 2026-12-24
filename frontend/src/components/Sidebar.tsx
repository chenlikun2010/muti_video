"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import {
  BookOpen,
  Bot,
  Clapperboard,
  FileSpreadsheet,
  Film,
  Images,
  LayoutDashboard,
  LogIn,
  LogOut,
  Music,
  Menu,
  X,
  Cpu,
  PlusSquare,
  Scissors,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { api, AuthUser, clearAuthToken, DashboardSummary, EdgeGFlowStatusResponse } from "@/lib/api";
import { LocalGFlowModal } from "@/components/LocalGFlowModal";

const NAV_ITEMS = [
  { href: "/", label: "总览看板", icon: LayoutDashboard },
  { href: "/clients", label: "客户与产品", icon: BookOpen },
  { href: "/smart-edit", label: "智能视频剪辑", icon: Scissors },
  { href: "/agent", label: "AI 创作助手", icon: Bot },
  { href: "/drama", label: "产品剧情短剧", icon: Clapperboard },
  { href: "/create", label: "单品视频创作", icon: PlusSquare },
  { href: "/slideshow", label: "图文视频工坊", icon: Images },
  { href: "/batch", label: "批量导入中心", icon: FileSpreadsheet },
  { href: "/review", label: "审片工作台", icon: ShieldCheck, badgeKey: "review" as const },
  { href: "/bgm", label: "音乐与音效", icon: Music },
  { href: "/library", label: "成片库与模板", icon: Film },
];

export function Sidebar() {
  const pathname = usePathname();
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [currentUser, setCurrentUser] = useState<AuthUser | null>(null);
  const [gflowStatus, setGflowStatus] = useState<EdgeGFlowStatusResponse | null>(null);
  const [gflowModalOpen, setGflowModalOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);

  useEffect(() => {
    let active = true;
    const loadGFlow = () => {
      api
        .getEdgeGFlowStatus()
        .then((res) => {
          if (active) setGflowStatus(res);
        })
        .catch(() => {});
    };
    const loadAuth = () => {
      api
        .getAuthMe()
        .then((res) => {
          if (active) setCurrentUser(res.user);
        })
        .catch(() => {
          if (active) setCurrentUser(null);
        });
      loadGFlow();
    };
    const load = () => {
      api
        .getDashboard()
        .then((d) => {
          if (active) setSummary(d);
        })
        .catch(() => {});
    };
    load();
    loadAuth();
    window.addEventListener("aiv-auth-changed", loadAuth);
    const timer = setInterval(() => {
      load();
      loadGFlow();
    }, 10000);
    return () => {
      active = false;
      window.removeEventListener("aiv-auth-changed", loadAuth);
      clearInterval(timer);
    };
  }, []);

  const st = summary?.system_status;

  return (
    <aside className="workspace-sidebar flex w-full shrink-0 flex-col border-b border-slate-800 bg-slate-950 text-slate-200 md:sticky md:top-0 md:h-[100dvh] md:w-60 md:border-b-0 md:border-r">
      <div className="flex items-center gap-3 px-5 py-5">
        <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-cyan-700/50 bg-cyan-950 text-cyan-300">
          <Cpu className="h-5 w-5" />
        </div>
        <div>
          <div className="text-sm font-semibold text-white leading-tight">AI 电商视频工厂</div>
          <div className="mt-1 font-mono text-[10px] tracking-[0.16em] text-slate-500">VIDEO WORKSPACE</div>
        </div>
        <button type="button" aria-label={menuOpen ? "收起导航" : "展开导航"} aria-expanded={menuOpen} aria-controls="workspace-nav" onClick={() => setMenuOpen(!menuOpen)} className="ml-auto rounded-lg p-2 text-slate-300 hover:bg-slate-800 md:hidden">{menuOpen ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}</button>
      </div>

      <nav id="workspace-nav" aria-label="工作台导航" className={`${menuOpen ? "block" : "hidden"} min-h-0 flex-1 overflow-y-auto px-3 pb-4 md:block`}>
        {NAV_ITEMS.map((item, index) => {
          const active = pathname === item.href || (item.href !== "/" && pathname.startsWith(item.href));
          const Icon = item.icon;
          const reviewCount = item.badgeKey === "review" ? summary?.waiting_review_tasks || 0 : 0;
          return (
            <div key={item.href}>
            {(index === 0 || index === 2 || index === 8) && <div className="px-3 pb-2 pt-5 text-[10px] font-medium tracking-widest text-slate-500">{index === 0 ? "工作空间" : index === 2 ? "内容创作" : "内容管理"}</div>}
            <Link
              href={item.href}
              onClick={() => setMenuOpen(false)}
              aria-current={active ? "page" : undefined}
              className={`mb-1 flex items-center justify-between rounded-lg border px-3 py-2.5 text-[13px] font-medium transition-colors ${
                active
                  ? "border-cyan-800/60 bg-cyan-950/70 text-cyan-200"
                  : "border-transparent text-slate-400 hover:bg-slate-900 hover:text-slate-100"
              }`}
            >
              <span className="flex items-center gap-2.5">
                <Icon className="h-4 w-4" />
                {item.label}
              </span>
              {reviewCount > 0 && (
                <span className="rounded-full bg-amber-500 px-2 py-0.5 text-xs font-bold text-slate-950">
                  {reviewCount}
                </span>
              )}
            </Link>
            </div>
          );
        })}
      </nav>

      <div className={`${menuOpen ? "block" : "hidden"} mx-3 mb-3 rounded-xl bg-slate-900/60 p-3 text-xs border border-slate-800 md:block`}>
        {currentUser ? (
          <div className="flex items-center justify-between gap-2">
            <div className="min-w-0">
              <div className="font-semibold text-white truncate">{currentUser.display_name}</div>
              <div className="text-[10px] text-slate-400">
                {currentUser.role === "admin" ? "管理员工作空间" : "客户工作空间"}
              </div>
            </div>
            <button
              type="button"
              onClick={() => {
                clearAuthToken();
                setCurrentUser(null);
                window.dispatchEvent(new Event("aiv-auth-changed"));
              }}
              title="退出登录"
              className="rounded-lg bg-slate-800 p-1.5 text-slate-300 hover:bg-rose-600 hover:text-white transition"
            >
              <LogOut className="h-3.5 w-3.5" />
            </button>
          </div>
        ) : (
          <Link
            href="/login"
            className="flex items-center justify-center gap-1.5 rounded-lg bg-indigo-600/90 py-1.5 font-semibold text-white hover:bg-indigo-600 transition"
          >
            <LogIn className="h-3.5 w-3.5" />
            统一账号登录
          </Link>
        )}
      </div>

      <div className={`${menuOpen ? "block" : "hidden"} mx-3 mb-3 md:block`}>
        <button
          type="button"
          onClick={() => setGflowModalOpen(true)}
          className="flex w-full items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-900/80 px-3 py-2.5 text-left text-xs transition hover:border-cyan-700/70 hover:bg-slate-900"
        >
          <span className="flex min-w-0 items-center gap-2">
            <Sparkles
              className={`h-3.5 w-3.5 shrink-0 ${
                gflowStatus?.online && gflowStatus?.auth_ok
                  ? "text-emerald-400"
                  : gflowStatus?.online
                    ? "text-amber-400"
                    : "text-slate-500"
              }`}
            />
            <span className="truncate font-medium text-slate-200">本地 Google Flow</span>
          </span>
          <span
            className={`shrink-0 rounded-full px-2 py-0.5 text-[10px] font-semibold ${
              gflowStatus?.online && gflowStatus?.auth_ok
                ? "bg-emerald-500/20 text-emerald-300"
                : gflowStatus?.online
                  ? "bg-amber-500/20 text-amber-300"
                  : "bg-slate-800 text-slate-400"
            }`}
          >
            {gflowStatus?.online && gflowStatus?.auth_ok
              ? gflowStatus.credits != null
                ? `${gflowStatus.credits}分`
                : "已登录"
              : gflowStatus?.online
                ? "去登录"
                : "未连接"}
          </span>
        </button>
      </div>

      <div className="mx-5 mb-5 hidden space-y-2 border-t border-slate-800 pt-4 text-[11px] md:block">
        <div className="font-semibold text-slate-300 flex items-center justify-between">
          <span>工作台服务</span>
          <span
            className={`inline-block h-2 w-2 rounded-full ${
              st ? "bg-emerald-400" : "bg-rose-400"
            }`}
          />
        </div>
        {st ? (
          <>
            <div className="flex justify-between text-slate-400">
              <span>运行模式</span>
              <span className="text-slate-200">
                {st.mock_ai_mode
                  ? "演练模式"
                  : st.enterprise_mode
                    ? "企业云端"
                    : "云端在线"}
              </span>
            </div>
            <div className="flex justify-between text-slate-400">
              <span>渲染服务</span>
              <span className={st.ffmpeg_available ? "text-emerald-400" : "text-rose-400"}>
                {st.ffmpeg_available ? "已就绪" : "维护中"}
              </span>
            </div>
          </>
        ) : (
          <div className="text-slate-500">正在连接服务…</div>
        )}
      </div>
      <LocalGFlowModal
        open={gflowModalOpen}
        onClose={() => setGflowModalOpen(false)}
        clientId={currentUser?.client_id ?? null}
        onStatusChange={(next) => setGflowStatus(next)}
      />
    </aside>
  );
}
