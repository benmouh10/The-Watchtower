"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Ban,
  CheckCircle2,
  Clock,
  Plus,
  Radio,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  ShieldOff,
  Trash2,
  XCircle
} from "lucide-react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis
} from "recharts";

const POLL_INTERVAL_MS = 3000;
const FEED_ROWS = 12;

interface FeedEntry {
  ts: number;
  ts_iso: string | null;
  ip: string;
  reason: string;
  enforced: boolean;
  whitelisted: boolean;
}

interface BlockRow {
  ip: string;
  source: string;
  reason: string;
  risk_score: number | null;
  blocked_at: string | null;
  expires_at: string | null;
  active: boolean;
  whitelisted: boolean;
}

interface BlocksResponse {
  count: number;
  blocks: BlockRow[];
  recent_feed: FeedEntry[];
}

interface ScoreSample {
  ts: number;
  ip: string;
  risk: number;
  path: string;
  method: string;
  blocked: boolean;
}

interface TimelineResponse {
  count: number;
  threshold: number;
  samples: ScoreSample[];
}

interface WhitelistEntry {
  ip: string;
  added_at: number;
  note: string;
}

interface WhitelistResponse {
  count: number;
  whitelist: WhitelistEntry[];
}

interface ChartPoint {
  time: string;
  risk: number;
  ip: string;
  path: string;
  blocked: boolean;
}

interface ThreatIntelligencePanelProps {
  token: string;
  apiBaseUrl: string;
  onUnauthorized: () => void;
}

type Feedback = { kind: "ok" | "error"; text: string } | null;

function formatClock(unixSeconds: number): string {
  if (!unixSeconds) return "--:--:--";
  return new Date(unixSeconds * 1000).toLocaleTimeString([], { hour12: false });
}

function formatRelative(unixSeconds: number): string {
  if (!unixSeconds) return "unknown";
  const seconds = Math.max(0, Math.floor(Date.now() / 1000) - unixSeconds);
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

/** Recharts gives loosely-typed tooltip props; only these fields are read. */
function TimelineTooltip({
  active,
  payload
}: {
  active?: boolean;
  payload?: Array<{ payload?: ChartPoint }>;
}) {
  const point = active ? payload?.[0]?.payload : undefined;
  if (!point) return null;
  return (
    <div className="bg-cyber-panel border border-indigo-500/40 rounded-xl px-3 py-2 shadow-2xl text-[11px] font-mono-data">
      <div className="text-zinc-400 mb-1">{point.time}</div>
      <div className="text-white font-bold">risk {point.risk.toFixed(3)}</div>
      <div className="text-zinc-400">
        {point.ip} · {point.path || "unknown path"}
      </div>
      {point.blocked && (
        <div className="text-cyber-rose font-bold mt-1 uppercase tracking-wider">
          blocked
        </div>
      )}
    </div>
  );
}

export default function ThreatIntelligencePanel({
  token,
  apiBaseUrl,
  onUnauthorized
}: ThreatIntelligencePanelProps) {
  const [blocks, setBlocks] = useState<BlockRow[]>([]);
  const [feed, setFeed] = useState<FeedEntry[]>([]);
  const [samples, setSamples] = useState<ScoreSample[]>([]);
  const [threshold, setThreshold] = useState(0.9);
  const [whitelist, setWhitelist] = useState<WhitelistEntry[]>([]);

  const [loading, setLoading] = useState(true);
  const [lastUpdated, setLastUpdated] = useState<number | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [showWatchOnly, setShowWatchOnly] = useState(false);

  const [manualIp, setManualIp] = useState("");
  const [manualReason, setManualReason] = useState("");
  const [trustIp, setTrustIp] = useState("");
  const [trustNote, setTrustNote] = useState("");
  const [formBusy, setFormBusy] = useState(false);
  const [busyIp, setBusyIp] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<Feedback>(null);

  const pollInFlight = useRef(false);
  const onUnauthorizedRef = useRef(onUnauthorized);

  useEffect(() => {
    onUnauthorizedRef.current = onUnauthorized;
  }, [onUnauthorized]);

  const authorizedFetch = useCallback(
    async (path: string, init?: RequestInit) => {
      const response = await fetch(`${apiBaseUrl}${path}`, {
        ...init,
        headers: {
          ...(init?.body ? { "Content-Type": "application/json" } : {}),
          ...init?.headers,
          Authorization: `Bearer ${token}`
        }
      });
      if (response.status === 401 || response.status === 403) {
        onUnauthorizedRef.current();
        throw new Error("unauthorized");
      }
      return response;
    },
    [apiBaseUrl, token]
  );

  const loadAll = useCallback(async () => {
    if (pollInFlight.current) return;
    pollInFlight.current = true;
    try {
      const [blocksResp, timelineResp, whitelistResp] = await Promise.all([
        authorizedFetch("/api/v1/admin/threat/blocks?limit=200"),
        authorizedFetch("/api/v1/admin/threat/timeline?limit=120"),
        authorizedFetch("/api/v1/admin/threat/whitelist")
      ]);

      if (!blocksResp.ok || !timelineResp.ok || !whitelistResp.ok) {
        throw new Error(
          `Threat API error (${blocksResp.status}/${timelineResp.status}/${whitelistResp.status})`
        );
      }

      const blocksData: BlocksResponse = await blocksResp.json();
      const timelineData: TimelineResponse = await timelineResp.json();
      const whitelistData: WhitelistResponse = await whitelistResp.json();

      setBlocks(blocksData.blocks || []);
      setFeed(blocksData.recent_feed || []);
      setSamples(timelineData.samples || []);
      setThreshold(
        typeof timelineData.threshold === "number" ? timelineData.threshold : 0.9
      );
      setWhitelist(whitelistData.whitelist || []);
      setLastUpdated(Date.now());
      setLoadError(null);
    } catch (err) {
      if (err instanceof Error && err.message === "unauthorized") return;
      setLoadError(
        err instanceof Error ? err.message : "Unable to reach the Threat Lens API"
      );
    } finally {
      setLoading(false);
      pollInFlight.current = false;
    }
  }, [authorizedFetch]);

  useEffect(() => {
    loadAll();
    const timer = setInterval(loadAll, POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [loadAll]);

  useEffect(() => {
    if (!feedback) return;
    const timer = setTimeout(() => setFeedback(null), 5000);
    return () => clearTimeout(timer);
  }, [feedback]);

  const runAction = useCallback(
    async (ip: string, action: () => Promise<Response>, successText: string) => {
      setBusyIp(ip);
      setFormBusy(true);
      try {
        const response = await action();
        if (!response.ok) {
          let detail = `request failed (${response.status})`;
          try {
            const body = await response.json();
            if (body?.detail) detail = String(body.detail);
          } catch {
            /* non-JSON error body */
          }
          throw new Error(detail);
        }
        setFeedback({ kind: "ok", text: successText });
        await loadAll();
        return true;
      } catch (err) {
        if (err instanceof Error && err.message === "unauthorized") return false;
        setFeedback({
          kind: "error",
          text: err instanceof Error ? err.message : "action failed"
        });
        return false;
      } finally {
        setBusyIp(null);
        setFormBusy(false);
      }
    },
    [loadAll]
  );

  const unblock = (ip: string) =>
    runAction(
      ip,
      () =>
        authorizedFetch(`/api/v1/admin/threat/blocks/${encodeURIComponent(ip)}/unblock`, {
          method: "POST"
        }),
      `${ip} released — enforcement cleared`
    );

  const whitelistIp = (ip: string, note = "") =>
    runAction(
      ip,
      () =>
        authorizedFetch("/api/v1/admin/threat/whitelist", {
          method: "POST",
          body: JSON.stringify({ ip, note: note || undefined })
        }),
      `${ip} added to the allow-list`
    );

  const removeWhitelist = (ip: string) =>
    runAction(
      ip,
      () =>
        authorizedFetch(
          `/api/v1/admin/threat/whitelist/${encodeURIComponent(ip)}`,
          { method: "DELETE" }
        ),
      `${ip} removed from the allow-list`
    );

  const submitManualBlock = async (event: React.FormEvent) => {
    event.preventDefault();
    const ip = manualIp.trim();
    if (!ip) return;
    const ok = await runAction(
      ip,
      () =>
        authorizedFetch("/api/v1/admin/threat/blocks", {
          method: "POST",
          body: JSON.stringify({
            ip,
            reason: manualReason.trim() || "manual_block_by_admin"
          })
        }),
      `${ip} blocked by operator`
    );
    if (ok) {
      setManualIp("");
      setManualReason("");
    }
  };

  const submitWhitelist = async (event: React.FormEvent) => {
    event.preventDefault();
    const ip = trustIp.trim();
    if (!ip) return;
    const ok = await whitelistIp(ip, trustNote.trim());
    if (ok) {
      setTrustIp("");
      setTrustNote("");
    }
  };

  const activeBlocks = blocks.filter((block) => block.active).length;
  const blocksLastDay = blocks.filter((block) => {
    if (!block.blocked_at) return false;
    return Date.now() - new Date(block.blocked_at).getTime() < 24 * 60 * 60 * 1000;
  }).length;
  const peakRisk = samples.reduce((max, sample) => Math.max(max, sample.risk), 0);
  const watchOnly = feed.filter((entry) => !entry.enforced).length;

  const chartData: ChartPoint[] = samples.map((sample) => ({
    time: formatClock(sample.ts),
    risk: sample.risk,
    ip: sample.ip,
    path: sample.path,
    blocked: sample.blocked
  }));

  // Private/dev peers are scored and recorded but never enforced; under load
  // they can dominate the feed and hide the blocks that matter. Enforced and
  // whitelisted decisions are always shown, watch-only ones behind a toggle.
  const enforcedFeed = feed.filter((entry) => entry.enforced || entry.whitelisted);
  const visibleFeed = showWatchOnly ? feed : enforcedFeed;
  const hiddenWatchCount = feed.length - enforcedFeed.length;

  const kpis = [
    {
      label: "Active blocks",
      value: activeBlocks,
      icon: ShieldAlert,
      tone: "text-cyber-rose",
      border: "border-cyber-rose/25"
    },
    {
      label: "Blocks · 24 h",
      value: blocksLastDay,
      icon: Ban,
      tone: "text-cyber-amber",
      border: "border-cyber-amber/25"
    },
    {
      label: "Peak risk",
      value: peakRisk ? peakRisk.toFixed(3) : "—",
      icon: Activity,
      tone: "text-cyber-cyan",
      border: "border-cyber-cyan/25"
    },
    {
      label: "Watch-only decisions",
      value: watchOnly,
      icon: Radio,
      tone: "text-cyber-indigo",
      border: "border-cyber-indigo/25"
    }
  ];

  return (
    <section
      id="threat-intelligence-panel"
      className="lg:col-span-4 glass-panel rounded-2xl p-5 shadow-lg border border-indigo-950/50"
    >
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 mb-5">
        <div>
          <div className="flex items-center gap-2 text-cyber-rose font-bold tracking-wider text-[10px] uppercase mb-1 font-mono-data">
            <ShieldAlert className="w-3.5 h-3.5" />
            <span>Threat Intelligence · Sprint 2</span>
          </div>
          <h2 className="text-xl font-extrabold text-white tracking-tight">
            Anomaly scoring &amp; enforcement
          </h2>
          <p className="text-zinc-500 text-[11px] mt-1">
            Live feed of flagged identities, anomaly-score timeline, and operator
            overrides.
          </p>
        </div>
        <div className="flex items-center gap-3">
          <span
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border text-[10px] font-bold uppercase tracking-wider font-mono-data ${
              loadError
                ? "bg-cyber-rose/10 border-cyber-rose/30 text-cyber-rose"
                : "bg-cyber-emerald/10 border-cyber-emerald/30 text-cyber-emerald"
            }`}
          >
            <span
              className={`w-1.5 h-1.5 rounded-full ${
                loadError ? "bg-cyber-rose" : "bg-cyber-emerald animate-pulse"
              }`}
            />
            {loadError ? "API unreachable" : "Live · 3s"}
          </span>
          <span className="text-zinc-500 text-[10px] font-mono-data">
            {lastUpdated
              ? `updated ${new Date(lastUpdated).toLocaleTimeString([], { hour12: false })}`
              : "waiting for data"}
          </span>
          <button
            onClick={loadAll}
            aria-label="Refresh threat intelligence"
            className="p-2 bg-zinc-900/70 border border-zinc-800/80 hover:bg-zinc-800/85 rounded-xl transition-all text-zinc-400 hover:text-white"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
          </button>
        </div>
      </div>

      {feedback && (
        <div
          className={`mb-4 flex items-center gap-2 rounded-xl border px-3 py-2 text-[11px] font-mono-data ${
            feedback.kind === "ok"
              ? "border-cyber-emerald/30 bg-cyber-emerald/10 text-cyber-emerald"
              : "border-cyber-rose/30 bg-cyber-rose/10 text-cyber-rose"
          }`}
        >
          {feedback.kind === "ok" ? (
            <CheckCircle2 className="w-4 h-4 shrink-0" />
          ) : (
            <XCircle className="w-4 h-4 shrink-0" />
          )}
          <span>{feedback.text}</span>
        </div>
      )}

      {loadError && (
        <div className="mb-4 flex items-center gap-2 rounded-xl border border-cyber-amber/30 bg-cyber-amber/10 px-3 py-2 text-[11px] font-mono-data text-cyber-amber">
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span>{loadError}</span>
        </div>
      )}

      {/* KPI CARDS */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 mb-5">
        {kpis.map((kpi) => (
          <div
            key={kpi.label}
            className={`rounded-xl border ${kpi.border} bg-zinc-950/40 px-4 py-3 flex items-center justify-between`}
          >
            <div>
              <div className="text-[10px] uppercase tracking-wider text-zinc-500 font-mono-data">
                {kpi.label}
              </div>
              <div className={`text-2xl font-extrabold font-mono-data ${kpi.tone}`}>
                {kpi.value}
              </div>
            </div>
            <kpi.icon className={`w-5 h-5 ${kpi.tone} opacity-80`} />
          </div>
        ))}
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-5 gap-5">
        {/* TIMELINE */}
        <div className="xl:col-span-3 rounded-xl border border-indigo-950/60 bg-zinc-950/30 p-4">
          <div className="flex items-center justify-between mb-3">
            <div className="flex items-center gap-2 text-[10px] uppercase tracking-wider text-zinc-400 font-mono-data">
              <Activity className="w-3.5 h-3.5 text-cyber-cyan" />
              Anomaly-score timeline
            </div>
            <div className="flex items-center gap-3 text-[10px] font-mono-data text-zinc-500">
              <span className="flex items-center gap-1">
                <span className="w-2 h-2 rounded-full bg-cyber-cyan" /> risk
              </span>
              <span className="flex items-center gap-1">
                <span className="w-3 h-0.5 bg-cyber-rose" /> threshold{" "}
                {threshold.toFixed(2)}
              </span>
            </div>
          </div>

          <div className="h-[240px] w-full">
            {chartData.length === 0 ? (
              <div className="h-full flex flex-col items-center justify-center text-center gap-2">
                <Activity className="w-7 h-7 text-zinc-700" />
                <p className="text-[11px] text-zinc-500 font-mono-data">
                  No score samples yet.
                </p>
                <p className="text-[10px] text-zinc-600 max-w-[260px]">
                  Send traffic through the API (or run{" "}
                  <span className="text-zinc-400">scripts/demo_attack.py</span>) and
                  the curve will fill within a few seconds.
                </p>
              </div>
            ) : (
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={chartData} margin={{ top: 6, right: 8, left: -22, bottom: 0 }}>
                  <defs>
                    <linearGradient id="threatRiskFill" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor="#06b6d4" stopOpacity={0.35} />
                      <stop offset="100%" stopColor="#06b6d4" stopOpacity={0.02} />
                    </linearGradient>
                  </defs>
                  <CartesianGrid stroke="#1e293b" strokeDasharray="3 3" vertical={false} />
                  <XAxis
                    dataKey="time"
                    tick={{ fill: "#71717a", fontSize: 9 }}
                    axisLine={{ stroke: "#1e293b" }}
                    tickLine={false}
                    minTickGap={36}
                  />
                  <YAxis
                    domain={[0, 1]}
                    ticks={[0, 0.25, 0.5, 0.75, 1]}
                    tick={{ fill: "#71717a", fontSize: 9 }}
                    axisLine={false}
                    tickLine={false}
                    width={44}
                  />
                  <Tooltip content={<TimelineTooltip />} />
                  <ReferenceLine
                    y={threshold}
                    stroke="#f43f5e"
                    strokeDasharray="4 4"
                    label={{
                      value: "block threshold",
                      position: "insideTopRight",
                      fill: "#f43f5e",
                      fontSize: 9
                    }}
                  />
                  <Area
                    type="monotone"
                    dataKey="risk"
                    stroke="#06b6d4"
                    strokeWidth={1.6}
                    fill="url(#threatRiskFill)"
                    isAnimationActive={false}
                    dot={false}
                    activeDot={{ r: 3, fill: "#06b6d4" }}
                  />
                </AreaChart>
              </ResponsiveContainer>
            )}
          </div>
        </div>

        {/* OVERRIDES */}
        <div className="xl:col-span-2 rounded-xl border border-indigo-950/60 bg-zinc-950/30 p-4 space-y-4">
          <div className="text-[10px] uppercase tracking-wider text-zinc-400 font-mono-data flex items-center gap-2">
            <ShieldOff className="w-3.5 h-3.5 text-cyber-indigo" />
            Operator overrides
          </div>

          <form onSubmit={submitManualBlock} className="space-y-2">
            <label className="block text-[10px] font-mono-data text-zinc-500 uppercase tracking-wider">
              Manual block
            </label>
            <div className="flex gap-2">
              <input
                value={manualIp}
                onChange={(event) => setManualIp(event.target.value)}
                placeholder="203.0.113.42"
                aria-label="IP to block"
                className="flex-1 min-w-0 bg-cyber-dark/80 border border-zinc-800/80 rounded-lg px-2.5 py-1.5 text-[11px] font-mono-data text-zinc-200 placeholder:text-zinc-600 focus:outline-none focus:border-cyber-rose/50"
              />
              <button
                type="submit"
                disabled={formBusy || !manualIp.trim()}
                aria-label="Issue manual block"
                className="flex items-center gap-1 bg-cyber-rose/10 border border-cyber-rose/30 text-cyber-rose text-[10px] font-bold uppercase tracking-wider font-mono-data px-2.5 py-1.5 rounded-lg hover:bg-cyber-rose/20 disabled:opacity-40 disabled:cursor-not-allowed transition-all"
              >
                <Ban className="w-3.5 h-3.5" />
                Block
              </button>
            </div>
            <input
              value={manualReason}
              onChange={(event) => setManualReason(event.target.value)}
              placeholder="reason (optional)"
              aria-label="Reason for the manual block"
              className="w-full bg-cyber-dark/80 border border-zinc-800/80 rounded-lg px-2.5 py-1.5 text-[11px] font-mono-data text-zinc-200 placeholder:text-zinc-600 focus:outline-none focus:border-cyber-rose/50"
            />
          </form>

          <form onSubmit={submitWhitelist} className="space-y-2">
            <label className="block text-[10px] font-mono-data text-zinc-500 uppercase tracking-wider">
              Allow-list (never block)
            </label>
            <div className="flex gap-2">
              <input
                value={trustIp}
                onChange={(event) => setTrustIp(event.target.value)}
                placeholder="198.51.100.10"
                aria-label="IP to whitelist"
                className="flex-1 min-w-0 bg-cyber-dark/80 border border-zinc-800/80 rounded-lg px-2.5 py-1.5 text-[11px] font-mono-data text-zinc-200 placeholder:text-zinc-600 focus:outline-none focus:border-cyber-emerald/50"
              />
              <button
                type="submit"
                disabled={formBusy || !trustIp.trim()}
                aria-label="Add to allow-list"
                className="flex items-center gap-1 bg-cyber-emerald/10 border border-cyber-emerald/30 text-cyber-emerald text-[10px] font-bold uppercase tracking-wider font-mono-data px-2.5 py-1.5 rounded-lg hover:bg-cyber-emerald/20 disabled:opacity-40 disabled:cursor-not-allowed transition-all"
              >
                <ShieldCheck className="w-3.5 h-3.5" />
                Trust
              </button>
            </div>
            <input
              value={trustNote}
              onChange={(event) => setTrustNote(event.target.value)}
              placeholder="note (optional)"
              aria-label="Whitelist note"
              className="w-full bg-cyber-dark/80 border border-zinc-800/80 rounded-lg px-2.5 py-1.5 text-[11px] font-mono-data text-zinc-200 placeholder:text-zinc-600 focus:outline-none focus:border-cyber-emerald/50"
            />
          </form>

          <div>
            <div className="flex items-center justify-between mb-2">
              <span className="text-[10px] font-mono-data text-zinc-500 uppercase tracking-wider">
                Allow-list · {whitelist.length}
              </span>
              <ShieldCheck className="w-3.5 h-3.5 text-cyber-emerald/70" />
            </div>
            {whitelist.length === 0 ? (
              <p className="text-[10px] text-zinc-600 font-mono-data">
                No trusted identities.
              </p>
            ) : (
              <ul className="space-y-1 max-h-[88px] overflow-y-auto pr-1">
                {whitelist.map((entry) => (
                  <li
                    key={entry.ip}
                    className="flex items-center justify-between gap-2 rounded-lg bg-cyber-emerald/5 border border-cyber-emerald/15 px-2 py-1"
                  >
                    <span className="text-[11px] font-mono-data text-cyber-emerald truncate">
                      {entry.ip}
                      {entry.note ? (
                        <span className="text-zinc-500"> · {entry.note}</span>
                      ) : null}
                    </span>
                    <button
                      onClick={() => removeWhitelist(entry.ip)}
                      disabled={busyIp === entry.ip}
                      aria-label={`Remove ${entry.ip} from the allow-list`}
                      className="text-zinc-500 hover:text-cyber-rose disabled:opacity-40 transition-colors"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </div>

      {/* LIVE FEED */}
      <div className="mt-5 rounded-xl border border-indigo-950/60 bg-zinc-950/30 overflow-hidden">
        <div className="flex items-center justify-between px-4 py-3 border-b border-indigo-950/60">
          <div className="flex items-center gap-2 text-[10px] uppercase tracking-wider text-zinc-400 font-mono-data">
            <Radio className="w-3.5 h-3.5 text-cyber-rose animate-pulse" />
            Live flagged feed
            <span className="text-zinc-600">· newest first</span>
          </div>
          <div className="flex items-center gap-3">
            <label className="flex items-center gap-1.5 text-[10px] font-mono-data text-zinc-500 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={showWatchOnly}
                onChange={(event) => setShowWatchOnly(event.target.checked)}
                className="accent-cyber-amber"
              />
              watch-only
              {hiddenWatchCount > 0 && !showWatchOnly ? (
                <span className="text-zinc-600">(+{hiddenWatchCount} hidden)</span>
              ) : null}
            </label>
            <span className="hidden sm:inline text-[10px] font-mono-data text-zinc-600">
              <span className="text-cyber-rose">BLOCKED</span> enforced ·{" "}
              <span className="text-cyber-amber">WATCH</span> recorded only
            </span>
          </div>
        </div>

        {visibleFeed.length === 0 ? (
          <div className="px-4 py-8 text-center">
            <ShieldCheck className="w-7 h-7 text-zinc-700 mx-auto mb-2" />
            <p className="text-[11px] text-zinc-500 font-mono-data">
              {feed.length === 0
                ? "No flagged request yet."
                : `${hiddenWatchCount} watch-only decision${
                    hiddenWatchCount === 1 ? "" : "s"
                  } hidden.`}
            </p>
            <p className="text-[10px] text-zinc-600 mt-1">
              {feed.length === 0
                ? "The feed is populated by the threat worker after a window of anomalous requests."
                : "No enforced block right now. Toggle watch-only to see private peers."}
            </p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left">
              <thead>
                <tr className="text-[9px] uppercase tracking-wider text-zinc-600 font-mono-data border-b border-indigo-950/60">
                  <th className="px-4 py-2 font-medium">Time</th>
                  <th className="px-4 py-2 font-medium">Identity</th>
                  <th className="px-4 py-2 font-medium">Verdict</th>
                  <th className="px-4 py-2 font-medium">Reason</th>
                  <th className="px-4 py-2 font-medium text-right">Controls</th>
                </tr>
              </thead>
              <tbody>
                {visibleFeed.slice(0, FEED_ROWS).map((entry, index) => {
                  const verdict = entry.whitelisted
                    ? "WHITELISTED"
                    : entry.enforced
                      ? "BLOCKED"
                      : "WATCH";
                  const verdictTone = entry.whitelisted
                    ? "bg-cyber-emerald/10 border-cyber-emerald/30 text-cyber-emerald"
                    : entry.enforced
                      ? "bg-cyber-rose/10 border-cyber-rose/30 text-cyber-rose"
                      : "bg-cyber-amber/10 border-cyber-amber/30 text-cyber-amber";
                  const isBusy = busyIp === entry.ip;
                  return (
                    <tr
                      key={`${entry.ts}-${entry.ip}-${index}`}
                      className="border-b border-indigo-950/40 last:border-0 hover:bg-indigo-950/10 transition-colors"
                    >
                      <td className="px-4 py-2 whitespace-nowrap">
                        <div className="text-[11px] font-mono-data text-zinc-300">
                          {formatClock(entry.ts)}
                        </div>
                        <div className="text-[9px] font-mono-data text-zinc-600">
                          {formatRelative(entry.ts)}
                        </div>
                      </td>
                      <td className="px-4 py-2 text-[11px] font-mono-data text-zinc-200 whitespace-nowrap">
                        {entry.ip}
                      </td>
                      <td className="px-4 py-2">
                        <span
                          className={`inline-flex items-center px-2 py-0.5 rounded-full border text-[9px] font-bold uppercase tracking-wider font-mono-data ${verdictTone}`}
                        >
                          {verdict}
                        </span>
                      </td>
                      <td className="px-4 py-2 text-[10px] font-mono-data text-zinc-400 max-w-[280px] truncate">
                        {entry.reason}
                      </td>
                      <td className="px-4 py-2">
                        <div className="flex items-center justify-end gap-2">
                          {entry.enforced && !entry.whitelisted && (
                            <button
                              onClick={() => unblock(entry.ip)}
                              disabled={isBusy}
                              className="text-[9px] font-bold uppercase tracking-wider font-mono-data px-2 py-1 rounded-lg border bg-cyber-emerald/10 border-cyber-emerald/30 text-cyber-emerald hover:bg-cyber-emerald/20 disabled:opacity-40 disabled:cursor-not-allowed transition-all"
                            >
                              Unblock
                            </button>
                          )}
                          {!entry.whitelisted && (
                            <button
                              onClick={() => whitelistIp(entry.ip)}
                              disabled={isBusy}
                              aria-label={`Whitelist ${entry.ip}`}
                              className="text-zinc-500 hover:text-cyber-cyan disabled:opacity-40 transition-colors"
                            >
                              <Plus className="w-3.5 h-3.5" />
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="mt-3 flex items-center gap-2 text-[10px] font-mono-data text-zinc-600">
        <Clock className="w-3 h-3" />
        Polling every 3 s · enforcement markers live in Redis, audit rows in
        PostgreSQL · blocks auto-expire after the configured TTL.
      </div>
    </section>
  );
}
