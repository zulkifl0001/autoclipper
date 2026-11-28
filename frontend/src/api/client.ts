import { useEffect, useState } from "react";

export type CampaignType = "BOUNTY" | "THEME_PAGE";
export type AutonomyMode = "COPILOT" | "AUTOPILOT" | "BLITZ";
export type LayoutMode =
  | "SPLIT_GAMEPLAY_FACECAM"
  | "SINGLE_SPEAKER_TRACK"
  | "DUAL_SPEAKER_VERTICAL_SPLIT";
export type ClipStatus =
  | "RENDERING"
  | "REVIEW"
  | "APPROVED"
  | "SCHEDULED"
  | "PUBLISHED"
  | "REJECTED";
export type Platform = "TWITCH" | "KICK" | "YOUTUBE" | "LOCAL";
export type AccountPlatform = "TIKTOK" | "YOUTUBE" | "INSTAGRAM" | "WHOP";
export type AccountStatus = "ACTIVE" | "NEEDS_LOGIN" | "COOLDOWN" | "DISABLED";

export interface EditingPreset {
  captions_style?: string;
  enable_cold_open?: boolean;
  enable_ai_intro?: boolean;
  enable_broll?: boolean;
  enable_chat_overlay?: boolean;
  hash_randomize?: boolean;
  live_status?: {
    is_open?: boolean;
    status?: string;
    closed_reason?: string | null;
    budget_total_usd?: number | null;
    budget_remaining_usd?: number | null;
    budget_remaining_pct?: number | null;
    creator_count?: number | null;
    campaign_type?: string | null;
    is_gta?: boolean;
    checked_at?: string;
  };
  [key: string]: unknown;
}

export interface Campaign {
  id: number;
  name: string;
  type: CampaignType;
  autonomy_mode: AutonomyMode;
  score_threshold: number;
  min_duration_sec: number;
  max_duration_sec: number;
  watermark_path: string | null;
  required_tags: string | null;
  whop_campaign_url: string | null;
  rpm_rate: number;
  editing_preset_json: string;
  status: "ACTIVE" | "PAUSED" | "COMPLETED";
  created_at: string;
}

export interface Source {
  id: number;
  campaign_id: number;
  platform: Platform;
  channel_url: string;
  streamer_name: string;
  is_live: number;
  spike_z_threshold: number;
  webcam_roi_override_json: string | null;
  last_checked_at: string | null;
}

export interface TelemetryPoint {
  timestamp: number;
  chat_rate: number;
  audio_rms: number;
  chat_z_score: number;
  audio_z_score: number;
  composite_score: number;
}

export interface MonitorSnapshot {
  source_id: number;
  streamer_name: string;
  platform: Platform;
  is_running: boolean;
  latest_telemetry: TelemetryPoint | null;
  history: TelemetryPoint[];
  recent_chat_count: number;
}

export interface SpikeEvent {
  id: number;
  source_id: number;
  detected_at: string;
  chat_z_score: number;
  audio_z_score: number;
  composite_score: number;
  raw_segment_path: string | null;
  status: string;
}

export interface GraderConfig {
  llm_configured: boolean;
  active_provider: "GEMINI" | "GROQ" | "NONE";
  gemini_model: string;
  gemini_judge_model?: string;
  groq_model: string;
  gemini_key_set: boolean;
  groq_key_set: boolean;
}

export interface ClipGradeReport {
  engine: string;
  judge_agent?: string;
  llm_powered?: boolean;
  llm_provider?: string;
  llm_verdict?: string;
  token_cost_usd: number;
  tokens_used: number;
  overall_grade_score: number;
  letter_grade: "S" | "A" | "B" | "C" | "D";
  subscores: {
    entertainment_value_score: number;
    hook_velocity_score: number;
    pacing_cadence_score: number;
    visual_engagement_score: number;
    audio_dynamics_score: number;
    bounty_compliance_score: number;
    loop_payoff_score: number;
  };
  telemetry: {
    duration_sec: number;
    wpm: number;
    dead_air_pct: number;
    first_word_delay_sec: number;
    max_silence_gap_sec: number;
    tail_silence_sec: number;
    mean_volume_db: number | null;
    motion_energy: number;
    sharpness: number;
  };
  strengths: string[];
  weaknesses: string[];
  actionable_fixes: string[];
  graded_at: string;
}

export interface BatchGraderReport {
  generated_at: string;
  engine: string;
  llm_powered?: boolean;
  llm_provider?: string;
  report_agent?: string;
  llm_executive_summary?: string;
  api_requests_used?: number;
  token_cost_usd: number;
  tokens_used: number;
  total_graded: number;
  avg_overall_score: number;
  letter_counts: Record<string, number>;
  avg_subscores: Record<string, number>;
  avg_telemetry: {
    avg_wpm: number;
    avg_dead_air_pct: number;
    avg_first_word_delay_sec: number;
    avg_mean_volume_db: number | null;
    avg_motion_energy: number;
    avg_duration_sec: number;
  };
  top_weaknesses: string[];
  system_tuning_recommendations: Array<{
    parameter: string;
    current_behavior: string;
    recommended_change: string;
    reason: string;
  }>;
  per_clip_grades: Array<{
    clip_id: number;
    title: string;
    status: ClipStatus;
    campaign_id: number;
    overall_grade_score: number;
    letter_grade: "S" | "A" | "B" | "C" | "D";
    llm_powered?: boolean;
    llm_verdict?: string;
    subscores: ClipGradeReport["subscores"];
    telemetry: ClipGradeReport["telemetry"];
    strengths: string[];
    weaknesses: string[];
    actionable_fixes: string[];
  }>;
  report_markdown_path: string | null;
}

export interface Clip {
  id: number;
  campaign_id: number;
  source_id: number;
  spike_event_id: number | null;
  title: string;
  virality_score: number;
  hype_factor?: number;
  score_breakdown_json: string;
  layout_mode: LayoutMode;
  duration_sec: number;
  raw_start_sec: number;
  raw_end_sec: number;
  cold_open_json: string | null;
  transcript_json: string;
  copy_metadata_json: string;
  rendered_mp4_path: string | null;
  media_url: string | null;
  qc_passed: number;
  qc_notes: string | null;
  status: ClipStatus;
  created_at: string;
  compliance?: {
    compliant: boolean;
    reasons: string[];
    warnings: string[];
  };
}

export interface SocialAccount {
  id: number;
  platform: AccountPlatform;
  handle: string;
  profile_dir: string;
  proxy_url: string | null;
  daily_post_limit: number;
  min_interval_minutes: number;
  warmup_stage: number;
  status: AccountStatus;
  oauth_connected?: boolean;
  auth_mode?: "API" | "BROWSER" | "NONE";
  oauth_meta?: Record<string, unknown>;
}

export interface OAuthConfig {
  youtube_configured: boolean;
  tiktok_configured: boolean;
  instagram_configured: boolean;
  youtube_default_privacy: string;
  tiktok_post_mode: string;
  oauth_redirect_base_url: string;
  redirect_uris: {
    youtube: string;
    tiktok: string;
    instagram: string;
  };
}

export interface Publication {
  id: number;
  clip_id: number;
  account_id: number;
  scheduled_for: string | null;
  published_at: string | null;
  post_url: string | null;
  whop_submission_status: string;
  views_24h: number;
  views_72h: number;
  likes: number;
  comments: number;
  shares?: number;
  estimated_earnings_usd: number;
  verified_earnings_usd?: number;
  metrics_source?: string;
  cr_submission_id?: string | null;
  cr_review_status?: string | null;
  cr_min_clip_views?: number;
  cr_eligible?: number | boolean;
  last_polled_at: string | null;
  clip_title?: string;
  campaign_id?: number;
  campaign_name?: string;
  campaign_type?: CampaignType;
  campaign_rpm_rate?: number;
  campaign_status?: string;
  clip_duration_sec?: number;
  clip_layout_mode?: LayoutMode;
  virality_score?: number;
  account_platform?: string;
  account_handle?: string;
}

export interface CampaignPerformanceRow {
  id: number;
  name: string;
  type: CampaignType;
  autonomy_mode: AutonomyMode;
  status: string;
  rpm_rate: number;
  clip_count: number;
  avg_score: number;
  published_count: number;
  claimed_count: number;
  verified_count: number;
  failed_claims: number;
  views: number;
  likes: number;
  comments: number;
  shares: number;
  avg_views_per_post: number;
  engagement_rate_pct: number;
  earnings_usd: number;
  verified_earnings_usd: number;
  top_clip_id: number | null;
  top_clip_title: string | null;
  top_clip_views: number;
}

export interface PlatformPerformanceRow {
  platform: AccountPlatform | string;
  handle: string;
  published_count: number;
  claimed_count: number;
  verified_count: number;
  failed_claims: number;
  claim_rate_pct: number;
  views: number;
  likes: number;
  comments: number;
  shares: number;
  avg_views_per_post: number;
  engagement_rate_pct: number;
  estimated_earnings_usd: number;
  verified_earnings_usd: number;
  view_share_pct: number;
  top_clip_id: number | null;
  top_clip_title: string | null;
  top_clip_views: number;
}

export interface TopVideoRow {
  publication_id: number;
  clip_id: number;
  clip_title: string;
  campaign_id: number | null;
  campaign_name: string;
  campaign_status: string;
  platform: string;
  handle: string;
  post_url: string | null;
  virality_score: number;
  views: number;
  views_delta_24h: number;
  likes: number;
  comments: number;
  shares: number;
  engagement_rate_pct: number;
  whop_submission_status: string;
  cr_review_status: string | null;
  cr_min_clip_views: number;
  cr_eligible: boolean;
  estimated_earnings_usd: number;
  verified_earnings_usd: number;
  metrics_source: string;
  published_at: string | null;
  last_polled_at: string | null;
}

export interface ScoreBracketRow {
  bracket: string;
  published_count: number;
  total_views: number;
  avg_views: number;
  avg_engagement_pct: number;
  total_earnings_usd: number;
}

export interface AnalyticsTimelinePoint {
  timestamp: string;
  label: string;
  total_views: number;
  total_likes: number;
  total_comments: number;
  estimated_earnings_usd: number;
  verified_earnings_usd: number;
  tracked_posts: number;
  youtube_views: number;
  tiktok_views: number;
  instagram_views: number;
}

export interface AnalyticsPollerStatus {
  enabled: boolean;
  running: boolean;
  interval_sec: number;
  last_run_at: string | null;
  last_polled_count: number;
  last_cr_matched: number;
  last_error: string | null;
}

export interface MetricSnapshot {
  id: number;
  publication_id: number;
  polled_at: string;
  views: number;
  likes: number;
  comments: number;
  shares: number;
  estimated_earnings_usd: number;
  verified_earnings_usd: number;
  whop_submission_status: string;
  metrics_source: string;
  clip_id?: number;
  post_url?: string | null;
  clip_title?: string;
  campaign_id?: number;
  campaign_name?: string;
  account_platform?: string;
  account_handle?: string;
}

export interface AccountPacing {
  account_id: number;
  platform: AccountPlatform;
  handle: string;
  warmup_stage: number;
  status: AccountStatus;
  ready: boolean;
  reason: string;
  published_today: number;
  daily_cap: number;
  next_slot_ts: string;
}

export interface AutoPublisherEvent {
  timestamp: string;
  level: string;
  message: string;
}

export interface AutoPublisherStatus {
  enabled: boolean;
  dry_run: boolean;
  poll_interval_sec: number;
  include_review_high_score: boolean;
  running: boolean;
  last_cycle_at: string | null;
  last_action: string | null;
  last_error: string | null;
  recent_events: AutoPublisherEvent[];
  accounts_pacing: AccountPacing[];
}

export interface AnalyticsSummary {
  total_clips: number;
  clips_by_status: Record<string, number>;
  qc_pass_rate: number;
  avg_virality_score: number;
  total_spikes: number;
  total_publications: number;
  total_views_24h: number;
  total_views_72h: number;
  total_views: number;
  total_likes: number;
  total_comments: number;
  total_shares: number;
  engagement_rate_pct: number;
  total_earnings_usd: number;
  total_estimated_earnings_usd: number;
  total_verified_earnings_usd: number;
  live_tracked_publications: number;
  unavailable_publications: number;
  claimed_publications: number;
  verified_publications: number;
  failed_claim_publications: number;
  last_polled_at: string | null;
  per_campaign: CampaignPerformanceRow[];
  per_platform: PlatformPerformanceRow[];
  top_videos: TopVideoRow[];
  score_brackets: ScoreBracketRow[];
  timeline: AnalyticsTimelinePoint[];
  poller?: AnalyticsPollerStatus;
}

export interface WhopBountyCandidate {
  bounty_id: string;
  creator_name: string;
  title: string;
  category: "STREAMERS" | "PODCASTS_BUSINESS" | "MUSIC_CULTURE";
  platform: Platform;
  channel_url: string;
  latest_vod_url: string | null;
  whop_campaign_url: string;
  rpm_rate: number;
  total_budget_usd: number;
  remaining_budget_usd: number;
  budget_remaining_pct: number;
  required_tags: string;
  min_duration_sec: number;
  max_duration_sec: number;
  creator_count?: number | null;
  is_gta?: boolean;
  is_new?: boolean;
  is_logo_campaign?: boolean;
  is_audio_campaign?: boolean;
  is_english?: boolean;
  requires_application?: boolean;
  campaign_type?: string;
  age_days?: number | null;
  roi_score: number;
}

export interface CampaignLifecycleStatus {
  enabled: boolean;
  poll_interval_sec: number;
  focus_niche: "GTA6" | "STREAMERS" | "ALL";
  auto_rotate_new: boolean;
  target_active_campaigns: number;
  include_logo_campaigns: boolean;
  running: boolean;
  last_sync_at: string | null;
  last_error: string | null;
  last_summary: {
    synced_at: string;
    checked_count: number;
    retired: Array<{ campaign_id: number; name: string; new_status: string; reason: string }>;
    rotated: Array<{
      campaign_id: number;
      name: string;
      rpm_rate: number;
      whop_campaign_url: string;
    }>;
    active_focus_count: number;
    target_active_campaigns: number;
    focus_niche: string;
  } | null;
  recent_events: Array<{ timestamp: string; level: string; message: string }>;
}

export interface GPUQueueStatus {
  busy: boolean;
  queued_count: number;
  active_job: { job_name: string; priority: number; started_at: number } | null;
  completed_jobs: number;
}

export interface StorageCategoryStats {
  bytes: number;
  mb: number;
  files: number;
}

export interface StorageConfig {
  enabled: boolean;
  max_gb: number;
  interval_sec: number;
  keep_published_hours: number;
  max_queued_per_campaign: number;
  delete_raw_after_render: boolean;
  render_video_crf: number;
}

export interface StorageCleanupSummary {
  ran_at: string;
  freed_mb: number;
  deleted_files: number;
  deleted_by_category: Record<string, { files: number; mb: number }>;
  before_mb: number;
  after_mb: number;
}

export interface StorageStatus {
  enabled: boolean;
  total_mb: number;
  total_gb: number;
  managed_media_mb: number;
  managed_media_gb: number;
  raw_clips_mb: number;
  rendered_clips_mb: number;
  ring_buffers_mb: number;
  browser_profiles_mb: number;
  max_gb: number;
  usage_pct: number;
  free_disk_gb: number;
  last_cleanup: StorageCleanupSummary | null;
}

export interface StorageBreakdown {
  categories: {
    raw_clips: StorageCategoryStats;
    rendered_clips: StorageCategoryStats;
    ring_buffers: StorageCategoryStats;
    browser_profiles: StorageCategoryStats;
    tmp: StorageCategoryStats;
    db: StorageCategoryStats;
  };
  total_mb: number;
  total_gb: number;
  managed_media_mb: number;
  managed_media_gb: number;
  max_gb: number;
  usage_pct: number;
  free_disk_gb: number;
  config: StorageConfig;
  last_cleanup: StorageCleanupSummary | null;
}

export interface HealthStatus {
  status: string;
  ffmpeg_bin: string;
  nvenc_available: boolean;
  db_path: string;
  gpu_queue: GPUQueueStatus;
  stream_monitors: MonitorSnapshot[];
  storage?: StorageStatus;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    ...init,
  });
  if (!resp.ok) {
    const err = await resp.text();
    throw new Error(err || `HTTP ${resp.status}`);
  }
  return (await resp.json()) as T;
}

export const api = {
  getHealth: () => request<HealthStatus>("/api/health"),

  listCampaigns: () => request<Campaign[]>("/api/campaigns"),
  createCampaign: (body: {
    name: string;
    type: CampaignType;
    autonomy_mode: AutonomyMode;
    score_threshold: number;
    min_duration_sec: number;
    max_duration_sec: number;
    required_tags?: string;
    whop_campaign_url?: string;
    rpm_rate?: number;
    editing_preset_json?: EditingPreset;
  }) => request<Campaign>("/api/campaigns", { method: "POST", body: JSON.stringify(body) }),
  patchCampaign: (id: number, body: Partial<{
    name: string;
    autonomy_mode: AutonomyMode;
    score_threshold: number;
    min_duration_sec: number;
    max_duration_sec: number;
    required_tags: string;
    whop_campaign_url: string;
    rpm_rate: number;
    editing_preset_json: EditingPreset;
    status: "ACTIVE" | "PAUSED" | "COMPLETED";
  }>) => request<Campaign>(`/api/campaigns/${id}`, { method: "PATCH", body: JSON.stringify(body) }),

  listSources: () => request<Source[]>("/api/sources"),
  createSource: (body: {
    campaign_id: number;
    platform: Platform;
    channel_url: string;
    streamer_name: string;
    spike_z_threshold?: number;
  }) => request<Source>("/api/sources", { method: "POST", body: JSON.stringify(body) }),
  startWatch: (sourceId: number) =>
    request<MonitorSnapshot>(`/api/sources/${sourceId}/watch/start`, { method: "POST" }),
  stopWatch: (sourceId: number) =>
    request<MonitorSnapshot>(`/api/sources/${sourceId}/watch/stop`, { method: "POST" }),
  simulateSpike: (sourceId: number) =>
    request<{ telemetry: TelemetryPoint; triggered_clip_count: number }>(
      `/api/sources/${sourceId}/simulate-spike`,
      { method: "POST" },
    ),
  forceClip: (sourceId: number, lookback = 60) =>
    request<{ count: number; clips: Clip[] }>(
      `/api/sources/${sourceId}/force-clip?lookback_seconds=${lookback}`,
      { method: "POST" },
    ),
  listSpikes: () => request<SpikeEvent[]>("/api/spikes"),

  listClips: (status?: string) =>
    request<Clip[]>(status && status !== "ALL" ? `/api/clips?status=${status}` : "/api/clips"),
  recomputeHype: () =>
    request<{ updated_count: number; clips: Clip[] }>("/api/clips/recompute-hype", {
      method: "POST",
    }),
  getGraderConfig: () => request<GraderConfig>("/api/clips/grader-config"),
  saveGraderConfig: (body: {
    gemini_api_key?: string;
    groq_api_key?: string;
    gemini_judge_model?: string;
  }) =>
    request<GraderConfig>("/api/clips/grader-config", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getGraderReport: (refresh = false) =>
    request<BatchGraderReport>(`/api/clips/grader-report?refresh=${refresh}`),
  gradeClip: (id: number) =>
    request<{ clip: Clip; grade: ClipGradeReport }>(`/api/clips/${id}/grade`, { method: "POST" }),
  patchClip: (id: number, body: Partial<{
    title: string;
    copy_metadata_json: Record<string, unknown>;
    raw_start_sec: number;
    raw_end_sec: number;
    layout_mode: LayoutMode;
    status: ClipStatus;
  }>) => request<Clip>(`/api/clips/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  approveClip: (id: number) => request<Clip>(`/api/clips/${id}/approve`, { method: "POST" }),
  rejectClip: (id: number) => request<Clip>(`/api/clips/${id}/reject`, { method: "POST" }),
  publishClip: (
    id: number,
    body: { account_id: number; immediate?: boolean; dry_run?: boolean },
  ) =>
    request<Publication>(`/api/clips/${id}/publish`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listPublications: (clipId?: number) =>
    request<Publication[]>(
      clipId !== undefined ? `/api/publications?clip_id=${clipId}` : "/api/publications",
    ),
  retryWhopClaim: (publicationId: number, dryRun = false, postUrl?: string) =>
    request<Publication>(`/api/publications/${publicationId}/retry-whop`, {
      method: "POST",
      body: JSON.stringify(
        postUrl ? { dry_run: dryRun, post_url: postUrl } : { dry_run: dryRun },
      ),
    }),
  getAutoPublisherStatus: () => request<AutoPublisherStatus>("/api/autopublisher/status"),
  configureAutoPublisher: (body: {
    enabled?: boolean;
    dry_run?: boolean;
    poll_interval_sec?: number;
    include_review_high_score?: boolean;
  }) =>
    request<AutoPublisherStatus>("/api/autopublisher/config", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  runAutoPublisherOnce: () =>
    request<{ result: Record<string, unknown>; status: AutoPublisherStatus }>(
      "/api/autopublisher/run-once",
      { method: "POST" },
    ),
  runPipeline: (body: { source_id: number; video_path_or_url?: string; max_clips: number }) =>
    request<{ count: number; clips: Clip[] }>("/api/pipeline/run", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  listAccounts: () => request<SocialAccount[]>("/api/accounts"),
  createAccount: (body: {
    platform: AccountPlatform;
    handle: string;
    proxy_url?: string;
    daily_post_limit: number;
    min_interval_minutes: number;
    warmup_stage: number;
  }) => request<SocialAccount>("/api/accounts", { method: "POST", body: JSON.stringify(body) }),
  patchAccount: (id: number, body: Partial<{
    handle: string;
    proxy_url: string;
    daily_post_limit: number;
    min_interval_minutes: number;
    warmup_stage: number;
    status: AccountStatus;
  }>) => request<SocialAccount>(`/api/accounts/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  loginAccount: (id: number, dryRun = false) =>
    request<{ account: SocialAccount; session: Record<string, unknown> }>(
      `/api/accounts/${id}/login?dry_run=${dryRun}`,
      { method: "POST" },
    ),
  getOAuthConfig: () => request<OAuthConfig>("/api/oauth/config"),
  saveOAuthConfig: (body: {
    youtube_client_id?: string;
    youtube_client_secret?: string;
    youtube_default_privacy?: string;
    tiktok_client_key?: string;
    tiktok_client_secret?: string;
    tiktok_post_mode?: string;
    instagram_app_id?: string;
    instagram_app_secret?: string;
    oauth_redirect_base_url?: string;
  }) =>
    request<OAuthConfig>("/api/oauth/config", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getOAuthAuthorizeUrl: (platform: AccountPlatform, accountId: number) =>
    request<{ auth_url: string; state: string; redirect_uri: string; platform: string }>(
      `/api/oauth/${platform.toLowerCase()}/authorize?account_id=${accountId}`,
    ),
  saveManualOAuthToken: (
    accountId: number,
    body: { access_token: string; refresh_token?: string; ig_user_id?: string; expires_in?: number },
  ) =>
    request<{ account: SocialAccount; oauth: Record<string, unknown> }>(
      `/api/accounts/${accountId}/oauth-token`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  disconnectOAuthToken: (accountId: number) =>
    request<{ account: SocialAccount; cleared: boolean }>(
      `/api/accounts/${accountId}/oauth-token`,
      { method: "DELETE" },
    ),

  getAnalyticsSummary: () => request<AnalyticsSummary>("/api/analytics/summary"),
  getAnalyticsHistory: (days = 30, publicationId?: number) =>
    request<{ snapshots: MetricSnapshot[]; count: number }>(
      publicationId !== undefined
        ? `/api/analytics/history?days=${days}&publication_id=${publicationId}`
        : `/api/analytics/history?days=${days}`,
    ),
  pollAnalytics: (
    opts?:
      | number
      | { simulated_views?: number; include_content_rewards?: boolean; reset_stale?: boolean },
  ) => {
    const body =
      typeof opts === "number"
        ? { simulated_views: opts }
        : opts ?? { include_content_rewards: true };
    return request<{
      polled_count: number;
      cr_matched_count: number;
      publications: Publication[];
      summary: AnalyticsSummary;
      poller: AnalyticsPollerStatus;
    }>("/api/analytics/poll", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  getStorage: () => request<StorageBreakdown>("/api/storage"),
  cleanStorage: (body?: {
    aggressive?: boolean;
    delete_published_immediately?: boolean;
    prune_browser_caches?: boolean;
  }) =>
    request<StorageCleanupSummary & { breakdown: StorageBreakdown }>("/api/storage/clean", {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),
  updateStorageConfig: (body: Partial<StorageConfig>) =>
    request<StorageBreakdown>("/api/storage/config", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  discoverWhopBounties: (
    category: "GTA6" | "STREAMERS" | "PODCASTS_BUSINESS" | "MUSIC_CULTURE" | "ALL" = "GTA6",
    refresh = false,
  ) =>
    request<WhopBountyCandidate[]>(
      `/api/campaigns/whop-discover?category=${category}&refresh=${refresh}`,
    ),
  autoImportWhopBounties: (body: {
    category: "GTA6" | "STREAMERS" | "PODCASTS_BUSINESS" | "MUSIC_CULTURE" | "ALL";
    max_count?: number;
    bounty_ids?: string[];
  }) =>
    request<{
      category: string;
      bucket_account: SocialAccount;
      imported_campaigns: Campaign[];
      imported_sources: Source[];
      total_selected: number;
    }>("/api/campaigns/whop-auto-import", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getCampaignLifecycleStatus: () =>
    request<CampaignLifecycleStatus>("/api/campaigns/lifecycle-status"),
  configureCampaignLifecycle: (body: {
    enabled?: boolean;
    poll_interval_sec?: number;
    focus_niche?: "GTA6" | "STREAMERS" | "ALL";
    auto_rotate_new?: boolean;
    target_active_campaigns?: number;
    include_logo_campaigns?: boolean;
  }) =>
    request<CampaignLifecycleStatus>("/api/campaigns/lifecycle/config", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  syncCampaignLifecycle: (rotateNew = true, forceRefresh = true) =>
    request<{
      summary: CampaignLifecycleStatus["last_summary"];
      status: CampaignLifecycleStatus;
    }>(`/api/campaigns/sync-lifecycle?rotate_new=${rotateNew}&force_refresh=${forceRefresh}`, {
      method: "POST",
    }),
};

export function useTelemetry() {
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [wsConnected, setWsConnected] = useState(false);

  useEffect(() => {
    let active = true;
    let ws: WebSocket | null = null;
    let pollTimer: number | null = null;

    const fetchHealth = async () => {
      try {
        const data = await api.getHealth();
        if (active) setHealth(data);
      } catch {
        // backend may still be booting
      }
    };

    void fetchHealth();

    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    try {
      ws = new WebSocket(`${proto}://${window.location.host}/ws/telemetry`);
      ws.onopen = () => active && setWsConnected(true);
      ws.onclose = () => active && setWsConnected(false);
      ws.onmessage = (evt) => {
        if (!active) return;
        try {
          const payload = JSON.parse(evt.data) as {
            gpu_queue: GPUQueueStatus;
            stream_monitors: MonitorSnapshot[];
          };
          setHealth((prev) =>
            prev
              ? {
                  ...prev,
                  gpu_queue: payload.gpu_queue,
                  stream_monitors: payload.stream_monitors ?? [],
                }
              : prev,
          );
        } catch {
          // ignore malformed frame
        }
      };
    } catch {
      setWsConnected(false);
    }

    pollTimer = window.setInterval(() => {
      void fetchHealth();
    }, 8000);

    return () => {
      active = false;
      ws?.close();
      if (pollTimer !== null) window.clearInterval(pollTimer);
    };
  }, []);

  return { health, wsConnected };
}
