"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Check, Package } from "lucide-react";
import { api, ClientProfile, mediaUrl, Product } from "@/lib/api";

interface ClientProductPickerProps {
  selectedClientId: number | null;
  selectedProductId: number | null;
  onClientChange?: (clientId: number | null) => void;
  onSelectProduct: (product: Product | null) => void;
  title?: string;
  allowClear?: boolean;
}

/**
 * 统一客户产品选择器（五大视频创作工作台复用）：
 * - client_user 登录时自动锁定所属客户，只展示本客户产品资料库；
 * - admin 登录时支持按客户筛选，选中产品后自动带出主图、卖点、SKU、品牌规范与 client_id。
 */
export function ClientProductPicker({
  selectedClientId,
  selectedProductId,
  onClientChange,
  onSelectProduct,
  title = "复用当前客户产品库（免重复填卖点与重传实拍图）",
  allowClear = true,
}: ClientProductPickerProps) {
  const [clients, setClients] = useState<ClientProfile[]>([]);
  const [products, setProducts] = useState<Product[]>([]);
  const [lockedClientId, setLockedClientId] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    Promise.all([api.getAuthMe().catch(() => null), api.listClients().catch(() => [])]).then(([me, cls]) => {
      if (!active) return;
      setClients(cls);
      if (me?.user && me.user.role !== "admin" && me.user.client_id != null) {
        setLockedClientId(me.user.client_id);
        onClientChange?.(me.user.client_id);
      }
    });
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const effectiveClientId = lockedClientId ?? selectedClientId;

  useEffect(() => {
    let active = true;
    setLoading(true);
    api
      .listProducts({ clientId: effectiveClientId })
      .then((list) => {
        if (!active) return;
        setProducts(list);
        if (selectedProductId != null) {
          const hit = list.find((p) => p.id === selectedProductId);
          if (hit) onSelectProduct(hit);
        }
      })
      .catch(() => {
        if (active) setProducts([]);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [effectiveClientId]);

  return (
    <div className="rounded-xl border border-indigo-200 bg-indigo-50/35 p-3.5 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs font-semibold text-indigo-950 flex items-center gap-1.5">
          <Package className="h-4 w-4 text-indigo-600" />
          {title}
        </div>
        <div className="flex items-center gap-2">
          {lockedClientId == null && clients.length > 0 && (
            <select
              value={selectedClientId ?? ""}
              onChange={(e) => {
                const next = e.target.value ? Number(e.target.value) : null;
                onClientChange?.(next);
                onSelectProduct(null);
              }}
              className="rounded-lg border border-indigo-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700"
            >
              <option value="">全部客户产品</option>
              {clients.map((c) => (
                <option key={c.id} value={c.id}>
                  客户：{c.name} ({c.code})
                </option>
              ))}
            </select>
          )}
          <Link href="/clients" className="text-[11px] font-medium text-indigo-700 hover:underline">
            去管理客户产品库 →
          </Link>
        </div>
      </div>

      {loading ? (
        <div className="text-xs text-slate-500">正在加载客户产品资料...</div>
      ) : products.length === 0 ? (
        <div className="rounded-lg bg-white/80 border border-dashed border-indigo-200 p-3 text-xs text-slate-500">
          当前客户暂无已入库产品。您可以在{" "}
          <Link href="/clients" className="text-indigo-600 underline">
            客户管理台 → 产品资料库
          </Link>{" "}
          提前建档，或直接切换到“新建产品”模式（提交时自动归档到当前客户）。
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5 max-h-56 overflow-y-auto pr-0.5">
          {products.map((p) => {
            const active = selectedProductId === p.id;
            const thumb = p.assets.find((a) => a.asset_role !== "ref_video");
            const imgCount = p.assets.filter((a) => a.asset_role !== "ref_video").length;
            return (
              <button
                key={p.id}
                type="button"
                onClick={() => {
                  if (active && allowClear) {
                    onSelectProduct(null);
                  } else {
                    if (p.client_id && onClientChange) onClientChange(p.client_id);
                    onSelectProduct(p);
                  }
                }}
                className={`flex items-center gap-2.5 rounded-xl border p-2 text-left transition ${
                  active
                    ? "border-indigo-600 bg-white ring-1 ring-indigo-600 shadow-sm"
                    : "border-slate-200 bg-white/85 hover:bg-white"
                }`}
              >
                {thumb ? (
                  <img
                    src={mediaUrl(thumb.media_url)}
                    alt={p.name}
                    className="h-11 w-11 rounded-lg object-cover border border-slate-200 shrink-0"
                  />
                ) : (
                  <div className="h-11 w-11 rounded-lg bg-slate-100 flex items-center justify-center text-[10px] text-slate-400 shrink-0">
                    无图
                  </div>
                )}
                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-1">
                    <span className="text-xs font-semibold text-slate-900 truncate">{p.name}</span>
                    {active && <Check className="h-3.5 w-3.5 text-indigo-600 shrink-0" />}
                  </div>
                  <div className="text-[10px] text-slate-500 truncate">
                    {p.sku} · {imgCount}图{p.client_name ? ` · ${p.client_name}` : ""}
                  </div>
                </div>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
