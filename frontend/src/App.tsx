import { useState, type CSSProperties } from "react";
import {
  BarChart3,
  Cpu,
  Film,
  HardDrive,
  KeyRound,
  Layers,
  Radio,
  Trash2,
  Wifi,
  WifiOff,
  Zap,
} from "lucide-react";
import { api, useTelemetry } from "./api/client";
import { AccountsVault } from "./pages/AccountsVault";
import { Campaigns } from "./pages/Campaigns";
import { ClipStudio } from "./pages/ClipStudio";
import { LiveRadar } from "./pages/LiveRadar";
import { RevenueAnalytics } from "./pages/RevenueAnalytics";

type TabId = "radar" | "studio" | "campaigns" | "accounts" | "analytics";

const NAV_ITEMS: Array<{ id: TabId; label: string; icon: typeof Radio }> = [
  { id: "radar", label: "Live Radar", icon: Radio },
  { id: "studio", label: "Clip Studio", icon: Film },
  { id: "campaigns", label: "Campaigns", icon: Layers },
  { id: "accounts", label: "Accounts Vault", icon: KeyRound },
  { id: "analytics", label: "Revenue & ROI", icon: BarChart3 },
];

export default function App() {
  const [tab, setTab] = useState<TabId>("radar");
  const { health, wsConnected } = useTelemetry();
  const [cleaningStorage, setCleaningStorage] = useState(false);
  const [storageNotice, setStorageNotice] = useState<string | null>(null);
  const [liveStorage, setLiveStorage] = useState(health?.storage ?? null);

  const storage = liveStorage ?? health?.storage ?? null;

  const handleCleanStorage = async () => {
    setCleaningStorage(true);
    setStorageNotice(null);
    try {
      const res = await api.cleanStorage({
        aggressive: false,
        prune_browser_caches: true,
        delete_published_immediately: false,
      });
      const b = res.breakdown;
      setLiveStorage({
        enabled: b.config.enabled,
        total_mb: b.total_mb,
        total_gb: b.total_gb,
        managed_media_mb: b.managed_media_mb,
        managed_media_gb: b.managed_media_gb,
        raw_clips_mb: b.categories.raw_clips.mb,
        rendered_clips_mb: b.categories.rendered_clips.mb,
        ring_buffers_mb: b.categories.ring_buffers.mb,
        browser_profiles_mb: b.categories.browser_profiles.mb,
        max_gb: b.max_gb,
        usage_pct: b.usage_pct,
        free_disk_gb: b.free_disk_gb,
        last_cleanup: b.last_cleanup,
      });
      setStorageNotice(`Freed ${res.freed_mb.toFixed(1)} MB (${res.deleted_files} files).`);
    } catch (err) {
      setStorageNotice(err instanceof Error ? err.message : "Storage cleanup failed");
    } finally {
      setCleaningStorage(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex flex-col md:flex-row">
      {/* Sidebar */}
      <aside className="w-full md:w-64 border-b md:border-b-0 md:border-r border-slate-800 bg-slate-900/50 p-4 flex flex-col justify-between">
        <div>
          <div className="flex items-center gap-2.5 px-2 pb-6">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-indigo-500 to-cyan-400 text-slate-950">
              <Zap className="h-5 w-5" />
            </div>
            <div>
              <div className="text-sm font-bold tracking-tight text-white">AutoClipper</div>
              <div className="text-[11px] text-slate-400">Autonomous Studio</div>
            </div>
          </div>

          <nav className="flex md:flex-col gap-1 overflow-x-auto">
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const active = tab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setTab(item.id)}
                  className={`flex items-center gap-2.5 rounded-xl px-3 py-2.5 text-sm font-medium whitespace-nowrap transition ${
                    active
                      ? "bg-indigo-500/20 text-indigo-300 border border-indigo-500/30"
                      : "text-slate-400 hover:bg-slate-800/70 hover:text-slate-200 border border-transparent"
                  }`}
                >
                  <Icon className="h-4 w-4" />
                  {item.label}
                </button>
              );
            })}
          </nav>
        </div>

        <div className="hidden md:block rounded-xl border border-slate-800 bg-slate-950/70 p-3 text-xs space-y-1.5">
          <div className="flex items-center justify-between text-slate-400">
            <span>Engine Link</span>
            <span className="inline-flex items-center gap-1 font-medium text-slate-200">
              {wsConnected ? (
                <>
                  <Wifi className="h-3.5 w-3.5 text-emerald-400" /> Live
                </>
              ) : (
                <>
                  <WifiOff className="h-3.5 w-3.5 text-amber-400" /> Polling
                </>
              )}
            </span>
          </div>
          <div className="flex items-center justify-between text-slate-400">
            <span>Encoder</span>
            <span className="font-mono text-slate-200">
              {health?.nvenc_available ? "h264_nvenc" : "libx264"}
            </span>
          </div>
          <div className="flex items-center justify-between text-slate-400">
            <span>GPU Jobs Done</span>
            <span className="font-mono text-slate-200">{health?.gpu_queue.completed_jobs ?? 0}</span>
          </div>

          {storage && (
            <div className="pt-2 mt-1.5 border-t border-slate-800/80 space-y-1.5">
              <div className="flex items-center justify-between text-slate-400">
                <span className="inline-flex items-center gap-1">
                  <HardDrive className="h-3.5 w-3.5 text-slate-400" />
                  Storage
                </span>
                <span
                  className="font-mono text-slate-200"
                  title={`Total data folder: ${storage.total_gb.toFixed(2)} GB (${storage.free_disk_gb.toFixed(1)} GB free on disk)`}
                >
                  {storage.managed_media_gb.toFixed(2)} / {storage.max_gb.toFixed(1)} GB
                </span>
              </div>
              <progress
                className="storage-progress"
                value={Math.min(Math.max(1, storage.max_gb * 1024), Math.max(0, storage.managed_media_mb))}
                max={Math.max(1, storage.max_gb * 1024)}
                aria-label="AutoClipper storage usage"
                style={
                  {
                    "--progress-bar-fill":
                      storage.usage_pct >= 90
                        ? "#f43f5e"
                        : storage.usage_pct >= 70
                          ? "#f59e0b"
                          : "#10b981",
                  } as CSSProperties
                }
              />
              <div className="flex items-center justify-between gap-2 text-[11px] text-slate-500">
                <span>
                  Raw {storage.raw_clips_mb.toFixed(0)}MB · Buf {storage.ring_buffers_mb.toFixed(0)}MB
                </span>
                <button
                  type="button"
                  disabled={cleaningStorage}
                  onClick={() => void handleCleanStorage()}
                  className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
                >
                  <Trash2 className="h-3 w-3 text-rose-400" />
                  {cleaningStorage ? "Cleaning..." : "Clean Storage"}
                </button>
              </div>
              <p role="status" aria-live="polite" className="text-[11px] text-emerald-300 min-h-[1rem]">
                {storageNotice ?? ""}
              </p>
            </div>
          )}
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex-1 flex flex-col">
        <header className="border-b border-slate-800 bg-slate-900/30 px-6 py-4 flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-white">
              {NAV_ITEMS.find((n) => n.id === tab)?.label}
            </h1>
            <p className="text-xs text-slate-400">
              Local-First AI Stream Clipper, Originality Composer &amp; Campaign Manager
            </p>
          </div>

          <div className="flex items-center gap-3">
            <div className="inline-flex items-center gap-2 rounded-full border border-slate-800 bg-slate-900 px-3 py-1.5 text-xs">
              <Cpu
                className={`h-3.5 w-3.5 ${
                  health?.gpu_queue.busy ? "animate-pulse text-amber-400" : "text-emerald-400"
                }`}
              />
              <span className="text-slate-300">
                {health?.gpu_queue.busy
                  ? `GPU Busy: ${health.gpu_queue.active_job?.job_name}`
                  : `GPU Mutex Idle (${health?.gpu_queue.queued_count ?? 0} queued)`}
              </span>
            </div>
          </div>
        </header>

        <main className="flex-1 p-6 max-w-7xl w-full mx-auto">
          {tab === "radar" && (
            <LiveRadar
              monitors={health?.stream_monitors ?? []}
              onClipsCreated={() => setTab("studio")}
            />
          )}
          {tab === "studio" && <ClipStudio />}
          {tab === "campaigns" && <Campaigns />}
          {tab === "accounts" && <AccountsVault />}
          {tab === "analytics" && <RevenueAnalytics />}
        </main>
      </div>
    </div>
  );
}
