"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Cpu,
  Database,
  FilePlus2,
  ImagePlus,
  Package,
  Pencil,
  Plus,
  Search,
  ShieldAlert,
  ShieldCheck,
  Store,
  Trash2,
  Upload,
} from "lucide-react";
import {
  api,
  ClientKbDoc,
  ClientProfile,
  CompliancePreflightResult,
  EdgeJobInfo,
  EdgeNodeInfo,
  mediaUrl,
  Product,
} from "@/lib/api";
import { LocalGFlowModal } from "@/components/LocalGFlowModal";

const PRODUCT_CATEGORIES = [
  { value: "automotive_care", label: "汽车清洁 / 汽配养护（洗车/镀膜/清洁喷雾）" },
  { value: "home_cleaning", label: "家居清洁 / 厨卫日化" },
  { value: "general", label: "日用百货 / 通用类目" },
  { value: "beauty_personal_care", label: "美妆个护（§7.2 严控功效/标签）" },
  { value: "supplements", label: "保健品/膳食补充剂（§7.3 FDA/cGMP）" },
  { value: "baby_maternity", label: "母婴用品（§7.1 严禁童模）" },
  { value: "apparel", label: "服装服饰（§10.2 防过度精修 SNAD）" },
  { value: "electronics", label: "3C 数码 / 个护电器" },
  { value: "pet_supplies", label: "宠物用品（§7.1 严禁兽药/处方粮）" },
  { value: "outdoor_sports", label: "户外运动 / 露营装备" },
];

const KB_CATEGORIES = [
  { value: "product_truth", label: "1. 产品事实与卖点" },
  { value: "brand_compliance", label: "2. 品牌规范与合规资质" },
  { value: "market_research", label: "3. 选品与竞品差评调研 (二期)" },
  { value: "ad_creative_feedback", label: "4. 爆款脚本与投流复盘 (三期)" },
];

export default function ClientsKnowledgePage() {
  const [clients, setClients] = useState<ClientProfile[]>([]);
  const [selectedClientId, setSelectedClientId] = useState<number | null>(null);
  const [clientProducts, setClientProducts] = useState<Product[]>([]);
  const [unassignedProducts, setUnassignedProducts] = useState<Product[]>([]);
  const [clientDocs, setClientDocs] = useState<ClientKbDoc[]>([]);
  const [sharedPolicies, setSharedPolicies] = useState<ClientKbDoc[]>([]);
  const [edgeNodes, setEdgeNodes] = useState<EdgeNodeInfo[]>([]);
  const [edgeJobs, setEdgeJobs] = useState<EdgeJobInfo[]>([]);
  const [gflowModalOpen, setGflowModalOpen] = useState(false);
  const [activeTab, setActiveTab] = useState<"products" | "kb" | "stores" | "edge" | "policies" | "preflight">("products");

  // 绑定 Mac mini 轻节点表单
  const [edgeMachineId, setEdgeMachineId] = useState("");
  const [edgeNodeName, setEdgeNodeName] = useState("客户专属 Mac mini");
  const [edgeStoragePolicy, setEdgeStoragePolicy] = useState<"local_only" | "sync_preview">("local_only");
  const [edgeJobTitle, setEdgeJobTitle] = useState("");
  const [edgeJobType, setEdgeJobType] = useState<"render_video" | "store_publish">("render_video");
  const [edgeJobStoreId, setEdgeJobStoreId] = useState<number | "">("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  // 客户产品资料管理表单（新建 / 编辑）
  const [editingProductId, setEditingProductId] = useState<number | null>(null);
  const [prodName, setProdName] = useState("");
  const [prodSku, setProdSku] = useState("");
  const [prodCategory, setProdCategory] = useState("汽车清洁 / 汽配养护");
  const [prodDesc, setProdDesc] = useState("");
  const [prodBrandGuide, setProdBrandGuide] = useState("");
  const [prodSyncKb, setProdSyncKb] = useState(true);
  const [prodFiles, setProdFiles] = useState<File[]>([]);
  const [prodSaving, setProdSaving] = useState(false);
  const [showProductForm, setShowProductForm] = useState(false);
  const [productSearch, setProductSearch] = useState("");
  const [productCategoryFilter, setProductCategoryFilter] = useState("");
  const [productPage, setProductPage] = useState(1);
  const [productPageSize, setProductPageSize] = useState(12);
  const [productsLoading, setProductsLoading] = useState(false);

  const productCategories = useMemo(() => [...new Set(clientProducts.map((p) => p.category))].sort(), [clientProducts]);
  const filteredProducts = useMemo(() => {
    const query = productSearch.trim().toLocaleLowerCase();
    return clientProducts.filter((p) =>
      (!productCategoryFilter || p.category === productCategoryFilter) &&
      (!query || `${p.name} ${p.sku} ${p.description}`.toLocaleLowerCase().includes(query))
    );
  }, [clientProducts, productSearch, productCategoryFilter]);
  const productPageCount = Math.max(1, Math.ceil(filteredProducts.length / productPageSize));
  const currentProductPage = Math.min(productPage, productPageCount);
  const pagedProducts = filteredProducts.slice((currentProductPage - 1) * productPageSize, currentProductPage * productPageSize);

  useEffect(() => { setProductPage(1); }, [productSearch, productCategoryFilter, productPageSize]);
  useEffect(() => {
    setProductSearch(""); setProductCategoryFilter(""); setProductPage(1);
    setShowProductForm(false); setEditingProductId(null);
  }, [selectedClientId]);

  // 新建客户表单
  const [showNewClient, setShowNewClient] = useState(false);
  const [newName, setNewName] = useState("");
  const [newBrand, setNewBrand] = useState("");
  const [newCategory, setNewCategory] = useState("general");
  const [newKbProvider, setNewKbProvider] = useState<"builtin_mysql" | "weknora">("builtin_mysql");
  const [newForbidden, setNewForbidden] = useState("");

  // 新建知识文档 & 混合检索
  const [docCategory, setDocCategory] = useState("product_truth");
  const [docTitle, setDocTitle] = useState("");
  const [docContent, setDocContent] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [searchHits, setSearchHits] = useState<
    Array<{ source: string; doc_id: string; title: string; category: string; score: number; snippet: string }>
  >([]);
  const [searchEngine, setSearchEngine] = useState("");

  // 新建店铺（多 TK / 亚马逊防关联）
  const [storeName, setStoreName] = useState("");
  const [storePlatform, setStorePlatform] = useState<"tiktok_us" | "amazon_us" | "tiktok_global">("tiktok_us");
  const [storeProxyTag, setStoreProxyTag] = useState("");
  const [storeDailyLimit, setStoreDailyLimit] = useState(3);

  // 美区合规预检台
  const [pfProductName, setPfProductName] = useState("");
  const [pfCategory, setPfCategory] = useState("beauty_personal_care");
  const [pfText, setPfText] = useState(
    "Stop scrolling! This serum cures acne overnight and bleaches skin permanently! DM us on WhatsApp or visit www.example.com!"
  );
  const [pfResult, setPfResult] = useState<CompliancePreflightResult | null>(null);
  const [pfLoading, setPfLoading] = useState(false);

  const selectedClient = clients.find((c) => c.id === selectedClientId) || null;

  const loadBase = async () => {
    try {
      const [cls, pols] = await Promise.all([api.listClients(), api.listSharedUsTkPolicies()]);
      setClients(cls);
      setSharedPolicies(pols);
      if (cls.length > 0 && selectedClientId === null) {
        setSelectedClientId(cls[0].id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载客户列表失败");
    }
  };

  useEffect(() => {
    loadBase();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const loadClientProducts = async (cid: number | null) => {
    if (!cid) {
      setClientProducts([]);
      return;
    }
    setProductsLoading(true);
    try {
      const [prods, unass] = await Promise.all([
        api.listProducts({ clientId: cid }),
        api.listProducts({ unassignedOnly: true }).catch(() => []),
      ]);
      setClientProducts(prods);
      // 客户账号的接口始终返回自身商品，不能把这些商品当作“未归属”再次展示。
      setUnassignedProducts(unass.filter((p) => p.client_id == null));
    } catch (err) {
      setError(err instanceof Error ? err.message : "产品资料加载失败，请刷新重试");
    } finally {
      setProductsLoading(false);
    }
  };

  const loadEdgeData = async (cid: number | null) => {
    if (!cid) {
      setEdgeNodes([]);
      setEdgeJobs([]);
      return;
    }
    try {
      const [ns, js] = await Promise.all([api.listEdgeNodes(cid), api.listEdgeJobs(cid)]);
      setEdgeNodes(ns);
      setEdgeJobs(js);
    } catch {
      setEdgeNodes([]);
      setEdgeJobs([]);
    }
  };

  useEffect(() => {
    if (!selectedClientId) {
      setClientDocs([]);
      setClientProducts([]);
      setEdgeNodes([]);
      setEdgeJobs([]);
      return;
    }
    api
      .listClientKbDocs(selectedClientId)
      .then(setClientDocs)
      .catch(() => setClientDocs([]));
    loadClientProducts(selectedClientId);
    loadEdgeData(selectedClientId);
  }, [selectedClientId]);

  const resetProductForm = () => {
    setEditingProductId(null);
    setProdName("");
    setProdSku("");
    setProdDesc("");
    setProdBrandGuide("");
    setProdFiles([]);
    setProdSyncKb(true);
  };

  const handleSaveProduct = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedClientId || !prodName.trim()) return;
    setProdSaving(true);
    setError("");
    setNotice("");
    try {
      let saved: Product;
      if (editingProductId) {
        saved = await api.updateProduct(editingProductId, {
          name: prodName.trim(),
          sku: prodSku.trim() || undefined,
          category: prodCategory.trim() || "通用电商",
          description: prodDesc.trim(),
          brand_guidelines: prodBrandGuide.trim(),
          sync_to_kb: prodSyncKb,
        });
      } else {
        saved = await api.createProduct({
          client_id: selectedClientId,
          sku: prodSku.trim() || `SKU-${Date.now().toString().slice(-6)}`,
          name: prodName.trim(),
          category: prodCategory.trim() || "通用电商",
          description: prodDesc.trim(),
          brand_guidelines: prodBrandGuide.trim(),
          sync_to_kb: prodSyncKb,
        });
      }
      if (prodFiles.length > 0) {
        const roles = prodFiles.map((_, idx) => (idx === 0 && saved.assets.length === 0 ? "main" : "detail"));
        await api.uploadProductAssets(saved.id, prodFiles, roles);
      }
      resetProductForm();
      setShowProductForm(false);
      await loadClientProducts(selectedClientId);
      if (prodSyncKb) {
        api.listClientKbDocs(selectedClientId).then(setClientDocs).catch(() => {});
      }
      setNotice(
        `产品「${saved.name}」已保存至客户产品库${prodSyncKb ? "（并同步写入客户知识库）" : ""}，五大视频工作台可直接复用！`
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存产品失败");
    } finally {
      setProdSaving(false);
    }
  };

  const handleCreateClient = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setNotice("");
    try {
      const created = await api.createClient({
        name: newName.trim(),
        brand_name: newBrand.trim() || newName.trim(),
        product_category: newCategory,
        kb_provider: newKbProvider,
        forbidden_words: newForbidden
          .split(/[,，\n]/)
          .map((s) => s.trim())
          .filter(Boolean),
      });
      setClients((prev) => [created, ...prev]);
      setSelectedClientId(created.id);
      setNewName("");
      setNewBrand("");
      setNewForbidden("");
      setShowNewClient(false);
      setNotice(`已创建出海客户「${created.name}」并初始化专属隔离知识库（引擎：${created.kb_provider}）`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "创建客户失败");
    }
  };

  const handleAddDoc = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedClientId) return;
    setError("");
    setNotice("");
    try {
      const created = await api.addClientKbDoc(selectedClientId, {
        category: docCategory,
        title: docTitle.trim(),
        content_text: docContent.trim(),
      });
      setClientDocs((prev) => [created, ...prev]);
      setDocTitle("");
      setDocContent("");
      setNotice(`文档「${created.title}」已入库（来源：${created.source_type}）`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "录入文档失败");
    }
  };

  const handleUploadDocFile = async (file: File | undefined) => {
    if (!file || !selectedClientId) return;
    setError("");
    setNotice("");
    try {
      const created = await api.uploadClientKbFile(selectedClientId, file, docCategory);
      setClientDocs((prev) => [created, ...prev]);
      setNotice(`文件「${created.title}」已解析入库`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "上传失败");
    }
  };

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedClientId || !searchQuery.trim()) return;
    setError("");
    try {
      const res = await api.searchClientKb(selectedClientId, searchQuery.trim(), 6);
      setSearchHits(res.hits);
      setSearchEngine(res.engine);
    } catch (err) {
      setError(err instanceof Error ? err.message : "检索失败");
    }
  };

  const handleAddStore = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedClientId) return;
    setError("");
    setNotice("");
    try {
      await api.addClientStore(selectedClientId, {
        store_name: storeName.trim(),
        platform: storePlatform,
        proxy_profile_tag: storeProxyTag.trim(),
        daily_post_limit: storeDailyLimit,
      });
      setStoreName("");
      setStoreProxyTag("");
      await loadBase();
      setNotice("已添加海外防关联店铺档案");
    } catch (err) {
      setError(err instanceof Error ? err.message : "添加店铺失败");
    }
  };

  const handleRunPreflight = async (e: React.FormEvent) => {
    e.preventDefault();
    setPfLoading(true);
    setError("");
    try {
      const res = await api.preflightUsTkCompliance({
        text: pfText,
        product_name: pfProductName,
        product_category: selectedClient?.product_category || pfCategory,
        client_id: selectedClientId,
      });
      setPfResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "合规预检失败");
    } finally {
      setPfLoading(false);
    }
  };

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
            <BookOpen className="h-6 w-6 text-indigo-600" />
            客户与产品
          </h1>
          <p className="text-sm text-slate-500 mt-1">
            管理商品素材、品牌知识与创作规范，让每次视频创作都有据可依。
          </p>
        </div>
        <button
          type="button"
          onClick={() => setShowNewClient((v) => !v)}
          className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-700 transition"
        >
          <Plus className="h-4 w-4" />
          新建出海客户
        </button>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">{error}</div>
      )}
      {notice && (
        <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">{notice}</div>
      )}

      {showNewClient && (
        <form onSubmit={handleCreateClient} className="rounded-2xl border border-indigo-200 bg-indigo-50/40 p-5 space-y-4">
          <div className="text-sm font-semibold text-indigo-950">新建出海客户档案（自动初始化专属隔离知识库）</div>
          <div className="grid grid-cols-1 sm:grid-cols-4 gap-3">
            <input
              required
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder="客户名称（如：美区个护客户A）*"
              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
            />
            <input
              value={newBrand}
              onChange={(e) => setNewBrand(e.target.value)}
              placeholder="品牌名称（英文/中文）"
              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
            />
            <select
              value={newCategory}
              onChange={(e) => setNewCategory(e.target.value)}
              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
            >
              {PRODUCT_CATEGORIES.map((c) => (
                <option key={c.value} value={c.value}>
                  {c.label}
                </option>
              ))}
            </select>
            <select
              value={newKbProvider}
              onChange={(e) => setNewKbProvider(e.target.value as "builtin_mysql" | "weknora")}
              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
            >
              <option value="builtin_mysql">内置知识库（开箱即用）</option>
              <option value="weknora">高级外部知识库引擎</option>
            </select>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <input
              value={newForbidden}
              onChange={(e) => setNewForbidden(e.target.value)}
              placeholder="客户专属合规禁用词（逗号分隔，如：竞品品牌名, 永久有效）"
              className="flex-1 min-w-[260px] rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
            />
            <button
              type="submit"
              className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-700"
            >
              确认创建
            </button>
          </div>
        </form>
      )}

      <div className="grid min-w-0 grid-cols-1 gap-5 lg:grid-cols-[224px_minmax(0,1fr)]">
        {/* 左侧：客户列表 */}
        <div className="h-fit min-w-0 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
          <div className="text-xs font-semibold text-slate-700 flex items-center justify-between">
            <span>已托管出海客户 ({clients.length})</span>
            <Database className="h-3.5 w-3.5 text-slate-400" />
          </div>
          {clients.length === 0 ? (
            <div className="rounded-xl bg-slate-50 p-4 text-xs text-slate-500 leading-relaxed">
              暂无客户档案。点击右上角「新建出海客户」创建您的第一个美区 TikTok 客户专属知识库。
            </div>
          ) : (
            <div className="space-y-2">
              {clients.map((c) => {
                const active = c.id === selectedClientId;
                return (
                  <button
                    key={c.id}
                    type="button"
                    onClick={() => setSelectedClientId(c.id)}
                    className={`w-full rounded-xl border p-3 text-left transition ${
                      active
                        ? "border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600"
                        : "border-slate-200 hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span title={c.name} className="min-w-0 text-sm font-semibold text-slate-900 break-words">{c.name}</span>
                      <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-medium text-slate-600">
                        {c.kb_provider === "weknora" ? "高级知识库" : "内置知识库"}
                      </span>
                    </div>
                    <div className="text-[11px] text-slate-500 mt-2 flex flex-wrap items-center justify-between gap-1">
                      <span className="break-all">{c.code}</span>
                      <span>{c.stores.length} 个海外店铺</span>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {/* 右侧：4 个核心功能页签 */}
        <div className="min-w-0 space-y-4">
          <div className="flex gap-1 overflow-x-auto border-b border-slate-200 pb-3" role="tablist" aria-label="客户管理">
            {[
              { id: "products", label: `产品资料库 (${clientProducts.length})`, icon: Package },
              { id: "kb", label: "品牌知识库", icon: BookOpen },
              { id: "stores", label: "店铺档案", icon: Store },
              { id: "edge", label: `设备 (${edgeNodes.length})`, icon: Cpu },
              { id: "policies", label: "共享规范", icon: ShieldCheck },
              { id: "preflight", label: "合规预检", icon: ShieldAlert },
            ].map((t) => {
              const Icon = t.icon;
              const active = activeTab === t.id;
              return (
                <button
                  key={t.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => setActiveTab(t.id as typeof activeTab)}
                  className={`inline-flex shrink-0 items-center gap-1.5 rounded-lg px-3 py-2.5 text-xs font-semibold transition ${
                    active ? "bg-indigo-600 text-white" : "bg-white border border-slate-200 text-slate-700 hover:bg-slate-50"
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" />
                  {t.label}
                </button>
              );
            })}
          </div>

          {activeTab === "products" && (
            <div className="space-y-4">
              {!selectedClient ? (
                <div className="rounded-2xl border border-slate-200 bg-white p-6 text-sm text-slate-500">
                  请先在左侧选择或新建一个出海客户档案，再维护该客户专属产品资料库。
                </div>
              ) : (
                <>
                  {/* 新建 / 编辑客户产品表单 */}
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div><h2 className="text-lg font-semibold text-slate-900">产品资料库</h2><p className="mt-1 text-xs text-slate-500">{clientProducts.length} 件商品 · {clientProducts.reduce((sum, p) => sum + p.assets.filter((a) => a.asset_role !== "ref_video").length, 0)} 份图片素材</p></div>
                    <button type="button" aria-expanded={showProductForm} aria-controls="product-editor" onClick={() => { resetProductForm(); setShowProductForm((v) => !v); }} className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-medium text-white hover:bg-indigo-700"><Plus className="h-4 w-4" />{showProductForm ? "收起表单" : "新增商品"}</button>
                  </div>
                  {showProductForm && <form id="product-editor" onSubmit={handleSaveProduct} className="scroll-mt-24 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-3">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-semibold text-slate-900 flex items-center gap-1.5">
                        <Package className="h-4 w-4 text-indigo-600" />
                        {editingProductId
                          ? `正在编辑产品 #${editingProductId}`
                          : "新增商品资料"}
                      </span>
                      {editingProductId && (
                        <button type="button" onClick={resetProductForm} className="text-xs text-slate-500 underline">
                          取消编辑，改为新建
                        </button>
                      )}
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                      <input
                        aria-label="商品名称"
                        required
                        value={prodName}
                        onChange={(e) => setProdName(e.target.value)}
                        placeholder="商品名称（如：汽车内饰泡沫清洁剂 500ml）*"
                        className="rounded-lg border border-slate-300 px-3 py-2 text-xs"
                      />
                      <input
                        aria-label="商品 SKU"
                        value={prodSku}
                        onChange={(e) => setProdSku(e.target.value)}
                        placeholder="SKU 编码（留空自动生成）"
                        className="rounded-lg border border-slate-300 px-3 py-2 text-xs"
                      />
                      <input
                        aria-label="商品类目"
                        value={prodCategory}
                        onChange={(e) => setProdCategory(e.target.value)}
                        placeholder="商品类目（如：汽车清洁 / 汽配养护）"
                        className="rounded-lg border border-slate-300 px-3 py-2 text-xs"
                      />
                    </div>
                    <textarea
                      aria-label="商品介绍与卖点"
                      rows={2}
                      value={prodDesc}
                      onChange={(e) => setProdDesc(e.target.value)}
                      placeholder="商品详细介绍与核心卖点（如：中性温和配方不伤真皮、一喷一擦免水洗去油膜、适用仪表台/座椅/轮毂...）"
                      className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
                    />
                    <input
                      aria-label="品牌视觉规范"
                      value={prodBrandGuide}
                      onChange={(e) => setProdBrandGuide(e.target.value)}
                      placeholder="品牌视觉与锁品规范（可选，如：保持瓶身白色+蓝色喷头及正面 Logo 清晰不变形）"
                      className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
                    />
                    <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                      <div className="flex flex-wrap items-center gap-3">
                        <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-indigo-300 bg-indigo-50 px-3 py-1.5 text-xs font-medium text-indigo-800 hover:bg-indigo-100">
                          <ImagePlus className="h-3.5 w-3.5" />
                          {prodFiles.length > 0 ? `已选 ${prodFiles.length} 张商品实拍图` : "批量选择商品实拍图（最多14张）"}
                          <input
                            type="file"
                            accept="image/*"
                            multiple
                            className="hidden"
                            onChange={(e) => setProdFiles(Array.from(e.target.files || []).slice(0, 14))}
                          />
                        </label>
                        <label className="inline-flex items-center gap-1.5 text-xs text-slate-700 cursor-pointer">
                          <input
                            type="checkbox"
                            checked={prodSyncKb}
                            onChange={(e) => setProdSyncKb(e.target.checked)}
                            className="rounded border-slate-300 text-indigo-600"
                          />
                          同步写入该客户知识库（AI 写脚本自动检索）
                        </label>
                      </div>
                      <button
                        type="submit"
                        disabled={prodSaving}
                        className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
                      >
                        {prodSaving ? "正在保存与上传..." : editingProductId ? "保存产品修改" : "保存到客户产品库"}
                      </button>
                    </div>
                  </form>}

                  {/* 客户专属产品卡片列表 */}
                  <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
                    <div className="flex flex-wrap items-center gap-3 border-b border-slate-100 pb-4">
                      <label className="relative min-w-0 flex-1 basis-48">
                        <Search className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-400" />
                        <input aria-label="搜索产品" value={productSearch} onChange={(e) => setProductSearch(e.target.value)} placeholder="搜索商品名称、SKU 或卖点" className="w-full rounded-lg border border-slate-200 bg-slate-50 py-2.5 pl-9 pr-3 text-sm" />
                      </label>
                      <select aria-label="商品类目筛选" value={productCategoryFilter} onChange={(e) => setProductCategoryFilter(e.target.value)} className="max-w-full rounded-lg border border-slate-200 bg-white px-3 py-2.5 text-sm">
                        <option value="">全部类目</option>
                        {productCategories.map((c) => <option value={c} key={c}>{c}</option>)}
                      </select>
                      <label className="flex items-center gap-2 text-xs text-slate-500">每页
                        <select aria-label="每页商品数量" value={productPageSize} onChange={(e) => setProductPageSize(Number(e.target.value))} className="rounded-lg border border-slate-200 bg-white p-2 text-sm text-slate-700">
                          {[12, 24, 48].map((n) => <option key={n} value={n}>{n} 件</option>)}
                        </select>
                      </label>
                    </div>
                    {productsLoading ? (
                      <div role="status" aria-label="加载商品" className="grid gap-4 xl:grid-cols-2">{[1,2,3,4].map((n) => <div key={n} className="h-56 animate-pulse rounded-xl bg-slate-100" />)}</div>
                    ) : filteredProducts.length === 0 ? (
                      <div className="rounded-xl bg-slate-50 px-4 py-12 text-center text-sm text-slate-500">
                        <Package className="mx-auto mb-3 h-8 w-8 text-slate-300" />
                        {clientProducts.length === 0 ? "还没有商品，点击「新增商品」上传第一份产品资料。" : "没有匹配的商品，试试其他关键词或清除筛选。"}
                        {clientProducts.length > 0 && <button type="button" onClick={() => { setProductSearch(""); setProductCategoryFilter(""); }} className="mt-3 block w-full text-indigo-600 hover:underline">清除筛选</button>}
                      </div>
                    ) : (
                      <div className="grid min-w-0 grid-cols-1 gap-4 xl:grid-cols-2" data-testid="product-grid">
                        {pagedProducts.map((p) => {
                          const imgs = p.assets.filter((a) => a.asset_role !== "ref_video");
                          return (
                            <article key={p.id} data-testid="product-card" className="min-w-0 rounded-xl border border-slate-200 bg-white p-4 space-y-3 transition-colors hover:border-indigo-300">
                              <div className="flex min-w-0 flex-col items-start gap-3 sm:flex-row">
                                {imgs[0] ? (
                                  <img
                                    src={mediaUrl(imgs[0].media_url)}
                                    alt={p.name}
                                    loading="lazy"
                                    className="h-20 w-20 rounded-lg object-contain border border-slate-100 shrink-0 bg-slate-50"
                                  />
                                ) : (
                                  <div className="h-20 w-20 rounded-lg border border-dashed border-slate-300 bg-white flex items-center justify-center text-xs text-slate-400 shrink-0">
                                    无图
                                  </div>
                                )}
                                <div className="min-w-0 w-full flex-1 space-y-1">
                                  <div className="flex min-w-0 items-start justify-between gap-2">
                                    <div title={p.name} className="min-w-0 flex-1 break-words text-sm font-semibold leading-5 text-slate-900 line-clamp-2">{p.name.replace(/^【TikTokShopHolidayHaul】\s*/, "")}</div>
                                    <div className="flex items-center gap-1 shrink-0">
                                      <button
                                        type="button"
                                        title="编辑产品"
                                        onClick={() => {
                                          setShowProductForm(true);
                                          setEditingProductId(p.id);
                                          setProdName(p.name);
                                          setProdSku(p.sku);
                                          setProdCategory(p.category);
                                          setProdDesc(p.description);
                                          setProdBrandGuide(p.brand_guidelines);
                                          setProdFiles([]);
                                          requestAnimationFrame(() => document.getElementById("product-editor")?.scrollIntoView({ behavior: "smooth", block: "start" }));
                                        }}
                                        className="rounded p-1 text-slate-500 hover:bg-indigo-50 hover:text-indigo-600"
                                      >
                                        <Pencil className="h-3.5 w-3.5" />
                                      </button>
                                      <button
                                        type="button"
                                        title="删除产品"
                                        onClick={async () => {
                                          if (!window.confirm(`确定删除产品「${p.name}」吗？`)) return;
                                          await api.deleteProduct(p.id);
                                          await loadClientProducts(selectedClient.id);
                                        }}
                                        className="rounded p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                                      >
                                        <Trash2 className="h-3.5 w-3.5" />
                                      </button>
                                    </div>
                                  </div>
                                  <div className="break-words font-mono text-xs text-slate-500">
                                    {p.sku}
                                  </div>
                                  <p className="break-words text-xs text-slate-500 line-clamp-1">{p.category} · {imgs.length} 张图片</p>
                                </div>
                              </div>
                              <p className="min-h-10 break-words text-xs leading-5 text-slate-500 line-clamp-2">{p.description || "暂无卖点描述"}</p>

                              {/* 缩略图条 + 追加图片 + 删单图 */}
                              <div className="flex min-w-0 items-center gap-1.5 overflow-x-auto pb-1">
                                {imgs.slice(0, 6).map((a) => (
                                  <div key={a.id} className="relative group shrink-0">
                                    <img
                                      src={mediaUrl(a.media_url)}
                                      alt=""
                                      loading="lazy"
                                      className="h-10 w-10 rounded object-cover border border-slate-200 bg-white"
                                    />
                                    <button
                                      type="button"
                                      title="删除此图"
                                      onClick={async () => {
                                        await api.deleteProductAsset(p.id, a.id);
                                        await loadClientProducts(selectedClient.id);
                                      }}
                                      className="absolute -top-1 -right-1 flex h-4 w-4 items-center justify-center rounded-full bg-rose-600 text-[9px] text-white opacity-0 transition-opacity group-hover:opacity-100 focus-visible:opacity-100"
                                    >
                                      ×
                                    </button>
                                  </div>
                                ))}
                                <label className="h-10 px-2 rounded border border-dashed border-indigo-300 bg-white text-[10px] font-medium text-indigo-700 flex items-center cursor-pointer hover:bg-indigo-50 shrink-0">
                                  +加图
                                  <input
                                    type="file"
                                    accept="image/*"
                                    multiple
                                    className="hidden"
                                    onChange={async (e) => {
                                      const fs = Array.from(e.target.files || []);
                                      if (fs.length === 0) return;
                                      await api.uploadProductAssets(p.id, fs, fs.map(() => "detail"));
                                      await loadClientProducts(selectedClient.id);
                                      e.target.value = "";
                                    }}
                                  />
                                </label>
                              </div>

                              {/* 一键带参直达五大工作台复用该产品 */}
                              <div className="flex flex-wrap gap-1.5 pt-1 border-t border-slate-200/70">
                                <Link
                                  href={`/create?client_id=${selectedClient.id}&product_id=${p.id}`}
                                  className="rounded-md bg-indigo-600 px-2.5 py-1 text-[10px] font-semibold text-white hover:bg-indigo-700"
                                >
                                  去拍单品视频
                                </Link>
                                <Link
                                  href={`/drama?product_id=${p.id}`}
                                  className="rounded-md bg-white border border-slate-300 px-2.5 py-1 text-[10px] font-medium text-slate-700 hover:bg-slate-100"
                                >
                                  去拍剧情短剧
                                </Link>
                                <Link
                                  href={`/slideshow?product_id=${p.id}`}
                                  className="rounded-md bg-white border border-slate-300 px-2.5 py-1 text-[10px] font-medium text-slate-700 hover:bg-slate-100"
                                >
                                  去做图文视频
                                </Link>
                                <Link
                                  href={`/smart-edit?product_id=${p.id}`}
                                  className="rounded-md bg-white border border-slate-300 px-2.5 py-1 text-[10px] font-medium text-slate-700 hover:bg-slate-100"
                                >
                                  去智能剪辑
                                </Link>
                              </div>
                            </article>
                          );
                        })}
                      </div>
                    )}
                    {!productsLoading && filteredProducts.length > 0 && <nav aria-label="商品分页" className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 pt-4">
                      <p aria-live="polite" className="text-xs tabular-nums text-slate-500">共 {filteredProducts.length} 件，显示 {(currentProductPage - 1) * productPageSize + 1}–{Math.min(currentProductPage * productPageSize, filteredProducts.length)} 件</p>
                      <div className="flex flex-wrap items-center gap-1">
                        <button type="button" aria-label="上一页商品" disabled={currentProductPage === 1} onClick={() => setProductPage(currentProductPage - 1)} className="rounded-lg border border-slate-200 p-2 text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-35"><ChevronLeft className="h-4 w-4" /></button>
                        {Array.from({ length: productPageCount }, (_, i) => i + 1).filter((page) => page === 1 || page === productPageCount || Math.abs(page - currentProductPage) <= 1).map((page, i, pages) => <span key={page} className="inline-flex items-center gap-1">
                          {i > 0 && page - pages[i - 1] > 1 && <span className="px-1 text-slate-400">…</span>}
                          <button type="button" aria-label={`商品第 ${page} 页`} aria-current={page === currentProductPage ? "page" : undefined} onClick={() => setProductPage(page)} className={`h-9 min-w-9 rounded-lg px-2 text-xs font-medium tabular-nums ${page === currentProductPage ? "bg-indigo-600 text-white" : "text-slate-600 hover:bg-slate-100"}`}>{page}</button>
                        </span>)}
                        <button type="button" aria-label="下一页商品" disabled={currentProductPage === productPageCount} onClick={() => setProductPage(currentProductPage + 1)} className="rounded-lg border border-slate-200 p-2 text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-35"><ChevronRight className="h-4 w-4" /></button>
                      </div>
                    </nav>}
                  </div>

                  {/* 历史未归属商品认领区（平滑迁移老数据） */}
                  {unassignedProducts.length > 0 && (
                    <div className="rounded-2xl border border-amber-200 bg-amber-50/50 p-4 space-y-2.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-amber-950">
                          历史未归属商品（{unassignedProducts.length} 个）— 可一键认领归属到「{selectedClient.name}」
                        </span>
                        <button
                          type="button"
                          onClick={async () => {
                            await api.claimProductsToClient(
                              selectedClient.id,
                              unassignedProducts.map((u) => u.id)
                            );
                            await loadClientProducts(selectedClient.id);
                            setNotice(`已将 ${unassignedProducts.length} 个历史商品归属到「${selectedClient.name}」`);
                          }}
                          className="rounded-lg bg-amber-600 px-3 py-1 text-[11px] font-semibold text-white hover:bg-amber-700"
                        >
                          全部认领到当前客户
                        </button>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        {unassignedProducts.slice(0, 8).map((u) => (
                          <button
                            key={u.id}
                            type="button"
                            onClick={async () => {
                              await api.claimProductsToClient(selectedClient.id, [u.id]);
                              await loadClientProducts(selectedClient.id);
                              setNotice(`已认领「${u.name}」到「${selectedClient.name}」`);
                            }}
                            className="rounded-lg border border-amber-300 bg-white px-2.5 py-1 text-[11px] text-amber-900 hover:bg-amber-100"
                          >
                            + 认领 #{u.id} {u.name}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>
          )}

          {activeTab === "kb" && (
            <div className="space-y-4">
              {!selectedClient ? (
                <div className="rounded-2xl border border-slate-200 bg-white p-6 text-sm text-slate-500">
                  请先在左侧选择或新建一个出海客户档案。
                </div>
              ) : (
                <>
                  {/* 混合检索测试 */}
                  <form onSubmit={handleSearch} className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
                    <div className="text-xs font-semibold text-slate-800 flex items-center justify-between">
                      <span>统一无头混合检索（同时召回「{selectedClient.name}」私有资料 + 美区风控共享库）</span>
                      {searchEngine && (
                        <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] text-emerald-700">
                          命中引擎：{searchEngine}
                        </span>
                      )}
                    </div>
                    <div className="flex gap-2">
                      <input
                        value={searchQuery}
                        onChange={(e) => setSearchQuery(e.target.value)}
                        placeholder="输入产品卖点、FDA、退货、防飞溅、AHR 等关键词测试召回..."
                        className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm"
                      />
                      <button
                        type="submit"
                        className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-4 py-2 text-xs font-semibold text-white hover:bg-slate-800"
                      >
                        <Search className="h-3.5 w-3.5" />
                        检索验证
                      </button>
                    </div>
                    {searchHits.length > 0 && (
                      <div className="space-y-2 pt-1">
                        {searchHits.map((h, i) => (
                          <div key={i} className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs space-y-1">
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-semibold text-slate-900">{h.title}</span>
                              <span className="text-[10px] text-indigo-700 bg-indigo-50 px-2 py-0.5 rounded-full">
                                {h.source} · 相关度 {h.score}
                              </span>
                            </div>
                            <p className="text-slate-600 whitespace-pre-wrap leading-relaxed">{h.snippet}</p>
                          </div>
                        ))}
                      </div>
                    )}
                  </form>

                  {/* 录入/上传文档 */}
                  <form onSubmit={handleAddDoc} className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-slate-800 flex items-center gap-1.5">
                        <FilePlus2 className="h-4 w-4 text-indigo-600" />
                        向「{selectedClient.name}」专属知识库添加资料
                      </span>
                      <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-indigo-300 bg-indigo-50 px-3 py-1.5 text-xs font-medium text-indigo-800 hover:bg-indigo-100">
                        <Upload className="h-3.5 w-3.5" />
                        上传 Word / PDF / Excel / PPT / TXT
                        <input
                          type="file"
                          accept=".pdf,.doc,.docx,.xlsx,.xlsm,.pptx,.md,.txt,.csv,.json,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/vnd.openxmlformats-officedocument.presentationml.presentation"
                          className="hidden"
                          onChange={(e) => {
                            handleUploadDocFile(e.target.files?.[0]);
                            e.target.value = "";
                          }}
                        />
                      </label>
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                      <select
                        value={docCategory}
                        onChange={(e) => setDocCategory(e.target.value)}
                        className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs"
                      >
                        {KB_CATEGORIES.map((k) => (
                          <option key={k.value} value={k.value}>
                            {k.label}
                          </option>
                        ))}
                      </select>
                      <input
                        required
                        value={docTitle}
                        onChange={(e) => setDocTitle(e.target.value)}
                        placeholder="文档标题（如：SKU-01 电动指甲刀核心卖点与实测参数）"
                        className="sm:col-span-2 rounded-lg border border-slate-300 px-3 py-2 text-xs"
                      />
                    </div>
                    <textarea
                      required
                      rows={3}
                      value={docContent}
                      onChange={(e) => setDocContent(e.target.value)}
                      placeholder="粘贴产品参数、美区买家高频差评痛点、FDA/COA 资质摘要或爆款 Hook..."
                      className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
                    />
                    <button
                      type="submit"
                      className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700"
                    >
                      保存到客户专属知识库
                    </button>
                  </form>

                  {/* 已有客户文档列表 */}
                  <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm space-y-2.5">
                    <div className="text-xs font-semibold text-slate-800">
                      已入库文档 ({clientDocs.length})
                    </div>
                    {clientDocs.length === 0 ? (
                      <div className="text-xs text-slate-400">暂无专属文档，请在上方录入或上传。</div>
                    ) : (
                      clientDocs.map((d) => (
                        <div key={d.id} className="rounded-xl border border-slate-200 p-3 flex items-start justify-between gap-3">
                          <div className="space-y-1 min-w-0">
                            <div className="flex items-center gap-2">
                              <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                                {d.category}
                              </span>
                              <span className="text-xs font-semibold text-slate-900">{d.title}</span>
                            </div>
                            <p className="text-[11px] text-slate-600 line-clamp-2">{d.content_text}</p>
                          </div>
                          <button
                            type="button"
                            onClick={async () => {
                              await api.deleteClientKbDoc(selectedClient.id, d.id);
                              setClientDocs((prev) => prev.filter((x) => x.id !== d.id));
                            }}
                            className="rounded-md p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      ))
                    )}
                  </div>
                </>
              )}
            </div>
          )}

          {activeTab === "stores" && selectedClient && (
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
              <div className="text-sm font-semibold text-slate-900">
                「{selectedClient.name}」旗下多海外店铺防关联隔离表（对应美区风控 §4.3 / §9.1–9.3）
              </div>
              <form onSubmit={handleAddStore} className="grid grid-cols-1 sm:grid-cols-5 gap-2.5">
                <input
                  required
                  value={storeName}
                  onChange={(e) => setStoreName(e.target.value)}
                  placeholder="店铺名称（如：US-TK-主店1）"
                  className="rounded-lg border border-slate-300 px-3 py-2 text-xs"
                />
                <select
                  value={storePlatform}
                  onChange={(e) => setStorePlatform(e.target.value as typeof storePlatform)}
                  className="rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs"
                >
                  <option value="tiktok_us">TikTok Shop 美区</option>
                  <option value="amazon_us">Amazon 美区</option>
                  <option value="tiktok_global">TikTok 其他海外站</option>
                </select>
                <input
                  value={storeProxyTag}
                  onChange={(e) => setStoreProxyTag(e.target.value)}
                  placeholder="独立住宅 IP / 指纹容器标签"
                  className="rounded-lg border border-slate-300 px-3 py-2 text-xs"
                />
                <input
                  type="number"
                  min={1}
                  max={20}
                  value={storeDailyLimit}
                  onChange={(e) => setStoreDailyLimit(Number(e.target.value))}
                  placeholder="日发上限"
                  className="rounded-lg border border-slate-300 px-3 py-2 text-xs"
                />
                <button
                  type="submit"
                  className="rounded-lg bg-indigo-600 px-3 py-2 text-xs font-semibold text-white hover:bg-indigo-700"
                >
                  添加店铺
                </button>
              </form>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                {selectedClient.stores.map((s) => (
                  <div key={s.id} className="rounded-xl border border-slate-200 bg-slate-50 p-3.5 text-xs space-y-1">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-slate-900">{s.store_name}</span>
                      <span className="rounded-full bg-indigo-100 px-2 py-0.5 text-[10px] font-semibold text-indigo-700">
                        {s.platform}
                      </span>
                    </div>
                    <div className="text-slate-600">隔离环境标签：{s.proxy_profile_tag || "待配置独立静态住宅 IP"}</div>
                    <div className="text-slate-500">每日自动发布上限：{s.daily_post_limit} 条/日（防 CHR 超发限流）</div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {activeTab === "edge" && selectedClient && (
            <div className="space-y-4">
              {/* 客户端本地 Google Flow 自助配对与登录入口 */}
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-indigo-200 bg-indigo-50/70 p-4 shadow-sm">
                <div className="space-y-0.5">
                  <div className="text-xs font-semibold text-indigo-950">
                    「{selectedClient.name}」本地 Google Flow 登录与额度接入
                  </div>
                  <div className="text-[11px] text-indigo-700">
                    支持生成 6 位配对码自助连接本机、远程一键唤起本机 Chrome 登录 Google Flow、查看剩余积分与切换多账号。
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setGflowModalOpen(true)}
                  className="rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-indigo-700"
                >
                  管理 / 登录本地 Google Flow
                </button>
              </div>

              <LocalGFlowModal
                open={gflowModalOpen}
                onClose={() => {
                  setGflowModalOpen(false);
                  loadEdgeData(selectedClient.id);
                }}
                clientId={selectedClient.id}
              />

              {/* 绑定客户 Mac mini 轻节点 */}
              <form
                onSubmit={async (e) => {
                  e.preventDefault();
                  setError("");
                  setNotice("");
                  try {
                    await api.registerEdgeNode({
                      machine_id: edgeMachineId.trim(),
                      client_id: selectedClient.id,
                      node_name: edgeNodeName.trim() || `${selectedClient.name} Mac mini`,
                      local_storage_policy: edgeStoragePolicy,
                    });
                    setEdgeMachineId("");
                    await loadEdgeData(selectedClient.id);
                    setNotice("已将 Mac mini 硬件指纹绑定到当前客户（平台跑在中心服务器，客户机仅运行轻量 Edge Agent）");
                  } catch (err) {
                    setError(err instanceof Error ? err.message : "绑定节点失败");
                  }
                }}
                className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm space-y-3"
              >
                <div className="text-xs font-semibold text-slate-900 flex items-center gap-1.5">
                  <Cpu className="h-4 w-4 text-indigo-600" />
                  为「{selectedClient.name}」绑定专属 Mac mini 轻节点（本地渲染算力 + 多店铺防关联发布 + 私有本地存储）
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-4 gap-2.5">
                  <input
                    required
                    value={edgeMachineId}
                    onChange={(e) => setEdgeMachineId(e.target.value)}
                    placeholder="Mac mini 硬件指纹 (mac-...)*"
                    className="rounded-lg border border-slate-300 px-3 py-2 text-xs"
                  />
                  <input
                    value={edgeNodeName}
                    onChange={(e) => setEdgeNodeName(e.target.value)}
                    placeholder="节点别名"
                    className="rounded-lg border border-slate-300 px-3 py-2 text-xs"
                  />
                  <select
                    value={edgeStoragePolicy}
                    onChange={(e) => setEdgeStoragePolicy(e.target.value as "local_only" | "sync_preview")}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs"
                  >
                    <option value="local_only">仅存客户本机硬盘（成片不出机）</option>
                    <option value="sync_preview">同步回传预览成片至中心平台</option>
                  </select>
                  <button
                    type="submit"
                    className="rounded-lg bg-indigo-600 px-3 py-2 text-xs font-semibold text-white hover:bg-indigo-700"
                  >
                    绑定 Mac mini
                  </button>
                </div>
              </form>

              {/* 已绑定轻节点列表 */}
              <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm space-y-2.5">
                <div className="text-xs font-semibold text-slate-800">已绑定 Mac mini 轻节点 ({edgeNodes.length})</div>
                {edgeNodes.length === 0 ? (
                  <div className="text-xs text-slate-400">尚未绑定 Mac mini 轻节点。</div>
                ) : (
                  edgeNodes.map((n) => (
                    <div key={n.id} className="rounded-xl border border-slate-200 bg-slate-50 p-3 flex flex-wrap items-center justify-between gap-2 text-xs">
                      <div className="space-y-0.5">
                        <div className="font-semibold text-slate-900 flex items-center gap-2">
                          <span>{n.node_name}</span>
                          <span
                            className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                              n.status === "online"
                                ? "bg-emerald-100 text-emerald-800"
                                : n.status === "revoked"
                                  ? "bg-rose-100 text-rose-800"
                                  : "bg-slate-200 text-slate-700"
                            }`}
                          >
                            {n.status}
                          </span>
                          <span className="rounded bg-indigo-50 px-1.5 py-0.5 text-[10px] text-indigo-700">
                            {n.local_storage_policy === "local_only" ? "成片仅存本机" : "回传预览"}
                          </span>
                        </div>
                        <div className="text-[11px] text-slate-500">
                          指纹：{n.machine_id} · 保险箱：{n.vault_root_hint} · 最近心跳：{n.last_heartbeat_at || "尚未连接"}
                        </div>
                      </div>
                      <div className="flex gap-1.5">
                        {n.status !== "revoked" ? (
                          <button
                            type="button"
                            onClick={async () => {
                              await api.revokeEdgeNode(n.machine_id, "管理员远程停用");
                              await loadEdgeData(selectedClient.id);
                            }}
                            className="rounded-lg border border-rose-300 bg-rose-50 px-2.5 py-1 text-[11px] font-medium text-rose-700 hover:bg-rose-100"
                          >
                            远程一键吊销
                          </button>
                        ) : (
                          <button
                            type="button"
                            onClick={async () => {
                              await api.restoreEdgeNode(n.machine_id);
                              await loadEdgeData(selectedClient.id);
                            }}
                            className="rounded-lg border border-emerald-300 bg-emerald-50 px-2.5 py-1 text-[11px] font-medium text-emerald-700 hover:bg-emerald-100"
                          >
                            恢复授权
                          </button>
                        )}
                      </div>
                    </div>
                  ))
                )}
              </div>

              {/* 下发边端渲染 / 多店铺防关联发布任务 */}
              <form
                onSubmit={async (e) => {
                  e.preventDefault();
                  setError("");
                  setNotice("");
                  try {
                    await api.createEdgeJob({
                      client_id: selectedClient.id,
                      job_type: edgeJobType,
                      title: edgeJobTitle.trim(),
                      store_id: edgeJobType === "store_publish" && edgeJobStoreId !== "" ? Number(edgeJobStoreId) : null,
                      payload: { caption: edgeJobTitle.trim(), duration_sec: 4 },
                    });
                    setEdgeJobTitle("");
                    await loadEdgeData(selectedClient.id);
                    setNotice("已派发到该客户 Mac mini 专属边端队列，轻节点将在几秒内自动拉取执行！");
                  } catch (err) {
                    setError(err instanceof Error ? err.message : "派发边端任务失败");
                  }
                }}
                className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm space-y-3"
              >
                <div className="text-xs font-semibold text-slate-800">
                  向「{selectedClient.name}」Mac mini 下发边端任务（发布任务自动过美区风控与日发上限检查）
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-4 gap-2.5">
                  <select
                    value={edgeJobType}
                    onChange={(e) => setEdgeJobType(e.target.value as "render_video" | "store_publish")}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs"
                  >
                    <option value="render_video">本地视频渲染 (Mac mini 算力)</option>
                    <option value="store_publish">多店铺防关联发布 (独立 IP)</option>
                  </select>
                  {edgeJobType === "store_publish" && (
                    <select
                      required
                      value={edgeJobStoreId}
                      onChange={(e) => setEdgeJobStoreId(e.target.value ? Number(e.target.value) : "")}
                      className="rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs"
                    >
                      <option value="">选择目标海外店铺 *</option>
                      {selectedClient.stores.map((s) => (
                        <option key={s.id} value={s.id}>
                          {s.store_name} ({s.platform} · 日限{s.daily_post_limit})
                        </option>
                      ))}
                    </select>
                  )}
                  <input
                    required
                    value={edgeJobTitle}
                    onChange={(e) => setEdgeJobTitle(e.target.value)}
                    placeholder={edgeJobType === "store_publish" ? "发布标题/英文文案（自动美区合规检测）" : "本地渲染任务名称"}
                    className={`${edgeJobType === "store_publish" ? "" : "sm:col-span-2"} rounded-lg border border-slate-300 px-3 py-2 text-xs`}
                  />
                  <button
                    type="submit"
                    className="rounded-lg bg-slate-900 px-3 py-2 text-xs font-semibold text-white hover:bg-slate-800"
                  >
                    派发至 Mac mini
                  </button>
                </div>

                {edgeJobs.length > 0 && (
                  <div className="space-y-1.5 pt-2 border-t border-slate-100">
                    {edgeJobs.slice(0, 8).map((j) => (
                      <div key={j.id} className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-[11px] flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <span className="font-semibold text-slate-900">#{j.id} [{j.job_type}] {j.title}</span>
                          <div className="text-slate-500">
                            {j.progress_message}
                            {j.local_output_path ? ` · 本机路径: ${j.local_output_path}` : ""}
                          </div>
                        </div>
                        <span className="rounded-full bg-white border border-slate-200 px-2 py-0.5 font-semibold text-slate-700">
                          {j.status} ({j.progress_pct}%)
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </form>
            </div>
          )}

          {activeTab === "policies" && (
            <div className="space-y-3">
              {sharedPolicies.map((p) => (
                <div key={p.id} className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-sm font-bold text-slate-900">{p.title}</h3>
                    <div className="flex flex-wrap gap-1">
                      {p.tags.map((tg) => (
                        <span key={tg} className="rounded-full bg-amber-50 border border-amber-200 px-2 py-0.5 text-[10px] font-medium text-amber-800">
                          {tg}
                        </span>
                      ))}
                    </div>
                  </div>
                  <p className="text-xs text-slate-700 whitespace-pre-wrap leading-relaxed">{p.content_text}</p>
                </div>
              ))}
            </div>
          )}

          {activeTab === "preflight" && (
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
              <div className="text-sm font-semibold text-slate-900">
                美区 TikTok 创作前 6 道风控红线实时预检（拦截药用功效 / 禁售成分 / 母婴童模 / 站外 PII 引流 / 货不对板夸大）
              </div>
              <form onSubmit={handleRunPreflight} className="space-y-3">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <input
                    value={pfProductName}
                    onChange={(e) => setPfProductName(e.target.value)}
                    placeholder="商品名称（可选）"
                    className="rounded-lg border border-slate-300 px-3 py-2 text-xs"
                  />
                  <select
                    value={pfCategory}
                    onChange={(e) => setPfCategory(e.target.value)}
                    className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs"
                  >
                    {PRODUCT_CATEGORIES.map((c) => (
                      <option key={c.value} value={c.value}>
                        {c.label}
                      </option>
                    ))}
                  </select>
                </div>
                <textarea
                  rows={4}
                  value={pfText}
                  onChange={(e) => setPfText(e.target.value)}
                  placeholder="粘贴即将投入生成的英文/中文口播脚本、字幕或卖点描述..."
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
                />
                <button
                  type="submit"
                  disabled={pfLoading}
                  className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
                >
                  {pfLoading ? "正在扫描 6 大美区红线..." : "执行美区 TikTok 合规预检"}
                </button>
              </form>

              {pfResult && (
                <div
                  className={`rounded-xl border p-4 space-y-3 ${
                    pfResult.passed
                      ? "border-emerald-200 bg-emerald-50/50"
                      : "border-rose-200 bg-rose-50/60"
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2 text-sm font-bold">
                      {pfResult.passed ? (
                        <CheckCircle2 className="h-5 w-5 text-emerald-600" />
                      ) : (
                        <AlertTriangle className="h-5 w-5 text-rose-600" />
                      )}
                      <span>
                        合规评分：{pfResult.score} / 100 · 风险等级：{pfResult.risk_level.toUpperCase()}
                      </span>
                    </div>
                    <span className="text-xs font-semibold">
                      {pfResult.passed ? "可放行创作" : "建议修改后再生成视频"}
                    </span>
                  </div>

                  {pfResult.violations.length > 0 && (
                    <div className="space-y-2">
                      {pfResult.violations.map((v, i) => (
                        <div key={i} className="rounded-lg bg-white border border-rose-200 p-3 text-xs space-y-1">
                          <div className="font-semibold text-rose-800">
                            [{v.section_ref}] 命中词：{v.matched_terms.join(" / ")}
                          </div>
                          <div className="text-slate-700">{v.message}</div>
                          <div className="text-emerald-700">修改建议：{v.fix_suggestion}</div>
                        </div>
                      ))}
                    </div>
                  )}

                  {pfResult.required_disclaimers.length > 0 && (
                    <div className="rounded-lg bg-amber-50 border border-amber-200 p-3 text-xs text-amber-900">
                      <div className="font-semibold mb-1">类目法定免责声明提示：</div>
                      {pfResult.required_disclaimers.map((d, i) => (
                        <div key={i}>• {d}</div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
