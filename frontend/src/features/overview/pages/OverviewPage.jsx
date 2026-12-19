import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Plus } from "lucide-react";
import { Button } from "@/shared/components/ui/button";
import RefreshButton from "@/shared/components/RefreshButton";
import { brokersApi } from "@/shared/services/brokersApi";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";
import { useLivePositionSummary } from "@/shared/hooks/useLivePositionsPnL";
import { useSetPageActions } from "@/shared/hooks/useSetPageActions";
import { usePlatform } from "@/shared/context/platform";
import { useNotifications } from "@/shared/hooks/useNotifications";
import ExecutionPnlSummary from "../components/ExecutionPnlSummary";
import OverviewReview from "../components/OverviewReview";
import { OverviewAttention, OverviewStatus } from "../components/OverviewStatus";
import { OverviewActivity, OverviewWork, OverviewWorkspace } from "../components/OverviewWork";
import { overviewModes } from "../overviewModes";
import { useOverviewSnapshot } from "../useOverviewSnapshot";

export default function OverviewPage() {
  const { executionScopes, loading: platformLoading } = usePlatform();
  const { notify } = useNotifications();
  const liveEnabled = executionScopes.includes("live");
  const paperEnabled = executionScopes.includes("paper");
  const { data, error, refreshing, refresh } = useOverviewSnapshot({
    enabled: !platformLoading, liveEnabled, paperEnabled,
  });
  const [reconnectingId, setReconnectingId] = useState(null);
  const actions = useMemo(() => <>
    <RefreshButton onClick={refresh} loading={refreshing} disabled={platformLoading} label="Refresh overview" />
    <Button size="sm" asChild>
      <Link to="/strategies/create" aria-label="New strategy"><Plus aria-hidden="true" /> <span className="hidden sm:inline">New strategy</span></Link>
    </Button>
  </>, [refresh, refreshing, platformLoading]);
  useSetPageActions(actions);

  const paper = useLivePositionSummary(paperEnabled ? data?.today?.paper_positions : undefined);
  const live = useLivePositionSummary(liveEnabled ? data?.today?.live_positions : undefined);
  const terminal = useLivePositionSummary(data?.today?.terminal_positions);
  const positions = { live, paper, terminal };
  const modes = overviewModes.filter(({ key }) => key === "terminal" || executionScopes.includes(key));
  const pnlRows = modes.map((mode) => ({
    ...mode,
    realized: data?.today?.[`${mode.key}_realized_pnl`],
    positions: positions[mode.key],
  }));

  const reconnect = async (broker) => {
    try {
      setReconnectingId(broker.id);
      const { data } = await brokersApi.connectBroker(broker.id);
      const url = data?.auth_url || data?.authorization_url;
      if (url) window.location.href = url;
      else notify.error("Broker authorization URL unavailable. Reconnect from Broker Connections.");
    } catch (error) {
      notify.error(getApiErrorMessage(error, "Could not start broker reconnect."));
    } finally {
      setReconnectingId(null);
    }
  };

  return <div className="page-content">
    <OverviewStatus data={data} liveEnabled={liveEnabled} />
    {error && <div role="alert" className="flex items-center justify-between gap-2 rounded-lg border border-warning/35 bg-warning/5 px-3 py-2 text-xs">
      <p>{error}{data && " Showing the last available snapshot."}</p>
      <Button size="sm" variant="outline" disabled={refreshing} onClick={refresh}>Retry</Button>
    </div>}
    <OverviewAttention data={data} liveEnabled={liveEnabled} reconnectingId={reconnectingId} onReconnect={reconnect} />
    <div className="grid items-start gap-3 xl:grid-cols-[minmax(0,1.65fr)_minmax(19rem,1fr)] xl:grid-rows-[auto_auto_1fr]">
      <div className="min-w-0 xl:col-start-1 xl:row-start-1">
        <ExecutionPnlSummary rows={pnlRows} loading={!data && refreshing} day={data?.today?.date} />
      </div>
      <div className="min-w-0 xl:col-start-2 xl:row-span-2 xl:row-start-1">
        <OverviewWork snapshot={data} modes={modes} />
      </div>
      <div className="min-w-0 xl:col-start-1 xl:row-span-2 xl:row-start-2">
        <OverviewActivity snapshot={data} />
      </div>
      <div className="min-w-0 xl:col-start-2 xl:row-start-3">
        <OverviewWorkspace onboarding={data?.onboarding} paperEnabled={paperEnabled} />
      </div>
    </div>
    <OverviewReview day={data?.today?.date} modes={modes} />
  </div>;
}
