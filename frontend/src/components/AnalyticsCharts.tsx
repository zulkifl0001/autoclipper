import { useId, useState, type CSSProperties } from "react";
import { Award, Flame, TrendingUp, Tv } from "lucide-react";
import type {
  AnalyticsTimelinePoint,
  CampaignPerformanceRow,
  PlatformPerformanceRow,
  ScoreBracketRow,
} from "../api/client";

const PLATFORM_META: Record<
  string,
  { label: string; color: string; bg: string; badge: string; barHex: string }
> = {
  YOUTUBE: {
    label: "YouTube Shorts",
    color: "text-rose-300",
    bg: "bg-rose-500",
    badge: "bg-rose-500/15 text-rose-300 border-rose-500/30",
    barHex: "#fb7185",
  },
  INSTAGRAM: {
    label: "Instagram Reels",
    color: "text-fuchsia-300",
    bg: "bg-fuchsia-500",
    badge: "bg-fuchsia-500/15 text-fuchsia-300 border-fuchsia-500/30",
    barHex: "#e879f9",
  },
  TIKTOK: {
    label: "TikTok",
    color: "text-cyan-300",
    bg: "bg-cyan-400",
    badge: "bg-cyan-500/15 text-cyan-300 border-cyan-500/30",
    barHex: "#22d3ee",
  },
};

export function ViewsTimelineChart({ timeline }: { timeline: AnalyticsTimelinePoint[] }) {
  const [mode, setMode] = useState<"total" | "platforms">("total");
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);
  const gradId = useId();

  const points = timeline.slice(-30);
  const activeIdx =
    hoveredIdx !== null && hoveredIdx < points.length ? hoveredIdx : points.length - 1;
  const activePoint = activeIdx >= 0 ? points[activeIdx] : null;

  const width = 640;
  const height = 210;
  const padL = 42;
  const padR = 16;
  const padT = 16;
  const padB = 28;
  const innerW = width - padL - padR;
  const innerH = height - padT - padB;

  const maxVal = Math.max(
    10,
    ...points.map((p) =>
      mode === "total"
        ? p.total_views
        : Math.max(p.youtube_views, p.instagram_views, p.tiktok_views, p.total_views),
    ),
  );

  const xFor = (i: number) =>
    points.length <= 1 ? padL + innerW / 2 : padL + (i / (points.length - 1)) * innerW;
  const yFor = (val: number) => padT + innerH - (Math.max(0, val) / maxVal) * innerH;

  const buildPath = (vals: number[]) =>
    vals
      .map((v, i) => `${i === 0 ? "M" : "L"} ${xFor(i).toFixed(1)} ${yFor(v).toFixed(1)}`)
      .join(" ");

  const totalLine = buildPath(points.map((p) => p.total_views));
  const areaPath =
    points.length > 0
      ? `${totalLine} L ${xFor(points.length - 1).toFixed(1)} ${(padT + innerH).toFixed(1)} L ${xFor(0).toFixed(1)} ${(padT + innerH).toFixed(1)} Z`
      : "";

  const ytLine = buildPath(points.map((p) => p.youtube_views));
  const igLine = buildPath(points.map((p) => p.instagram_views));
  const ttLine = buildPath(points.map((p) => p.tiktok_views));

  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wider text-slate-300">
            <TrendingUp className="h-4 w-4 text-emerald-400" />
            Real Views Timeline
          </h3>
          <p className="text-xs text-slate-400">
            Historical snapshots captured on every live sync (30m auto-poll + manual syncs)
          </p>
        </div>

        <div className="inline-flex rounded-lg border border-slate-700 bg-slate-950 p-0.5 text-xs">
          <button
            type="button"
            onClick={() => setMode("total")}
            className={`rounded-md px-2.5 py-1 font-medium transition ${
              mode === "total"
                ? "bg-indigo-500/25 text-indigo-200"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            Total Views
          </button>
          <button
            type="button"
            onClick={() => setMode("platforms")}
            className={`rounded-md px-2.5 py-1 font-medium transition ${
              mode === "platforms"
                ? "bg-indigo-500/25 text-indigo-200"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            By Platform
          </button>
        </div>
      </div>

      {points.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-800 bg-slate-950/60 p-8 text-center text-xs text-slate-400">
          No snapshots recorded yet. Click <strong className="text-emerald-300">Sync Live Metrics</strong> to capture your first real baseline snapshot.
        </div>
      ) : (
        <>
          {points.length === 1 && (
            <div className="rounded-lg border border-cyan-500/20 bg-cyan-500/10 px-3 py-2 text-[11px] text-cyan-200">
              Baseline snapshot captured ({points[0].total_views.toLocaleString()} real views across {points[0].tracked_posts} posts). Growth curves will plot automatically as 30-minute snapshots accumulate.
            </div>
          )}

          <div className="relative">
            <svg
              viewBox={`0 0 ${width} ${height}`}
              className="w-full h-52 overflow-visible"
              role="img"
              aria-label="Real views growth chart over time"
            >
              <defs>
                <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#10b981" stopOpacity="0.35" />
                  <stop offset="100%" stopColor="#10b981" stopOpacity="0.02" />
                </linearGradient>
              </defs>

              {[0, 0.25, 0.5, 0.75, 1].map((ratio) => {
                const y = padT + innerH * (1 - ratio);
                const labelVal = Math.round(maxVal * ratio);
                return (
                  <g key={ratio}>
                    <line
                      x1={padL}
                      y1={y}
                      x2={width - padR}
                      y2={y}
                      stroke="#1e293b"
                      strokeDasharray="3 3"
                    />
                    <text
                      x={padL - 8}
                      y={y + 4}
                      textAnchor="end"
                      className="fill-slate-500 text-[10px]"
                    >
                      {labelVal >= 1000 ? `${(labelVal / 1000).toFixed(1)}k` : labelVal}
                    </text>
                  </g>
                );
              })}

              {mode === "total" ? (
                <>
                  {points.length > 1 && <path d={areaPath} fill={`url(#${gradId})`} />}
                  {points.length > 1 && (
                    <path
                      d={totalLine}
                      fill="none"
                      stroke="#34d399"
                      strokeWidth="2.5"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  )}
                  {points.map((p, i) => (
                    <circle
                      key={p.timestamp}
                      cx={xFor(i)}
                      cy={yFor(p.total_views)}
                      r={activeIdx === i ? 5.5 : 3.5}
                      fill={activeIdx === i ? "#6ee7b7" : "#10b981"}
                      stroke="#020617"
                      strokeWidth="1.5"
                      className="cursor-pointer"
                      onMouseEnter={() => setHoveredIdx(i)}
                    />
                  ))}
                </>
              ) : (
                <>
                  {points.length > 1 && (
                    <>
                      <path d={ytLine} fill="none" stroke="#fb7185" strokeWidth="2.2" />
                      <path d={igLine} fill="none" stroke="#e879f9" strokeWidth="2.2" />
                      <path d={ttLine} fill="none" stroke="#22d3ee" strokeWidth="2.2" />
                    </>
                  )}
                  {points.map((p, i) => (
                    <g key={p.timestamp} onMouseEnter={() => setHoveredIdx(i)} className="cursor-pointer">
                      <circle cx={xFor(i)} cy={yFor(p.youtube_views)} r={3.5} fill="#fb7185" />
                      <circle cx={xFor(i)} cy={yFor(p.instagram_views)} r={3.5} fill="#e879f9" />
                      <circle cx={xFor(i)} cy={yFor(p.tiktok_views)} r={3.5} fill="#22d3ee" />
                    </g>
                  ))}
                </>
              )}

              {points.map((p, i) => {
                const showTick =
                  points.length <= 5 ||
                  i === 0 ||
                  i === points.length - 1 ||
                  i === Math.floor(points.length / 2);
                if (!showTick) return null;
                return (
                  <text
                    key={`${p.timestamp}-lbl`}
                    x={xFor(i)}
                    y={height - 6}
                    textAnchor="middle"
                    className="fill-slate-500 text-[10px]"
                  >
                    {p.label.slice(6)}
                  </text>
                );
              })}
            </svg>
          </div>

          {activePoint && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-950/70 px-3.5 py-2 text-xs">
              <span className="text-slate-400">
                Snapshot <span className="font-mono text-slate-200">{activePoint.timestamp} UTC</span>
              </span>
              <div className="flex flex-wrap items-center gap-4">
                <span className="text-emerald-300 font-semibold">
                  {activePoint.total_views.toLocaleString()} views
                </span>
                <span className="text-rose-300">YT: {activePoint.youtube_views.toLocaleString()}</span>
                <span className="text-fuchsia-300">IG: {activePoint.instagram_views.toLocaleString()}</span>
                <span className="text-cyan-300">TT: {activePoint.tiktok_views.toLocaleString()}</span>
                <span className="text-slate-300">Likes: {activePoint.total_likes.toLocaleString()}</span>
                <span className="text-amber-300">
                  Est: ${activePoint.estimated_earnings_usd.toFixed(2)}
                </span>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}

export function PlatformBreakdownPanel({
  platforms,
  totalViews,
}: {
  platforms: PlatformPerformanceRow[];
  totalViews: number;
}) {
  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4">
      <div>
        <h3 className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wider text-slate-300">
          <Tv className="h-4 w-4 text-cyan-400" />
          Platform Performance Breakdown
        </h3>
        <p className="text-xs text-slate-400">
          Share of views, engagement rate, and bounty claim health per social channel
        </p>
      </div>

      {platforms.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-800 bg-slate-950/60 p-6 text-center text-xs text-slate-500">
          No published posts across YouTube, Instagram, or TikTok yet.
        </div>
      ) : (
        <>
          <div
            className="flex h-3 w-full overflow-hidden rounded-full bg-slate-800"
            role="img"
            aria-label="View distribution across platforms"
          >
            {platforms.map((p) => {
              const meta = PLATFORM_META[p.platform] ?? {
                bg: "bg-indigo-400",
                label: p.platform,
              };
              const pct = totalViews > 0 ? (p.views / totalViews) * 100 : 100 / platforms.length;
              return (
                <div
                  key={p.platform}
                  style={{ width: `${Math.max(4, pct)}%` }}
                  className={`${meta.bg} transition-all`}
                  title={`${meta.label}: ${p.views.toLocaleString()} views (${p.view_share_pct}%)`}
                />
              );
            })}
          </div>

          <div className="grid gap-3 sm:grid-cols-3">
            {platforms.map((p) => {
              const meta = PLATFORM_META[p.platform] ?? {
                label: p.platform,
                color: "text-slate-200",
                badge: "bg-slate-800 text-slate-300 border-slate-700",
                barHex: "#6366f1",
                bg: "bg-indigo-500",
              };
              return (
                <div
                  key={p.platform}
                  className="rounded-xl border border-slate-800 bg-slate-950/70 p-3.5 space-y-2.5"
                >
                  <div className="flex items-center justify-between">
                    <span className={`rounded-md border px-2 py-0.5 text-[11px] font-bold ${meta.badge}`}>
                      {p.platform}
                    </span>
                    <span className="text-[11px] text-slate-400">{p.handle}</span>
                  </div>

                  <div className="flex items-baseline justify-between">
                    <span className={`text-xl font-bold ${meta.color}`}>
                      {p.views.toLocaleString()}
                    </span>
                    <span className="text-xs text-slate-400">{p.view_share_pct}% share</span>
                  </div>

                  <div className="grid grid-cols-2 gap-1.5 text-[11px] text-slate-300">
                    <div>Posts: <strong className="text-white">{p.published_count}</strong></div>
                    <div>Avg/Post: <strong className="text-white">{p.avg_views_per_post}</strong></div>
                    <div>Eng Rate: <strong className="text-emerald-300">{p.engagement_rate_pct}%</strong></div>
                    <div>Claims: <strong className="text-amber-300">{p.claimed_count}/{p.published_count}</strong></div>
                  </div>

                  {p.top_clip_title && (
                    <div className="border-t border-slate-800/80 pt-2 text-[11px] text-slate-400 truncate">
                      Best: <span className="text-slate-200">{p.top_clip_title}</span> ({p.top_clip_views.toLocaleString()})
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </>
      )}
    </section>
  );
}

export function CampaignComparisonChart({
  campaigns,
}: {
  campaigns: CampaignPerformanceRow[];
}) {
  const [metric, setMetric] = useState<"views" | "avg_views_per_post" | "published_count" | "earnings_usd">("views");

  const activeOrPublished = campaigns
    .filter((c) => c.published_count > 0 || c.status === "ACTIVE" || c.clip_count > 0)
    .sort((a, b) => b[metric] - a[metric] || b.clip_count - a.clip_count);

  const maxVal = Math.max(1, ...activeOrPublished.map((c) => Number(c[metric] || 0)));

  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wider text-slate-300">
            <Award className="h-4 w-4 text-amber-400" />
            Best Performing Campaigns
          </h3>
          <p className="text-xs text-slate-400">
            Compare campaigns side by side by total reach, avg views per post, or payouts
          </p>
        </div>

        <div className="inline-flex flex-wrap rounded-lg border border-slate-700 bg-slate-950 p-0.5 text-[11px]">
          {(
            [
              ["views", "Views"],
              ["avg_views_per_post", "Avg / Post"],
              ["published_count", "Published"],
              ["earnings_usd", "Est. $"],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setMetric(key)}
              className={`rounded-md px-2 py-1 font-medium transition ${
                metric === key
                  ? "bg-amber-500/20 text-amber-200"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {activeOrPublished.length === 0 ? (
        <p className="text-xs text-slate-500">No campaign data available yet.</p>
      ) : (
        <div className="space-y-3">
          {activeOrPublished.map((c) => {
            const rawVal = Number(c[metric] || 0);
            const barStyle = {
              "--progress-bar-fill": c.views > 0 ? "#10b981" : "#475569",
              "--progress-bar-track": "#0f172a",
            } as CSSProperties;

            const displayVal =
              metric === "earnings_usd"
                ? `$${rawVal.toFixed(2)}`
                : metric === "avg_views_per_post"
                  ? `${rawVal.toFixed(1)} avg`
                  : rawVal.toLocaleString();

            return (
              <div
                key={c.id}
                className="rounded-xl border border-slate-800/80 bg-slate-950/50 p-3 space-y-1.5"
              >
                <div className="flex items-center justify-between gap-2 text-xs">
                  <div className="flex items-center gap-2 min-w-0">
                    <span className="font-semibold text-white truncate">{c.name}</span>
                    <span
                      className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                        c.status === "ACTIVE"
                          ? "bg-emerald-500/15 text-emerald-300"
                          : "bg-slate-800 text-slate-400"
                      }`}
                    >
                      {c.status}
                    </span>
                  </div>
                  <div className="shrink-0 flex items-center gap-3 text-[11px]">
                    <span className="text-slate-400">
                      {c.published_count} posts · {c.claimed_count} claimed
                    </span>
                    <span className="font-bold text-emerald-300">{displayVal}</span>
                  </div>
                </div>

                <progress
                  className="analytics-progress"
                  value={rawVal}
                  max={maxVal}
                  style={barStyle}
                  aria-label={`${c.name} ${metric}`}
                />

                {c.top_clip_title && (
                  <div className="text-[11px] text-slate-400 truncate">
                    Top video: <span className="text-slate-200">{c.top_clip_title}</span> (
                    {c.top_clip_views.toLocaleString()} views)
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}

export function ScoreCalibrationChart({ brackets }: { brackets: ScoreBracketRow[] }) {
  const maxAvg = Math.max(1, ...brackets.map((b) => b.avg_views));

  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4">
      <div>
        <h3 className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wider text-slate-300">
          <Flame className="h-4 w-4 text-orange-400" />
          Virality Score vs Real Views
        </h3>
        <p className="text-xs text-slate-400">
          Checks whether 95+ AI-scored clips actually outperform 85–94 clips in live traffic
        </p>
      </div>

      <div className="grid grid-cols-4 gap-3 pt-2">
        {brackets.map((b) => {
          const pct = Math.max(4, Math.round((b.avg_views / maxAvg) * 100));
          return (
            <div
              key={b.bracket}
              className="rounded-xl border border-slate-800 bg-slate-950/60 p-3 flex flex-col justify-between gap-2"
            >
              <div className="flex items-center justify-between text-xs">
                <span className="font-bold text-amber-300">{b.bracket}</span>
                <span className="text-[11px] text-slate-400">{b.published_count} posts</span>
              </div>

              <div className="h-24 flex items-end rounded-lg bg-slate-900/90 p-1.5">
                <div
                  style={{ height: `${b.avg_views > 0 ? pct : 6}%` }}
                  className={`w-full rounded-md transition-all ${
                    b.avg_views > 0
                      ? "bg-gradient-to-t from-indigo-500 to-cyan-400"
                      : "bg-slate-800"
                  }`}
                />
              </div>

              <div className="space-y-0.5 text-[11px]">
                <div className="font-semibold text-white">
                  {b.avg_views.toLocaleString()} avg
                </div>
                <div className="text-slate-400">
                  {b.total_views.toLocaleString()} total · {b.avg_engagement_pct}% eng
                </div>
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}
