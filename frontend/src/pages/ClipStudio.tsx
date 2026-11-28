import { useCallback, useEffect, useMemo, useState, type CSSProperties } from "react";
import {
  Award,
  Check,
  Clock,
  ExternalLink,
  Film,
  Flame,
  Layers,
  RefreshCw,
  Save,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  X,
} from "lucide-react";
import {
  api,
  type BatchGraderReport,
  type Clip,
  type ClipGradeReport,
  type ClipStatus,
  type GraderConfig,
  type LayoutMode,
  type Publication,
  type SocialAccount,
} from "../api/client";

const STATUS_TABS: Array<"ALL" | ClipStatus> = [
  "ALL",
  "REVIEW",
  "APPROVED",
  "SCHEDULED",
  "PUBLISHED",
  "REJECTED",
];

function safeParseJson<T>(raw: string | null | undefined, fallback: T): T {
  if (!raw) return fallback;
  try {
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

export function ClipStudio() {
  const [clips, setClips] = useState<Clip[]>([]);
  const [accounts, setAccounts] = useState<SocialAccount[]>([]);
  const [selectedAcctId, setSelectedAcctId] = useState<number>(0);
  const [dryRun, setDryRun] = useState(false);
  const [lastPub, setLastPub] = useState<Publication | null>(null);
  const [clipPubs, setClipPubs] = useState<Publication[]>([]);
  const [publishing, setPublishing] = useState(false);
  const [retryingPubId, setRetryingPubId] = useState<number | null>(null);
  const [overrideUrls, setOverrideUrls] = useState<Record<number, string>>({});
  const [batchReport, setBatchReport] = useState<BatchGraderReport | null>(null);
  const [graderCfg, setGraderCfg] = useState<GraderConfig | null>(null);
  const [keyProvider, setKeyProvider] = useState<"GEMINI" | "GROQ">("GEMINI");
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [savingKey, setSavingKey] = useState(false);
  const [gradingFleet, setGradingFleet] = useState(false);
  const [gradingSingle, setGradingSingle] = useState(false);
  const [recomputingHype, setRecomputingHype] = useState(false);
  const [sortBy, setSortBy] = useState<"hype" | "score" | "newest">("hype");

  const [filter, setFilter] = useState<"ALL" | ClipStatus>("ALL");
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  const [editTitle, setEditTitle] = useState("");
  const [editCaption, setEditCaption] = useState("");
  const [editHashtags, setEditHashtags] = useState("");
  const [editStart, setEditStart] = useState(0);
  const [editEnd, setEditEnd] = useState(0);
  const [editLayout, setEditLayout] = useState<LayoutMode>("SPLIT_GAMEPLAY_FACECAM");

  const loadClips = useCallback(async () => {
    const [data, accts, gCfg] = await Promise.all([
      api.listClips(filter),
      api.listAccounts(),
      api.getGraderConfig(),
    ]);
    setClips(data);
    setGraderCfg(gCfg);
    const publishable = accts.filter((a) => a.platform !== "WHOP");
    setAccounts(publishable);
    if (publishable.length > 0 && !publishable.some((a) => a.id === selectedAcctId)) {
      setSelectedAcctId(publishable[0].id);
    }
    if (data.length > 0 && !data.some((c) => c.id === selectedId)) {
      setSelectedId(data[0].id);
    }
  }, [filter, selectedId, selectedAcctId]);

  useEffect(() => {
    void loadClips();
  }, [loadClips]);

  const handleSaveFreeKey = async () => {
    const trimmed = apiKeyInput.trim();
    if (!trimmed) return;
    setSavingKey(true);
    setMsg(null);
    try {
      const updatedCfg = await api.saveGraderConfig(
        keyProvider === "GEMINI" ? { gemini_api_key: trimmed } : { groq_api_key: trimmed },
      );
      setGraderCfg(updatedCfg);
      setApiKeyInput("");
      setMsg(
        `Saved ${updatedCfg.active_provider} free-tier key to .env! LLM Judge is now active.`,
      );
    } finally {
      setSavingKey(false);
    }
  };

  const handleBuildReport = async (refresh = true) => {
    setGradingFleet(true);
    setMsg(null);
    try {
      const report = await api.getGraderReport(refresh);
      setBatchReport(report);
      setMsg(
        `Graded ${report.total_graded} clip(s) at $0.00 cost · Avg ${report.avg_overall_score}/100.`,
      );
      await loadClips();
    } finally {
      setGradingFleet(false);
    }
  };

  const handleRegradeClip = async (clipId: number) => {
    setGradingSingle(true);
    setMsg(null);
    try {
      const res = await api.gradeClip(clipId);
      setMsg(
        `Clip #${clipId} graded ${res.grade.letter_grade} (${res.grade.overall_grade_score}/100) for $0.00.`,
      );
      await loadClips();
    } finally {
      setGradingSingle(false);
    }
  };

  const sortedClips = useMemo(() => {
    const arr = [...clips];
    if (sortBy === "hype") {
      arr.sort(
        (a, b) =>
          (b.hype_factor ?? 0) - (a.hype_factor ?? 0) ||
          b.virality_score - a.virality_score ||
          b.id - a.id,
      );
    } else if (sortBy === "score") {
      arr.sort((a, b) => b.virality_score - a.virality_score || (b.hype_factor ?? 0) - (a.hype_factor ?? 0));
    }
    return arr;
  }, [clips, sortBy]);

  const handleRecomputeHype = async () => {
    setRecomputingHype(true);
    setMsg(null);
    try {
      const res = await api.recomputeHype();
      setMsg(`Computed audio+motion Hype Factor for ${res.updated_count} clip(s).`);
      await loadClips();
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Failed to recompute hype factors");
    } finally {
      setRecomputingHype(false);
    }
  };

  const selected = sortedClips.find((c) => c.id === selectedId) ?? sortedClips[0] ?? null;

  useEffect(() => {
    if (!selected) {
      setClipPubs([]);
      return;
    }
    const copy = safeParseJson<{ post_caption?: string; hashtags?: string[] }>(
      selected.copy_metadata_json,
      {},
    );
    setEditTitle(selected.title);
    setEditCaption(copy.post_caption ?? "");
    setEditHashtags((copy.hashtags ?? []).join(" "));
    setEditStart(selected.raw_start_sec);
    setEditEnd(selected.raw_end_sec);
    setEditLayout(selected.layout_mode);
    void api
      .listPublications(selected.id)
      .then(setClipPubs)
      .catch(() => setClipPubs([]));
  }, [selected]);

  const handleSaveMeta = async () => {
    if (!selected) return;
    setSaving(true);
    setMsg(null);
    try {
      const prevCopy = safeParseJson<Record<string, unknown>>(selected.copy_metadata_json, {});
      await api.patchClip(selected.id, {
        title: editTitle,
        raw_start_sec: editStart,
        raw_end_sec: editEnd,
        layout_mode: editLayout,
        copy_metadata_json: {
          ...prevCopy,
          post_caption: editCaption,
          hashtags: editHashtags
            .split(/\s+/)
            .map((t) => t.trim())
            .filter(Boolean),
        },
      });
      setMsg("Saved clip metadata & trim points.");
      await loadClips();
    } finally {
      setSaving(false);
    }
  };

  const handleDecision = async (clipId: number, approve: boolean) => {
    setMsg(null);
    if (approve) {
      await api.approveClip(clipId);
      setMsg(`Clip #${clipId} approved for publishing.`);
    } else {
      await api.rejectClip(clipId);
      setMsg(`Clip #${clipId} rejected.`);
    }
    await loadClips();
  };

  const handlePublish = async (clipId: number, immediate = true) => {
    if (!selectedAcctId) return;
    setPublishing(true);
    setMsg(null);
    try {
      const pub = await api.publishClip(clipId, {
        account_id: selectedAcctId,
        immediate,
        dry_run: dryRun,
      });
      setLastPub(pub);
      setMsg(
        immediate
          ? `Published to ${pub.post_url} (Whop claim: ${pub.whop_submission_status})`
          : `Scheduled clip #${clipId} for ${pub.scheduled_for}`,
      );
      await loadClips();
      setClipPubs(await api.listPublications(clipId));
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Publish failed");
    } finally {
      setPublishing(false);
    }
  };

  const handlePublishAllActive = async (clipId: number) => {
    const activeAccts = accounts.filter((a) => a.status === "ACTIVE");
    if (activeAccts.length === 0) {
      setMsg("No ACTIVE social accounts found in Accounts Vault.");
      return;
    }
    setPublishing(true);
    setMsg(null);
    const successes: string[] = [];
    const failures: string[] = [];
    try {
      for (const acct of activeAccts) {
        try {
          const pub = await api.publishClip(clipId, {
            account_id: acct.id,
            immediate: true,
            dry_run: dryRun,
          });
          setLastPub(pub);
          successes.push(`${acct.platform} (${pub.whop_submission_status})`);
        } catch (err) {
          failures.push(`${acct.platform}: ${err instanceof Error ? err.message : "failed"}`);
        }
      }
      setMsg(
        [
          successes.length > 0 ? `Published: ${successes.join(", ")}` : "",
          failures.length > 0 ? `Errors: ${failures.join(" | ")}` : "",
        ]
          .filter(Boolean)
          .join(" · "),
      );
      await loadClips();
      setClipPubs(await api.listPublications(clipId));
    } finally {
      setPublishing(false);
    }
  };

  const handleRetryWhop = async (pubId: number, clipId: number) => {
    setRetryingPubId(pubId);
    setMsg(null);
    try {
      const override = overrideUrls[pubId]?.trim() || undefined;
      const updated = await api.retryWhopClaim(pubId, dryRun, override);
      setMsg(`Whop claim status for #${pubId}: ${updated.whop_submission_status}`);
      setClipPubs(await api.listPublications(clipId));
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Whop claim retry failed");
    } finally {
      setRetryingPubId(null);
    }
  };

  const breakdownRaw = safeParseJson<Record<string, unknown>>(selected?.score_breakdown_json, {});
  const numericBreakdown = Object.entries(breakdownRaw).filter(
    (entry): entry is [string, number] => typeof entry[1] === "number",
  );
  const selectedGrade =
    breakdownRaw.grader && typeof breakdownRaw.grader === "object"
      ? (breakdownRaw.grader as ClipGradeReport)
      : null;
  const selectedHype =
    breakdownRaw.hype_factor && typeof breakdownRaw.hype_factor === "object"
      ? (breakdownRaw.hype_factor as {
          total_hype_factor?: number;
          opening_hype?: number;
          peak_hype?: number;
          opening_mean_db?: number;
          peak_burst_db?: number;
          max_peak_db?: number;
          opening_motion?: number;
          peak_motion?: number;
        })
      : null;
  const coldOpen = safeParseJson<{ text?: string; start_sec?: number; end_sec?: number } | null>(
    selected?.cold_open_json,
    null,
  );

  return (
    <div className="space-y-5">
      {/* Zero-Cost LLM Video Judge & Self-Improvement Report */}
      <div className="rounded-2xl border border-indigo-500/30 bg-slate-900/80 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="flex items-center gap-2 text-base font-semibold text-white">
                <Sparkles className="h-4 w-4 text-indigo-400" />
                LLM Video Judge &amp; Self-Improvement Report
              </h2>
              <span
                className={`rounded-full px-2.5 py-0.5 text-[11px] font-bold ${
                  graderCfg?.llm_configured
                    ? "bg-emerald-500/15 text-emerald-300"
                    : "bg-amber-500/15 text-amber-300"
                }`}
              >
                {graderCfg?.llm_configured
                  ? `LLM Judge Active: ${
                      graderCfg.active_provider === "GEMINI"
                        ? `${graderCfg.gemini_judge_model ?? "gemini-3-flash-preview"} (Auto-Fallback Ready)`
                        : `${graderCfg.active_provider} (${graderCfg.groq_model})`
                    }`
                  : "No LLM Key Set — Using Local Fallback"}
              </span>
            </div>
            <p className="mt-0.5 text-xs text-slate-400">
              Clip Judge: <span className="text-slate-200">VideoCriticAgent</span> (
              {graderCfg?.gemini_judge_model ?? "gemini-3-flash-preview"}) · Final Report:{" "}
              <span className="text-slate-200">PipelineStrategistAgent</span> ·{" "}
              <span className="text-emerald-300">
                Quota-Saver Mode: 0 background requests · Max 2 requests per full report
              </span>
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {graderCfg && (
              <select
                value={graderCfg.gemini_judge_model ?? "gemini-3-flash-preview"}
                onChange={(e) => {
                  const nextModel = e.target.value;
                  void api.saveGraderConfig({ gemini_judge_model: nextModel }).then(setGraderCfg);
                }}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-xs text-white"
              >
                <option value="gemini-3-flash-preview">
                  Judge: Gemini 3 Flash (Primary Free Tier)
                </option>
                <option value="gemini-3.1-flash-lite">
                  Judge: Gemini 3.1 Flash-Lite (High Quota Backup)
                </option>
                <option value="gemini-3.1-pro-preview">Judge: Gemini 3.1 Pro</option>
              </select>
            )}
            <button
              type="button"
              disabled={gradingFleet}
              onClick={() => void handleBuildReport(true)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-500 px-3.5 py-2 text-xs font-bold text-white hover:bg-indigo-400 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${gradingFleet ? "animate-spin" : ""}`} />
              {gradingFleet ? "LLM Judging Clips..." : "Grade All Clips & Build Report"}
            </button>
          </div>
        </div>

        {/* 1-Click Free-Tier Key Setup Bar */}
        <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-800 bg-slate-950/60 p-2.5 text-xs">
          <select
            value={keyProvider}
            onChange={(e) => setKeyProvider(e.target.value as "GEMINI" | "GROQ")}
            className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-white"
          >
            <option value="GEMINI">Free Gemini Key (aistudio.google.com/apikey)</option>
            <option value="GROQ">Free Groq Key (console.groq.com/keys)</option>
          </select>
          <input
            type="password"
            value={apiKeyInput}
            onChange={(e) => setApiKeyInput(e.target.value)}
            placeholder={
              keyProvider === "GEMINI"
                ? "Paste free GEMINI_API_KEY (AIza...)"
                : "Paste free GROQ_API_KEY (gsk_...)"
            }
            className="min-w-[240px] flex-1 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-white"
          />
          <button
            type="button"
            disabled={savingKey || !apiKeyInput.trim()}
            onClick={() => void handleSaveFreeKey()}
            className="rounded-lg bg-emerald-500 px-3 py-1.5 text-xs font-bold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
          >
            {savingKey ? "Saving..." : "Save Free Key"}
          </button>
        </div>

        {batchReport && (
          <div className="space-y-4 border-t border-slate-800 pt-4">
            {batchReport.llm_executive_summary && (
              <div className="rounded-xl border border-indigo-500/30 bg-indigo-500/10 p-3.5 text-xs text-indigo-100 whitespace-pre-line">
                <div className="mb-1 text-[11px] font-bold uppercase tracking-wider text-indigo-300">
                  {batchReport.report_agent ??
                    (batchReport.llm_powered
                      ? `PipelineStrategistAgent (${batchReport.llm_provider})`
                      : "Executive Summary (Fallback Mode)")}
                </div>
                {batchReport.llm_executive_summary}
              </div>
            )}

            <div className="grid gap-3 sm:grid-cols-6">
              <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                <div className="text-[11px] text-slate-400">Fleet Avg Score</div>
                <div className="mt-1 text-lg font-bold text-emerald-300">
                  {batchReport.avg_overall_score}/100
                </div>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                <div className="text-[11px] text-slate-400">Avg Entertainment</div>
                <div className="mt-1 text-lg font-bold text-pink-300">
                  {batchReport.avg_subscores.entertainment_value_score ?? 0}/100
                </div>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                <div className="text-[11px] text-slate-400">Grades (S/A/B/C/D)</div>
                <div className="mt-1 text-xs font-semibold text-white">
                  S:{batchReport.letter_counts.S ?? 0} · A:{batchReport.letter_counts.A ?? 0} · B:
                  {batchReport.letter_counts.B ?? 0} · C:{batchReport.letter_counts.C ?? 0} · D:
                  {batchReport.letter_counts.D ?? 0}
                </div>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                <div className="text-[11px] text-slate-400">Avg WPM</div>
                <div className="mt-1 text-lg font-bold text-cyan-300">
                  {batchReport.avg_telemetry.avg_wpm}
                </div>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                <div className="text-[11px] text-slate-400">Avg Dead Air</div>
                <div className="mt-1 text-lg font-bold text-amber-300">
                  {batchReport.avg_telemetry.avg_dead_air_pct}%
                </div>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                <div className="text-[11px] text-slate-400">Avg Audio dB</div>
                <div className="mt-1 text-lg font-bold text-white">
                  {batchReport.avg_telemetry.avg_mean_volume_db ?? "N/A"} dB
                </div>
              </div>
            </div>

            {batchReport.report_markdown_path && (
              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                <span>
                  Markdown Report saved to:{" "}
                  <span className="font-mono text-cyan-300">{batchReport.report_markdown_path}</span>
                </span>
                <span className="rounded-full bg-emerald-500/15 px-2.5 py-0.5 font-semibold text-emerald-300">
                  API Requests Used: {batchReport.api_requests_used ?? 0} ($0.00)
                </span>
              </div>
            )}

            <div className="space-y-2">
              <div className="text-xs font-semibold text-slate-200">
                Recommended System Tweaks (After Multi-Hour Run)
              </div>
              <div className="grid gap-2 md:grid-cols-2">
                {batchReport.system_tuning_recommendations.map((rec, idx) => (
                  <div
                    key={idx}
                    className="rounded-xl border border-slate-800 bg-slate-950/70 p-3 text-xs space-y-1"
                  >
                    <div className="font-semibold text-amber-300">{rec.parameter}</div>
                    <div className="text-slate-400">{rec.current_behavior}</div>
                    <div className="font-medium text-emerald-300">
                      → {rec.recommended_change}
                    </div>
                    <div className="text-[11px] text-slate-500">{rec.reason}</div>
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap gap-2">
          {STATUS_TABS.map((tab) => (
            <button
              key={tab}
              type="button"
              onClick={() => setFilter(tab)}
              className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                filter === tab
                  ? "bg-indigo-500 text-white"
                  : "bg-slate-900 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
              }`}
            >
              {tab}
            </button>
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value as "hype" | "score" | "newest")}
            aria-label="Sort clip queue"
            className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-white"
          >
            <option value="hype">Sort: Highest Hype Factor</option>
            <option value="score">Sort: Virality Score</option>
            <option value="newest">Sort: Newest</option>
          </select>
          <button
            type="button"
            disabled={recomputingHype}
            onClick={() => void handleRecomputeHype()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-orange-500/40 bg-orange-500/15 px-3 py-1.5 text-xs font-semibold text-orange-200 hover:bg-orange-500/25 disabled:opacity-50"
          >
            <Flame className={`h-3.5 w-3.5 ${recomputingHype ? "animate-pulse" : ""}`} />
            {recomputingHype ? "Analyzing Audio..." : "Recalculate Hype"}
          </button>
          {msg && <span className="text-xs font-medium text-emerald-300">{msg}</span>}
        </div>
      </div>

      {sortedClips.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-slate-800 p-12 text-center text-sm text-slate-400">
          No clips in {filter} queue yet. Trigger a VOD or live stream clip from Live Radar.
        </div>
      ) : (
        <div className="grid gap-6 lg:grid-cols-12">
          <div className="space-y-2.5 lg:col-span-4 max-h-[75vh] overflow-y-auto pr-1">
            {sortedClips.map((c) => (
              <button
                key={c.id}
                type="button"
                onClick={() => setSelectedId(c.id)}
                className={`w-full rounded-xl border p-3.5 text-left transition ${
                  selected?.id === c.id
                    ? "border-indigo-500 bg-indigo-500/10"
                    : "border-slate-800 bg-slate-900/70 hover:border-slate-700"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <span className="line-clamp-2 text-sm font-semibold text-white">{c.title}</span>
                  <div className="flex shrink-0 items-center gap-1">
                    {(c.hype_factor ?? 0) > 0 && (
                      <span
                        className="inline-flex items-center gap-0.5 rounded-md bg-orange-500/20 px-1.5 py-0.5 text-xs font-bold text-orange-300"
                        title="Total Hype Factor (Opening + Peak loudness/motion)"
                      >
                        <Flame className="h-3 w-3" />
                        {Number(c.hype_factor).toFixed(0)}
                      </span>
                    )}
                    <span className="rounded-md bg-amber-400/20 px-2 py-0.5 text-xs font-bold text-amber-300">
                      {c.virality_score}
                    </span>
                  </div>
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 font-medium text-slate-200">
                    {c.status}
                  </span>
                  <span>{c.duration_sec.toFixed(1)}s</span>
                  <span>{c.layout_mode}</span>
                  {c.compliance && !c.compliance.compliant && (
                    <span className="rounded bg-rose-500/20 px-1.5 py-0.5 font-semibold text-rose-300">
                      Brief Check
                    </span>
                  )}
                </div>
              </button>
            ))}
          </div>

          {selected && (
            <div className="grid gap-6 rounded-2xl border border-slate-800 bg-slate-900/70 p-5 md:grid-cols-12 lg:col-span-8">
              <div className="flex flex-col items-center md:col-span-5 space-y-3">
                <div className="relative aspect-[9/16] w-full max-w-[290px] overflow-hidden rounded-2xl border border-slate-700 bg-black shadow-xl">
                  {selected.media_url ? (
                    <video
                      key={selected.media_url}
                      src={selected.media_url}
                      controls
                      className="h-full w-full object-contain"
                    />
                  ) : (
                    <div className="flex h-full flex-col items-center justify-center gap-2 text-xs text-slate-500">
                      <Film className="h-8 w-8" />
                      <span>Preview unavailable</span>
                    </div>
                  )}
                </div>

                <div className="flex w-full max-w-[290px] gap-2">
                  <button
                    type="button"
                    onClick={() => void handleDecision(selected.id, true)}
                    className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-emerald-500 px-3 py-2 text-xs font-bold text-slate-950 hover:bg-emerald-400"
                  >
                    <Check className="h-4 w-4" /> Approve
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleDecision(selected.id, false)}
                    className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-rose-500/20 px-3 py-2 text-xs font-bold text-rose-300 hover:bg-rose-500/30"
                  >
                    <X className="h-4 w-4" /> Reject
                  </button>
                </div>

                {/* Publish & Whop Bounty Claim Box */}
                <div className="w-full max-w-[290px] rounded-xl border border-slate-800 bg-slate-950/70 p-3 space-y-2.5">
                  <div className="flex items-center justify-between">
                    <label className="text-[11px] font-semibold text-slate-400">
                      Publish Account
                    </label>
                    <button
                      type="button"
                      onClick={() => setDryRun((v) => !v)}
                      className={`rounded px-2 py-0.5 text-[10px] font-bold transition ${
                        dryRun
                          ? "bg-amber-500/20 text-amber-300 border border-amber-500/40"
                          : "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
                      }`}
                    >
                      {dryRun ? "Dry-Run (Simulated)" : "LIVE Upload"}
                    </button>
                  </div>
                  <select
                    value={selectedAcctId}
                    onChange={(e) => setSelectedAcctId(Number(e.target.value))}
                    className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-white"
                  >
                    {accounts.length === 0 && <option value={0}>Add account in Vault first</option>}
                    {accounts.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.platform}: {a.handle} ({a.status})
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    disabled={publishing || selectedAcctId === 0}
                    onClick={() => void handlePublish(selected.id, true)}
                    className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-indigo-500 px-3 py-2 text-xs font-bold text-white hover:bg-indigo-400 disabled:opacity-50"
                  >
                    <Send className="h-3.5 w-3.5" />
                    {publishing ? "Uploading..." : "Publish Now & Claim Whop"}
                  </button>
                  <div className="grid grid-cols-2 gap-1.5">
                    <button
                      type="button"
                      disabled={publishing || selectedAcctId === 0}
                      onClick={() => void handlePublish(selected.id, false)}
                      className="inline-flex items-center justify-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2 py-1.5 text-[11px] font-semibold text-slate-200 hover:bg-slate-800 disabled:opacity-50"
                    >
                      <Clock className="h-3 w-3" />
                      Schedule (Paced)
                    </button>
                    <button
                      type="button"
                      disabled={publishing || accounts.every((a) => a.status !== "ACTIVE")}
                      onClick={() => void handlePublishAllActive(selected.id)}
                      className="inline-flex items-center justify-center gap-1 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-2 py-1.5 text-[11px] font-semibold text-indigo-200 hover:bg-indigo-500/25 disabled:opacity-50"
                    >
                      <Layers className="h-3 w-3" />
                      Publish All
                    </button>
                  </div>
                  {lastPub && lastPub.clip_id === selected.id && (
                    <div className="text-[11px] text-cyan-300 break-all">
                      Latest: {lastPub.post_url ?? `Scheduled ${lastPub.scheduled_for}`} · Whop:{" "}
                      {lastPub.whop_submission_status}
                    </div>
                  )}
                  {clipPubs.length > 0 && (
                    <div className="border-t border-slate-800 pt-2 space-y-1.5">
                      <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                        Publications ({clipPubs.length})
                      </div>
                      {clipPubs.map((p) => (
                        <div
                          key={p.id}
                          className="rounded-lg bg-slate-900/90 p-2 text-[11px] space-y-1"
                        >
                          <div className="flex items-center justify-between gap-1">
                            <span className="font-semibold text-slate-200">
                              {p.account_platform ?? "SOCIAL"} ·{" "}
                              {p.published_at ? "PUBLISHED" : "SCHEDULED"}
                            </span>
                            <span
                              className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                                p.whop_submission_status === "SUBMITTED" ||
                                p.whop_submission_status === "VERIFIED"
                                  ? "bg-emerald-500/20 text-emerald-300"
                                  : p.whop_submission_status === "FAILED"
                                    ? "bg-rose-500/20 text-rose-300"
                                    : "bg-slate-800 text-slate-300"
                              }`}
                            >
                              Whop: {p.whop_submission_status}
                            </span>
                          </div>
                          {p.post_url ? (
                            <a
                              href={p.post_url}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 text-cyan-300 hover:underline break-all"
                            >
                              {p.post_url}
                              <ExternalLink className="h-3 w-3 shrink-0" />
                            </a>
                          ) : (
                            <div className="text-slate-400">Scheduled: {p.scheduled_for}</div>
                          )}
                          {p.post_url &&
                            (p.whop_submission_status === "FAILED" ||
                              p.whop_submission_status === "PENDING") && (
                              <div className="space-y-1 pt-0.5">
                                <input
                                  type="url"
                                  value={overrideUrls[p.id] ?? ""}
                                  onChange={(e) =>
                                    setOverrideUrls((prev) => ({ ...prev, [p.id]: e.target.value }))
                                  }
                                  placeholder="Optional live post URL (for TikTok drafts)"
                                  className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[10px] text-white"
                                />
                                <button
                                  type="button"
                                  disabled={retryingPubId === p.id}
                                  onClick={() => void handleRetryWhop(p.id, selected.id)}
                                  className="inline-flex items-center gap-1 rounded bg-amber-500/20 px-2 py-0.5 text-[10px] font-semibold text-amber-200 hover:bg-amber-500/30 disabled:opacity-50"
                                >
                                  <RefreshCw className="h-2.5 w-2.5" />
                                  {retryingPubId === p.id ? "Retrying..." : "Retry Whop"}
                                </button>
                              </div>
                            )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>

              <div className="space-y-4 md:col-span-7">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span
                    className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium ${
                      selected.qc_passed
                        ? "bg-emerald-500/15 text-emerald-300"
                        : "bg-rose-500/15 text-rose-300"
                    }`}
                  >
                    {selected.qc_passed ? (
                      <ShieldCheck className="h-3.5 w-3.5" />
                    ) : (
                      <ShieldAlert className="h-3.5 w-3.5" />
                    )}
                    {selected.qc_notes || "QC pending"}
                  </span>

                  <div className="flex items-center gap-2">
                    {selectedGrade && (
                      <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/20 px-2.5 py-1 text-xs font-bold text-amber-300">
                        <Award className="h-3.5 w-3.5" />
                        Grade {selectedGrade.letter_grade} ({selectedGrade.overall_grade_score}/100)
                      </span>
                    )}
                    <button
                      type="button"
                      disabled={gradingSingle}
                      onClick={() => void handleRegradeClip(selected.id)}
                      className="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-slate-700 disabled:opacity-50"
                    >
                      {gradingSingle ? "Grading..." : "Re-Grade Clip"}
                    </button>
                  </div>
                </div>

                {selectedHype && (
                  <div className="rounded-xl border border-orange-500/30 bg-orange-500/10 p-3 space-y-2.5 text-xs">
                    <div className="flex items-center justify-between">
                      <span className="flex items-center gap-1.5 font-bold text-orange-200">
                        <Flame className="h-3.5 w-3.5 text-orange-400" />
                        Total Hype Factor: {(selectedHype.total_hype_factor ?? selected.hype_factor ?? 0).toFixed(1)}/100
                      </span>
                      <span className="text-[11px] text-orange-200/80">
                        Opening {selectedHype.opening_mean_db ?? -60} dB · Peak {selectedHype.peak_burst_db ?? -60} dB
                      </span>
                    </div>
                    <div className="grid gap-2.5 sm:grid-cols-2">
                      <div className="space-y-1">
                        <div className="flex justify-between text-[11px] text-slate-300">
                          <span>Opening Hype (First 3.5s)</span>
                          <strong className="text-orange-200">{selectedHype.opening_hype ?? 0}/100</strong>
                        </div>
                        <progress
                          className="analytics-progress"
                          value={selectedHype.opening_hype ?? 0}
                          max={100}
                          style={{ "--progress-bar-fill": "#fb923c", "--progress-bar-track": "#0f172a" } as CSSProperties}
                          aria-label="Opening hype score"
                        />
                      </div>
                      <div className="space-y-1">
                        <div className="flex justify-between text-[11px] text-slate-300">
                          <span>Peak Hype (Max Energy)</span>
                          <strong className="text-rose-200">{selectedHype.peak_hype ?? 0}/100</strong>
                        </div>
                        <progress
                          className="analytics-progress"
                          value={selectedHype.peak_hype ?? 0}
                          max={100}
                          style={{ "--progress-bar-fill": "#f43f5e", "--progress-bar-track": "#0f172a" } as CSSProperties}
                          aria-label="Peak hype score"
                        />
                      </div>
                    </div>
                  </div>
                )}

                {selected.compliance && (
                  <div
                    className={`rounded-xl border p-2.5 text-xs ${
                      selected.compliance.compliant
                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-200"
                        : "border-rose-500/30 bg-rose-500/10 text-rose-200"
                    }`}
                  >
                    <strong>Campaign Brief Compliance:</strong>{" "}
                    {selected.compliance.compliant
                      ? "Meets all active campaign brief requirements (auto-injects creator name & required tags at publish)."
                      : selected.compliance.reasons.join(" · ")}
                    {selected.compliance.warnings.length > 0 && (
                      <div className="mt-1 text-amber-200">
                        Note: {selected.compliance.warnings.join(" · ")}
                      </div>
                    )}
                  </div>
                )}

                {selectedGrade && (
                  <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3 space-y-2.5 text-xs">
                    {selectedGrade.llm_verdict && (
                      <div className="rounded-lg border border-indigo-500/25 bg-indigo-500/10 p-2.5 text-indigo-100">
                        <span className="font-bold text-indigo-300">
                          {selectedGrade.judge_agent
                            ? `${selectedGrade.judge_agent}: `
                            : selectedGrade.llm_powered
                              ? `VideoCriticAgent (${selectedGrade.llm_provider}): `
                              : "Judge Verdict: "}
                        </span>
                        {selectedGrade.llm_verdict}
                      </div>
                    )}
                    <div className="grid grid-cols-5 gap-2 text-center">
                      <div className="rounded-lg bg-slate-900 p-2">
                        <div className="text-[10px] text-slate-400">Entertainment</div>
                        <div className="font-bold text-pink-300">
                          {selectedGrade.subscores.entertainment_value_score ?? "N/A"}
                        </div>
                      </div>
                      <div className="rounded-lg bg-slate-900 p-2">
                        <div className="text-[10px] text-slate-400">WPM</div>
                        <div className="font-bold text-cyan-300">{selectedGrade.telemetry.wpm}</div>
                      </div>
                      <div className="rounded-lg bg-slate-900 p-2">
                        <div className="text-[10px] text-slate-400">Dead Air</div>
                        <div className="font-bold text-amber-300">
                          {selectedGrade.telemetry.dead_air_pct}%
                        </div>
                      </div>
                      <div className="rounded-lg bg-slate-900 p-2">
                        <div className="text-[10px] text-slate-400">1st Word</div>
                        <div className="font-bold text-white">
                          {selectedGrade.telemetry.first_word_delay_sec}s
                        </div>
                      </div>
                      <div className="rounded-lg bg-slate-900 p-2">
                        <div className="text-[10px] text-slate-400">Audio</div>
                        <div className="font-bold text-white">
                          {selectedGrade.telemetry.mean_volume_db ?? "N/A"} dB
                        </div>
                      </div>
                    </div>

                    {selectedGrade.strengths.length > 0 && (
                      <div className="text-emerald-300">
                        <strong>Strengths:</strong> {selectedGrade.strengths.join(" · ")}
                      </div>
                    )}
                    {selectedGrade.weaknesses.length > 0 && (
                      <div className="text-rose-300">
                        <strong>Weaknesses:</strong> {selectedGrade.weaknesses.join(" · ")}
                      </div>
                    )}
                    {selectedGrade.actionable_fixes.length > 0 && (
                      <div className="text-amber-200">
                        <strong>Actionable Fixes:</strong>{" "}
                        {selectedGrade.actionable_fixes.join(" · ")}
                      </div>
                    )}
                  </div>
                )}

                <div className="grid grid-cols-2 gap-2 rounded-xl border border-slate-800 bg-slate-950/60 p-3">
                  {numericBreakdown.map(([key, val]) => (
                    <div key={key} className="space-y-1">
                      <div className="flex justify-between text-[11px] text-slate-400">
                        <span className="capitalize">{key.replaceAll("_", " ")}</span>
                        <span className="font-semibold text-white">{val}</span>
                      </div>
                      <div className="h-1.5 overflow-hidden rounded-full bg-slate-800">
                        <div className="h-full bg-indigo-400" style={{ width: `${Math.min(100, val)}%` }} />
                      </div>
                    </div>
                  ))}
                </div>

                {coldOpen?.text && (
                  <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-200">
                    <strong>3s Cold Open:</strong> &ldquo;{coldOpen.text}&rdquo;
                  </div>
                )}

                <div className="space-y-3">
                  <div>
                    <label className="mb-1 block text-xs text-slate-400">Clip Title</label>
                    <input
                      type="text"
                      value={editTitle}
                      onChange={(e) => setEditTitle(e.target.value)}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm text-white"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs text-slate-400">Social Post Caption</label>
                    <textarea
                      rows={2}
                      value={editCaption}
                      onChange={(e) => setEditCaption(e.target.value)}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label className="mb-1 block text-xs text-slate-400">Hashtags</label>
                      <input
                        type="text"
                        value={editHashtags}
                        onChange={(e) => setEditHashtags(e.target.value)}
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-xs text-slate-400">Layout Mode</label>
                      <select
                        value={editLayout}
                        onChange={(e) => setEditLayout(e.target.value as LayoutMode)}
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
                      >
                        <option value="SPLIT_GAMEPLAY_FACECAM">Split Facecam + Content</option>
                        <option value="SINGLE_SPEAKER_TRACK">Single Speaker Track</option>
                        <option value="DUAL_SPEAKER_VERTICAL_SPLIT">Dual Speaker Split</option>
                      </select>
                    </div>
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label className="mb-1 block text-xs text-slate-400">Trim Start (sec)</label>
                      <input
                        type="number"
                        step="0.1"
                        value={editStart}
                        onChange={(e) => setEditStart(Number(e.target.value))}
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-xs text-slate-400">Trim End (sec)</label>
                      <input
                        type="number"
                        step="0.1"
                        value={editEnd}
                        onChange={(e) => setEditEnd(Number(e.target.value))}
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
                      />
                    </div>
                  </div>
                </div>

                <button
                  type="button"
                  disabled={saving}
                  onClick={() => void handleSaveMeta()}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-slate-800 px-4 py-2 text-xs font-semibold text-white hover:bg-slate-700"
                >
                  <Save className="h-3.5 w-3.5" />
                  {saving ? "Saving..." : "Save Edits"}
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
