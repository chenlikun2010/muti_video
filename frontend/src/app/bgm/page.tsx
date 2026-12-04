"use client";

import { useEffect, useState } from "react";
import {
  Check,
  Copy,
  ExternalLink,
  Music,
  Sparkles,
  Trash2,
  Upload,
  Volume2,
} from "lucide-react";
import { api, BgmTrack, FreeAudioCatalog, mediaUrl } from "@/lib/api";

const MOOD_OPTIONS = [
  { tag: "tense_comedy", label: "紧张尴尬（痛点煎熬幕）" },
  { tag: "quirky_twist", label: "俏皮反转（时代变了反转幕）" },
  { tag: "tech_upbeat", label: "科技高燃（神器卖点狂轰幕）" },
  { tag: "romantic_sweet", label: "浪漫甜宠（情感回收结尾幕）" },
  { tag: "warm_daily", label: "日常温馨（通用种草）" },
];

const SFX_OPTIONS = [
  { tag: "sfx_whoosh", label: "转场呼啸 (Whoosh)" },
  { tag: "sfx_ding", label: "叮咚提示 (Ding/Chime)" },
  { tag: "sfx_pop", label: "气泡弹跳 (Pop)" },
  { tag: "sfx_hit", label: "重音冲击 (Impact)" },
  { tag: "sfx_click", label: "清脆按键 (Click)" },
];

export default function BgmLibraryPage() {
  const [tracks, setTracks] = useState<BgmTrack[]>([]);
  const [moodPrompts, setMoodPrompts] = useState<Record<string, string>>({});
  const [catalog, setCatalog] = useState<FreeAudioCatalog | null>(null);

  // AI 原创生成表单（优先 MiniMax Music 2.5，配置允许时自动回退 Lyria）
  const [genName, setGenName] = useState("");
  const [genMood, setGenMood] = useState("romantic_sweet");
  const [genPrompt, setGenPrompt] = useState("");
  const [generating, setGenerating] = useState(false);

  // 批量拖拽上传表单（同时支持 BGM 与 SFX）
  const [uploadKind, setUploadKind] = useState<"bgm" | "sfx">("bgm");
  const [upMood, setUpMood] = useState("warm_daily");
  const [upFiles, setUpFiles] = useState<File[]>([]);
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);

  // 曲库筛选 & 免费推荐面板 Tab
  const [listFilter, setListFilter] = useState<"all" | "bgm" | "sfx">("all");
  const [catalogTab, setCatalogTab] = useState<"youtube" | "mixkit">("youtube");
  const [ytMoodFilter, setYtMoodFilter] = useState<string>("all");
  const [copiedKey, setCopiedKey] = useState<string>("");

  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  const load = () => {
    api.listBgmTracks().then(setTracks).catch(() => {});
  };

  useEffect(() => {
    load();
    api
      .listBgmMoods()
      .then((list) => {
        const m: Record<string, string> = {};
        list.forEach((x) => {
          m[x.mood_tag] = x.default_prompt;
        });
        setMoodPrompts(m);
      })
      .catch(() => {});
    api.getFreeAudioCatalog().then(setCatalog).catch(() => {});
  }, []);

  const handleGenerateAiBgm = async (e: React.FormEvent) => {
    e.preventDefault();
    setMsg("");
    setErr("");
    setGenerating(true);
    try {
      const created = await api.generateBgmTrack({
        name: genName.trim() || `AI原创·${MOOD_OPTIONS.find((m) => m.tag === genMood)?.label || genMood}`,
        mood_tag: genMood,
        prompt: genPrompt.trim() || moodPrompts[genMood] || "",
      });
      setMsg(`原创情绪配乐《${created.name}》已生成并入库，后续所有剧情短剧将自动免费复用！`);
      setGenName("");
      load();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "生成失败");
    } finally {
      setGenerating(false);
    }
  };

  const handleSelectBatchFiles = (fl: FileList | null) => {
    if (!fl) return;
    const valid = Array.from(fl).filter(
      (f) => f.type.startsWith("audio/") || /\.(mp3|wav|m4a|ogg)$/i.test(f.name)
    );
    setUpFiles((prev) => [...prev, ...valid]);
  };

  const handleUploadBatch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (upFiles.length === 0) {
      setErr("请先选择或拖入至少 1 个 MP3 / WAV 音频文件");
      return;
    }
    setMsg("");
    setErr("");
    setUploading(true);
    try {
      const added = await api.uploadBgmBatch(upFiles, upMood, uploadKind);
      setMsg(
        `已成功批量导入 ${added.length} 个免版权${uploadKind === "sfx" ? " SFX 音效" : " BGM 配乐"}（¥0 永久复用）！`
      );
      setUpFiles([]);
      load();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "批量上传失败");
    } finally {
      setUploading(false);
    }
  };

  const handleDelete = async (id: number) => {
    await api.deleteBgmTrack(id);
    load();
  };

  const copyKeyword = (kw: string) => {
    navigator.clipboard?.writeText(kw).catch(() => {});
    setCopiedKey(kw);
    setTimeout(() => setCopiedKey(""), 1600);
  };

  const bgmCount = tracks.filter((t) => !t.mood_tag.startsWith("sfx_")).length;
  const sfxCount = tracks.filter((t) => t.mood_tag.startsWith("sfx_")).length;
  const filteredTracks = tracks.filter((t) => {
    const isSfx = t.mood_tag.startsWith("sfx_");
    if (listFilter === "bgm") return !isSfx;
    if (listFilter === "sfx") return isSfx;
    return true;
  });

  const moodLabel = (tag: string) =>
    MOOD_OPTIONS.find((m) => m.tag === tag)?.label ||
    SFX_OPTIONS.find((s) => s.tag === tag)?.label ||
    tag;

  const sourceLabel = (src: string) => {
    if (src === "lyria_ai") return "MiniMax / Lyria AI原创";
    if (src === "sfx_builtin") return "内置免费 SFX";
    if (src === "sfx_upload") return "导入免版权 SFX";
    if (src === "user_upload") return "本地免版权 BGM";
    return "内置免费 BGM";
  };

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      <div>
        <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
          <Music className="h-6 w-6 text-indigo-600" />
          BGM 情绪曲库 & 免版权 YouTube / Mixkit 音效素材中心
        </h1>
        <p className="text-sm text-slate-500 mt-1">
          支持批量拖拽导入 YouTube Audio Library 免费纯音乐与 Mixkit 商用音效（¥0）+ MiniMax Music 2.5 AI 原创作曲；
          成片混音自动按 EBU R128 测算人声响度差，动态锁定 BGM 于人声下方 -24 dB 绝不抢台词
        </p>
      </div>

      {msg && (
        <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">
          {msg}
        </div>
      )}
      {err && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {err}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* 批量拖拽上传（支持 BGM & SFX） */}
        <form onSubmit={handleUploadBatch} className="rounded-2xl border border-emerald-200 bg-white p-5 space-y-3 shadow-sm">
          <div className="flex items-center justify-between gap-2">
            <div className="font-semibold text-sm text-slate-900 flex items-center gap-2">
              <Upload className="h-4 w-4 text-emerald-600" />
              多文件批量拖拽导入（YouTube / Mixkit / 本地 MP3·WAV，¥0）
            </div>
            <div className="flex gap-1 rounded-lg bg-slate-100 p-0.5 text-xs">
              <button
                type="button"
                onClick={() => {
                  setUploadKind("bgm");
                  setUpMood("warm_daily");
                }}
                className={`rounded-md px-2.5 py-1 font-medium ${
                  uploadKind === "bgm" ? "bg-white text-emerald-700 shadow-sm" : "text-slate-600"
                }`}
              >
                情绪 BGM
              </button>
              <button
                type="button"
                onClick={() => {
                  setUploadKind("sfx");
                  setUpMood("sfx_whoosh");
                }}
                className={`rounded-md px-2.5 py-1 font-medium ${
                  uploadKind === "sfx" ? "bg-white text-indigo-700 shadow-sm" : "text-slate-600"
                }`}
              >
                剪辑 SFX 音效
              </button>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <label className="text-xs text-slate-600 shrink-0">归属分类：</label>
            <select
              value={upMood}
              onChange={(e) => setUpMood(e.target.value)}
              className="flex-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs"
            >
              {(uploadKind === "bgm" ? MOOD_OPTIONS : SFX_OPTIONS).map((m) => (
                <option key={m.tag} value={m.tag}>
                  {m.label}
                </option>
              ))}
            </select>
          </div>

          <label
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragging(false);
              handleSelectBatchFiles(e.dataTransfer.files);
            }}
            className={`flex flex-col items-center justify-center rounded-xl border-2 border-dashed px-4 py-5 cursor-pointer transition ${
              dragging
                ? "border-emerald-500 bg-emerald-50"
                : "border-slate-300 bg-slate-50/70 hover:border-emerald-400"
            }`}
          >
            <Upload className="h-5 w-5 text-emerald-600" />
            <span className="mt-1.5 text-xs font-medium text-slate-700">
              把从 YouTube / Mixkit 下载的多首 MP3 / WAV 一次性拖到这里，或点击多选
            </span>
            <span className="text-[11px] text-slate-400 mt-0.5">
              自动提取文件名作为曲名，自动测算时长，一次入库永久免费复用
            </span>
            <input
              type="file"
              accept="audio/*,.mp3,.wav,.m4a,.ogg"
              multiple
              className="hidden"
              onChange={(e) => handleSelectBatchFiles(e.target.files)}
            />
          </label>

          {upFiles.length > 0 && (
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-2.5 space-y-1 max-h-28 overflow-y-auto">
              <div className="flex items-center justify-between text-[11px] text-slate-600">
                <span>待导入 {upFiles.length} 个文件：</span>
                <button
                  type="button"
                  onClick={() => setUpFiles([])}
                  className="text-rose-600 hover:underline"
                >
                  清空
                </button>
              </div>
              {upFiles.map((f, idx) => (
                <div key={idx} className="text-[11px] text-slate-700 truncate">
                  • {f.name} ({Math.max(1, Math.round(f.size / 1024))} KB)
                </div>
              ))}
            </div>
          )}

          <button
            type="submit"
            disabled={uploading || upFiles.length === 0}
            className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
          >
            <Upload className="h-3.5 w-3.5" />
            {uploading ? "正在批量导入并测算时长..." : `一键批量入库 (${upFiles.length} 个文件)`}
          </button>
        </form>

        {/* MiniMax Music 2.5 / Lyria AI 原创生成 */}
        <form onSubmit={handleGenerateAiBgm} className="rounded-2xl border border-indigo-200 bg-indigo-50/40 p-5 space-y-3">
          <div className="font-semibold text-sm text-indigo-900 flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-indigo-600" />
            MiniMax Music 2.5 / AI 原创纯音乐生成（生成一次，永久免费复用）
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            <input
              value={genName}
              onChange={(e) => setGenName(e.target.value)}
              placeholder="曲目名称，如：霸总甜宠钢琴"
              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs"
            />
            <select
              value={genMood}
              onChange={(e) => {
                setGenMood(e.target.value);
                setGenPrompt(moodPrompts[e.target.value] || "");
              }}
              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs"
            >
              {MOOD_OPTIONS.map((m) => (
                <option key={m.tag} value={m.tag}>
                  {m.label}
                </option>
              ))}
            </select>
          </div>
          <textarea
            rows={3}
            value={genPrompt}
            onChange={(e) => setGenPrompt(e.target.value)}
            placeholder="留空则自动使用对应情绪的专业纯音乐编曲提示词（No vocals，当前默认走 MiniMax Music 2.5）"
            className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs"
          />
          <button
            type="submit"
            disabled={generating}
            className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
          >
            <Sparkles className="h-3.5 w-3.5" />
            {generating ? "AI 正在编曲中..." : "生成原创无版权纯音乐配乐"}
          </button>
        </form>
      </div>

      {/* 免版权免费推荐素材指南（YouTube Audio Library + Mixkit SFX） */}
      {catalog && (
        <div className="rounded-2xl border border-slate-200 bg-white shadow-sm overflow-hidden">
          <div className="px-5 py-4 border-b border-slate-100 flex flex-wrap items-center justify-between gap-3">
            <div>
              <div className="font-semibold text-sm text-slate-900">
                免版权免费素材速查（YouTube 音乐库 18 首免署名歌单 + Mixkit 16 个免费商用 SFX）
              </div>
              <div className="text-xs text-slate-500 mt-0.5">
                下载后直接拖入上方「批量拖拽导入」框即可永久入库，全站自动按 -24 dB 相对人声动态混音
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <a
                href={catalog.youtube_studio_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 rounded-lg bg-rose-50 border border-rose-200 px-3 py-1.5 text-xs font-semibold text-rose-700 hover:bg-rose-100"
              >
                打开 YouTube 免费音乐库
                <ExternalLink className="h-3.5 w-3.5" />
              </a>
              <a
                href={catalog.mixkit_sfx_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 rounded-lg bg-indigo-50 border border-indigo-200 px-3 py-1.5 text-xs font-semibold text-indigo-700 hover:bg-indigo-100"
              >
                打开 Mixkit 免费音效库
                <ExternalLink className="h-3.5 w-3.5" />
              </a>
            </div>
          </div>

          <div className="px-5 pt-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3 bg-slate-50/60">
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => setCatalogTab("youtube")}
                className={`rounded-lg px-3 py-1.5 text-xs font-semibold ${
                  catalogTab === "youtube"
                    ? "bg-slate-900 text-white"
                    : "bg-white border border-slate-200 text-slate-600"
                }`}
              >
                流行免费 BGM（已入库 {tracks.filter((t) => t.source_type === "user_upload").length} 首可试听）
              </button>
              <button
                type="button"
                onClick={() => setCatalogTab("mixkit")}
                className={`rounded-lg px-3 py-1.5 text-xs font-semibold ${
                  catalogTab === "mixkit"
                    ? "bg-slate-900 text-white"
                    : "bg-white border border-slate-200 text-slate-600"
                }`}
              >
                Mixkit 免费商用音效（已入库 {tracks.filter((t) => t.source_type === "sfx_upload").length} 个可试听）
              </button>
            </div>
            {catalogTab === "youtube" && (
              <div className="flex flex-wrap gap-1">
                <button
                  type="button"
                  onClick={() => setYtMoodFilter("all")}
                  className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                    ytMoodFilter === "all" ? "bg-indigo-600 text-white" : "bg-white border border-slate-200 text-slate-600"
                  }`}
                >
                  全部情绪
                </button>
                {MOOD_OPTIONS.map((m) => (
                  <button
                    key={m.tag}
                    type="button"
                    onClick={() => setYtMoodFilter(m.tag)}
                    className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                      ytMoodFilter === m.tag
                        ? "bg-indigo-600 text-white"
                        : "bg-white border border-slate-200 text-slate-600"
                    }`}
                  >
                    {m.label.split("（")[0]}
                  </button>
                ))}
              </div>
            )}
          </div>

          {catalogTab === "youtube" ? (
            <div className="p-4 space-y-4">
              {tracks.filter((t) => !t.mood_tag.startsWith("sfx_") && t.source_type === "user_upload" && (ytMoodFilter === "all" || t.mood_tag === ytMoodFilter)).length > 0 && (
                <div>
                  <div className="text-xs font-semibold text-emerald-700 mb-2">
                    已下载到本库的流行免费 BGM（直接点击下方播放器试听）
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                    {tracks
                      .filter(
                        (t) =>
                          !t.mood_tag.startsWith("sfx_") &&
                          t.source_type === "user_upload" &&
                          (ytMoodFilter === "all" || t.mood_tag === ytMoodFilter)
                      )
                      .map((t) => (
                        <div
                          key={t.id}
                          className="rounded-xl border border-emerald-200 bg-emerald-50/40 p-3 flex flex-col gap-2"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-semibold text-xs text-slate-900 truncate">{t.name}</span>
                            <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-[10px] font-medium text-indigo-700 shrink-0">
                              {moodLabel(t.mood_tag).split("（")[0]} · {t.duration_sec}s
                            </span>
                          </div>
                          <audio controls preload="none" src={mediaUrl(t.audio_url)} className="h-8 w-full" />
                        </div>
                      ))}
                  </div>
                </div>
              )}
              <div>
                <div className="text-[11px] font-medium text-slate-500 mb-2">
                  更多 YouTube Audio Library 热门免署名搜曲参考（下载后拖入上方即可入库）
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2.5 max-h-56 overflow-y-auto">
                  {catalog.youtube_bgm_playlist
                    .filter((x) => ytMoodFilter === "all" || x.mood_tag === ytMoodFilter)
                    .map((item, idx) => (
                      <div
                        key={idx}
                        className="rounded-xl border border-slate-200 bg-slate-50/60 p-3 flex flex-col justify-between gap-2"
                      >
                        <div>
                          <div className="flex items-center justify-between gap-1">
                            <span className="font-semibold text-xs text-slate-900">{item.title}</span>
                            <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-[10px] font-medium text-indigo-700 shrink-0">
                              {item.mood_label.split("（")[0]}
                            </span>
                          </div>
                          <div className="text-[11px] text-slate-500 mt-0.5">{item.artist}</div>
                          <div className="text-[11px] text-slate-600 mt-1">{item.vibe}</div>
                        </div>
                        <div className="flex items-center justify-between gap-2 pt-1 border-t border-slate-200/70">
                          <span className="text-[10px] text-emerald-700 font-medium">{item.license}</span>
                          <button
                            type="button"
                            onClick={() => copyKeyword(item.search_keyword)}
                            className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2 py-0.5 text-[10px] font-medium text-slate-700 hover:bg-slate-100"
                          >
                            {copiedKey === item.search_keyword ? (
                              <>
                                <Check className="h-3 w-3 text-emerald-600" />
                                已复制搜曲词
                              </>
                            ) : (
                              <>
                                <Copy className="h-3 w-3" />
                                复制搜曲词
                              </>
                            )}
                          </button>
                        </div>
                      </div>
                    ))}
                </div>
              </div>
            </div>
          ) : (
            <div className="p-4 space-y-4">
              {tracks.filter((t) => t.source_type === "sfx_upload").length > 0 && (
                <div>
                  <div className="text-xs font-semibold text-emerald-700 mb-2">
                    已下载到本库的 Mixkit 免费商用音效（直接点击下方播放器试听）
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                    {tracks
                      .filter((t) => t.source_type === "sfx_upload")
                      .map((t) => (
                        <div
                          key={t.id}
                          className="rounded-xl border border-amber-200 bg-amber-50/40 p-3 flex flex-col gap-2"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-semibold text-xs text-slate-900 truncate">{t.name}</span>
                            <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-medium text-amber-800 shrink-0">
                              {moodLabel(t.mood_tag)} · {t.duration_sec}s
                            </span>
                          </div>
                          <audio controls preload="none" src={mediaUrl(t.audio_url)} className="h-8 w-full" />
                        </div>
                      ))}
                  </div>
                </div>
              )}
              <div>
                <div className="text-[11px] font-medium text-slate-500 mb-2">
                  更多 Mixkit 免费商用 SFX 分类入口
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-2.5 max-h-56 overflow-y-auto">
                  {catalog.mixkit_sfx_catalog.map((sfx, idx) => (
                    <div
                      key={idx}
                      className="rounded-xl border border-slate-200 bg-slate-50/60 p-3 flex flex-col justify-between gap-1.5"
                    >
                      <div>
                        <div className="flex items-center justify-between gap-1">
                          <span className="font-semibold text-xs text-slate-900">{sfx.name}</span>
                          <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] text-emerald-700 shrink-0">
                            {sfx.category}
                          </span>
                        </div>
                        <div className="text-[11px] text-slate-600 mt-1">{sfx.use_case}</div>
                      </div>
                      <a
                        href={sfx.search_url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 text-[11px] font-semibold text-indigo-600 hover:underline pt-1"
                      >
                        前往 Mixkit 免费下载
                        <ExternalLink className="h-3 w-3" />
                      </a>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      {/* 当前本地可用曲库与音效库列表 */}
      <div className="rounded-2xl border border-slate-200 bg-white shadow-sm overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-100 flex flex-wrap items-center justify-between gap-3">
          <div className="font-semibold text-slate-900">
            本地音频资产库（共 {tracks.length} 个 · BGM {bgmCount} 首 / SFX {sfxCount} 个，自动优先采用最新导入曲目）
          </div>
          <div className="flex gap-1.5 text-xs">
            <button
              type="button"
              onClick={() => setListFilter("all")}
              className={`rounded-lg px-2.5 py-1 font-medium ${
                listFilter === "all" ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-600"
              }`}
            >
              全部 ({tracks.length})
            </button>
            <button
              type="button"
              onClick={() => setListFilter("bgm")}
              className={`rounded-lg px-2.5 py-1 font-medium ${
                listFilter === "bgm" ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-600"
              }`}
            >
              情绪 BGM ({bgmCount})
            </button>
            <button
              type="button"
              onClick={() => setListFilter("sfx")}
              className={`rounded-lg px-2.5 py-1 font-medium ${
                listFilter === "sfx" ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-600"
              }`}
            >
              剪辑 SFX ({sfxCount})
            </button>
          </div>
        </div>
        <div className="divide-y divide-slate-100">
          {filteredTracks.map((b) => {
            const isSfx = b.mood_tag.startsWith("sfx_");
            return (
              <div key={b.id} className="flex flex-wrap items-center justify-between gap-4 px-5 py-3.5">
                <div>
                  <div className="flex items-center gap-2 flex-wrap">
                    {isSfx ? (
                      <Volume2 className="h-3.5 w-3.5 text-amber-600" />
                    ) : (
                      <Music className="h-3.5 w-3.5 text-indigo-600" />
                    )}
                    <span className="font-semibold text-sm text-slate-900">{b.name}</span>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                        isSfx ? "bg-amber-50 text-amber-700" : "bg-indigo-50 text-indigo-700"
                      }`}
                    >
                      {moodLabel(b.mood_tag)}
                    </span>
                    <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] text-slate-500">
                      {sourceLabel(b.source_type)}
                    </span>
                  </div>
                  <div className="text-xs text-slate-400 mt-0.5">时长 {b.duration_sec} 秒</div>
                </div>
                <div className="flex items-center gap-3">
                  <audio controls src={mediaUrl(b.audio_url)} className="h-8 w-56" />
                  <button
                    onClick={() => handleDelete(b.id)}
                    className="rounded-lg p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                  >
                    <Trash2 className="h-4 w-4" />
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
