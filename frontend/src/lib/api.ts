export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/$/, "") ||
  (typeof window !== "undefined" &&
  window.location.hostname !== "localhost" &&
  window.location.hostname !== "127.0.0.1"
    ? window.location.origin
    : "http://127.0.0.1:8000");

export function mediaUrl(path?: string | null): string {
  if (!path) return "";
  if (path.startsWith("http://") || path.startsWith("https://")) return path;
  return `${API_BASE}${path.startsWith("/") ? path : `/${path}`}`;
}

export interface ProductAsset {
  id: number;
  product_id: number;
  asset_role: string;
  original_filename: string;
  local_path: string;
  media_url: string;
  width: number;
  height: number;
  sort_order: number;
}

export interface Product {
  id: number;
  client_id?: number | null;
  client_name?: string;
  sku: string;
  name: string;
  category: string;
  description: string;
  brand_guidelines: string;
  created_at: string;
  assets: ProductAsset[];
}

export interface VideoTemplate {
  id: number;
  code: string;
  name: string;
  platform: string;
  description: string;
  system_prompt: string;
  default_shot_count: number;
  default_render_strategy: string;
}

export interface DramaCharacter {
  id: number;
  task_id?: number | null;
  name: string;
  role_type: string;
  gender: string;
  age_range: string;
  appearance_prompt: string;
  portrait_path?: string | null;
  portrait_url?: string | null;
  voice_provider: "minimax_tts" | "gemini_tts" | "edge_tts";
  voice_id: string;
  voice_style_prompt: string;
  sample_audio_url?: string | null;
  subtitle_color: string;
  is_reusable: boolean;
}

export interface DramaLocation {
  id: number;
  task_id?: number | null;
  name: string;
  location_prompt: string;
  reference_image_path?: string | null;
  reference_image_url?: string | null;
  is_reusable: boolean;
}

export interface ShotDialogue {
  id: number;
  shot_id: number;
  line_order: number;
  character_id?: number | null;
  speaker_name: string;
  text: string;
  emotion_tag: string;
  audio_url?: string | null;
  audio_duration_sec?: string | number | null;
  start_offset_sec: string | number;
}

export interface BgmTrack {
  id: number;
  name: string;
  mood_tag: string;
  source_type: string;
  prompt: string;
  file_path: string;
  audio_url: string;
  duration_sec: string | number;
  is_active: boolean;
  created_at: string;
}

export interface VoiceOption {
  id: string;
  label: string;
  gender: string;
  language?: string;
}

export interface LanguageOption {
  code: string;
  label: string;
  native_name: string;
  english_name: string;
  region_hint: string;
  default_edge_voice: string;
  minimax_language_boost: string;
  is_tiktok_supported: boolean;
}

export interface FemaleHostPreset {
  id: string;
  name: string;
  tagline: string;
  default_minimax_voice: string;
  default_gemini_voice: string;
  default_edge_voice: string;
  appearance_prompt: string;
}

export interface SkillSummary {
  name: string;
  title: string;
  mode: string;
  description: string;
  triggers: string[];
  default_config: Record<string, unknown>;
  reference_files: string[];
  script_files: string[];
}

export interface SkillDetail extends SkillSummary {
  instructions: string;
}

export interface ProviderRoutingStatus {
  priority: string;
  default_video_provider?: "gemini_omni" | "minimax_first" | "minimax_only" | "gflow_first" | "gflow_only";
  default_tts_engine?: "minimax_tts" | "gemini_tts" | "edge_tts";
  hyperframes_available?: boolean;
  prefer_cliproxy_script?: boolean;
  cliproxy_script_model?: string;
  gflow_installed?: boolean;
  gflow_auth_ok?: boolean;
  gflow_status_message?: string;
  minimax_configured: boolean;
  minimax_api_base: string;
  minimax_image_model: string;
  minimax_video_model: string;
  minimax_fl2v_video_model: string;
  minimax_speech_model?: string;
  minimax_music_model?: string;
  gemini_configured: boolean;
  gemini_image_model: string;
  gemini_video_model: string;
  prefer_cliproxy_image?: boolean;
  cliproxy_configured?: boolean;
  cliproxy_api_base?: string;
  cliproxy_image_model?: string;
  cliproxy_fallback_image_model?: string;
  mock_ai_mode: boolean;
  strategy_label: string;
}

export interface FreeAudioCatalog {
  youtube_studio_url: string;
  mixkit_sfx_url: string;
  sfx_categories: Array<{ mood_tag: string; label: string; usage: string }>;
  youtube_bgm_playlist: Array<{
    title: string;
    artist: string;
    mood_tag: string;
    mood_label: string;
    vibe: string;
    search_keyword: string;
    license: string;
  }>;
  mixkit_sfx_catalog: Array<{
    name: string;
    mood_tag: string;
    category: string;
    search_url: string;
    use_case: string;
  }>;
  workflow_tips: string[];
}

export interface AgentQuestionOption {
  value: string;
  label: string;
  recommended?: boolean;
}

export interface AgentQuestion {
  id: string;
  question: string;
  options: AgentQuestionOption[];
}

export interface AgentReferenceImage {
  rel_path: string;
  url: string;
  label: string;
  kind: "product" | "company" | "logo" | "scene" | "other";
  width?: number;
  height?: number;
}

export interface AgentReferenceVideo {
  rel_path: string;
  url: string;
  label: string;
}

export interface AgentChatMessage {
  id: string;
  role: "user" | "assistant";
  created_at: string;
  duration_sec?: number;
  content: string;
  attachments?: AgentReferenceImage[];
  company_name?: string;
  product_name?: string;
  thinking_steps?: Array<{ time: string; step: string; status: string; message: string }>;
  artifacts?: Array<{ type: string; title: string; data: Record<string, unknown> }>;
  questions?: AgentQuestion[];
}

export interface AgentRun {
  id: number;
  user_prompt: string;
  selected_skill: string;
  skill_mode: string;
  product_id?: number | null;
  task_id?: number | null;
  status: string;
  current_stage?: string;
  plan_json: Record<string, unknown>;
  consistency_audit_json: {
    passed?: boolean;
    auto_fixed_count?: number;
    fixes?: string[];
    checks?: Array<{ rule: string; status: string; detail: string }>;
  };
  steps_trace_json: Array<{ time: string; step: string; status: string; message: string }>;
  messages_json?: AgentChatMessage[];
  pending_questions_json?: AgentQuestion[];
  qa_report_json: {
    ok?: boolean;
    av_drift_sec?: number;
    video_duration_sec?: number;
    audio_duration_sec?: number;
    distinct_voice_count?: number;
    portrait_coverage_pct?: number;
    video_url?: string | null;
    problems?: string[];
    lines?: Array<{ name: string; speaker: string; start: number; end: number; peak_db: number; overlaps: string[]; overrun_sec: number }>;
    f0_report?: {
      speaker_count: number;
      speaker_medians: Record<string, number>;
      min_speaker_delta_hz?: number | null;
      distinct_ok: boolean;
      weak_pairs?: Array<{ speaker_a: string; f0_a_hz: number; speaker_b: string; f0_b_hz: number; delta_hz: number }>;
    };
    bgm_gain_db?: number | null;
    qc_inspection?: {
      passed?: boolean;
      black_frames_detected?: boolean;
      black_segments?: Array<{ start_sec: number; end_sec: number; duration_sec: number }>;
      long_silence_detected?: boolean;
      silence_segments?: Array<{ start_sec: number; end_sec: number; duration_sec: number }>;
      integrated_lufs?: number | null;
      contact_sheet_url?: string | null;
      summary_notes?: string[];
    };
    models_used?: Record<string, string[]>;
    deviations?: Array<{ severity: string; title: string; detail: string; suggestion: string }>;
    delivery_report_md?: string;
    delivery_report_url?: string | null;
  };
  created_at: string;
  updated_at: string;
}

export interface VideoShot {
  id: number;
  task_id: number;
  shot_index: number;
  act_number?: number;
  render_mode: "ai_video" | "static_ken_burns";
  duration_sec: number;
  ref_asset_ids_json: number[];
  character_ids_json?: number[];
  location_id?: number | null;
  include_product?: boolean;
  bgm_mood?: string;
  overlay_badge_text?: string;
  use_native_omni_dialogue?: boolean;
  shot_audio_url?: string | null;
  shot_audio_duration_sec?: string | number | null;
  scene_summary: string;
  first_frame_prompt: string;
  last_frame_prompt: string;
  camera_motion_prompt: string;
  audio_sfx_prompt: string;
  narration_text: string;
  reuse_prev_last_frame: boolean;
  first_frame_url?: string | null;
  last_frame_url?: string | null;
  clip_video_url?: string | null;
  status: string;
  cost_usd: string | number;
  dialogues?: ShotDialogue[];
}

export interface VideoTask {
  id: number;
  batch_job_id?: number | null;
  product_id: number;
  product_name: string;
  product_sku: string;
  product_main_image_url: string;
  template_id?: number | null;
  title: string;
  platform: "douyin" | "tiktok";
  language: string;
  aspect_ratio: string;
  resolution: string;
  billing_tier: string;
  render_strategy: string;
  require_frame_review: boolean;
  require_casting_review?: boolean;
  task_mode?: string;
  source_workbench?: "slideshow" | "single_ecom" | "drama_story" | "agent_skill" | "smart_edit";
  agent_run_id?: number | null;
  story_premise?: string;
  tts_engine?: string;
  bgm_mode?: string;
  input_mode: string;
  user_script: string;
  voice_config_json: Record<string, unknown>;
  status: string;
  progress_pct: number;
  progress_message: string;
  retry_count: number;
  error_message?: string | null;
  output_video_url?: string | null;
  output_duration_sec?: string | number | null;
  estimated_cost_usd: string | number;
  actual_cost_usd: string | number;
  created_at: string;
  updated_at: string;
  shots: VideoShot[];
  characters?: DramaCharacter[];
  locations?: DramaLocation[];
}

export interface BatchJob {
  id: number;
  batch_name: string;
  source_type: string;
  platform: string;
  billing_tier: string;
  resolution: string;
  aspect_ratio: string;
  render_strategy: string;
  require_frame_review: boolean;
  budget_cap_usd: string | number;
  estimated_cost_usd: string | number;
  actual_cost_usd: string | number;
  total_tasks: number;
  completed_tasks: number;
  failed_tasks: number;
  status: string;
  created_at: string;
}

export interface CostEstimate {
  task_count: number;
  images_per_task: number;
  ai_video_seconds_per_task: number;
  static_seconds_per_task: number;
  total_duration_per_task: number;
  keyframe_cost_usd: number;
  video_cost_usd: number;
  script_cost_usd: number;
  per_task_usd: number;
  per_task_cny: number;
  total_usd: number;
  total_cny: number;
  tier_label: string;
}

export interface DashboardSummary {
  today_cost_usd: number;
  today_cost_cny: number;
  month_cost_usd: number;
  month_cost_cny: number;
  total_tasks: number;
  completed_tasks: number;
  waiting_review_tasks: number;
  running_tasks: number;
  failed_tasks: number;
  avg_cost_cny: number;
  usd_to_cny_rate: number;
  system_status: {
    database_dialect: string;
    enterprise_mode: boolean;
    api_key_configured: boolean;
    mock_ai_mode: boolean;
    script_model: string;
    image_model: string;
    video_model: string;
    ffmpeg_available: boolean;
    ffmpeg_ass_subtitles: boolean;
    storage_backend: string;
  };
}

export interface SmartEditUploadedMedia {
  rel_path: string;
  url: string;
  filename: string;
  media_kind: "video" | "srt" | "logo" | "product_image";
  duration_sec: number;
  width: number;
  height: number;
  fps: number;
  has_audio: boolean;
}

export interface SmartEditSegment {
  seg_index: number;
  source_index: number;
  source_in_sec: number;
  source_out_sec: number;
  section_label: string;
  spoken_script: string;
  broll_card_title: string;
  broll_card_subtitle: string;
  card_side: "L" | "R";
  zoom_mode: "normal" | "punch_in" | "ken_burns";
  sfx_cue: "auto" | "ping" | "whoosh" | "click" | "pop" | "none";
  reason: string;
  timeline_start_sec?: number;
  timeline_duration_sec?: number;
}

export interface SmartEditJob {
  id: number;
  title: string;
  product_id?: number | null;
  task_id?: number | null;
  product_name: string;
  product_description: string;
  brand_name: string;
  platform: "douyin" | "tiktok" | "youtube";
  aspect_ratio: "9:16" | "16:9" | "1:1";
  resolution: "720p" | "1080p";
  audio_mode: "auto" | "keep_original" | "ai_voiceover";
  tts_engine: string;
  voice_name: string;
  visual_theme: "claude_cyber" | "douyin_punchy" | "cream_minimal" | "studio_luxury";
  bgm_mode: string;
  bgm_track_id?: number | null;
  enable_sfx: boolean;
  target_duration_sec: number;
  source_videos_json: Array<{
    index: number;
    filename: string;
    rel_path: string;
    url: string;
    duration_sec?: number;
    width?: number;
    height?: number;
    has_audio?: boolean;
  }>;
  srt_rel_path?: string | null;
  srt_url?: string | null;
  logo_rel_path?: string | null;
  logo_url?: string | null;
  product_image_rel_paths_json: string[];
  product_image_urls: string[];
  analysis_json: Record<string, unknown>;
  script_plan_json: Record<string, unknown>;
  status: "ANALYZING" | "SCRIPT_READY" | "RENDERING" | "COMPLETED" | "FAILED";
  progress_pct: number;
  progress_message: string;
  error_message?: string | null;
  source_total_duration_sec?: string | number | null;
  rough_cut_url?: string | null;
  output_video_url?: string | null;
  output_duration_sec?: string | number | null;
  deliverables_json: Record<string, unknown>;
  qc_report_json: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

const AUTH_TOKEN_KEY = "aiv_auth_token";

export function getAuthToken(): string {
  if (typeof window === "undefined") return "";
  return window.localStorage.getItem(AUTH_TOKEN_KEY) || "";
}

export function setAuthToken(token: string): void {
  if (typeof window === "undefined") return;
  window.localStorage.setItem(AUTH_TOKEN_KEY, token);
}

export function clearAuthToken(): void {
  if (typeof window === "undefined") return;
  window.localStorage.removeItem(AUTH_TOKEN_KEY);
}

export interface AuthUser {
  id: number;
  username: string;
  display_name: string;
  role: "admin" | "client_user";
  client_id: number | null;
  is_active: boolean;
  last_login_at?: string | null;
}

export interface ClientStore {
  id: number;
  store_name: string;
  platform: "tiktok_us" | "amazon_us" | "tiktok_global";
  region: string;
  proxy_profile_tag: string;
  daily_post_limit: number;
  is_active: boolean;
}

export interface ClientProfile {
  id: number;
  code: string;
  name: string;
  brand_name: string;
  product_category: string;
  target_markets: string[];
  default_languages: string[];
  kb_provider: "builtin_mysql" | "weknora";
  weknora_kb_id?: string | null;
  weknora_configured: boolean;
  compliance_rules: { forbidden_words?: string[] };
  is_active: boolean;
  stores: ClientStore[];
  created_at?: string | null;
}

export interface ClientKbDoc {
  id: number;
  client_id: number | null;
  category: string;
  title: string;
  content_text: string;
  source_type: string;
  weknora_doc_id?: string | null;
  tags: string[];
  is_shared: boolean;
  created_at?: string | null;
}

export interface ComplianceViolation {
  rule_code: string;
  section_ref: string;
  severity: "blocked" | "high" | "medium";
  matched_terms: string[];
  message: string;
  fix_suggestion: string;
}

export interface CompliancePreflightResult {
  passed: boolean;
  risk_level: "low" | "medium" | "high" | "blocked";
  score: number;
  violations: ComplianceViolation[];
  required_disclaimers: string[];
  sanitized_suggestion: string;
}

export interface EdgeNodeInfo {
  id: number;
  machine_id: string;
  client_id: number;
  node_name: string;
  hw_model: string;
  status: "online" | "offline" | "revoked";
  revoked_reason: string;
  capabilities: string[];
  local_storage_policy: "local_only" | "sync_preview";
  vault_root_hint: string;
  last_heartbeat_at?: string | null;
}

export interface EdgeJobInfo {
  id: number;
  client_id: number;
  node_machine_id?: string | null;
  job_type: "render_video" | "store_publish" | "local_vault_archive";
  video_task_id?: number | null;
  store_id?: number | null;
  title: string;
  payload: Record<string, unknown>;
  status: "PENDING" | "CLAIMED" | "RUNNING" | "COMPLETED" | "FAILED" | "CANCELED";
  progress_pct: number;
  progress_message: string;
  local_output_path?: string | null;
  local_output_sha256?: string | null;
  preview_video_url?: string | null;
  publish_receipt: Record<string, unknown>;
  error_message?: string | null;
  created_at?: string | null;
}

export interface EdgeGFlowProfile {
  name: string;
  google_account?: string;
  is_default: boolean;
  cookies_present?: boolean;
  last_used_at?: string | null;
  credits?: number | null;
}

export interface EdgeGFlowNodeSession {
  client_id: number;
  machine_id: string;
  capabilities: string[];
  connected_at: string;
  last_pong_at: string;
  gflow_status?: {
    installed?: boolean;
    auth_ok?: boolean;
    active_profile?: string;
    active_account?: string;
    credits?: number | null;
    profiles?: EdgeGFlowProfile[];
    message?: string;
    checked_at?: string;
  } | null;
}

export interface EdgeGFlowStatusResponse {
  online: boolean;
  online_count: number;
  installed: boolean;
  auth_ok: boolean;
  active_machine_id: string;
  active_profile: string;
  active_account: string;
  credits?: number | null;
  profiles: EdgeGFlowProfile[];
  message: string;
  checked_at?: string | null;
  nodes: EdgeGFlowNodeSession[];
}

export interface EdgePairCodeResponse {
  pair_code: string;
  client_id: number;
  client_name: string;
  expires_in_sec: number;
  expires_at: string;
  cli_command: string;
}

export interface EdgeGFlowActionResponse {
  machine_id: string;
  client_id: number;
  installed: boolean;
  auth_ok: boolean;
  active_profile?: string;
  active_account?: string;
  credits?: number | null;
  profiles?: EdgeGFlowProfile[];
  message?: string;
  login_ok?: boolean;
  renew_ok?: boolean;
  error?: string;
  detail?: string;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const token = getAuthToken();
  const headers = new Headers(init?.headers || {});
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
    cache: "no-store",
  });
  if (!res.ok) {
    let msg = `请求失败 (${res.status})`;
    let errCode = "";
    try {
      const err = await res.json();
      msg = err.detail || msg;
      errCode = err.code || "";
    } catch {
      // ignore
    }
    if (
      typeof window !== "undefined" &&
      path !== "/api/auth/login" &&
      (res.status === 401 || (res.status === 403 && errCode === "CLIENT_NODES_REVOKED"))
    ) {
      clearAuthToken();
      window.dispatchEvent(new CustomEvent("aiv-auth-expired", { detail: { reason: msg } }));
    }
    throw new Error(msg);
  }
  return res.json();
}

export const api = {
  getDashboard: () => request<DashboardSummary>("/api/dashboard/summary"),
  listTemplates: () => request<VideoTemplate[]>("/api/templates"),
  listProducts: (opts?: { clientId?: number | null; unassignedOnly?: boolean }) => {
    const q = new URLSearchParams();
    if (opts?.clientId != null) q.set("client_id", String(opts.clientId));
    if (opts?.unassignedOnly) q.set("unassigned_only", "true");
    const qs = q.toString();
    return request<Product[]>(`/api/products${qs ? `?${qs}` : ""}`);
  },
  listHostPresets: () => request<FemaleHostPreset[]>("/api/products/host-presets"),
  createProduct: (body: {
    sku: string;
    name: string;
    category: string;
    description: string;
    brand_guidelines?: string;
    client_id?: number | null;
    sync_to_kb?: boolean;
  }) =>
    request<Product>("/api/products", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  updateProduct: (
    productId: number,
    body: {
      sku?: string;
      name?: string;
      category?: string;
      description?: string;
      brand_guidelines?: string;
      client_id?: number | null;
      sync_to_kb?: boolean;
    }
  ) =>
    request<Product>(`/api/products/${productId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  deleteProduct: (productId: number) =>
    request<{ ok: boolean; deleted_id: number }>(`/api/products/${productId}`, {
      method: "DELETE",
    }),
  deleteProductAsset: (productId: number, assetId: number) =>
    request<{ ok: boolean }>(`/api/products/${productId}/assets/${assetId}`, {
      method: "DELETE",
    }),
  claimProductsToClient: (clientId: number, productIds: number[]) =>
    request<{ ok: boolean; client_id: number; claimed_ids: number[] }>(`/api/clients/${clientId}/products/claim`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ product_ids: productIds }),
    }),
  uploadProductAssets: async (productId: number, files: File[], roles: string[]) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    fd.append("roles", roles.join(","));
    return request<ProductAsset[]>(`/api/products/${productId}/assets`, {
      method: "POST",
      body: fd,
    });
  },
  uploadProductReferenceVideo: async (productId: number, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<{
      video_url: string;
      video_path: string;
      duration_sec: number;
      usage_summary: string;
      extracted_frames: ProductAsset[];
    }>(`/api/products/${productId}/reference-video`, {
      method: "POST",
      body: fd,
    });
  },
  estimateCost: (body: {
    render_strategy: string;
    resolution: string;
    billing_tier: string;
    shot_count?: number;
    task_count?: number;
  }) =>
    request<CostEstimate>("/api/tasks/estimate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  listTasks: (params?: { status?: string; batch_job_id?: number }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.batch_job_id) qs.set("batch_job_id", String(params.batch_job_id));
    const q = qs.toString();
    return request<VideoTask[]>(`/api/tasks${q ? `?${q}` : ""}`);
  },
  getTask: (id: number) => request<VideoTask>(`/api/tasks/${id}`),
  createTask: (body: Record<string, unknown>) =>
    request<VideoTask>("/api/tasks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  updateShot: (taskId: number, shotId: number, body: Record<string, unknown>) =>
    request<VideoShot>(`/api/tasks/${taskId}/shots/${shotId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  redrawShot: (taskId: number, shotId: number, frame_type: "first" | "last", instruction: string) =>
    request<VideoShot>(`/api/tasks/${taskId}/shots/${shotId}/redraw`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ frame_type, instruction }),
    }),
  replaceShotFrame: (taskId: number, shotId: number, frameType: "first" | "last", file: File) => {
    const fd = new FormData();
    fd.append("frame_type", frameType);
    fd.append("file", file);
    return request<VideoShot>(`/api/tasks/${taskId}/shots/${shotId}/replace-frame`, {
      method: "POST",
      body: fd,
    });
  },
  approveTask: (taskId: number) =>
    request<VideoTask>(`/api/tasks/${taskId}/approve`, { method: "POST" }),
  batchApprove: (taskIds: number[]) =>
    request<{ approved_count: number }>("/api/tasks/batch-approve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task_ids: taskIds }),
    }),
  retryTask: (taskId: number) =>
    request<VideoTask>(`/api/tasks/${taskId}/retry`, { method: "POST" }),
  reassembleTask: (taskId: number, composeEngine: "hyperframes" | "ffmpeg" = "hyperframes") =>
    request<VideoTask>(`/api/tasks/${taskId}/reassemble?compose_engine=${composeEngine}`, { method: "POST" }),
  cancelTask: (taskId: number) =>
    request<VideoTask>(`/api/tasks/${taskId}/cancel`, { method: "POST" }),
  listBatches: () => request<BatchJob[]>("/api/batches"),
  importBatch: (fd: FormData) =>
    request<BatchJob>("/api/batches/import", {
      method: "POST",
      body: fd,
    }),
  resumeBatch: (batchId: number, newCap?: number) => {
    const fd = new FormData();
    if (newCap !== undefined) fd.append("new_budget_cap_usd", String(newCap));
    return request<BatchJob>(`/api/batches/${batchId}/resume`, {
      method: "POST",
      body: fd,
    });
  },
  // 产品剧情短剧 API
  listVoices: () =>
    request<{
      minimax_voices: VoiceOption[];
      gemini_voices: VoiceOption[];
      edge_voices: VoiceOption[];
      languages?: LanguageOption[];
    }>("/api/drama/voices"),
  listDramaTasks: () => request<VideoTask[]>("/api/drama/tasks"),
  getDramaTask: (id: number) => request<VideoTask>(`/api/drama/tasks/${id}`),
  createDramaTask: (body: Record<string, unknown>) =>
    request<VideoTask>("/api/drama/tasks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  updateCharacter: (taskId: number, charId: number, body: Record<string, unknown>) =>
    request<DramaCharacter>(`/api/drama/tasks/${taskId}/characters/${charId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  redrawCharacter: (taskId: number, charId: number, instruction: string) =>
    request<DramaCharacter>(`/api/drama/tasks/${taskId}/characters/${charId}/redraw`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ instruction }),
    }),
  uploadCharacterPortrait: (taskId: number, charId: number, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<DramaCharacter>(`/api/drama/tasks/${taskId}/characters/${charId}/upload-portrait`, {
      method: "POST",
      body: fd,
    });
  },
  redrawLocation: (taskId: number, locId: number, instruction: string) =>
    request<DramaLocation>(`/api/drama/tasks/${taskId}/locations/${locId}/redraw`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ instruction }),
    }),
  approveCasting: (taskId: number) =>
    request<VideoTask>(`/api/drama/tasks/${taskId}/approve-casting`, { method: "POST" }),
  updateDialogue: (taskId: number, dialogueId: number, body: Record<string, unknown>) =>
    request<ShotDialogue>(`/api/drama/tasks/${taskId}/dialogues/${dialogueId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  reassembleDrama: (taskId: number) =>
    request<VideoTask>(`/api/drama/tasks/${taskId}/reassemble`, { method: "POST" }),
  regenerateDramaShotClip: (taskId: number, shotId: number) =>
    request<VideoTask>(`/api/drama/tasks/${taskId}/shots/${shotId}/regenerate-clip`, {
      method: "POST",
    }),
  // BGM 情绪曲库 & 免费音效库 API
  listBgmMoods: () =>
    request<Array<{ mood_tag: string; label: string; default_prompt: string }>>("/api/bgm/moods"),
  getFreeAudioCatalog: () => request<FreeAudioCatalog>("/api/bgm/free-catalog"),
  listBgmTracks: () => request<BgmTrack[]>("/api/bgm"),
  uploadBgmTrack: (name: string, moodTag: string, file: File) => {
    const fd = new FormData();
    fd.append("name", name);
    fd.append("mood_tag", moodTag);
    fd.append("file", file);
    return request<BgmTrack>("/api/bgm/upload", { method: "POST", body: fd });
  },
  uploadBgmBatch: (files: File[], moodTag: string, assetKind: "bgm" | "sfx" = "bgm") => {
    const fd = new FormData();
    fd.append("mood_tag", moodTag);
    fd.append("asset_kind", assetKind);
    files.forEach((f) => fd.append("files", f));
    return request<BgmTrack[]>("/api/bgm/upload-batch", { method: "POST", body: fd });
  },
  generateBgmTrack: (body: { name: string; mood_tag: string; prompt: string }) =>
    request<BgmTrack>("/api/bgm/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  deleteBgmTrack: (trackId: number) =>
    request<{ ok: boolean }>(`/api/bgm/${trackId}`, { method: "DELETE" }),
  // Skill-Driven Video Agent API
  getProviderRouting: () => request<ProviderRoutingStatus>("/api/agent/providers"),
  listSkills: () => request<SkillSummary[]>("/api/agent/skills"),
  getSkillDetail: (name: string) => request<SkillDetail>(`/api/agent/skills/${name}`),
  listAgentRuns: () => request<AgentRun[]>("/api/agent/runs"),
  getAgentRun: (runId: number) => request<AgentRun>(`/api/agent/runs/${runId}`),
  uploadAgentImages: async (
    files: File[],
    kind: "product" | "company" | "logo" | "scene" | "other" = "product"
  ) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    fd.append("kind", kind);
    return request<{ items: AgentReferenceImage[] }>("/api/agent/uploads", {
      method: "POST",
      body: fd,
    });
  },
  createAgentSession: (body: {
    user_prompt: string;
    skill_name?: string;
    product_id?: number | null;
    company_name?: string;
    product_name?: string;
    reference_images?: AgentReferenceImage[];
    reference_videos?: AgentReferenceVideo[];
    tts_engine?: "minimax_tts" | "gemini_tts" | "edge_tts";
  }) =>
    request<AgentRun>("/api/agent/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  replyAgentSession: (
    runId: number,
    body: {
      message?: string;
      answers?: Record<string, string>;
      reference_images?: AgentReferenceImage[];
      reference_videos?: AgentReferenceVideo[];
      sync?: boolean;
    }
  ) =>
    request<AgentRun>(`/api/agent/sessions/${runId}/reply`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  reworkSessionShot: (
    runId: number,
    body: {
      segment_index: number;
      rework_type: "timing_trim" | "lip_sync" | "regenerate_action";
      lead_pause_sec?: number;
      tail_pause_sec?: number;
      video_trim_start_sec?: number;
      instruction?: string;
      sync?: boolean;
    }
  ) =>
    request<AgentRun>(`/api/agent/sessions/${runId}/rework-shot`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  editSessionAsset: (
    runId: number,
    body: {
      asset_type: "character" | "location" | "first_frame";
      target_name?: string;
      segment_index?: number;
      speaker?: string;
      character_names?: string[];
      instruction?: string;
      also_rerender_video?: boolean;
      sync?: boolean;
    }
  ) =>
    request<AgentRun>(`/api/agent/sessions/${runId}/edit-asset`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  uploadSessionAsset: (
    runId: number,
    assetType: "character" | "location" | "first_frame",
    file: File,
    opts?: { targetName?: string; segmentIndex?: number }
  ) => {
    const fd = new FormData();
    fd.append("asset_type", assetType);
    if (opts?.targetName) fd.append("target_name", opts.targetName);
    if (opts?.segmentIndex !== undefined) fd.append("segment_index", String(opts.segmentIndex));
    fd.append("file", file);
    return request<AgentRun>(`/api/agent/sessions/${runId}/upload-asset`, {
      method: "POST",
      body: fd,
    });
  },
  rerenderAllSessionShots: (runId: number) =>
    request<AgentRun>(`/api/agent/sessions/${runId}/rerender-all`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sync: false }),
    }),
  resumeAgentSession: (runId: number) =>
    request<AgentRun>(`/api/agent/sessions/${runId}/resume`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sync: false }),
    }),
  switchSessionAudioSyncMode: (
    runId: number,
    audio_sync_mode: "auto_lip_align" | "native_audio" | "tts_fixed"
  ) =>
    request<AgentRun>(`/api/agent/sessions/${runId}/audio-sync-mode`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ audio_sync_mode, sync: true }),
    }),
  createAgentRun: (body: Record<string, unknown>) =>
    request<AgentRun>("/api/agent/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  verifyAgentRun: (runId: number) =>
    request<AgentRun>(`/api/agent/runs/${runId}/verify`, { method: "POST" }),
  cancelAgentRun: (runId: number) =>
    request<AgentRun>(`/api/agent/runs/${runId}/cancel`, { method: "POST" }),
  deleteAgentRun: (runId: number) =>
    request<{ ok: boolean; deleted_id: number }>(`/api/agent/runs/${runId}`, { method: "DELETE" }),
  getDeliveryReportUrl: (runId: number) => `${API_BASE}/api/agent/runs/${runId}/report`,
  getAgentTimelineExportUrl: (runId: number, fmt: "fcpxml" | "premiere") =>
    `${API_BASE}/api/agent/runs/${runId}/export-timeline?fmt=${fmt}`,
  getTaskTimelineExportUrl: (taskId: number, fmt: "fcpxml" | "premiere") =>
    `${API_BASE}/api/tasks/${taskId}/export-timeline?fmt=${fmt}`,
  // 素材智能剪辑工坊 API (Claude Video Editing 规范)
  uploadSmartEditMedia: async (
    files: File[],
    mediaKind: "video" | "srt" | "logo" | "product_image" = "video"
  ) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    fd.append("media_kind", mediaKind);
    return request<SmartEditUploadedMedia[]>("/api/smart-edit/uploads", {
      method: "POST",
      body: fd,
    });
  },
  listSmartEditJobs: () => request<SmartEditJob[]>("/api/smart-edit/jobs"),
  getSmartEditJob: (jobId: number) => request<SmartEditJob>(`/api/smart-edit/jobs/${jobId}`),
  createSmartEditJob: (body: Record<string, unknown>) =>
    request<SmartEditJob>("/api/smart-edit/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  updateSmartEditScript: (jobId: number, body: Record<string, unknown>) =>
    request<SmartEditJob>(`/api/smart-edit/jobs/${jobId}/script`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  applySmartEditFeedback: (jobId: number, feedback: string) =>
    request<SmartEditJob>(`/api/smart-edit/jobs/${jobId}/feedback`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ feedback }),
    }),
  renderSmartEditJob: (jobId: number, composeEngine: "auto" | "hyperframes" | "ffmpeg" = "auto") =>
    request<SmartEditJob>(`/api/smart-edit/jobs/${jobId}/render`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ compose_engine: composeEngine, sync: false }),
    }),
  deleteSmartEditJob: (jobId: number) =>
    request<{ ok: boolean; deleted_id: number }>(`/api/smart-edit/jobs/${jobId}`, {
      method: "DELETE",
    }),
  getSmartEditDownloadUrl: (
    jobId: number,
    kind: "final_mp4" | "rough_mp4" | "fcpxml" | "premiere" | "cut_sheet" | "broll_sheet" | "publish_info"
  ) => `${API_BASE}/api/smart-edit/jobs/${jobId}/download/${kind}`,

  // 统一登录认证与多租户账号
  login: (body: { username: string; password: string }) =>
    request<{ access_token: string; token_type: string; user: AuthUser }>("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  getAuthMe: () =>
    request<{
      authenticated: boolean;
      auth_enforcement_mode: string;
      user: AuthUser | null;
      revoked_reason?: string;
    }>("/api/auth/me"),
  listUsers: () => request<AuthUser[]>("/api/auth/users"),
  createUser: (body: {
    username: string;
    password: string;
    display_name?: string;
    role: "admin" | "client_user";
    client_id?: number | null;
  }) =>
    request<AuthUser>("/api/auth/users", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  updateUserStatus: (userId: number, isActive: boolean) =>
    request<AuthUser>(`/api/auth/users/${userId}/status`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ is_active: isActive }),
    }),

  // 出海客户档案、多店铺防关联、双引擎知识库与美区 TikTok 合规预检
  listClients: () => request<ClientProfile[]>("/api/clients"),
  createClient: (body: {
    code?: string;
    name: string;
    brand_name?: string;
    product_category?: string;
    target_markets?: string[];
    default_languages?: string[];
    kb_provider?: "builtin_mysql" | "weknora";
    weknora_base_url?: string;
    weknora_api_key?: string;
    forbidden_words?: string[];
  }) =>
    request<ClientProfile>("/api/clients", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  addClientStore: (
    clientId: number,
    body: {
      store_name: string;
      platform: "tiktok_us" | "amazon_us" | "tiktok_global";
      region?: string;
      proxy_profile_tag?: string;
      daily_post_limit?: number;
    }
  ) =>
    request<ClientStore>(`/api/clients/${clientId}/stores`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  listSharedUsTkPolicies: () => request<ClientKbDoc[]>("/api/clients/shared-policies"),
  listClientKbDocs: (clientId: number) => request<ClientKbDoc[]>(`/api/clients/${clientId}/kb/docs`),
  addClientKbDoc: (
    clientId: number,
    body: { category: string; title: string; content_text: string; tags?: string[] }
  ) =>
    request<ClientKbDoc>(`/api/clients/${clientId}/kb/docs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  uploadClientKbFile: async (clientId: number, file: File, category: string) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("category", category);
    return request<ClientKbDoc>(`/api/clients/${clientId}/kb/upload`, {
      method: "POST",
      body: fd,
    });
  },
  deleteClientKbDoc: (clientId: number, docId: number) =>
    request<{ ok: boolean; deleted_id: number }>(`/api/clients/${clientId}/kb/docs/${docId}`, {
      method: "DELETE",
    }),
  searchClientKb: (clientId: number, query: string, topK = 5) =>
    request<{
      engine: string;
      client_id: number;
      query: string;
      hits: Array<{ source: string; doc_id: string; title: string; category: string; score: number; snippet: string }>;
    }>(`/api/clients/${clientId}/kb/search`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, top_k: topK, include_shared_policy: true }),
    }),
  preflightUsTkCompliance: (body: {
    text: string;
    product_name?: string;
    product_category?: string;
    client_id?: number | null;
    is_live_stream?: boolean;
  }) =>
    request<CompliancePreflightResult>("/api/clients/compliance/preflight", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),

  // 中心平台 ↔ 客户 Mac mini 轻节点与边端执行队列
  listEdgeNodes: (clientId?: number | null) =>
    request<EdgeNodeInfo[]>(`/api/edge/nodes${clientId != null ? `?client_id=${clientId}` : ""}`),
  registerEdgeNode: (body: {
    machine_id: string;
    client_id: number;
    node_name: string;
    local_storage_policy: "local_only" | "sync_preview";
    vault_root_hint?: string;
  }) =>
    request<EdgeNodeInfo>("/api/edge/nodes/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  revokeEdgeNode: (machineId: string, reason: string) =>
    request<EdgeNodeInfo>(`/api/edge/nodes/${encodeURIComponent(machineId)}/revoke`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reason }),
    }),
  restoreEdgeNode: (machineId: string) =>
    request<EdgeNodeInfo>(`/api/edge/nodes/${encodeURIComponent(machineId)}/restore`, {
      method: "POST",
    }),
  listEdgeJobs: (clientId?: number | null) =>
    request<EdgeJobInfo[]>(`/api/edge/jobs${clientId != null ? `?client_id=${clientId}` : ""}`),
  createEdgeJob: (body: {
    client_id: number;
    job_type: "render_video" | "store_publish" | "local_vault_archive";
    title: string;
    store_id?: number | null;
    payload?: Record<string, unknown>;
  }) =>
    request<EdgeJobInfo>("/api/edge/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),

  // 客户本地 Google Flow 配对与登录管理
  createEdgePairCode: (body?: { client_id?: number | null; local_storage_policy?: "local_only" | "sync_preview" }) =>
    request<EdgePairCodeResponse>("/api/edge/pair/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    }),
  getEdgeGFlowStatus: (params?: {
    client_id?: number | null;
    machine_id?: string;
    refresh?: boolean;
    include_credits?: boolean;
  }) => {
    const q = new URLSearchParams();
    if (params?.client_id != null) q.set("client_id", String(params.client_id));
    if (params?.machine_id) q.set("machine_id", params.machine_id);
    if (params?.refresh) q.set("refresh", "true");
    if (params?.include_credits) q.set("include_credits", "true");
    const qs = q.toString();
    return request<EdgeGFlowStatusResponse>(`/api/edge/gflow/status${qs ? `?${qs}` : ""}`);
  },
  triggerEdgeGFlowLogin: (body?: {
    client_id?: number | null;
    machine_id?: string;
    profile?: string;
    browser?: "chrome" | "auto" | "internal";
    account?: string;
    set_default?: boolean;
    timeout_sec?: number;
  }) =>
    request<EdgeGFlowActionResponse>("/api/edge/gflow/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    }),
  renewEdgeGFlowAuth: (body?: { client_id?: number | null; machine_id?: string; profile?: string }) =>
    request<EdgeGFlowActionResponse>("/api/edge/gflow/renew", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    }),
  useEdgeGFlowProfile: (body: { client_id?: number | null; machine_id?: string; profile: string }) =>
    request<EdgeGFlowActionResponse>("/api/edge/gflow/use-profile", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  logoutEdgeGFlowProfile: (body?: { client_id?: number | null; machine_id?: string; profile?: string }) =>
    request<EdgeGFlowActionResponse>("/api/edge/gflow/logout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    }),
};
