import { BrokerLabel } from "@/shared/components/BrokerLogo";
import PropTypes from "prop-types";
import { Link } from "react-router-dom";
import { AlertTriangle, ArrowUpRight, ChevronDown, RefreshCw } from "lucide-react";
import { Button } from "@/shared/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/components/ui/popover";
import { formatBrokerAccount, formatNumber, formatTime } from "@/shared/utils/formatters";

const engineStates = {
  running: ["Running", "bg-success"],
  degraded: ["Degraded", "bg-warning"],
  offline: ["Offline", "bg-loss"],
};
const feedStates = {
  connected: ["Connected", "bg-success"],
  disconnected: ["Disconnected", "bg-warning"],
};
const unknownStatus = ["Unavailable", "bg-muted-foreground"];
const integer = (value) => formatNumber(value, { maximumFractionDigits: 0 });

function Status({ label, value, tone }) {
  return <span className="inline-flex min-h-8 items-center gap-1.5 whitespace-nowrap text-xs">
    <span className={`size-1.5 rounded-full ${tone}`} aria-hidden="true" />
    <span className="text-muted-foreground">{label}</span>
    <span className="font-medium">{value}</span>
  </span>;
}

Status.propTypes = {
  label: PropTypes.string.isRequired,
  value: PropTypes.string.isRequired,
  tone: PropTypes.string.isRequired,
};

export function OverviewStatus({ data, liveEnabled }) {
  const markets = data?.markets ?? [];
  const open = markets.filter((market) => market.open).length;
  const [engine, engineTone] = engineStates[data?.health?.execution] ?? unknownStatus;
  const [feed, feedTone] = feedStates[data?.health?.feed] ?? unknownStatus;
  const brokers = data?.brokers ?? [];
  const connected = brokers.filter((broker) => broker.connected).length;
  const marketLabel = open === 0 ? "Closed" : `${integer(open)} open`;

  return <section aria-label="System status"
    className="flex flex-wrap items-center gap-x-4 gap-y-0.5 rounded-lg border bg-card px-3 py-1">
    {markets.length > 0 ? <Popover>
      <PopoverTrigger asChild>
        <Button type="button" variant="ghost" size="content" className="gap-1 px-1 text-xs [&_svg]:size-3" aria-label={`Market sessions, ${marketLabel}`}>
          <Status label="Markets" value={marketLabel} tone={open > 0 ? "bg-success" : "bg-muted-foreground"} />
          <ChevronDown className="text-muted-foreground" aria-hidden="true" />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="start" aria-label="Exchange sessions" className="w-72 p-2.5">
        <h2 className="px-1 pb-1 text-xs font-semibold">Scheduled market sessions</h2>
        <ul className="divide-y">
          {markets.map((market) => <li key={`${market.exchange}-${market.segment}`} className="flex items-center justify-between gap-2 px-1 py-1.5 text-xs">
            <span>{market.exchange} <span className="text-muted-foreground">{market.segment}</span></span>
            <span className={market.open ? "font-medium text-success" : "text-muted-foreground"}>{market.open ? "Open" : "Closed"}</span>
          </li>)}
        </ul>
      </PopoverContent>
    </Popover> : <Status label="Markets" value={unknownStatus[0]} tone={unknownStatus[1]} />}
    <Status label="Feed" value={feed} tone={feedTone} />
    <Status label="Execution" value={engine} tone={engineTone} />
    {liveEnabled && <Link to="/brokers" className="hover:underline">
      <Status label="Brokers" value={!data ? "Unavailable" : brokers.length === 0 ? "No accounts" : `${integer(connected)}/${integer(brokers.length)} connected`}
        tone={brokers.length === 0 ? "bg-muted-foreground" : connected === brokers.length ? "bg-success" : "bg-warning"} />
    </Link>}
    {data?.observed_at && <span className="py-1 text-xs tabular-nums text-muted-foreground sm:ml-auto">
      Updated <time dateTime={data.observed_at}>{formatTime(data.observed_at)} IST</time>
    </span>}
  </section>;
}

export function OverviewAttention({ data, liveEnabled, reconnectingId, onReconnect }) {
  if (!data) return null;
  const issues = [];
  if (liveEnabled && data.position_drift_accounts > 0) {
    const count = data.position_drift_accounts;
    issues.push({
      key: "positions", critical: true, title: count === 1 ? "Broker position mismatch" : `Position mismatch in ${integer(count)} broker accounts`,
      href: "/live/portfolio?section=positions", action: "Review positions",
    });
  }
  const expired = liveEnabled ? (data.brokers ?? []).filter((broker) => !broker.connected) : [];
  if (expired.length === 1) {
    const broker = expired[0];
    issues.push({ key: "broker", title: "Broker authorization required", description: formatBrokerAccount(broker.broker_name, broker.label), broker });
  } else if (expired.length > 1) {
    issues.push({ key: "broker", title: `${integer(expired.length)} brokers need authorization`, href: "/brokers", action: "Review accounts" });
  }
  const running = (data.sessions?.live?.running ?? 0) + (data.sessions?.paper?.running ?? 0);
  const hasExposure = Object.entries(data.today ?? {}).some(([key, value]) => key.endsWith("_positions") && value?.count > 0);
  if (running > 0 && ["offline", "degraded"].includes(data.health?.execution)) {
    issues.push({
      key: "engine", critical: true,
      title: data.health.execution === "offline" ? "Execution engine is offline" : "Execution engine has fewer workers than configured",
      description: `${integer(running)} deployments marked running`,
    });
  }
  if ((running > 0 || hasExposure) && data.health?.feed === "disconnected" && data.markets?.some((market) => market.open)) {
    issues.push({ key: "feed", title: "Market data feed is disconnected", description: "Some market sessions are open." });
  }
  for (const [key, title, href] of [
    ["live", "Live deployments", "/live/strategies?sessions_status=ERROR"],
    ["paper", "Paper deployments", "/paper?deployments_status=ERROR"],
  ]) {
    const errors = data.sessions?.[key]?.error ?? 0;
    if (errors > 0) issues.push({ key, title: `${title} with errors`, description: `${integer(errors)} to review`, href, action: "Review" });
  }
  if (!issues.length) return null;

  return <section aria-labelledby="overview-attention" className="overflow-hidden rounded-xl border border-warning/35 bg-card">
    <h2 id="overview-attention" className="border-b bg-warning/5 px-3 py-2 text-sm font-semibold">Needs attention</h2>
    <ul className="divide-y">
      {issues.map(({ key, title, description, critical, href, action, broker }) => <li key={key} className="flex items-center justify-between gap-2 px-3 py-2">
        <div className="flex min-w-0 items-start gap-2">
          <AlertTriangle size={15} className={`mt-0.5 shrink-0 ${critical ? "text-loss" : "text-warning"}`} aria-hidden="true" />
          <div className="min-w-0 text-xs">
            <p className="font-medium">{title}</p>
            {description && <p className="mt-0.5 truncate text-muted-foreground" title={description}>{broker ? <BrokerLabel broker={broker.broker_name}>{description}</BrokerLabel> : description}</p>}
          </div>
        </div>
        {broker ? <Button size="sm" variant="outline" disabled={reconnectingId === broker.id} onClick={() => onReconnect(broker)}>
          <RefreshCw className={reconnectingId === broker.id ? "animate-spin" : undefined} aria-hidden="true" />
          Reconnect
        </Button> : href && <Button size="sm" variant={critical ? "destructive-outline" : "outline"} asChild>
          <Link to={href}>{action}<ArrowUpRight aria-hidden="true" /></Link>
        </Button>}
      </li>)}
    </ul>
  </section>;
}

OverviewStatus.propTypes = { data: PropTypes.object, liveEnabled: PropTypes.bool.isRequired };
OverviewAttention.propTypes = {
  data: PropTypes.object,
  liveEnabled: PropTypes.bool.isRequired,
  reconnectingId: PropTypes.number,
  onReconnect: PropTypes.func.isRequired,
};
