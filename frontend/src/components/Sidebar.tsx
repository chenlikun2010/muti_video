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
  PlusSquare,
  Scissors,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { api, AuthUser, clearAuthToken, DashboardSummary } from "@/lib/api";

const NAV_ITEMS = [
  { href: "/", label: "总览看板", icon: LayoutDashboard },
  { href: "/clients", label: "客户与风控知识库", icon: BookOpen },
  { href: "/smart-edit", label: "智能视频剪辑", icon: Scissors },
  { href: "/agent", label: "Skill 视频 Agent", icon: Bot },
  { href: "/drama", label: "产品剧情短剧", icon: Clapperboard },
  { href: "/create", label: "单品视频创作", icon: PlusSquare },
  { href: "/slideshow", label: "图文视频工坊", icon: Images },
  { href: "/batch", label: "批量导入中心", icon: FileSpreadsheet },
  { href: "/review", label: "人工审帧防火墙", icon: ShieldCheck, badgeKey: "review" as const },
  { href: "/bgm", label: "BGM 情绪曲库", icon: Music },
  { href: "/library", label: "成片库与模板", icon: Film },
];

export function Sidebar() {
  const pathname = usePathname();
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [currentUser, setCurrentUser] = useState<AuthUser | null>(null);

  useEffect(() => {
    let active = true;
    const loadAuth = () => {
      api
        .getAuthMe()
        .then((res) => {
          if (active) setCurrentUser(res.user);
        })
        .catch(() => {
          if (active) setCurrentUser(null);
        });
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
    const timer = setInterval(load, 8000);
    return () => {
      active = false;
      window.removeEventListener("aiv-auth-changed", loadAuth);
      clearInterval(timer);
    };
  }, []);

  const st = summary?.system_status;

  return (
    <aside className="flex w-64 shrink-0 flex-col bg-slate-950 text-slate-200 border-r border-slate-800 min-h-screen">
      <div className="flex items-center gap-3 px-5 py-5 border-b border-slate-800">
        <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-indigo-600 text-white shadow-sm">
          <Sparkles className="h-5 w-5" />
        </div>
        <div>
          <div className="text-sm font-bold text-white leading-tight">AI 电商视频工厂</div>
          <div className="text-[11px] text-slate-400">抖音 · TikTok 极速低成本版</div>
        </div>
      </div>

      <nav className="flex-1 px-3 py-4 space-y-1">
        {NAV_ITEMS.map((item) => {
          const active = pathname === item.href || (item.href !== "/" && pathname.startsWith(item.href));
          const Icon = item.icon;
          const reviewCount = item.badgeKey === "review" ? summary?.waiting_review_tasks || 0 : 0;
          return (
            <Link
              key={item.href}
              href={item.href}
              className={`flex items-center justify-between rounded-lg px-3 py-2.5 text-sm font-medium transition-colors ${
                active
                  ? "bg-indigo-600 text-white"
                  : "text-slate-300 hover:bg-slate-800/80 hover:text-white"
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
          );
        })}
      </nav>

      <div className="mx-3 mb-2 rounded-xl bg-slate-900 p-3 text-xs border border-slate-800">
        {currentUser ? (
          <div className="flex items-center justify-between gap-2">
            <div className="min-w-0">
              <div className="font-semibold text-white truncate">{currentUser.display_name}</div>
              <div className="text-[10px] text-slate-400">
                {currentUser.role === "admin" ? "统一管理员" : `客户隔离 #${currentUser.client_id ?? "-"}`}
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

      <div className="m-3 mt-0 rounded-xl bg-slate-900 p-3.5 text-xs border border-slate-800 space-y-1.5">
        <div className="font-semibold text-slate-300 flex items-center justify-between">
          <span>引擎运行状态</span>
          <span
            className={`inline-block h-2 w-2 rounded-full ${
              st ? "bg-emerald-400" : "bg-rose-400"
            }`}
          />
        </div>
        {st ? (
          <>
            <div className="flex justify-between text-slate-400">
              <span>接入模式</span>
              <span className="text-slate-200">
                {st.mock_ai_mode
                  ? "零费演练 Mock"
                  : st.enterprise_mode
                    ? "Day2 Vertex AI"
                    : "Day1 AI Studio"}
              </span>
            </div>
            <div className="flex justify-between text-slate-400">
              <span>数据库</span>
              <span className="text-slate-200 uppercase">{st.database_dialect}</span>
            </div>
            <div className="flex justify-between text-slate-400">
              <span>本地 FFmpeg</span>
              <span className={st.ffmpeg_available ? "text-emerald-400" : "text-rose-400"}>
                {st.ffmpeg_available ? "已就绪" : "未检测到"}
              </span>
            </div>
          </>
        ) : (
          <div className="text-slate-500">正在连接后端 API (8000)...</div>
        )}
      </div>
    </aside>
  );
}
