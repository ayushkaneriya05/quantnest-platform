import PropTypes from "prop-types";
import { Link } from "react-router-dom";
import { ArrowUpRight, Braces, Brain, FlaskConical, ScanSearch } from "lucide-react";
import { Badge } from "@/shared/components/ui/badge";
import { Button } from "@/shared/components/ui/button";
import { formatDateTime, formatNumber, formatCurrency } from "@/shared/utils/formatters";
import { pnlTone } from "@/features/journal/hooks/useReviewWorkspace";
import { modesBySource } from "../overviewModes";

const statusLabels = {
  PENDING: "Pending", QUEUED: "Queued", RUNNING: "Running", PAUSED: "Paused",
  STOPPING: "Stopping", ERROR: "Error", FAILED: "Failed", COMPLETED: "Completed",
  CANCELLED: "Cancelled",
};
const statusTones = {
  RUNNING: "border-success/25 bg-success/10 text-success",
  ERROR: "border-loss/25 bg-loss/10 text-loss",
  PAUSED: "border-warning/25 bg-warning/10 text-warning",
};
const integer = (value) => formatNumber(value, { maximumFractionDigits: 0 });
const taskLinkClass = "flex min-h-9 items-center justify-between gap-2 px-3 py-1.5 hover:bg-muted/50 focus-visible:bg-muted/50";
const sectionClass = "min-w-0 overflow-hidden rounded-xl border bg-card";
const sectionHeaderClass = "flex flex-wrap items-center justify-between gap-2 border-b px-3 py-2.5";

export function OverviewWork({ snapshot, modes }) {
  const deployments = modes.filter((mode) => mode.workHref && snapshot?.sessions?.[mode.key]?.items?.length)
    .map((mode) => ({ ...mode, ...snapshot.sessions[mode.key] }));
  const backtests = snapshot?.backtests;
  const hasWork = deployments.length > 0 || backtests?.items?.length > 0;

  return <section className={sectionClass} aria-labelledby="overview-work">
    <header className={sectionHeaderClass}>
      <h2 id="overview-work" className="text-sm font-semibold">Work in progress</h2>
      {backtests?.total > 0 && <Link to="/backtests" className="text-xs text-brand hover:underline">Backtesting Lab</Link>}
    </header>
    {hasWork ? <div className="divide-y">
      {deployments.map((mode) => <div key={mode.key}>
        <div className="flex items-center justify-between gap-2 px-3 pb-0.5 pt-2 text-xs">
          <Link to={mode.workHref} className="font-medium hover:text-brand hover:underline">{mode.shortLabel} deployments</Link>
          <span className="text-muted-foreground">{integer(mode.running)} running · {integer(mode.paused)} paused</span>
        </div>
        <ul>{mode.items.map((item) => <li key={item.id}>
          <Link to={mode.key === "live" ? `/live/strategies?sessions_status=${item.status}` : `/paper?deployments_status=${item.status}`}
            className={taskLinkClass}>
            <span className="min-w-0 truncate text-xs font-medium" title={item.name}>{item.name}</span>
            <Badge variant="outline" className={statusTones[item.status] ?? "text-muted-foreground"}>
              {statusLabels[item.status] ?? item.status}
            </Badge>
          </Link>
        </li>)}</ul>
      </div>)}
      {backtests?.items?.length > 0 && <div>
        <div className="flex items-center justify-between gap-2 px-3 pb-0.5 pt-2 text-xs">
          <span className="font-medium">Backtests</span>
          <span className="text-muted-foreground">{integer(backtests.total)} in progress</span>
        </div>
        <ul>{backtests.items.map((run) => <li key={run.id}>
          <Link to={`/backtests/results/${run.id}`} className={taskLinkClass}>
            <span className="min-w-0 truncate text-xs font-medium" title={run.name}>{run.name}</span>
            <Badge variant="outline" className={statusTones[run.status] ?? "text-muted-foreground"}>
              {run.status === "RUNNING" ? `${integer(run.progress_pct)}% · Running` : statusLabels[run.status] ?? run.status}
            </Badge>
          </Link>
        </li>)}</ul>
      </div>}
    </div> : <p className="px-3 py-3 text-xs text-muted-foreground">{snapshot ? "No active deployments or backtests." : "—"}</p>}
  </section>;
}

export function OverviewActivity({ snapshot }) {
  const activity = snapshot?.activity ?? [];
  return <section className={sectionClass} aria-labelledby="overview-activity">
    <header className={sectionHeaderClass}>
      <h2 id="overview-activity" className="text-sm font-semibold">Recent activity</h2>
      <Link to="/journal" className="inline-flex items-center gap-1 text-xs text-brand hover:underline">
        Trade Journal <ArrowUpRight size={13} aria-hidden="true" />
      </Link>
    </header>
    {activity.length ? <ul className="divide-y">
      {activity.map((item) => {
        const backtest = item.kind === "backtest";
        const source = backtest ? "Backtest" : modesBySource[item.source]?.shortLabel;
        const href = backtest ? `/backtests/results/${item.id}`
          : `/journal?source=${item.source}&search=${encodeURIComponent(item.name)}`;
        return <li key={`${item.kind}-${item.source ?? "run"}-${item.id}`}>
          <Link to={href} className={`${taskLinkClass} sm:gap-4`}>
            <div className="min-w-0">
              <p className="truncate text-xs font-medium" title={item.name}>{item.name}</p>
              <p className="mt-0.5 text-xs text-muted-foreground">
                {source} · {backtest ? statusLabels[item.status] ?? item.status : "Close recorded"}
              </p>
            </div>
            <div className="shrink-0 text-right text-xs tabular-nums">
              {!backtest && <p className={`font-semibold ${pnlTone(item.pnl)}`}>{formatCurrency(item.pnl)}</p>}
              <time className="text-muted-foreground" dateTime={item.at}>
                {formatDateTime(item.at, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" })}
              </time>
            </div>
          </Link>
        </li>;
      })}
    </ul> : <p className="px-3 py-3 text-xs text-muted-foreground">{snapshot ? "No trade closes or finished backtests in the last 7 days." : "—"}</p>}
  </section>;
}

const workspaceLinks = [
  { to: "/research", label: "AI Research", icon: Brain },
  { to: "/screener", label: "Market Screener", icon: ScanSearch },
  { to: "/strategies", label: "My Strategies", icon: Braces },
  { to: "/backtests", label: "Backtesting Lab", icon: FlaskConical },
];

export function OverviewWorkspace({ onboarding, paperEnabled }) {
  const next = onboarding && [
    { done: onboarding.has_strategy, href: "/strategies/create", title: "Create your first strategy" },
    { done: onboarding.has_backtest, href: "/backtests/setup", title: "Complete your first backtest" },
    ...(paperEnabled ? [{ done: onboarding.has_paper_deployment, href: "/strategies", title: "Start a paper deployment" }] : []),
  ].find((step) => !step.done);

  return <section className={sectionClass} aria-labelledby="overview-workspace">
    <header className={sectionHeaderClass}><h2 id="overview-workspace" className="text-sm font-semibold">Research &amp; strategy</h2></header>
    {next && <div className="border-b bg-brand/5 px-3 py-2">
      <p className="mb-0.5 text-xs text-muted-foreground">Next step</p>
      <Button variant="link" size="content" asChild>
        <Link to={next.href}>{next.title}<ArrowUpRight size={14} aria-hidden="true" /></Link>
      </Button>
    </div>}
    <ul className="grid grid-cols-2 gap-1 p-2">
      {workspaceLinks.map(({ to, label, icon: Icon }) => <li key={to}>
        <Link to={to} className="flex min-h-9 items-center gap-2 rounded-md px-2 py-1 text-xs font-medium hover:bg-muted/50 focus-visible:bg-muted/50">
          <Icon size={16} className="shrink-0 text-brand" aria-hidden="true" />{label}
        </Link>
      </li>)}
    </ul>
  </section>;
}

OverviewWork.propTypes = { snapshot: PropTypes.object, modes: PropTypes.array.isRequired };
OverviewActivity.propTypes = { snapshot: PropTypes.object };
OverviewWorkspace.propTypes = { onboarding: PropTypes.object, paperEnabled: PropTypes.bool.isRequired };
