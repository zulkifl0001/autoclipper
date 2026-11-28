import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  Bot,
  Copy,
  Globe,
  KeyRound,
  Link2,
  Play,
  Plus,
  RefreshCw,
  Shield,
  Unlink,
} from "lucide-react";
import {
  api,
  type AccountPlatform,
  type AccountStatus,
  type AutoPublisherStatus,
  type OAuthConfig,
  type SocialAccount,
} from "../api/client";

export function AccountsVault() {
  const [accounts, setAccounts] = useState<SocialAccount[]>([]);
  const [autoStatus, setAutoStatus] = useState<AutoPublisherStatus | null>(null);
  const [oauthCfg, setOauthCfg] = useState<OAuthConfig | null>(null);
  const [showOAuthPanel, setShowOAuthPanel] = useState(false);
  const [oauthSaving, setOauthSaving] = useState(false);

  const [ytClientId, setYtClientId] = useState("");
  const [ytClientSecret, setYtClientSecret] = useState("");
  const [ytPrivacy, setYtPrivacy] = useState("public");
  const [ttClientKey, setTtClientKey] = useState("");
  const [ttClientSecret, setTtClientSecret] = useState("");
  const [ttPostMode, setTtPostMode] = useState("inbox");
  const [igAppId, setIgAppId] = useState("");
  const [igAppSecret, setIgAppSecret] = useState("");

  const [manualAcctId, setManualAcctId] = useState<number>(0);
  const [manualToken, setManualToken] = useState("");
  const [manualIgUserId, setManualIgUserId] = useState("");

  const [autoBusy, setAutoBusy] = useState(false);
  const [platform, setPlatform] = useState<AccountPlatform>("TIKTOK");
  const [handle, setHandle] = useState("");
  const [proxyUrl, setProxyUrl] = useState("");
  const [dailyLimit, setDailyLimit] = useState(3);
  const [intervalMin, setIntervalMin] = useState(180);
  const [warmupStage, setWarmupStage] = useState(1);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    const [accts, auto, oauth] = await Promise.all([
      api.listAccounts(),
      api.getAutoPublisherStatus().catch(() => null),
      api.getOAuthConfig().catch(() => null),
    ]);
    setAccounts(accts);
    if (auto) setAutoStatus(auto);
    if (oauth) {
      setOauthCfg(oauth);
      setYtPrivacy(oauth.youtube_default_privacy || "public");
      setTtPostMode(oauth.tiktok_post_mode || "inbox");
    }
    const nonWhop = accts.filter((a) => a.platform !== "WHOP");
    if (nonWhop.length > 0 && manualAcctId === 0) {
      const ig = nonWhop.find((a) => a.platform === "INSTAGRAM") ?? nonWhop[0];
      setManualAcctId(ig.id);
    }
  }, [manualAcctId]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const onMessage = (evt: MessageEvent) => {
      if (evt.data && typeof evt.data === "object" && evt.data.type === "autoclipper-oauth-done") {
        setNotice(`Connected ${String(evt.data.platform)} via Official API!`);
        void load();
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [load]);

  const handleCreate = async (e: FormEvent) => {
    e.preventDefault();
    await api.createAccount({
      platform,
      handle: handle.trim(),
      proxy_url: proxyUrl.trim() || undefined,
      daily_post_limit: dailyLimit,
      min_interval_minutes: intervalMin,
      warmup_stage: warmupStage,
    });
    setHandle("");
    setProxyUrl("");
    await load();
  };

  const cycleStatus = async (acct: SocialAccount) => {
    const next: AccountStatus = acct.status === "ACTIVE" ? "COOLDOWN" : "ACTIVE";
    await api.patchAccount(acct.id, { status: next });
    await load();
  };

  const handleWarmupChange = async (acct: SocialAccount, nextStage: number) => {
    await api.patchAccount(acct.id, { warmup_stage: nextStage });
    setNotice(`Updated ${acct.platform} (${acct.handle}) to Warmup Stage ${nextStage}.`);
    await load();
  };

  const handleAutoConfig = async (patch: {
    enabled?: boolean;
    dry_run?: boolean;
    include_review_high_score?: boolean;
  }) => {
    setAutoBusy(true);
    try {
      const updated = await api.configureAutoPublisher(patch);
      setAutoStatus(updated);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed updating auto-publisher");
    } finally {
      setAutoBusy(false);
    }
  };

  const handleRunCycleNow = async () => {
    setAutoBusy(true);
    setNotice(null);
    try {
      const res = await api.runAutoPublisherOnce();
      setAutoStatus(res.status);
      const published = Array.isArray(res.result.published) ? res.result.published.length : 0;
      const errors = Array.isArray(res.result.errors) ? res.result.errors.length : 0;
      const skipped = Array.isArray(res.result.skipped) ? res.result.skipped.length : 0;
      setNotice(
        `Auto-Publisher cycle complete: ${published} published, ${skipped} skipped, ${errors} error(s).`,
      );
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Auto-publisher cycle failed");
    } finally {
      setAutoBusy(false);
    }
  };

  const handleLaunchLogin = async (acct: SocialAccount) => {
    setBusyId(acct.id);
    setNotice(null);
    try {
      await api.loginAccount(acct.id, false);
      setNotice(`Session saved for ${acct.handle} (${acct.platform}).`);
      await load();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed launching login browser");
    } finally {
      setBusyId(null);
    }
  };

  const handleSaveOAuthCreds = async (e: FormEvent) => {
    e.preventDefault();
    setOauthSaving(true);
    setNotice(null);
    try {
      const patch: Record<string, string> = {
        youtube_default_privacy: ytPrivacy,
        tiktok_post_mode: ttPostMode,
      };
      if (ytClientId.trim()) patch.youtube_client_id = ytClientId.trim();
      if (ytClientSecret.trim()) patch.youtube_client_secret = ytClientSecret.trim();
      if (ttClientKey.trim()) patch.tiktok_client_key = ttClientKey.trim();
      if (ttClientSecret.trim()) patch.tiktok_client_secret = ttClientSecret.trim();
      if (igAppId.trim()) patch.instagram_app_id = igAppId.trim();
      if (igAppSecret.trim()) patch.instagram_app_secret = igAppSecret.trim();
      const updated = await api.saveOAuthConfig(patch);
      setOauthCfg(updated);
      setYtClientSecret("");
      setTtClientSecret("");
      setIgAppSecret("");
      setNotice("Saved Official API credentials to .env.");
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed saving OAuth credentials");
    } finally {
      setOauthSaving(false);
    }
  };

  const handleConnectOAuth = async (acct: SocialAccount) => {
    setNotice(null);
    try {
      const { auth_url } = await api.getOAuthAuthorizeUrl(acct.platform, acct.id);
      window.open(auth_url, "_blank", "noopener");
      setNotice(
        `Opened ${acct.platform} OAuth login in a new tab. Approve access and refresh Vault when done.`,
      );
    } catch (err) {
      setShowOAuthPanel(true);
      setNotice(
        err instanceof Error
          ? `${err.message} — configure your app credentials in the Official Platform APIs panel below.`
          : "Configure your OAuth credentials first.",
      );
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  };

  const handleDisconnectOAuth = async (acct: SocialAccount) => {
    await api.disconnectOAuthToken(acct.id);
    setNotice(`Disconnected Official API token for ${acct.platform} (${acct.handle}).`);
    await load();
  };

  const handleSaveManualToken = async (e: FormEvent) => {
    e.preventDefault();
    if (!manualAcctId || !manualToken.trim()) return;
    setOauthSaving(true);
    setNotice(null);
    try {
      await api.saveManualOAuthToken(manualAcctId, {
        access_token: manualToken.trim(),
        ig_user_id: manualIgUserId.trim() || undefined,
      });
      setManualToken("");
      setManualIgUserId("");
      setNotice("Saved manual API access token & marked account ACTIVE.");
      await load();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed saving manual token");
    } finally {
      setOauthSaving(false);
    }
  };

  const copyRedirectUri = (uri: string, label: string) => {
    void navigator.clipboard?.writeText(uri);
    setNotice(`Copied ${label} redirect URI: ${uri}`);
  };

  return (
    <div className="space-y-6">
      {notice && (
        <div className="rounded-xl border border-cyan-500/40 bg-cyan-500/10 px-4 py-3 text-sm text-cyan-200">
          {notice}
        </div>
      )}

      {/* Auto-Publisher Control Panel */}
      <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Bot className="h-5 w-5 text-indigo-400" />
            <div>
              <h2 className="text-base font-semibold text-white">
                Auto-Publisher &amp; Whop Claim Worker
              </h2>
              <p className="text-xs text-slate-400">
                Respects per-account warmup daily caps &amp; cooldown gaps, publishes real URLs,
                and auto-claims Whop bounties.
              </p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={autoBusy || !autoStatus}
              onClick={() => void handleAutoConfig({ enabled: !autoStatus?.enabled })}
              className={`rounded-lg px-3.5 py-1.5 text-xs font-bold transition disabled:opacity-50 ${
                autoStatus?.enabled
                  ? "bg-emerald-500 text-slate-950 hover:bg-emerald-400"
                  : "bg-slate-800 text-slate-300 hover:bg-slate-700"
              }`}
            >
              {autoStatus?.enabled ? "Auto-Publish: ON" : "Auto-Publish: OFF"}
            </button>
            <button
              type="button"
              disabled={autoBusy || !autoStatus}
              onClick={() => void handleAutoConfig({ dry_run: !autoStatus?.dry_run })}
              className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition disabled:opacity-50 ${
                autoStatus?.dry_run
                  ? "bg-amber-500/20 text-amber-300 border border-amber-500/40"
                  : "bg-indigo-500/20 text-indigo-200 border border-indigo-500/40"
              }`}
            >
              {autoStatus?.dry_run ? "Mode: Dry-Run" : "Mode: LIVE"}
            </button>
            <button
              type="button"
              disabled={autoBusy || !autoStatus}
              onClick={() =>
                void handleAutoConfig({
                  include_review_high_score: !autoStatus?.include_review_high_score,
                })
              }
              className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition disabled:opacity-50 ${
                autoStatus?.include_review_high_score
                  ? "bg-cyan-500/20 text-cyan-200 border border-cyan-500/40"
                  : "bg-slate-800 text-slate-400 hover:bg-slate-700"
              }`}
              title="Also auto-publish high-score QC-passed REVIEW clips from COPILOT campaigns"
            >
              {autoStatus?.include_review_high_score
                ? "Include High-Score REVIEW: ON"
                : "Approved & Autopilot Only"}
            </button>
            <button
              type="button"
              disabled={autoBusy}
              onClick={() => void handleRunCycleNow()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-500 px-3 py-1.5 text-xs font-bold text-white hover:bg-indigo-400 disabled:opacity-50"
            >
              {autoBusy ? (
                <RefreshCw className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Play className="h-3.5 w-3.5" />
              )}
              Run Cycle Now
            </button>
          </div>
        </div>

        {autoStatus && (
          <div className="space-y-2 border-t border-slate-800 pt-3 text-xs text-slate-400">
            <div className="flex flex-wrap gap-4">
              <span>Last check: {autoStatus.last_cycle_at ?? "Not run yet"}</span>
              {autoStatus.last_action && (
                <span className="text-emerald-300">{autoStatus.last_action}</span>
              )}
              {autoStatus.last_error && (
                <span className="text-rose-300">Last error: {autoStatus.last_error}</span>
              )}
            </div>
            {autoStatus.recent_events.length > 0 && (
              <div className="rounded-lg bg-slate-950/70 p-2.5 space-y-1 font-mono text-[11px]">
                {autoStatus.recent_events.slice(0, 4).map((ev, idx) => (
                  <div
                    key={`${ev.timestamp}-${idx}`}
                    className={ev.level === "error" ? "text-rose-300" : "text-slate-300"}
                  >
                    [{ev.timestamp}] {ev.message}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Official Platform APIs (OAuth 2.0) Setup Panel */}
      <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Link2 className="h-5 w-5 text-emerald-400" />
            <div>
              <h2 className="text-base font-semibold text-white">
                Official Platform APIs (OAuth 2.0)
              </h2>
              <p className="text-xs text-slate-400">
                Upload &amp; authenticate via official YouTube Data API v3, TikTok Content Posting API v2, and Instagram Graph API (falls back to browser if disconnected).
              </p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {oauthCfg && (
              <>
                <span
                  className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                    oauthCfg.youtube_configured
                      ? "bg-emerald-500/20 text-emerald-300"
                      : "bg-slate-800 text-slate-400"
                  }`}
                >
                  YT: {oauthCfg.youtube_configured ? "Ready" : "Keys Missing"}
                </span>
                <span
                  className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                    oauthCfg.tiktok_configured
                      ? "bg-emerald-500/20 text-emerald-300"
                      : "bg-slate-800 text-slate-400"
                  }`}
                >
                  TT: {oauthCfg.tiktok_configured ? "Ready" : "Keys Missing"}
                </span>
                <span
                  className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                    oauthCfg.instagram_configured
                      ? "bg-emerald-500/20 text-emerald-300"
                      : "bg-slate-800 text-slate-400"
                  }`}
                >
                  IG: {oauthCfg.instagram_configured ? "Ready" : "Keys Missing"}
                </span>
              </>
            )}
            <button
              type="button"
              onClick={() => setShowOAuthPanel((v) => !v)}
              className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:bg-slate-700"
            >
              {showOAuthPanel ? "Hide API Keys" : "Configure API Keys"}
            </button>
          </div>
        </div>

        {showOAuthPanel && oauthCfg && (
          <div className="space-y-4 border-t border-slate-800 pt-4">
            <div className="grid gap-2 md:grid-cols-3 text-[11px]">
              {(
                [
                  ["YouTube Redirect URI", oauthCfg.redirect_uris.youtube],
                  ["TikTok Redirect URI", oauthCfg.redirect_uris.tiktok],
                  ["Instagram Redirect URI", oauthCfg.redirect_uris.instagram],
                ] as const
              ).map(([label, uri]) => (
                <div
                  key={label}
                  className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/80 px-2.5 py-2"
                >
                  <div className="min-w-0">
                    <div className="font-semibold text-slate-400">{label}</div>
                    <div className="truncate font-mono text-cyan-300">{uri}</div>
                  </div>
                  <button
                    type="button"
                    onClick={() => copyRedirectUri(uri, label)}
                    className="shrink-0 rounded bg-slate-800 p-1.5 text-slate-300 hover:bg-slate-700"
                    title={`Copy ${label}`}
                  >
                    <Copy className="h-3.5 w-3.5" />
                  </button>
                </div>
              ))}
            </div>

            <form onSubmit={handleSaveOAuthCreds} className="grid gap-3 md:grid-cols-3 text-xs">
              <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-950/60 p-3">
                <div className="font-semibold text-white">YouTube Data API v3</div>
                <input
                  type="text"
                  placeholder="YOUTUBE_CLIENT_ID"
                  value={ytClientId}
                  onChange={(e) => setYtClientId(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                />
                <input
                  type="password"
                  placeholder="YOUTUBE_CLIENT_SECRET"
                  value={ytClientSecret}
                  onChange={(e) => setYtClientSecret(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                />
                <select
                  value={ytPrivacy}
                  onChange={(e) => setYtPrivacy(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                >
                  <option value="public">Privacy: Public (Audited)</option>
                  <option value="private">Privacy: Private (Unaudited Default)</option>
                  <option value="unlisted">Privacy: Unlisted</option>
                </select>
              </div>

              <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-950/60 p-3">
                <div className="font-semibold text-white">TikTok Content Posting API v2</div>
                <input
                  type="text"
                  placeholder="TIKTOK_CLIENT_KEY"
                  value={ttClientKey}
                  onChange={(e) => setTtClientKey(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                />
                <input
                  type="password"
                  placeholder="TIKTOK_CLIENT_SECRET"
                  value={ttClientSecret}
                  onChange={(e) => setTtClientSecret(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                />
                <select
                  value={ttPostMode}
                  onChange={(e) => setTtPostMode(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                >
                  <option value="inbox">Mode: Inbox Drafts (Unaudited Apps)</option>
                  <option value="direct">Mode: Direct Post (Audited Apps)</option>
                </select>
              </div>

              <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-950/60 p-3">
                <div className="font-semibold text-white">Instagram Graph API (Meta)</div>
                <input
                  type="text"
                  placeholder="INSTAGRAM_APP_ID"
                  value={igAppId}
                  onChange={(e) => setIgAppId(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                />
                <input
                  type="password"
                  placeholder="INSTAGRAM_APP_SECRET"
                  value={igAppSecret}
                  onChange={(e) => setIgAppSecret(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
                />
                <button
                  type="submit"
                  disabled={oauthSaving}
                  className="w-full rounded-lg bg-emerald-500 px-3 py-1.5 font-bold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
                >
                  {oauthSaving ? "Saving..." : "Save API Credentials"}
                </button>
              </div>
            </form>

            <form
              onSubmit={handleSaveManualToken}
              className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-800 bg-slate-950/60 p-3 text-xs"
            >
              <span className="font-semibold text-slate-300">
                Or Paste Manual Token (e.g. Meta Graph API Explorer):
              </span>
              <select
                value={manualAcctId}
                onChange={(e) => setManualAcctId(Number(e.target.value))}
                className="rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-white"
              >
                {accounts
                  .filter((a) => a.platform !== "WHOP")
                  .map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.platform}: {a.handle}
                    </option>
                  ))}
              </select>
              <input
                type="password"
                placeholder="Access Token"
                value={manualToken}
                onChange={(e) => setManualToken(e.target.value)}
                className="min-w-[180px] flex-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
              />
              <input
                type="text"
                placeholder="IG User ID (required for IG)"
                value={manualIgUserId}
                onChange={(e) => setManualIgUserId(e.target.value)}
                className="w-48 rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
              />
              <button
                type="submit"
                disabled={oauthSaving || !manualToken.trim()}
                className="rounded-lg bg-cyan-500 px-3 py-1.5 font-bold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
              >
                Save Token
              </button>
            </form>
          </div>
        )}
      </div>

      <form
        onSubmit={handleCreate}
        className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-4"
      >
        <h2 className="flex items-center gap-2 text-base font-semibold text-white">
          <KeyRound className="h-4 w-4 text-cyan-400" />
          Add Persistent Browser Account Profile
        </h2>

        <div className="grid gap-3 md:grid-cols-5">
          <select
            value={platform}
            onChange={(e) => setPlatform(e.target.value as AccountPlatform)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
          >
            <option value="TIKTOK">TikTok</option>
            <option value="YOUTUBE">YouTube Shorts</option>
            <option value="INSTAGRAM">Instagram Reels</option>
            <option value="WHOP">Whop Bounties</option>
          </select>
          <input
            type="text"
            required
            placeholder="@handle"
            value={handle}
            onChange={(e) => setHandle(e.target.value)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
          />
          <input
            type="text"
            placeholder="Proxy URL (optional)"
            value={proxyUrl}
            onChange={(e) => setProxyUrl(e.target.value)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
          />
          <div className="flex gap-2">
            <input
              type="number"
              min="1"
              max="20"
              value={dailyLimit}
              onChange={(e) => setDailyLimit(Number(e.target.value))}
              title="Daily Post Limit"
              className="w-1/2 rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 text-sm text-white"
            />
            <select
              value={warmupStage}
              onChange={(e) => setWarmupStage(Number(e.target.value))}
              title="Warmup Stage"
              className="w-1/2 rounded-lg border border-slate-700 bg-slate-950 px-2 py-2 text-xs text-white"
            >
              <option value={1}>Stage 1</option>
              <option value={2}>Stage 2</option>
              <option value={3}>Stage 3</option>
            </select>
          </div>
          <button
            type="submit"
            className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-cyan-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-cyan-400"
          >
            <Plus className="h-4 w-4" /> Add Profile
          </button>
        </div>
        <div className="flex items-center gap-3 text-xs text-slate-400">
          <span>Min Pacing Interval (min):</span>
          <input
            type="number"
            min="10"
            max="1440"
            value={intervalMin}
            onChange={(e) => setIntervalMin(Number(e.target.value))}
            className="w-24 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-white"
          />
        </div>
      </form>

      <div className="grid gap-4 md:grid-cols-2">
        {accounts.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-slate-800 p-8 text-center text-sm text-slate-400 md:col-span-2">
            No social or Whop accounts registered yet. Add your first browser profile above.
          </div>
        ) : (
          accounts.map((acct) => {
            const pacing = autoStatus?.accounts_pacing.find((p) => p.account_id === acct.id);
            return (
              <div
                key={acct.id}
                className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-3"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Shield className="h-4 w-4 text-cyan-400" />
                    <span className="font-semibold text-white">{acct.handle}</span>
                    <span className="rounded bg-slate-800 px-2 py-0.5 text-xs text-slate-300">
                      {acct.platform}
                    </span>
                    {acct.platform !== "WHOP" && (
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${
                          acct.oauth_connected
                            ? "bg-emerald-500/20 text-emerald-300"
                            : acct.auth_mode === "BROWSER"
                              ? "bg-cyan-500/20 text-cyan-300"
                              : "bg-slate-800 text-slate-400"
                        }`}
                      >
                        {acct.oauth_connected
                          ? "API Connected"
                          : acct.auth_mode === "BROWSER"
                            ? "Browser Only"
                            : "Not Connected"}
                      </span>
                    )}
                  </div>
                  <button
                    type="button"
                    onClick={() => void cycleStatus(acct)}
                    className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${
                      acct.status === "ACTIVE"
                        ? "bg-emerald-500/20 text-emerald-300"
                        : "bg-amber-500/20 text-amber-300"
                    }`}
                  >
                    {acct.status}
                  </button>
                </div>
                <div className="text-xs text-slate-400 space-y-1.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span>
                      Max {acct.daily_post_limit}/day · Min {acct.min_interval_minutes}m gap
                    </span>
                    <select
                      value={acct.warmup_stage}
                      onChange={(e) => void handleWarmupChange(acct, Number(e.target.value))}
                      aria-label="Warmup Stage"
                      className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-[11px] text-slate-200"
                    >
                      <option value={1}>Stage 1 (1/day)</option>
                      <option value={2}>Stage 2 (2/day)</option>
                      <option value={3}>Stage 3 (Full)</option>
                    </select>
                  </div>
                  {pacing && (
                    <div
                      className={`text-[11px] font-medium ${
                        pacing.ready ? "text-emerald-300" : "text-amber-300"
                      }`}
                    >
                      {pacing.published_today}/{pacing.daily_cap} today · {pacing.reason}
                    </div>
                  )}
                  <div className="truncate font-mono text-[11px] text-slate-500">
                    Profile: {acct.profile_dir}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  {acct.platform !== "WHOP" && (
                    <button
                      type="button"
                      onClick={() => void handleConnectOAuth(acct)}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500/20 border border-emerald-500/40 px-3 py-1.5 text-xs font-semibold text-emerald-200 hover:bg-emerald-500/30"
                    >
                      <Link2 className="h-3.5 w-3.5" />
                      {acct.oauth_connected ? "Reconnect Official API" : "Connect Official API (OAuth)"}
                    </button>
                  )}
                  {acct.oauth_connected && (
                    <button
                      type="button"
                      onClick={() => void handleDisconnectOAuth(acct)}
                      className="inline-flex items-center gap-1 rounded-lg bg-rose-500/15 px-2.5 py-1.5 text-xs font-semibold text-rose-300 hover:bg-rose-500/25"
                    >
                      <Unlink className="h-3.5 w-3.5" />
                      Disconnect API
                    </button>
                  )}
                  <button
                    type="button"
                    disabled={busyId === acct.id}
                    onClick={() => void handleLaunchLogin(acct)}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-slate-700 disabled:opacity-50"
                  >
                    <Globe className="h-3.5 w-3.5" />
                    {busyId === acct.id ? "Browser Open..." : "Launch Login Browser"}
                  </button>
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
