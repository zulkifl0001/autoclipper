import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Layers, Plus, Radar, RefreshCw, ShieldCheck, Sparkles } from "lucide-react";
import {
  api,
  type AutonomyMode,
  type Campaign,
  type CampaignLifecycleStatus,
  type CampaignType,
  type EditingPreset,
  type WhopBountyCandidate,
} from "../api/client";

type BucketCategory = "GTA6" | "STREAMERS" | "PODCASTS_BUSINESS" | "MUSIC_CULTURE" | "ALL";
type StatusFilter = "ACTIVE" | "ALL" | "ENDED";

function parsePreset(raw: string): EditingPreset {
  try {
    return JSON.parse(raw) as EditingPreset;
  } catch {
    return {};
  }
}

export function Campaigns() {
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [bounties, setBounties] = useState<WhopBountyCandidate[]>([]);
  const [lifecycle, setLifecycle] = useState<CampaignLifecycleStatus | null>(null);
  const [bucket, setBucket] = useState<BucketCategory>("GTA6");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("ACTIVE");
  const [importing, setImporting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [importNotice, setImportNotice] = useState<string | null>(null);

  const [name, setName] = useState("");
  const [type, setType] = useState<CampaignType>("BOUNTY");
  const [mode, setMode] = useState<AutonomyMode>("AUTOPILOT");
  const [rpm, setRpm] = useState(1.5);
  const [whopUrl, setWhopUrl] = useState("");
  const [tags, setTags] = useState("#gta6 #gtavi #clips");

  const load = useCallback(async () => {
    const [campList, bountyList, lifeStatus] = await Promise.all([
      api.listCampaigns(),
      api.discoverWhopBounties(bucket),
      api.getCampaignLifecycleStatus().catch(() => null),
    ]);
    setCampaigns(campList);
    setBounties(bountyList);
    setLifecycle(lifeStatus);
  }, [bucket]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleAutoImport = async (bountyIds?: string[]) => {
    setImporting(true);
    setImportNotice(null);
    try {
      const res = await api.autoImportWhopBounties({
        category: bucket,
        max_count: 4,
        bounty_ids: bountyIds,
      });
      setImportNotice(
        `Provisioned bucket account ${res.bucket_account.handle} and imported ${res.imported_campaigns.length} new campaign(s) + ${res.imported_sources.length} Live Radar source(s).`,
      );
      await load();
    } finally {
      setImporting(false);
    }
  };

  const handleSyncLifecycle = async () => {
    setSyncing(true);
    setImportNotice(null);
    try {
      const res = await api.syncCampaignLifecycle(true, true);
      setLifecycle(res.status);
      const retiredCount = res.summary?.retired.length ?? 0;
      const rotatedCount = res.summary?.rotated.length ?? 0;
      setImportNotice(
        `Synced ${res.summary?.checked_count ?? 0} active campaign(s): retired ${retiredCount} ended/paused, auto-rotated ${rotatedCount} open ${res.status.focus_niche} campaign(s).`,
      );
      await load();
    } finally {
      setSyncing(false);
    }
  };

  const updateLifecycleConfig = async (patch: {
    focus_niche?: "GTA6" | "STREAMERS" | "ALL";
    auto_rotate_new?: boolean;
    include_logo_campaigns?: boolean;
  }) => {
    const updated = await api.configureCampaignLifecycle(patch);
    setLifecycle(updated);
  };

  const handleCreate = async (e: FormEvent) => {
    e.preventDefault();
    const isTheme = type === "THEME_PAGE";
    await api.createCampaign({
      name: name.trim(),
      type,
      autonomy_mode: mode,
      score_threshold: isTheme ? 80 : 75,
      min_duration_sec: isTheme ? 61 : 18,
      max_duration_sec: isTheme ? 88 : 55,
      rpm_rate: rpm,
      whop_campaign_url: whopUrl.trim() || undefined,
      required_tags: tags.trim(),
      editing_preset_json: {
        captions_style: isTheme ? "hormozi_cyan" : "hormozi_yellow",
        enable_cold_open: true,
        enable_ai_intro: isTheme,
        enable_broll: isTheme,
        enable_chat_overlay: !isTheme,
        hash_randomize: true,
      },
    });
    setName("");
    setWhopUrl("");
    await load();
  };

  const togglePreset = async (c: Campaign, key: keyof EditingPreset) => {
    const preset = parsePreset(c.editing_preset_json);
    const updated = { ...preset, [key]: !preset[key] };
    await api.patchCampaign(c.id, { editing_preset_json: updated });
    await load();
  };

  const setAutonomy = async (c: Campaign, nextMode: AutonomyMode) => {
    await api.patchCampaign(c.id, { autonomy_mode: nextMode });
    await load();
  };

  const setCampaignStatus = async (c: Campaign, status: "ACTIVE" | "PAUSED" | "COMPLETED") => {
    await api.patchCampaign(c.id, { status });
    await load();
  };

  const activeCampaigns = campaigns.filter((c) => c.status === "ACTIVE");
  const endedCampaigns = campaigns.filter((c) => c.status !== "ACTIVE");
  const filteredCampaigns =
    statusFilter === "ACTIVE"
      ? activeCampaigns
      : statusFilter === "ENDED"
        ? endedCampaigns
        : campaigns;

  return (
    <div className="space-y-6">
      {/* Campaign Lifecycle & GTA 6 Auto-Rotation */}
      {lifecycle && (
        <div className="rounded-2xl border border-indigo-500/30 bg-slate-900/80 p-5 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="flex items-center gap-2 text-base font-semibold text-white">
                <ShieldCheck className="h-4 w-4 text-indigo-400" />
                Live Campaign Guard &amp; Auto-Rotation
              </h2>
              <p className="mt-0.5 text-xs text-slate-400">
                Audits Content Rewards every 30m and before every upload, retires ended pools, and
                rotates open <span className="font-semibold text-cyan-300">{lifecycle.focus_niche}</span>{" "}
                campaigns into Live Radar automatically.
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <select
                value={lifecycle.focus_niche}
                onChange={(e) =>
                  void updateLifecycleConfig({
                    focus_niche: e.target.value as "GTA6" | "STREAMERS" | "ALL",
                  })
                }
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
              >
                <option value="GTA6">Focus: GTA 6</option>
                <option value="STREAMERS">Focus: Streamers</option>
                <option value="ALL">Focus: All Bounties</option>
              </select>

              <button
                type="button"
                onClick={() =>
                  void updateLifecycleConfig({ auto_rotate_new: !lifecycle.auto_rotate_new })
                }
                className={`rounded-lg border px-3 py-1.5 text-xs font-semibold ${
                  lifecycle.auto_rotate_new
                    ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-200"
                    : "border-slate-700 bg-slate-950 text-slate-400"
                }`}
              >
                Auto-Rotate: {lifecycle.auto_rotate_new ? "ON" : "OFF"}
              </button>

              <button
                type="button"
                onClick={() =>
                  void updateLifecycleConfig({
                    include_logo_campaigns: !lifecycle.include_logo_campaigns,
                  })
                }
                className={`rounded-lg border px-3 py-1.5 text-xs font-semibold ${
                  lifecycle.include_logo_campaigns
                    ? "border-cyan-500/40 bg-cyan-500/15 text-cyan-200"
                    : "border-slate-700 bg-slate-950 text-slate-400"
                }`}
              >
                Logo Bounties: {lifecycle.include_logo_campaigns ? "ON" : "OFF"}
              </button>

              <button
                type="button"
                disabled={syncing}
                onClick={() => void handleSyncLifecycle()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-500 px-3.5 py-1.5 text-xs font-bold text-white hover:bg-indigo-400 disabled:opacity-50"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${syncing ? "animate-spin" : ""}`} />
                {syncing ? "Syncing..." : "Sync & Rotate Now"}
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-400">
            <span>
              Target active {lifecycle.focus_niche}:{" "}
              <strong className="text-white">{lifecycle.target_active_campaigns}</strong>
            </span>
            <span>·</span>
            <span>
              Last sync:{" "}
              <strong className="text-slate-200">{lifecycle.last_sync_at ?? "Pending"}</strong>
            </span>
            {lifecycle.recent_events.slice(0, 2).map((evt, idx) => (
              <span key={`${evt.timestamp}-${idx}`} className="text-slate-300">
                · {evt.message}
              </span>
            ))}
          </div>
        </div>
      )}

      {/* Whop Content Rewards Auto-Searcher */}
      <div className="rounded-2xl border border-emerald-500/30 bg-slate-900/80 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="flex items-center gap-2 text-base font-semibold text-white">
              <Sparkles className="h-4 w-4 text-emerald-400" />
              Whop Content Rewards Auto-Searcher
            </h2>
            <p className="mt-0.5 text-xs text-slate-400">
              Scans <span className="text-slate-200">contentrewards.com/c/discover</span>, prioritizes
              open GTA 6 &amp; low-saturation pools, resolves creator channels, and keeps Live Radar fed.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-full bg-emerald-500/15 px-3 py-1 text-xs font-semibold text-emerald-300">
              {bucket === "GTA6"
                ? "Priority Niche: GTA 6 Campaigns"
                : bucket === "STREAMERS"
                  ? "Streamer Bucket"
                  : bucket === "PODCASTS_BUSINESS"
                    ? "Podcasts & Business"
                    : bucket === "MUSIC_CULTURE"
                      ? "Music & Culture"
                      : "All Open Bounties"}
            </span>
            <select
              value={bucket}
              onChange={(e) => setBucket(e.target.value as BucketCategory)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
            >
              <option value="GTA6">GTA 6 Focus (Priority)</option>
              <option value="STREAMERS">All Streamers</option>
              <option value="PODCASTS_BUSINESS">Podcasts &amp; Business</option>
              <option value="MUSIC_CULTURE">Music &amp; Culture</option>
              <option value="ALL">All Categories</option>
            </select>
            <button
              type="button"
              disabled={importing || bounties.length === 0}
              onClick={() => void handleAutoImport()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3.5 py-2 text-xs font-bold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
            >
              <Radar className="h-3.5 w-3.5" />
              {importing ? "Importing..." : "1-Click Auto-Import Top Bounties"}
            </button>
          </div>
        </div>

        {importNotice && (
          <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
            {importNotice}
          </div>
        )}

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-slate-800 text-slate-400">
                <th className="py-2 pr-3">Campaign / Creator</th>
                <th className="py-2 pr-3">Signals</th>
                <th className="py-2 pr-3">Platform</th>
                <th className="py-2 pr-3">Auto-Resolved Channel</th>
                <th className="py-2 pr-3">RPM</th>
                <th className="py-2 pr-3">Remaining Pool</th>
                <th className="py-2 pr-3">ROI</th>
                <th className="py-2">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {bounties.map((b) => (
                <tr key={b.bounty_id}>
                  <td className="py-2.5 pr-3">
                    <div className="font-semibold text-white">{b.title}</div>
                    <div className="text-[11px] text-slate-400">{b.creator_name}</div>
                  </td>
                  <td className="py-2.5 pr-3">
                    <div className="flex flex-wrap gap-1">
                      {b.is_gta && (
                        <span className="rounded bg-cyan-500/20 px-1.5 py-0.5 text-[10px] font-bold text-cyan-200">
                          GTA 6
                        </span>
                      )}
                      {b.is_new && (
                        <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-bold text-emerald-200">
                          NEW
                        </span>
                      )}
                      {b.campaign_type && (
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] uppercase text-slate-300">
                          {b.campaign_type}
                        </span>
                      )}
                      {b.creator_count !== undefined && b.creator_count !== null && (
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                          {b.creator_count} clippers
                        </span>
                      )}
                      {b.is_logo_campaign && (
                        <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-amber-200">
                          Logo Req
                        </span>
                      )}
                      {b.is_audio_campaign && (
                        <span className="rounded bg-purple-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-purple-200">
                          Audio
                        </span>
                      )}
                      {b.is_english === false && (
                        <span className="rounded bg-rose-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-rose-200">
                          Non-EN
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="py-2.5 pr-3">
                    <span className="rounded bg-slate-800 px-2 py-0.5 text-slate-200">
                      {b.platform}
                    </span>
                  </td>
                  <td className="py-2.5 pr-3 text-cyan-300 truncate max-w-[200px]">
                    {b.channel_url}
                  </td>
                  <td className="py-2.5 pr-3 font-semibold text-emerald-300">
                    ${b.rpm_rate.toFixed(2)}/1k
                  </td>
                  <td className="py-2.5 pr-3 text-slate-300">
                    ${b.remaining_budget_usd.toLocaleString()} ({b.budget_remaining_pct}%)
                  </td>
                  <td className="py-2.5 pr-3 font-bold text-amber-300">{b.roi_score}</td>
                  <td className="py-2.5">
                    <button
                      type="button"
                      disabled={importing}
                      onClick={() => void handleAutoImport([b.bounty_id])}
                      className="rounded-md bg-slate-800 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-slate-700"
                    >
                      + Import
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Create Campaign */}
      <form
        onSubmit={handleCreate}
        className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4"
      >
        <h2 className="flex items-center gap-2 text-base font-semibold text-white">
          <Layers className="h-4 w-4 text-indigo-400" />
          New Monetization Campaign
        </h2>

        <div className="grid gap-3 md:grid-cols-4">
          <input
            type="text"
            required
            placeholder="Campaign Name (e.g. Boeshi GTA 6 Clipping)"
            value={name}
            onChange={(e) => setName(e.target.value)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white md:col-span-2"
          />
          <select
            value={type}
            onChange={(e) => setType(e.target.value as CampaignType)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
          >
            <option value="BOUNTY">Bounty Campaign (18–55s)</option>
            <option value="THEME_PAGE">Niche Theme Page (61–88s)</option>
          </select>
          <select
            value={mode}
            onChange={(e) => setMode(e.target.value as AutonomyMode)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
          >
            <option value="COPILOT">COPILOT (Dashboard Review)</option>
            <option value="AUTOPILOT">AUTOPILOT (Paced Queue)</option>
            <option value="BLITZ">BLITZ (Instant Live Publish)</option>
          </select>
        </div>

        <div className="grid gap-3 md:grid-cols-4">
          <input
            type="number"
            step="0.05"
            min="0"
            value={rpm}
            onChange={(e) => setRpm(Number(e.target.value))}
            placeholder="RPM ($/1k views)"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
          />
          <input
            type="text"
            value={tags}
            onChange={(e) => setTags(e.target.value)}
            placeholder="Required #tags @mentions"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
          />
          <input
            type="url"
            value={whopUrl}
            onChange={(e) => setWhopUrl(e.target.value)}
            placeholder="Whop Bounty URL (optional)"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
          />
          <button
            type="submit"
            className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-indigo-500 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-400"
          >
            <Plus className="h-4 w-4" /> Create Campaign
          </button>
        </div>
      </form>

      {/* Campaign Filter Tabs */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          {(
            [
              ["ACTIVE", `Active (${activeCampaigns.length})`],
              ["ENDED", `Ended / Paused (${endedCampaigns.length})`],
              ["ALL", `All (${campaigns.length})`],
            ] as Array<[StatusFilter, string]>
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setStatusFilter(key)}
              className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                statusFilter === key
                  ? "bg-indigo-500 text-white"
                  : "bg-slate-900 text-slate-400 hover:bg-slate-800"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {/* Campaign Cards */}
      <div className="grid gap-4 md:grid-cols-2">
        {filteredCampaigns.map((c) => {
          const preset = parsePreset(c.editing_preset_json);
          const live = preset.live_status;
          const badgeClass =
            c.status === "ACTIVE"
              ? "bg-emerald-500/15 text-emerald-300"
              : c.status === "PAUSED"
                ? "bg-amber-500/15 text-amber-300"
                : "bg-slate-800 text-slate-400";
          return (
            <div
              key={c.id}
              className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4"
            >
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h3 className="font-semibold text-white">{c.name}</h3>
                  <p className="mt-0.5 text-xs text-slate-400">
                    {c.type} · {c.min_duration_sec}–{c.max_duration_sec}s · Score ≥ {c.score_threshold} ·
                    ${c.rpm_rate.toFixed(2)} RPM
                  </p>
                  {live && (
                    <p className="mt-1 text-[11px] text-slate-400">
                      {live.budget_remaining_usd != null && live.budget_total_usd != null && (
                        <span>
                          Pool: ${live.budget_remaining_usd.toLocaleString()} / $
                          {live.budget_total_usd.toLocaleString()} ({live.budget_remaining_pct ?? "?"}%)
                        </span>
                      )}
                      {live.closed_reason && (
                        <span className="ml-2 text-rose-300">· Closed: {live.closed_reason}</span>
                      )}
                    </p>
                  )}
                </div>
                <div className="flex items-center gap-1.5">
                  <span className={`rounded-md px-2 py-0.5 text-xs font-semibold ${badgeClass}`}>
                    {c.status}
                  </span>
                  {c.status === "ACTIVE" ? (
                    <button
                      type="button"
                      onClick={() => void setCampaignStatus(c, "PAUSED")}
                      className="rounded bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300 hover:bg-slate-700"
                    >
                      Pause
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={() => void setCampaignStatus(c, "ACTIVE")}
                      className="rounded bg-emerald-500/20 px-2 py-0.5 text-[11px] text-emerald-200 hover:bg-emerald-500/30"
                    >
                      Resume
                    </button>
                  )}
                </div>
              </div>

              <div className="space-y-1.5">
                <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                  Autonomy Tier
                </span>
                <div className="grid grid-cols-3 gap-2">
                  {(["COPILOT", "AUTOPILOT", "BLITZ"] as AutonomyMode[]).map((tier) => (
                    <button
                      key={tier}
                      type="button"
                      onClick={() => void setAutonomy(c, tier)}
                      className={`rounded-lg py-1.5 text-xs font-bold transition ${
                        c.autonomy_mode === tier
                          ? tier === "BLITZ"
                            ? "bg-rose-500 text-white"
                            : tier === "AUTOPILOT"
                              ? "bg-indigo-500 text-white"
                              : "bg-emerald-500 text-slate-950"
                          : "bg-slate-800 text-slate-400 hover:bg-slate-700"
                      }`}
                    >
                      {tier}
                    </button>
                  ))}
                </div>
              </div>

              <div className="flex flex-wrap gap-2 pt-1">
                {(
                  [
                    ["enable_cold_open", "3s Cold Open"],
                    ["enable_ai_intro", "5s AI Intro"],
                    ["enable_broll", "B-Roll Popups"],
                    ["enable_chat_overlay", "Live Chat HUD"],
                    ["hash_randomize", "Hash Randomize"],
                  ] as Array<[keyof EditingPreset, string]>
                ).map(([key, label]) => {
                  const active = Boolean(preset[key]);
                  return (
                    <button
                      key={key}
                      type="button"
                      onClick={() => void togglePreset(c, key)}
                      className={`rounded-full border px-2.5 py-1 text-xs font-medium transition ${
                        active
                          ? "border-cyan-400/50 bg-cyan-500/15 text-cyan-200"
                          : "border-slate-700 bg-slate-950 text-slate-500"
                      }`}
                    >
                      {active ? "✓ " : ""}
                      {label}
                    </button>
                  );
                })}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
