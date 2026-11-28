import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Activity, Flame, Play, Plus, Radio, Scissors, Square, Zap } from "lucide-react";
import {
  api,
  type Campaign,
  type MonitorSnapshot,
  type Platform,
  type Source,
  type SpikeEvent,
} from "../api/client";

interface LiveRadarProps {
  monitors: MonitorSnapshot[];
  onClipsCreated?: () => void;
}

export function LiveRadar({ monitors, onClipsCreated }: LiveRadarProps) {
  const [sources, setSources] = useState<Source[]>([]);
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [spikes, setSpikes] = useState<SpikeEvent[]>([]);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Add Source Form
  const [campaignId, setCampaignId] = useState<number>(1);
  const [platform, setPlatform] = useState<Platform>("TWITCH");
  const [channelUrl, setChannelUrl] = useState("");
  const [streamerName, setStreamerName] = useState("");
  const [zThreshold, setZThreshold] = useState(2.8);

  // Quick VOD / File Runner
  const [vodSourceId, setVodSourceId] = useState<number>(1);
  const [vodInput, setVodInput] = useState("");
  const [runningVod, setRunningVod] = useState(false);

  const loadData = useCallback(async () => {
    try {
      const [srcList, campList, spikeList] = await Promise.all([
        api.listSources(),
        api.listCampaigns(),
        api.listSpikes(),
      ]);
      setSources(srcList);
      setCampaigns(campList);
      setSpikes(spikeList);
      if (campList.length > 0 && !campList.some((c) => c.id === campaignId)) {
        setCampaignId(campList[0].id);
      }
      if (srcList.length > 0 && !srcList.some((s) => s.id === vodSourceId)) {
        setVodSourceId(srcList[0].id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed loading radar data");
    }
  }, [campaignId, vodSourceId]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleAddSource = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      await api.createSource({
        campaign_id: campaignId,
        platform,
        channel_url: channelUrl.trim(),
        streamer_name: streamerName.trim(),
        spike_z_threshold: zThreshold,
      });
      setChannelUrl("");
      setStreamerName("");
      setNotice("Source added to Live Radar.");
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to add source");
    }
  };

  const handleRunVod = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setRunningVod(true);
    try {
      const res = await api.runPipeline({
        source_id: vodSourceId,
        video_path_or_url: vodInput.trim() || undefined,
        max_clips: 1,
      });
      setNotice(`Generated ${res.count} clip(s) and routed to Clip Studio.`);
      setVodInput("");
      onClipsCreated?.();
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "VOD pipeline failed");
    } finally {
      setRunningVod(false);
    }
  };

  const handleAction = async (sourceId: number, action: "start" | "stop" | "simulate" | "force") => {
    setBusyId(sourceId);
    setError(null);
    setNotice(null);
    try {
      if (action === "start") {
        await api.startWatch(sourceId);
        setNotice(`Started live stream watcher on source #${sourceId}.`);
      } else if (action === "stop") {
        await api.stopWatch(sourceId);
        setNotice(`Stopped live stream watcher on source #${sourceId}.`);
      } else if (action === "simulate") {
        const res = await api.simulateSpike(sourceId);
        setNotice(
          `Simulated spike Z=${res.telemetry.composite_score.toFixed(2)} (clips created: ${res.triggered_clip_count}).`,
        );
      } else {
        const res = await api.forceClip(sourceId, 60);
        setNotice(`Forced 60s buffer clip (${res.count} rendered).`);
        onClipsCreated?.();
      }
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Source action failed");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="space-y-6">
      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-sm text-rose-200">
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 px-4 py-3 text-sm text-emerald-200">
          {notice}
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-2">
        {/* Add Live / Stream Source */}
        <form
          onSubmit={handleAddSource}
          className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4"
        >
          <div className="flex items-center justify-between">
            <h2 className="flex items-center gap-2 text-base font-semibold text-white">
              <Radio className="h-4 w-4 text-emerald-400" />
              Add Live / Channel Source
            </h2>
            <span className="text-xs text-slate-400">Twitch · Kick · YouTube · Local</span>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1 block text-xs text-slate-400">Campaign</label>
              <select
                value={campaignId}
                onChange={(e) => setCampaignId(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
              >
                {campaigns.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name} ({c.autonomy_mode})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Platform</label>
              <select
                value={platform}
                onChange={(e) => setPlatform(e.target.value as Platform)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
              >
                <option value="TWITCH">Twitch</option>
                <option value="KICK">Kick</option>
                <option value="YOUTUBE">YouTube Live</option>
                <option value="LOCAL">Local Folder / VOD</option>
              </select>
            </div>
          </div>

          <div className="grid grid-cols-3 gap-3">
            <div className="col-span-2">
              <label className="mb-1 block text-xs text-slate-400">Channel URL / Local Path</label>
              <input
                type="text"
                required
                placeholder="https://twitch.tv/streamer"
                value={channelUrl}
                onChange={(e) => setChannelUrl(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Spike Z-Threshold</label>
              <input
                type="number"
                step="0.1"
                min="1"
                max="10"
                value={zThreshold}
                onChange={(e) => setZThreshold(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
              />
            </div>
          </div>

          <div className="flex items-end gap-3">
            <div className="flex-1">
              <label className="mb-1 block text-xs text-slate-400">Streamer / Creator Name</label>
              <input
                type="text"
                required
                placeholder="StreamerHandle"
                value={streamerName}
                onChange={(e) => setStreamerName(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
              />
            </div>
            <button
              type="submit"
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-emerald-400"
            >
              <Plus className="h-4 w-4" />
              Add Source
            </button>
          </div>
        </form>

        {/* Direct VOD / File Clipper */}
        <form
          onSubmit={handleRunVod}
          className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4"
        >
          <div className="flex items-center justify-between">
            <h2 className="flex items-center gap-2 text-base font-semibold text-white">
              <Scissors className="h-4 w-4 text-amber-400" />
              Instant VOD / File Clipper
            </h2>
            <span className="text-xs text-slate-400">Heatmap + Whisper + NVENC</span>
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">Target Source Profile</label>
            <select
              value={vodSourceId}
              onChange={(e) => setVodSourceId(Number(e.target.value))}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
            >
              {sources.length === 0 && <option value={1}>Add a source first</option>}
              {sources.map((s) => (
                <option key={s.id} value={s.id}>
                  #{s.id} {s.streamer_name} ({s.platform})
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">
              Optional VOD URL or Local MP4 Path — leave blank to auto-fetch latest
            </label>
            <input
              type="text"
              placeholder="Leave blank to auto-discover streamer's latest VOD, or paste URL/path"
              value={vodInput}
              onChange={(e) => setVodInput(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
            />
          </div>

          <button
            type="submit"
            disabled={runningVod || sources.length === 0}
            className="inline-flex w-full items-center justify-center gap-2 rounded-lg bg-amber-400 px-4 py-2.5 text-sm font-semibold text-slate-950 hover:bg-amber-300 disabled:opacity-50"
          >
            <Zap className="h-4 w-4" />
            {runningVod ? "Transcribing & Rendering Shorts..." : "Extract & Render 9:16 Clips"}
          </button>
        </form>
      </div>

      {/* Active Sources Grid */}
      <div className="space-y-3">
        <h3 className="text-sm font-semibold uppercase tracking-wider text-slate-400">
          Monitored Stream Sources ({sources.length})
        </h3>
        {sources.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-800 p-8 text-center text-sm text-slate-400">
            No stream sources yet. Add a Twitch, Kick, YouTube, or Local source above to start watching.
          </div>
        ) : (
          <div className="grid gap-4 md:grid-cols-2">
            {sources.map((src) => {
              const snap = monitors.find((m) => m.source_id === src.id);
              const latest = snap?.latest_telemetry;
              const isRunning = Boolean(snap?.is_running || src.is_live);
              const zScore = latest?.composite_score ?? 0;
              const meterPct = Math.min(100, Math.max(4, (zScore / (src.spike_z_threshold * 1.4)) * 100));

              return (
                <div
                  key={src.id}
                  className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="font-semibold text-white">{src.streamer_name}</span>
                        <span className="rounded-md bg-slate-800 px-2 py-0.5 text-xs font-medium text-slate-300">
                          {src.platform}
                        </span>
                        <span
                          className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ${
                            isRunning
                              ? "bg-emerald-500/20 text-emerald-300"
                              : "bg-slate-800 text-slate-400"
                          }`}
                        >
                          <Activity className="h-3 w-3" />
                          {isRunning ? "WATCHING" : "IDLE"}
                        </span>
                      </div>
                      <p className="mt-1 truncate text-xs text-slate-400 max-w-sm">{src.channel_url}</p>
                    </div>
                    <span className="text-xs text-slate-400">Z ≥ {src.spike_z_threshold}</span>
                  </div>

                  {/* Composite Z-score Meter */}
                  <div className="space-y-1.5">
                    <div className="flex justify-between text-xs">
                      <span className="text-slate-400">
                        Composite Spike Z: <strong className="text-white">{zScore.toFixed(2)}</strong>
                      </span>
                      <span className="text-slate-400">
                        Chat Z: {(latest?.chat_z_score ?? 0).toFixed(2)} · Audio Z:{" "}
                        {(latest?.audio_z_score ?? 0).toFixed(2)}
                      </span>
                    </div>
                    <div className="h-2.5 w-full overflow-hidden rounded-full bg-slate-800">
                      <div
                        className={`h-full transition-all ${
                          zScore >= src.spike_z_threshold ? "bg-rose-500" : "bg-cyan-400"
                        }`}
                        style={{ width: `${meterPct}%` }}
                      />
                    </div>
                  </div>

                  {/* Action Buttons */}
                  <div className="flex flex-wrap gap-2">
                    {!isRunning ? (
                      <button
                        type="button"
                        disabled={busyId === src.id}
                        onClick={() => void handleAction(src.id, "start")}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500/20 px-3 py-1.5 text-xs font-semibold text-emerald-300 hover:bg-emerald-500/30"
                      >
                        <Play className="h-3.5 w-3.5" /> Start Watch
                      </button>
                    ) : (
                      <button
                        type="button"
                        disabled={busyId === src.id}
                        onClick={() => void handleAction(src.id, "stop")}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:bg-slate-700"
                      >
                        <Square className="h-3.5 w-3.5" /> Stop
                      </button>
                    )}

                    <button
                      type="button"
                      disabled={busyId === src.id}
                      onClick={() => void handleAction(src.id, "simulate")}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-amber-500/20 px-3 py-1.5 text-xs font-semibold text-amber-300 hover:bg-amber-500/30"
                    >
                      <Flame className="h-3.5 w-3.5" /> Simulate Spike
                    </button>

                    <button
                      type="button"
                      disabled={busyId === src.id}
                      onClick={() => void handleAction(src.id, "force")}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-500/20 px-3 py-1.5 text-xs font-semibold text-indigo-300 hover:bg-indigo-500/30"
                    >
                      <Scissors className="h-3.5 w-3.5" /> Force Clip 60s
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Recent Spike Events */}
      <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5">
        <h3 className="mb-3 text-sm font-semibold uppercase tracking-wider text-slate-400">
          Recent Spike Detections ({spikes.length})
        </h3>
        {spikes.length === 0 ? (
          <p className="text-xs text-slate-500">No spike events triggered yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-slate-400">
                  <th className="py-2 pr-4">ID</th>
                  <th className="py-2 pr-4">Source</th>
                  <th className="py-2 pr-4">Composite Z</th>
                  <th className="py-2 pr-4">Chat Z / Audio Z</th>
                  <th className="py-2 pr-4">Status</th>
                  <th className="py-2">Detected</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {spikes.slice(0, 15).map((sp) => (
                  <tr key={sp.id}>
                    <td className="py-2 pr-4 font-mono text-slate-300">#{sp.id}</td>
                    <td className="py-2 pr-4 text-slate-200">Source #{sp.source_id}</td>
                    <td className="py-2 pr-4 font-semibold text-amber-300">
                      {sp.composite_score.toFixed(2)}
                    </td>
                    <td className="py-2 pr-4 text-slate-400">
                      {sp.chat_z_score.toFixed(2)} / {sp.audio_z_score.toFixed(2)}
                    </td>
                    <td className="py-2 pr-4">
                      <span className="rounded bg-slate-800 px-2 py-0.5 font-medium text-slate-200">
                        {sp.status}
                      </span>
                    </td>
                    <td className="py-2 text-slate-400">{sp.detected_at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
