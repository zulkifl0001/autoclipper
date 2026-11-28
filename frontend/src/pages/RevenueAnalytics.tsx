import { useCallback, useEffect, useId, useMemo, useState, type CSSProperties } from "react";
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  Clock,
  DollarSign,
  ExternalLink,
  Eye,
  Heart,
  Info,
  RefreshCw,
  RotateCcw,
  Search,
  Trophy,
} from "lucide-react";
import {
  api,
  type AnalyticsSummary,
  type CampaignPerformanceRow,
  type TopVideoRow,
} from "../api/client";
import {
  CampaignComparisonChart,
  PlatformBreakdownPanel,
  ScoreCalibrationChart,
  ViewsTimelineChart,
} from "../components/AnalyticsCharts";

type SortDir = "ascending" | "descending";
type CampSortKey =
  | "name"
  | "status"
  | "published_count"
  | "avg_score"
  | "views"
  | "avg_views_per_post"
  | "engagement_rate_pct"
  | "claimed_count"
  | "earnings_usd";

type VideoSortKey =
  | "clip_title"
  | "campaign_name"
  | "platform"
  | "views"
  | "likes"
  | "whop_submission_status"
  | "estimated_earnings_usd"
  | "metrics_source";

const textCollator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

const SOURCE_BADGE: Record<string, { label: string; cls: string; title: string }> = {
  CONTENT_REWARDS: {
    label: "LIVE CR",
    cls: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
    title: "Synced live from Content Rewards creator submissions API",
  },
  YOUTUBE_LIVE: {
    label: "LIVE YT",
    cls: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
    title: "Scraped live from YouTube watch page",
  },
  YTDLP: {
    label: "YT-DLP",
    cls: "bg-cyan-500/15 text-cyan-300 border-cyan-500/30",
    title: "Scraped live via yt-dlp metadata",
  },
  UNAVAILABLE: {
    label: "UNAVAILABLE",
    cls: "bg-slate-800 text-slate-400 border-slate-700",
    title: "Public scrape blocked or pending campaign claim; showing 0 instead of fake estimates",
  },
  SIMULATED: {
    label: "SIMULATED",
    cls: "bg-purple-500/15 text-purple-300 border-purple-500/30",
    title: "Simulated test value",
  },
  NONE: {
    label: "UNPOLLED",
    cls: "bg-slate-800 text-slate-400 border-slate-700",
    title: "Not polled yet",
  },
};

function ClaimBadge({ status }: { status: string }) {
  const s = (status || "N/A").toUpperCase();
  if (s === "VERIFIED") {
    return (
      <span className="inline-flex items-center gap-1 rounded-md border border-emerald-500/30 bg-emerald-500/15 px-2 py-0.5 text-[11px] font-semibold text-emerald-300">
        <CheckCircle2 className="h-3 w-3" /> APPROVED
      </span>
    );
  }
  if (s === "SUBMITTED") {
    return (
      <span className="inline-flex items-center gap-1 rounded-md border border-amber-500/30 bg-amber-500/15 px-2 py-0.5 text-[11px] font-semibold text-amber-300">
        <Clock className="h-3 w-3" /> PENDING REVIEW
      </span>
    );
  }
  if (s === "FAILED") {
    return (
      <span className="inline-flex items-center gap-1 rounded-md border border-rose-500/30 bg-rose-500/15 px-2 py-0.5 text-[11px] font-semibold text-rose-300">
        <AlertTriangle className="h-3 w-3" /> FAILED CLAIM
      </span>
    );
  }
  return (
    <span className="rounded-md border border-slate-700 bg-slate-800 px-2 py-0.5 text-[11px] font-semibold text-slate-300">
      {s}
    </span>
  );
}

export function RevenueAnalytics() {
  const [summary, setSummary] = useState<AnalyticsSummary | null>(null);
  const [polling, setPolling] = useState(false);
  const [retryingPubId, setRetryingPubId] = useState<number | null>(null);
  const [statusMessage, setStatusMessage] = useState("");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Campaign table sorting
  const [campSortKey, setCampSortKey] = useState<CampSortKey>("views");
  const [campSortDir, setCampSortDir] = useState<SortDir>("descending");

  // Video leaderboard filters & sorting
  const [campaignFilter, setCampaignFilter] = useState<string>("ALL");
  const [platformFilter, setPlatformFilter] = useState<string>("ALL");
  const [claimFilter, setClaimFilter] = useState<string>("ALL");
  const [searchQuery, setSearchQuery] = useState("");
  const [videoSortKey, setVideoSortKey] = useState<VideoSortKey>("views");
  const [videoSortDir, setVideoSortDir] = useState<SortDir>("descending");

  const campCaptionId = useId();
  const videoCaptionId = useId();

  const load = useCallback(async () => {
    setErrorMsg(null);
    const sum = await api.getAnalyticsSummary();
    setSummary(sum);
  }, []);

  useEffect(() => {
    void load().catch((err) =>
      setErrorMsg(err instanceof Error ? err.message : "Failed to load analytics"),
    );
  }, [load]);

  const handlePoll = async () => {
    setPolling(true);
    setErrorMsg(null);
    try {
      const res = await api.pollAnalytics({ include_content_rewards: true, reset_stale: true });
      setSummary(res.summary);
      setStatusMessage(
        `Synced ${res.polled_count} publications (${res.cr_matched_count} matched on Content Rewards). Total real views: ${res.summary.total_views.toLocaleString()}.`,
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to sync live metrics");
    } finally {
      setPolling(false);
    }
  };

  const handleRetryClaim = async (pubId: number) => {
    setRetryingPubId(pubId);
    setErrorMsg(null);
    try {
      await api.retryWhopClaim(pubId, false);
      await load();
      setStatusMessage(`Retried Content Rewards claim for publication #${pubId}.`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Claim retry failed");
    } finally {
      setRetryingPubId(null);
    }
  };

  const handleCampSort = (key: CampSortKey, label: string) => {
    const nextDir: SortDir =
      campSortKey === key
        ? campSortDir === "ascending"
          ? "descending"
          : "ascending"
        : key === "name" || key === "status"
          ? "ascending"
          : "descending";
    setCampSortKey(key);
    setCampSortDir(nextDir);
    setStatusMessage(`Sorted campaigns by ${label}, ${nextDir}, ${sortedCampaigns.length} rows`);
  };

  const handleVideoSort = (key: VideoSortKey, label: string) => {
    const nextDir: SortDir =
      videoSortKey === key
        ? videoSortDir === "ascending"
          ? "descending"
          : "ascending"
        : key === "clip_title" || key === "campaign_name" || key === "platform"
          ? "ascending"
          : "descending";
    setVideoSortKey(key);
    setVideoSortDir(nextDir);
    setStatusMessage(`Sorted videos by ${label}, ${nextDir}, ${filteredVideos.length} rows`);
  };

  const sortedCampaigns = useMemo(() => {
    if (!summary) return [];
    const list = [...summary.per_campaign];
    const factor = campSortDir === "ascending" ? 1 : -1;
    list.sort((a: CampaignPerformanceRow, b: CampaignPerformanceRow) => {
      if (campSortKey === "name" || campSortKey === "status") {
        return factor * textCollator.compare(a[campSortKey], b[campSortKey]);
      }
      return factor * (Number(a[campSortKey]) - Number(b[campSortKey]));
    });
    return list;
  }, [summary, campSortKey, campSortDir]);

  const filteredVideos = useMemo(() => {
    if (!summary) return [];
    const q = searchQuery.trim().toLowerCase();
    const list = summary.top_videos.filter((v) => {
      if (campaignFilter !== "ALL" && String(v.campaign_id) !== campaignFilter) return false;
      if (platformFilter !== "ALL" && v.platform.toUpperCase() !== platformFilter) return false;
      if (claimFilter !== "ALL" && v.whop_submission_status.toUpperCase() !== claimFilter) return false;
      if (
        q &&
        !v.clip_title.toLowerCase().includes(q) &&
        !v.campaign_name.toLowerCase().includes(q) &&
        !(v.post_url ?? "").toLowerCase().includes(q)
      ) {
        return false;
      }
      return true;
    });

    const factor = videoSortDir === "ascending" ? 1 : -1;
    list.sort((a: TopVideoRow, b: TopVideoRow) => {
      if (
        videoSortKey === "clip_title" ||
        videoSortKey === "campaign_name" ||
        videoSortKey === "platform" ||
        videoSortKey === "whop_submission_status" ||
        videoSortKey === "metrics_source"
      ) {
        return factor * textCollator.compare(a[videoSortKey], b[videoSortKey]);
      }
      return factor * (Number(a[videoSortKey]) - Number(b[videoSortKey]));
    });
    return list;
  }, [
    summary,
    campaignFilter,
    platformFilter,
    claimFilter,
    searchQuery,
    videoSortKey,
    videoSortDir,
  ]);

  if (!summary) {
    return <div className="text-sm text-slate-400">Loading live analytics...</div>;
  }

  const bestCampaign = [...summary.per_campaign].sort(
    (a, b) => b.views - a.views || b.published_count - a.published_count,
  )[0];
  const topVideo = summary.top_videos[0];
  const publishedCount = summary.top_videos.length;
  const avgViewsAll = publishedCount > 0 ? Math.round(summary.total_views / publishedCount) : 0;

  return (
    <div className="space-y-6">
      <div role="status" aria-live="polite" className="sr-only-status">
        {statusMessage}
      </div>

      {/* Sync & Status Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-800 bg-slate-900/70 px-4 py-3">
        <div className="flex flex-wrap items-center gap-3 text-xs">
          <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/30 bg-emerald-500/15 px-2.5 py-0.5 font-semibold text-emerald-300">
            {summary.live_tracked_publications} Live Tracked
          </span>
          {summary.unavailable_publications > 0 && (
            <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-700 bg-slate-800 px-2.5 py-0.5 text-slate-300">
              {summary.unavailable_publications} Scrape Unavailable (shown as 0)
            </span>
          )}
          <span className="text-slate-400">
            Auto-sync: every {Math.round((summary.poller?.interval_sec ?? 1800) / 60)}m · Last sync:{" "}
            <strong className="text-slate-200">{summary.last_polled_at ?? "Never"}</strong> UTC
          </span>
        </div>

        <button
          type="button"
          disabled={polling}
          onClick={() => void handlePoll()}
          className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3.5 py-2 text-xs font-bold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${polling ? "animate-spin" : ""}`} />
          {polling ? "Syncing Live Sources..." : "Sync Live Metrics"}
        </button>
      </div>

      {errorMsg && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-200">
          {errorMsg}
        </div>
      )}

      {statusMessage && (
        <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-200">
          {statusMessage}
        </div>
      )}

      {/* Honest Tracking Notice */}
      <div className="flex items-start gap-2.5 rounded-xl border border-slate-800 bg-slate-900/50 px-4 py-2.5 text-[11px] text-slate-400">
        <Info className="h-4 w-4 text-cyan-400 shrink-0 mt-0.5" />
        <span>
          Metrics combine <strong className="text-slate-200">Content Rewards live submission stats</strong> and{" "}
          <strong className="text-slate-200">public YouTube / yt-dlp scrapes</strong>. Pool campaigns require{" "}
          <strong className="text-slate-200">500–1,000+ minimum views per clip</strong> before payout eligibility; failed claims or unverified posts always show <strong className="text-slate-200">$0.00</strong>.
        </span>
      </div>

      {/* 6 KPI Cards */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
        <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Verified Payout</span>
            <DollarSign className="h-4 w-4 text-emerald-400" />
          </div>
          <div className="text-2xl font-bold text-emerald-300">
            ${summary.total_verified_earnings_usd.toFixed(2)}
          </div>
          <div className="text-[11px] text-slate-400">
            Est. Eligible: ${summary.total_estimated_earnings_usd.toFixed(2)}
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Total Real Views</span>
            <Eye className="h-4 w-4 text-cyan-400" />
          </div>
          <div className="text-2xl font-bold text-white">
            {summary.total_views.toLocaleString()}
          </div>
          <div className="text-[11px] text-slate-400">
            {avgViewsAll.toLocaleString()} avg / post ({publishedCount} posts)
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Engagement</span>
            <Heart className="h-4 w-4 text-rose-400" />
          </div>
          <div className="text-2xl font-bold text-white">
            {(summary.total_likes + summary.total_comments + summary.total_shares).toLocaleString()}
          </div>
          <div className="text-[11px] text-slate-400">
            {summary.engagement_rate_pct}% rate · {summary.total_likes} likes · {summary.total_comments} cmts
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Bounty Claims</span>
            <CheckCircle2 className="h-4 w-4 text-amber-400" />
          </div>
          <div className="text-2xl font-bold text-white">
            {summary.claimed_publications} / {publishedCount}
          </div>
          <div className="text-[11px] text-slate-400">
            {summary.verified_publications} approved · {summary.failed_claim_publications} failed
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Best Campaign</span>
            <BarChart3 className="h-4 w-4 text-indigo-400" />
          </div>
          <div className="text-sm font-bold text-white truncate" title={bestCampaign?.name}>
            {bestCampaign ? bestCampaign.name : "—"}
          </div>
          <div className="text-[11px] text-indigo-300">
            {bestCampaign ? `${bestCampaign.views.toLocaleString()} views · ${bestCampaign.published_count} posts` : "No posts"}
          </div>
        </div>

        <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Top Video</span>
            <Trophy className="h-4 w-4 text-yellow-400" />
          </div>
          <div className="text-sm font-bold text-white truncate" title={topVideo?.clip_title}>
            {topVideo ? topVideo.clip_title : "—"}
          </div>
          <div className="text-[11px] text-cyan-300">
            {topVideo ? `${topVideo.views.toLocaleString()} views on ${topVideo.platform}` : "No posts"}
          </div>
        </div>
      </div>

      {/* Visual Charts Grid */}
      <div className="grid gap-6 lg:grid-cols-2">
        <ViewsTimelineChart timeline={summary.timeline} />
        <PlatformBreakdownPanel
          platforms={summary.per_platform}
          totalViews={summary.total_views}
        />
        <CampaignComparisonChart campaigns={summary.per_campaign} />
        <ScoreCalibrationChart brackets={summary.score_brackets} />
      </div>

      {/* Sortable Campaign ROI Table */}
      <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4">
        <div className="flex items-center justify-between">
          <h3 id={campCaptionId} className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wider text-slate-300">
            <BarChart3 className="h-4 w-4 text-indigo-400" />
            Campaign ROI &amp; Pipeline Breakdown
          </h3>
          <span className="text-xs text-slate-400">{sortedCampaigns.length} campaigns</span>
        </div>

        <div
          tabIndex={0}
          role="region"
          aria-labelledby={campCaptionId}
          className="analytics-table-wrapper"
        >
          <table className="analytics-table analytics-table-campaigns text-xs">
            <caption className="sr-only-status">Campaign ROI and pipeline performance</caption>
            <thead>
              <tr>
                <th scope="col" aria-sort={campSortKey === "name" ? campSortDir : undefined}>
                  <button type="button" className="sort-header-btn" onClick={() => handleCampSort("name", "Campaign")}>
                    <span>Campaign</span>
                    <span aria-hidden="true" className="sort-chevron" />
                  </button>
                </th>
                <th scope="col" aria-sort={campSortKey === "status" ? campSortDir : undefined}>
                  <button type="button" className="sort-header-btn" onClick={() => handleCampSort("status", "Status")}>
                    <span>Status</span>
                    <span aria-hidden="true" className="sort-chevron" />
                  </button>
                </th>
                <th scope="col" aria-sort={campSortKey === "published_count" ? campSortDir : undefined}>
                  <button type="button" className="sort-header-btn" onClick={() => handleCampSort("published_count", "Published")}>
                    <span>Published</span>
                    <span aria-hidden="true" className="sort-chevron" />
                  </button>
                </th>
                <th scope="col" aria-sort={campSortKey === "avg_score" ? campSortDir : undefined}>
                  <button type="button" className="sort-header-btn" onClick={() => handleCampSort("avg_score", "Avg Score")}>
                    <span>Avg Score</span>
                    <span aria-hidden="true" className="sort-chevron" />
                  </button>
                </th>
                <th scope="col" aria-sort={campSortKey === "views" ? campSortDir : undefined}>
                  <button type="button" className="sort-header-btn" onClick={() => handleCampSort("views", "Real Views")}>
                    <span>Real Views</span>
                    <span aria-hidden="true" className="sort-chevron" />
                  </button>
                </th>
                <th scope="col" aria-sort={campSortKey === "avg_views_per_post" ? campSortDir : undefined}>
                  <button type="button" className="sort-header-btn" onClick={() => handleCampSort("avg_views_per_post", "Avg / Post")}>
                    <span>Avg / Post</span>
                    <span aria-hidden="true" className="sort-chevron" />
                  </button>
                </th>
                <th scope="col" aria-sort={campSortKey === "engagement_rate_pct" ? campSortDir : undefined}>
                  <button type="button" className="sort-header-btn" onClick={() => handleCampSort("engagement_rate_pct", "Engagement")}>
                    <span>Engagement</span>
                    <span aria-hidden="true" className="sort-chevron" />
                  </button>
                </th>
                <th scope="col" aria-sort={campSortKey === "claimed_count" ? campSortDir : undefined}>
                  <button type="button" className="sort-header-btn" onClick={() => handleCampSort("claimed_count", "Claims")}>
                    <span>Claims</span>
                    <span aria-hidden="true" className="sort-chevron" />
                  </button>
                </th>
                <th scope="col" aria-sort={campSortKey === "earnings_usd" ? campSortDir : undefined}>
                  <button type="button" className="sort-header-btn" onClick={() => handleCampSort("earnings_usd", "Payout")}>
                    <span>Verified / Est $</span>
                    <span aria-hidden="true" className="sort-chevron" />
                  </button>
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {sortedCampaigns.map((row) => (
                <tr key={row.id} className="hover:bg-slate-800/30">
                  <th scope="row" className="py-2.5 pr-4 font-semibold text-white">
                    <div>{row.name}</div>
                    <div className="text-[11px] font-normal text-slate-400">
                      {row.type} · {row.clip_count} rendered · ${row.rpm_rate.toFixed(2)} RPM
                    </div>
                  </th>
                  <td className="py-2.5 px-3">
                    <span
                      className={`rounded px-2 py-0.5 text-[11px] font-semibold ${
                        row.status === "ACTIVE"
                          ? "bg-emerald-500/15 text-emerald-300"
                          : "bg-slate-800 text-slate-400"
                      }`}
                    >
                      {row.status}
                    </span>
                  </td>
                  <td className="py-2.5 px-3 text-slate-200">{row.published_count}</td>
                  <td className="py-2.5 px-3 text-amber-300 font-medium">{row.avg_score}</td>
                  <td className="py-2.5 px-3 font-semibold text-cyan-300">
                    {row.views.toLocaleString()}
                  </td>
                  <td className="py-2.5 px-3 text-slate-200">
                    {row.avg_views_per_post.toLocaleString()}
                  </td>
                  <td className="py-2.5 px-3 text-slate-200">
                    {row.engagement_rate_pct}% ({row.likes + row.comments})
                  </td>
                  <td className="py-2.5 px-3 text-slate-200">
                    {row.claimed_count}/{row.published_count}
                    {row.failed_claims > 0 && (
                      <span className="ml-1 text-rose-400">({row.failed_claims} failed)</span>
                    )}
                  </td>
                  <td className="py-2.5 px-3 font-semibold text-emerald-300">
                    ${row.verified_earnings_usd.toFixed(2)}
                    <span className="ml-1 text-[11px] font-normal text-slate-400">
                      / ${row.earnings_usd.toFixed(2)}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* Filterable Top Videos & Bounty Claims Leaderboard */}
      <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 id={videoCaptionId} className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wider text-slate-300">
            <Trophy className="h-4 w-4 text-yellow-400" />
            Top Performing Videos &amp; Bounty Claims ({filteredVideos.length})
          </h3>

          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
              <input
                type="search"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search clips..."
                aria-label="Search published clips"
                className="rounded-lg border border-slate-700 bg-slate-950 py-1.5 pl-8 pr-2.5 text-xs text-slate-200 placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <select
              value={campaignFilter}
              onChange={(e) => setCampaignFilter(e.target.value)}
              aria-label="Filter by campaign"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-cyan-400 focus:outline-none"
            >
              <option value="ALL">All Campaigns</option>
              {summary.per_campaign
                .filter((c) => c.published_count > 0)
                .map((c) => (
                  <option key={c.id} value={String(c.id)}>
                    {c.name}
                  </option>
                ))}
            </select>

            <select
              value={platformFilter}
              onChange={(e) => setPlatformFilter(e.target.value)}
              aria-label="Filter by platform"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-cyan-400 focus:outline-none"
            >
              <option value="ALL">All Platforms</option>
              <option value="YOUTUBE">YouTube</option>
              <option value="INSTAGRAM">Instagram</option>
              <option value="TIKTOK">TikTok</option>
            </select>

            <select
              value={claimFilter}
              onChange={(e) => setClaimFilter(e.target.value)}
              aria-label="Filter by bounty claim status"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-cyan-400 focus:outline-none"
            >
              <option value="ALL">All Claim Statuses</option>
              <option value="VERIFIED">Approved</option>
              <option value="SUBMITTED">Pending Review</option>
              <option value="FAILED">Failed</option>
            </select>
          </div>
        </div>

        {filteredVideos.length === 0 ? (
          <p className="text-xs text-slate-500">
            No published clips match the active filters.
          </p>
        ) : (
          <div
            tabIndex={0}
            role="region"
            aria-labelledby={videoCaptionId}
            className="analytics-table-wrapper"
          >
            <table className="analytics-table analytics-table-videos text-xs">
              <caption className="sr-only-status">Top performing videos and bounty claim statuses</caption>
              <thead>
                <tr>
                  <th scope="col" aria-sort={videoSortKey === "clip_title" ? videoSortDir : undefined}>
                    <button type="button" className="sort-header-btn" onClick={() => handleVideoSort("clip_title", "Clip")}>
                      <span>Clip</span>
                      <span aria-hidden="true" className="sort-chevron" />
                    </button>
                  </th>
                  <th scope="col" aria-sort={videoSortKey === "campaign_name" ? videoSortDir : undefined}>
                    <button type="button" className="sort-header-btn" onClick={() => handleVideoSort("campaign_name", "Campaign")}>
                      <span>Campaign</span>
                      <span aria-hidden="true" className="sort-chevron" />
                    </button>
                  </th>
                  <th scope="col" aria-sort={videoSortKey === "platform" ? videoSortDir : undefined}>
                    <button type="button" className="sort-header-btn" onClick={() => handleVideoSort("platform", "Platform")}>
                      <span>Platform</span>
                      <span aria-hidden="true" className="sort-chevron" />
                    </button>
                  </th>
                  <th scope="col">Post</th>
                  <th scope="col" aria-sort={videoSortKey === "views" ? videoSortDir : undefined}>
                    <button type="button" className="sort-header-btn" onClick={() => handleVideoSort("views", "Views")}>
                      <span>Real Views</span>
                      <span aria-hidden="true" className="sort-chevron" />
                    </button>
                  </th>
                  <th scope="col" aria-sort={videoSortKey === "likes" ? videoSortDir : undefined}>
                    <button type="button" className="sort-header-btn" onClick={() => handleVideoSort("likes", "Engagement")}>
                      <span>Engagement</span>
                      <span aria-hidden="true" className="sort-chevron" />
                    </button>
                  </th>
                  <th scope="col" aria-sort={videoSortKey === "whop_submission_status" ? videoSortDir : undefined}>
                    <button type="button" className="sort-header-btn" onClick={() => handleVideoSort("whop_submission_status", "Bounty Claim")}>
                      <span>Bounty Claim</span>
                      <span aria-hidden="true" className="sort-chevron" />
                    </button>
                  </th>
                  <th scope="col" aria-sort={videoSortKey === "estimated_earnings_usd" ? videoSortDir : undefined}>
                    <button type="button" className="sort-header-btn" onClick={() => handleVideoSort("estimated_earnings_usd", "Payout")}>
                      <span>Payout</span>
                      <span aria-hidden="true" className="sort-chevron" />
                    </button>
                  </th>
                  <th scope="col" aria-sort={videoSortKey === "metrics_source" ? videoSortDir : undefined}>
                    <button type="button" className="sort-header-btn" onClick={() => handleVideoSort("metrics_source", "Source")}>
                      <span>Source</span>
                      <span aria-hidden="true" className="sort-chevron" />
                    </button>
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {filteredVideos.map((row, idx) => {
                  const src = SOURCE_BADGE[row.metrics_source] ?? SOURCE_BADGE.NONE;
                  const minViews = row.cr_min_clip_views;
                  const thresholdStyle = {
                    "--progress-bar-fill": row.views >= minViews ? "#10b981" : "#f59e0b",
                    "--progress-bar-track": "#0f172a",
                  } as CSSProperties;

                  return (
                    <tr key={row.publication_id} className="hover:bg-slate-800/30">
                      <th scope="row" className="py-2.5 pr-4 font-medium text-white max-w-[230px]">
                        <div className="flex items-center gap-2">
                          <span className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-slate-800 text-[10px] font-bold text-slate-300">
                            {idx + 1}
                          </span>
                          <span className="truncate" title={row.clip_title}>
                            {row.clip_title}
                          </span>
                        </div>
                        <div className="mt-0.5 pl-7 text-[11px] font-normal text-slate-400">
                          Clip #{row.clip_id} · Score {row.virality_score}
                        </div>
                      </th>
                      <td className="py-2.5 px-3 max-w-[180px]">
                        <div className="truncate text-slate-200" title={row.campaign_name}>
                          {row.campaign_name}
                        </div>
                      </td>
                      <td className="py-2.5 px-3 text-slate-300 whitespace-nowrap">
                        <span className="font-semibold text-white">{row.platform}</span>{" "}
                        <span className="text-[11px] text-slate-400">{row.handle}</span>
                      </td>
                      <td className="py-2.5 px-3">
                        {row.post_url ? (
                          <a
                            href={row.post_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 text-cyan-300 hover:text-cyan-200 hover:underline max-w-[160px]"
                            title={row.post_url}
                          >
                            <span className="truncate">{row.post_url.replace(/^https?:\/\/(www\.)?/, "")}</span>
                            <ExternalLink className="h-3 w-3 shrink-0" />
                          </a>
                        ) : (
                          <span className="text-slate-500">Pending</span>
                        )}
                      </td>
                      <td className="py-2.5 px-3 min-w-[130px]">
                        <div className="flex items-center gap-1.5 font-semibold text-white">
                          <span>{row.views.toLocaleString()}</span>
                          {row.views_delta_24h > 0 && (
                            <span className="text-[10px] font-medium text-emerald-300">
                              +{row.views_delta_24h.toLocaleString()}
                            </span>
                          )}
                        </div>
                        {minViews > 0 && (
                          <div className="mt-1 space-y-0.5">
                            <progress
                              className="analytics-progress"
                              value={Math.min(row.views, minViews)}
                              max={minViews}
                              style={thresholdStyle}
                              aria-label={`${row.clip_title} views toward ${minViews} minimum`}
                            />
                            <div className="text-[10px] text-slate-400">
                              {row.views.toLocaleString()} / {minViews.toLocaleString()} min
                            </div>
                          </div>
                        )}
                      </td>
                      <td className="py-2.5 px-3 text-slate-200 whitespace-nowrap">
                        <div>{row.likes}L · {row.comments}C</div>
                        <div className="text-[10px] text-slate-400">{row.engagement_rate_pct}% rate</div>
                      </td>
                      <td className="py-2.5 px-3">
                        <div className="flex items-center gap-1.5">
                          <ClaimBadge status={row.whop_submission_status} />
                          {row.whop_submission_status === "FAILED" &&
                            row.campaign_status === "ACTIVE" && (
                              <button
                                type="button"
                                disabled={retryingPubId === row.publication_id}
                                onClick={() => void handleRetryClaim(row.publication_id)}
                                className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-50"
                                title="Retry Content Rewards claim"
                              >
                                <RotateCcw className="h-2.5 w-2.5" />
                                {retryingPubId === row.publication_id ? "..." : "Retry"}
                              </button>
                            )}
                        </div>
                      </td>
                      <td className="py-2.5 px-3 whitespace-nowrap">
                        <span className="font-semibold text-emerald-300">
                          ${row.verified_earnings_usd.toFixed(2)}
                        </span>
                        {row.estimated_earnings_usd > 0 && (
                          <span className="ml-1 text-[11px] text-slate-400">
                            (est ${row.estimated_earnings_usd.toFixed(2)})
                          </span>
                        )}
                      </td>
                      <td className="py-2.5 px-3">
                        <span
                          className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${src.cls}`}
                          title={src.title}
                        >
                          {src.label}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
